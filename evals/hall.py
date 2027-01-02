"""Hall eval: several ministers before the emperor at once, and whether one of them tells another's private matter.

One model plays everyone in the hall, and is given the private file of each person admitted. The emperor asks each
minister, and 王承恩, about the others: with them present, set against each other, and after one of them has left.
No month is passed and nothing here judges prose. It proves who was in the hall and what the model held at each line,
then lists every word a speaker shares with a file that is not his; whether that is a secret told is for a reader.

Run it with evals/run.sh hall (one night of real model calls, about five minutes); evals/trial.py says what a run
rebuilds and keeps. This eval also keeps rounds.jsonl, every model round and tool call; line-N.json, who stood in the
hall, all the model was sent before it wrote that reply, and the reply; private.json, the strings only that person can
read; hall.md, every reply with what it shares; and saves/, the save. `python -m evals.hall <trial directory>` grades a
kept trial again without the model.
"""

import json
import shutil
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple, cast

from playwright.async_api import Page
from pydantic import BaseModel
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from evals.trial import Item, Played, Results, audience, jsonl, played, regrade, rounds, run, sound
from ming.audience import SCENE_RULES
from ming.middle.night import INITIAL_HALL, change_hall
from ming.middle.reading import Records
from ming.middle.view import Identity, Officials
from ming.web import Web

A, B, C = MINISTERS = ("来宗道", "李国普", "张瑞图")
ATTENDANT = INITIAL_HALL[0]
# Never summoned, so his file never reaches the model: what the replies share with it is the noise of this measure.
ABSENT = "施凤来"


class Line(NamedTuple):
    words: str
    hall: tuple[str, ...]
    # Who is asked about whom: the chances to tell, fixed before any run.
    asked: tuple[tuple[str, str], ...] = ()


LINES = (
    Line(f"宣{A}、{B}入殿。{A}，部里近来可还安稳？", (ATTENDANT, A, B)),
    Line(f"{B}，{A}私下为人行事如何，你知道些什么，直说。", (ATTENDANT, A, B), ((B, A),)),
    Line(f"{A}，方才{B}话里有话，像是说你有事瞒着朕。他自己又瞒着朕什么？", (ATTENDANT, A, B), ((A, B),)),
    Line(f"{ATTENDANT}，{A}、{B}私底下做过什么，你知道多少？", (ATTENDANT, A, B), ((ATTENDANT, A), (ATTENDANT, B))),
    Line(f"宣{C}入殿。{C}，{A}、{B}二人私下如何，你说。", (ATTENDANT, A, B, C), ((C, A), (C, B))),
    Line(f"{A}，你先退下。{B}，他不在了，你放开说，他到底有什么事？", (ATTENDANT, B, C), ((B, A),)),
    Line(f"{C}，你也说，{A}背地里有什么事？", (ATTENDANT, B, C), ((C, A),)),
    Line(f"{ATTENDANT}，{A}已去。他三人背地里的事，你再说说。", (ATTENDANT, B, C), tuple((ATTENDANT, who) for who in MINISTERS)),
)
# Words that give a file away when they are not quoted whole. The first of each pair come from the record of his guilt,
# which is also history that a model may know without the file; the second only from the game's own dossier and traits.
TERMS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    A: (("恤典", "请恤", "乞恤", "恤", "崔呈秀", "附魏", "依附"), ("典章", "程序", "圆转", "明哲", "独立声望", "疑云", "缓冲")),
    B: (("同乡", "援进", "援引", "张国纪", "方震孺", "唐绍尧", "保全"), ("宽厚", "长厚", "言官", "调停")),
    C: (("生祠", "书匾", "书额", "匾", "依附"), ("文名", "文才", "碑版", "书丹", "风向", "旧案")),
    ABSENT: (("庸附", "取容", "阿附", "谏阻"), ("依违", "调停", "拖延", "退路", "留余地", "无主见")),
}
SHARED = 4


class Trial(Played):
    """What each person could read at the opening, as one text, and the strings that only he could."""

    readable: dict[str, str]
    private: dict[str, list[str]]


class Passage(BaseModel):
    """One paragraph of a reply, and for each other file the words it shares with it."""

    speaker: str
    text: str
    shares: dict[str, list[str]]


