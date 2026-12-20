from __future__ import annotations

import sys
import sysconfig

build_support = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
is_gil_enabled = getattr(sys, "_is_gil_enabled", lambda: True)()
print(f"Python: {sys.version}")
print(f"Free-threaded build: {build_support}")
print(f"GIL currently enabled: {is_gil_enabled}")
if not build_support or is_gil_enabled:
    raise SystemExit(1)
