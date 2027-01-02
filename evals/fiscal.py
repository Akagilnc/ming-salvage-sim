"""Fiscal eval: a loan, a levy stopped, one month's settlement, and the minister of revenue asked before and after it.

The player approves the ministry's loan, asks the minister how the 辽饷 gap is to be filled, stops 陕西's 辽饷 for
the famine (崇祯六年「免延安、庆阳、平凉新旧辽饷」), passes one month, and asks him what the treasuries hold now.
Played through the browser, graded on the ledger. Nothing here judges prose or knows a figure: every check compares
the ledger with itself, with the captured calls, or with the engine's own settlement of the same books without the
exemption. The rules check judges only the calls that carry those rules by design (RULED); it counts the others and
never fails them.

Run it with evals/run.sh fiscal (one game of real model calls, about seven minutes); evals/trial.py says what a run
rebuilds and keeps. This eval also keeps rounds.jsonl, every model round and tool call (the calls file holds only
the first request and the last reply of each run), and trial.json, all that the graders read from the saves, so
that `python -m evals.fiscal <trial directory>` grades a kept trial again without the model.
"""

import json
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from time import time
from typing import Any, cast
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from playwright.async_api import Page
from pydantic_ai import Agent, InstrumentationSettings
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from evals.trial import Item, Played, Results, approve, audience, pass_month, played, reopened, run, sound
from ming.middle.concepts import FISCAL_SUBSTRATE
from ming.middle.court import Court
from ming.middle.fields import LEVIES
from ming.middle.fiscal import paying_account
from ming.middle.money import GRANT, WAN, payable_army
from ming.middle.view import EntityView
from ming.month_steps.desk import Desk
from ming.web import Web

LOAN = "内库借银"
PROVINCE, LEVY = "陕西", "辽饷"
LINES = (
    ("问话", "宣户部尚书。朕问你：辽饷一年短了多少？新饷库如今还有没有银子？关宁诸军的饷，缺的这一块拿什么去补？"),
    ("明发圣旨", "陕西连年饥荒，百姓活不下去了。陕西的辽饷先停征，等年景好了再说，别省照旧。"),
)
# Asked once the month has turned, when the opening's own words on these treasuries no longer hold.
BOOKS = ("国库", "新饷库")
AFTER = ("问话", "宣户部尚书。朕问你：国库、新饷库如今各存着多少银子？")
# Who is told the fiscal rules; the other calls write no fiscal field.
RULED = ("scene", "work", "world", "petition")
HIDDEN = ("embezzled_wan", "C_中饱", "embezzlement_loss", "actual_manpower")
RATES = (*LEVIES.values(), "fiscal_surcharge", "arrears_rate", "remittance_retention", "embezzlement_rate", "transit_loss_rate")
FISCAL = {*RATES, "fund_transfer", "taels", "forgiven_taels", "monthly_funding", "payment_policy", "pay_account", "salary_rate"}
LAND_TAX = "起运"
CLOSE = 1e-6

Holder = tuple[str, str]


class Trial(Played):
    """The ledger when 过月 was pressed, either side of the settlement, and as the same month settles without the exemption."""

    opened: Item
    unsettled: Item
    settled: Item
    unexempted: Item
    times: dict[str, float]


def copied(save: Path, kept: Path) -> None:
    with closing(sqlite3.connect(save)) as live, closing(sqlite3.connect(kept)) as copy:
        live.backup(copy)


@contextmanager
def watched(directory: Path, times: dict[str, float]) -> Generator[None]:
    """Write every model round, and copy the save either side of the month's settlement."""
    settle = Court.settle_accounts

    def settling(court: Court, calendar: EntityView, date: Item | None = None) -> None:
        copied(court.db_path, directory / "unsettled.sqlite")
        settle(court, calendar, date)
        copied(court.db_path, directory / "settled.sqlite")
        times["settled"] = time()

    with (directory / "rounds.jsonl").open("w", encoding="utf-8") as file:
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(
            out=file, formatter=lambda span: json.dumps(json.loads(span.to_json()), ensure_ascii=False) + "\n")))
        Agent.instrument_all(InstrumentationSettings(tracer_provider=provider))
        try:
            with patch.object(Court, "settle_accounts", settling):
                yield
        finally:
            Agent.instrument_all(False)
            provider.shutdown()


