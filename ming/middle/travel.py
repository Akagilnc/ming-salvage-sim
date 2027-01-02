"""Physical journey arithmetic; game months have thirty days (ADR 0163)."""

from collections.abc import Callable
from math import ceil

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Entity, Item, Ledger
from ming.middle.calendar import DESK_DAY
from ming.middle.declaration import Fact

SPEEDS = {"常速": 45, "加急": 85, "押运": 45}
CLEARED_JOURNEY = {
    "transit_to": "",
    "departure_date": None,
    "arrival_date": None,
    "travel_speed": None,
    "waiting_audience": False,
}


def journey_distances(ledger: Ledger, facts: list[Fact], existing: dict[tuple[str, str], Item]) -> dict[str, str]:
    """Load the mileage out of each origin's great region; return the region of every territory on these journeys.

    Only an earlier destination can also be an origin in this declaration.
    """
    moving: set[str] = set()
    origins: set[str] = set()
    destinations: set[str] = set()
    for fact in reversed(facts):
        if fact.entity_type == "person":
            for change in fact.changes:
                if change.field == "location":
                    if fact.entity in moving:
                        origins.add(change.value)
                    moving.add(fact.entity)
                    destinations.add(change.value)
    origins.update(place for name in moving if (place := existing["person", name]["data"].get("location")))
    if not origins:
        return {}
    regions = territory_regions(ledger, origins | destinations)
    load_distances(ledger, {regions.get(place, place) for place in origins}, existing)
    return regions


def territory_regions(ledger: Ledger, places: set[str]) -> dict[str, str]:
    return {row["key"]: row["region"] for row in ledger.entities(kind="territory", query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["region"].as_string().label("region"),
    ).where(E.key.in_(places)))} if places else {}


def load_distances(ledger: Ledger, origins: set[str], existing: dict[tuple[str, str], Item]) -> None:
    measured = origins.difference(key for kind, key in existing if kind == "distance")
    if measured:
        existing.update((("distance", row["key"]), row) for row in ledger.entities(
            kind="distance", query=ENTITY_ROWS.with_only_columns(E.key, E.data).where(E.key.in_(measured)),
        ))


def journey_route(
    existing: dict[tuple[str, str], Item], regions: dict[str, str], data: Item, changes: Item,
) -> tuple[str, float] | tuple[str, None] | None:
    """No departure is distinct from a departure with missing mileage; mileage is kept between great regions."""
    origin: str = data.get("location") or ""
    destination: str = changes.get("location", origin)
    # No one turns aside on the road, but an arrest ends the journey and he can be sent on.
    under_way = data.get("transit_to") and changes.get("status") in (None, "active")
    if not origin or under_way or destination == origin:
        return None
    return destination, existing.get(("distance", regions.get(origin, origin)), {}).get("data", {}).get(
        regions.get(destination, destination))


def silver_journey(source: str, destination: str, projected: dict[tuple[str, str], Item]) -> Item | None:
    distance = projected.get(("distance", source), {}).get("data", {}).get(destination)
    if source == destination or not distance:
        return None
    date = projected["calendar", "world"]["data"]
    departure = {"year": date["year"], "month": date["month"], "day": 1}
    arrival = arrival_date(departure, distance, "押运")
    if (arrival["year"], arrival["month"], arrival["day"]) <= (date["year"], date["month"], date.get("day", DESK_DAY)):
        return None
    return {"distance": distance, "transit_to": destination, "departure_date": departure,
            "arrival_date": arrival, "travel_speed": "押运"}


def move_person(
    person: Entity,
    changes: dict[str, object],
    route: tuple[str, float] | None,
    record: Callable[[Entity, str, Item, Item], None],
    date: Item,
) -> None:
    day = changes.pop("departure_day", None)
    pace = changes.pop("travel_speed", "常速")
    changes.pop("location", None)
    if route is not None:
        destination, distance = route
        departure = {"year": date["year"], "month": date["month"], "day": day}
        journey = {
            "transit_to": destination,
            "departure_date": departure,
            "arrival_date": arrival_date(departure, distance, str(pace)),
            "travel_speed": pace,
            "waiting_audience": False,
        }
        record(person, "departed", {"destination": destination, "distance": distance, **journey}, journey)
        # Setting out brings back only who was out of service; a prisoner or a coffin travels as it is.
        if person.data.get("status") in ("offstage", "dismissed"):
            changes.setdefault("status", "active")
    elif changes.get("status") not in (None, "active"):
        changes.update(CLEARED_JOURNEY)


def travel_days(distance: float) -> Item:
    """Derived values are read projections, never a second stored distance table."""
    return {
        "distance": distance,
        "days": {pace: distance / speed for pace, speed in SPEEDS.items()},
        "delivery_days": distance / 300,
        "deadline_days": distance / SPEEDS["常速"],
    }


def arrival_date(departure: Item, distance: float, pace: str) -> Item:
    """Round a partial travelling day up so arrival never precedes completion."""
    months, day = divmod(departure["day"] - 1 + ceil(travel_days(distance)["days"][pace]), 30)
    years, month = divmod(departure["month"] - 1 + months, 12)
    return {"year": departure["year"] + years, "month": month + 1, "day": day + 1}
