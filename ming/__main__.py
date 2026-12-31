"""Package entry; JSONL schedules month and speculative night work without blocking."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Literal, get_args
from uuid import UUID

from ming.game import Action, ActionName, Game, InvalidAction
from ming.middle.invoke import Configuration, Settings
from ming.middle.court import Court
from ming.middle.opening import CONTENT
from ming.middle.view import PublicIdentity
from ming.month_steps.desk import Desk
from ming.month_steps.petitions import build_opening


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="ming")
    commands = result.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="Create a new game")
    new.add_argument("--directory", type=Path, default=Path("saves"))
    build = commands.add_parser("build-opening", help="Rebuild the opening template")
    build.add_argument("--content", type=Path, default=CONTENT)
    build.add_argument("--output", type=Path)
    read = commands.add_parser("read", help="Read the selected game")
    audience = commands.add_parser(
        "audience", help="JSONL: say/dismiss/open/month/choose/drain/state"
    )
    month = commands.add_parser("month", help="Advance month or resume missing work")
    choose = commands.add_parser(
        "choose", help="Answer a petition by zero-based option"
    )
    choose.add_argument("--petition", type=UUID, required=True)
    choose.add_argument("--option", type=int, required=True)
    choose.add_argument("--note", default="", help="Instructions when returning a petition")
    for sub in (read, audience, month, choose):
        sub.add_argument("--db", type=Path, required=True)
    read.add_argument("--replay", action="store_true")
    for sub in (new, read):
        sub.add_argument(
            "--identity", choices=get_args(PublicIdentity), default="emperor"
        )
    for sub in (new, read, audience, month, choose):
        for prefix in ("", "month-", "light-"):
            sub.add_argument(
                f"--{prefix}backend",
                choices=get_args(Settings.model_fields["backend"].annotation) + (("",) if prefix else ()),
                default="claude-cli" if not prefix else "",
                help=("Light channel falls back to the month channel unless complete" if prefix == "light-"
                      else "Month channel falls back to the main channel unless complete"
                      if prefix else "Main channel for audience and night translation"),
            )
            sub.add_argument(
                f"--{prefix}interface", choices=get_args(Settings.model_fields["interface"].annotation),
                default=Settings.model_fields["interface"].default, help="API backend: Responses or Chat Completions",
            )
            for field in ("model", "base_url", "api_key", "effort"):
                sub.add_argument(
                    f"--{prefix}{field.replace('_', '-')}",
                    default=Settings.model_fields[field].default if not prefix else "",
                )
    return result


async def conversation(court: Court, settings: Configuration) -> None:
    game = Game(court, settings, month_model=settings.month_model, light_model=settings.light_model)
    facts = game.actions()
    game.reopen(facts)
    if game.busy() or game.background:
        await game.drain()
        facts = game.actions()
    if facts.night is None:
        facts = facts._replace(night=court.latest_night())
    latest, _ = game.open_night(facts, automatic=True)
    night = str(latest.id) if latest else None
    try:
        print(json.dumps({"night": night}), flush=True)
        while line := await asyncio.to_thread(sys.stdin.readline):
            scene, state = None, None
            try:
                request = Action[ActionName | Literal["drain", "state"]].parse(line)
                if request.action == "drain":
                    await game.drain()
                elif request.action != "state":
                    payload = request.model_dump(mode="json", exclude={"action"}, exclude_unset=True)
                    task, state = game.start(request.action, payload, retry_same=True, return_state=True)
                    if task is not None:
                        scene, state = await asyncio.shield(task)
            except InvalidAction as error:
                print(json.dumps({"error": {"status": error.status, "message": str(error)}}, ensure_ascii=False), flush=True)
                continue
            state = game.presentation() if state is None else state
            failure = state["failure"]
            print(
                json.dumps(
                    {
                        "scene": scene,
                        "night": state["night"],
                        # Every other action has been waited for, so with none pending it is the month still finishing.
                        "month_running": state["running"]
                        and (state["pending"] is None or state["pending"]["action"] == "month"),
                        "month_error": {
                            key: failure["payload"][key]
                            for key in ("type", "message", "log")
                        }
                        if failure
                        else None,
                        "petitions": state["petitions"],
                        "desk": state["desk"],
                        "date": state["date"],
                        "game_over": state["game_over"],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
    finally:
        await game.drain()


async def month_action(court: Court, args: argparse.Namespace) -> None:
    game = Game(court, args.settings, month_model=args.settings.month_model, light_model=args.settings.light_model)
    state = await game.command(
        args.command,
        {"petition": str(args.petition), "option": args.option, "note": args.note} if args.command == "choose" else {},
    )
    print(
        json.dumps(
            {"date": state["date"], "petitions": state["petitions"]}, ensure_ascii=False
        )
    )
    if state["failure"]:
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    if args.command == "build-opening":
        print(json.dumps({"template": str(build_opening(args.content, args.output))}))
        return
    args.settings = Configuration.model_validate({
        **{key: getattr(args, key) for key in Settings.model_fields},
        **{f"{slot}_model": {key: getattr(args, f"{slot}_{key}") for key in Settings.model_fields}
           for slot in ("month", "light")},
    })
    court = (
        Court.new_game(args.directory, retain_opening=Desk.retain_opening)
        if args.command == "new"
        else Court(args.db, retain_opening=Desk.retain_opening)
    )
    try:
        if args.command in {"month", "choose"}:
            asyncio.run(month_action(court, args))
            return
        if args.command == "audience":
            asyncio.run(conversation(court, args.settings))
            return
        print(
            json.dumps(
                {
                    "db": str(court.db_path),
                    **court.read.read_records(args.identity, replay=getattr(args, "replay", False)),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        court.close()


if __name__ == "__main__":
    main()