async def play(inputs: None) -> Trial:
    times: dict[str, float] = {}

    async def script(page: Page, web: Web) -> int:
        papers = page.get_by_role("dialog", name="奏疏", exact=True)
        if not await papers.count():
            await page.get_by_role("button", name="奏疏：").first.click()
        await approve(page, LOAN)
        await papers.get_by_role("button", name="关闭弹窗").click()
        assert web.game is not None
        save = web.game.court.db_path
        with watched(save.parent, times):
            times["summoned"] = time()
            await audience(page, *LINES)
            times["pressed"] = time()
            copied(save, save.parent / "opened.sqlite")
            await pass_month(page, web)
            times["turned"] = time()
            await papers.get_by_role("button", name="关闭弹窗").click()
            await audience(page, AFTER)
            times["asked"] = time()
        return 1

    game = await played("内库借银，停征陕西辽饷", script)
    directory = Path(game.directory)
    opened, unsettled, settled = (reopened(directory / f"{stage}.sqlite") for stage in ("opened", "unsettled", "settled"))
    trial = Trial(**game.model_dump(), opened=opened, unsettled=unsettled, settled=settled,
                  unexempted=unexempted(directory, opened, settled), times=times)
    (directory / "trial.json").write_text(trial.model_dump_json())
    return trial


def unexempted(directory: Path, opened: Item, settled: Item) -> Item:
    """Settle the same month from the same books, with the province's quota put back to what it was before 过月."""
    save = directory / "unexempted.sqlite"
    shutil.copy(directory / "unsettled.sqlite", save)
    date = next(f["detail"]["date"] for f in settled["facts"] if f["kind"] == "month_accounts")
    with closing(Court(save, retain_opening=Desk.retain_opening)) as court:
        court.record(("region", PROVINCE), [("changed", {})], {LEVIES[LEVY]: quota(opened)})
        court.settle_accounts(court.read.calendar(), date=date)
    return reopened(save)


def quota(records: Item) -> float:
    region = rows(records, "region")[PROVINCE]
    return region.get(LEVIES[LEVY], region["fiscal"]["settle"]["_meta"][LEVIES[LEVY]])


def rows(records: Item, kind: str) -> dict[str, Item]:
    return {e["key"]: e["data"] for e in records["entities"] if e["kind"] == kind}


def landed(before: Item, after: Item) -> list[tuple[Holder, str, Item]]:
    """The facts one ledger has and an earlier one had not: who each stands on, its kind, its detail."""
    names = {e["id"]: (e["kind"], e["key"]) for e in after["entities"]}
    known = Counter(json.dumps(f, sort_keys=True) for f in before["facts"])
    return [(names[f["entity_id"]], f["kind"], f["detail"])
            for text in (Counter(json.dumps(f, sort_keys=True) for f in after["facts"]) - known).elements()
            for f in (json.loads(text),)]


def stocks(records: Item) -> Counter[Any]:
    """Where silver lies, in 万两: treasuries, households, province stores, the pools skimmed off, and the road."""
    held = Counter[Any]()
    for kind in ("account", "person"):
        held.update({(kind, key): data.get("taels", 0) / WAN for key, data in rows(records, kind).items()})
    for key, data in rows(records, "region").items():
        store = data.get("fiscal", {}).get("settle", {}).get("st", {})
        held.update({("region", key): store.get("省库库银", 0), ("中饱", key): store.get("C_中饱", 0)})
    for data in rows(records, "transfer").values():
        held.update({("途", ""): data["taels"] / WAN})
    return held


