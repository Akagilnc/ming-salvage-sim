"""Identity-specific structured read boundary; no summaries of model prose."""

from collections.abc import Generator, Iterable, Sequence
from contextlib import ExitStack, closing
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import JSON, Select, bindparam, case, func, literal, null, or_, select, true, type_coerce
from sqlalchemy.sql.base import ReadOnlyColumnCollection
from sqlalchemy.sql.elements import BindParameter, ColumnElement, KeyedColumnElement

from ming.ledger import Item, Ledger
from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS, FACT_ROWS, ENTITY_ORDER
from ming.middle.queries import first_origin, public_decree
from ming.middle.appointments import APPOINTMENT_ROLES, CATALOGUE_KINDS, held_by
from ming.middle.night import INITIAL_HALL, known_people, read_nights, witnessed_nights
from ming.middle.travel import travel_days

if TYPE_CHECKING:
    from ming.middle.record_pages import TextPage

# Emperor projection labels (status at person_projection; origin on decrees).
EMPEROR_ORIGIN = {"emperor": "御旨", "minister": "臣请"}
# The data fields an exposure shows; every other field stays in the ledger.
EXPOSED_FIELDS = {
    "decree": {"text", "origin", "people", "night_id", "secret", "turn", "endorsements", "interim"},
    "affair": {"status"},
    "world": {"era"},
    "treasury": {"name", "taels", "debt_taels"},
}
ACCOUNT_ACCESS = E.id.in_(bindparam("known_accounts", expanding=True))
READ_PEOPLE: BindParameter[str] = bindparam("read_people", [], expanding=True)
APPOINTED_PEOPLE: BindParameter[str] = bindparam("appointed_people", expanding=True)
HELD_BY = held_by(APPOINTED_PEOPLE)
APPOINTMENT_ACCESS = E.id.not_in(bindparam("hidden_seats", expanding=True))
EXCLUDE_SECRETS: BindParameter[bool] = bindparam("exclude_secrets", False)
READ_KIND: BindParameter[str] = bindparam("read_kind")
# The emperor's attendant reads the treasury page over his shoulder, what secret errands drew included, though not in a paper for all to read (#2246).
AT_PAGE = literal(INITIAL_HALL[0]).in_(READ_PEOPLE) & or_(E.data["department"].as_string() == "户部", E.key == "内库")
# Explicit reference-table reads are public, including their aliases and descriptions.
REFERENCE = E.kind.in_(CATALOGUE_KINDS)
CATALOGUE_ROWS = ENTITY_ROWS.where(REFERENCE)
# An affair link identifies the case, not a witness. Only explicit personal
# knowledge can add a second lookup target to a visible event.
PERSONAL = F.detail["audience"].as_string() == "personal"
MONTH_OPEN_QUERY = FACT_ROWS.with_only_columns(F.position).where(
    E.kind == "calendar", F.kind == "month_open",
).order_by(None).order_by(F.position.desc()).limit(1).correlate(None)

# "open" excludes private knowledge and what secret decrees brought.
PublicIdentity = Literal["emperor", "audit", "world", "open", "public"]


class Officials(BaseModel):
    people: list[str]
    exclude_secrets: bool = False
    drafting: Item | None = None


Identity = PublicIdentity | Officials

# ADR 0143: retain the canonical score bands in the independent rewrite.
CHARACTER_BANDS = {
    "loyalty": ("离心已显", "心志浮动", "大体守中", "颇知向背", "可托腹心"),
    "ability": ("才具浅薄", "才具有限", "堪当常务", "才具出众", "足任大事"),
    "integrity": ("操守多亏", "操守未稳", "操守平常", "操守清正", "清介可称"),
    "courage": ("临事易退", "多有顾忌", "进退审慎", "敢任其事", "临难不屈"),
    "identity": ("几乎不染党色", "党色较淡", "党色不显", "党色较深", "党色极深"),
    "intrigue": ("毫无城府", "心思疏浅", "善藏行迹", "机权深沉", "鬼蜮难测"),
    "imperial_prestige": ("威令未立", "威福旁落", "威令渐行", "威权深重", "威压朝野"),
}


def character_input(value: Any) -> Any:
    """Project structured axes and declaration endpoints, never model prose.

    Used only by mixed/player-facing calls; the ledger and pure-machine reads
    retain their numerical inputs, including world facts such as money and arms.
    """
    if isinstance(value, (list, tuple)):
        return [character_input(item) for item in cast(list[Any], value)]
    if not isinstance(value, dict):
        return value
    result = {
        key: character_input(item)
        for key, item in cast(Item, value).items()
    }
    fields = [(key, key) for key in CHARACTER_BANDS if key in result]
    if result.get("field") in CHARACTER_BANDS and "value" in result:
        fields.append(("value", result["field"]))
    for key, axis in fields:
        if type(result[key]) in (int, float):
            result[key] = CHARACTER_BANDS[axis][
                sum(int(result[key]) >= cutoff for cutoff in (20, 40, 60, 80))
            ]
    return result


class EntityView(BaseModel):
    id: UUID
    kind: str
    key: str
    source: str
    data: dict[str, Any]


class FactView(BaseModel):
    entity_id: UUID
    kind: str
    emperor_words: str
    detail: dict[str, Any]


