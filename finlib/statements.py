"""One financial statement of one basis, in canonical fields and ₹ crore.

Every importer produces this shape, so validation, the multi-year merge and the ratios do
not depend on where the figures came from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from finlib.taxonomy import Statement


@dataclass
class StatementData:
    statement: Statement
    years: list[int]                              # fiscal years, newest first
    unit: Any                                     # printed unit (PDF only)
    step: float                                   # smallest reported increment, in crore
    values: dict[str, dict[int, float]]           # field → year → ₹ crore
    mapped: list[Any] = field(default_factory=list)    # source rows; ``.field`` is None if unmapped
    pages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    refs: dict[str, dict[int, str]] = field(default_factory=dict)     # field → year → source reference
    flags: dict[str, dict[int, tuple[str, ...]]] = field(default_factory=dict)

    def unmapped(self) -> list[Any]:
        return [m for m in self.mapped if m.field is None]

    def get(self, name: str, year: int) -> float | None:
        return self.values.get(name, {}).get(year)
