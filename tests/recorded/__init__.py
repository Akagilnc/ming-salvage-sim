"""Shared, read-only replies from the recorded hosts."""

import gzip
import json
from functools import cache
from pathlib import Path

from ming.middle.opening import CONTENT

# What opening_node's own figures come to, in 万两: five provinces remit (the capital's all it collects), a mine and a bank yield, three grants are due. Cash in taels.
GARRISON_LOSS = 14.4 * .06
REPAIRS = 5.8
ENGINEERING = 5
CENTRAL_PAY = 14.4 + 3.6 + 1.92
CASH = {"国库": 3_200_000, "内库": 4_400_000, "节慎库": 600_000, "常盈库": 1_200_000}
REPLAY_INCOME = .95 * (7.694275 * .7 * .98 + (5.9535 + 8.77 * .82) * .95 + (3.5025 + 3.53 * .8) * .95 + 2.1969011325 * .93
                       + (1.01120754225 + .8427 * .62) * .93) + 11 + 7 * 75 / 77 + 800 * .7
SHORTAGE_AVAILABLE = REPLAY_INCOME - CENTRAL_PAY - 12 - 10 - 4
REPLAY_TREASURY = CASH["国库"] + (SHORTAGE_AVAILABLE - 6 - ENGINEERING - REPAIRS) * 10_000
REPLAY_INNER_INCOME = 12 * .7 + 3 * .81 + 2 * 13.49 / 17 + 300 * .7
REPLAY_INNER_TREASURY = CASH["内库"] + (REPLAY_INNER_INCOME - 15) * 10_000
ROUTINE = ["官俸_base", "赈灾_base", "工程_base", "建筑维护_base"]
FISCAL = json.loads((CONTENT / "fiscal_config.json").read_text())["items"]
GRANT_ITEMS = [i["key"] for i in FISCAL if "region" in i]
GUOKU_ORDER = ["军饷", *[i["key"] for i in FISCAL if i.get("direction") == "expense" and i.get("account", "内库") != "内库"
                       and i["key"] not in ROUTINE], *ROUTINE]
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
    "whisper": '{"whisper": ""}',
    "deliberation": json.dumps({**json.loads((RECORDED / "deliberation.txt").read_text()), "title": "畿辅清丈试行"}),
    "secret_report": (RECORDED / "secret_report.txt").read_text(),
}


@cache
def stream_bytes(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())
