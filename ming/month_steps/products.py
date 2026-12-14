"""Month-owned product assembly; the middle layer commits supplied facts only."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from ming.middle.court import Court, Entity
from ming.month_steps.materials import PendingPetition


def record_product(
    court: Court, entity_id: UUID, kind: str, detail: dict[str, Any], *,
    petitions: Sequence[PendingPetition] | None = None,
) -> Entity:
    if petitions is not None:
        detail = {**detail, "petitions": [p.model_dump(mode="json") for p in petitions]}
    return court.record(entity_id, [(kind, detail)])
