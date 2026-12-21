"""Builds small XBRL instances for the tests."""

from xml.sax.saxutils import escape

AR = "http://www.icai.org/xbrl/taxonomy/2017-03-31/ind-as"
RES = "http://www.bseindia.com/xbrl/fin/2020-03-31/in-bse-fin"
CR = 10_000_000


class Instance:
    def __init__(self, namespace=AR, schema=None, **_):
        self.ns = namespace
        self.schema = schema or ("Ind-AS_entry_point_2020-03-31.xsd" if namespace == RES else "in-ci-ent.xsd")
        self.parts = []

    def context(self, cid, start, end, explicit=None, typed=None):
        period = (f"<instant>{end}</instant>" if start is None
                  else f"<startDate>{start}</startDate><endDate>{end}</endDate>")
        dims = "".join(f'<d:explicitMember dimension="t:{a}">{m}</d:explicitMember>' for a, m in (explicit or {}).items())
        dims += "".join(f'<d:typedMember dimension="t:{a}"><t:id>{m}</t:id></d:typedMember>' for a, m in (typed or {}).items())
        self.parts.append(f'<context id="{cid}"><entity><identifier scheme="s">X</identifier></entity>'
                          f"<period>{period}</period>{f'<scenario>{dims}</scenario>' if dims else ''}</context>")
        return self

    def fact(self, concept, ctx, value, unit="INR", decimals="-5", nil=False):
        attr = ' xsi:nil="true"' if nil else ""
        self.parts.append(f'<t:{concept} contextRef="{ctx}" unitRef="{unit}" decimals="{decimals}"{attr}>{value}</t:{concept}>')
        return self

    def crore(self, ctx, **values):
        """Facts given in ₹ crore."""
        for concept, v in values.items():
            self.fact(concept, ctx, round(v * CR))
        return self

    def text(self, concept, ctx, value):
        self.parts.append(f'<t:{concept} contextRef="{ctx}">{escape(value)}</t:{concept}>')
        return self

    def xml(self) -> bytes:
        return (
            '<?xml version="1.0"?><xbrl xmlns="http://www.xbrl.org/2003/instance" '
            'xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:d="http://xbrl.org/2006/xbrldi" '
            f'xmlns:t="{self.ns}"><link:schemaRef xlink:type="simple" xlink:href="{self.schema}"/>'
            '<unit id="INR"><measure>iso4217:INR</measure></unit>'
            "<unit id=\"EPS\"><divide><unitNumerator><measure>iso4217:INR</measure></unitNumerator>"
            "<unitDenominator><measure>shares</measure></unitDenominator></divide></unit>"
            + "".join(self.parts) + "</xbrl>"
        ).encode()
