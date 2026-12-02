from __future__ import annotations

from datetime import time
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

from .memory.timeutil import parse_hhmm


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    vision_url: str = "http://localhost:8100"
    alexa_bridge_url: str = "http://localhost:8200"
    nudge_url: str = "http://localhost:8300"
    upstream_timeout_s: float = 2.0

    dashboard_host: str = "0.0.0.0"
    dashboard_port: int = 8400
    dashboard_allowed_cidrs: str = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10"
    dashboard_token: str = ""

    tz_name: str = "America/Chicago"
    memory_db_path: str = "./data/memory.db"
    memory_day_start: str = "04:00"
    memory_break_min: int = 5
    memory_minute_retention_days: int = 30
    memory_retention_days: int = 365

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)

    @property
    def day_start(self) -> time:
        return parse_hhmm(self.memory_day_start)


@lru_cache
def get_settings() -> Settings:
    return Settings()
