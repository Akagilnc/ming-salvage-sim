from collections import Counter
from contextlib import closing

from ming.middle.court import Court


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
            result = court.read.query("emperor", "person", ["毕自严", "福临"])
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
        for name in ("国库", "内库"):
            account, = read.entities("audit", kind="account", key=name)
            assert result[name]["net"] == round((after[name] - before[name]) / 10000, 2)
            for side, kind, field in (("income", "monthly_income", "amount"), ("expense", "monthly_payment", "paid")):
                amounts = Counter()
                for fact in read.facts("audit", entity_id=account.id, kind=kind, date=calendar.data):
                    amounts[fact.detail["category"]] += fact.detail[field]
                assert result[name][side] == {k: round(v, 2) for k, v in amounts.items() if round(v, 2)}
