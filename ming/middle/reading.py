"""Complete identity reads: resolution, visibility, opening view and projection."""

from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Sequence
from functools import partial
from operator import eq, ge, gt, le, lt, ne
from typing import Any, TypedDict, Unpack, cast
from uuid import UUID

from eventsourcing.persistence import StoredEvent
from sqlalchemy import ColumnElement, Select, func, or_, select, tuple_

from ming.ledger import (
    ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS,
    FACT_ROWS, Item, Ledger, fact_selection, facts_in_month,
)
from ming.middle import queries
from ming.middle.appointments import (
    ALIASES, APPOINTMENT_ROLES, SEAT_ROWS, catalogue, incumbency_record, named, office_feedback, office_matches, office_pairs, office_resolution,
)
from ming.middle.calendar import CAPITAL, DESK_DAY, calendar_row, next_month, previous_month
from ming.middle.declaration import LandingMode
from ming.middle.fiscal import settling_province
from ming.middle.money import WAN, RegionFiscal, active_policy, affair_funds, expense_rate, obligation, payable_army
from ming.middle.night import known_people
from ming.middle.outcome import landed, net_payment
from ming.middle.rules import matching_names, matching_offices
from ming.middle.record_pages import RecordCursor, RecordScope
from ming.middle.record_queries import RecordQuery
from ming.middle.view import (
    EntityView, FactView, Identity, CATALOGUE_ROWS, ENTITY_SOURCES, HELD_BY, MONTH_OPEN_QUERY,
    entities, fact_sources, identity_key, project_facts, standing, visible_appointments,
    view_parameters, visible_facts,
)


RECURRING = ("官俸_base", "内廷俸_base", "妃嫔_base", "宫廷_base", "建筑维护_base", "工程_base", "赈灾_base")
TREASURIES = ("国库", "内库")
CURRENT_OPENING = MONTH_OPEN_QUERY.where(F.date == E.data)
RECENT_KINDS = {
    "changed": "实况", "received": "收款", "reported": "奏报", "handled": "经办",
    "completed": "办结", "arrived": "抵任", "departed": "启程",
}


def receipt_text(detail: Item) -> str:
    actual = detail.get("actual")
    amount = str(actual).removesuffix(".0") + "两" if actual is not None else ""
    return "，".join(part for part in (amount, detail.get("purpose"), detail.get("category")) if part)


def payment_totals(payments: Iterable[FactView], identity: Identity) -> dict[str, dict[str, float]]:
    totals: defaultdict[str, dict[str, float]] = defaultdict(
        lambda: {"due_wan": 0.0, "paid_wan": 0.0, "unpaid_wan": 0.0}
    )
    for payment in payments:
        detail = payment.detail
        row = totals[detail["category"]]
        row["due_wan"] += detail.get("due", 0)
        # A loss-only payment counts towards public due and paid, but not public arrears.
        loss_only = identity == "open" and detail["unpaid"] <= detail.get("loss", 0) + 1e-6
        row["paid_wan"] += (detail.get("paid", 0) if loss_only else net_payment(detail)) + detail.get("prior_paid", 0)
        if not loss_only and detail["unpaid"] > 0:
            row["unpaid_wan"] += detail["unpaid"]
    return {
        category: {key: round(value, 2) for key, value in row.items()}
        for category, row in totals.items() if row["unpaid_wan"] > 1e-6
    }


class FactSelection(TypedDict, total=False):
    entity_id: UUID | list[UUID] | None
    kind: str | tuple[str, ...] | None
    date: Item | None


def in_month(detail: Item, date: Item) -> bool:
    return (detail["date"]["year"], detail["date"]["month"]) == (date["year"], date["month"])


def decree_people(decree: EntityView) -> list[str]:
    return [*decree.data.get("people", []), *([decree.data["handler"]] if decree.data.get("handler") else [])]


