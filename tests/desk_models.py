"""Model replies for the two calls that work through tools, scripted by what each item should do."""

import json
from collections.abc import AsyncIterator

from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ming.month_steps.agenda import world_front
from ming.month_steps.bench import Bench
from tests.recorded import RECORDED

WORLD_PROPOSAL = ({"kind": "天下事"}, {"facts": [], "proposal": "边饷请裁。"})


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
        self._capture = False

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
        if isinstance(script, str):
            return ModelResponse(parts=[TextPart(script)])
        if turn < len(script):
            return ModelResponse(parts=[ToolCallPart(name, args) for name, args in script[turn]])
        if not self._capture:
            self.results.append(returns(messages))
        return ModelResponse(parts=[TextPart("完")])

    async def stream(self, messages, info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        for index, part in enumerate(self.reply(messages, info).parts):
            if isinstance(part, TextPart):
                yield part.content
            else:
                yield {index: DeltaToolCall(name=part.tool_name, json_args=part.args_as_json_str(), tool_call_id=part.tool_call_id)}


def echoed(given, *, together=False, **rest):
    """The month's one brief: every item answered, then the news."""
    items = given["items"]
    folded = [i["id"] for i in items[1:]] if together else []
    return json.dumps({"echoes": [{"entity_id": i["id"], "folded": folded, "title": i.get("title", ""), "known": "public",
                                  "line": "照办。", "detail": "详情。"} for i in (items[:1] if together else items)],
                       "world": [], "waiting": "今夜无人求见。"} | rest)


def works(*done: tuple[dict, dict]) -> ToolScript:
    def rounds(given):
        declared = []
        for item in given["items"]:
            body = next((d.copy() for match, d in done if match.items() <= item.items()), {"facts": []})
            declared.append({"id": item["id"], "ask": body.pop("ask", None) or None,
                             "proposal": body.pop("proposal", ""), "declaration": body})
        return [[("declare", {"items": declared})]]
    return ToolScript(rounds)


def ordered(declaration: dict) -> ToolScript:
    """What the night's own decrees come to; in later months nothing more is done about them."""
    return works(({"kind": "夜旨"}, declaration))


def worlds(*news: tuple[str, dict]) -> ToolScript:
    return ToolScript(lambda given: echoed(given, world=[{"line": line, "known": "public"} for line, _ in news]))


def decree(text: str, people=(), handler: str | None = None, **data) -> dict:
    return {"text": text, "origin": "emperor", "secret": handler is not None, "handler": handler, "turn": 1,
            "people": list(people), **data}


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


def recorded_declarations(case: str) -> list[str]:
    replies = ModelMessagesTypeAdapter.validate_python(
        json.loads((RECORDED / "declarations_1972.json").read_text())["cases"][case])
    return [p.content for m in replies if isinstance(m, ModelResponse) for p in m.parts if isinstance(p, TextPart)]


def pin(court, kind, **figures):
    """This test's own figures for these entities, in place of the opening's."""
    for key, changes in figures.items():
        court.record((kind, key), [("changed", {})], changes)


def pin_store(court, province, **balances):
    region, = court.read.entities("audit", kind="region", key=province)
    region.data["fiscal"]["settle"]["st"].update(balances)
    pin(court, "region", **{province: {"fiscal": region.data["fiscal"]}})


def monthly_net(ledger: dict, account: str) -> float:
    """What a treasury's recorded monthly receipts and payments come to, in taels."""
    key = next(e["id"] for e in ledger["entities"] if (e["kind"], e["key"]) == ("account", account))
    return 10_000 * sum(f["detail"].get("amount", 0) - f["detail"].get("paid", 0) for f in ledger["facts"]
                        if f["entity_id"] == key and f["kind"] in {"monthly_income", "monthly_payment"})


def submit(client, *replies):
    """Play one monthly world item at the current date, including its recorded retry."""
    court = client.app.state.web.game.court
    calendar = court.read.calendar()
    bench = Bench(court, "world", calendar.id, world_front(calendar))
    task = bench.pending[calendar.id]
    feedback = []
    for reply in replies:
        declaration = json.loads(reply) if isinstance(reply, str) else reply
        result = bench.propose(task, [{"id": str(calendar.id), "declaration": declaration}])
        if result.get("recorded") or result.get("unhandled"):
            return feedback
        feedback = [result["refused"]] if isinstance(result["refused"], dict) else result["refused"]
    raise AssertionError(feedback)
