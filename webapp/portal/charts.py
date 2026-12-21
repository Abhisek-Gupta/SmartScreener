"""Small charts as inline SVG, drawn on the server: bars by year, negative ones below the line. No JavaScript."""

from __future__ import annotations

import math
from html import escape

from django.utils.safestring import SafeString, mark_safe

from webapp.analysis.columns import fmt


FONT = 10                  # px, of the value labels
MIN_FONT = 7
CHAR = 0.6                 # width of a digit, as a share of the font size


def short(value: float, unit: str) -> str:
    """A shorter label for a large number: 267k for 267,021; percentages and small numbers as they are."""
    if unit == "%" or abs(value) < 10_000:
        return fmt(value, unit)
    for size, mark in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= size:
            n = value / size
            return f"{n:.0f}{mark}" if abs(n) >= 100 else f"{n:.1f}{mark}" if abs(n) >= 10 else f"{n:.2f}{mark}"
    return fmt(value, unit)


def label_fit(value: float, unit: str, room: float) -> tuple[str, float]:
    """The label of a bar and its font size, so that it fits in ``room`` pixels: the full number if it fits, else the short one,
    made smaller only if even that does not fit. Each bar keeps the exact value in its tooltip."""
    text = fmt(value, unit)
    if len(text) * CHAR * FONT > room:
        text = short(value, unit)
    return text, max(MIN_FONT, min(FONT, room / (len(text) * CHAR)))


def bars(title: str, points: list[tuple[int, float | None]], unit: str, width: int = 320, height: int = 150) -> SafeString:
    """A bar for each year (oldest first); a missing year leaves a gap. The values are written above the bars."""
    values = [v for _, v in points if v is not None and math.isfinite(v)]
    if not values:
        return mark_safe("")
    top, bottom = max(0.0, *values), min(0.0, *values)
    span = (top - bottom) or 1.0
    plot_top, plot_h, left = 30, height - 50, 4
    zero = plot_top + plot_h * top / span
    step = (width - 2 * left) / max(len(points), 1)
    parts = [f'<svg class="chart" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{escape(title)}">',
             f'<text x="{left}" y="13" class="t">{escape(title)}</text>',
             f'<line x1="{left}" x2="{width - left}" y1="{zero:.1f}" y2="{zero:.1f}" class="axis"/>']
    for i, (year, v) in enumerate(points):
        x = left + i * step + step * 0.15
        w = step * 0.7
        parts.append(f'<text x="{x + w / 2:.1f}" y="{height - 4}" class="y">{str(year)[-2:]}</text>')
        if v is None or not math.isfinite(v):
            continue
        h = plot_h * abs(v) / span
        y = zero - h if v >= 0 else zero
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{max(h, 0.5):.1f}" class="{"pos" if v >= 0 else "neg"}">'
                     f'<title>FY{year}: {escape(fmt(v, unit))}</title></rect>')
        text, size = label_fit(v, unit, step * 0.96)
        label_y = y - 3 if v >= 0 else y + h + size
        style = "" if size == FONT else f' style="font-size:{size:.1f}px"'
        parts.append(f'<text x="{x + w / 2:.1f}" y="{label_y:.1f}" class="v"{style}>{escape(text)}</text>')
    parts.append("</svg>")
    return mark_safe("".join(parts))


def spark(points: list[tuple[int, float | None]], width: int = 90, height: int = 22) -> SafeString:
    """A trend line for a row of a table."""
    known = [(i, v) for i, (_, v) in enumerate(points) if v is not None and math.isfinite(v)]
    if len(known) < 2:
        return mark_safe("")
    lo, hi = min(v for _, v in known), max(v for _, v in known)
    span = (hi - lo) or 1.0
    step = (width - 4) / max(len(points) - 1, 1)
    path = " ".join(f"{'M' if n == 0 else 'L'}{2 + i * step:.1f},{height - 2 - (height - 4) * (v - lo) / span:.1f}" for n, (i, v) in enumerate(known))
    return mark_safe(f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" aria-hidden="true">'
                     f'<path d="{path}"/></svg>')
