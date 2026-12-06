import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def match_raw() -> dict:
    return json.loads((FIXTURES / "match_sample.json").read_text(encoding="utf-8"))


@pytest.fixture
def sample_game_path() -> Path:
    return REPO_ROOT / "fixtures" / "sample_game.jsonl"
