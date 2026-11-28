"""Shared fixtures.

Home Assistant fixtures are deliberately not autouse: ``test_espn.py`` and
``test_engine.py`` are plain pytest. HA test modules opt in with
``pytestmark = pytest.mark.usefixtures("enable_custom_integrations")``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def event_pregame() -> dict[str, Any]:
    return load_fixture("event_pregame.json")
