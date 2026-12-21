"""Import runtime dependencies and verify that imports did not re-enable the GIL."""

from __future__ import annotations

import importlib
import sys
import sysconfig
from pathlib import Path

_REPOSITORY_ROOT = str(Path(__file__).resolve().parents[1])
if _REPOSITORY_ROOT not in sys.path:
    sys.path.insert(0, _REPOSITORY_ROOT)

REQUIRED_MODULES = (
    "fastapi",
    "uvicorn",
    "sqlalchemy",
    "greenlet",
    "argon2",
    "jwt",
    "aiosqlite",
    "email_validator",
    "anyio",
    "cryptography",
    "dotenv",
)
OPTIONAL_MODULES = ("asyncpg", "pyarrow")


def gil_enabled() -> bool:
    check = getattr(sys, "_is_gil_enabled", None)
    return True if check is None else bool(check())


def main() -> int:
    disabled_build = sysconfig.get_config_var("Py_GIL_DISABLED") == 1
    print(f"Python: {sys.version.splitlines()[0]}")
    print(f"Free-threaded build: {disabled_build}")
    print(f"GIL enabled before imports: {gil_enabled()}")
    if not disabled_build:
        print("ERROR: use a CPython 3.14t build.")
        return 1
    if gil_enabled():
        print("ERROR: set PYTHON_GIL=0 before starting Python.")
        return 1

    for module_name in REQUIRED_MODULES:
        try:
            importlib.import_module(module_name)
        except ImportError as exc:
            print(f"ERROR: required dependency {module_name!r} failed to import: {exc}")
            return 1
        enabled = gil_enabled()
        print(f"{module_name}: imported; GIL enabled={enabled}")
        if enabled:
            print(
                f"ERROR: importing {module_name!r} enabled the GIL. "
                "Check that package's free-threaded wheel/build support."
            )
            return 1

    for module_name in OPTIONAL_MODULES:
        try:
            importlib.import_module(module_name)
        except ImportError:
            print(f"{module_name}: not installed (optional)")
            continue
        enabled = gil_enabled()
        print(f"{module_name}: imported; GIL enabled={enabled}")
        if enabled:
            print(f"ERROR: optional module {module_name!r} enabled the GIL.")
            return 1

    from app.config import get_settings

    settings = get_settings()
    provider_modules = {
        "aws_s3": ("boto3",),
        "supabase": ("boto3",),
        "azure_blob": ("azure.storage.blob",),
        "azure_files": ("azure.storage.fileshare",),
        "gcp": ("google.cloud.storage",),
    }
    configured_modules: list[str] = []
    if settings.storage.enabled:
        for target in settings.storage.targets:
            configured_modules.extend(provider_modules.get(target.provider, ()))
            if target.provider in {"azure_blob", "azure_files"} and target.config.use_default_credential:
                configured_modules.append("azure.identity")
    for module_name in dict.fromkeys(configured_modules):
        try:
            importlib.import_module(module_name)
        except ImportError as exc:
            print(
                f"ERROR: configured storage provider requires optional module "
                f"{module_name!r}: {exc}"
            )
            return 1
        enabled = gil_enabled()
        print(f"{module_name}: configured provider imported; GIL enabled={enabled}")
        if enabled:
            print(f"ERROR: importing configured storage module {module_name!r} enabled the GIL.")
            return 1
    from argon2 import PasswordHasher

    hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    probe = hasher.hash("fastapi-kernel-free-threading-self-test")
    assert hasher.verify(probe, "fastapi-kernel-free-threading-self-test")
    if gil_enabled():
        print("ERROR: the Argon2 operation enabled the GIL.")
        return 1
    print("PASS: required imports and Argon2 self-test preserved free-threaded execution.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