def identity_key(identity: Identity) -> str:
    return "official" if isinstance(identity, Officials) else identity


def view_parameters(
    ledger: Ledger, identity: Identity, kind: str | None = None,
    *, targets: Select[Any] | Literal["root"] | None = None, history: Select[Any] | None = None,
) -> Item:
    """Prepare only permissions consumed by this selection, before projecting bodies."""
    parameters: Item = {
        "read_people": identity.people if isinstance(identity, Officials) else [],
        "exclude_secrets": identity.exclude_secrets if isinstance(identity, Officials) else False,
        "drafting": identity.drafting if isinstance(identity, Officials) else None,
        "read_kind": kind, "identity": identity_key(identity), "hidden_seats": set(),
        "known_decrees": [], "known_accounts": set(),
        "visible_changes": [], "hidden_changes": [],
    }
    if identity in ("audit", "world", "emperor"):
        return parameters
    # The root lists accounts regardless of balance access.
    if isinstance(targets, str):
        targets = ENTITY_ROWS
        accounts: list[Item] = []
    else:
        accounts = account_grants(ledger, parameters, targets, history)
    seats: list[ColumnElement[bool]] = []
    if targets is ENTITY_ROWS:
        seats.append(true())
    elif targets is not None and kind in (None, "incumbency"):
        seats.append(E.id.in_(targets.with_only_columns(E.id).order_by(None)))
    if accounts and targets is not ENTITY_ROWS:
        seats.append(E.id.in_({r["seat"] for r in accounts}))
    restricted = appointment_access(ledger, parameters, seats, targets, history)
    for row in accounts:
        readers = restricted.get(row["seat"], parameters["read_people"])
        if any(person in readers for role in APPOINTMENT_ROLES for person in row[role]):
            parameters["known_accounts"].add(row["id"])
    return parameters


def appointment_access(
    ledger: Ledger, parameters: Item, seats: list[ColumnElement[bool]],
    targets: Select[Any] | None = None, history: Select[Any] | None = None,
) -> dict[UUID, set[str]]:
    roles = ledger.read(CURRENT_ROLES.where(F.position.in_(LATEST_ROLES.where(or_(*seats)))), parameters) if seats else ()
    decrees = decree_access(ledger, parameters, roles, targets, history) if parameters["identity"] == "official" else {}
    # The hall can pool appointment knowledge. Only departmental accounts
    # require a holder who personally knows every current appointment.
    restricted: dict[UUID, set[str]] = {}
    for row in roles:
        seat = row["entity_id"]
        readers = row["handlers"]
        if row["decree"] is not None:
            if readers is None:
                readers = decrees.get(row["decree"], [])
            restricted.setdefault(seat, set(parameters["read_people"])).intersection_update(readers)
        if readers == []:
            parameters["hidden_seats"].add(seat)
            parameters["hidden_changes"].append(row["position"])
        else:
            parameters["visible_changes"].append(row["position"])
    return restricted


def decree_access(
    ledger: Ledger, parameters: Item, roles: Sequence[Item],
    targets: Select[Any] | None = None, history: Select[Any] | None = None,
) -> dict[UUID, list[str]]:
    """One row per decree used by this selection, including earlier changes of a seat."""
    kind = parameters["read_kind"]
    sources: list[ColumnElement[bool]] = []
    if targets is ENTITY_ROWS:
        sources.append(true())
    elif targets is not None and kind in (None, "decree"):
        sources.append(E.id.in_(targets.with_only_columns(E.id).order_by(None)))
    if history is not None and targets is not ENTITY_ROWS and kind in (None, "person", "incumbency", "decree"):
        refs = history.where(or_(
            (F.kind == "decreed") & (E.kind == "decree"), F.kind == "endorsed",
            (APPOINTMENT | (E.kind == "incumbency")) & ~DISCOVERED,
        )).with_only_columns(case((F.kind == "decreed", F.entity_id), (F.kind == "endorsed", ENDORSED), else_=SOURCE)).order_by(None)
        sources.append(E.id.in_(refs))
    if targets is not ENTITY_ROWS and (ids := {r["decree"] for r in roles if r["decree"] is not None and r["handlers"] is None}):
        sources.append(E.id.in_(ids))
    if not sources:
        return {}
    readers: dict[UUID, list[str]] = {}
    for row in ledger.scan(DECREE_READERS.where(or_(*sources)), parameters):
        # NULL denotes a public decree. [] means nobody here knows it.
        if row["people"] != []:
            parameters["known_decrees"].append(row["id"].hex)
            if roles:
                readers[row["id"]] = parameters["read_people"] if row["people"] is None else row["people"]
    return readers


def visible_appointments(ledger: Ledger, identity: Identity, rows: Sequence[Item]) -> Sequence[Item]:
    if not rows or identity in ("audit", "world", "emperor"):
        return rows
    targets = ENTITY_ROWS.where(E.id.in_([r["id"] for r in rows]))
    parameters = view_parameters(ledger, identity, "incumbency", targets=targets)
    return [r for r in rows if r["id"] not in parameters["hidden_seats"]]


