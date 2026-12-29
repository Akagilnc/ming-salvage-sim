from collections import Counter
from contextlib import closing

from ming.middle.court import Court


def test_emperor_roster(game_db):
    with closing(Court(game_db)) as court:
        people = court.read.entities("audit", kind="person")
        assert all("潜在" not in p.data.get("identity_description", "") for p in people)
        court.record(("person", "郭允厚"), [("changed", {})], {"status": "offstage"})
        court.record(("person", "福临"), [("changed", {})], {"status": "active"})
        shown = {p.key: p.data for p in court.read.entities("emperor", kind="person")}
        assert shown["郭允厚"]["appointments"]
        assert "福临" not in shown
        assert all(p.key not in shown for p in people if p.data.get("status") == "offstage")
        assert all(word not in data.get("identity_description", "") for data in shown.values()
                   for word in ("潜在", "尚未出生"))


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