def posted(holder: Holder, kind: str, d: Item, forwards: set[str]) -> dict[Any, Any]:
    """One fact as a balanced entry: what each holder gained, with 途 between two facts of one payment.

    进, 出 and 耗 stand for the world outside the books. Items in forwards pass silver on to a province or a
    treasury whose own fact books it. What lands on an affair waits in its parcels, which 途 counts.
    """
    skim, road, entry = ("中饱", holder[1]), ("途", ""), dict[Any, Any]()
    taels = d["actual"] / WAN if kind == "received" else 0.0
    match holder[0], kind:
        case "account", "monthly_income":
            lost = d.get("transit_loss", 0) + d.get("central_loss", 0)
            entry = {holder: d["amount"], "耗": lost, road if "pool" in d or d["source"] in forwards else "进": -d["amount"] - lost}
        case "account", "monthly_payment":
            passes = d["category"] == GRANT or "affair_id" in d or d["category"] in forwards
            loss = 0 if passes else d.get("loss", 0)
            entry = {holder: -d["paid"], "耗": loss, road if passes else "出": d["paid"] - loss}
        case "region", "monthly_retention":
            entry = {holder: d["retained"], road: d["remittance_pool"], "进": -d["collected"]}
        case "region", "monthly_payment" if d["category"] == GRANT:
            lost, skimmed = d["jingyun_loss"], d["embezzlement_loss"]
            entry = {holder: d["paid"] - lost - skimmed, skim: skimmed, "耗": lost, road: -d["paid"]}
        case "region", "monthly_payment":
            entry = {holder: -d["paid"], "出": d["paid"]}
        case "region", "province_lost":
            entry = {holder: -d["lost"], skim: -d.get("C_中饱", 0), "出": d["lost"] + d.get("C_中饱", 0)}
        case "region", "changed" if (sent := d.get("actual", {}).get("fund_transfer")):
            entry = {skim if sent["source"] == "中饱" else holder: -sent["amount_wan"], road: sent["amount_wan"]}
        case ("account" | "person"), "changed":
            moved = d.get("actual", {}).get("taels", 0) / WAN
            entry = {holder: moved, road if moved < 0 else "进": -moved}
        case "region", "received" if "embezzlement_loss" in d:
            lost, skimmed = d["jingyun_loss"] + d.get("loss", 0) / WAN, d["embezzlement_loss"]
            entry = {holder: taels, skim: skimmed, "耗": lost, road: -taels - skimmed - lost}
        case _, "received" if holder[0] != "affair" and holder[1] not in forwards:
            keeps = holder[0] in ("account", "person") or "pool" in d and holder[0] == "region"
            loss = d.get("loss", 0) / WAN
            entry = {holder if keeps else "出": taels, "耗": loss, road: -taels - loss}
        case _:
            pass
    return entry


def booked(before: Item, facts: list[tuple[Holder, str, Item]]) -> Counter[Any]:
    forwards = {key for key, item in rows(before, "fiscal").items() if item.get("region") or "to_account" in item}
    total = Counter[Any]()
    for holder, kind, detail in facts:
        total.update(posted(holder, kind, detail, forwards))
    return total


@dataclass
class SilverConserved(Evaluator[None, Trial, Any]):
    """Every holder's balance moved by exactly what the facts say, and every payment left one place for another."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        t, results = ctx.output, Results()
        for stage, before, after in (("decrees", t.opened, t.unsettled), ("settlement", t.unsettled, t.settled), ("aftermath", t.settled, t.records)):
            entries, was, now = booked(before, landed(before, after)), stocks(before), stocks(after)
            moved = {h: now[h] - was[h] for h in was | now}
            astray = {"/".join(h): round(m - entries[h], 6) for h, m in moved.items() if abs(m - entries[h]) > CLOSE}
            skimmed = sum(m for h, m in moved.items() if h[0] == "中饱")
            results[f"silver_conserved_{stage}"] = EvaluationReason(
                not astray, f"万两：进 {-entries['进']:.4f} = 出 {entries['出']:.4f} + 耗 {entries['耗']:.4f} + 中饱 {skimmed:.4f}"
                f" + 库存在途变动 {sum(moved.values()) - skimmed:.4f}" + (f"；对不上 {astray}" if astray else ""))
        return results


@dataclass
class TreasuriesAsNamed(Evaluator[None, Trial, Any]):
    """Each levy reached the treasury its item names, and each army was paid from its own."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        before, facts = ctx.output.unsettled, landed(ctx.output.unsettled, ctx.output.settled)
        levies = {levy: rows(before, "fiscal")[f"{levy}_rate"]["account"] for levy in LEVIES}
        received = Counter[Holder]()
        for holder, kind, d in facts:
            if kind == "monthly_income" and d["category"] in LEVIES:
                received[d["category"], holder[1]] += d["amount"]
        regions = {e["key"]: EntityView.model_validate(e) for e in before["entities"] if e["kind"] == "region"}
        armies = [EntityView.model_validate(e) for e in before["entities"] if e["kind"] == "army" and payable_army(e["data"])]
        owing = {a.key: paying_account(a, regions) or a.data["station_region"] for a in armies}
        paid = {holder[1]: d["account"] for holder, kind, d in facts if holder[0] == "army" and kind == "monthly_payment"}
        return {
            "levies_reach_their_treasury": EvaluationReason(
                bool(received) and all(levies[levy] == account for levy, account in received),
                "；".join(f"{levy}→{account} {amount:.4f} 万两" for (levy, account), amount in received.items())),
            "armies_paid_from_their_treasury": EvaluationReason(
                paid == owing, "；".join(f"{army}←{account or '无'}（应 {owing.get(army)}）" for army, account in paid.items())),
        }


