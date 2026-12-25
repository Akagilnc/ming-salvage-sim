"""Model replies for the two calls that work through tools, scripted by what each item should do."""

import json
from collections.abc import AsyncIterator

from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from tests.recorded import RECORDED


def request(messages) -> dict:
    """The call's own input."""
    return json.loads(next(p.content for p in messages[0].parts if isinstance(p, UserPromptPart)))


def returns(messages) -> list[dict]:
    return [p.content for m in messages if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, ToolReturnPart)]


class ToolScript:
    """Rounds of tool calls worked out from the input; every input seen is kept."""

    def __init__(self, rounds):
        self.rounds = rounds
        self.inputs: list[dict] = []
        self.results: list[list[dict]] = []

    def model(self) -> FunctionModel:
        return FunctionModel(self.reply, stream_function=self.stream)

    def reply(self, messages, info: AgentInfo) -> ModelResponse:
        given = request(messages)
        if len(messages) == 1:
            self.inputs.append(given)
        # Reading first does not move the script on.
        turn = sum(isinstance(m, ModelResponse) and any(
            isinstance(p, ToolCallPart) and p.tool_name != "read_records" for p in m.parts) for m in messages)
        script = self.rounds(given)
        if turn < len(script):
            return ModelResponse(parts=[ToolCallPart(name, args) for name, args in script[turn]])
        self.results.append(returns(messages))
        return ModelResponse(parts=[TextPart("完")])

    async def stream(self, messages, info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        for index, part in enumerate(self.reply(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                yield {index: DeltaToolCall(name=part.tool_name, json_args=part.args_as_json_str(), tool_call_id=part.tool_call_id)}


def works(*done: tuple[str, dict]) -> ToolScript:
    """Declare for the items whose text holds the given words, then hand every owed item over; words only in a night's call."""
    def rounds(given):
        declared, told, night = [], [], given["items"][0]["kind"] == "夜旨"
        for item in given["items"]:
            declaration = next((d for words, d in done if words in item["text"]), None)
            ask = (declaration or {}).get("ask", "")
            body = {k: v for k, v in (declaration or {}).items() if k != "ask"}
            if "facts" in body:
                body["facts"] = [f | {"decree": item["item"]} if "decree" in f else f for f in body["facts"]]
            if body or item["owed"] and not night and not item["secret"]:
                body = body or {"facts": []}
                declared.append(("declare", {"item": item["item"], "declaration": body}))
            if item["secret"]:
                told.append(("report_back", {"item": item["item"], "ask": ask}))
            elif night and (item["owed"] or body):
                told.append(("tell", {"item": item["item"], "line": f"回：{item['text'][:12]}", "known": "public", "detail": "详情。"}))
        return [calls for calls in (declared, told) if calls]
    return ToolScript(rounds)


def ordered(declaration: dict) -> ToolScript:
    """What the night's own decrees come to; in later months nothing more is done about them."""
    done = works(("", declaration))
    return ToolScript(lambda given: (done if given["items"][0]["kind"] == "夜旨" else works()).rounds(given))


def worlds(*news: tuple[str, dict]) -> ToolScript:
    def rounds(given):
        declared = [("declare", {"item": i, "declaration": d}) for i, (_, d) in enumerate(news) if d]
        told = [("tell", {"item": i, "line": line, "known": "public"}) for i, (line, _) in enumerate(news)]
        return [calls for calls in (declared, [*told, ("waiting", {"line": "今夜无人求见。"})]) if calls]
    return ToolScript(rounds)


def decree(text: str, people=(), handler: str | None = None, **data) -> dict:
    return {"text": text, "origin": "emperor", "secret": handler is not None, "handler": handler, "turn": 1,
            "deliberator": None if handler else "黄立极", "people": list(people), **data}


def matter(title: str, signers: list[str], *about: tuple[str, str]) -> dict:
    return {"title": title, "signers": signers, "about": [{"entity_type": kind, "entity": key} for kind, key in about]}


def matters(*titled: dict, months: int = 10) -> FunctionModel:
    """These come to the desk each month, or only for the first few."""
    left = iter(range(months))

    def reply(messages, info):
        return ModelResponse(parts=[TextPart(json.dumps(
            {"matters": list(titled) if next(left, None) is not None else []}, ensure_ascii=False))])

    async def stream(messages, info):
        yield reply(messages, info).parts[0].content

    return FunctionModel(reply, stream_function=stream)


def choose_all(client, option: int = 0) -> None:
    """Every petition on the desk is answered the same way."""
    for petition in client.get("/state").json()["game"]["petitions"]:
        client.post("/actions", json={"action": "choose", "petition": petition["id"], "option": option}).raise_for_status()


def nightly(reply: str) -> str:
    """A declaration recorded before nights carried the decrees of their own."""
    try:
        return json.dumps({"decrees": [], **json.loads(reply)}, ensure_ascii=False)
    except ValueError:
        return reply


def recorded_declarations(case: str) -> list[ModelResponse]:
    replies = ModelMessagesTypeAdapter.validate_python(
        json.loads((RECORDED / "declarations_1972.json").read_text())["cases"][case])
    return [ModelResponse(parts=[TextPart(nightly(p.content)) if isinstance(p, TextPart) else p for p in m.parts])
            for m in replies if isinstance(m, ModelResponse)]
