"""Shared, read-only replies from the recorded hosts."""

import gzip
import json
from functools import cache
from pathlib import Path

from ming.middle.opening import CONTENT

# 万两. The replay fixture adds an 800 万 gold mine to the production opening.
OPENING_TAXES = {"起运": 55.86291410018206, "盐税": 11, "商税": 7 * 75 / 77}
OPENING_INCOME = sum(OPENING_TAXES.values())
INNER_INCOME = 12 * .7 + 3 * .81 + 2 * 11.81 / 17 + 4.398
REPLAY_INNER_INCOME = INNER_INCOME + 300 * .7
REPLAY_INNER_TREASURY = (440 + REPLAY_INNER_INCOME - 15) * 10_000
REPLAY_MINE = 800 * .7
GARRISON_LOSS = 14.4 * .06
CENTRAL_PAY = 14.4 + 3.6 + 1.92
GRANTS = {"北直隶 / 京师": 12, "山东": 5, "山西": 10, "河南": 3, "陕西": 4, "四川": .5, "广西": .3, "云南": .4, "贵州": .2}
ARMY_PAY = CENTRAL_PAY + sum(GRANTS.values())
REPAIRS = 5.8
ENGINEERING = 5
OPENING_NET = OPENING_INCOME - ARMY_PAY - 6 - ENGINEERING - REPAIRS
REPLAY_TREASURY = (320 + OPENING_NET + REPLAY_MINE) * 10_000
ROUTINE = ["官俸_base", "赈灾_base", "工程_base", "建筑维护_base"]
GRANT_ITEMS = [i["key"] for i in json.loads((CONTENT / "fiscal_config.json").read_text())["items"] if "region" in i]
GUOKU_ORDER = ["军饷", *GRANT_ITEMS, *ROUTINE]
SHORTAGE_AVAILABLE = OPENING_INCOME + REPLAY_MINE - ARMY_PAY
SHORTAGE_DUE = 2000 + ENGINEERING + REPAIRS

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
