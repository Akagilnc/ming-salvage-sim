"""Shared, read-only replies from the recorded hosts."""

import gzip
import json
from functools import cache
from pathlib import Path

from ming.middle.opening import CONTENT

# 万两. What the production opening comes to; the replay fixture adds a 300 万 bank.
OPENING_TAXES = {"起运": 55.86291410018206, "盐税": 11, "商税": 7 * 75 / 77}
INNER_INCOME = 12 * .7 + 3 * .81 + 2 * 11.81 / 17 + 4.398
REPLAY_INNER_INCOME = INNER_INCOME + 300 * .7
REPLAY_INNER_TREASURY = (440 + REPLAY_INNER_INCOME - 15) * 10_000
GARRISON_LOSS = 14.4 * .06
REPAIRS = 5.8
ENGINEERING = 5
# Less the pay of three garrisons, the grants, 官俸, works and repairs.
OPENING_NET = sum(OPENING_TAXES.values()) - (14.4 + 3.6 + 1.92) - 35.4 - 6 - ENGINEERING - REPAIRS
ROUTINE = ["官俸_base", "赈灾_base", "工程_base", "建筑维护_base"]
GRANT_ITEMS = [i["key"] for i in json.loads((CONTENT / "fiscal_config.json").read_text())["items"] if "region" in i]
GUOKU_ORDER = next(a["payment_order"] for a in json.loads((CONTENT / "opening.json").read_text())["accounts"] if a["name"] == "国库")
GUANNING = "关宁军 / 宁锦防线"

RECORDED = Path(__file__).parent
INVALID_RECORDING = json.loads((RECORDED / "night_invalid.json").read_text())
INVALID_NIGHT = INVALID_RECORDING["cases"]["missing_fields"]
RECORDED_REPLIES = {
    "scene": INVALID_NIGHT["scene"],
    "NightDeclaration": INVALID_NIGHT["reply"],
    "rumour": "正阳门外茶肆里都在说新君裁省宫中用度。",
    "matters": '{"matters": []}',
    "petition": json.dumps({"text": "臣谨奏。", "options": [{"title": "准行", "note": "照办，由该部支应。"}]}, ensure_ascii=False),
    "world": json.dumps({"echoes": [], "world": [], "waiting": "无人求见。"}, ensure_ascii=False),
    "deliberation": json.dumps({**json.loads((RECORDED / "deliberation.txt").read_text()), "title": "畿辅清丈试行"}),
    "secret_report": (RECORDED / "secret_report.txt").read_text(),
}


@cache
def stream_bytes(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())
