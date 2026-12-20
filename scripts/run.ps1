$ErrorActionPreference = "Stop"
$env:PYTHON_GIL = "0"
uv run --python 3.14t python run.py
