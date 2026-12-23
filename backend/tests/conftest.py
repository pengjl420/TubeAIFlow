"""Isolate application state before test modules import app.config or app.database."""

import atexit
import logging
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


if "app.config" in sys.modules or "app.database" in sys.modules:
    raise pytest.UsageError("Application loaded before test isolation. Run pytest in a fresh process.")

# Never inherit a desktop installation's data root. Keep the directory alive
# until process exit so background workers can finish using it.
_root = TemporaryDirectory(prefix="tube-pytest-", ignore_cleanup_errors=True)
os.environ["TUBE_DATA_ROOT"] = _root.name


@atexit.register
def _close_test_state():
    # Windows cannot remove open SQLite files or log files.
    engine = getattr(sys.modules.get("app.database"), "engine", None)
    if engine is not None:
        engine.dispose()
    logging.shutdown()
    _root.cleanup()


@pytest.fixture
def isolated_workspace(tmp_path):
    from app.config import DEFAULT_WORKSPACE_DIR
    from app.database import engine

    workspace = Path(_root.name).resolve() / "workspace"
    if DEFAULT_WORKSPACE_DIR != workspace or engine.url.database != str(workspace / "app.db"):
        pytest.fail("Refusing destructive test outside the isolated pytest workspace")
    return tmp_path
