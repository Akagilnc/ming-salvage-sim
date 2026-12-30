"""What a petition is, whoever wrote it: a model in the month, or the opening's authors."""

from math import isfinite
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field, field_validator

from ming.middle.declaration import StrictModel

Disbursement = dict[Literal["国库", "内库"], float]


class PetitionOption(StrictModel):
    title: str = Field(min_length=1, description="票拟标题：拟批的处置，一句话；用人的写明是谁，拨银的写明哪个库、多少两。")
    note: str = Field(min_length=1, description="一行说明：皇帝批这一项，事情会怎么办、付什么代价。")
    cost_wan: Disbursement = Field(
        default_factory=Disbursement, description="仅当此项直接从太仓（国库）或内库拨付现银时填写万两数（正数），非拨银项留空 {}。",
    )

    @field_validator("cost_wan")
    @classmethod
    def positive_cost(cls, costs: Disbursement) -> Disbursement:
        if any(not isfinite(amount) or amount <= 0 for amount in costs.values()):
            raise ValueError("拨银万两数须为有限正数")
        return costs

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


def new_matter(title: str, signers: list[str], source: str) -> dict[str, Any]:
    return {"id": str(uuid4()), "title": title, "signers": list(dict.fromkeys(signers)), "about": [], "source": source,
            "secret": False, "decree_id": None, "revises": {}}


def petition_detail(matter: dict[str, Any], signer: str, text: str, options: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(uuid4()), "matter_id": matter["id"], "title": matter["title"], "about": matter["about"],
        "secret": matter["secret"], "signer": signer, "text": text, "options": options,
        "revision_of": matter["revises"].get(signer),
    }
