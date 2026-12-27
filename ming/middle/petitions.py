"""What a petition is, whoever wrote it: a model in the month, or the opening's authors."""

from typing import Any
from uuid import uuid4

from pydantic import Field, field_validator

from ming.middle.declaration import StrictModel


class PetitionOption(StrictModel):
    title: str = Field(min_length=1, description="票拟标题：拟批的处置，一句话；用人的写明是谁，拨银的写明哪个库、多少两。")
    note: str = Field(min_length=1, description="一行说明：皇帝批这一项，事情会怎么办、付什么代价。")

    @field_validator("title", "note")
    @classmethod
    def visible(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("must carry visible text, not only whitespace")
        return text


class Petition(StrictModel):
    text: str = Field(description="奏疏正文，二百字内，先说主张，再说缘由。")
    options: list[PetitionOption] = Field(
        min_length=1, max_length=3, description="你请皇帝批的处置，一到三个，都是真正可行的办法；不附发回改票。",
    )


RETURNED = PetitionOption(title="发回改票", note="发回原案，由在职者改票；改好的奏疏下月再呈。")
HELD = PetitionOption(title="留中", note="压下不颁，也不发回；此事就此答过，不自动再议，大臣日后可自行再上疏。")


def new_matter(title: str, signers: list[str], source: str) -> dict[str, Any]:
    return {"id": str(uuid4()), "title": title, "signers": list(dict.fromkeys(signers)), "about": [], "source": source,
            "secret": False, "decree_id": None, "revises": {}}


def petition_detail(matter: dict[str, Any], signer: str, text: str, options: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(uuid4()), "matter_id": matter["id"], "title": matter["title"], "about": matter["about"],
        "secret": matter["secret"], "signer": signer, "text": text, "options": options,
        "revision_of": matter["revises"].get(signer),
    }


def written(matter: dict[str, Any], signer: str, petition: Petition) -> dict[str, Any]:
    """His own petition, with the way to put it off that the game always adds last."""
    disposition, shelved = ("held", HELD) if matter["secret"] else ("returned", RETURNED)
    return petition_detail(matter, signer, petition.text, [o.model_dump() for o in (*petition.options, shelved)]) | {
        "dispositions": [None] * len(petition.options) + [disposition],
    }
