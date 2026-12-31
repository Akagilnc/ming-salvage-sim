"""Local HTTP adapter; action rules live in Game, shared with the CLI."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, TypedDict
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from sse_starlette import EventSourceResponse
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ming.game import Action as PlayerAction, ActionName, Game, InvalidAction
from ming.middle.court import Court
from ming.middle.invoke import Configuration, REQUIRED_SETTINGS, missing_settings
from ming.month_steps.desk import Desk


class Save(TypedDict):
    name: str
    saved_at: float


class Action(PlayerAction[ActionName | Literal["new", "load", "continue", "menu", "settings"]]):
    save: str = ""
    turn_id: str | None = None
    settings: Configuration | None = None


class Web:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.game: Game | None = None
        self.navigation = 0
        path = directory / "settings.json"
        self.configuration = (
            Configuration.model_validate_json(path.read_text())
            if path.exists() else Configuration()
        )
        self.departed: dict[str, Game] = {}
        self.retiring: dict[Game, asyncio.Task[None]] = {}
        self.listeners: set[asyncio.Queue[dict[str, Any]]] = set()

    def saves(self) -> list[Save]:
        entries = (
            (max(f.stat().st_mtime_ns for f in (p, p.with_name(p.name + "-wal")) if f.exists()), p.name)
            for p in self.directory.glob("*.sqlite")
        )
        return [{"name": name, "saved_at": ns / 1_000_000}
                for ns, name in sorted(entries, key=lambda entry: entry[0], reverse=True)]

    def snapshot(
        self, saves: list[Save] | None = None, presentation: dict[str, Any] | None = None,
        missing: list[str] | None = None,
    ) -> dict[str, Any]:
        settings = self.configuration.model_dump()
        return {
            "navigation": self.navigation,
            "saves": self.saves() if saves is None else saves,
            "settings": settings,
            "required_settings": REQUIRED_SETTINGS,
            "missing_settings": missing_settings(settings) if missing is None else missing,
            "save": self.game.court.db_path.name if self.game else None,
            "game": {**(self.game.presentation() if presentation is None else presentation), "live": dict(self.game.live)}
            if self.game else None,
        }

    def emit(
        self, event: dict[str, Any] | None = None, *, saves: list[Save] | None = None, missing: list[str] | None = None,
    ) -> None:
        event = event or {"event": "state", "data": None}
        if event["event"] == "delta":
            event = {**event, "data": {"text": event["data"]}}
        elif event["event"] == "state":
            event = {**event, "data": self.snapshot(saves, event["data"], missing)}
        for queue in self.listeners:
            queue.put_nowait(event)

    def menu(self) -> None:
        game, self.game = self.game, None
        if game is not None:
            game.emit = None
            self.navigation += 1
            save = game.court.db_path.name
            self.departed[save] = game
            if game not in self.retiring:
                self.retiring[game] = asyncio.create_task(self.retire(game))

    async def retire(self, game: Game) -> None:
        try:
            await game.drain()
        finally:
            del self.retiring[game]
            save = game.court.db_path.name
            if self.departed.get(save) is game:
                del self.departed[save]
                game.close()

    async def close(self) -> None:
        self.emit({"event": "close", "data": None})
        self.menu()
        if self.retiring:
            await asyncio.gather(*self.retiring.values())

    async def select(self, action: str, save: str = "") -> dict[str, Any]:
        if missing := missing_settings(vars(self.configuration)):
            raise HTTPException(409, "主模型缺少设置：" + "、".join(missing))
        saves = self.saves() if action == "continue" else None
        if action == "continue":
            if not saves:
                raise HTTPException(404, "没有存档")
            save = saves[0]["name"]
        if action != "new":
            if Path(save).name != save or not save.endswith(".sqlite"):
                raise HTTPException(400, "无效的存档名")
            if not (self.directory / save).is_file():
                raise HTTPException(404, "存档不存在")
        if self.game is not None and self.game.court.db_path.name == save:
            navigation = self.navigation
            await self.game.drain()
            return {"save": save, "navigation": navigation}
        model = self.configuration
        game = self.departed.pop(save, None)
        opening = game is None
        if game is not None:
            game.configure(model, month_model=model.month_model, light_model=model.light_model)
        else:
            if action == "new":
                try:
                    court = Court.new_game(self.directory, retain_opening=Desk.retain_opening)
                except FileNotFoundError as error:
                    raise HTTPException(503, str(error)) from error
            else:
                court = Court(self.directory / save, retain_opening=Desk.retain_opening)
            game = Game(court, model, month_model=model.month_model, light_model=model.light_model)
        self.menu()
        self.game = game
        game.emit = self.emit
        self.navigation += 1
        presentation = game.presentation(resume=game.reopen) if opening else None
        self.emit({"event": "state", "data": presentation}, saves=saves, missing=missing)
        return {"save": game.court.db_path.name, "navigation": self.navigation}

    async def state(self, request: Request) -> JSONResponse:
        return JSONResponse(self.snapshot())

    async def records(self, request: Request) -> JSONResponse:
        if self.game is None:
            raise HTTPException(409, "请先打开一局")
        return JSONResponse(self.game.records())

    async def stream(self, request: Request) -> EventSourceResponse:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        queue.put_nowait({"event": "state", "data": self.snapshot()})
        self.listeners.add(queue)
        return EventSourceResponse(self.consume(queue))

    async def consume(
        self, queue: asyncio.Queue[dict[str, Any]]
    ) -> AsyncIterator[dict[str, str]]:
        try:
            while True:
                event = await queue.get()
                if event["event"] == "close":
                    return
                yield {
                    "event": event["event"],
                    "data": json.dumps(event["data"], ensure_ascii=False),
                }
        finally:
            self.listeners.discard(queue)

    async def actions(self, request: Request) -> Response:
        try:
            action = Action.parse(await request.body())
        except InvalidAction as error:
            raise HTTPException(error.status, str(error)) from error
        if action.action in {"new", "load", "continue"}:
            return JSONResponse(await self.select(action.action, action.save))
        if action.action == "menu":
            if self.game is not None:
                self.menu()
                self.emit()
            return Response(status_code=204)
        if action.action == "settings":
            return self.configure(action)
        if self.game is None:
            raise HTTPException(409, "请先打开一局")
        try:
            task, _ = self.game.start(
                action.action,
                action.model_dump(
                    mode="json", include={"turn_id"} if action.action == "discard" else {"words", "petition", "option", "note", "context", "public_decree"},
                ),
            )
        except InvalidAction as error:
            raise HTTPException(error.status, str(error)) from error
        if task is not None:
            await asyncio.shield(task)
        return Response(status_code=204)

    def configure(self, action: Action) -> Response:
        if action.settings is None:
            raise HTTPException(400, "缺少设置")
        if self.game is not None and self.game.busy():
            raise HTTPException(409, "请等当前动作结束")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / "settings.json"
        path.touch(mode=0o600, exist_ok=True)
        path.write_text(action.settings.model_dump_json())
        self.configuration = action.settings
        if self.game is not None:
            self.game.configure(action.settings, month_model=action.settings.month_model, light_model=action.settings.light_model)
        self.emit()
        return Response(status_code=204)


def create_app(
    directory: Path,
    static: Path | None = None,
) -> Starlette:
    web = Web(directory)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        yield
        await web.close()

    routes: list[Route | Mount] = [
        Route("/state", web.state),
        Route("/records", web.records),
        Route("/stream", web.stream),
        Route("/actions", web.actions, methods=["POST"]),
    ]
    if static is not None:
        routes.append(Mount("/", StaticFiles(directory=static, html=True)))
    app = Starlette(lifespan=lifespan, routes=routes)
    app.state.web = web
    return app
