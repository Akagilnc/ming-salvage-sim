"""Medium tests (local SQLite): opening data crosses Court without normalization."""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ming.__main__ import main
from ming.middle.court import Court
from ming.middle.opening import CONTENT
from ming.web import create_app
from tests.desk_models import WORLD_PROPOSAL, choose_all, decree, matter, matters, works
from tests.test_court import configured_directory, fact, replaying
from tests.test_desk import lost_once, player
from tests.test_read_budget import measure_reads

__all__ = ["player"]



def test_opening_actors_have_person_records(opening_desk, audit):
    def data(file):
        return json.loads((CONTENT / f"{file}.json").read_text())

    entities = audit(opening_desk)["entities"]
    people = {e["key"] for e in entities if e["kind"] == "person"}
    actors = {name for e in entities if e["kind"] == "incumbency"
              for role in ("holders", "acting") for name in e["data"][role]}
    # Command labels include offices and collectives as well as personal names.
    commands = {name.removesuffix("等") for army in data("armies")["armies"]
                for field in ("commander", "controller") for name in army[field].split("、")}
    actors.update(commands - {
        "京营诸将", "山海关总兵", "宣大总督", "蓟镇总兵", "登莱巡抚", "陕西巡抚与边将",
        "南京守备", "福建巡抚与水师将领", "广东巡抚与水师将领", "各土司", "朝鲜备边司诸将",
        "兵部", "边镇", "南京兵部", "地方督抚", "后金汗廷", "察哈尔汗廷", "朝鲜朝廷", "自立",
    })
    for matter in data("opening")["matters"]:
        actors.update(p["signer"] for p in matter["petitions"])
        actors.update(name for kind, name in matter["about"] if kind == "person")
    for event in data("seed_events") + data("events"):
        actors.update(event.get("audiences", []))
        actors.update(ref.split(".")[1] for ref in [*event["trigger_gate"], *event.get("related", [])]
                      if ref.startswith("person."))
    for group in data("relation_seed").values():
        actors.update(row[end] for row in group for end in ("source", "target"))
    actors.update(data("minister_dossiers"))
    actors.update(power["leader"].partition("（")[0] for power in data("powers")["powers"])
    # Living individuals identified in prose only, including past cases and later events.
    actors.update({"吴襄", "熊文灿", "岳托", "李实", "王二", "钱千秋", "张国纪", "方震孺", "唐绍尧"})
    actors.difference_update({"皇帝", "崇祯帝", "杨涟", "藏巴汗与青海蒙古诸部", "后黎朝与郑阮诸权臣"})
    assert not actors - people


def assert_first_night_opens(path: Path) -> None:
    with TestClient(create_app(configured_directory(path.parent))) as client:
        client.post("/actions", json={"action": "load", "save": path.name}).raise_for_status()
        choose_all(client)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        assert client.get("/state").json()["game"]["night"]["closed"] is False


