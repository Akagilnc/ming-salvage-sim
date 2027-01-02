"""Recorded model boundary: native overrides selected only by the declared call name."""

import json
from contextlib import ExitStack, contextmanager
from collections import UserDict
from pathlib import Path
from shutil import copyfile, copytree

import pytest
from pydantic_ai import Agent
from pydantic_ai.models import override_allow_model_requests
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient

from ming.__main__ import main
from ming.audience import Audience, scene
from ming.month_steps.deliberation import Deliberations
from ming.month_steps.matters import Matters
from ming.month_steps.rumour import Rumour
from ming.month_steps.secrets import Secrets
from ming.month_steps.voices import Voices
from ming.month_steps.work import Works
from ming.month_steps.world import World
from ming.middle.court import Court
from ming.middle.opening import CONTENT
from ming.month_steps.petitions import build_opening
from ming.middle.invoke import Settings, configured_model
from ming.web import create_app
from tests.desk_models import WORLD_PROPOSAL, ToolScript, decree, matter, matters, ordered, works, worlds
from tests.recorded import CASH, GUANNING, GUOKU_ORDER, INVALID_RECORDING, RECORDED, RECORDED_REPLIES
from tests.test_court import configured_directory, replaying, seated

CALLS = {agent.name: agent for agent in (
    scene, Audience.translation, Deliberations.agent, Works.agent, Matters.agent,
    Voices.agent, World.agent, Secrets.agent, Rumour.agent,
)}
HISTORY_ACTIONS = {
    "month": ({"action": "month"},),
    "night": ({"action": "open"}, {"action": "dismiss"}),
}
PENDING = (
    matter("内库支应", ["郭允厚"], ("account", "内库")), matter("关宁欠饷", ["崔呈秀", "黄立极"], ("army", "关宁军 / 宁锦防线")),
)


class StepOverrides(UserDict):
    def __init__(self, stack):
        self.stack = stack
        super().__init__()

    def http(self, name, replies):
        from tests.test_channels import CHAT_MODEL, REPLIES, codex_response, install_codex
        patch = self.stack.enter_context(pytest.MonkeyPatch.context())
        patch.setitem(REPLIES, name, replies if callable(replies) else lambda _, script=iter(replies): next(script))
        install_codex(patch, codex_response)
        self.stack.enter_context(override_allow_model_requests(True))
        return configured_model(Settings(interface="chat", model=CHAT_MODEL, base_url="https://recording.test/v1"))

    def __setitem__(self, name, model):
        if name == "deliberation":
            model = seated(model)
        self.stack.enter_context(CALLS[name].override(model=model))
        if name == "work" and isinstance(script := getattr(getattr(model, "function", None), "__self__", None), ToolScript):
            tool = next(t.tools["declare"] for t in Works.agent.toolsets if hasattr(t, "tools") and "declare" in t.tools)
            original = tool.function_schema.function
            recorded: dict[str, list[dict]] = {}
            script._capture = True

            async def spy(ctx, items):
                result = await original(ctx, items)
                key = ctx.run_id
                if key not in recorded:
                    recorded[key] = []
                    script.results.append(recorded[key])
                recorded[key].append(result)
                return result

            patch = self.stack.enter_context(pytest.MonkeyPatch.context())
            patch.setattr(tool.function_schema, "function", spy)
        super().__setitem__(name, model)


@contextmanager
def recorded_steps(case=None, start=0):
    with override_allow_model_requests(False), ExitStack() as stack, pytest.MonkeyPatch.context() as patch:
        replies = StepOverrides(stack)
        for name, text in RECORDED_REPLIES.items():
            replies[name] = TestModel(call_tools=[], custom_output_text=text)
        replies["work"], replies["world"] = works(WORLD_PROPOSAL).model(), worlds().model()
        if case is not None:
            case = json.loads((RECORDED / f"night_{case}.json").read_text())
            replies["scene"] = replaying(
                [m for m in ModelMessagesTypeAdapter.validate_python(case["scene_responses"])
                 if isinstance(m, ModelResponse)] if "scene_responses" in case else
                [turn["scene"] for turn in case["turns"][start:]]
            )
            replies["NightDeclaration"] = replaying(case["replies"])
        if case is not None and "turns" in case:
            patch.setattr("ming.game.uuid4", iter(t["id"] for t in case["turns"][start:]).__next__)
        yield replies


