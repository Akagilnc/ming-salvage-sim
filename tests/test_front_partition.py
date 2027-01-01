"""Front partitioning over persisted orders and affairs."""

import pytest

from ming.month_steps.agenda import MAX_FRONT, Task, partition_fronts
from ming.month_steps.desk import Matter
from tests.desk_models import decree, echoed, request, works
from tests.recorded import RECORDED_REPLIES
from tests.test_court import fact, replaying
from tests.test_desk import player

__all__ = ["player"]


@pytest.mark.parametrize("field", ["theater", "region"])
def test_partition_fronts_handles_persisted_list(player, field):
    court = player.client.app.state.web.game.court
    areas = ["辽东", "京畿"]
    player.submit_facts([fact("affair", "跨区军务", create=True, **{field: areas})])
    player.settle()
    affair = next(e for e in court.read.entities("world", kind="affair") if e.key == "跨区军务")
    assert affair.data[field] == areas
    task = Task(affair, "事务")
    assert partition_fronts(court, [task])[0] == [{affair.id: task}]


def test_partition_fronts_keeps_army_theater_and_court_links_together(player):
    court = player.client.app.state.web.game.court
    player.submit_facts([
        fact("affair", "辽东各镇欠饷清查", create=True, theater="辽东"),
        fact("affair", "太仓借还内帑", create=True),
    ])
    player.night(decree("甲案"), decree("乙案"), decree("丙案"), decree("丁案"))
    player.settle()
    affairs = {e.key: e for e in court.read.entities("world", kind="affair")}
    army_order = Task(
        court.read.entities("world", kind="decree")[0], "御批",
        matter=Matter(id="id1", title="山海关旧饷", signers=[], source="title", secret=False, about=[["army", "山海关守军"]]),
    )
    loan_order = Task(
        court.read.entities("world", kind="decree")[1], "御批",
        matter=Matter(id="id2", title="太仓归还内帑", signers=[], source="title", secret=False, about=[["affair", "太仓借还内帑"]]),
    )
    other_decrees = [Task(e, "夜旨") for e in court.read.entities("world", kind="decree")[2:]]
    extra = [
        Task(affairs["太仓借还内帑"].model_copy(update={"id": e.id, "key": f"闲事{i}"}), "事务")
        for i, e in enumerate(court.read.entities("world", kind="person")[:3])
    ]
    tasks = [Task(affairs["辽东各镇欠饷清查"], "事务"), army_order, Task(affairs["太仓借还内帑"], "事务"), loan_order, *other_decrees, *extra]
    fronts, _ = partition_fronts(court, tasks)
    liaodong = next(f for f in fronts if affairs["辽东各镇欠饷清查"].id in f)
    assert army_order.entity.id in liaodong
    loan_front = next(f for f in fronts if affairs["太仓借还内帑"].id in f)
    assert loan_order.entity.id in loan_front

    first, last = [
        Task(t.entity, "御批", matter=Matter(id=str(t.entity.id), title="支银", signers=[], source="title",
                                           secret=False, about=[["account", "国库"]]))
        for t in other_decrees]
    fronts, _ = partition_fronts(court, [first, *extra, last])
    assert any(first.entity.id in front and last.entity.id in front for front in fronts)


def test_oversized_theater_keeps_orders_for_the_same_army_together(player):
    court = player.client.app.state.web.game.court
    player.submit_facts([fact("affair", f"辽东军务{i}", create=True, theater="辽东") for i in range(MAX_FRONT - 1)])
    player.night(decree("山海关补饷"), decree("山海关换防"))
    player.settle()
    orders = [
        Task(e, "御批", matter=Matter(id=str(e.id), title=e.key, signers=[], source="title",
                                    secret=False, about=[["army", "山海关守军"]]))
        for e in court.read.entities("world", kind="decree")
    ]
    affairs = [Task(e, "事务") for e in court.read.entities("world", kind="affair") if e.key.startswith("辽东军务")]
    tasks = [orders[0], *affairs, orders[1]]
    fronts, _ = partition_fronts(court, tasks)
    assert sorted(map(len, fronts)) == [1, MAX_FRONT]
    assert any(orders[0].entity.id in front and orders[1].entity.id in front for front in fronts)


def test_night_orders_follow_armies_and_regions(player):
    court = player.client.app.state.web.game.court
    player.submit_facts([
        fact("affair", "整军", create=True, theater="辽东", text="调蓟镇兵援辽"),
        fact("affair", "赈济", create=True, region="陕西"),
    ])
    player.night(decree("蓟镇换防"), decree("陕西赈灾"), decree("查核库银"))
    player.settle()
    orders = [Task(e, "夜旨") for e in court.read.entities("world", kind="decree")]
    affairs = [Task(e, "事务") for e in court.read.entities("world", kind="affair") if e.key in {"整军", "赈济"}]
    fronts, _ = partition_fronts(court, orders + affairs)
    assert {frozenset(t.outline()["text"] for t in f.values()) for f in fronts} == {
        frozenset(["蓟镇换防", "整军"]), frozenset(["陕西赈灾", "赈济"]), frozenset(["查核库银"]),
    }


