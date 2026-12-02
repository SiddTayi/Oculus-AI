"""Settings from env / .env. Paths are relative to the working directory (the service dir)."""
from __future__ import annotations

from datetime import time as dtime
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .util import parse_duration, parse_hhmm


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    vision_url: str = "http://localhost:8100"
    alexa_bridge_url: str = "http://localhost:8200"
    dashboard_url: str = "http://localhost:8400"
    nudge_host: str = "127.0.0.1"
    nudge_port: int = 8300
    nudge_rules_path: str = "rules.yaml"
    nudge_state_db: str = "data/nudge_state.db"
    nudge_monthly_budget: int = 120
    nudge_day_start: dtime = dtime(4, 0)
    nudge_low_cutoff: dtime = dtime(18, 0)
    nudge_gap_tolerance: float = 60.0
    nudge_llm_phrasing: bool = False
    nudge_llm_timeout_s: float = 4.0
    nudge_dry_run: bool = False
    tz_name: str | None = None

    @field_validator("nudge_day_start", "nudge_low_cutoff", mode="before")
    @classmethod
    def _t(cls, v: object) -> object:
        return parse_hhmm(v) if isinstance(v, str) else v

    @field_validator("nudge_gap_tolerance", mode="before")
    @classmethod
    def _d(cls, v: object) -> float:
        return parse_duration(v)

    @field_validator("tz_name", mode="before")
    @classmethod
    def _tz(cls, v: object) -> object:
        return v or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
