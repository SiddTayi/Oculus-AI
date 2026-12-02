from pathlib import Path

import pytest

from oculus_nudge.rules import RulesError, parse_rules
from conftest import RULES_PATH

BASE = """
version: 1
global: {timezone: America/Chicago, quiet_hours: ["23:30", "07:30"], max_per_hour: 2, daily_budget: 4, high_reserve: 1}
rules:
  - id: r1
    priority: low
    when: {field: present, eq: true}
    cooldown: 5m
    template: "hi"
"""


def err(text: str) -> str:
    with pytest.raises(RulesError) as e:
        parse_rules(text)
    return "\n".join(e.value.errors)


def test_default_rules_load(ruleset):
    assert [r.id for r in ruleset.rules] == ["stress_break", "stand_up", "sleep", "welcome_back", "second_person"]
    assert [r.id for r in ruleset.enabled_rules()] == ["stress_break", "stand_up", "sleep", "welcome_back"]
    sb = ruleset.get("stress_break")
    assert sb.for_ == 1200 and sb.cooldown == 3600 and sb.rearm == "on_clear" and sb.llm_phrase
    assert ruleset.get("sleep").respect_global_quiet_hours is False
    assert ruleset.get("second_person").enabled is False


def test_base_is_valid():
    assert parse_rules(BASE).rules[0].id == "r1"


def test_bad_yaml():
    assert "invalid YAML" in err("version: [1\n")


def test_not_a_mapping():
    assert "mapping" in err("- 1\n- 2\n")


def test_unknown_rule_key():
    assert "evil" in err(BASE.replace("cooldown: 5m", "cooldown: 5m\n    evil: 1"))


def test_unknown_field():
    msg = err(BASE.replace("field: present", "field: nope.nada"))
    assert "rules.0.when" in msg and "unknown field 'nope.nada'" in msg


def test_unknown_op():
    assert "unknown operator 'matches'" in err(BASE.replace("eq: true", "matches: true"))


def test_bad_priority():
    assert "priority" in err(BASE.replace("priority: low", "priority: urgent"))


def test_bad_duration_and_time():
    assert "invalid duration" in err(BASE.replace("5m", "5 fortnights"))
    assert "invalid time" in err(BASE.replace('"07:30"', '"25:99"'))


def test_bad_timezone():
    assert "unknown timezone" in err(BASE.replace("America/Chicago", "Mars/Olympus"))


def test_duplicate_ids():
    dup = BASE + "  - id: r1\n    when: {field: present, eq: true}\n    template: x\n"
    assert "duplicate rule ids" in err(dup)


def test_event_field_needs_on():
    assert "need an 'on:'" in err(BASE.replace("field: present", "field: event.faces"))


def test_for_with_on_rejected():
    assert "cannot be combined" in err(BASE.replace("cooldown: 5m", "cooldown: 5m\n    on: presence\n    for: 1m"))


def test_leaf_needs_exactly_one_op():
    assert "exactly one operator" in err(BASE.replace("eq: true", "eq: true, gt: 1"))


def test_combinator_must_be_alone():
    assert "only key" in err(BASE.replace("{field: present, eq: true}", "{all: [{field: present, eq: true}], not: {field: present, eq: true}}"))


def test_string_payload_is_just_data():
    # nothing in the DSL evaluates code: a hostile value is only ever compared
    r = parse_rules(BASE.replace("eq: true", "eq: \"__import__('os').system('x')\""))
    assert r.rules[0].id == "r1"


def test_missing_file():
    with pytest.raises(RulesError):
        from oculus_nudge.rules import load_rules
        load_rules(Path("/nonexistent/rules.yaml"))


def test_no_eval_in_source():
    src = "".join(p.read_text() for p in (RULES_PATH.parent / "src" / "oculus_nudge").glob("*.py"))
    assert "eval(" not in src.replace("evaluate(", "").replace("def eval", "")
    assert "exec(" not in src
