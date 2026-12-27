"""Shared, read-only replies from the recorded hosts."""

import gzip
import json
from functools import cache
from pathlib import Path

RECORDED = Path(__file__).parent
INVALID_RECORDING = json.loads((RECORDED / "night_invalid.json").read_text())
INVALID_NIGHT = INVALID_RECORDING["cases"]["missing_fields"]
RECORDED_REPLIES = {
    "scene": INVALID_NIGHT["scene"],
    "NightDeclaration": INVALID_NIGHT["reply"],
    "rumour": "正阳门外茶肆里都在说新君裁省宫中用度。",
    "matters": '{"matters": []}',
    "petition": json.dumps({"text": "臣谨奏。", "options": [{"title": "准行", "note": "照办，由该部支应。"}]}, ensure_ascii=False),
    "echo": json.dumps({"line": "照办。", "known": "public", "detail": "详情。"}, ensure_ascii=False),
    "deliberation": json.dumps({**json.loads((RECORDED / "deliberation.txt").read_text()), "title": "畿辅清丈试行"}),
    "secret_report": (RECORDED / "secret_report.txt").read_text(),
}


@cache
def stream_bytes(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())
