from collections import Counter
from contextlib import closing

import pytest

from tests.desk_models import decree, matter, matters, pin_store, works
from tests.test_court import fact, replaying
from tests.test_fiscal_conservation import transfer
from tests.test_desk import REJECTED, pay, player
from ming.month_steps.petitions import DELIBERATION_OPTIONS
from ming.middle.court import Court
from ming.middle.record_pages import RecordScope


def test_records_office_departments(player):
    book = player.client.get("/records").json()
    people = [e["data"] for e in book["entities"] if e["kind"] == "person"]
    appointments = [a for person in people for a in person["appointments"]]
    departments = book["office_departments"]
    assert set(departments) == {a["office"] for a in appointments}
    assert all(isinstance(value, str) for value in departments.values())
    assert departments["内阁首辅"] == departments["内阁大学士"] == "内阁"
    assert departments["户部尚书"] == "户部"
    assert departments["兵部尚书"] == "兵部"
    assert all(set(a) == {"office", "territory", "holders", "acting", "role"} for a in appointments)
    assert all(not {"loyalty", "taels", "dossier"}.intersection(person) for person in people)

    game = player.client.app.state.web.game
    calendar = game.court.read.calendar()
    game.interaction("month", "accepted", {"date": calendar.data}, calendar=calendar)
    assert game.court.read.opening_snapshot() is None
    assert player.client.get("/records").json()["office_departments"] == departments


def test_waiting_badges_follow_admissions_after_month_snapshot(player):
    court = player.client.app.state.web.game.court
    calendar = court.read.calendar()
    court.record(("person", "郭允厚"), [("changed", {})], {"waiting_audience": True})
    court.record(calendar.id, [("desk", {
        "section": "waiting", "waiting_people": ["崔呈秀", "黄立极"], "line": "崔呈秀、黄立极候见。", "date": calendar.data,
    })])
    court.record(calendar.id, [("month_open", {
        "date": calendar.data, "entities": [e.model_dump(mode="json") for e in court.read.opening_snapshot()],
    })])
    assert set(player.state["waiting_people"]) == {"郭允厚", "崔呈秀", "黄立极"}
    for name, remaining in [("崔呈秀", {"郭允厚", "黄立极"}), ("郭允厚", {"黄立极"})]:
        assert player.act("open") == 204
        result, changed = court.set_hall(court.latest_night().id, [name], [])
        assert result.ok and changed
        assert set(player.state["waiting_people"]) == remaining
        assert player.act("dismiss") == 204
        assert set(player.settle()["waiting_people"]) == remaining


def test_emperor_roster(game_db):
    with closing(Court(game_db)) as court:
        court.record(("person", "郭允厚"), [("changed", {})], {"status": "offstage"})
        court.record(("person", "福临"), [("changed", {})], {"status": "active"})
        fulin, = court.read.entities("audit", kind="person", key="福临")
        assert "尚未出生" in fulin.data["identity_description"]

        def check_roster():
            people = court.read.entities("emperor", kind="person")
            shown = {p.key: p.data for p in people}
            assert shown["郭允厚"]["appointments"]
            assert "毕自严" in shown
            assert "福临" not in shown
            page = court.read.query("emperor", "person")
            keys = {row["key"] for row in page["catalogue"]}
            while "next" in page:
                scope = RecordScope(after=page["next"])
                page = court.read.query("emperor", "person", options=(scope, False))
                keys.update(row["key"] for row in page["catalogue"])
            assert "毕自严" in keys
            assert "福临" not in keys
            assert court.read.query("emperor", "person", ["福临"]) == {"status": "not_found"}
            mixed = court.read.query("emperor", "person", ["毕自严", "福临"])
            assert mixed == court.read.query("emperor", "person", ["毕自严", "不存在的人"])
            result = court.read.query("emperor", "person", ["毕自严"])
            assert [person["key"] for person in result["entities"]] == ["毕自严"]
            assert all(word not in p.data.get("identity_description", "") for p in people
                       for word in ("潜在", "尚未出生"))

        check_roster()
        # Simulate an older month_open that still contains the unborn person.
        calendar = court.read.calendar()
        snapshot = court.read.opening_snapshot()
        assert snapshot is not None
        court.record(calendar.id, [("month_open", {
            "date": calendar.data, "entities": [e.model_dump(mode="json") for e in (*snapshot, fulin)],
        })])
        court.record(("person", "福临"), [("changed", {})], {"identity_description": ""})
        check_roster()


