#!/usr/bin/env sh
set -eu
export PYTHON_GIL=0
exec uv run --python 3.14t python run.py
