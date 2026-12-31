import pytest
from pydantic import ValidationError

from mcp_gateway.config import Rule
from mcp_gateway.policy import Policy, RateLimiter

NUM = {"type": "number", "maximum": 100}


def rule(action, tools="shop__refund", roles="support", **when):
    return Rule(roles=[roles], tools=[tools], action=action, when=when)


def decide(rules, args=None, tool="shop__refund", roles=("support",)):
    return Policy(rules).decide(list(roles), tool, args or {}).action


def test_default_is_deny():
    assert decide([]) == "deny"
    assert decide([rule("allow")], roles=["other"]) == "deny"
    assert decide([rule("allow")], tool="shop__refund_all") == "deny"


@pytest.mark.parametrize("order", [1, -1])
def test_strictest_rule_wins_in_any_order(order):
    assert decide([rule("allow"), rule("approve")][::order]) == "approve"
    assert decide([rule("allow", "*"), rule("deny"), rule("approve")][::order]) == "deny"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"amount": 100}, "allow"),
        ({"amount": 101}, "deny"),
        ({"amount": "50"}, "deny"),
        ({"amount": "9999"}, "deny"),
        ({"amount": True}, "deny"),
        ({"amount": None}, "deny"),
        ({}, "deny"),
    ],
)
def test_conditions_fail_closed(args, expected):
    assert decide([rule("allow", amount=NUM)], args) == expected


def test_conditions_must_be_typed_and_valid():
    for bad in ({"maximum": 100}, {"type": "nonsense"}):
        with pytest.raises(ValidationError):
            rule("allow", amount=bad)


def test_visibility():
    assert Policy([rule("allow", amount=NUM)]).visible(["support"], "shop__refund")
    assert Policy([rule("allow"), rule("deny", amount=NUM)]).visible(["support"], "shop__refund")
    assert not Policy([rule("allow"), rule("deny")]).visible(["support"], "shop__refund")
    assert not Policy([]).visible(["support"], "shop__refund")


def test_rate_limit_window():
    now = [0.0]
    limiter = RateLimiter(lambda: now[0])
    assert [limiter.allow("a", 2) for _ in range(3)] == [True, True, False]
    assert limiter.allow("b", 2)
    now[0] = 61
    assert limiter.allow("a", 2)
