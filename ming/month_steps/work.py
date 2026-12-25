"""Work decrees one by one through tools; their answers are written by calls of their own (ADR 0167)."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.declaration import Declaration
from ming.middle.invoke import invoke
from ming.middle.outcome import moved
from ming.middle.records import read_records
from ming.middle.watch import Watch
from ming.month_steps.agenda import Task
from ming.month_steps.bench import DECLARING, Bench, Entry, Notes, declare, enter, report_back
from ming.month_steps.materials import desk_day, linked_state


KINDS = {"ruling": "御批", "night": "夜旨", "old": "旧旨"}
# How a decree reads, to whoever works it and to whoever writes of it.
DECREES = """petitions 是各人的疏和皇帝逐疏批的，几疏所批不同就各照各的办，同一处置只办一次；批留中、收回、发回改票的，原拟不办。verdict 是外廷议处：驳了的旨没有颁行，不执行，写它被驳。"""


class Works:
    agent = Agent(
        name="work", deps_type=Bench, output_type=str, retries=1,
        tools=[read_records, declare, report_back],
        instructions=f"""你推演真实世界。输入 since 那天皇帝批完奏疏、散了朝；你把 items 里的几件旨意从那天推到 today、他再坐到案头为止。
一件一件来，照 items 的次序。用 declare 交这一件的声明：这件事在这段日子里的经过和结果，全部写在一份里，一次交；工具照此刻的账核对，核过就入账，这一件就算交了，收不回来；无事可办的，也用 decree_events 记一条办结交来。声明被拒，照原因改交一次；再被拒，就记作没有办成，接着办下一件。你只办事，不写回话，回话另有人写。secret 的件核过之后用 report_back 交，不写话。owed 的件每件都要交；owed 为 false 的旧旨，这个月有经办、变动或办结的才交，什么都没有发生的整件略过。都交完就停笔，只回一个「完」字，不作总结。
皇帝在等，多想一刻就多等一刻：材料已经附在 linked，第一轮直接交头一件的声明；真缺哪一样才用 read_records 查，一次点齐。
御批批下时只记了旨，一件都还没有办，由你办：{DECREES}tonight 是皇帝今夜另下的旨，别处在办，不替它写；与你的几件相抵的地方以它为准。先前办成的各件都已经在账上，接着它们往下走，不改它们。
每道旨意办了什么，用 decree_events 记经办；办完了的、已经答过而无事可办的，记办结。人物按各自的性情、立场和利害行事。
""" + DECLARING,
    )

    def __init__(self, court: Court, calendar: UUID, date: dict[str, Any], model: Callable[[], Model]) -> None:
        self.court, self.calendar, self.date, self.model = court, calendar, date, model

    async def run(
        self, tasks: list[Task], inputs: dict[str, Any], deliver: Callable[[list[Entry]], None], watch: Watch,
    ) -> None:
        """What a stalled or inattentive call already handed over is not asked for again."""
        done: set[UUID] = set()

        def delivered(entry: Entry) -> None:
            assert entry.decree is not None
            done.add(entry.decree)
            deliver([entry])

        for _ in range(2):
            await watch.run(lambda: self.call([t for t in tasks if t.decree.id not in done], inputs, delivered))
            if not any(t.owed and t.decree.id not in done for t in tasks):
                if quiet := [t for t in tasks if t.decree.id not in done]:
                    self.pass_over(quiet, deliver)
                return
        raise RuntimeError("模型没有交齐这几件：" + "；".join(
            t.decree.data["text"] for t in tasks if t.owed and t.decree.id not in done))

    def pass_over(self, tasks: list[Task], deliver: Callable[[list[Entry]], None]) -> None:
        """Old decrees nothing happened to are gone over once a month and told nowhere."""
        entries = [Entry(Declaration(facts=[]), (t.decree.id,), [], worked(t), set(), t) for t in tasks]
        for entry in entries:
            enter(self.court, entry, self.calendar)
        deliver(entries)

    async def call(self, tasks: list[Task], inputs: dict[str, Any], deliver: Callable[[Entry], None]) -> None:
        if not tasks:
            return
        links = self.court.read.links([t.decree for t in tasks])
        about = self.court.read.named_entities(
            (kind, key) for t in tasks if t.matter for kind, key in t.matter.about)
        ids = [*dict.fromkeys(entity for t in tasks for entity in links[t.decree.id]), *about]
        mixed = any(t.secret for t in tasks)
        wordless = [index for index, task in enumerate(tasks) if not task.secret]

        def handed(item: int, entry: Entry) -> None:
            # What was looked up beside a secret errand may be its own; no open answer is written from it.
            deliver(replace(
                entry, task=tasks[item], looked=[] if mixed else entry.looked,
                waits=item in wordless and (tasks[item].owed or moved(entry.result)),
            ))

        bench = Bench(
            self.court, "world", tuple(t.decree.id for t in tasks),
            lambda item, words, _, __: notes(tasks[item], words), handed, wordless=wordless,
        )
        result = await invoke(
            self.agent, {
                "today": desk_day(self.date), **inputs,
                "items": [{"item": index, **material(task)} for index, task in enumerate(tasks)],
                "linked": linked_state(self.court, ids, self.date),
                "arrivals": self.court.read.journeys_due(self.date),
                "catalogue": self.court.read.query("world"), "affairs": self.court.read.query("world", "affair"),
            },
            deps=bench, model=self.model(),
        )
        self.court.log.info("model output: %s", result.output)


def material(task: Task) -> dict[str, Any]:
    matter = task.matter
    return {
        "kind": KINDS[task.kind], "secret": task.secret, "owed": task.owed, "text": task.decree.data["text"],
        **({"handler": task.decree.data["handler"]} if task.secret else {}),
        **({"petitions": [
            {"signer": p.detail["signer"], "text": p.detail["text"],
             "answer": {k: matter.answers[p.detail["id"]][k] for k in ("title", "note")}}
            for p in matter.petitions
        ]} if matter else {}),
        **({"verdict": {k: task.verdict[k] for k in ("signer", "verdict", "text")}} if task.verdict else {}),
        **({"recent": task.recent} if task.recent else {}),
        **({"unhandled": True} if task.unhandled else {}),
    }


def notes(task: Task, words: dict[str, Any]) -> Notes | str:
    if words and not task.secret:
        return "密令用 report_back 交，其余的不用。"
    return worked(task, words.get("ask", ""))


def worked(task: Task, ask: str = "") -> Notes:
    """The mark that the month's work on it is done goes on the decree itself."""
    return [(task.decree.id, "worked", {"secret": task.secret, "ask": ask})]
