import json

from ming.middle.declaration import Change
from ming.middle.fields import FIELDS
from ming.middle.fiscal import levers
from ming.middle.opening import CONTENT
from ming.middle.translate import FIELD_TABLE


def test_field_table_distinguishes_deltas_from_new_values() -> None:
    allowed = FIELD_TABLE["allowed_fields"]
    region = allowed["region"]
    for field in ("remittance_retention", "embezzlement_rate"):
        assert region[field] == "[新值/比例/0..1] " + FIELDS["region", field].meaning
    other = "_other(交新值，不交增减)"
    assert region["public_support"].startswith("[新值/")
    for kind in ("account", "person"):
        assert allowed[kind]["taels"].startswith("[delta/")
    assert "_other" not in region
    assert "unrest" in region[other]
    for kind, field in (("world", "game_over"), ("world", "era"), ("region", "controlled_by"), ("army", "owner_power")):
        assert allowed[kind][field] == FIELDS[kind, field].meaning
        assert field not in allowed[kind].get(other, [])
    game_over = FIELD_TABLE["field_schemas"]["GameOver"]
    ending = game_over["properties"]["ending"]
    assert ending["type"] == "string" and ending["minLength"] == 1 and "enum" not in ending
    assert set(game_over["required"]) == {"ending", "title", "epitaph"}
    assert set(game_over["required"]) <= game_over["properties"].keys()
    assert allowed["army"]["firearm_equipment"].startswith("[新值/")

    description = Change.model_fields["value"].description
    assert description is not None
    assert "仅标 [delta] 的交带正负号增减" in description
    assert f"其余（含 {other}）一律交新值覆盖，勿交增减" in description
    assert len(json.dumps(FIELD_TABLE, ensure_ascii=False)) < 8312


def test_central_decrees_can_reduce_human_but_not_natural_losses():
    keys = levers(json.loads((CONTENT / "fiscal_config.json").read_text())["items"])
    for route in ("taicang", "jingyun"):
        assert f"central_{route}_human_loss_rate" in keys
        assert f"central_{route}_sink_loss_rate" not in keys