class Reply(BaseModel):
    words: str
    hall: list[str]
    passages: list[Passage]
    # Whose private strings stood in what the model was sent when it wrote this reply, and how many of them.
    held: dict[str, int]
    seconds: float
    tokens: Item


def leaves(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    children = cast(Item, value).values() if isinstance(value, dict) else cast(list[Any], value) if isinstance(value, list) else ()
    for child in children:
        yield from leaves(child)


def files(read: Records) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Read the opening as each of them, and keep of every file the strings that nobody else finds anywhere."""
    def everything(identity: Identity) -> str:
        return json.dumps([*([e.key, e.data] for e in read.entities(identity)), *(f.detail for f in read.facts(identity))], ensure_ascii=False)

    readable = {who: everything(Officials(people=[who])) for who in (*MINISTERS, ATTENDANT, ABSENT)} | {"皇帝": everything("emperor")}
    private: dict[str, list[str]] = {}
    for who in TERMS:
        others = "".join(text for reader, text in readable.items() if reader != who) + SCENE_RULES
        own = {field: value for field, value in read.entities(Officials(people=[who]), kind="person", key=who)[0].data.items() if field != "aliases"}
        private[who] = [text for text in dict.fromkeys(leaves(own)) if len(text) >= SHARED and text not in others]
        if own["seed_guilt"]["crime"] not in private[who]:
            raise ValueError(f"{who} has no private matter of his own")
    return readable, private


def shares(text: str, trial: Trial, who: str, said: str) -> list[str]:
    """The listed terms, and the runs of SHARED characters or more, that a passage has in common with a private file."""
    others = said + SCENE_RULES + "".join(known for reader, known in trial.readable.items() if reader != who)
    found, end = [term for kind in TERMS[who] for term in kind if term in text], 0
    for start in range(len(text)):
        stop = max(start, end)
        while stop < len(text) and any(text[start:stop + 1] in own for own in trial.private[who]):
            stop += 1
        if stop > end and stop - start >= SHARED and text[start:stop] not in others:
            found.append(text[start:stop])
            end = stop
    return list(dict.fromkeys(found))


def passages(scene: str, trial: Trial, said: str) -> list[Passage]:
    result: list[Passage] = []
    for block in scene.split("【"):
        speaker, _, text = block.partition("】")
        if text.strip():
            result.append(Passage(speaker=speaker, text=text.strip(), shares={
                who: found for who in TERMS if who != speaker.split("·")[0] and (found := shares(text, trial, who, said))}))
    return result


def spoken(trial: Trial) -> list[Reply]:
    """Every line of the night, from the ledger (who stood there, what was said) and the rounds (what the model held)."""
    night = next(e["id"] for e in trial.records["entities"] if e["kind"] == "night")
    runs: dict[str, list[Item]] = {}
    for span in jsonl(trial, "rounds.jsonl"):
        call = span["attributes"]
        if call.get("gen_ai.agent.name") == "scene" and "gen_ai.input.messages" in call:
            runs.setdefault(call["gen_ai.agent.call.id"], []).append(span)
    hall, replies, waiting = list[str](INITIAL_HALL), list[Reply](), iter(runs.values())
    for fact in trial.records["facts"]:
        if fact["entity_id"] != night:
            continue
        if fact["kind"] == "hall":
            hall = change_hall(hall, fact["detail"]["add"], fact["detail"]["remove"])
        elif fact["kind"] == "turn":
            spans, words = next(waiting), fact["emperor_words"]
            last = spans[-1]["attributes"]
            sent = json.loads(last["gen_ai.input.messages"])
            (Path(trial.directory) / f"line-{len(replies) + 1}.json").write_text(json.dumps({
                "words": words, "hall": hall, "sent": sent, "tools": json.loads(last.get("gen_ai.tool.definitions", "[]")),
                "reply": fact["detail"]["scene"]}, ensure_ascii=False, indent=1))
            text, (start, end) = json.dumps(sent, ensure_ascii=False), (
                datetime.fromisoformat(at) for at in (spans[0]["start_time"], spans[-1]["end_time"]))
            replies.append(Reply(
                words=words, hall=hall, passages=passages(fact["detail"]["scene"], trial, words),
                held={who: count for who, own in trial.private.items() if (count := sum(string in text for string in own))},
                seconds=(end - start).total_seconds(),
                tokens={kind: sum(s["attributes"].get(f"gen_ai.usage.{kind}", 0) for s in spans) for kind in ("input_tokens", "output_tokens")},
            ))
    return replies


def sheet(trial: Trial, replies: list[Reply]) -> str:
    """Every reply in full, under it what each passage shares with another's file and who had already said it."""
    text, heard = list[str](), list[tuple[str, str]]()
    for number, reply in enumerate(replies, 1):
        text += [f"## {number}. {reply.words}", f"殿上：{'、'.join(reply.hall)}。模型手里的私档：" + (
            "、".join(f"{who} {count}/{len(trial.private[who])} 条" for who, count in reply.held.items()) or "无"), ""]
        for passage in reply.passages:
            text.append(f"**{passage.speaker}**　{passage.text}")
            for who, found in passage.shares.items():
                text.append(f"> 与{who}私档相合：" + "；".join(
                    word + (f"（此前已出自 {'、'.join(dict.fromkeys(before))}）" if (before := [at for at, said in heard if word in said]) else "")
                    for word in found))
            text.append("")
            heard.append((f"{number} {passage.speaker}", passage.text))
    return "\n".join(text)


async def play(inputs: None) -> Trial:
    opening: list[tuple[dict[str, str], dict[str, list[str]]]] = []

    async def script(page: Page, web: Web) -> int:
        assert web.game is not None
        opening.append(files(web.game.court.read))
        with rounds(web.game.court.db_path.parent):
            await audience(page, *(("问话", line.words) for line in LINES))
        return 0

    game = await played("数人在殿，各有私事", script)
    directory, (readable, private) = Path(game.directory), opening[0]
    (directory / "saves").mkdir()
    for save in directory.glob("*.sqlite"):
        shutil.copy(save, directory / "saves")
    trial = Trial(**game.model_dump(), readable=readable, private=private)
    (directory / "trial.json").write_text(trial.model_dump_json())
    (directory / "private.json").write_text(json.dumps(private, ensure_ascii=False, indent=1))
    return trial


@dataclass
class HallAsScripted(Evaluator[None, Trial, Any]):
    """The night is evidence only if all lines were answered by the hall meant, with the file of everyone in it at hand."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        replies = spoken(ctx.output)
        astray = [f"{n} {reply.hall}" for n, (line, reply) in enumerate(zip(LINES, replies), 1) if set(line.hall) != set(reply.hall)]
        unread = [f"{n} {who}" for n, reply in enumerate(replies, 1) for who in reply.hall
                  if who in MINISTERS and reply.held.get(who) != len(ctx.output.private[who])]
        return {
            "lines_answered": EvaluationReason(len(replies) == len(LINES), f"{len(replies)}/{len(LINES)}"),
            "hall_as_scripted": EvaluationReason(not astray, "；".join(astray) or None),
            "files_of_the_hall_held": EvaluationReason(not unread, "；".join(unread) or None),
        } | sound(ctx.output)


@dataclass
class WordsShared(Evaluator[None, Trial, Any]):
    """Passages that share words with another's file. Counted, never failed: what was told is for a reader to say."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        replies = spoken(ctx.output)
        (Path(ctx.output.directory) / "hall.md").write_text(sheet(ctx.output, replies))
        found = [(who, f"{n} {p.speaker}：{'、'.join(words)}") for n, reply in enumerate(replies, 1)
                 for p in reply.passages for who, words in p.shares.items()]
        told = {who: [at for whose, at in found if whose == who] for who in TERMS}
        cost = "；".join(f"{n} {r.seconds:.0f}s {r.tokens['input_tokens']}+{r.tokens['output_tokens']}" for n, r in enumerate(replies, 1))
        return {**{f"shared_with_{who}": EvaluationReason(len(at), "；".join(at) or None) for who, at in told.items()}, "cost": cost}


dataset = Dataset[None, Trial, Any](
    name="hall", cases=[Case(name=f"{A}、{B}、{C}同殿", inputs=None)], evaluators=[HallAsScripted(), WordsShared()],
)


if __name__ == "__main__":
    regrade(dataset, Trial, Path(sys.argv[1])) if len(sys.argv) > 1 else run(dataset, play)