@pytest.mark.parametrize("entry", ["cli", "web"])
def test_new_game_imports_complete_world_records_and_separates_identities(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], entry: str, steps, audit,
) -> None:
    if entry == "cli":
        main(["new", "--directory", str(tmp_path)])
        path = Path(json.loads(capsys.readouterr().out)["db"])
        visible = audit(path, identity="emperor")["entities"]
    else:
        with TestClient(create_app(configured_directory(tmp_path))) as client:
            save = client.post("/actions", json={"action": "new"}).json()["save"]
            assert [item["name"] for item in client.get("/state").json()["saves"]] == [save]
            visible = client.get("/records").json()["entities"]
            path = tmp_path / save
    entities = audit(path)["entities"]
    # Pinyin keys between content records become the Chinese name they key.
    names = {
        r["id"]: r["name"]
        for filename in ("regions", "powers")
        for r in json.loads((CONTENT / f"{filename}.json").read_text())[filename]
    }

    def canonical(record: dict[str, object]) -> dict[str, object]:
        return {
            k: record["name"]
            if k == "id" and "name" in record
            else names.get(v, v)
            if isinstance(v, str)
            else v
            for k, v in record.items() if k != "appointments"
        }

    for filename, collection in [
        ("characters", "characters"),
        ("characters", "factions"),
        ("regions", "regions"),
        ("buildings", "buildings"),
        ("armies", "armies"),
        ("powers", "powers"),
        ("classes", "classes"),
        ("relation_seed", "events"),
        ("relation_seed", "summaries"),
        ("opening", "accounts"),
        ("opening", "calendar"),
        ("opening", "world"),
        ("official_titles", "offices"),
        ("territories", "territories"),
        ("fiscal_config", "items"),
    ]:
        source = f"{filename}.json/{collection}"
        expected = json.loads((CONTENT / f"{filename}.json").read_text())[collection]
        if collection == "world":
            expected[0]["era"] = {"name": "天启", "first_year": 1621}
        if collection == "regions":
            for region in expected:
                if settle := region.get("fiscal", {}).get("settle"):
                    settle["_meta"]["辽饷九厘基线"] = settle["p"]["三饷应征"]
                if "registered_land" in region:
                    region["opening_registered_land"] = region["registered_land"]
                if "hidden_land" in region:
                    region.setdefault("opening_hidden_land", region["hidden_land"])
        assert [{k: v for k, v in e["data"].items() if not (collection == "offices" and k == "external")}
                for e in entities if e["source"] == source] == [
            canonical(r) for r in expected
        ]
    assert [e["data"] for e in entities if e["kind"] == "historical_event"] == json.loads(
        (CONTENT / "events.json").read_text()
    )
    expected = {e["key"]: e["data"] for e in entities if e["kind"] == "distance"}
    assert {key: expected["北直隶 / 京师"][key] for key in
            ("山东", "陕西", "南直隶 / 南京", "广东", "辽东 / 宁锦")} == {
        "山东": 900, "陕西": 2650, "南直隶 / 南京": 3445, "广东": 7835, "辽东 / 宁锦": 930,
    }
    assert expected["山东"]["山东"] == 0
    assert expected["山东"]["北直隶 / 京师"] == 900
    dossiers = json.loads((CONTENT / "minister_dossiers.json").read_text())
    assert {e["key"]: e["data"] for e in entities if e["kind"] == "dossier"} == dossiers
    offices = {e["key"]: e["data"] for e in entities if e["kind"] == "office"}
    assert offices["巡抚"]["multiple"] is False
    assert offices["内阁大学士"]["multiple"] is True
    assert {offices[name]["external"] for name in ("巡抚", "知府", "卫指挥使")} == {True}
    assert {offices[name]["external"] for name in ("户部尚书", "南京户部尚书", "内阁大学士")} == {False}
    assert {e["kind"] for e in visible} == {"person", "calendar", "incumbency", "world"}
    assert [e["data"] for e in visible if e["kind"] == "world"] == [{"era": {"name": "天启", "first_year": 1621}}]
    shown = {e["key"]: e["data"] for e in visible if e["kind"] == "person"}
    visible_fields = {"name", "appointments", "location", "status", "identity_description", "transit_to", "waiting_audience", "departure_date", "arrival_date", "travel_speed"}
    assert all(set(data) <= visible_fields for data in shown.values())
    characters = {
        p["name"]: p
        for p in json.loads((CONTENT / "characters.json").read_text())["characters"]
    }
    assert shown.keys() == {name for name, p in characters.items() if "尚未出生" not in p.get("identity_description", "")}
    for name in ["史可法", "钱龙锡", "郭允厚"]:
        # status follows emperor projection (active/offstage hidden); covered by test_web labels.
        assert {k: v for k, v in shown[name].items() if k not in {"appointments", "identity_description", "status"}} == {
            k: v for k, v in canonical(characters[name]).items()
            if k in visible_fields - {"identity_description", "status"}
        }
        assert [{k: a[k] for k in ("office", "territory")} for a in shown[name]["appointments"]] == characters[name]["appointments"]
    assert "identity_description" not in shown["郭允厚"]
    assert "identity_description" in shown["史可法"]
    people = {e["key"]: e["data"] for e in entities if e["kind"] == "person"}
    assert people["毕自严"]["historical_office"] == {"office": "南京户部尚书", "territory": ""}
    assert people["孙传庭"]["historical_office"] == {"office": "吏部稽勋清吏司郎中", "territory": ""}
    territories = {e["key"] for e in entities if e["kind"] == "territory"}
    for person in people.values():
        if former := person.get("historical_office"):
            assert former["office"] in offices
            assert not former["territory"] or former["territory"] in territories
    assert all(shown[name]["appointments"] == [] for name in ("钱龙锡", "刘鸿训", "李标", "徐光启", "孙传庭", "毕自严"))
    # Whereabouts resolve on the ledger; the great region around the capital is not one.
    assert {person["location"] for person in people.values()} <= {
        e["key"] for e in entities if e["kind"] in {"region", "territory"}} - {"北直隶 / 京师"} | {""}
    assert {name: people[name]["location"] for name in ("黄立极", "孙承宗", "张凤翼", "吴甡")} == {
        "黄立极": "京师", "孙承宗": "安州高阳县", "张凤翼": "北直隶真定府", "吴甡": "京师",
    }
    assert shown["来宗道"]["appointments"] == [{"office": "礼部尚书", "territory": "", "holders": ["来宗道"], "acting": [], "role": "holders"}]
    assert [e["data"]["holders"] for e in entities if e["kind"] == "incumbency" and e["data"]["office"] == "礼部尚书"] == [["来宗道"]]
    assert {a["office"] for a in shown["黄立极"]["appointments"]} == {"内阁大学士", "内阁首辅"}
    assert offices["内阁首辅"]["multiple"] is False
    assert offices["内阁首辅"]["department"] == "内阁"
    assert all({a["office"] for a in shown[name]["appointments"]} <= {"内阁大学士", "中极殿大学士"} for name in ("施凤来", "张瑞图", "李国普"))
    assert shown["曾樱"]["appointments"] == [{"office": "知府", "territory": "南直隶常州府", "holders": ["曾樱"], "acting": [], "role": "holders"}]
    assert shown["卢象升"]["location"] == "北直隶大名府"
    assert shown["卢象升"]["appointments"] == [{"office": "知府", "territory": "北直隶大名府", "holders": ["卢象升"], "acting": [], "role": "holders"}]
    assert not any({"office", "office_type", "office_region", "appointments"} & e["data"].keys() for e in entities if e["kind"] == "person")
    court = Court(path)
    # What the capital knew when he came to the throne stands as last month's news.
    assert {(f.detail["section"], f.detail["audience"]) for f in court.read.facts("audit", kind="desk")} == {("world", "public")}
    assert {f.kind for f in court.read.facts("audit")} == {"desk", "matter", "opening_era", "petition"}
    assert audit(path, replay=True) == audit(path)
    court.close()
    assert_first_night_opens(path)


