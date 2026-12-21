"""One share basis for all years: splits and bonus issues (rule D11).

A split or bonus issue multiplies the shares without changing the business, so EPS, book value and
dividends per share of earlier years must be divided by the same factor. A merger or a fresh issue
also raises the share count, but there EPS must stay as it is. The filings tell them apart:

* the face value changes → split (or consolidation), certain;
* paid-up capital rises by a simple bonus ratio, the EPS of that year already uses the new count for
  the whole year (accounting rules require it for a bonus), and no money or business came in → bonus;
  (a buyback in the same year may leave the rise a little below the ratio);
* it rises in another way → shares were issued, no adjustment;
* the evidence is missing or contradictory → earlier per-share figures are missing, with a note.

Filed EPS may already be on a later basis: comparatives are restated, and a bonus between the year
end and the board meeting is included. Profit ÷ EPS shows which share count was used. All figures are
put on the basis of the latest EPS. Stated actions (``actions``, from the corporate actions file) replace the
detection. One just before a year end may reach the capital only in the next year; the share count decides.

The filings are taken as right. A face value or paid-up capital that seems wrong gets a warning and is used as filed; the
user corrects it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import log

import numpy as np
import pandas as pd
from finlib.rules import rule

# Shares after ÷ before for usual bonus issues: a new shares for every b held.
BONUS_RATIOS = sorted({1 + a / b for b in range(1, 6) for a in range(1, 11)} | {1.1})
FACE_VALUES = (0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 20, 25, 50, 100, 500, 1000)     # ₹, that shares have
# Tolerances are rules (finlib/rules.py): shares_ratio_tol, shares_buyback_tol, shares_count_tol, shares_notable, shares_equity_tol.


@dataclass
class ShareBasis:
    shares: pd.Series                       # year-end shares in crore, as filed
    later: pd.Series                        # factor from that count to the latest basis; NaN = unknown
    factors: dict[int, float] = field(default_factory=dict)     # year → split / bonus factor
    notes: list[str] = field(default_factory=list)
    doubts: dict[int, str] = field(default_factory=dict)        # year → warning: its face value seems wrong
    capital_doubts: dict[int, str] = field(default_factory=dict)        # year → warning: its paid-up capital seems wrong
    replaced: dict[int, str] = field(default_factory=dict)      # year → note: a filed figure EPS contradicts, replaced by one it confirms
    issues: dict[int, float] = field(default_factory=dict)      # year → rise of capital by a merger or fresh issue

    @property
    def adjusted_shares(self) -> pd.Series:
        return self.shares * self.later


def _col(fin: pd.DataFrame, name: str) -> pd.Series:
    return fin[name].astype(float) if name in fin.columns else pd.Series(np.nan, index=fin.index, dtype=float)


def _near(value: float, target: float, tol: float) -> bool:
    return abs(value / target - 1) <= tol


def _capital(fin: pd.DataFrame) -> pd.Series:
    return _col(fin, "paid_up_capital").where(lambda s: s > 0).fillna(_col(fin, "equity_share_capital").where(lambda s: s > 0))


def _counts(fin: pd.DataFrame, face_value: float | None = None) -> tuple[pd.Series, pd.Series]:
    """Year-end shares, and the average shares behind the filed EPS (both in crore)."""
    face = _col(fin, "face_value").where(lambda s: s > 0)
    if face.isna().all() and face_value:
        face = face.fillna(face_value)
    eps = _col(fin, "eps_basic")
    eps = eps.where(eps.abs() > 0.1)        # below that, rounding to 0.01 hides the count
    # All of the profit stands in for the owners' part only if there are no outside shareholders.
    alone = _col(fin, "profit_after_tax").where(_col(fin, "non_controlling_interest").fillna(0) == 0)
    owners = _col(fin, "pat_owners").fillna(alone)
    average = owners / eps
    return _capital(fin) / face, average.where(average > 0)


def confirmed_figures(fin: pd.DataFrame, listed: float | None = None) -> tuple[pd.DataFrame, dict[int, str]]:
    """Two sources agreeing beat a filed figure that seems wrong (decided 2026-12-16).

    Paid-up capital that differs from the balance sheet's share capital gives way to it, and a face value that differs
    from the exchange list's gives way to the list's, when EPS confirms the other count and not the filed one. Vesuvius
    FY2024 filed ₹202.3 crore paid-up capital (balance sheet and EPS: ₹20.3 crore); CEAT FY2026 a face value of ₹4,045.
    Returns a copy with those figures replaced, and year → note.
    """
    face = _col(fin, "face_value").where(lambda s: s > 0)
    if face.isna().all() and listed:
        face = face.fillna(listed)
    paid, balance = _col(fin, "paid_up_capital"), _col(fin, "equity_share_capital")
    _, average = _counts(fin, listed)
    out, notes, had_listed = fin, {}, False
    for year in fin.index:
        filed = _col(fin, "face_value").get(year, np.nan)
        # Only a face value the doubt rule would flag: one no share has, or a change back after the list's was filed.
        odd_face = bool(listed) and filed > 0 and filed != listed and (had_listed or filed not in FACE_VALUES)
        had_listed = had_listed or filed == listed
        avg = average.get(year, np.nan)
        if not avg > 0:
            continue
        p, b, f = paid[year], balance[year], face[year]
        if p > 0 and b > 0 and f > 0 and not _near(p, b, rule("shares_count_tol")) and not _near(avg, p / f, rule("shares_count_tol")) and _near(avg, b / f, rule("shares_count_tol")):
            out = out.copy() if out is fin else out
            out.loc[year, "paid_up_capital"] = b
            notes[year] = (f"FY{year}: paid-up capital filed as ₹{p:,.2f} crore, but the balance sheet's share capital is ₹{b:,.2f} crore "
                           "and EPS confirms it; that is used. Correct the filing if it is wrong")
            p = b
        capital = p if p > 0 else b
        if (odd_face and capital > 0 and not _near(avg, capital / filed, rule("shares_count_tol"))
                and _near(avg, capital / listed, rule("shares_count_tol"))):
            out = out.copy() if out is fin else out
            out.loc[year, "face_value"] = listed
            notes[year] = (notes.get(year, "") + "; " if year in notes else "") + (
                f"FY{year}: face value filed as ₹{filed:,.10g}, but the exchange list has ₹{listed:g} and EPS confirms it; that is used. "
                "Correct the filing if it is wrong")
    return out, notes


def _doubtful_faces(fin: pd.DataFrame, shares: pd.Series, average: pd.Series, listed: float | None) -> dict[int, str]:
    """Year → warning. A face value seems wrong if it differs from the exchange list's, EPS does not confirm it, and
    either no share has such a value or an earlier year had the list's."""
    if not listed:
        return {}
    out, had_listed = {}, False
    for year, value in _col(fin, "face_value").where(lambda s: s > 0).dropna().items():
        if value == listed:
            had_listed = True
        elif (had_listed or value not in FACE_VALUES) and not _near(average[year], shares[year], rule("shares_count_tol")):
            out[year] = (f"FY{year}: the filed face value of ₹{value:,.10g} seems wrong (the exchange list has ₹{listed:g}). "
                         "It is used as filed: check the filing, and correct the face value if needed")
    return out


