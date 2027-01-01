from contextlib import closing

import pytest

from ming.middle.calendar import next_month
from ming.middle.court import Court
from ming.middle.fields import FIELDS
from ming.middle.fiscal import obligation
from tests.desk_models import pin
from tests.recorded import GUANNING as army


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_public_arrears_hide_transit_loss_and_partial_months(game_db):
    with closing(Court(game_db)) as court:
        calendar = court.read.calendar()
        pin(court, "army", **{army: {"arrears": 0}}, 陕西边军={"manpower": 42_000, "salary_rate": 1.4}, 山海关守军={
            "manpower": 28_000, "salary_rate": 1.1, "arrears": 0, "payment_policy": {"defer": 1}})
        court.settle_accounts(calendar)
        pin(court, "army", 京营={"manpower": 85_000, "salary_rate": 1.0, "arrears": 8.49})
        date = next_month(calendar.data)
        audit = court.read.arrears_summary(date, "audit")
        public = court.read.arrears_summary(date, "open")
    assert audit["unpaid_last_month_wan"]["军饷"] == 7.04
    assert public["unpaid_last_month_wan"]["军饷"] == 6.18  # The 3.08 refused and the 3.10 Shaanxi's own store falls short by remain public.
    assert {"army": army, "arrears_wan": 0.86, "arrears_months": 0.1} in audit["army_arrears"]
    visible = {row["army"]: row["arrears_months"] for row in public["army_arrears"]}
    assert army not in visible
    assert "京营" not in visible  # 8.49 / 8.5 rounds to 1.0 but is still below one month.
    assert visible["山海关守军"] == 1.0


def test_ghost_soldiers_remain_on_payroll(game_db):
    with closing(Court(game_db)) as court:
        pin(court, "army", 京营={"manpower": 85_000, "actual_manpower": 35_000, "salary_rate": 1.0})
        army, = court.read.entities("audit", kind="army", key="京营")
        assert not court.read.entities("emperor", kind="army")
        calendar = court.read.calendar()
    assert ("army", "actual_manpower") in FIELDS
    assert army.data["actual_manpower"] == 35_000
    pair = ("army", army.key)
    assert obligation(pair, {pair: {"data": army.data}, ("calendar", "world"): {"data": calendar.data}}) == 8.5