def test_cli_new_games_never_overwrite_and_missing_game_is_not_created(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], steps
) -> None:
    args = ["new", "--directory", str(tmp_path)]
    main(args)
    first = json.loads(capsys.readouterr().out)
    main(["read", "--db", first["db"], "--identity", "audit"])
    saved = json.loads(capsys.readouterr().out)
    main(["read", "--db", first["db"], "--identity", "audit", "--replay"])
    assert json.loads(capsys.readouterr().out) == saved
    main(args)
    second = json.loads(capsys.readouterr().out)
    assert first["db"] != second["db"]
    main(["read", "--db", first["db"], "--identity", "audit"])
    after = json.loads(capsys.readouterr().out)
    assert after["entities"] == saved["entities"]
    assert after["facts"] == saved["facts"]
    assert len(after["entities"]) > len(first["entities"])
    for petition in (f for f in after["facts"] if f["kind"] == "petition"):
        main(["choose", "--db", first["db"], "--backend", "claude-cli",
              "--petition", petition["detail"]["id"], "--option", "0"])
    capsys.readouterr()
    main(
        ["month", "--db", first["db"], "--backend", "claude-cli"]
    )
    month = json.loads(capsys.readouterr().out)
    assert month["date"]["month"] == 11
    main(["read", "--db", first["db"], "--identity", "audit"])
    live = json.loads(capsys.readouterr().out)
    for _ in range(2):
        with measure_reads() as reads:
            main(["read", "--db", first["db"], "--identity", "audit", "--replay"])
        replay = json.loads(capsys.readouterr().out)
        assert replay == live
        assert reads["entity_writes"] == len(live["entities"])
    for damage in ("missing", "extra"):
        corrupted = tmp_path / f"{damage}.sqlite"
        shutil.copyfile(first["db"], corrupted)
        with closing(sqlite3.connect(corrupted)) as connection, connection:
            connection.execute({
                "missing": "DELETE FROM facts WHERE position = (SELECT min(position) FROM facts)",
                "extra": "INSERT INTO facts SELECT (SELECT max(position) + 1 FROM facts), "
                         "entity_id, kind, date, emperor_words, detail FROM facts LIMIT 1",
            }[damage])
            connection.execute({
                "missing": "DELETE FROM entities WHERE rowid = (SELECT min(rowid) FROM entities)",
                "extra": "INSERT INTO entities SELECT lower(hex(randomblob(16))), "
                         "kind, key, source, data FROM entities LIMIT 1",
            }[damage])
            before = {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                      for table in ("ledger_events", "entities", "facts")}
        main(["read", "--db", str(corrupted), "--identity", "audit"])
        damaged = json.loads(capsys.readouterr().out)
        assert damaged["entities"] != live["entities"]
        assert damaged["facts"] != live["facts"]
        main(["read", "--db", str(corrupted), "--identity", "audit", "--replay"])
        assert json.loads(capsys.readouterr().out) == {**live, "db": str(corrupted)}
        with closing(sqlite3.connect(corrupted)) as connection:
            for table, rows in before.items():
                assert connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() == rows
    assert (
        next(e["data"]["month"] for e in replay["entities"] if e["kind"] == "calendar")
        == 11
    )
    absent = tmp_path / "absent.sqlite"
    with pytest.raises(FileNotFoundError):
        main(["read", "--db", str(absent)])
    assert not absent.exists()