def _doubtful_capital(fin: pd.DataFrame, shares: pd.Series, average: pd.Series) -> dict[int, str]:
    """Year → warning: paid-up capital differs from the balance sheet's share capital, and EPS does not confirm it."""
    paid, balance = _col(fin, "paid_up_capital"), _col(fin, "equity_share_capital")
    out = {}
    for year in fin.index:
        p, b = paid[year], balance[year]
        if p > 0 and b > 0 and not _near(p, b, rule("shares_count_tol")) and not _near(average[year], shares[year], rule("shares_count_tol")):
            out[year] = (f"FY{year}: paid-up capital (₹{p:,.2f} crore) differs from the balance sheet's share capital (₹{b:,.2f} crore), "
                         "and EPS does not confirm it. The paid-up capital is used as filed: check the filing, and correct it if needed")
    return out


def _bonus_ratio(raised: float, buyback: bool) -> float | None:
    """The usual bonus ratio behind a rise of capital. A buyback in the same period leaves it a little lower."""
    if any(_near(raised, r, rule("shares_ratio_tol")) for r in BONUS_RATIOS):
        return min(BONUS_RATIOS, key=lambda r: abs(raised - r))
    above = [r for r in BONUS_RATIOS if raised < r <= raised / (1 - rule("shares_buyback_tol"))] if buyback else []
    return above[0] if len(above) == 1 else None