def test_treasury_award_credits_person(player):
    read = player.client.app.state.web.game.court.read

    def balance(kind, key):
        entity, = read.entities("audit", kind=kind, key=key)
        return entity.data["taels"]

    treasury = balance("account", "国库")
    wei = balance("person", "魏忠贤")
    award = pay(600)["facts"]
    award[0]["changes"][0]["counterpart"] = {"entity_type": "person", "entity": "魏忠贤"}
    player.submit_facts(award)
    assert player.settle()["failure"] is None
    assert balance("account", "国库") == treasury - 600
    assert balance("person", "魏忠贤") == wei + 600


def test_treasury_breakdown(game_db):
    with closing(Court(game_db)) as court:
        read = court.read
        assert read.treasury_breakdown() is None
        calendar = read.calendar()
        before = read.treasury()
        court.settle_accounts(calendar)
        after = read.treasury()
        result = read.treasury_breakdown()
        assert result["date"] == calendar.data
        assert any(f.detail["unpaid"] == pytest.approx(f.detail["loss"])
                   for f in read.facts("audit", kind="monthly_payment", date=calendar.data)
                   if f.detail["category"] == "军饷" and f.detail.get("loss", 0) > 0)
        assert "军饷" not in result["国库"]["unpaid"]
        for name in ("国库", "内库"):
            account, = read.entities("audit", kind="account", key=name)
            assert result[name]["net"] == round((after[name] - before[name]) / 10000, 2)
            for side, kind, field in (("income", "monthly_income", "amount"), ("expense", "monthly_payment", "paid")):
                amounts = Counter()
                for fact in read.facts("audit", entity_id=account.id, kind=kind, date=calendar.data):
                    amounts[fact.detail["category"]] += fact.detail[field]
                assert result[name][side] == {k: round(v, 2) for k, v in amounts.items() if round(v, 2)}


@pytest.mark.parametrize("game_db", ["opening_shortage"], indirect=True)
def test_decree_precedes_routine_payments_and_reconciles_both_treasuries(player, steps):
    court = player.client.app.state.web.game.court
    court.record(("account", "国库"), [("changed", {})], {"taels": 280000})
    before = court.read.treasury()
    closing_date = court.read.calendar().data
    steps["work"] = works(({"kind": "夜旨"}, pay(150000))).model()
    player.night(decree("着户部拨国库银十五万两入内库应急。"))
    state = player.press()
    assert state["failure"] is None
    receipt, = court.read.facts("audit", kind="received", date=state["date"])
    assert receipt.detail["actual"] == 150000
    result = state["treasury_detail"]
    assert result["date"] == closing_date
    assert result["movements_date"] == state["date"]
    monthly = ("month_accounts", "monthly_income", "monthly_payment", "monthly_output", "monthly_assessment", "monthly_retention")
    facts = court.read.facts("audit", kind=monthly)
    assert {f.kind for f in facts} == set(monthly)
    assert all(f.detail["date"] == closing_date for f in facts)
    assert result["国库"]["expense"]["御批拨款"] == result["内库"]["income"]["御批调入"] == 15
    for name, balance in before.items():
        assert result[name]["net"] == round((state["treasury"][name] - balance) / 10000, 2)
        account, = court.read.entities("audit", kind="account", key=name)
        unpaid = Counter()
        for payment in court.read.facts("audit", entity_id=account.id, kind="monthly_payment", date=closing_date):
            unpaid[payment.detail["category"]] += payment.detail["unpaid"] - payment.detail.get("loss", 0)
        if name == "国库":
            regions = {region.id for region in court.read.entities("audit", kind="region")}
            unpaid["各省军饷"] = sum(
                f.detail["unpaid"] for f in facts
                if f.entity_id in regions and f.kind == "monthly_payment" and f.detail["category"] == "军饷"
            )
        assert result[name]["unpaid"] == {k: round(v, 2) for k, v in unpaid.items() if round(v, 2)}
        assert result[name]["unpaid"]


@pytest.mark.parametrize("ruling,approved,forced", [("forced", 1, 1), ("endorsed", 2, 0), ("withdrawn", 1, 0)])
def test_reign_stats_count_petitions_and_rulings_once(player, steps, ruling, approved, forced):
    assert player.state["reign_stats"] is None
    steps["deliberation"] = replaying([REJECTED])
    steps["matters"] = matters(matter("边饷", ["毕自严", "崔呈秀", "郭允厚"]), months=1)
    player.night(decree("着户部拨银，黄立极议处。", ["黄立极"]))
    desk = player.press()["desk"]
    for item in desk["matters"]:
        for index, petition in enumerate(item["petitions"]):
            option = 0 if index == 0 else len(petition["options"]) - index
            if item["signers"] == ["黄立极"]:
                option = petition["options"].index(DELIBERATION_OPTIONS[ruling].model_dump())
            assert player.act("choose", petition=petition["id"], option=option) == 204
    assert player.client.app.state.web.game.court.read.reign_stats() == {
        "months": 2, "approved": approved, "held": 1, "returned": 1, "forced": forced, "audiences": 1,
    }


