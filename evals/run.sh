#!/bin/sh
# Run the evals from any checkout with one command: sync what the checkout asks for, then play.
#
#     evals/run.sh
#
# Needs uv, npm, Google Chrome and a signed-in codex CLI; .venv is the project's Python 3.14 venv.
set -eu
cd "$(dirname "$0")/.."

# The eval cannot install its own packages: without them it does not start.
# The game's and the eval's requirements resolve together, so pydantic-evals matches pydantic-ai-slim.
uv pip install --quiet --python .venv/bin/python -r requirements.txt -r requirements-evals.txt
# ci, not install: it follows the lockfile and never rewrites it.
npm --prefix web ci --silent

exec .venv/bin/python -m evals.appointment "$@"
