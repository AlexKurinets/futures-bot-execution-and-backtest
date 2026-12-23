import dataclasses
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from tradebot.config import Account, load_config  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def cfg():
    return load_config()


@pytest.fixture(scope="session")
def loose_cfg(cfg):
    """The same bots with limits wide enough that risk checks never change an order."""
    bots = {n: dataclasses.replace(b, daily_loss_limit=1e12) for n, b in cfg.bots.items()}
    return dataclasses.replace(cfg, bots=bots, account=Account(max_contracts=1000, daily_loss_limit=1e12))


@pytest.fixture
def pg_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    return url
