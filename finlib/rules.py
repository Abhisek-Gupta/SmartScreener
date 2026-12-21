"""Calculation rules: the limits the import, the series, the share counts and the ratios use, as settings (docs/valuation_design.md §4.1).

Unlike the valuation settings they are one value for all companies, so that every company's ratios are made alike. Each acts
at a stage: ``import`` (checks of a filing; applied when filings are read again), ``calculate`` (series, share counts, ratios;
applied when the companies are calculated again), ``actions`` (corporate actions from the exchanges' files) or ``display`` (worked out
when a page is opened: applies at once, nothing stored).

The rules in force are kept for the process: :func:`use` sets them (the web application from its database, a command from a
file), :func:`rule` reads one. A rule never given has its default, so finlib alone behaves as it always did.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from finlib.valuation.settings import RULE_SPECS

RULES = RULE_SPECS

STAGE = {name: "calculate" for name in RULES} | {
    "check_tolerance": "import", "solvency_minimum": "import", "year_end_window_days": "import", "same_event_days": "actions",
    "peers_shown": "display", "peers_least": "display", "dividend_yield_days": "display", "negative_fcf_years": "display"}

# The groups of the Settings page, in order.
GROUPS = {
    "Ratios": ("ratio_cost_of_debt", "lease_rate", "min_cogs_share", "days_in_year", "average_balances"),
    "Banks, NBFCs and insurers": ("solvency_scale_limit", "solvency_minimum"),
    "Share counts": ("shares_count_tol", "shares_ratio_tol", "shares_buyback_tol", "shares_notable", "shares_equity_tol"),
    "Series of years": ("reclassified", "unit_jump"),
    "Reading filings": ("check_tolerance", "year_end_window_days"),
    "Corporate actions": ("same_event_days",),
    "Company pages": ("peers_shown", "peers_least", "dividend_yield_days", "negative_fcf_years"),
}

_current: dict[str, Any] = {}


def rule(name: str) -> Any:
    """The value in force of a rule."""
    return _current[name] if name in _current else RULES[name].default


def current() -> dict[str, Any]:
    return {name: rule(name) for name in RULES}


def set_rules(values: Mapping[str, Any]) -> None:
    """Make ``values`` the rules in force (the others at their defaults)."""
    unknown = set(values) - set(RULES)
    if unknown:
        raise KeyError(f"no calculation rule {', '.join(sorted(unknown))}")
    _current.clear()
    _current.update(values)


@contextmanager
def use(values: Mapping[str, Any]) -> Iterator[None]:
    """The rules in force inside the block."""
    before = dict(_current)
    set_rules(values)
    try:
        yield
    finally:
        _current.clear()
        _current.update(before)


def fingerprint(stage: str = "calculate") -> str:
    """Of the rules of a stage that differ from their defaults: empty when all are defaults, so stored results stay current."""
    changed = {n: rule(n) for n in RULES if STAGE[n] == stage and rule(n) != RULES[n].default}
    return hashlib.sha256(json.dumps(changed, sort_keys=True, default=str).encode()).hexdigest()[:16] if changed else ""