# What anyone can see of a person.
PERSON_IN_SIGHT = (
    "name", "location", "status", "identity_description", "transit_to", "waiting_audience",
    "departure_date", "arrival_date", "travel_speed",
)
# What the whole court knows a man for (#2246). His wealth, his guilt and his own dossier stay with him.
REPUTE = (
    "faction", "identity", "power_id", "rank", "status_reason", "style", "personal_skills",
    "loyalty", "ability", "integrity", "courage", "intrigue",
)


def person_projection(dossier: Item, row: Item, identity: Identity, appointments: Iterable[Item], *, qualitative: bool = True) -> Item:
    """One current-office and character-material projection for UI and every model."""
    data = dict(row["data"])
    if identity == "audit":
        return data
    wealth = None if identity == "world" else data.pop("taels", None)
    if isinstance(identity, Officials):
        if row["key"] in identity.people:
            data.setdefault("seed_guilt", None)
            data["dossier"] = dossier
            if wealth is not None:
                data["taels_wan"] = round(wealth / WAN, 1)
        else:
            data = {k: v for k, v in data.items() if k in (*PERSON_IN_SIGHT, *REPUTE)}
        data = character_input(data) if qualitative else data
    elif identity not in ("world", "open"):
        data = {k: v for k, v in data.items() if k in PERSON_IN_SIGHT}
    if identity == "emperor":
        if data.get("status") in ("active", "offstage"):
            data.pop("status")
        elif data.get("status") == "dismissed":
            data["status"] = "罢官"
    data.pop("historical_office", None)
    data["appointments"] = [{**r["data"], "role": role}
                            for r in appointments for role in APPOINTMENT_ROLES
                            if row["key"] in r["data"][role]]
    if data["appointments"]:
        data.pop("identity_description", None)
    return data


def standing(identity: Identity) -> ColumnElement[Any]:
    """The data column every reading of an entity as it stands goes by."""
    return OPEN_DATA if identity == "open" else OFFICIAL_DATA if isinstance(identity, Officials) else E.data


WAN = 10_000
DEBT_PREFIX = "debt_taels:"


def display_units(row: Item, identity: Identity) -> Item:
    """Project cash and debts from actual movements, including balances on historical facts."""
    if row["kind"] == "distance" and identity != "audit":
        return {destination: travel_days(distance) for destination, distance in row["data"].items()}
    if "data" in row and row["kind"] != "account":
        return row["data"]
    result = (row["data"] if "data" in row else row["detail"]["changes"]).copy()
    postings = row.get("postings") or ()
    for own, key, cash, debt in postings:
        if not own and "taels" in result:
            result["taels"] -= cash
        if not own and key in result:
            result[key] -= debt
    if "detail" in row:
        return result
    if row["exposure"] == "account_name":
        result = {"name": row["key"], **{k: result[k] for own, k, *_ in postings if own and k}}
    if keys := [k for k in result if k.startswith(DEBT_PREFIX)]:
        result["debt_taels"] = {k.removeprefix(DEBT_PREFIX): v for k in keys if (v := result.pop(k)) > 0}
    return result


UNBORN = "尚未出生"


def hidden_from_emperor(identity: Identity, row: Item) -> bool:
    return identity == "emperor" and row["kind"] == "person" and UNBORN in row["data"].get("identity_description", "")


def emperor_roster_visible(kind: ColumnElement[Any], data: ColumnElement[Any]) -> ColumnElement[bool]:
    return or_(kind != "person", func.coalesce(func.instr(data["identity_description"].as_string(), UNBORN), 0) == 0)


