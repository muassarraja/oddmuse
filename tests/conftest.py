"""Shared pytest fixtures for Oddmuse test suites."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest
from fastapi.testclient import TestClient

from oddmuse import WikiConfig, create_app


@pytest.fixture
def make_wiki(tmp_path: Path) -> Callable[..., tuple[TestClient, WikiConfig]]:
    """Factory fixture creating an isolated Oddmuse TestClient with custom WikiConfig options."""

    def _factory(**overrides) -> tuple[TestClient, WikiConfig]:
        data_dir = overrides.pop("data_dir", tmp_path / "wiki_data")
        overrides.setdefault("surge_protection", False)
        cfg = WikiConfig(data_dir=Path(data_dir), **overrides)
        app = create_app(cfg)
        return TestClient(app), cfg

    return _factory


@pytest.fixture
def client(make_wiki) -> TestClient:
    c, _ = make_wiki()
    return c
