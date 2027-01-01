"""Import authored world records; never infer titles from character prose."""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from ming.ledger import Entity, Item, Ledger
from ming.middle.appointments import incumbency_record
from ming.middle.declaration import StrictModel
from ming.middle.petitions import Petition, new_matter

type WritePetition = Callable[[Item, str, Petition], Item]

CONTENT = Path(__file__).resolve().parents[2] / "content"


def opening_template() -> Path:
    """Packaged builds carry their template; source runs use the local build."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "opening.sqlite"
    return Path.home() / ".ming" / "opening.sqlite"


def build_opening(written: WritePetition, content: Path = CONTENT, output: Path | None = None) -> Path:
    """Always rebuild, publishing only a closed, complete SQLite file."""
    output = output if output is not None else opening_template()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".opening-", dir=output.parent) as directory:
        path = Path(directory) / "opening.sqlite"
        ledger = Ledger(path)
        try:
            import_opening(ledger, content, written)
        finally:
            ledger.close()
        path.replace(output)
    return output


COLLECTIONS = [
    ("characters", "characters", "person", ("name",)),
    ("characters", "factions", "faction", ("name",)),
    ("regions", "regions", "region", ("name",)),
    ("buildings", "buildings", "building", ("name",)),
    ("armies", "armies", "army", ("name",)),
    ("powers", "powers", "power", ("name",)),
    ("classes", "classes", "class", ("region_id", "name")),
    ("relation_seed", "events", "relationship", ("origin",)),
    ("relation_seed", "summaries", "relationship_summary", ("source", "target")),
    ("opening", "accounts", "account", ("name",)),
    ("opening", "calendar", "calendar", ("id",)),
    ("opening", "world", "world", ("name",)),
    ("official_titles", "offices", "office", ("name",)),
    ("territories", "territories", "territory", ("name",)),
    ("fiscal_config", "items", "fiscal", ("key",)),
    ("events", "", "historical_event", ("title",)),
]

# The kinds a field's value may name; the opening files give ids of the first.
REFERENCES: dict[tuple[str, str], str | tuple[str, ...]] = {
    ("person", "location"): ("region", "territory"),
    ("person", "power_id"): "power",
    ("army", "station_region"): "region",
    ("army", "owner_power"): "power",
    ("army", "pay_account"): "account",
    ("fiscal", "account"): "account",
    ("building", "region_id"): "region",
    ("class", "region_id"): "region",
    ("region", "controlled_by"): "power",
    ("affair", "region"): "region",
}


def _set_opening_baseline(kind: str, record: Item) -> None:
    if kind == "region":
        if settle := record.get("fiscal", {}).get("settle"):
            settle["_meta"]["辽饷九厘基线"] = settle["p"]["三饷应征"]
        for key in ("hidden_land", "registered_land"):
            if key in record:
                record.setdefault("opening_" + key, record[key])


def import_opening(ledger: Ledger, content: Path, written: WritePetition) -> None:
    import networkx as nx

    entities: list[Entity] = []
    appointments: dict[tuple[str, str], list[str]] = {}
    names = {
        kind: {r["id"]: r["name"] for r in json.loads((content / f"{filename}.json").read_text())[filename]}
        for kind, filename in (("region", "regions"), ("power", "powers"))
    }
    for filename, collection, kind, fields in COLLECTIONS:
        path = content / f"{filename}.json"
        try:
            records = json.loads(path.read_text())
            classification: Item = records["external"] if kind == "office" else {}
            records = records[collection] if collection else records
        except (OSError, ValueError, KeyError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
        for index, record in enumerate(records):
            try:
                for (source, field), target in REFERENCES.items():
                    if source == kind and field in record:
                        ids = names.get(target if isinstance(target, str) else target[0], {})
                        record[field] = ids.get(record[field], record[field])
                if {"id", "name"} <= record.keys():
                    record["id"] = record["name"]
                _set_opening_baseline(kind, record)
                parts = [record[field] for field in fields]
                key = "·".join(p for p in parts if p) if kind == "class" else (
                    parts[0] if len(parts) == 1 else json.dumps(parts, ensure_ascii=False)
                )
                if kind == "office":
                    record["external"] = (record["name"] in classification["offices"]
                                          or record["department"] in classification["departments"])
                if kind == "person":
                    for appointment in record.pop("appointments"):
                        pair = appointment["office"], appointment["territory"]
                        appointments.setdefault(pair, []).append(key)
                entities.append(Entity(kind, key, f"{path.name}/{collection}", record))
            except (KeyError, TypeError) as exc:
                raise ValueError(f"{path}/{collection}[{index}]: {record!r}: {exc}") from exc
    for pair, holders in appointments.items():
        key, data = incumbency_record(pair, holders)
        entities.append(Entity("incumbency", key, "characters.json/appointments", data))
    graph = json.loads((content / "distance_graph.json").read_text())
    routes: nx.Graph[str] = nx.Graph()
    routes.add_nodes_from(graph["nodes"])
    routes.add_weighted_edges_from((e["from"], e["to"], e["cost"]) for e in graph["edges"])
    entities.extend(
        Entity("distance", names["region"][origin], "distance_graph.json", {
            names["region"][destination]: distance for destination, distance in distances.items()
        }) for origin, distances in nx.all_pairs_dijkstra_path_length(routes)
    )
    path = content / "minister_dossiers.json"
    try:
        dossiers = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    entities.extend(Entity("dossier", name, path.name, data) for name, data in dossiers.items())
    calendar = next(entity for entity in entities if entity.kind == "calendar")
    record_era(content, calendar, next(entity for entity in entities if entity.kind == "world"))
    record_news(content, calendar)
    record_matters(content, calendar, {(entity.kind, entity.key): entity for entity in entities}, written)
    ledger.commit(entities)


def record_era(content: Path, calendar: Entity, world: Entity) -> None:
    """The era the game opens in is the first event of the history later declarations add to."""
    era = {"era": json.loads((content / "opening.json").read_text())["era"]}
    world.record("opening_era", "", {"actual": era, "date": calendar.data}, era)


def record_news(content: Path, calendar: Entity) -> None:
    """No press opened the first month; its news comes with the world."""
    _, *news = (content / "opening_gazette.md").read_text().strip().split("\n\n")
    for text in news:
        calendar.record("desk", "", {
            "section": "world", "priority": "大事", "line": text, "detail": "", "text": text, "audience": "public", "date": calendar.data,
        })


class AuthoredPetition(Petition):
    signer: str


class AuthoredMatter(StrictModel):
    title: str
    # Where the matter comes from in the histories, or that it is the game's own; the ledger has no use for it.
    source: str
    about: list[tuple[str, str]]
    petitions: list[AuthoredPetition]


def record_matters(content: Path, calendar: Entity, entities: dict[tuple[str, str], Entity], written: WritePetition) -> None:
    """The three things the opening news leaves to the emperor lie on his first desk."""
    path = content / "opening.json"
    for record in json.loads(path.read_text())["matters"]:
        authored = AuthoredMatter.model_validate(record)
        named = [*authored.about, *(("person", petition.signer) for petition in authored.petitions)]
        if missing := [pair for pair in named if pair not in entities]:
            raise ValueError(f"{path}/matters/{authored.title}: not in the opening ledger: {missing}")
        matter = {**new_matter(authored.title, [p.signer for p in authored.petitions], "opening"),
                  "about": [list(pair) for pair in authored.about]}
        calendar.record("matter", "", {**matter, "date": calendar.data})
        for petition in authored.petitions:
            entities["person", petition.signer].record(
                "petition", "", {**written(matter, petition.signer, petition), "date": calendar.data})