@pytest.mark.parametrize("asked,paid,limit", [(48_000, 48_000, None), (600_000, 600_000, None), (5_000_000, 2_000_000, "balance")])
def test_confiscation_reconciles_person_and_treasury(player, steps, asked, paid, limit):
    read = player.client.app.state.web.game.court.read
    before = read.treasury()["国库"]
    seizure = pay(asked, entity_type="person", entity="魏忠贤")
    seizure["facts"][0]["changes"][0]["counterpart"]["entity"] = "国库"
    steps["work"] = works(({"kind": "夜旨"}, seizure)).model()
    player.night(decree("查抄魏忠贤家产解入国库。"))
    state = player.press()
    assert state["failure"] is None
    wei, = read.entities("audit", kind="person", key="魏忠贤")
    assert wei.data["taels"] == 2_000_000 - paid
    change, = read.facts("audit", entity_id=wei.id, kind="changed")
    assert change.detail["limit_reason"] == limit
    assert change.detail["actual"]["taels"] == -paid
    receipt, = read.facts("audit", kind="received")
    assert receipt.detail["actual"] == paid
    statement = read.treasury_breakdown()["国库"]
    assert statement["income"]["御批调入"] == paid / 10_000
    assert statement["net"] == round((read.treasury()["国库"] - before) / 10_000, 2)


def test_confiscation_and_remittance_close_together_once(player, steps):
    read = player.client.app.state.web.game.court.read
    before = read.treasury()["国库"]
    seizure = fact("person", "魏忠贤", "验收抄银四万八千两。", taels=-48_000)
    seizure["changes"][0]["counterpart"] = {"entity_type": "account", "entity": "国库"}
    extra = fact("account", "国库", "另收无主银二百两。", taels=200)
    steps["work"] = works(({"kind": "夜旨"}, {"facts": [seizure, extra]})).model()
    player.night(decree("抄银与无主银解入太仓。"))
    state = player.press()
    statement = state["treasury_detail"]["国库"]
    assert statement["income"]["御批调入"] == 4.82
    assert statement["net"] == round((state["treasury"]["国库"] - before) / 10_000, 2)
    assert "御批调入" not in player.press()["treasury_detail"]["国库"]["income"]


@pytest.mark.parametrize("province", ["山西", "河南"])
def test_silver_arriving_between_desks_is_reported_once(player, province):
    # 1200 and 1580 li put arrivals on opposite sides of the calendar boundary.
    pin_store(player.client.app.state.web.game.court, province, C_中饱=1)
    before = player.press()["treasury"]["国库"]
    player.submit_facts([transfer(province, "中饱", "account", "国库", .1)])
    state = player.press()
    statement = state["treasury_detail"]["国库"]
    assert statement["income"]["御批调入"] == .1
    assert statement["net"] == round((state["treasury"]["国库"] - before) / 10_000, 2)
    assert "御批调入" not in player.press()["treasury_detail"]["国库"]["income"]


def test_extra_salt_receipt_credits_treasury_once(player, steps):
    read = player.client.app.state.web.game.court.read
    before = read.treasury()["国库"]
    credit = fact("account", "国库", "两淮追补旧欠盐课六万两。", taels=60_000)
    steps["work"] = works(({"kind": "夜旨"}, {"facts": [credit]})).model()
    player.night(decree("追补两淮旧欠盐课，解入国库。"))
    state = player.press()
    assert state["failure"] is None
    account, = read.entities("audit", kind="account", key="国库")
    movement, = read.facts("audit", entity_id=account.id, kind=("changed", "received"), date=state["date"])
    assert movement.kind == "changed" and movement.detail["actual"]["taels"] == 60_000
    statement = state["treasury_detail"]["国库"]
    assert statement["income"]["御批调入"] == 6
    assert statement["net"] == round((state["treasury"]["国库"] - before) / 10_000, 2)


def test_confiscation_earmarked_for_border_arrears_bypasses_treasuries(player):
    read = player.client.app.state.web.game.court.read
    before = read.treasury(live=True)
    seizure = fact("person", "魏忠贤", taels=-60_000)
    seizure["changes"][0].update(purpose="补欠", counterpart={"entity_type": "army", "entity": "陕西边军"})
    player.submit_facts([seizure])
    assert player.settle()["failure"] is None
    army, = read.entities("audit", kind="army", key="陕西边军")
    wei, = read.entities("audit", kind="person", key="魏忠贤")
    assert wei.data["taels"] == 2_000_000 - 60_000
    assert army.data["arrears"] == 25 - 6
    assert read.treasury(live=True) == before