@pytest.fixture
def steps(request):
    with recorded_steps(getattr(request, "param", None)) as replies:
        yield replies


@pytest.fixture(scope="session", autouse=True)
def opening_template_db(tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(home))
        patch.setenv("USERPROFILE", str(home))
        patch.setenv("CODEX_HOME", str(home / ".codex"))
        patch.setenv("GROK_HOME", str(home / ".grok"))
        yield build_opening()


# What these worlds start from, whatever the production opening says, with no standing payment terms. 万两 a month.
# An item named nowhere here is nothing, and a rate 100.
TERMS = {"剿饷_rate": 0, "练饷_rate": 0, "宗室禄米_rate": 55, "皇庄_base": 12, "矿税_base": 2, "织造_base": 3, "宫廷_base": 7, "内廷俸_base": 5,
         "妃嫔_base": 3, "central_taicang_human_loss_rate": 3, "central_taicang_sink_loss_rate": 2,
         "central_jingyun_human_loss_rate": 4, "central_jingyun_sink_loss_rate": 2}
QUOTAS = {"官俸_base": 6, "工程_base": 5, "抽分匠班银_base": 3, "马价银_base": 5, "盐税_base": 11, "盐税_rate": 100, "商税_base": 7,
          "蓟州年例_base": 12, "宣府年例_base": 10, "延绥年例_base": 4}
GARRISONS = {"京营": {"manpower": 85_000, "salary_rate": 1.0, "arrears": 21}, GUANNING: {"manpower": 72_000, "salary_rate": 2.0, "arrears": 60},
             "东江镇": {"manpower": 30_000, "salary_rate": 1.2, "arrears": 16},
             "西南土司兵": {"manpower": 24_000, "salary_rate": .8, "arrears": 4, "station_region": ""},
             "陕西边军": {"manpower": 42_000, "salary_rate": 1.4, "arrears": 25},
             "宣大边军": {"manpower": 100_000, "salary_rate": 1.5, "arrears": 30}}
GARRISON = {"manpower": 30_000, "salary_rate": 1, "arrears": 5}
# Land tax, surtaxes, and the land tax sent up; the shares lost to arrears, transit, graft and meltage; salaries and stipends due.
PROVINCES = {"北直隶 / 京师": (4, 3.694275, 5.2, .3, .02, .06, .16, 2, 0), "南直隶 / 南京": (30, 5.9535, 8.77, .18, .05, .08, .14, 4, 0),
             "浙江": (23, 3.5025, 3.53, .2, .05, .08, .15, 3, 0), "陕西": (5.0563, 2.1969011325, 0, .45, .07, .1, .18, 3, 4.07),
             "四川": (2.2652, 1.01120754225, .8427, .38, .07, .1, .18, 3, 0), "辽东 / 宁锦": (0,) * 9, "东江 / 皮岛": (0,) * 9}
PROVINCE = (12, 0, 0, .2, .05, .08, .15, 3, .79)  # Any other owes the capital nothing.
PEOPLE = {"魏忠贤": {"taels": 2_000_000}, "毛文龙": {"loyalty": 60},
          "杨嗣昌": {"location": "京师", "faction": "皇党", "appointments": [{"office": "户部郎中", "territory": ""}], "loyalty": 75, "ability": 80, "integrity": 58, "courage": 65, "identity": 80, "intrigue": 58}}
# Who sits where the tests look, whoever the opening seats there; an office of several keeps its others.
SEATS = {"郭允厚": ["户部尚书"], "崔呈秀": ["兵部尚书", "左都御史"], "来宗道": ["礼部尚书"], "张文郁": ["工部右侍郎"], "段国璋": ["户科都给事中"],
         "郭兴言": ["工科都给事中"], "许誉卿": ["兵科给事中"], "黄立极": ["内阁首辅", "内阁大学士"], "王体乾": ["司礼监掌印太监"]}
