#!/usr/bin/env bash

cd "$(dirname "${BASH_SOURCE[0]}")"

uv venv --python 3.11 .venv || return 1 2>/dev/null || exit 1
source .venv/bin/activate || return 1 2>/dev/null || exit 1

uv pip install -r requirements.txt -e ./agent || return 1 2>/dev/null || exit 1

export PYTHONPATH="$(pwd)/env:$(pwd):$(pwd)/agent/stardojo:$(pwd)/agent${PYTHONPATH:+:$PYTHONPATH}"

cd env