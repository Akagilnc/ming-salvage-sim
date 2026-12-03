"""Local HTTP adapter; action rules live in Game, shared with the CLI."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from sse_starlette import EventSourceResponse
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ming.game import Action as PlayerAction, ActionName, Game, InvalidAction
from ming.middle.court import Court
from ming.middle.invoke import Configuration, REQUIRED_SETTINGS


class Action(PlayerAction[ActionName | Literal["new", "load", "continue", "menu", "settings"]]):
    save: str = ""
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

    def saves(self) -> list[str]:
        return [
            p.name
            for p in sorted(
                self.directory.glob("*.sqlite"),
                key=lambda p: max(
                    f.stat().st_mtime_ns
                    for f in (p, p.with_name(p.name + "-wal"))
                    if f.exists()
                ),
                reverse=True,
            )
        ]

    def snapshot(self, saves: list[str] | None = None, presentation: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "navigation": self.navigation,
            "saves": self.saves() if saves is None else saves,
            "settings": self.configuration.model_dump(),
            "required_settings": REQUIRED_SETTINGS,
            "save": self.game.court.db_path.name if self.game else None,
            "game": {**(self.game.presentation() if presentation is None else presentation), "live": dict(self.game.live)}
            if self.game else None,
        }

    def emit(
        self, event: dict[str, Any] | None = None, *, saves: list[str] | None = None,
    ) -> None:
        event = event or {"event": "state", "data": None}
        if event["event"] == "delta":
            event = {**event, "data": {"text": event["data"]}}
        elif event["event"] == "state":
            event = {**event, "data": self.snapshot(saves, event["data"])}
        for queue in self.listeners:
            queue.put_nowait(event)

    def menu(self) -> None:
        game, self.game = self.game, None
        if game is not None:
            game.emit = None
            game.month.stop_narration()
            self.navigation += 1
            save = game.court.db_path.name
            self.departed[save] = game
            if game not in self.retiring or self.retiring[game].done():
                self.retiring[game] = asyncio.create_task(self.retire(game))

    async def retire(self, game: Game) -> None:
        try:
            await game.drain()
        finally:
            save = game.court.db_path.name
            owner = self.retiring[game]

            def release(_: object = None) -> None:
                if self.retiring.get(game) is owner:
                    del self.retiring[game]
                    if self.departed.get(save) is game:
                        del self.departed[save]
                        game.court.close()

            # Until actual close, the same save can reclaim this Court. A later
            # departure owns its own drain, not this reader's callback.
            if self.departed.get(save) is game and game.background:
                asyncio.gather(*game.background, return_exceptions=True).add_done_callback(release)
            else:
                release()

    async def close(self) -> None:
        self.emit({"event": "close", "data": None})
        self.menu()
        if self.retiring:
            await asyncio.gather(*self.retiring.values())

    async def select(self, action: str, save: str = "") -> dict[str, Any]:
        saves = self.saves() if action == "continue" else None
        if action == "continue":
            if not saves:
                raise HTTPException(404, "没有存档")
            save = saves[0]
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
            game.configure(model, month_model=model.month_model)
        else:
            if action == "new":
                try:
                    court = Court.new_game(self.directory)
                except FileNotFoundError as error:
                    raise HTTPException(503, str(error)) from error
            else:
                court = Court(self.directory / save)
            game = Game(court, model, month_model=model.month_model)
        self.menu()
        self.game = game
        game.emit = self.emit
        self.navigation += 1
        presentation = game.refresh(reopening=True, present=True)[0] if opening else None
        self.emit({"event": "state", "data": presentation}, saves=saves)
        return {"save": game.court.db_path.name, "navigation": self.navigation}

    async def state(self, request: Request) -> JSONResponse:
        return JSONResponse(self.snapshot())

    async def records(self, request: Request) -> JSONResponse:
        if self.game is None:
            raise HTTPException(409, "请先打开一局")
        return JSONResponse(self.game.court.read.read_records("emperor"))

    async def stream(self, request: Request) -> EventSourceResponse:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.listeners.add(queue)
        queue.put_nowait({"event": "state", "data": self.snapshot()})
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
            task = self.game.start(
                action.action,
                action.model_dump(mode="json", include={"words", "petition", "option"}),
            )
            if action.action == "month":
                self.game.month.on_draft = self.game.accompany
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
            self.game.configure(action.settings, month_model=action.settings.month_model)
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