PEOPLE |= {name: {"location": "京师", "appointments": [{"office": office, "territory": ""} for office in offices]} for name, offices in SEATS.items()}
PEOPLE |= {"张延登": {"appointments": [{"office": "巡抚", "territory": "浙江"}]},
           "马如蛟": {"appointments": [{"office": "总兵官", "territory": "浙江"}, {"office": "巡抚", "territory": "延绥"}]}}
SEVERAL = ("内阁大学士", "兵科给事中")
GATES = {"person.毛文龙.loyalty": ["<", 65], "power.后金.military_strength": [">=", 1], "fiscal.辽饷_rate.value": ["<=", 100],
         "fiscal.宗室禄米_rate.effective_rate": ["<", 50]}
# A levy is proposed while there is none, and its end while there is one.
LEVIED = {"剿饷开征": {"fiscal.剿饷_rate.value": ["==", 0]}, "练饷开征": {"fiscal.练饷_rate.value": ["==", 0]}, "剿饷议停": {"fiscal.剿饷_rate.value": [">", 0]}}
# When the events these worlds reach fall due; any other, long after.
DUE = {"改元之诏": (1628, 1), "袁崇焕斩毛文龙": (1629, 6), "己巳之变：皇太极绕道入喜峰口": (1629, 11), "袁崇焕下狱": (1629, 12),
       "辽饷升至一分二厘": (1631, 1), "剿饷开征": (1637, 1), "练饷开征": (1639, 1), "剿饷议停": (1640, 1),
       "钱嘉征疏劾魏忠贤十大罪": (1627, 11), "阉党把持会推与厂卫掣肘": (1627, 12), "抄没魏党家产与东林请复": (1628, 1), "削宗禄引藩王抗疏": (1628, 1)}
# Li by road; any other is 3000.
ROADS = {("beizhili", "nanzhili"): 3445, ("beizhili", "shandong"): 900, ("beizhili", "shanxi"): 1200, ("beizhili", "liaodong"): 930,
         ("nanzhili", "jiangxi"): 730, ("shandong", "liaodong"): 500, ("shandong", "nanzhili"): 2545, ("shanxi", "shaanxi"): 1450,
         ("shanxi", "henan"): 380, ("jiangxi", "guangdong"): 3660, ("liaodong", "korea"): 2570, ("liaodong", "shenyang_liaoyang"): 770}


@contextmanager
def rewriting(content, name):
    path = content / f"{name}.json"
    book = json.loads(path.read_text())
    yield book
    path.write_text(json.dumps(book, ensure_ascii=False))


def settle_province(region, still):
    land, levies, sent, *shares, salaries, stipends = PROVINCES.get(region["name"], PROVINCE)
    levies, sent = (0, 0) if still else (levies, sent)
    settle = region["fiscal"]["settle"]
    settle["p"] = {"正赋应征": land, "三饷应征": levies, "起运定额": sent + levies, "Due": {"官俸": salaries, "宗禄": stipends},
                   **dict(zip(("逋赋率", "漂没率", "中饱率", "火耗率"), shares, strict=True))}
    settle["st"] = dict.fromkeys(settle["st"], 0)
    settle["_meta"].update(正赋起运基线=sent, 剿饷基线=levies / 2, 练饷基线=levies / 4)
    region.update(registered_land=5000, hidden_land=1800, public_support=40, unrest=40)


def settle_surroundings(content):
    taken = [seat for person in PEOPLE.values() for seat in person.get("appointments", []) if seat["office"] not in SEVERAL]
    with rewriting(content, "characters") as characters:
        for person in characters["characters"]:
            person["appointments"] = [seat for seat in person.get("appointments", []) if seat not in taken]
            person.update(PEOPLE.get(person["name"], {}))
    with rewriting(content, "events") as events:
        for event in events:
            event["trigger_year"], event["trigger_month"] = DUE.get(event["title"], (1644, 3))
            event["trigger_gate"].update({key: GATES[key] for key in GATES.keys() & event["trigger_gate"].keys()} | LEVIED.get(event["title"], {}))
    with rewriting(content, "distance_graph") as graph:
        for road in graph["edges"]:
            road["cost"] = ROADS.get((road["from"], road["to"]), 3000)


