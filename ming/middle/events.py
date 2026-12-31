"""Historical material for the monthly world turn (ADR 0014)."""

from operator import eq, ge, le, lt, ne

from ming.ledger import Item, Ledger
from ming.middle.money import active_policy
from ming.middle.travel import territory_regions
from ming.middle.view import EntityView, entities

COMPARE = {"==": eq, "!=": ne, "<": lt, "<=": le, ">=": ge}


def gate_values(
    ledger: Ledger, date: Item, keys: set[str], rows: dict[str, EntityView], bases: dict[str, str],
) -> Item:
    places = {rows[key.removesuffix(".location")].data["location"] for key in keys if key.endswith(".location")}
    regions = territory_regions(ledger, places)
    values: Item = {}
    for key in keys:
        ref, _, field = key.rpartition(".")
        row = rows[ref]
        data = row.data
        if field == "has_office":
            values[key] = bool(data["appointments"])
        elif field == "location":
            place = data["location"]
            values[key] = None if data.get("transit_to") else regions.get(place, place)
        elif field == "status":
            values[key] = data.get("status") or "active"
        elif field == "terminal_state":
            values[key] = data.get(field)
        elif ref in bases:
            base = rows[bases[ref]]
            values[key] = data[field] * active_policy(base.data, date).factor
        else:
            values[key] = data[field]
    return values


def events_due(ledger: Ledger, date: Item, events: tuple[EntityView, ...]) -> tuple[list[Item], list[EntityView]]:
    pending = [e for e in events if e.data.get("category") != "fiscal_levy" and not e.data.get("auto_trigger")
               and not e.data.get("terminal_state")
               and (e.data["trigger_year"], e.data["trigger_month"]) <= (date["year"], date["month"])]
    gates = {key for e in pending for key in e.data["trigger_gate"]}
    related = {e.key: [*(key.rpartition(".")[0] for key in e.data["trigger_gate"]), *e.data.get("related", ())]
               for e in pending}
    refs = {ref for group in related.values() for ref in group}
    bases = {ref: ref.removesuffix("_rate") + "_base" for ref in refs if ref.startswith("fiscal.")}
    refs.update(bases.values())
    rows = {f"{e.kind}.{e.key}": e for e in events}
    names = {ref.partition(".")[2] for ref in refs - rows.keys()}
    if names:
        rows.update((f"{e.kind}.{e.key}", e) for e in entities(ledger, "world", {"keys": sorted(names)}))
    values = gate_values(ledger, date, gates, rows, bases)
    due: list[Item] = []
    linked: dict[str, EntityView] = {}
    for event in pending:
        gate = event.data["trigger_gate"]
        if all(COMPARE[op](values[key], target) for key, (op, target) in gate.items()):
            due.append({"entity": event.key, "history": event.data["summary"]})
            linked.update((ref, rows[ref]) for ref in related[event.key])
    return due, list(linked.values())