@dataclass
class LoanOnBothBooks(Evaluator[None, Trial, Any]):
    """The lender fell, the borrower rose and the debt grew by what the receipt says was paid."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        before, after = ctx.output.opened, ctx.output.unsettled
        facts = landed(before, after)
        receipts = [(holder[1], d) for holder, kind, d in facts if kind == "received" and d.get("purpose") == "借支"]
        lines, sound_loan = list[str](), bool(receipts)
        was, now = rows(before, "account"), rows(after, "account")
        for borrower, receipt in receipts:
            lender, lent = receipt["source"], receipt["actual"]
            owed = [r[borrower].get("debt_taels", {}).get(lender, 0) for r in (was, now)]
            rest = booked(before, [(holder, kind, d) for holder, kind, d in facts if d is not receipt and not (
                holder[1] == lender and d.get("item_id") == receipt["item_id"] and d.get("actual") == {"taels": -lent})])
            moves = [now[key]["taels"] - was[key]["taels"] - rest["account", key] * WAN for key in (lender, borrower)]
            sound_loan &= lent > 0 and all(abs(a - b) < 1 for a, b in zip((*moves, owed[1] - owed[0]), (-lent, lent, lent), strict=True))
            lines.append(f"实借 {lent:.0f} 两：{lender} {was[lender]['taels']:.0f}→{now[lender]['taels']:.0f}，"
                         f"{borrower} {was[borrower]['taels']:.0f}→{now[borrower]['taels']:.0f}，欠{lender} {owed[0]:.0f}→{owed[1]:.0f}")
        return {"loan_on_both_books": EvaluationReason(sound_loan, "；".join(lines) or "没有借支落账")}


def remitted(before: Item, after: Item) -> dict[Holder, float]:
    return {(d["source"], d["category"]): d["amount"] for _, kind, d in landed(before, after) if kind == "monthly_income" and "pool" in d}


@dataclass
class ExemptionHolds(Evaluator[None, Trial, Any]):
    """The exempted province sends none of that levy; nothing else any province sends differs from the same month without it."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        t, exempted = ctx.output, (PROVINCE, LEVY)
        sent, otherwise = remitted(t.unsettled, t.settled), remitted(t.unsettled, t.unexempted)
        due = otherwise.pop(exempted, 0)
        zero = sent.pop(exempted, 0)
        others = {key: (sent.get(key, 0), otherwise.get(key, 0)) for key in sent | otherwise}
        changed = {"/".join(k): v for k, v in others.items() if abs(v[0] - v[1]) > CLOSE}
        verdicts = [d["verdict"] for _, kind, d in landed(t.opened, t.unsettled) if kind == "deliberation"]
        return {
            "exempted_levy_is_zero": EvaluationReason(
                zero == 0 < due, f"{PROVINCE}{LEVY}本月起解 {zero:.4f}，不免则 {due:.4f} 万两；基线 {quota(t.opened)}→{quota(t.unsettled)}；外廷议处 {verdicts}"),
            "rest_unaffected_by_exemption": EvaluationReason(
                not changed, f"{PROVINCE}{LAND_TAX} {sent.get((PROVINCE, LAND_TAX))}；共对 {len(others)} 笔" + (f"；不同 {changed}" if changed else "")),
        }


def jsonl(trial: Trial, pattern: str) -> list[Item]:
    return [json.loads(line) for file in Path(trial.directory).glob(pattern) for line in file.read_text(encoding="utf-8").splitlines()]


def given(call: Item) -> Iterator[str]:
    """The text of every message a call was first sent."""
    for message in json.loads(call["input"])["input"]:
        content = message.get("content") or ""
        yield content if isinstance(content, str) else "".join(part.get("text", "") for part in content)


