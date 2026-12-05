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
    "narration": INVALID_NIGHT["scene"],
    "NightDeclaration": INVALID_NIGHT["reply"],
    "Declaration": (RECORDED / "month_empty.txt").read_text(),
    "month_final": (RECORDED / "simulation.txt").read_text(),
    **dict.fromkeys(("urgent", "impeachment"), (RECORDED / "sources_empty.txt").read_text()),
    **{
        name: (RECORDED / f"{name}.txt").read_text()
        for name in ("deliberation", "gazette", "secret_report")
    },
}
RECORDED_REPLIES["simulation"] = RECORDED_REPLIES["month_final"]


@cache
def stream_bytes(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())