def _bonus(fin: pd.DataFrame, before: int, year: int, raised: float, average: float | None) -> tuple[float | None, str]:
    """Factor of the bonus issue behind a rise of capital: 1 if it was none, None if the filings cannot tell."""
    g = lambda n, y: _col(fin, n).get(y, np.nan)  # noqa: E731
    bought = _col(fin, "share_buyback").loc[before + 1:year].abs().sum()
    ratio = _bonus_ratio(raised, bought > 0)
    if average is None:
        return None, "EPS does not show which share count it uses"
    if abs(average - 1) > rule("shares_count_tol"):
        return 1.0, "EPS does not use the new count for the whole year"
    paid = g("dividends_paid", year)
    unexplained = (g("total_equity", year) - g("total_equity", before) - g("total_comprehensive_income", year)
                   + abs(0.0 if np.isnan(paid) else paid) + bought)
    if year - before == 1 and not np.isnan(unexplained):
        if unexplained > rule("shares_equity_tol") * abs(g("total_equity", year)):
            return 1.0, "equity rose with it"
    else:
        proceeds = _col(fin, "share_issue_proceeds").loc[before + 1:year]
        proceeds = proceeds.sum() if len(proceeds) == year - before and proceeds.notna().all() else np.nan
        if np.isnan(proceeds):
            return None, "no balance sheet or cash flow shows whether money came in"
        if proceeds >= _capital(fin)[year] - _capital(fin)[before]:
            return None, "shares were also issued for money"
    return ratio, "" if ratio else "not a usual bonus ratio"


def _used_ahead(use: float, factor: float) -> float:
    """``factor`` if the EPS of a year already uses the share count of the year after, else 1."""
    if np.isnan(use) or not factor > 0:
        return 1.0
    return factor if abs(log(use / factor)) < abs(log(use)) else 1.0


def _place(actions: dict[int, float], shares: pd.Series, known: list[int]) -> tuple[dict[int, float], float]:
    """Move an action to the year whose share count has it. Second: the factor that even the latest count does not have yet."""
    shows = lambda count, factor: abs(log(count / factor)) < abs(log(count))  # noqa: E731
    out, late = dict(actions), 1.0
    steps = list(zip(known, known[1:]))
    for i, (before, year) in enumerate(steps):
        factor = out.get(year, 1.0)
        if factor == 1 or any(before < y < year for y in out) or shows(shares[year] / shares[before], factor):
            continue
        if year == known[-1]:
            if year == shares.index[-1]:
                late = out.pop(year)
            continue
        after = steps[i + 1][1]
        own = float(np.prod([f for y, f in out.items() if year < y <= after]))
        if abs(log(shares[after] / shares[year] / own / factor)) < abs(log(shares[after] / shares[year] / own)):
            out[after] = out.get(after, 1.0) * out.pop(year)
    return out, late


