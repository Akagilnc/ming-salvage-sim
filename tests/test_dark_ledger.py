from contextlib import closing

from ming.middle.calendar import next_month
from ming.middle.court import Court
from ming.middle.fields import FIELDS
from ming.middle.fiscal import obligation


def test_public_arrears_hide_transit_loss_and_partial_months(game_db):
    with closing(Court(game_db)) as court:
        calendar = court.read.calendar()
        army = "关宁军 / 宁锦防线"
        court.record(("army", army), [("changed", {})], {"arrears": 0})
        court.settle_accounts(calendar)
        court.record(("army", "京营"), [("changed", {})], {"arrears": 8.49})
        court.record(("army", "山海关守军"), [("changed", {})], {"arrears": 3.08})
        date = next_month(calendar.data)
        audit = court.read.arrears_summary(date, "audit")
        public = court.read.arrears_summary(date, "open")
    assert audit["unpaid_last_month_wan"]["军饷"] == 6.57
    assert public["unpaid_last_month_wan"]["军饷"] == 5.38  # Provincial shortfalls remain public.
    assert {"army": army, "arrears_wan": 0.86, "arrears_months": 0.1} in audit["army_arrears"]
    visible = {row["army"]: row["arrears_months"] for row in public["army_arrears"]}
    assert army not in visible
    assert "京营" not in visible  # 8.49 / 8.5 rounds to 1.0 but is still below one month.
    assert visible["山海关守军"] == 1.0


def test_ghost_soldiers_remain_on_payroll(game_db):
    with closing(Court(game_db)) as court:
        army, = court.read.entities("audit", kind="army", key="京营")
        assert not court.read.entities("emperor", kind="army")
        calendar = court.read.calendar()
    assert ("army", "actual_manpower") in FIELDS
    assert army.data["actual_manpower"] == 35_000
    pair = ("army", army.key)
    assert obligation(pair, {pair: {"data": army.data}, ("calendar", "world"): {"data": calendar.data}}) == 8.5