def opening_node(tmp_path_factory, variant=None):
    """A world with nothing on its first desk and its own figures, for whatever is not about the opening's own matters."""
    # In the still one nothing reaches the ministry but what a test sends it, and only the Ningyuan garrison draws on its 20万.
    directory = tmp_path_factory.mktemp("opening")
    content = copytree(CONTENT, directory / "content")
    with rewriting(content, "opening") as opening:
        opening["matters"] = []
        opening["era"] = {"name": "天启", "first_year": 1621}
        opening["accounts"] = [account for account in opening["accounts"] if account["name"] in CASH]
        cash = {"still": {"国库": 200_000}, "shortage": {}}.get(variant, CASH)
        for account in opening["accounts"]:
            account["taels"] = cash.get(account["name"], 0)
            account["payment_order"] = GUOKU_ORDER if account["name"] == "国库" else [
                item for item in account.get("payment_order", []) if item not in GUOKU_ORDER[1:]]
        opening["world"][0].update(imperial_prestige=100 if variant == "prestige" else 20, public_support=50)
        # The first press of a levy year's world opens its January.
        year, month = (variant - 1, 12) if isinstance(variant, int) else (1627, 10)
        opening["calendar"][0].update(year=year, month=month)
    settle_surroundings(content)
    with rewriting(content, "armies") as armies:
        for army in armies["armies"]:
            for term in [key for key in army if key.startswith("pay")]:
                del army[term]
            if "salary_rate" in army:
                army.update(GARRISONS.get(army["name"], GARRISON))
                if variant == "still" and army["name"] != GUANNING:
                    army.update(manpower=0, arrears=0)
    with rewriting(content, "regions") as regions:
        for region in regions["regions"]:
            region["fiscal"].update(salt_tax=int(region["name"] == "南直隶 / 南京"),
                                    commerce_tax={"南直隶 / 南京": 75, "朝鲜": 2}.get(region["name"], 0))
            # A levy year is about what every province is assessed, so its provinces stay as they are.
            if "settle" in region["fiscal"] and not isinstance(variant, int):
                settle_province(region, variant == "still")
    with rewriting(content, "fiscal_config") as config:
        values = TERMS | QUOTAS | {"shortage": {"官俸_base": 2000, "宫廷_base": 1000}, "still": dict.fromkeys(QUOTAS, 0),
                                   1640: {"剿饷_rate": 100}}.get(variant, {})
        for item in config["items"]:
            if item.get("account", "内库") != "内库" and item["key"] not in ("抽分匠班银_base", "马价银_base"):
                item["account"] = "国库"
            item["value"] = values.get(item["key"], 100 if item["key"].endswith("_rate") else 0)
            for term in ("payment_policy", "arrears", "to_account"):
                item.pop(term, None)
    # The only buildings standing, REPAIRS between them; the last three pay in, and not in the still world.
    with rewriting(content, "buildings") as buildings:
        buildings["buildings"] = [
            {"id": name, "region_id": "beizhili", "name": name, "category": "财政", "level": 5, "risk": 0,
             "condition": condition, "maintenance": maintenance, "output_metric": metric, "output_amount": amount}
            for name, condition, maintenance, metric, amount in [
                ("京营火器局", 55, .8, "", 0), ("京师常平仓", 48, 5, "民心", 2), ("皇家天佑金矿", 100, 0, "国库", 800),
                ("大明中央银行", 100, 0, "内库", 300), ("帝国航空", 100, 0, "皇威", 10)][:2 if variant == "still" else None]]
    template = build_opening(content, content / "opening.sqlite")
    court = Court.new_game(directory, template)
    court.close()
    return court.db_path


@pytest.fixture(scope="session")
def opening_desk(tmp_path_factory, opening_template_db):
    """The game as a player finds it, its own three matters waiting."""
    directory = tmp_path_factory.mktemp("opening")
    with TestClient(create_app(configured_directory(directory))) as client:
        save = client.post("/actions", json={"action": "new"}).json()["save"]
        fresh = client.get("/state").json()["game"]
        assert fresh["night"] is None
    return directory / save


def opening_fixture(variant=None):
    @pytest.fixture(scope="session")
    def node(tmp_path_factory, opening_template_db):
        return opening_node(tmp_path_factory, variant)
    return node