def entities(
    ledger: Ledger, identity: Identity, selection: Item | None = None,
    *, opening: Item | Select[Any] | None = None, prepare: "TextPage | None" = None,
) -> Generator[EntityView]:
    selection = dict(selection or {})
    night_turns = selection.pop("night_turns", True)
    keys = selection.pop("keys", None)
    ids = selection.pop("ids", None)
    if isinstance(opening, dict):
        yield from (
            EntityView.model_validate(e)
            for e in opening["detail"]["entities"]
            if all(e[k] == v for k, v in selection.items())
            and (keys is None or e["key"] in keys)
            and (ids is None or UUID(e["id"]) in ids)
            and not hidden_from_emperor(identity, e)
        )
        return
    query = opening if isinstance(opening, Select) else ENTITY_ROWS
    query = query.where(query.selected_columns.kind == selection["kind"]) if selection.get("kind") is not None else query
    query = query.where(query.selected_columns.key == selection["key"]) if selection.get("key") is not None else query
    query = query.where(query.selected_columns.key.in_(keys)) if keys is not None else query
    query = query.where(query.selected_columns.id.in_(ids)) if ids is not None else query
    if isinstance(opening, Select):
        with closing(ledger.scan(prepare.clip(query) if prepare is not None else query)) as rows:
            yield from (
                EntityView.model_validate(prepare.entity(row, row) if prepare is not None else row)
                for row in rows if not hidden_from_emperor(identity, row)
            )
        return
    # Batch only projection dependencies. Delivery bodies remain lazy, so a
    # later page does not reread wide entities consumed by an earlier batch.
    parameters = view_parameters(ledger, identity, selection.get("kind"), targets=query)
    parameters["read_kind"] = selection.get("kind") or ("office" if prepare is not None else None)
    query = with_exposure(query, ENTITY_EXPOSURE[identity_key(identity)])
    query = query.with_only_columns(*(standing(identity) if c.key == "data" else c for c in query.selected_columns))
    query = query.add_columns(ACCOUNT_FLOWS) if identity == "open" or isinstance(identity, Officials) else query
    if prepare is None:
        rows = ledger.read(query, parameters)
    else:
        rows = ledger.read(query.where(E.kind.in_(("person", "faction", "night"))).with_only_columns(
            E.id, E.kind, E.key, query.selected_columns.exposure, case((E.kind == "night", E.data)).label("data"),
        ), view_parameters(ledger, identity)) if selection.get("kind") in (None, "person", "faction", "night") else ()
    people = [row["key"] for row in rows if row["kind"] == "person" and identity != "audit"]
    appointments = visible_appointments(ledger, identity, ledger.entities(
        kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.id, standing(identity)).where(HELD_BY),
        parameters={"appointed_people": people},
    )) if people else ()
    own: set[str] = set(identity.people) if isinstance(identity, Officials) else set()
    dossier_query = ENTITY_ROWS.where(E.kind == "dossier", E.key.in_(own.intersection(people)))
    dossiers = {r["key"]: r["data"] for r in ledger.read(dossier_query)} if prepare is None and own.intersection(people) else {}
    if prepare is not None and own.intersection(people):
        dossier_query = prepare.clip(dossier_query, True).subquery()
        query = query.add_columns(select(dossier_query.c.data).where(dossier_query.c.key == E.key).scalar_subquery().label("dossier"))
    factions: set[str] = {r["faction"] for r in ledger.entities(
        kind="person", query=ENTITY_ROWS.with_only_columns(E.data["faction"].as_string().label("faction")).where(E.key.in_(own)),
    )} if own and any(row["exposure"] == "faction" for row in rows) else set()
    nights = {night.id: night.presentation() for night in read_nights(
        ledger, [row for row in rows if row["exposure"] == "night"], include_turns=night_turns,
    )}
    with ExitStack() as stack:
        for original in (stack.enter_context(closing(ledger.scan(prepare.clip(query.params(**parameters))))) if prepare is not None else rows):
            if hidden_from_emperor(identity, original):
                continue
            row = dict(original)
            if row["kind"] == "person":
                row["data"] = person_projection(
                    prepare.whole("data", True, payload=(row["dossier"], row["dossier"],
                        cast(Select[Any], prepare.dossier_source).where(E.key == row["key"]),
                    )) if prepare is not None and row.get("dossier") is not None else dossiers.get(row["key"], {}),
                    row, identity, appointments, qualitative=prepare is None or prepare.numeric,
                )
            if identity not in ("audit", "world", "open"):
                if row["exposure"] == "faction" and row["key"] not in factions:
                    row["data"] = {"name": row["key"]}
                elif row["exposure"] == "night":
                    row["data"] = nights[row["id"]]
                elif row["exposure"] in EXPOSED_FIELDS:
                    row["data"] = {
                        k: EMPEROR_ORIGIN.get(cast(str, v), v) if identity == "emperor" and k == "origin" else v
                        for k, v in row["data"].items() if k.partition(":")[0] in EXPOSED_FIELDS[row["exposure"]]
                    }
            row["data"] = display_units(row, identity)
            yield EntityView.model_validate(prepare.entity(row, original) if prepare is not None else row)


# A secret origin restricts discoveries to the handler; for a personal
# discovery the handler must be the subject, not another reader in the room.
DISCOVERED = F.detail["discovered"].as_boolean().is_(True)
ORIGIN = E.id.table.alias("origin").c
PAST = F.position.table.alias("past").c
CASE = E.id.table.alias("case").c
SOURCE = func.replace(F.detail["origin_ref"].as_string(), "-", "")
ROLE, CHANGED = (func.json_each(fact.detail, "$.changes").table_valued("key") for fact in (F, PAST))
ENDORSED = func.replace(F.detail["decree_id"].as_string(), "-", "")
SECRET_MATTER = F.detail["secret"].as_boolean().is_(True)
APPOINTMENT = F.kind.in_(("appointed", "displaced"))
# While drafting, an earlier ruling on this desk neither issues a new order for this reader
# nor makes a previously private order public. Those already in the know still know it.
DRAFTING = bindparam("drafting", type_=JSON(none_as_null=True))
DECREE_READERS = select(E.id, case(
    (public_decree(E, F.date.is_distinct_from(DRAFTING)), None), else_=known_people(READ_PEOPLE),
).label("people")).where(
    E.kind == "decree", ~EXCLUDE_SECRETS | E.data["secret"].as_boolean().is_(False),
    or_(DRAFTING.is_(None), ~select(F.position).where(F.entity_id == E.id, F.kind == "decreed", F.date == DRAFTING).exists()),
)
SECRET_DECREE = (ORIGIN.kind == "decree") & ORIGIN.data["secret"].as_boolean().is_(True)
SECRET_ORIGIN = SECRET_DECREE & (ORIGIN.id == SOURCE)
# A secret decree's own record, what names it, and what came of it.
BY_SECRET = select(ORIGIN.id).where(SECRET_DECREE, ORIGIN.id.in_((F.entity_id, ENDORSED, SOURCE))).correlate(F.position.table).exists()
TOLD = F.detail["audience"].as_string().in_(("public", "official"))
OPENLY = or_(TOLD, select(ORIGIN.id).where(public_decree(ORIGIN), ORIGIN.id == SOURCE).correlate(F.position.table).exists())