def share_basis(fin: pd.DataFrame, actions: Mapping[int, float] | None = None,
                face_value: float | None = None) -> ShareBasis:
    """Find splits and bonus issues. ``actions``: fiscal year → shares after ÷ before, as stated.

    ``face_value``, of the exchange list, is used only if the filings give none; a filed one is compared with it.
    """
    fin, replaced = confirmed_figures(fin.sort_index(), face_value)
    actions = dict(actions or {})
    shares, average = _counts(fin, face_value)
    out = ShareBasis(shares, pd.Series(1.0, index=fin.index))
    out.replaced = replaced
    out.notes += list(replaced.values())
    out.doubts = _doubtful_faces(fin, shares, average, face_value)
    out.capital_doubts = _doubtful_capital(fin, shares, average)
    out.notes += [*out.doubts.values(), *out.capital_doubts.values()]
    known = [y for y in fin.index if not np.isnan(shares[y])]
    if not known and not actions:
        return out

    actions, late = _place(actions, shares, known)

    # A bonus after the latest year end may already be in the latest EPS.
    ahead = 1.0
    if late != 1:
        ahead = late
        out.notes.append(f"FY{known[-1]}: the stated {late:g} shares for each one before are not yet in the year-end capital; "
                         "all per-share figures include them")
    elif known and known[-1] == fin.index[-1]:
        last = known[-1]
        use = average[last] / shares[last]
        fell = len(known) > 1 and shares[last] < (1 - rule("shares_count_tol")) * shares[known[-2]]       # a buyback, not a bonus
        if not fell and use > 1 + 3 * rule("shares_count_tol") and (hit := next((r for r in BONUS_RATIOS if _near(use, r, 2 * rule("shares_ratio_tol"))), None)):
            ahead = hit
            out.notes.append(f"FY{known[-1]}: EPS already uses {hit:g} times the year-end shares, as after a split or "
                             "bonus issue since; all per-share figures are on that basis")

    capital = _capital(fin)
    step = dict.fromkeys(fin.index, 1.0)            # factor between the year before and this one
    used_ahead = ahead                              # how far this year's EPS is ahead of its year-end count
    for before, year in reversed(list(zip(known, known[1:]))):
        given = [y for y in actions if before < y <= year]
        if given:
            stated = float(np.prod([actions[y] for y in given]))
            used_ahead = _used_ahead(average[before] / shares[before], stated)
            rest = float(shares[year] / shares[before] / stated)
            if rest > 1 + rule("shares_notable"):
                out.issues[year] = rest
                out.notes.append(f"FY{year}: shares rose by another {rest - 1:.0%} beyond the stated action, by a merger or fresh issue; "
                                 "EPS is not adjusted for that")
            continue
        count = shares[year] / shares[before]
        raised = capital[year] / capital[before]
        split = count / raised                      # old ÷ new face value
        factor = 1.0
        if not _near(split, 1.0, 1e-6):
            factor = split
            out.notes.append(f"FY{year}: face value changed, {split:g} shares for each one before")
            if year == known[-1] and not np.isnan(average[year]) and abs(log(average[year] / shares[year])) > log(1.5):
                factor = np.nan
                out.notes.append(f"FY{year}: EPS does not use that new face value, so one of them is wrong; earlier "
                                 "per-share figures are left out. Add it to the corporate actions file")
        if abs(raised - 1) > rule("shares_notable"):
            avg = average[year] / shares[year] / used_ahead
            if raised > 1:
                bonus, why = _bonus(fin, before, year, raised, None if np.isnan(avg) else avg)
            else:
                bonus, why = 1.0, "shares were cancelled or bought back"
            if bonus is not None and bonus != 1.0:
                factor *= bonus
                out.notes.append(f"FY{year}: bonus issue, {bonus:g} shares for each one before (found from the filings)")
            elif bonus is None:
                factor = np.nan
                out.notes.append(f"FY{year}: share capital rose by {raised - 1:.0%}, and it is unclear whether as a bonus "
                                 f"({why}); earlier per-share figures are left out. Add it to the corporate actions file")
            else:
                if raised > 1:
                    out.issues[year] = float(raised)
                out.notes.append(f"FY{year}: share capital changed by {raised - 1:+.0%}, not as a bonus issue ({why}); "
                                 "EPS is not adjusted")
        step[year] = factor
        # The year before may already use this year's count (comparatives, late bonus).
        used_ahead = _used_ahead(average[before] / shares[before], factor)
    for year, factor in actions.items():
        if year in step:
            step[year] = float(factor)
            if factor != 1:
                out.notes.append(f"FY{year}: {factor:g} shares for each one before (corporate actions file)")

    later = ahead
    for year in reversed(fin.index):
        out.later[year] = later
        later *= step[year]
    out.factors = {y: f for y, f in step.items() if f != 1.0}
    return out


def eps_multiplier(frame: pd.DataFrame, basis: ShareBasis, face_value: float | None = None) -> pd.Series:
    """Puts the EPS filed in ``frame`` on the latest basis. NaN if its share count cannot be told."""
    frame, _ = confirmed_figures(frame.sort_index(), face_value)
    shares, average = _counts(frame, face_value)
    out = pd.Series(1.0, index=frame.index)
    for year in frame.index:
        later = basis.later.get(year, np.nan)
        if later == 1.0 or np.isnan(later):
            out[year] = later
            continue
        # The filed EPS is on the year-end basis, on the latest one, or on one in between.
        possible, reach = [1.0, later], 1.0
        for y in sorted(basis.factors):
            if y > year:
                reach *= basis.factors[y]
                possible.append(reach)
        use = average[year] / shares[year]
        if np.isnan(use):
            out[year] = np.nan
            continue
        out[year] = min(possible, key=lambda p: abs(log(use / p))) / later
    return out
