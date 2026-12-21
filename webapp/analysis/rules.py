"""The calculation rules of the copy (finlib/rules.py), kept with the valuation settings in ``assumption`` (always for all companies).

Every job and page that reads filings, calculates or values first makes the stored rules those in force (:func:`apply`). The
versions stored with results include the rules that differ from their defaults, so changing a rule makes the stored ratios
and values out of date, and leaving all at their defaults changes nothing.
"""

from __future__ import annotations

import hashlib
from typing import Any

from finlib.rules import GROUPS, RULES, STAGE, fingerprint, set_rules
from finlib.sources.batch import rules_version
from finlib.valuation.settings import SettingError, parse_value
from finlib.valuation.store import valuation_version
from webapp.analysis.models import Assumption


def stored() -> dict[str, Any]:
    out = {}
    for a in Assumption.objects.filter(company=None, setting__in=list(RULES)):
        try:
            out[a.setting] = parse_value(a.setting, a.value)
        except SettingError:
            continue                                  # a value the page refused cannot be stored; one from an old version is left out
    return out


def apply() -> dict[str, Any]:
    """Make the stored rules those in force in this process. Returns them."""
    values = stored()
    set_rules(values)
    return values


def _with(version: str, stage: str) -> str:
    extra = fingerprint(stage)
    return hashlib.sha256((version + extra).encode()).hexdigest() if extra else version


def calculation_version() -> str:
    """The ``rules_version`` of a calculation now: the code's, and the calculation rules entered."""
    apply()
    return _with(rules_version(), "calculate")


def value_version() -> str:
    """The ``code_version`` of a value: the valuation's code, and the calculation rules in force (shares and ratios are made again)."""
    return _with(valuation_version(), "calculate")


def stages() -> dict[str, list[str]]:
    return {stage: [n for n in RULES if STAGE[n] == stage] for stage in ("calculate", "import", "actions", "display")}


STAGE_TEXT = {"calculate": "calculate again", "import": "read the filings again", "actions": "load the corporate actions again",
              "display": "open the next page (nothing is stored)"}


def show(name: str, value: Any) -> str:
    """A rule's value as it would be typed: rates as percentages, numbers as they are."""
    kind = RULES[name].kind
    if kind == "rate":
        return f"{value * 100:.4g}%"
    if kind == "number":
        return f"{value:,g}" if isinstance(value, float) else str(value)
    return str(value)


def entered() -> dict[str, Assumption]:
    return {a.setting: a for a in Assumption.objects.filter(company=None, setting__in=list(RULES))}


def set_rule(name: str, value: str, note: str = "") -> str:
    """Enter a rule for all companies (the page and ``manage.py rules`` both call this); the default or an empty value removes it.
    Returns what happened, in words. Raises SettingError for a value that is not allowed, KeyError for an unknown rule."""
    if name not in RULES:
        raise KeyError(f"no calculation rule {name}")
    value, note = value.strip(), note.strip()
    default = show(name, RULES[name].default)
    if not value or value == default:
        Assumption.objects.filter(company=None, setting=name).delete()
        return f"{name}: back to its default, {default}."
    parse_value(name, value)
    Assumption.objects.update_or_create(company=None, setting=name, defaults={"value": value, "note": note, "source": "", "as_of": None})
    return f"{name} = {value} for all companies; it applies when the program will {STAGE_TEXT[STAGE[name]]}."


def reset_rules(names: list[str] | None = None) -> list[str]:
    """Back to the defaults: the given rules, or all. Returns those that were entered."""
    qs = Assumption.objects.filter(company=None, setting__in=names or list(RULES))
    gone = sorted(qs.values_list("setting", flat=True))
    qs.delete()
    return gone


def changed_for_calculation() -> list[str]:
    """``name = value`` of the rules entered that change the stored ratios: what a company page says its figures were made with."""
    return [f"{n} = {a.value}" for n, a in entered().items() if STAGE[n] == "calculate"]