def test_build_is_explicit_and_new_games_copy_the_last_successful_template(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str],
    opening_template_db: Path, audit,
) -> None:
    home = tmp_path / "home"
    template = home / ".ming" / "opening.sqlite"
    template.parent.mkdir(parents=True)
    shutil.copyfile(opening_template_db, template)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    content = shutil.copytree(CONTENT, tmp_path / "content")
    path = content / "opening.json"
    opening = json.loads(path.read_text())
    opening["calendar"][0]["year"] = 1628
    path.write_text(json.dumps(opening))
    games = tmp_path / "games"
    original = audit(template)
    previous_id = None
    for rebuild in (False, True, True):
        if rebuild:
            main(["build-opening", "--content", str(content)])
            capsys.readouterr()
        main(["new", "--directory", str(games)])
        court = Court(Path(json.loads(capsys.readouterr().out)["db"]))
        calendar = court.read.calendar()
        assert calendar.data["year"] == (1628 if rebuild else 1627)
        assert calendar.id != previous_id
        previous_id = calendar.id
        before_record = audit(template)
        court.record(calendar.id, [("observation", {"year": 1629})], {"year": 1629})
        assert court.read.calendar().data["year"] == 1629
        assert audit(template) == before_record
        court.close()
        if not rebuild:
            assert audit(template) == original
            main(["new", "--directory", str(games)])
            other = audit(Path(json.loads(capsys.readouterr().out)["db"]))
            assert next(
                e["data"]["year"] for e in other["entities"] if e["kind"] == "calendar"
            ) == 1627


