"""Serve the built game with the same offline model responses as pytest."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from ming.month_steps.petitions import build_opening
from ming.web import create_app
from tests.conftest import recorded_steps
from tests.test_court import configured_directory

with TemporaryDirectory(dir="web") as home, recorded_steps():
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(Path(home).resolve())
    build_opening()
    app = create_app(configured_directory(Path(home)), static=Path("web/dist"))
    uvicorn.run(app, host="127.0.0.1", port=0)