class Records:
    def __init__(self, ledger: Ledger, retain_opening: Callable[["Records"], bool] | None = None) -> None:
        self._ledger = ledger
        self._retain_opening = retain_opening

    def _opening(self, identity: Identity, *, snapshot: bool = False) -> Item | None:
        if identity != "emperor":
            return None
        query = MONTH_OPEN_QUERY if self._retain_opening and self._retain_opening(self) else CURRENT_OPENING
        if snapshot:
            query = query.add_columns(F.detail)
        return next(iter(self._ledger.read(query)), None)

    def _sources(
        self, identity: Identity, *, snapshot: bool = False, detail: Item | None = None, **selection: Any,
    ) -> tuple[Select[Any], Item | None]:
        opening = self._opening(identity, snapshot=snapshot)
        query = fact_sources(identity, cutoff=opening["position"] if opening else None)
        if detail:
            query = query.where(*queries.matching_details(F.detail, detail))
        return fact_selection(query, **selection), opening

    def opening_snapshot(self) -> tuple[EntityView, ...] | None:
        """Capture the emperor's entities only if no current opening exists; never write."""
        if self._ledger.read(CURRENT_OPENING):
            return None
        return tuple(entities(self._ledger, "emperor"))

    def treasury(self, *, live: bool = False) -> dict[str, int | float]:
        if not live and (opening := self._opening("emperor", snapshot=True)):
            if isinstance(frozen := opening["detail"].get("treasury"), dict):
                return dict(cast(dict[str, int | float], frozen))
        return self._balances(self.entities("open", kind="account", key=list(TREASURIES)))

    @staticmethod
    def _balances(accounts: Iterable[EntityView]) -> dict[str, int | float]:
        return {a.key: a.data["taels"] for a in accounts if a.key in TREASURIES and "taels" in a.data}

    def treasury_breakdown(self) -> Item | None:
        """Routine accounts close on date. Decrees in the same balance change land on movements_date."""
        latest = self._ledger.read(select(F.date, F.position).where(F.kind == "month_accounts").order_by(F.position.desc()).limit(2))
        if not latest:
            return None
        date = latest[0]["date"]
        category = F.detail["category"].as_string()
        amount = func.coalesce(F.detail["amount"].as_float(), F.detail["paid"].as_float())
        shortfall = F.detail["unpaid"].as_float() - func.coalesce(F.detail["loss"].as_float(), 0.0)
        # FACT_ROWS joins the owning entity, excluding the recipient's copy of each payment.
        accounts = (E.kind == "account") & E.key.in_(TREASURIES)
        provincial = (E.kind == "region") & (F.kind == "monthly_payment") & (category == "军饷") & (shortfall > 1e-6)
        flows = FACT_ROWS.order_by(None).where(accounts | provincial).with_only_columns(
            E.kind.label("owner"), E.key, F.kind, category.label("category"), func.sum(amount).label("total"),
            func.sum(shortfall).filter(F.kind == "monthly_payment", shortfall > 1e-6).label("unpaid"),
        ).group_by(E.kind, E.key, F.kind, category)
        # The previous close already included payments that landed in this month.
        if len(latest) > 1:
            flows = flows.where(F.position > latest[1]["position"])
        result: Item = {name: {"income": {}, "expense": {}, "unpaid": {}} for name in TREASURIES}
        for row in self._ledger.facts(kind=("monthly_income", "monthly_payment"), date=date, query=flows):
            if row["owner"] == "region":
                entries = result["国库"]["unpaid"]
                entries["各省军饷"] = entries.get("各省军饷", 0) + row["unpaid"]
                continue
            account = result[row["key"]]
            side = "income" if row["kind"] == "monthly_income" else "expense"
            account[side][row["category"]] = row["total"]
            if row["unpaid"]:
                account["unpaid"][row["category"]] = row["unpaid"]
        # Night translations precede the advance. Work and initial fund payments land after it.
        movements_date = date | next_month(date)
        movements = FACT_ROWS.order_by(None).where(accounts, _in_close(date, movements_date)).with_only_columns(E.key, F.kind, F.detail)
        for row in self._ledger.facts(kind=("changed", "received", "monthly_payment"), query=movements):
            if row["kind"] == "monthly_payment":
                delta = -row["detail"]["paid"]
            else:
                actual = row["detail"].get("actual", {})
                delta = (actual.get("taels", 0) if row["kind"] == "changed" else actual) / WAN
            side, label = ("income", "御批调入") if delta > 0 else ("expense", "御批拨款")
            entries = result[row["key"]][side]
            entries[label] = entries.get(label, 0) + abs(delta)
        for account in result.values():
            net = sum(account["income"].values()) - sum(account["expense"].values())
            for side, entries in account.items():
                account[side] = {k: value for k, v in entries.items() if (value := round(v, 2))}
            account["net"] = round(net, 2)
        return {"date": date, "movements_date": movements_date, **result}

    def reign_stats(self, *, desk_filled: bool | None = None) -> Item:
        disposition = F.detail["disposition"].as_string()
        stats = self._ledger.read(select(
            func.count().filter(F.kind == "advanced").label("months"),
            func.count().filter(F.kind == "choice", or_(disposition.is_(None), disposition == "endorsed")).label("approved"),
            func.count().filter(F.kind == "choice", disposition == "held").label("held"),
            func.count().filter(F.kind == "choice", disposition == "returned").label("returned"),
            func.count().filter(F.kind == "ruled", disposition == "forced").label("forced"),
            select(func.count(E.id)).where(E.kind == "night").scalar_subquery().label("audiences"),
        ).where(F.kind.in_(("advanced", "choice", "ruled"))))[0]
        if desk_filled is None:
            desk_filled = self.game_over() is None or self.has_facts(
                None, "desk", date=self.calendar().data, detail={"section": "waiting"})
        return {**stats, "months": max(1, stats["months"] + int(desk_filled))}

    def era(self) -> Item:
        """The reign name in use, given beside the date to every model that writes."""
        return self.entities("audit", kind="world")[0].data["era"]

    def eras(self) -> list[Item]:
        """Every era put into use, in ledger order."""
        era = F.detail["actual"]["era"]
        rows = self._ledger.facts(kind=("opening_era", "changed"), query=FACT_ROWS.with_only_columns(era.label("era")).where(
            E.kind == "world", era["name"].as_string().is_not(None)))
        return [row["era"] for row in rows]

    def game_over(self) -> Item | None:
        data = self.entities("audit", kind="world")[0].data.get("game_over")
        return dict(cast(Item, data)) if isinstance(data, dict) else None

    def arrears_summary(self, date: Item, identity: Identity = "audit") -> Item:
        """Report treasury debts and visible salary shortfalls net of repayments."""
        sources, _ = self._sources(identity)
        treasury = (E.kind == "account") & (E.key == "国库")
        category = F.detail["category"].as_string()
        # Count final payments once, excluding transfers to provincial treasuries.
        payments = sources.where(
            F.kind == "monthly_payment", facts_in_month(previous_month(date)),
            (treasury & (category != "京运补")) | ((E.kind == "region") & (category == "军饷")),
        )
        monthly = payment_totals(project_facts(self._ledger, identity, payments), identity)
        accounts = self.entities(identity, kind="account")
        result: Item = {
            "treasury_wan": {k: round(v / WAN, 1) for k, v in self._balances(accounts).items()},
            "debt_taels": {a.key: debt for a in accounts if (debt := a.data.get("debt_taels"))},
            "unpaid_last_month_wan": {k: row["unpaid_wan"] for k, row in monthly.items() if row["unpaid_wan"]},
            "last_month_payments_wan": monthly,
            "army_arrears": self._army_arrears(identity),
            "provincial_fiscal": self._provincial_fiscal(identity),
        }
        if cuts := self._fiscal_cuts(date, identity):
            result["fiscal_cuts"] = cuts
        # Routine settlement uses the fiscal item's key as its category.
        shortfall = F.detail["unpaid"].as_float()
        salary = sources.where(or_(
            (F.kind == "monthly_payment") & treasury & (shortfall > 1e-6) & (
                (category == "官俸") | ((category == "官俸_base") & (F.detail["recipient"].as_string() == "官俸_base"))
            ),
            (F.kind == "received") & (E.kind == "fiscal") & (E.key == "官俸_base") & (F.detail["purpose"].as_string() == "补欠"),
        ))
        visible = visible_facts(identity, salary)
        totals = visible.where(visible.selected_columns.exposure == "full").order_by(None).with_only_columns(
            func.sum(shortfall).filter(F.kind == "monthly_payment").label("total"),
            func.count().filter(F.kind == "monthly_payment").label("months"),
            func.sum(F.detail["actual"].as_float()).filter(F.kind == "received").label("repaid"),
        )
        row = self._ledger.read(totals, view_parameters(self._ledger, identity, history=salary))[0]
        remaining = (row["total"] or 0) - (row["repaid"] or 0) / WAN
        if remaining > 1e-6:
            result["official_salary_arrears"] = {"total_wan": round(remaining, 2), "months": int(row["months"])}
        return result

    def _provincial_fiscal(self, identity: Identity) -> list[Item]:
        rows: list[Item] = []
        for region in self.entities(identity, kind="region"):
            if not settling_province(region):
                continue
            st = RegionFiscal.read(region).st
            amounts = {"store_wan": st.省库库银, "salary_arrears_wan": st.官俸欠, "stipend_arrears_wan": st.宗禄欠,
                       "meltage_pool_wan": st.C_地方截留, "embezzlement_pool_wan": st.C_中饱}
            if any(v > 0 for v in amounts.values()):
                rows.append({"region": region.key, **{k: round(v, 2) for k, v in amounts.items()}})
        return sorted(rows, key=lambda row: row["region"])

    def _fiscal_cuts(self, date: Item, identity: Identity) -> list[Item]:
        keys = [*RECURRING, *(expense_rate(k) for k in RECURRING if k != "建筑维护_base")]
        visible = self.entities(identity, kind="fiscal", key=keys)
        if not visible:
            return []
        # A redacted maintenance field must not look like a reduction to zero.
        visible += tuple(e for e in self.entities(identity, kind="building") if "maintenance" in e.data)
        current = {(e.kind, e.key): {"data": e.data} for e in visible}
        # Creation events are not Recorded facts. Fetch the save's initial values in one batch.
        events = self._ledger.sql.events_record_cls
        created = select(events.originator_id, events.originator_version, events.topic, events.state).where(
            events.originator_version == 1, events.originator_id.in_([e.id for e in visible if e.source]),
        )
        opening: dict[tuple[str, str], Item] = {}
        for row in self._ledger.scan(created):
            event = vars(self._ledger.events.mapper.to_domain_event(StoredEvent(**row)))
            opening[event["kind"], event["key"]] = {"data": event["data"]}
        cuts: list[Item] = []
        for key in RECURRING:
            pair = ("fiscal", key)
            if pair not in opening:
                continue
            if key != "建筑维护_base" and any(
                "value" not in current.get(("fiscal", k), {}).get("data", {}) for k in (key, expense_rate(key))
            ):
                continue
            baseline = obligation(pair, opening, active_policy(opening[pair]["data"], date))
            policy = active_policy(current[pair]["data"], date)
            amount = obligation(pair, current, policy) * (1 - policy.defer)
            if baseline > 0 and amount < baseline * 0.85:
                cuts.append({"item": key, "opening_wan": round(baseline, 2), "current_wan": round(amount, 2),
                             "cut_pct": round((baseline - amount) / baseline * 100, 1)})
        return cuts

    def _army_arrears(self, identity: Identity) -> list[Item]:
        armies: list[Item] = []
        for army in sorted(self.entities(identity, kind="army"), key=lambda e: e.data.get("arrears", 0), reverse=True):
            data = army.data
            arrears = data.get("arrears", 0)
            if payable_army(data) and arrears > 0:
                monthly = data.get("manpower", 0) * data["salary_rate"] / WAN
                months = arrears / monthly if monthly > 0 else None
                # Discard floating-point noise at one month before rounding for display.
                if identity == "open" and (months is None or round(months, 12) < 1):
                    continue
                armies.append({"army": army.key, "arrears_wan": round(arrears, 2),
                               "arrears_months": round(months, 1) if months is not None else None})
        return armies

    def calendar(self) -> EntityView:
        return EntityView.model_validate(calendar_row(self._ledger))

    def named(self, identity: Identity, kind: str, values: list[str]) -> tuple[Item, ...]:
        """Visible entries with their matching spellings for per-name feedback."""
        rows = named(self._ledger, kind, values, query=ENTITY_ROWS.with_only_columns(E.id, E.key, ALIASES))
        if identity == "audit" or not rows:
            return rows
        selection = E.id.in_([row["id"] for row in rows])
        parameters = view_parameters(self._ledger, identity, kind, targets=(
            ENTITY_ROWS.where(selection) if kind in ("incumbency", "decree") else None
        ))
        query = ENTITY_SOURCES[identity_key(identity)].where(selection).with_only_columns(E.id)
        visible = {row["id"] for row in self._ledger.scan(query, parameters)}
        return tuple(row for row in rows if row["id"] in visible)

    def resolve_office(self, identity: Identity, name: str) -> tuple[tuple[str, str], ...]:
        return self.resolve_offices(identity, {name}).get(name, ())

    def resolve_offices(self, identity: Identity, names: set[str]) -> dict[str, tuple[tuple[str, str], ...]]:
        pairs = {name: pair for name, matches in office_matches(self._ledger, names).items()
                 if (pair := office_resolution(matches)) is not None}
        if not pairs:
            return {}
        seats = {name: incumbency_record(pair, [])[0] for name, pair in pairs.items()}
        existing = {row["key"] for row in self._ledger.entities(
            kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.key).where(E.key.in_(list(seats.values()))))}

        def visible(kind: str, keys: set[str]) -> set[str]:
            return {row["key"] for row in self.named(identity, kind, sorted(keys))} if keys else set()

        opened = visible("incumbency", existing)
        resolved: dict[str, tuple[tuple[str, str], ...]] = {
            name: (("incumbency", key),) for name, key in seats.items() if key in opened}
        # A hidden seat must never fall back to the office definition.
        missing = {name: pairs[name] for name, key in seats.items() if key not in existing}
        offices = visible("office", {office for office, _ in missing.values()})
        places = visible("territory", {place for _, place in missing.values() if place})
        for name, (office, place) in missing.items():
            if office in offices:
                resolved[name] = (("office", office), ("territory", place)) if place in places else (("office", office),)
        return resolved

    def office_record(self, identity: Identity, key: str | list[str]) -> Item:
        records = list(self.office_records(identity, [key] if isinstance(key, str) else key))
        return records[0] if isinstance(key, str) or len(key) == 1 else {"offices": records}

    def office_records(
        self, identity: Identity, keys: list[str], *, office_view: Callable[[str], Iterable[EntityView]] | None = None,
        prepare: Callable[[Select[Any]], Select[Any]] | None = None,
    ) -> Generator[Item]:
        """Resolve each requested title as the reader reaches it."""
        visible_seats = partial(visible_appointments, self._ledger, identity)
        names = CATALOGUE_ROWS.with_only_columns(E.kind, E.key, ALIASES)
        for name in keys:
            matches = office_pairs(self._ledger, name)
            if not matches:
                query = matching_names(names.where(E.kind == "office"), [name])
                candidates = catalogue(self._ledger.read(prepare(query) if prepare else query))
                yield {"status": "office_not_found", "names_and_aliases": candidates or matching_offices(
                    names, name, ledger=self._ledger, prepare=prepare,
                )}
                continue
            if (pair := office_resolution(matches)) is None:
                yield office_feedback(self._ledger, matches, visible_seats)
                continue
            record_key, data = incumbency_record(pair, [])
            rows = self._ledger.entities(kind="incumbency", key=record_key, query=SEAT_ROWS.with_only_columns(E.id, E.key, standing(identity)))
            visible = visible_seats(rows)
            if rows and not visible:
                yield {"status": "not_found", "message": "未找到"}
                continue
            data = visible[0]["data"] if visible else data
            office = data["office"]
            yield {
                "status": "occupied" if data["holders"] else "acting" if data["acting"] else "vacant",
                "appointments": [{**data, "entity_id": str(visible[0]["id"]) if visible else None}],
                "entities": [e.model_dump(mode="json") for e in (
                    self.entities(identity, kind="office", key=office) if office_view is None else office_view(office)
                )], "facts": [],
            }

    def query(
        self, identity: Identity, kind: str | None = None,
        key: str | list[str] | None = None, date: Item | None = None,
        *, options: tuple[RecordScope, bool] | None = None,
    ) -> Item:
        """The model query contract, independent of Agent transport and deps."""
        scope, numeric = options or (RecordScope(), False)
        cursor = (scope.read or RecordCursor()).model_copy(update=scope.after.model_dump(exclude_unset=True) if scope.after else {})
        return RecordQuery(self, self._ledger, identity, self._sources(identity), numeric=numeric).run(
            kind, key, date, scope=scope, cursor=cursor,
        )

    def read_records(
        self, identity: Identity, kind: str | None = None,
        key: str | list[str] | None = None, date: Item | None = None,
        *, replay: bool = False,
    ) -> Item:
        """Full material shares one opening read and, for replay, one reconstruction."""
        keys = list(dict.fromkeys(key)) if isinstance(key, list) else [key] if key is not None else None
        selection = {k: v for k, v in {"kind": kind, "keys": keys, "date": date}.items() if v is not None}
        with self._ledger.reading(replay) as ledger:
            reader = Records(ledger, self._retain_opening)
            return reader._material(identity, selection)

    def _material(self, identity: Identity, selection: Item) -> Item:
        query, opening = self._sources(identity, snapshot=True, date=selection.pop("date", None))
        if "kind" in selection:
            query = query.where(E.kind == selection["kind"])
        if "keys" in selection:
            query = query.where(E.key.in_(selection["keys"]))
        return {
            "entities": [e.model_dump(mode="json") for e in entities(self._ledger, identity, selection, opening=opening)],
            "facts": [fact.model_dump(mode="json") for fact in project_facts(self._ledger, identity, query)],
        }

    def facts(
        self, identity: Identity, *, detail: Item | None = None, **selection: Unpack[FactSelection],
    ) -> tuple[FactView, ...]:
        if selection.get("entity_id") == [] or any(value == [] for value in (detail or {}).values()):
            return ()
        query, _ = self._sources(identity, **selection)
        query = query.where(*queries.matching_details(F.detail, detail or {}))
        return project_facts(self._ledger, identity, query)

    def has_facts(
        self, entity_id: UUID | None, kind: str | tuple[str, ...], *, date: Item | None,
        detail: Item | None = None,
    ) -> bool:
        return bool(self._ledger.facts(
            entity_id=entity_id, kind=kind, date=date,
            query=FACT_ROWS.with_only_columns(F.position).where(
                *queries.matching_details(F.detail, detail or {}),
            ).order_by(None).limit(1),
        ))

    def entities(
        self, identity: Identity, *,
        kind: str | None = None, key: str | list[str] | None = None,
        ids: list[UUID] | None = None,
    ) -> tuple[EntityView, ...]:
        if ids == []:
            return ()
        selection: Item = {k: v for k, v in {"kind": kind, "keys" if isinstance(key, list) else "key": key, "ids": ids}.items() if v is not None}
        return tuple(entities(self._ledger, identity, selection, opening=self._opening(identity, snapshot=True)))

    def arrivals(self, identity: Identity, date: Item) -> list[Item]:
        facts = project_facts(self._ledger, identity, FACT_ROWS.where(
            E.kind == "person", F.kind == "arrived", F.position > queries.advance(previous_month(date))))
        names = {row.id: row.key for row in self.entities(identity, ids=[f.entity_id for f in facts])}
        return [{"person": names[f.entity_id], "destination": f.detail["location"], "date": f.detail["date"]}
                for f in facts if f.entity_id in names]

    def capital_people(self) -> dict[str, tuple[UUID, bool]]:
        rows = self._ledger.read(ENTITY_ROWS.with_only_columns(
            E.key, E.id, E.data["waiting_audience"].as_boolean().label("waiting"),
        ).where(
            E.kind == "person", E.data["location"].as_string() == CAPITAL,
            func.coalesce(E.data["transit_to"].as_string(), "") == "",
            func.coalesce(E.data["status"].as_string(), "active") == "active",
        ))
        return {r["key"]: (r["id"], bool(r["waiting"])) for r in rows}

    def waiting_audience(self) -> list[str]:
        return [name for name, (_, waiting) in self.capital_people().items() if waiting]

    def outer_seats(self) -> list[Item]:
        departments = ["内阁", "都察院", *(d + suffix for d in "吏户礼兵刑工" for suffix in ("部", "科"))]
        offices = self._ledger.read(ENTITY_ROWS.with_only_columns(E.key).where(
            E.kind == "office", E.data["department"].as_string().in_(departments)))
        names = [o["key"] for o in offices]
        seats = [r["data"] for r in self._ledger.read(ENTITY_ROWS.with_only_columns(E.data).where(
            E.kind == "incumbency", E.data["office"].as_string().in_(names)))]
        occupied = {s["office"] for s in seats}
        seats.extend({"office": name, "holders": [], "acting": []} for name in names
                     if name not in occupied and name.endswith(("尚书", "首辅", "都御史", "都给事中")))
        return seats

    def political_events_due(self, date: Item) -> list[Item]:
        due = self._ledger.entities(kind="historical_event", query=ENTITY_ROWS.where(
            E.data["category"].as_string() == "political",
            E.data["terminal_reason"].as_string().is_(None),
            tuple_(E.data["trigger_year"].as_integer(), E.data["trigger_month"].as_integer()) <= (date["year"], date["month"]),
        ))
        gates = {key for row in due for key in row["data"]["trigger_gate"]}
        names = {key.split(".")[1] for key in gates if key.startswith("character.")}
        wanted = [("person", name) for name in names]
        fiscal_keys = {key.split(".")[1] for key in gates if key.startswith("fiscal.")}
        bases = {key: f"{key.removesuffix('_rate')}_base" for key in fiscal_keys if key.endswith("_rate")}
        wanted.extend(("fiscal", key) for key in fiscal_keys.union(bases.values()))
        rows = self._ledger.read(ENTITY_ROWS.where(tuple_(E.kind, E.key).in_(wanted))) if wanted else ()
        seats = self._ledger.entities(
            kind="incumbency", query=SEAT_ROWS.where(HELD_BY), parameters={"appointed_people": list(names)},
        ) if names else ()
        appointed = {name for seat in seats for role in APPOINTMENT_ROLES for name in seat["data"][role]}
        values: Item = {}
        fiscal: dict[str, Item] = {}
        for row in rows:
            key, data = row["key"], row["data"]
            if row["kind"] == "person":
                values[f"character.{key}.status"] = data.get("status") or "active"
                values[f"character.{key}.has_office"] = "true" if key in appointed else "false"
            else:
                fiscal[key] = data
        for key in fiscal_keys:
            values[f"fiscal.{key}"] = float(fiscal[key]["value"])
            if key in bases and bases[key] in fiscal:
                values[f"fiscal.{key}"] *= active_policy(fiscal[bases[key]], date).factor

        def matches(key: str, condition: str) -> bool:
            op = condition[:2] if condition[1] == "=" else condition[0]
            target = condition[len(op):]
            compare = {"==": eq, "!=": ne, "<": lt, "<=": le, ">": gt, ">=": ge}[op]
            return compare(values[key], float(target) if key.startswith("fiscal.") else target)

        return [{"entity": row["key"], "data": row["data"]} for row in due
                if all(matches(key, condition) for key, condition in row["data"]["trigger_gate"].items())]

    def levies_due(self, date: Item) -> list[Item]:
        due = self._ledger.entities(kind="historical_event", query=ENTITY_ROWS.where(
            E.data["category"].as_string() == "fiscal_levy",
            E.data["trigger_year"].as_integer() == date["year"],
            E.data["trigger_month"].as_integer() == date["month"],
            E.data["terminal_reason"].as_string().is_(None),
        ))
        return [{"entity": row["key"], "data": row["data"]} for row in due]

    def in_force(self, decree: EntityView, date: Item, *, approved: bool, forced: bool = False) -> list[tuple[str, Item]]:
        """The marks owed with this verdict or forced ruling, never charging twice."""
        direct = forced or decree.data["interim"]
        if not approved and not direct:
            return []
        mode: LandingMode = "landed" if approved or forced else "attempted"
        existing = {f["kind"] for f in self._ledger.facts(entity_id=decree.id, kind=(mode, "interim"))}
        marks: list[tuple[str, Item]] = []
        if direct and "interim" not in existing:
            marks.append(("interim", {"text": decree.data["text"], "date": date}))
        if mode not in existing:
            marks.append((mode, {"date": date}))
        return marks

    def open_results(self, ids: list[UUID], date: Item) -> dict[UUID, list[Item]]:
        results: dict[UUID, list[Item]] = defaultdict(list)
        for row in landed(self._ledger, "open", list(map(str, ids)), date):
            results[UUID(row.pop("id"))].append(row)
        return results

    def active_affairs(self, closing: Item, done: set[UUID]) -> list[EntityView]:
        return [EntityView.model_validate(row) for row in self._ledger.read(
            queries.active_affairs(closing).where(E.id.not_in(done)))]

    def affair_material(self, affairs: Sequence[EntityView], date: Item) -> dict[UUID, Item]:
        if not affairs:
            return {}
        rows: dict[tuple[str, str], Item] = {("affair", a.key): {"id": a.id} for a in affairs}
        affair_funds(self._ledger, {a.key for a in affairs}, rows, [])
        first = select(F.date).where(F.entity_id == E.id).order_by(F.position).limit(1).scalar_subquery()
        query = select(E.id, E.key, first.label("started")).where(E.id.in_([a.id for a in affairs]))
        material: dict[UUID, Item] = {}
        for row in self._ledger.read(query):
            started = {k: row["started"][k] for k in ("year", "month")}
            elapsed = (date["year"] - started["year"]) * 12 + date["month"] - started["month"]
            material[row["id"]] = {"remaining_taels": float(rows["affair", row["key"]]["funds"]),
                                   "started": started, "months_open": max(0, elapsed)}
        return material

    def secret_orders(self, ids: list[UUID]) -> dict[UUID, EntityView]:
        """Only the original decree owns the handler, including on a continuing secret affair."""
        if not ids:
            return {}
        first = F.position.table.alias().c
        source = select(first.detail["origin_ref"].as_string()).where(first.entity_id == E.id).order_by(
            first.position).limit(1).correlate(E.id.table).scalar_subquery()
        refs = {r["id"]: UUID(r["origin"]) if r["kind"] == "affair" else r["id"] for r in self._ledger.read(
            ENTITY_ROWS.with_only_columns(E.id, E.kind, source.label("origin")).where(E.id.in_(ids)))
                if r["kind"] == "decree" or r["origin"]}
        orders = {d.id: d for d in self.entities("audit", kind="decree", ids=list(set(refs.values()))) if d.data["secret"]}
        return {item: orders[ref] for item, ref in refs.items() if ref in orders}

    def month_decrees(self, date: Item) -> list[EntityView]:
        return [EntityView.model_validate(row) for row in self._ledger.read(queries.month_decrees(date))]

    def month_facts(self, date: Item, kinds: tuple[str, ...]) -> tuple[FactView, ...]:
        """The month's own events in the order they were recorded."""
        return tuple(FactView(**row) for row in self._ledger.facts(
            kind=kinds, date=date, query=FACT_ROWS.order_by(None).order_by(F.position)))

    def item_facts(self, identity: Identity, item: UUID, months: Sequence[Item]) -> tuple[FactView, ...]:
        """An affair's own history and the results of this item, not siblings of the same order."""
        return project_facts(self._ledger, identity, FACT_ROWS.where(
            F.kind.in_(("changed", "received", "reported", "secret_report")),
            or_(F.detail["item_id"].as_string() == str(item), (E.kind == "affair") & (F.entity_id == item), F.affair_id == item.hex),
            or_(*(facts_in_month(month) for month in months)),
        ))

    def recent(
        self, identity: Identity, ids: list[UUID], months: Sequence[Item],
        *, landed: set[tuple[str, str]] | None = None,
    ) -> tuple[tuple[EntityView, ...], dict[UUID, list[Item]]]:
        """Entities as they stand, and what their history says of these months."""
        recent: dict[UUID, list[Item]] = defaultdict(list)
        if ids:
            for fact in project_facts(self._ledger, identity, FACT_ROWS.where(
                F.entity_id.in_(ids), F.kind.in_(tuple(RECENT_KINDS)), or_(*(facts_in_month(month) for month in months)),
            )):
                # The last month includes every visible result of each landed item and event type.
                if landed and (fact.detail.get("item_id"), fact.kind) in landed and in_month(fact.detail, months[-1]):
                    continue
                text = fact.detail.get("text") or ""
                if fact.kind == "received" and not text.strip():
                    text = receipt_text(fact.detail)
                if text.strip():
                    date: Item = fact.detail.get("date") or {}
                    month = date.get("month")
                    recent[fact.entity_id].append({
                        "kind": RECENT_KINDS[fact.kind], "text": text, **({"month": month} if month is not None else {}),
                    })
        return self.entities(identity, ids=ids), recent

    def decree_events(self, decrees: list[UUID], date: Item) -> dict[UUID, dict[str, Item]]:
        events: dict[UUID, dict[str, Item]] = defaultdict(dict)
        if decrees:
            for event in self._ledger.facts(entity_id=decrees, kind=("decreed", "ruled", "deliberation", "endorsed")):
                if in_month(event["detail"], date):
                    events[event["entity_id"]][event["kind"]] = event
                elif event["kind"] == "deliberation":
                    events[event["entity_id"]]["prior"] = event
        return events

    def links(self, decrees: Sequence[EntityView]) -> dict[UUID, dict[UUID, tuple[str, str]]]:
        """The entities the ledger ties to each decree: people in its record, and whatever its landing changed."""
        if not decrees:
            return {}
        members: dict[UUID, list[str]] = {}
        for decree in decrees:
            if decree.id not in members:  # Several secret affairs can share one order.
                members[decree.id] = decree_people(decree)
        names = {name for group in members.values() for name in group}
        people = {row["key"]: row["id"] for row in self._ledger.entities(
            kind="person", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(E.key.in_(names)))}
        linked = {key: {people[name]: ("person", name) for name in group if name in people} for key, group in members.items()}
        origins = {str(key): key for key in members}
        origin = F.detail["origin_ref"].as_string()
        for row in self._ledger.read(FACT_ROWS.with_only_columns(
            F.entity_id, E.kind, E.key, origin.label("origin"),
        ).where(origin.in_(origins), E.kind != "decree").distinct()):
            linked[origins[row["origin"]]][row["entity_id"]] = row["kind"], row["key"]
        return linked

    def named_entities(self, pairs: Iterable[tuple[str, str]]) -> dict[UUID, tuple[str, str]]:
        wanted = list(pairs)
        return {row["id"]: (row["kind"], row["key"]) for row in self._ledger.read(
            ENTITY_ROWS.with_only_columns(E.id, E.kind, E.key).where(tuple_(E.kind, E.key).in_(wanted)),
        )} if wanted else {}

    def known_people(self, ids: list[UUID]) -> dict[UUID, list[str]]:
        query = select(E.id, known_people().label("people")).where(E.id.in_(ids))
        return {row["id"]: sorted(row["people"]) for row in self._ledger.read(query)} if ids else {}


def _in_close(closing: Item, following: Item) -> ColumnElement[bool]:
    """Cash between desks, including cargo dated to its actual arrival day."""
    day = F.date["day"].as_integer()
    cargo = F.detail["transfer_id"].as_string().is_not(None)
    work = F.detail["item_id"].as_string().is_not(None) | (F.kind == "monthly_payment")
    return or_(
        facts_in_month(closing) & ((cargo & (day > DESK_DAY)) | (~cargo & ~work)),
        facts_in_month(following) & ((cargo & (day <= DESK_DAY)) | (~cargo & work)),
    )
