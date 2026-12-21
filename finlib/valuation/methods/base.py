"""What a valuation method is, and the list of them (docs/valuation_design.md §3a).

A method turns one company's series and the settings into a :class:`~finlib.valuation.report.Report`: the range of values per share
(``low``, the base value, ``high``), the status and its reasons (the :class:`~finlib.valuation.inputs.Case`), and what the method
needs to be understood (its inputs and their sources). Everything around it is shared and does not know which method ran: the
market data (:func:`finlib.valuation.report.market_settings`), the settings, the record that is stored, the portal's columns.

To add a method (the DCF in :mod:`finlib.valuation.methods.dcf` is the model):

1. subclass :class:`ValuationMethod` in ``finlib/valuation/methods/<name>.py``, give it a ``key`` and a ``label``, say which company
   types it is for, and write :meth:`~ValuationMethod.report`; build on :class:`~finlib.valuation.inputs.CaseBuilder` for the shares and
   the bridge from the business to the equity, so that every method reads them alike;
2. decorate the class with :func:`register`, and import its module in ``finlib/valuation/methods/__init__.py``;
3. its own settings go in ``SPECS`` of ``finlib/valuation/settings.py`` (they are then on the Settings page and in the settings file);
4. :data:`DEFAULT_BY_TYPE` says which method a company type gets as its default value (the owner can choose otherwise per type or
   industry on the Settings page); give the settings ``Spec(..., method="<key>")`` so that they are shown under the method.

Nothing of the DCF needs to change for that.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from datetime import date
from typing import TYPE_CHECKING, ClassVar, Protocol

if TYPE_CHECKING:
    from finlib.market import MarketSnapshot
    from finlib.timeseries import CompanySeries
    from finlib.valuation.inputs import Dividends
    from finlib.valuation.report import Report
    from finlib.valuation.settings import Settings


class MethodResult(Protocol):
    """What the portal, the stored record and the screens read of any method's result (the DCF's :class:`~finlib.valuation.dcf.DCFResult`
    has more). ``Report.low`` and ``Report.high`` are the range around ``value_per_share``; they are set by the method."""

    value_per_share: float
    upside: float | None

    def summary(self) -> dict[str, float | None]:
        """Numbers for the record, by name; ``value_per_share`` and ``upside`` among them."""


class ValuationMethod(ABC):
    """One way of valuing a company."""

    key: ClassVar[str]                                    # short name, in records and settings: "dcf"
    label: ClassVar[str]                                  # for people: "Discounted cash flow"
    company_types: ClassVar[tuple[str, ...] | None] = None    # the types it is meant for; None: any
    needs_cash_flows: ClassVar[bool] = False              # whether it reads the cash-flow statement (a bank's filing has none to use)

    @classmethod
    def applies_to(cls, company_type: str) -> bool:
        return cls.company_types is None or company_type in cls.company_types

    @abstractmethod
    def report(self, series: CompanySeries, settings: Settings | None = None, actions: Iterable[tuple[date, float]] = (),
               face_value: float | None = None, today: date | None = None, snapshot: MarketSnapshot | None = None,
               compare: bool = True, reverse: bool = True, memo: dict | None = None, dividends: Dividends | None = None,
               failed_checks: int = 0) -> Report:
        """The valuation of one company. ``compare``: also what costs several times the value itself (other settings of the method,
        sensitivity, Monte Carlo). ``reverse``: also what the price implies. ``failed_checks``: accounting checks failed in the
        filings used, which make the value weak at best (D1). Set ``Report.method`` to :attr:`key`."""


_METHODS: dict[str, type[ValuationMethod]] = {}


def register(cls: type[ValuationMethod]) -> type[ValuationMethod]:
    """Class decorator: make the method known under its ``key``."""
    if cls.key in _METHODS and _METHODS[cls.key] is not cls:
        raise ValueError(f"valuation method {cls.key!r} is registered twice")
    _METHODS[cls.key] = cls
    return cls


def get_method(key: str) -> type[ValuationMethod]:
    try:
        return _METHODS[key]
    except KeyError:
        raise KeyError(f"no valuation method {key!r}; known: {', '.join(_METHODS)}") from None


def methods() -> dict[str, type[ValuationMethod]]:
    return dict(_METHODS)


def methods_for(company_type: str) -> list[type[ValuationMethod]]:
    """The methods meant for a company type."""
    return [m for m in _METHODS.values() if m.applies_to(company_type)]


# The default method of each company type: the one place that says which type is valued how. Only the DCF exists today, so every
# type has it; for banks, NBFCs and insurers it is not meaningful (the portal says so) until their methods are added here.
DEFAULT_BY_TYPE: dict[str, str] = {"non_financial": "dcf", "bank": "dcf", "nbfc": "dcf", "insurer": "dcf", "unknown": "dcf"}
FALLBACK_METHOD = "dcf"


def default_method(company_type: str = "", chosen: Mapping[str, str] | None = None) -> str:
    """The key of the method that gives a company's default value: the owner's choice for the type (``chosen``, from the database)
    if it names a method that exists, else :data:`DEFAULT_BY_TYPE`, else the DCF."""
    if chosen and chosen.get(company_type) in _METHODS:
        return chosen[company_type]
    return DEFAULT_BY_TYPE.get(company_type, FALLBACK_METHOD)
