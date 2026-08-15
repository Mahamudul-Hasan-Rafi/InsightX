"""
tests/conftest.py
─────────────────
Shared pytest setup for the InsightX API test suite.

Ensures the `api/` directory (the project root for the backend) is importable
as the top-level package root, so `import app...` works no matter which
directory pytest is invoked from. We deliberately do NOT connect to any
database here — every test in test_alembic_migrations.py is a pure static /
in-memory check (see that file's module docstring for why).
"""
from __future__ import annotations

import sys
from pathlib import Path

# api/tests/conftest.py  ->  parents[1] == api/
_API_DIR = Path(__file__).resolve().parents[1]
if str(_API_DIR) not in sys.path:
    sys.path.insert(0, str(_API_DIR))
