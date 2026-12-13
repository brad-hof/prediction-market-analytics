"""Load sport settings from config/sports.yaml and runtime settings from the environment."""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "sports.yaml"


@dataclass(frozen=True)
class Sport:
    name: str
    series: str
    season_months: frozenset[int]
    first_data: dt.date

    def in_season(self, day: dt.date) -> bool:
        return day.month in self.season_months


@dataclass(frozen=True)
class Config:
    backfill_start: dt.date
    sports: dict[str, Sport]


def load(path: Path = CONFIG_PATH) -> Config:
    raw = yaml.safe_load(path.read_text())
    sports = {}
    for name, s in raw["sports"].items():
        months = frozenset(s["season_months"])
        if not months or not months <= set(range(1, 13)):
            raise ValueError(f"{name}: season_months must be months 1-12")
        sports[name] = Sport(name, s["series"], months, s["first_data"])
    return Config(raw["backfill_start"], sports)


def bucket() -> str:
    """S3 bucket name. Kept out of the repo because it contains the AWS account ID."""
    name = os.environ.get("PMA_BUCKET")
    if not name:
        raise RuntimeError("Set PMA_BUCKET (see .env.example)")
    return name


S3_PREFIX = os.environ.get("PMA_PREFIX", "pma")
