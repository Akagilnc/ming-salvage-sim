"""Regular petitions can be held or returned to their original signers."""

from contextlib import closing

import pytest

from ming.middle.court import Court
from ming.month import Month
from tests.test_desk import player

__all__ = ["player"]
pytestmark = pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)


def test_held_petition_is_answered_without_a_revision(player, game_db):
    matter = player.desk["matters"][0]
    for petition in matter["petitions"]:
        options = petition["options"]
        assert [o["title"] for o in options[-2:]] == ["发回改票", "留中"]
        assert player.act("choose", petition=petition["id"], option=len(options) - 1) == 204
    with closing(Court(game_db)) as court:
        choices = court.read.facts("audit", kind="choice", detail={"matter_id": matter["id"]})
        assert {c.detail["petition_id"]: c.detail["disposition"] for c in choices} == {
            p["id"]: "held" for p in matter["petitions"]}
        ruling, = court.read.facts("audit", kind="ruled", detail={"matter_id": matter["id"]})
        assert not court.read.facts("audit", entity_id=ruling.entity_id, kind=("landed", "decreed"))
        assert not court.read.facts("audit", kind="decreed", detail={"decree_id": str(ruling.entity_id)})
        assert not court.returned_petitions()


def test_only_active_original_signers_redraft(player, game_db):
    matters = [matter["petitions"] for matter in player.desk["matters"]]
    dismissed = matters[0][0]["signer"]
    for petition in sum(matters, []):
        option = next(i for i, o in enumerate(petition["options"]) if o["title"] == "发回改票")
        assert player.act("choose", petition=petition["id"], option=option) == 204
    with closing(Court(game_db)) as court:
        court.record(("person", dismissed), [("changed", {})], {"status": "dismissed"})
        assert {p.detail["id"] for p in court.returned_petitions()} == {p["id"] for p in sum(matters, [])}
        remaining = [{p["signer"]: p["id"] for p in petitions if p["signer"] != dismissed} for petitions in matters]
        revisions = Month(court, lambda: None, lambda _: None).matters.returned()
        assert sorted(sorted(r["revises"].items()) for r in revisions) == sorted(sorted(signed.items()) for signed in remaining if signed)
        assert all(r["signers"] == [*r["revises"]] for r in revisions)
