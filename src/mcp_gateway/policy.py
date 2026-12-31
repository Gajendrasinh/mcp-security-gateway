"""Authorization: default deny, and the strictest matching rule wins."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, Literal

from jsonschema import Draft202012Validator

from .config import Rule

Action = Literal["allow", "approve", "deny"]
_STRICTNESS: dict[Action, int] = {"allow": 0, "approve": 1, "deny": 2}


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str


class Policy:
    def __init__(self, rules: list[Rule]) -> None:
        self._rules = [
            (n, rule, {k: Draft202012Validator(v) for k, v in rule.when.items()})
            for n, rule in enumerate(rules, 1)
        ]

    @staticmethod
    def _targets(rule: Rule, roles: list[str], tool: str) -> bool:
        return bool({"*", *roles} & set(rule.roles)) and any(
            fnmatchcase(tool, pattern) for pattern in rule.tools
        )

    def decide(self, roles: list[str], tool: str, arguments: dict[str, Any]) -> Decision:
        best = Decision("deny", "no rule allows this call")
        matched = False
        for number, rule, conditions in self._rules:
            if not self._targets(rule, roles, tool):
                continue
            if not all(k in arguments and v.is_valid(arguments[k]) for k, v in conditions.items()):
                continue
            if not matched or _STRICTNESS[rule.action] > _STRICTNESS[best.action]:
                best = Decision(rule.action, f"rule {number}")
            matched = True
        return best

    def visible(self, roles: list[str], tool: str) -> bool:
        """Show a tool only if some call to it could succeed."""
        rules = [r for _, r, _ in self._rules if self._targets(r, roles, tool)]
        if any(r.action == "deny" and not r.when for r in rules):
            return False
        return any(r.action != "deny" for r in rules)


class RateLimiter:
    """Sliding one-minute window for each client."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}

    def allow(self, client: str, per_minute: int) -> bool:
        now = self._clock()
        calls = self._calls.setdefault(client, deque())
        while calls and calls[0] <= now - 60:
            calls.popleft()
        if len(calls) >= per_minute:
            return False
        calls.append(now)
        return True