def test_shared_subject_survives_packing_but_month_wide_coordinator_does_not(player):
    court = player.client.app.state.web.game.court
    player.night(
        decree("追缴赃银", ["黄立极", "魏忠贤"]),
        *(decree(f"核查仓储{i}", ["黄立极"]) for i in range(MAX_FRONT - 1)),
        decree("清查庄田", ["黄立极", "魏忠贤"]),
    )
    player.settle()
    tasks = [Task(e, "夜旨") for e in court.read.entities("world", kind="decree")]
    fronts, _ = partition_fronts(court, tasks)
    assert sorted(map(len, fronts)) == [1, MAX_FRONT]
    assert any({"追缴赃银", "清查庄田"} <= {t.outline()["text"] for t in front.values()} for front in fronts)


def test_person_links_respect_regions_and_do_not_chain_past_capacity(player):
    court = player.client.app.state.web.game.court
    player.night(
        *(decree(f"核饷{i}", ["魏忠贤"]) for i in range(MAX_FRONT - 1)),
        decree("查账", ["魏忠贤", "崔呈秀"]), decree("追赃", ["崔呈秀"]),
        decree("陕西赈灾", ["崔呈秀"]),
    )
    player.settle()
    tasks = [Task(e, "夜旨") for e in court.read.entities("world", kind="decree")]
    fronts, _ = partition_fronts(court, tasks)
    assert sorted(map(len, fronts)) == [1, 1, MAX_FRONT]
    assert any([t.outline()["text"] for t in front.values()] == ["陕西赈灾"] for front in fronts)


def test_echo_can_fold_items_across_work_fronts(player, steps):
    work = works()
    calls = []

    def echo(messages):
        given = request(messages)
        calls.append(given)
        return echoed(given, together=True)

    steps["work"], steps["world"] = work.model(), replaying(echo)
    player.night(decree("陕西赈灾"), decree("查核库银"), decree("辽东暗访", handler="王承恩"))
    desk = player.press()["desk"]
    fronts = [g["items"] for g in work.inputs if g["items"][0]["kind"] != "天下事"]
    assert sorted(item["text"] for front in fronts for item in front) == ["查核库银", "辽东暗访", "陕西赈灾"]
    assert len(fronts) == 3
    for g in work.inputs:
        own, = g["items"]
        assert g.get("public_decrees", []) == [
            {"text": text, "verdict": "准"} for text in ("陕西赈灾", "查核库银")
            if own["kind"] != "天下事" and own["text"] != text
        ]
    given, = calls
    assert {item["id"] for item in given["items"]} == {item["id"] for front in fronts for item in front if not item["secret"]}
    balances = player.client.app.state.web.game.court.read.treasury(live=True)
    assert given["fiscal_pressure"]["treasury_wan"] == {name: round(amount / 10_000, 1) for name, amount in balances.items()}
    assert desk["filled"] and len(desk["echoes"]) == 1


def test_secret_orders_share_one_memorial_per_handler_after_reopening(player, steps):
    calls = []

    def report(messages):
        calls.append(request(messages))
        return RECORDED_REPLIES["secret_report"]

    steps["secret_report"] = replaying(report)
    player.night(decree("暗查庄田", handler="李若琏"), decree("访查南城", handler="李若琏"),
                 decree("查验内库", handler="王承恩"))
    desk = player.press()["desk"]
    assert len(calls) == 2
    contexts = {g["speakers"][0]["key"]: g["context"] for g in calls}
    assert {e["decree"]["data"]["text"] for e in contexts["李若琏"]["errands"]} == {"暗查庄田", "访查南城"}
    assert contexts["王承恩"]["decree"]["data"]["text"] == "查验内库"
    assert sorted(r["handler"] for r in desk["reports"]) == ["李若琏", "王承恩"]
    assert player.reopen()["desk"] == desk and desk["filled"]
    court = player.client.app.state.web.game.court
    reports = court.read.facts("audit", kind="secret_report")
    handlers = {e.id: e.data["handler"] for e in court.read.entities("audit", kind="decree")}
    assert {f.detail["item_id"] for f in reports} == {str(key) for key in handlers}
    assert all(f.detail["text"] for f in reports)
    assert {(handlers[f.entity_id], f.detail["text"]) for f in reports} == {
        (handler, RECORDED_REPLIES["secret_report"]) for handler in contexts
    }