def secret_born(entity: ReadOnlyColumnCollection[str, KeyedColumnElement[Any]]) -> ColumnElement[bool]:
    """A secret decree, or what one began: the entity's first fact came of it."""
    first = func.replace(first_origin(entity), "-", "")
    return (entity.source == "") & select(ORIGIN.id).where(
        SECRET_DECREE, ORIGIN.id.in_((entity.id, first)),
    ).correlate(entity.id.table).exists()


def unopened(entity: ReadOnlyColumnCollection[str, KeyedColumnElement[Any]]) -> ColumnElement[bool]:
    """It stays with the decree, but for word that goes round and what an open decree does about it."""
    return secret_born(entity) & ~select(F.position).where(
        F.entity_id == entity.id, OPENLY, ~BY_SECRET).correlate(entity.id.table).exists()


def names_secret(name: ColumnElement[Any]) -> ColumnElement[bool]:
    """A list or a payment that names a thing names what was begun in secret too (#2250)."""
    return select(CASE.id).where(CASE.kind.in_(("affair", "army", "building")), CASE.key == name, unopened(CASE)).exists()


FROM_SECRET = or_(
    SECRET_MATTER, BY_SECRET,
    F.kind.in_(("monthly_payment", "monthly_income")) & names_secret(
        func.coalesce(F.detail["recipient"].as_string(), F.detail["source"].as_string())),
    select(CASE.id).where(CASE.id.in_((F.entity_id, F.affair_id)), secret_born(CASE)).correlate(F.position.table).exists() & OPENLY.is_not(True),
)
FIELD = func.json_each(E.data).table_valued("key")


def written_in_secret(field: ColumnElement[str]) -> ColumnElement[bool]:
    """What last wrote the field is not open."""
    secret = select(FROM_SECRET).where(F.position == PAST.position).correlate(PAST.position.table).scalar_subquery()
    return select(secret).select_from(PAST.position.table.join(CHANGED, true())).where(
        PAST.entity_id == E.id, CHANGED.c.key == field,
    ).order_by(PAST.position.desc()).limit(1).correlate(E.id.table, FIELD).scalar_subquery().is_(True)


# An account's paying orders list everything it pays for, secret cases too; they are bookkeeping, and not open.
PAYING_ORDERS = ("payment_order", "army_order")
# Nights and the calendar hold the emperor's own words and the month's bookkeeping; only what was told of them is open.
OF_SECRET = or_(
    FROM_SECRET, E.kind.in_(("night", "calendar")) & TOLD.is_not(True),
    F.kind == "payment_order", *(func.json_type(F.detail, f"$.changes.{order}").is_not(None) for order in PAYING_ORDERS),
)
# Anything as it stands, less what was last written in secret; an affair's dues go with its grant.
# Outside paying orders, only balances change on accounts. They accumulate across writers.
OPEN_DATA = type_coerce(func.json_patch(E.data, select(func.json_group_object(FIELD.c.key, null())).where(
    FIELD.c.key.in_(PAYING_ORDERS) | (E.kind != "account") & written_in_secret(
        case((FIELD.c.key.in_(("arrears", "month_paid")), "monthly_funding"), else_=FIELD.c.key),
    ) & ~or_(*((E.kind == kind) & FIELD.c.key.in_(fields) for kind, fields in (
        ("person", PERSON_IN_SIGHT), ("incumbency", APPOINTMENT_ROLES),
    ))),
).correlate(E.id.table).scalar_subquery()), JSON).label("data")


def open_order(field: str) -> ColumnElement[Any]:
    """Whom a treasury pays, in order, less what was begun in secret (#2250)."""
    payee = func.json_each(E.data, f"$.{field}").table_valued("value", "type")
    case_named = payee.c.type == "object"
    order = select(func.json_group_array(case((case_named, func.json(payee.c.value)), else_=payee.c.value))).where(
        ~names_secret(case((case_named, func.json_extract(payee.c.value, "$.entity")), else_=payee.c.value)),
    ).correlate(E.id.table).scalar_subquery()
    return func.json(case((func.json_type(E.data, f"$.{field}").is_not(None), order)))


