from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


BACKEND_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def ensure_demo_assets() -> None:
    demo_db = BACKEND_ROOT / "app" / "data" / "demo_ecommerce.sqlite"
    rag_db = BACKEND_ROOT / "app" / "data" / "rag_index.sqlite"
    if not demo_db.exists():
        subprocess.run(
            [sys.executable, "scripts/generate_demo_db.py"],
            cwd=BACKEND_ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    if not rag_db.exists():
        subprocess.run(
            [sys.executable, "scripts/build_rag_index.py"],
            cwd=BACKEND_ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