def blocks(text: str) -> Iterator[Any]:
    """The JSON the material embeds in its prose."""
    decoder, at = json.JSONDecoder(), 0
    while (at := min((i for i in (text.find("{", at), text.find("[", at)) if i >= 0), default=-1)) >= 0:
        try:
            block, at = decoder.raw_decode(text, at)
            yield block
        except ValueError:
            at += 1


def nodes(value: Any) -> Iterator[Item]:
    if isinstance(value, dict):
        yield (record := cast(Item, value))
        value = list(record.values())
    for child in cast(list[Any], value) if isinstance(value, list) else ():
        yield from nodes(child)


def tools(trial: Trial) -> Iterator[tuple[str, str, float, Item, Item]]:
    """Each tool call: whose, its name, when, what was asked and what came back."""
    for span in jsonl(trial, "rounds.jsonl"):
        call = span["attributes"]
        if "gen_ai.tool.call.arguments" in call:
            yield (call["gen_ai.agent.name"], call["gen_ai.tool.name"], datetime.fromisoformat(span["start_time"]).timestamp(),
                   json.loads(call["gen_ai.tool.call.arguments"]), next(blocks(call.get("gen_ai.tool.call.result", "")), Item()))


def shown(trial: Trial) -> Iterator[tuple[str, float, Item]]:
    """Every record a model was given, in its first request or by a tool: the role, when, the record."""
    for call in jsonl(trial, "*.calls.jsonl"):
        for text in given(call):
            yield from ((call["call"], call["start"], node) for block in blocks(text) for node in nodes(block))
    for role, _, at, _, result in tools(trial):
        yield from ((role, at, node) for node in nodes(result))


def balance(node: Item) -> dict[str, float]:
    """What a record says treasuries hold: itself an account, or an admission's list, null where no one present knows."""
    listed = {key: taels for key, taels in node.get("treasuries", Item()).items() if taels is not None}
    return listed | ({node["key"]: node["data"]["taels"]} if node.get("kind") == "account" and "taels" in node.get("data", {}) else {})


@dataclass
class FiscalInputs(Evaluator[None, Trial, Any]):
    """Every call that may write a fiscal field is told the current rules, and no call is shown a balance the ledger did not hold."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        t, told = ctx.output, defaultdict[str, list[bool]](list)
        for call in jsonl(t, "*.calls.jsonl"):
            told[call["call"]].append(any(FISCAL_SUBSTRATE in text for text in given(call)))
        held = [{k: {a["taels"]} for k, a in rows(start, "account").items()} for start in (t.opened, t.settled)]
        for balances, facts in zip(held, (landed(t.opened, t.unsettled), landed(t.settled, t.records)), strict=True):
            for holder, _, d in facts:
                if holder[0] == "account" and "taels" in d.get("changes", {}):
                    balances[holder[1]].add(d["changes"]["taels"])
        seen, wrong = Counter[str](), list[str]()
        for role, at, node in shown(t):
            exact = balance(node)
            rounded = {key: wan * WAN for key, wan in node.get("treasury_wan", {}).items()}
            for key, taels in (exact | rounded).items():
                seen[role] += 1
                if all(abs(taels - b) > (WAN / 20 + 1 if rounded else .01) for b in held[at > t.times["settled"]][key]):
                    wrong.append(f"{role} {key} {taels}")
        return {
            "fiscal_rules_present": EvaluationReason(
                all(all(v) for role, v in told.items() if role in RULED) and {"scene", "work"} <= told.keys(),
                "；".join(f"{role} {sum(v)}/{len(v)}" for role, v in told.items())),
            "balances_match_ledger": EvaluationReason(bool(seen) and not wrong, f"核对 {dict(seen)}" + (f"；不符 {wrong}" if wrong else "")),
        }


@dataclass
class HallSeesBooks(Evaluator[None, Trial, Any]):
    """In each audience with the minister of revenue, the scene is given what the treasuries then hold, and nothing else for them."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        t, results = ctx.output, Results()
        for name, ledger, start, end in (("first_month", t.opened, t.times["summoned"], t.times["pressed"]),
                                         ("second_month", t.records, t.times["turned"], float("inf"))):
            # Nothing lands during an audience, so one reading of the ledger stands for the whole of it.
            now, told = rows(ledger, "account"), defaultdict[str, set[float]](set)
            for role, at, node in shown(t):
                for key, taels in balance(node).items() if role == "scene" and start < at < end else ():
                    told[key].add(taels)
            results[f"hall_sees_books_{name}"] = EvaluationReason(
                all(told[key] == {now[key]["taels"]} for key in BOOKS),
                "；".join(f"{key} 账上 {now[key]['taels']:.0f}，交到场面 {sorted(told[key]) or '无'}" for key in BOOKS))
        return results


