"""One monthly memorial per handler."""

from collections import defaultdict
from collections.abc import Callable
from uuid import UUID

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.concepts import HANDLER, PEOPLE, PUBLIC_DECREES, SECRET, public_decrees
from ming.middle.invoke import ask, gather_or_raise
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, FactView, Officials
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk
from ming.month_steps.materials import UNHANDLED, errand, prompt
from ming.month_steps.petitions import stood


class Secrets:
    agent = Agent(
        name="secret_report",
        output_type=str,
        deps_type=Materials,
        tools=[read_records],
        instructions=(
            "以承办人本人立场与利害，将本月所领各道密令合写一封文言密奏，逐事简叙，每事以二百至二百五十字为限。"
            "对照 context.last_month_report，先报新进展，无进展的线索一笔带过，勿月月重述「悉系信邸旧人」等旧话。"
            "用连贯奏疏散文，只报事，不请旨。禁用 Markdown 表格（|…|）、项目符号或编号列表。"
            "据本人所知分清实据与风闻。凡欲称某事尚未施行，须先按 catalogue 用 read_records 核对公开及本人已知的账载事实，"
            "未闻其事不可断为未办。人物的打算与文字由你发挥。"
        ) + "\n" + "\n".join((UNHANDLED, PUBLIC_DECREES, SECRET, HANDLER, PEOPLE)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, written: Callable[[], None], watch: Callable[[str], Watch]) -> None:
        groups: dict[str, dict[UUID, EntityView]] = defaultdict(dict)
        for item, decree in self.court.read.secret_orders(desk.unreported).items():
            groups[decree.data["handler"]][item] = decree
        if not groups:
            return
        date = desk.date
        closing = previous_month(date)
        public = public_decrees(self.court.read, closing, stood)
        last_reports = Desk(self.court.read, closing).facts["secret_report"]

        async def report(handler: str, orders: dict[UUID, EntityView]) -> None:
            identity = Officials(people=[handler])
            errands = [errand(self.court, decree, identity, date, item) for item, decree in orders.items()]
            context = errands[0] if len(errands) == 1 else {"errands": errands}
            context["public_decrees"] = public
            decree_ids = {decree.id for decree in orders.values()}
            for report in last_reports:
                if report.entity_id in decree_ids:
                    context["last_month_report"] = report.detail["text"]
                    break
            inputs = prompt(self.court, identity, context, date=date)
            text = await ask(self.agent, inputs, Materials(self.court, identity), self.model(), watch(f"reports:{next(iter(orders))}"))
            notes = [(FactView(entity_id=decree.id, kind="secret_report", emperor_words="", detail={
                "text": text, "date": date, "item_id": str(item),
            }), None) for item, decree in orders.items()]
            self.court.record(notes[0][0].entity_id, [], related=notes)
            written()

        await gather_or_raise(*(report(handler, orders) for handler, orders in groups.items()))