# His own record he knows whole; of another man, only what was not written in secret.
OFFICIAL_DATA = type_coerce(case(
    ((E.kind == "person") & E.key.not_in(READ_PEOPLE), OPEN_DATA),
    (E.kind == "account", func.json_patch(E.data, func.json_object(*(x for field in PAYING_ORDERS for x in (field, open_order(field)))))), else_=E.data,
), JSON).label("data")
HANDLER = ORIGIN.data["handler"].as_string()
CAN_DISCOVER = ~EXCLUDE_SECRETS & HANDLER.in_(READ_PEOPLE)
HANDLED = select(ORIGIN.id).where(SECRET_ORIGIN, CAN_DISCOVER).correlate(F.position.table).exists()
ACTUAL = F.detail["actual"]
CASH = case((F.kind == "received", ACTUAL.as_float()), else_=func.coalesce(ACTUAL["taels"].as_float(), -F.detail["paid"].as_float() * WAN, F.detail["amount"].as_float() * WAN, 0))
DEBT = func.coalesce(-F.detail["received"].as_float(), -ACTUAL["forgiven_taels"].as_float(), CASH)
GRANT_PAYMENT = (E.kind == "account") & (F.kind == "monthly_payment") & F.affair_id.is_not(None)
SECRET_POSTING = (E.kind == "account") & F.kind.in_(("changed", "received", "monthly_payment", "monthly_income")) & OF_SECRET
POSTINGS = FACT_ROWS.outerjoin(ROLE, ROLE.c.key.startswith(DEBT_PREFIX)).where(SECRET_POSTING).with_only_columns(
    F.entity_id, F.position, func.json_array(HANDLED | (AT_PAGE & ~EXCLUDE_SECRETS), ROLE.c.key, CASH, DEBT).label("flow"),
).order_by(None).subquery().c
FLOWS = select(func.json_group_array(func.json(POSTINGS.flow), type_=JSON)).where(POSTINGS.entity_id == E.id).correlate(E.id.table, F.position.table)
ACCOUNT_FLOWS = case((E.kind == "account", FLOWS.scalar_subquery())).label("postings")
PAST_FLOWS = FLOWS.where(POSTINGS.position <= F.position).scalar_subquery()

# Only the latest change of each role governs the current seat. Select the
# positions before checking secrecy: a later public change supersedes a secret one.
LATEST_ROLES = FACT_ROWS.join(ROLE, true()).where(
    E.kind == "incumbency", F.kind == "changed", ROLE.c.key.in_(APPOINTMENT_ROLES),
).with_only_columns(func.max(F.position)).group_by(F.entity_id, ROLE.c.key).order_by(None).correlate(None)
CURRENT_ROLES = FACT_ROWS.outerjoin(ORIGIN.id.table, SECRET_ORIGIN).with_only_columns(
    F.position, F.entity_id, ORIGIN.id.label("decree"),
    type_coerce(case((ORIGIN.id.is_not(None) & DISCOVERED, case(
        (CAN_DISCOVER, func.json_array(HANDLER)), else_=func.json_array(),
    ))), JSON).label("handlers"),
).order_by(None)


def account_grants(
    ledger: Ledger, parameters: Item, targets: Select[Any] | None, history: Select[Any] | None,
) -> list[Item]:
    if parameters["identity"] != "official" or parameters["read_kind"] not in (None, "account"):
        return []
    if targets is None:
        if history is None:
            return []
        ids = history.where(E.kind == "account", F.kind.in_(("changed", "received"))).with_only_columns(F.entity_id).order_by(None)
        targets = ENTITY_ROWS.where(E.id.in_(ids))
    factions = select(E.data["faction"].as_string()).where(E.kind == "person", E.key.in_(READ_PEOPLE)).correlate(None)
    readers = func.json_each(E.data["known_to"]).table_valued("value")
    independent = select(readers.c.value).where(or_(readers.c.value.in_(READ_PEOPLE), readers.c.value.in_(factions))).exists()
    accounts = targets.where(E.kind == "account").with_only_columns(
        E.id, independent.label("independent"), E.data["department"].as_string().label("department"),
    ).order_by(None).cte("accounts").prefix_with("MATERIALIZED").c
    office = E.id.table.alias().c
    seats = select(E.id.label("seat"), office.data["department"].as_string().label("department"),
                   *(E.data[role].label(role) for role in APPOINTMENT_ROLES)).join_from(
        E.id.table, office.id.table, (office.kind == "office") & (office.key == E.data["office"].as_string()),
    ).where(E.kind == "incumbency", held_by(READ_PEOPLE)).subquery().c
    grants = select(accounts.id, seats.seat, *(seats[role] for role in APPOINTMENT_ROLES)).outerjoin(
        seats.seat.table, ~accounts.independent & (accounts.department == seats.department),
    ).where(or_(accounts.independent, seats.seat.is_not(None)))
    dependent: list[Item] = []
    for row in ledger.scan(grants, parameters):
        if row["seat"] is None:
            parameters["known_accounts"].add(row["id"])
        else:
            dependent.append(row)
    return dependent


def entity_exposure(identity: Identity) -> ColumnElement[str]:
    if identity == "audit":
        return literal("full")
    if identity in ("world", "open"):
        shown = READ_KIND.is_not(None) | ~REFERENCE
        if identity == "open":
            shown &= APPOINTMENT_ACCESS & (E.kind != "night") & ~unopened(E)
        return case((shown, "full"))
    rules = [
        ((E.kind == "account") & ACCOUNT_ACCESS, "full"),
        (E.kind == "person", "person"),
        (E.kind == "calendar", "full"),
        (E.kind == "world", "world"),
        ((E.kind == "decree") & E.id.in_(VISIBLE_DECREES[identity_key(identity)]), "decree"),
    ]
    rules.append((READ_KIND.in_(CATALOGUE_KINDS) & REFERENCE, "full"))
    rules.insert(0, ((E.kind == "incumbency") & APPOINTMENT_ACCESS, "full"))
    if isinstance(identity, Officials):
        rules.append((WITNESSED_NIGHT, "night"))
        rules.extend((((E.kind == "account") & AT_PAGE, "treasury"), (E.kind == "account", "account_name")))
        rules.append((E.kind == "faction", "faction"))
    if identity == "emperor":
        rules.append((E.kind == "night", "night"))
        # ADR 0159 2026-12-09: only affairs not recorded as 往事, by name and status.
        rules.append(((E.kind == "affair") & E.data["status"].as_string().is_distinct_from("往事"), "affair"))
    return case(*rules)


