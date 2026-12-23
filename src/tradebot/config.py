"""Load the instrument specs and the bot configuration."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .depth import DepthModel, load_depth

ROOT = Path(os.environ.get("TRADEBOT_ROOT", Path(__file__).resolve().parents[2]))
CONFIG_DIR = Path(os.environ.get("TRADEBOT_CONFIG", ROOT / "config"))
DATA_DIR = Path(os.environ.get("TRADEBOT_DATA", ROOT / "data"))
RESEARCH_DIR = Path(os.environ.get("TRADEBOT_RESEARCH", ROOT / "research"))
REPORTS_DIR = Path(os.environ.get("TRADEBOT_REPORTS", ROOT / "reports"))


@dataclass(frozen=True)
class Instrument:
    symbol: str
    tick_size: float
    tick_value: float
    commission: float
    collar_ticks: int

    @property
    def point_value(self) -> float:
        return self.tick_value / self.tick_size

    def round_price(self, price: float) -> float:
        return round(round(price / self.tick_size) * self.tick_size, 10)

    def ticks(self, price_diff: float) -> float:
        return price_diff / self.tick_size


@dataclass(frozen=True)
class Bot:
    name: str
    contract: str
    source: str
    kind: str
    size: int
    max_contracts: int
    daily_loss_limit: float
    params: dict
    grid: dict = field(default_factory=dict)

    @property
    def stop_ticks(self) -> int | None:
        return self.params.get("stop_ticks")

    @property
    def target_ticks(self) -> int | None:
        return self.params.get("target_ticks")

    def with_params(self, params: dict) -> "Bot":
        merged = dict(self.params)
        merged.update(params)
        return Bot(self.name, self.contract, self.source, self.kind, self.size, self.max_contracts,
                   self.daily_loss_limit, merged, self.grid)


@dataclass(frozen=True)
class Account:
    max_contracts: int
    daily_loss_limit: float


@dataclass(frozen=True)
class RiskSettings:
    order_rate_per_minute: int
    stale_data_seconds: float
    reconcile_seconds: int
    disconnect_alert_seconds: int


@dataclass(frozen=True)
class Holdout:
    train_start: str
    train_end: str
    final_start: str
    final_end: str


@dataclass(frozen=True)
class Config:
    instruments: dict[str, Instrument]
    bots: dict[str, Bot]
    account: Account
    risk: RiskSettings
    holdout: Holdout
    depth: DepthModel

    def bot(self, name: str) -> Bot:
        return self.bots[name]

    def inst(self, symbol: str) -> Instrument:
        return self.instruments[symbol]


def load_instruments(path: Path | None = None) -> dict[str, Instrument]:
    raw = yaml.safe_load((path or CONFIG_DIR / "instruments.yaml").read_text())
    return {sym: Instrument(symbol=sym, **spec) for sym, spec in raw.items()}


def load_config(config_dir: Path | None = None, frozen: Path | None = None) -> Config:
    """Read config/*.yaml. With ``frozen``, each bot's params are overlaid with the frozen set."""
    cdir = Path(config_dir or CONFIG_DIR)
    instruments = load_instruments(cdir / "instruments.yaml")
    raw = yaml.safe_load((cdir / "bots.yaml").read_text())
    bots = {name: Bot(name=name, **spec) for name, spec in raw["bots"].items()}
    for b in bots.values():
        if b.contract not in instruments:
            raise ValueError(f"{b.name}: unknown contract {b.contract}")
        if b.source not in ("python", "webhook"):
            raise ValueError(f"{b.name}: source must be python or webhook")
        if not 1 <= b.size <= b.max_contracts:
            raise ValueError(f"{b.name}: size must be between 1 and max_contracts")
    if frozen is not None and Path(frozen).exists():
        fz = json.loads(Path(frozen).read_text())
        bots = {n: b.with_params(fz["params"].get(n, {})) for n, b in bots.items()}
    return Config(
        instruments=instruments,
        bots=bots,
        account=Account(**raw["account"]),
        risk=RiskSettings(**raw["risk"]),
        holdout=Holdout(**raw["holdout"]),
        depth=load_depth(cdir / "depth.yaml"),
    )


def default_depth() -> DepthModel:
    return load_depth(CONFIG_DIR / "depth.yaml")


def frozen_path() -> Path:
    return RESEARCH_DIR / "frozen-params.json"
