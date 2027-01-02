#!/bin/sh
# Run an eval from any checkout with one command: sync what the checkout asks for, then play.
#
#     evals/run.sh [appointment|fiscal|hall|rehearsal]
#
# Needs uv, npm and Google Chrome; all but rehearsal also a signed-in codex CLI.
set -eu
cd "$(dirname "$0")/.."

# A fresh checkout or worktree has no environment yet.
[ -x .venv/bin/python ] || uv venv --quiet --python 3.14 .venv
# The eval cannot install its own packages: without them it does not start.
# The game's and the eval's requirements resolve together, so pydantic-evals matches pydantic-ai-slim.
uv pip install --quiet --python .venv/bin/python -r requirements.txt -r requirements-evals.txt
# ci, not install: it follows the lockfile and never rewrites it.
npm --prefix web ci --silent

exec .venv/bin/python -m "evals.${1:-appointment}"