def fact_exposure(identity: Identity) -> ColumnElement[str]:
    if identity == "audit":
        return literal("full")
    if identity == "world":
        return case((F.kind == "refused", None),
                    ((E.kind == "decree") & F.kind.in_(("deliberation", "petition")), "without_options"), else_="full")
    if identity == "open":
        # Only "full" may page the raw detail. Balances need projection before delivery.
        return case((or_(F.kind == "refused", PERSONAL, OF_SECRET), None),
                    ((E.kind == "account") & func.json_type(F.detail, "$.changes").is_not(None), "balance"), else_="full")
    known = VISIBLE_DECREES[identity_key(identity)]
    handled = literal(identity == "emperor")
    denied = literal(True)
    discovery = literal("hidden")
    if isinstance(identity, Officials):
        people = func.json_each(E.data["people"]).table_valued("value")
        handled = case(
            (E.data["secret"].as_boolean(), ~EXCLUDE_SECRETS & E.data["handler"].as_string().in_(READ_PEOPLE)),
            else_=select(people.c.value).where(people.c.value.in_(READ_PEOPLE)).exists(),
        )
        denied = ORIGIN.id.not_in(known)
        discovery = case(
            (CAN_DISCOVER.is_not(True), "hidden"),
            (PERSONAL, case((HANDLER == E.key, "personal"), else_="hidden")),
            else_="dated",
        )
    # A case link does not hide a physical consequence; where a secret errand wrote it, the state shows and the text does not.
    # Person-side decree links surface through the decree entity instead.
    rules: list[tuple[ColumnElement[bool], str]] = (
        [
            (
                (E.kind == "person")
                & E.key.in_(READ_PEOPLE)
                & (F.kind != "decreed")
                & ~(EXCLUDE_SECRETS & SECRET_MATTER),
                "dated",
            )
        ]
        if isinstance(identity, Officials)
        else []
    )
    told = TOLD if isinstance(identity, Officials) else F.detail["audience"].as_string().in_(("public",))
    rules.extend((((F.kind == "desk") & told, "dated"), (told, "text")))
    rules.extend(
        [
            ((F.kind == "decreed") & E.id.in_(known), "dated"),
            ((F.kind == "secret_report") & (E.kind == "decree") & handled, "dated"),
            ((F.kind == "endorsed") & ENDORSED.in_(known), "dated"),
            (
                (E.kind == "person")
                & F.kind.in_(
                    (
                        "changed",
                        "appointed",
                        "displaced",
                        "departed",
                        "arrived",
                        "audience_admitted",
                    )
                ),
                "dated",
            ),
        ]
    )
    if identity == "emperor":
        rules.append((F.kind == "interaction", "full"))
    # A secret errand's petition and its answer are the handler's own history, not the court's.
    rules.append((F.kind.in_(("petition", "choice")) & (literal(identity == "emperor") | ~SECRET_MATTER), "full"))
    if identity == "emperor":
        rules.append((F.kind == "unhandled", "empty"))
    if isinstance(identity, Officials):
        rules.append(((E.kind == "account") & F.kind.in_(("changed", "received")) & ACCOUNT_ACCESS, "text"))
    personal = (PERSONAL, case((E.key.in_(READ_PEOPLE), "personal")) if isinstance(identity, Officials) else None)
    ordinary = case(
        personal,
        ((E.kind == "incumbency") & F.kind.in_(("changed", "appointed", "displaced")), "dated"),
        *rules,
    )
    if identity == "emperor":
        return case((F.kind == "desk", "full"), else_=ordinary)
    # A secret decision is final, including denial. Only a missing decision
    # falls through to ordinary exposure. Seat changes are never personal.
    decision = case(
        (F.position.in_(bindparam("hidden_changes", expanding=True)), "hidden"),
        (F.position.in_(bindparam("visible_changes", expanding=True)), "dated"),
        (GRANT_PAYMENT, case((HANDLED, "full"))),
        (SECRET_POSTING & ~HANDLED, "hidden"),
        # What a secret errand wrote of a man is its handler's to know, marked as a finding or not (#2250).
        ((E.kind == "person") & (F.kind == "changed") & FROM_SECRET & TOLD.is_not(True) & PERSONAL.is_not(True) & ~HANDLED, "hidden"),
        (DISCOVERED, select(discovery).where(SECRET_ORIGIN).correlate(E.id.table, F.position.table).scalar_subquery()),
        (or_(E.kind == "incumbency", APPOINTMENT), select(case((denied, "hidden"))).where(
            SECRET_ORIGIN,
        ).correlate(F.position.table).scalar_subquery()),
    )
    return func.nullif(func.coalesce(decision, ordinary), "hidden")