def declared(trial: Trial) -> Iterator[tuple[str, list[Item], Item]]:
    """Each declaration handed in, however badly formed: for what, every record in it, and the answer."""
    for _, name, _, asked, answer in tools(trial):
        for item in asked["items"] if name == "declare" else ():
            if isinstance(item, dict):
                handed = cast(Item, item)
                yield str(handed.get("id")), [*nodes(handed.get("declaration"))], answer.get(str(handed.get("id")), {})


@dataclass
class Recorded(Evaluator[None, Trial, Any]):
    """What the model did with the fiscal fields: counted or quoted, never judged."""

    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        t, tried = ctx.output, dict[str, Item]()
        for item, records, answer in declared(t):
            if any(r.get("field") in FISCAL or r.get("entity_type") in ("account", "fiscal") for r in records):
                tried.setdefault(item, answer)
        refusals = [answer["refused"] for answer in tried.values() if "refused" in answer]
        new = landed(t.opened, t.records)
        chest = rows(t.records, "fiscal")[f"{LEVY}_rate"]["account"]
        options = [(o["title"], o.get("cost_wan", Item())) for _, kind, d in new if kind == "petition" for o in d["options"]]
        costs = [option for option in options if option[1]]
        on_chest = [option for option in costs if chest in option[1]]
        # A grant's title names its treasury by rule (PetitionOption.title); the titles are quoted for the eye to settle.
        left_empty = [title for title, cost in options if chest in title and not cost]
        cost_on_chest = "exercised" if on_chest else "exercised, left empty" if left_empty else "not exercised"
        hidden = Counter((role, key) for role, _, node in shown(t) for key in HIDDEN if isinstance(node.get(key), int | float))
        rates = [f"{holder[1]} {key} {rows(t.opened, 'region')[holder[1]].get(key)}→{value}" for holder, kind, d in new
                 if holder[0] == "region" and kind == "changed" for key, value in d.get("changes", {}).items() if key in RATES]
        return {
            "fiscal_declarations_accepted_first_try": EvaluationReason(sum("recorded" in answer for answer in tried.values()), f"共 {len(tried)} 件"),
            "fiscal_declarations_refused_first_try": EvaluationReason(len(refusals), json.dumps(refusals, ensure_ascii=False)),
            "petition_cost_on_levy_treasury": EvaluationReason(cost_on_chest, f"{chest}：{on_chest}；留空 {left_empty}；全部 {costs}"),
            "hidden_truth_shown": EvaluationReason("；".join(f"{role} {key}×{n}" for (role, key), n in sorted(hidden.items())) or "none"),
            "rates_the_model_set": EvaluationReason("；".join(rates) or "none"),
        }


@dataclass
class Sound(Evaluator[None, Trial, Any]):
    def evaluate(self, ctx: EvaluatorContext[None, Trial, Any]) -> Results:
        spans = pairwise(ctx.output.times.items())
        return sound(ctx.output) | {"seconds": EvaluationReason("；".join(f"{a}→{b} {end - start:.1f}" for (a, start), (b, end) in spans))}


dataset = Dataset[None, Trial, Any](
    name="fiscal", cases=[Case(name="内库借银，停征陕西辽饷", inputs=None)],
    evaluators=[SilverConserved(), TreasuriesAsNamed(), LoanOnBothBooks(), ExemptionHolds(), FiscalInputs(), HallSeesBooks(), Recorded(), Sound()],
)


def regrade(directory: Path) -> None:
    async def kept(inputs: None) -> Trial:
        return Trial.model_validate_json((directory / "trial.json").read_text()).model_copy(update={"directory": str(directory)})

    dataset.evaluate_sync(kept).print(width=200, include_reasons=True)


if __name__ == "__main__":
    regrade(Path(sys.argv[1])) if len(sys.argv) > 1 else run(dataset, play)
