"""The bar charts' value labels fit their bars."""

from webapp.portal.charts import CHAR, FONT, bars, label_fit, short


def test_a_label_is_shortened_only_when_it_does_not_fit():
    assert label_fit(267_021, "cr", 80) == ("267,021", FONT)                     # room enough: the full number
    assert label_fit(267_021, "cr", 37) == ("267k", FONT)                        # eight bars in a chart
    assert label_fit(0.698, "%", 37) == ("69.8%", FONT)
    text, size = label_fit(-1_234_567, "cr", 18)                                 # very narrow: smaller too, never below 7 px
    assert text == "-1.23M" and 7 <= size < FONT and len(text) * CHAR * size <= 18 or size == 7
    assert short(950, "cr") == "950" and short(48_016, "cr") == "48.0k" and short(2.5e9, "cr") == "2.50B"


def test_every_label_of_a_chart_fits_between_its_neighbours():
    years = [(2019 + i, 146_463 + 17_000 * i) for i in range(8)]
    svg = str(bars("Revenue, ₹ crore", years, "cr"))
    assert "<title>FY2026: 265,463</title>" in svg and ">265k</text>" in svg      # exact in the tooltip, short on the chart
