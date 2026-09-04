"""Shared pytest setup: project root on sys.path and the `live` (real network) marker."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_configure(config: pytest.Config) -> None:
    """Register the `live` marker so `-m "not live"` runs offline unit tests only."""
    config.addinivalue_line("markers", "live: hits the real network (SEC, Yahoo Finance); select with -m live")
