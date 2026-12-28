import json

from ming.middle.declaration import Change
from ming.middle.translate import FIELD_TABLE


def test_field_table_distinguishes_deltas_from_new_values() -> None:
    allowed = FIELD_TABLE["allowed_fields"]
    region = allowed["region"]
    other = "_other(交新值，不交增减)"
    assert region["public_support"].startswith("[新值/")
    assert allowed["account"]["taels"].startswith("[delta/")
    assert "_other" not in region
    assert "unrest" in region[other]
    assert allowed["army"]["firearm_equipment"].startswith("[新值/")

    description = Change.model_fields["value"].description
    assert description is not None
    assert "仅标 [delta] 的交带正负号增减" in description
    assert f"其余（含 {other}）一律交新值覆盖，勿交增减" in description
    assert len(json.dumps(FIELD_TABLE, ensure_ascii=False)) < 8000
