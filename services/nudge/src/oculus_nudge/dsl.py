"""Safe condition language. Parsed into a tiny AST and interpreted; there is no eval anywhere."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

DERIVED = {"away_minutes", "stress_minutes", "local_hour"}
STATE_PATHS = {
    "present", "faces", "mode",
    "tracking.locked", "tracking.servo_angle",
    "expression.dominant",
    "vitals.heart_rate_bpm", "vitals.hr_confidence", "vitals.blink_rate_per_min", "vitals.perclos",
    "stress.score", "stress.level", "stress.calibrated", "stress.minutes_elevated",
    "session.present_minutes", "session.minutes_since_break",
}
EVENT_PATHS = {"event.present", "event.faces", "event.from", "event.to", "event.score"}
OPS = ("eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null")
_SCORES = {"neutral", "happy", "frown", "surprised", "tired"}


class ConditionError(ValueError):
    pass


@dataclass(frozen=True)
class Leaf:
    field: str
    op: str
    value: Any


@dataclass(frozen=True)
class Combo:
    kind: str  # all | any | not
    children: tuple["Node", ...]


Node = Leaf | Combo


def normalize_field(f: str) -> str:
    return f[len("state."):] if f.startswith("state.") else f


def valid_field(f: str) -> bool:
    f = normalize_field(f)
    if f in STATE_PATHS or f in EVENT_PATHS or f in DERIVED:
        return True
    return f.startswith("expression.scores.") and f.rsplit(".", 1)[1] in _SCORES


def parse_condition(raw: Any, path: str = "when") -> Node:
    if not isinstance(raw, dict):
        raise ConditionError(f"{path}: expected a mapping, got {type(raw).__name__}")
    keys = set(raw)
    if keys & {"all", "any", "not"}:
        if len(keys) != 1:
            raise ConditionError(f"{path}: a combinator must be the only key (got {sorted(keys)})")
        kind = next(iter(keys))
        body = raw[kind]
        if kind == "not":
            return Combo("not", (parse_condition(body, f"{path}.not"),))
        if not isinstance(body, list) or not body:
            raise ConditionError(f"{path}.{kind}: expected a non-empty list")
        return Combo(kind, tuple(parse_condition(c, f"{path}.{kind}[{i}]") for i, c in enumerate(body)))
    if "field" not in raw:
        raise ConditionError(f"{path}: leaf needs a 'field' (or use all/any/not)")
    ops = [k for k in raw if k != "field"]
    if len(ops) != 1:
        raise ConditionError(f"{path}: leaf needs exactly one operator from {list(OPS)}, got {ops}")
    op = ops[0]
    if op not in OPS:
        raise ConditionError(f"{path}: unknown operator {op!r}; allowed: {list(OPS)}")
    field = raw["field"]
    if not isinstance(field, str) or not valid_field(field):
        raise ConditionError(f"{path}: unknown field {field!r}")
    val = raw[op]
    if op in ("in", "not_in") and not isinstance(val, list):
        raise ConditionError(f"{path}: '{op}' needs a list")
    if op == "is_null" and not isinstance(val, bool):
        raise ConditionError(f"{path}: 'is_null' needs true or false")
    if op in ("lt", "lte", "gt", "gte") and (isinstance(val, bool) or not isinstance(val, (int, float))):
        raise ConditionError(f"{path}: '{op}' needs a number")
    return Leaf(normalize_field(field), op, val)


def collect_fields(node: Node) -> set[str]:
    if isinstance(node, Leaf):
        return {node.field}
    return set().union(*(collect_fields(c) for c in node.children))


def resolve(path: str, scope: dict[str, Any]) -> Any:
    """Look up a dotted path. 'event.*' hits scope['event']; derived names hit scope['derived'];
    everything else is the latest UserState (scope['state'])."""
    path = normalize_field(path)
    if path in DERIVED:
        return scope.get("derived", {}).get(path)
    root, _, rest = path.partition(".")
    cur: Any = scope.get("event") if root == "event" else scope.get("state")
    for part in (rest.split(".") if root == "event" else path.split(".")):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


_CMP: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
}


def evaluate(node: Node, scope: dict[str, Any]) -> bool:
    if isinstance(node, Combo):
        if node.kind == "all":
            return all(evaluate(c, scope) for c in node.children)
        if node.kind == "any":
            return any(evaluate(c, scope) for c in node.children)
        return not evaluate(node.children[0], scope)
    v = resolve(node.field, scope)
    if node.op == "is_null":
        return (v is None) == node.value
    if v is None:
        return False  # null leaf is false (spec A.2)
    try:
        return bool(_CMP[node.op](v, node.value))
    except TypeError:
        return False
