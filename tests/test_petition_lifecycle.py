"""Regular petitions can be held or returned to their original signers."""

from contextlib import closing

import pytest

from ming.middle.court import Court
from ming.month import Month
from tests.test_desk import player

__all__ = ["player"]
pytestmark = pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)


def test_held_petition_is_answered_without_a_revision(player, game_db):
    petition = player.desk["matters"][0]["petitions"][0]
    options = petition["options"]
    assert [o["title"] for o in options[-2:]] == ["发回改票", "留中"]
    assert player.act("choose", petition=petition["id"], option=len(options) - 1) == 204
    with closing(Court(game_db)) as court:
        choice, = court.read.facts("audit", kind="choice", detail={"petition_id": petition["id"]})
        assert choice.detail["disposition"] == "held"
        assert not court.returned_petitions()


def test_only_active_original_signers_redraft(player, game_db):
    dismissed, active = player.desk["matters"][0]["petitions"]
    for petition in (dismissed, active):
        option = next(i for i, o in enumerate(petition["options"]) if o["title"] == "发回改票")
        assert player.act("choose", petition=petition["id"], option=option) == 204
    with closing(Court(game_db)) as court:
        court.record(("person", dismissed["signer"]), [("changed", {})], {"status": "dismissed"})
        assert {p.detail["id"] for p in court.returned_petitions()} == {dismissed["id"], active["id"]}
        revision, = Month(court, lambda: None).matters.returned()
        assert revision["signers"] == [active["signer"]]
        assert revision["revises"] == {active["signer"]: active["id"]}