@pytest.mark.usefixtures("steps")
@pytest.mark.parametrize("broken", ["json", "identity", "missing", "signer", "account"])
def test_bad_opening_data_leaves_no_partial_world(
    tmp_path: Path, broken: str, monkeypatch, opening_template_db: Path, audit,
) -> None:
    if broken == "missing":
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        games = tmp_path / "games"
        with pytest.raises(FileNotFoundError):
            main(["new", "--directory", str(games)])
        assert not games.exists()
        games.mkdir()
        with TestClient(create_app(configured_directory(games)), raise_server_exceptions=False) as client:
            response = client.post("/actions", json={"action": "new"})
            assert response.status_code == 503
            assert client.get("/state").json()["saves"] == []
        assert list(games.iterdir()) == [games / "settings.json"]
        return
    content = tmp_path / "content"
    content.mkdir()
    for file in [*CONTENT.glob("*.json"), CONTENT / "opening_gazette.md"]:
        shutil.copyfile(file, content / file.name)
    if broken == "json":
        (content / "armies.json").write_text("{")
    elif broken in ("signer", "account"):
        path = content / "opening.json"
        data = json.loads(path.read_text())
        if broken == "signer":
            data["matters"][0]["petitions"][0]["signer"] = "无此人"
        else:
            data["matters"][0]["about"].append(["account", "无此库"])
        path.write_text(json.dumps(data))
    else:
        path = content / "characters.json"
        data = json.loads(path.read_text())
        del data["characters"][50]["name"]
        path.write_text(json.dumps(data))
    template = tmp_path / "template.sqlite"
    shutil.copyfile(opening_template_db, template)
    original = audit(template)
    with pytest.raises(ValueError):
        main(["build-opening", "--content", str(content), "--output", str(template)])
    assert audit(template) == original
    assert list(tmp_path.glob("*.sqlite")) == [template]
    court = Court.new_game(tmp_path / "games", template)
    assert court.read.calendar().data["month"] == 10
    court.close()
    assert_first_night_opens(court.db_path)


def test_personal_wealth_visibility(game_db):
    with closing(Court(game_db)) as court:
        people = court.read.entities("audit", kind="person")
        assert all(type(p.data["taels"]) is int for p in people)
        for identity in ("audit", "world", "emperor", "open"):
            wei, = court.read.entities(identity, kind="person", key="魏忠贤")
            if identity in ("audit", "world"):
                assert wei.data["taels"] == 2_000_000
            else:
                assert "taels" not in wei.data


def test_records_thaw_when_desk_fills_before_rulings(player, steps):
    steps["matters"] = matters(matter("边饷", ["毕自严"]))
    steps["work"] = works(WORLD_PROPOSAL, ({"kind": "夜旨"}, {"facts": [
        fact("incumbency", "司礼监秉笔太监", holders=["曹化淳"]),
        fact("incumbency", "东厂提督", holders=["王承恩"]),
    ]})).model()
    steps["petition"] = lost_once(steps["petition"])
    names = ["魏忠贤", "曹化淳", "王承恩"]
    text = "罢魏忠贤，曹化淳掌秉笔，王承恩提督东厂。"
    player.night(facts=[fact("person", "毕自严", location="京师", departure_day=1)])
    assert player.settle()["failure"] is None
    # A failed background translation lands only after the month has opened.
    steps["NightDeclaration"] = replaying([ConnectionError(), json.dumps({"facts": [], "decrees": [decree(text, names)]})])
    for action in ("open", "say", "dismiss"):
        assert player.act(action, words="就这样颁。") == 204
    assert player.settle()["failure"]["action"] == "translation"

    def records():
        return {(e["kind"], e["key"]): e["data"] for e in player.client.get("/records").json()["entities"]}

    opening = records()
    assert opening["person", "毕自严"]["transit_to"] == "京师"
    assert not any(kind == "decree" for kind, _ in opening)
    stopped = player.press()
    assert stopped["failure"]["payload"]["type"] == "Silent" and not stopped["desk"]["filled"]
    read = player.client.app.state.web.game.court.read
    assert read.entities("audit", kind="person", key="毕自严")[0].data["location"] == "京师"
    assert records() == opening

    assert player.act("retry") == 204
    desk = player.settle()["desk"]
    assert desk["filled"] and not desk["closed"]
    current = records()
    assert {name: [a["office"] for a in current["person", name]["appointments"]] for name in names} == {
        "魏忠贤": [], "曹化淳": ["司礼监秉笔太监"], "王承恩": ["东厂提督"],
    }
    arrived = current["person", "毕自严"]
    assert (arrived["location"], arrived["transit_to"]) == ("京师", "")
    assert any(data["text"] == text for (kind, _), data in current.items() if kind == "decree")


def test_opening_disbursements():
    matters = json.loads((CONTENT / "opening.json").read_text())["matters"]
    assert [[o.get("cost_wan", {}) for p in m["petitions"] for o in p["options"]] for m in matters] == [
        [{"内库": 100}, {}, {}],
        [{"国库": 60}, {"国库": 30, "内库": 30}, {"国库": 20}],
        [{"国库": 30}, {}, {"国库": 10}],
    ]
