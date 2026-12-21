"""Inline XBRL (iXBRL): the XBRL facts tagged inside an HTML page, as BSE and NSE publish results from FY2025.

The page is turned into an ordinary XBRL instance (:mod:`xml.etree.ElementTree` elements) and read by the same
code as an ``.xml`` file, so the mapping, checks and merge do not know the difference.

Many filed pages are not well-formed XML (HTML entities, unclosed tags in the text), so they are read with the
tolerant HTML parser of the standard library. It writes tag and attribute names in lower case; the names XBRL
needs are put back in their proper case here. Values of attributes (concepts, contexts, units) keep their case.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
LINK = "http://www.xbrl.org/2003/linkbase"
XLINK = "http://www.w3.org/1999/xlink"
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
INLINE_NS = re.compile(rb"http://www\.xbrl\.org/20\d\d/inlineXBRL")

# Lower-case name → (namespace, proper local name) for what an instance needs from the page header.
PROPER = {f"xbrli:{n.lower()}": (XBRLI, n) for n in (
    "context", "entity", "identifier", "segment", "scenario", "period", "startDate", "endDate", "instant", "forever",
    "unit", "measure", "divide", "unitNumerator", "unitDenominator")}
PROPER |= {"xbrldi:explicitmember": (XBRLDI, "explicitMember"), "xbrldi:typedmember": (XBRLDI, "typedMember")}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
DASHES = {"", "-", "–", "—", "nil", "na"}
# BSE's pages sign amounts, but show a loss per share only by brackets around the fact.
EPS_CONCEPT = re.compile(r"EarningsLossPerShare|^EarningPerShare$")
# The pages of FY2025 define this unit as plain rupees or as a pure number. Only per-share facts refer to it.
PER_SHARE_UNIT, WRONG_MEASURES = "INRPerShare", {"INR", "pure"}


class InlineError(ValueError):
    """The page has inline XBRL that cannot be read."""


def is_inline(data: bytes) -> bool:
    """A page with inline XBRL, judged by its namespace near the start, not by the file name."""
    return bool(INLINE_NS.search(data[:50_000]))


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    children: list[_Node | str] = field(default_factory=list)
    parent: _Node | None = None

    def text(self) -> str:
        """All text below, without ``ix:exclude`` parts."""
        out: list[str] = []
        for c in self.children:
            if isinstance(c, str):
                out.append(c)
            elif c.tag != "ix:exclude":
                out.append(c.text())
        return "".join(out)


class _Tree(HTMLParser):
    """Keeps the XBRL parts of the page as a small tree; everything else only as text inside them."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", {})
        self.current = self.root
        self.namespaces: dict[str, str] = {}
        self.facts: list[_Node] = []
        self.header: list[_Node] = []          # contexts, units, schema references

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        for k, v in a.items():
            if k.startswith("xmlns:"):
                self.namespaces.setdefault(k[6:], v)
        node = _Node(tag, a, parent=self.current)
        self.current.children.append(node)
        if tag in ("ix:nonfraction", "ix:nonnumeric"):
            self.facts.append(node)
        elif tag in ("xbrli:context", "xbrli:unit", "link:schemaref"):
            self.header.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.current = self.current.parent or self.root

    def handle_endtag(self, tag: str) -> None:
        node: _Node | None = self.current
        while node is not None and node.tag != tag:      # a missing end tag closes what is still open inside
            node = node.parent
        if node is not None and node.parent is not None:
            self.current = node.parent

    def handle_data(self, data: str) -> None:
        self.current.children.append(data)


def _element(node: _Node) -> ET.Element:
    """A header node (context, unit) as an XBRL element with its proper names."""
    ns, name = PROPER.get(node.tag, ("", node.tag))
    el = ET.Element(f"{{{ns}}}{name}" if ns else name)
    for k, v in node.attrs.items():
        if k == "id":
            el.set("id", v)
        elif k == "dimension":
            el.set("dimension", v)
    if node.tag == "xbrldi:typedmember":
        el.text = node.text().strip()
        return el
    texts = [c for c in node.children if isinstance(c, str)]
    el.text = "".join(texts).strip() or None
    for c in node.children:
        if isinstance(c, _Node):
            el.append(_element(c))
    return el


def _in_brackets(node: _Node) -> bool:
    """The text right before the fact ends with "(" and the text right after it starts with ")"."""
    around = node.parent.children if node.parent else []
    i = next((i for i, c in enumerate(around) if c is node), 0)
    if not 0 < i < len(around) - 1:
        return False
    before, after = around[i - 1], around[i + 1]
    return isinstance(before, str) and isinstance(after, str) and before.rstrip().endswith("(") and after.lstrip().startswith(")")