opening_default, opening_shortage, opening_still, opening_prestige, opening_1631, opening_1640 = map(
    opening_fixture, (None, "shortage", "still", "prestige", 1631, 1640))


@pytest.fixture
def opening_db(request):
    # Only selection is parameterized. Immutable resource nodes never lose their
    # session lifetime when pytest switches away from, then back to an input.
    return request.getfixturevalue({
        None: "opening_default", "shortage": "opening_shortage",
        "prestige": "opening_prestige", 1631: "opening_1631", 1640: "opening_1640",
    }[getattr(request, "param", None)])


@pytest.fixture(scope="session")
def first_night(opening_default, tmp_path_factory):
    return extend_history(
        opening_default, tmp_path_factory.mktemp("first-night"), ({"action": "open"},),
    )


@pytest.fixture(scope="session")
def spoken_night(first_night, tmp_path_factory):
    return extend_history(
        first_night,
        tmp_path_factory.mktemp("spoken-night"),
        ({"action": "say", "words": INVALID_RECORDING["emperor_words"]},),
    )


@pytest.fixture(scope="session")
def approved_night(first_night, tmp_path_factory):
    return declared_night(first_night, tmp_path_factory, "approved")


@pytest.fixture(scope="session")
def rejected_night(first_night, tmp_path_factory):
    path = tmp_path_factory.mktemp("rejected-night") / first_night.name
    copyfile(first_night, path)
    with (
        recorded_steps("approved") as replies,
        TestClient(create_app(configured_directory(path.parent))) as client,
    ):
        replies["deliberation"] = replaying(
            [(RECORDED / "deliberation_rejected.txt").read_text()]
        )
        client.post("/actions", json={"action": "load", "save": path.name})
        for words in json.loads((RECORDED / "night_approved.json").read_text())[
            "words"
        ]:
            client.post(
                "/actions", json={"action": "say", "words": words}
            ).raise_for_status()
        client.post("/actions", json={"action": "load", "save": path.name})
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["petitions"] == []
    return path


@pytest.fixture(scope="session")
def rejected_month(rejected_night, tmp_path_factory):
    return extend_history(
        rejected_night, tmp_path_factory.mktemp("rejected-month"),
        ({"action": "month"},), case="approved",
    )


def declared_night(source, tmp_path_factory, recording):
    case = json.loads((RECORDED / f"night_{recording}.json").read_text())
    return extend_history(
        source, tmp_path_factory.mktemp("declared-night"),
        [*({"action": "say", "words": words} for words in case["words"]), {"action": "dismiss"}],
        case=recording,
    )


@pytest.fixture(scope="session")
def payment_night(first_night, tmp_path_factory):
    return declared_night(first_night, tmp_path_factory, "payments")


@pytest.fixture(scope="session")
def county_night(first_night, tmp_path_factory):
    return declared_night(first_night, tmp_path_factory, "county")


@pytest.fixture(scope="session")
def secret_night(first_night, tmp_path_factory):
    case = json.loads((RECORDED / "night_secret.json").read_text())
    return extend_history(
        first_night,
        tmp_path_factory.mktemp("secret-night"),
        tuple({"action": "say", "words": words} for words in case["words"]),
        "secret",
    )


@pytest.fixture(scope="session")
def backing_offer(first_night, tmp_path_factory):
    case = json.loads((RECORDED / "night_endorsed.json").read_text())
    return extend_history(
        first_night, tmp_path_factory.mktemp("backing-offer"),
        [{"action": "say", "words": turn["emperor_words"]} for turn in case["turns"][:2]],
        case="endorsed",
    )


def finish_backing(backing_offer, tmp_path_factory, case):
    recording = json.loads((RECORDED / f"night_{case}.json").read_text())
    return extend_history(
        backing_offer, tmp_path_factory.mktemp(f"{case}-night"),
        [{"action": "say", "words": turn["emperor_words"]} for turn in recording["turns"][2:]],
        case=case, start=2,
    )


@pytest.fixture(scope="session")
def backed_night(backing_offer, tmp_path_factory):
    return finish_backing(backing_offer, tmp_path_factory, "endorsed")


@pytest.fixture(scope="session")
def double_backed_night(backing_offer, tmp_path_factory):
    return finish_backing(backing_offer, tmp_path_factory, "double")


