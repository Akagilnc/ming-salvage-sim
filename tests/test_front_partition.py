"""Front partitioning over persisted orders and affairs."""

import pytest

from ming.month_steps.agenda import MAX_FRONT, Task, partition_fronts
from ming.month_steps.desk import Matter
from tests.desk_models import decree
from tests.test_court import fact
from tests.test_desk import player

__all__ = ["player"]


@pytest.mark.parametrize("field", ["theater", "region"])
def test_partition_fronts_handles_persisted_list(player, field):
    court = player.client.app.state.web.game.court
    areas = ["辽东", "京畿"]
    player.night(facts=[fact("affair", "跨区军务", create=True, **{field: areas})])
    player.settle()
    affair = next(e for e in court.read.entities("world", kind="affair") if e.key == "跨区军务")
    assert affair.data[field] == areas
    task = Task(affair, "事务")
    assert partition_fronts(court, [task]) == [{affair.id: task}]


def test_partition_fronts_keeps_army_theater_and_court_links_together(player):
    court = player.client.app.state.web.game.court
    player.night(
        decree("甲案"), decree("乙案"), decree("丙案"), decree("丁案"),
        facts=[
            fact("affair", "辽东各镇欠饷清查", create=True, theater="辽东"),
            fact("affair", "太仓借还内帑", create=True),
        ],
    )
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
    fronts = partition_fronts(court, tasks)
    liaodong = next(f for f in fronts if affairs["辽东各镇欠饷清查"].id in f)
    assert army_order.entity.id in liaodong
    loan_front = next(f for f in fronts if affairs["太仓借还内帑"].id in f)
    assert loan_order.entity.id in loan_front

    first, last = [
        Task(t.entity, "御批", matter=Matter(id=str(t.entity.id), title="支银", signers=[], source="title",
                                           secret=False, about=[["account", "国库"]]))
        for t in other_decrees]
    fronts = partition_fronts(court, [first, *extra, last])
    assert any(first.entity.id in front and last.entity.id in front for front in fronts)


def test_oversized_theater_keeps_orders_for_the_same_army_together(player):
    court = player.client.app.state.web.game.court
    player.night(
        decree("山海关补饷"), decree("山海关换防"),
        facts=[fact("affair", f"辽东军务{i}", create=True, theater="辽东") for i in range(MAX_FRONT - 1)],
    )
    player.settle()
    orders = [
        Task(e, "御批", matter=Matter(id=str(e.id), title=e.key, signers=[], source="title",
                                    secret=False, about=[["army", "山海关守军"]]))
        for e in court.read.entities("world", kind="decree")
    ]
    affairs = [Task(e, "事务") for e in court.read.entities("world", kind="affair") if e.key.startswith("辽东军务")]
    tasks = [orders[0], *affairs, orders[1]]
    fronts = partition_fronts(court, tasks)
    assert sorted(map(len, fronts)) == [1, MAX_FRONT]
    assert any(orders[0].entity.id in front and orders[1].entity.id in front for front in fronts)


def test_night_orders_follow_armies_and_regions(player):
    court = player.client.app.state.web.game.court
    player.night(decree("蓟镇换防"), decree("陕西赈灾"), decree("查核库银"), facts=[
        fact("affair", "整军", create=True, theater="辽东", text="调蓟镇兵援辽"),
        fact("affair", "赈济", create=True, region="陕西"),
    ])
    player.settle()
    orders = [Task(e, "夜旨") for e in court.read.entities("world", kind="decree")]
    affairs = [Task(e, "事务") for e in court.read.entities("world", kind="affair") if e.key in {"整军", "赈济"}]
    fronts = partition_fronts(court, orders + affairs)
    assert {frozenset(t.outline()["text"] for t in f.values()) for f in fronts} == {
        frozenset(["蓟镇换防", "整军"]), frozenset(["陕西赈灾", "赈济"]), frozenset(["查核库银"]),
    }