def _repair_per_share_unit(unit: ET.Element) -> bool:
    """Make ``INRPerShare`` rupees per share where the page defines it as a single plain measure."""
    parts = list(unit)
    if unit.get("id") != PER_SHARE_UNIT or len(parts) != 1 or parts[0].tag != f"{{{XBRLI}}}measure":
        return False
    if (parts[0].text or "").strip().rsplit(":", 1)[-1] not in WRONG_MEASURES:
        return False
    unit.remove(parts[0])
    divide = ET.SubElement(unit, f"{{{XBRLI}}}divide")
    for part, measure in (("unitNumerator", "iso4217:INR"), ("unitDenominator", "xbrli:shares")):
        ET.SubElement(ET.SubElement(divide, f"{{{XBRLI}}}{part}"), f"{{{XBRLI}}}measure").text = measure
    return True


def number(text: str, fmt: str, scale: str, sign: str) -> Decimal | None:
    """The value of an ``ix:nonFraction``: its shown number with the format, scale and sign applied."""
    shown = re.sub(r"\s", "", text)
    style = fmt.rsplit(":", 1)[-1].lower().replace("-", "")
    if "fixedzero" in style or ("zerodash" in style and shown.lower() in DASHES):
        return Decimal(0)
    if shown.lower() in DASHES:                      # a dash without a format that makes it zero: missing, not 0
        return None
    if "commadecimal" in style:                      # 1.234,56
        shown = shown.replace(".", "").replace(",", ".")
    else:                                            # 1,234.56 and the Indian 1,23,456.78
        shown = shown.replace(",", "")
    shown = shown.strip("()")
    try:
        value = Decimal(shown)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    try:
        value = value.scaleb(int(scale or 0))
    except ValueError:
        return None
    return -value if sign == "-" else value


MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


def text_value(text: str, fmt: str) -> str:
    """The value of an ``ix:nonNumeric``: dates as ISO (``2026-03-31``) and yes/no as ``true``/``false``."""
    shown = " ".join(text.split())
    style = fmt.rsplit(":", 1)[-1].lower().replace("-", "")
    if style.startswith("boolean"):
        return "true" if style == "booleantrue" else "false"
    if not style.startswith("date"):
        return shown
    parts = re.findall(r"\d+|[A-Za-z]+", shown)
    order = style[4:].replace("name", "")            # "daymonthyear", "monthdayyear", "yearmonthday"
    keys = re.findall(r"day|month|year", order)
    if len(parts) != 3 or sorted(keys) != ["day", "month", "year"]:
        return shown
    got = dict(zip(keys, parts))
    month = got["month"]
    m = MONTHS.get(month[:3].lower()) if month.isalpha() else int(month)
    try:
        y, d = int(got["year"]), int(got["day"])
        y += 2000 if y < 100 else 0
        return f"{y:04d}-{m:02d}-{d:02d}" if m else shown
    except ValueError:
        return shown


def to_instance(data: bytes) -> tuple[ET.Element, list[str]]:
    """The page as an XBRL instance root, and notes on facts that could not be read."""
    tree = _Tree()
    try:
        tree.feed(data.decode("utf-8", errors="replace"))
        tree.close()
    except Exception as exc:  # noqa: BLE001 — the HTML parser can fail in many ways on a broken page
        raise InlineError(f"the inline XBRL page cannot be read: {exc}") from exc
    if not tree.facts:
        raise InlineError("the page has no inline XBRL facts")

    root = ET.Element(f"{{{XBRLI}}}xbrl")
    warnings: list[str] = []
    for node in tree.header:
        if node.tag == "link:schemaref":
            ref = ET.SubElement(root, f"{{{LINK}}}schemaRef")
            ref.set(f"{{{XLINK}}}href", node.attrs.get("xlink:href", ""))
        else:
            el = _element(node)
            if node.tag == "xbrli:unit" and _repair_per_share_unit(el):
                warnings.append(f"the page defines the unit {PER_SHARE_UNIT} wrongly; read as rupees per share")
            root.append(el)

    def qname(name: str) -> str | None:
        prefix, _, local = name.partition(":")
        ns = tree.namespaces.get(prefix.lower())
        return f"{{{ns}}}{local}" if ns and local else None

    for node in tree.facts:
        a = node.attrs
        tag = qname(a.get("name", ""))
        if tag is None or "contextref" not in a:
            warnings.append(f"inline fact {a.get('name', '?')}: no known namespace or context; ignored")
            continue
        el = ET.SubElement(root, tag)
        el.set("contextRef", a["contextref"])
        nil = a.get("xsi:nil", "").strip() in ("true", "1")
        if nil:
            el.set(XSI_NIL, "true")
        if node.tag == "ix:nonnumeric":
            el.text = text_value(node.text(), a.get("format", ""))
            continue
        el.set("unitRef", a.get("unitref", ""))
        if "decimals" in a:
            el.set("decimals", a["decimals"])
        if nil:
            continue
        shown = node.text()
        value = number(shown, a.get("format", ""), a.get("scale", ""), a.get("sign", ""))
        if value is None:
            warnings.append(f"{a['name']}: '{shown.strip()[:40]}' is not a number; ignored")
            root.remove(el)
            continue
        if value > 0 and EPS_CONCEPT.search(a["name"].rpartition(":")[2]) and _in_brackets(node):
            value = -value
        el.text = format(value, "f")
    return root, warnings