def extend_history(source, directory, actions, case=None, start=0):
    path = directory / source.name
    copyfile(source, path)
    with recorded_steps(case, start) as replies, TestClient(create_app(configured_directory(directory))) as client:
        if case is None:
            replies["NightDeclaration"] = TestModel(
                call_tools=[],
                custom_output_text=(RECORDED / "night_empty.txt").read_text(),
            )
        client.post("/actions", json={"action": "load", "save": path.name})
        for action in actions:
            client.post("/actions", json=action).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
    return path


def funded_month(opening_db, tmp_path_factory, name, account):
    path = tmp_path_factory.mktemp("funded-month") / opening_db.name
    copyfile(opening_db, path)
    declaration = {"facts": [{
        "entity_type": "affair", "entity": name, "create": True,
        "changes": [{"field": "monthly_funding", "value": {"amount": 500000, "account": account}}],
        "text": "每月拨五十万两",
    }]}
    with recorded_steps() as replies, TestClient(create_app(configured_directory(path.parent))) as client:
        replies["NightDeclaration"] = TestModel(call_tools=[], custom_output_text=json.dumps({"decrees": [decree("每月拨五十万两。")]}))
        replies["work"] = ordered(declaration).model()
        client.post("/actions", json={"action": "load", "save": path.name}).raise_for_status()
        for action in ("open", "say", "dismiss", "month"):
            client.post("/actions", json={"action": action, "words": "就这样颁。"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert (state["date"]["month"], state["failure"]) == (11, None)
    return path


@pytest.fixture(scope="session")
def funded_affair(opening_default, tmp_path_factory):
    return funded_month(opening_default, tmp_path_factory, "陕西专款", "国库")


@pytest.fixture(scope="session")
def funded_army(opening_default, tmp_path_factory):
    return funded_month(opening_default, tmp_path_factory, "军饷", "国库")


@pytest.fixture(scope="session")
def funded_salary(opening_default, tmp_path_factory):
    return funded_month(opening_default, tmp_path_factory, "官俸_base", "国库")


@pytest.fixture(scope="session")
def funded_private_salary(opening_default, tmp_path_factory):
    return funded_month(opening_default, tmp_path_factory, "官俸_base", "内库")


@pytest.fixture(scope="session")
def pending_histories(request, tmp_path_factory):
    history = request.param
    actions = HISTORY_ACTIONS[history]
    node = request.getfixturevalue(
        "opening_default" if history == "month" else "first_night"
    )
    paths = {}
    for size, added in ((1, actions[-1:]), (2, actions), (4, actions * 2)):
        node = extend_history(node, tmp_path_factory.mktemp("history"), added)
        directory = tmp_path_factory.mktemp("pending-history")
        path = (
            extend_history(node, directory, HISTORY_ACTIONS["night"])
            if history == "month"
            else copyfile(node, directory / node.name)
        )
        with recorded_steps() as replies, TestClient(create_app(configured_directory(directory))) as client:
            replies["matters"] = matters(*PENDING)
            client.post("/actions", json={"action": "load", "save": path.name})
            client.post("/actions", json={"action": "month"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            client.post("/actions", json={"action": "load", "save": path.name})
            client.portal.call(client.app.state.web.game.drain)
            assert client.get("/state").json()["game"]["failure"] is None
        paths[size] = path
    return paths


@pytest.fixture
def game_db(request, tmp_path):
    # Sources are closed before copying; no live connection or WAL is shared.
    source = request.getfixturevalue(getattr(request, "param", "opening_db"))
    path = configured_directory(tmp_path) / source.name
    copyfile(source, path)
    return path


@pytest.fixture
def audit(capsys):
    def read(db: Path, *, identity: str = "audit", replay: bool = False):
        capsys.readouterr()
        main(
            [
                "read",
                "--db",
                str(db),
                "--identity",
                identity,
                *(["--replay"] if replay else []),
            ]
        )
        return json.loads(capsys.readouterr().out)

    return read


@pytest.fixture
def clock():
    waits = []

    async def sleep(delay):
        waits.append(delay)

    with Agent.using_sleep(sleep):
        yield waits
