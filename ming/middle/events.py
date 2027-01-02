"""Which historical events fall due, and what the engine's own bring (ADR 0014)."""

from operator import add, eq, ge, gt, le, lt, mul, ne

from ming.ledger import Item, Ledger
from ming.middle.declaration import Declaration
from ming.middle.money import active_policy
from ming.middle.travel import territory_regions
from ming.middle.view import EntityView, entities

COMPARE = {"==": eq, "!=": ne, "<": lt, "<=": le, ">=": ge, ">": gt}
EFFECT = {"+": add, "*": mul}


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
        elif key in bases:
            base = rows[bases[key]]
            values[key] = data["value"] * active_policy(base.data, date).factor
        else:
            values[key] = data[field]
    return values


def events_due(
    ledger: Ledger, date: Item, events: tuple[EntityView, ...], *, engine: bool = False,
) -> tuple[list[EntityView], list[EntityView]]:
    """The events that may happen now and what they turn on: the model's to decide, or the engine's."""
    pending = [e for e in events if e.data.get("auto_trigger", False) == engine
               and not e.data.get("terminal_state")
               and (e.data["trigger_year"], e.data["trigger_month"]) <= (date["year"], date["month"])
               and (e.data.get("open_window") or date["year"] <= e.data["trigger_end_year"])]
    gates = {key for e in pending for key in e.data["trigger_gate"]}
    related = {e.key: [*(key.rpartition(".")[0] for key in e.data["trigger_gate"]), *e.data.get("related", ())]
               for e in pending}
    refs = {ref for group in related.values() for ref in group}
    bases = {key: key.removesuffix("_rate.effective_rate") + "_base" for key in gates if key.endswith(".effective_rate")}
    refs.update(bases.values())
    rows = {f"{e.kind}.{e.key}": e for e in events}
    names = {ref.partition(".")[2] for ref in refs - rows.keys()}
    if names:
        rows.update((f"{e.kind}.{e.key}", e) for e in entities(ledger, "world", {"keys": sorted(names)}))
    values = gate_values(ledger, date, gates, rows, bases)
    due: list[EntityView] = []
    linked: dict[str, EntityView] = {}
    for event in pending:
        gate = event.data["trigger_gate"]
        if all(COMPARE[op](values[key], target) for key, (op, target) in gate.items()):
            due.append(event)
            linked.update((ref, rows[ref]) for ref in related[event.key])
    return due, list(linked.values())


def onset(ledger: Ledger, event: EntityView) -> Declaration:
    """An engine event declared as any month's facts are: it has happened, and what it did to each entity as it stands."""
    facts = [("historical_event", event.key, {"terminal_state": "已发"})]
    for ref, effects in event.data["effect_on_trigger"].items():
        kind, _, key = ref.partition(".")
        data = ledger.entities(kind=kind, key=key)[0]["data"]
        facts.append((kind, key, {field: max(0, round(EFFECT[op](data[field], by))) for field, (op, by) in effects.items()}))
    return Declaration.model_validate({"facts": [{
        "entity_type": kind, "entity": key, "create": False, "text": event.data["summary"],
        "changes": [{"field": field, "value": value} for field, value in changes.items()],
    } for kind, key, changes in facts]})
