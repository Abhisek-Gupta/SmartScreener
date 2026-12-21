"""Numbers as the pages write them: ``{{ x|pct }}`` 12.3%, ``{{ x|rupees }}`` ₹2,509.38, ``{{ x|rupees:0 }}`` ₹2,509."""

import math

from django import template

register = template.Library()


def _ok(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


@register.filter
def pct(v, digits=1):
    return f"{v * 100:,.{int(digits)}f}%" if _ok(v) else ""


@register.filter
def rupees(v, digits=2):
    return f"₹{v:,.{int(digits)}f}" if _ok(v) else ""


@register.filter
def num(v, digits=0):
    return f"{v:,.{int(digits)}f}" if _ok(v) else ""
