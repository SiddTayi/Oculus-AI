"""Rules file: pydantic models, YAML loading and precise validation errors (NDG-6)."""
from __future__ import annotations

import re
from datetime import time as dtime
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from .dsl import ConditionError, Node, collect_fields, parse_condition
from .util import parse_duration, parse_hhmm

Priority = Literal["low", "normal", "high"]
EventType = Literal["presence", "stress_level", "person_entered"]
Duration = Annotated[float, BeforeValidator(parse_duration)]
HHMM = Annotated[dtime, BeforeValidator(parse_hhmm)]


class _Loader(yaml.SafeLoader):
    """YAML 1.2-style booleans: only true/false. Stock YAML 1.1 turns the key `on:` into True."""


_Loader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf"))


class RulesError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


class GlobalCfg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: str = "America/Chicago"
    quiet_hours: tuple[HHMM, HHMM] | None = None
    max_per_hour: int = Field(2, ge=1)
    daily_budget: int = Field(4, ge=0)
    high_reserve: int = Field(1, ge=0)
    focus_mode_suppresses: list[Priority] = ["low"]

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception:
            raise ValueError(f"unknown timezone {v!r}")
        return v


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    enabled: bool = True
    priority: Priority = "normal"
    when: dict[str, Any]
    on: EventType | None = None
    between: tuple[HHMM, HHMM] | None = None
    for_: Duration = Field(0.0, alias="for")
    cooldown: Duration = 0.0
    rearm: Literal["on_clear", "on_cooldown"] = "on_cooldown"
    template: str = Field(min_length=1)
    llm_phrase: bool = False
    focus_ok: bool = False
    respect_global_quiet_hours: bool = True
    quiet_hours: tuple[HHMM, HHMM] | None = None

    @field_validator("when")
    @classmethod
    def _when(cls, v: dict[str, Any]) -> dict[str, Any]:
        try:
            parse_condition(v)
        except ConditionError as e:
            raise ValueError(str(e))
        return v

    @model_validator(mode="after")
    def _cross(self) -> "Rule":
        fields = collect_fields(parse_condition(self.when))
        if self.on is None and any(f.startswith("event.") for f in fields):
            raise ValueError("'event.*' fields need an 'on:' event trigger")
        if self.on is not None and self.for_:
            raise ValueError("'for' cannot be combined with 'on' (event rules fire on the event)")
        return self

    @property
    def node(self) -> Node:
        return parse_condition(self.when)


class RuleSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    global_: GlobalCfg = Field(GlobalCfg(), alias="global")
    rules: list[Rule]

    @model_validator(mode="after")
    def _unique(self) -> "RuleSet":
        ids = [r.id for r in self.rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate rule ids: {dup}")
        return self

    def enabled_rules(self) -> list[Rule]:
        return [r for r in self.rules if r.enabled]

    def get(self, rule_id: str) -> Rule | None:
        return next((r for r in self.rules if r.id == rule_id), None)


def _fmt(e: ValidationError) -> list[str]:
    out = []
    for err in e.errors():
        loc = ".".join(str(p) for p in err["loc"])
        msg = err["msg"].removeprefix("Value error, ")
        out.append(f"{loc}: {msg}" if loc else msg)
    return out


def parse_rules(text: str) -> RuleSet:
    try:
        raw = yaml.load(text, Loader=_Loader)  # noqa: S506 (SafeLoader subclass)
    except yaml.YAMLError as e:
        raise RulesError([f"invalid YAML: {e}"])
    if not isinstance(raw, dict):
        raise RulesError(["rules file must be a YAML mapping"])
    try:
        return RuleSet.model_validate(raw)
    except ValidationError as e:
        raise RulesError(_fmt(e))


def load_rules(path: str | Path) -> RuleSet:
    try:
        text = Path(path).read_text()
    except OSError as e:
        raise RulesError([f"cannot read {path}: {e.strerror or e}"])
    return parse_rules(text)