def with_exposure(query: Select[Any], exposure: ColumnElement[str], *, visible_only: bool = True) -> Select[Any]:
    # SQLite expands a labelled expression again in WHERE. Bind its single
    # value as a row so filtering and projection read the same decision.
    decision = func.json_each(func.json_array(exposure)).table_valued("value")
    query = query.join(decision, true()).add_columns(decision.c.value.label("exposure"))
    return query.where(decision.c.value.is_not(None)) if visible_only else query


def fact_sources(identity: Identity, *, cutoff: int | None) -> Select[Any]:
    """One query for live controls and immutable facts at the opening cutoff."""
    query = FACT_ROWS
    if identity == "emperor" and cutoff is not None:
        live = F.kind == "interaction"
        query = query.where(or_(live, F.position < cutoff)).order_by(None).order_by(
            live, ENTITY_ORDER, F.position,
        )
    return query


def visible_facts(identity: Identity, query: Select[Any], *, indexed: bool = False) -> Select[Any]:
    if isinstance(identity, Officials) and identity.drafting:
        query = query.where(or_(F.kind.not_in(("petition", "choice", "endorsed")), F.date.is_distinct_from(DRAFTING)))
    query = with_exposure(query, FACT_EXPOSURE[identity_key(identity)])
    exposure = query.selected_columns.exposure
    link = case((exposure == "personal", F.affair_id)) if isinstance(identity, Officials) else literal(None)
    if indexed:
        return query.with_only_columns(
            F.position, F.entity_id, F.kind, ENTITY_ORDER.label("entity_order"), link.label("link"),
        ).order_by(None)
    if identity == "open":
        return query.add_columns(case((exposure == "balance", PAST_FLOWS)).label("postings"))
    if isinstance(identity, Officials):
        affair = E.id.table.alias().c
        query = query.add_columns(E.key.label("person"), select(affair.key).where(
            affair.id == link,
        ).correlate_except(affair.id.table).scalar_subquery().label("affair"))
    return query


def without_options(detail: Item) -> Item:
    return {k: v for k, v in detail.items() if k not in ("options", "dispositions")}


def project(identity: Identity, item: Item) -> FactView:
    """Project one row, shared by complete reads and demand-driven model pages."""
    detail = item["detail"]
    if item.get("postings"):
        detail = {**detail, "changes": display_units(item, identity)}
    if item["exposure"] == "without_options":
        detail = without_options(detail)
    elif identity not in ("audit", "world", "open"):
        if item["exposure"] in ("text", "dated", "personal"):
            detail = {
                # A choice keeps the chosen option's title as its one line.
                "text": detail["title"] if item["kind"] == "choice" else detail.get("text", ""),
                **{
                    k: v
                    for k, v in detail.items()
                    if item["exposure"] != "text"
                    and k in (
                        {"date", "office", "territory", "holders", "acting", "role"}
                        | ({"night_id"} if identity == "emperor" and item["kind"] == "audience_admitted" else set())
                        | ({"decree_id", "endorser", "form"} if item["kind"] == "endorsed" else set())
                    )
                },
            }
            if item.get("affair") is not None:
                detail.update(person=item["person"], affair=item["affair"])
            elif item["kind"] == "reported" and item["detail"].get("entity_type") == "affair":
                report = item["detail"]
                detail.update(affair=report["entity"], date=report["date"], audience=report["audience"])
        elif item["exposure"] == "empty":
            detail = {}
    return FactView.model_validate({**item, "detail": detail,
                                   "emperor_words": item["emperor_words"] if identity in ("audit", "world") else ""})


def project_facts(ledger: Ledger, identity: Identity, query: Select[Any]) -> tuple[FactView, ...]:
    parameters = view_parameters(ledger, identity, history=query)
    return tuple(project(identity, row) for row in ledger.scan(visible_facts(identity, query), parameters))


# Construct permission expressions once. Only parameter values vary at execution;
# correlated queries evaluate the current ledger, including same-say hall changes.
IDENTITIES: dict[str, Identity] = {
    key: cast(Identity, key) for key in ("audit", "world", "open", "emperor", "public")
}
IDENTITIES["official"] = Officials(people=[])
WITNESSED_NIGHT = E.id.in_(witnessed_nights(READ_PEOPLE, select(E.id)).correlate(None))
VISIBLE_DECREES = {
    key: select(query.cte("visible_decrees").prefix_with("MATERIALIZED"))
    for key, query in {
        "official": select(func.json_each(bindparam("known_decrees", type_=JSON)).table_valued("value").c.value),
        "public": select(E.id).where(public_decree()),
        "emperor": select(E.id).where(E.kind == "decree"),
    }.items()
}
ENTITY_EXPOSURE = {key: entity_exposure(identity) for key, identity in IDENTITIES.items()}
ENTITY_SOURCES = {key: with_exposure(ENTITY_ROWS, exposure) for key, exposure in ENTITY_EXPOSURE.items()}
FACT_EXPOSURE = {key: fact_exposure(identity) for key, identity in IDENTITIES.items()}
