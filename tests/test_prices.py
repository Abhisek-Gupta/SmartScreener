"""Prices of many companies at once, apart from the valuation. No test uses the internet."""

from datetime import date

import pytest

from finlib import market
from finlib.market import MarketDataError, MarketSnapshot, Quote
from tests.database import needs_database
from webapp.analysis import valuation
from webapp.analysis.models import BatchRun, PriceQuote
from webapp.companies.models import Company

DAY = date(2026, 12, 15)


def test_quotes_of_one_request():
    asked = []

    def get(url, params):
        asked.append(params["symbols"])
        q = dict(currency="INR", regularMarketPrice=299.1, regularMarketTime=1797329367, marketCap=3748529963008,
                 sharesOutstanding=12532697881, regularMarketChangePercent=-0.499, regularMarketVolume=13159244)
        return {"quoteResponse": {"result": [q | {"symbol": "ITC.NS"}, q | {"symbol": "X.BO", "currency": "USD"},
                                             q | {"symbol": "Y.BO", "regularMarketPrice": 0}, {"symbol": "Z.NS"}], "error": None}}
    got = market.fetch_quotes(["ITC.NS", "X.BO", "Y.BO", "Z.NS"], get=get)
    assert asked == ["ITC.NS,X.BO,Y.BO,Z.NS"] and list(got) == ["ITC.NS"]       # only rupee prices
    q = got["ITC.NS"]
    assert (q.snapshot.price, q.snapshot.as_of, q.change_pct, q.volume) == (299.1, DAY, -0.499, 13159244)
    assert q.snapshot.market_cap_cr == pytest.approx(374852.9963008) and q.snapshot.shares_cr == pytest.approx(1253.2697881)

    def fails(url, params):
        raise OSError("Too Many Requests")
    with pytest.raises(MarketDataError, match="Too Many Requests"):
        market.fetch_quotes(["ITC.NS"], get=fails)


@needs_database[1]
@pytest.mark.django_db
def test_prices_come_in_batches_and_keep_the_last_one_if_none_comes(monkeypatch):
    def add(i, **codes):
        return Company.objects.create(name=f"Company {i} Limited", first_seen_on=DAY, last_seen_on=DAY, **codes)
    cos = [add(i, nse_symbol=f"C{i}") for i in range(market.QUOTE_BATCH + 2)]
    bse, bare = add("B", bse_code="500012", bse_id="ANDHRAPET"), add("N", bse_code="500013")
    gone = add("G", nse_symbol="GONE", status="not_listed")
    PriceQuote.objects.create(company=cos[0], exchange="nse", ticker="C0.NS", price=5, as_of=date(2026, 12, 1), source="x",
                              fetched_at=valuation.timezone.now())
    asked, waited, limited = [], [], [MarketDataError("YFRateLimitError: Too Many Requests")]

    def quotes(tickers):
        if limited:
            raise limited.pop()
        asked.append(tickers)
        return {t: Quote(MarketSnapshot(t, DAY, 10.0, 2.0, 20.0), 1.5, 7) for t in tickers if t != "C0.NS"}
    monkeypatch.setattr(valuation, "fetch_quotes", quotes)
    monkeypatch.setattr(valuation.time, "sleep", waited.append)
    run = valuation.fetch_prices()
    assert [len(t) for t in asked] == [market.QUOTE_BATCH, 3] and "ANDHRAPET.BO" in asked[1]
    assert not any("GONE" in t for batch in asked for t in batch) and valuation.WAITS[0] in waited
    assert (run.kind, run.status, run.total, run.done, run.failed) == ("prices", "finished", len(cos) + 2, len(cos), 2)
    got = {q.company_id: q for q in PriceQuote.objects.all()}
    assert got[cos[0].pk].price == 5 and bare.pk not in got and gone.pk not in got
    b = got[bse.pk]
    assert (b.exchange, b.price, b.market_cap_cr, b.shares_cr, b.change_pct, b.volume) == ("bse", 10, 20, 2, 1.5, 7)


@needs_database[1]
@pytest.mark.django_db
def test_yahoo_down_does_not_stop_the_job(monkeypatch):
    Company.objects.create(name="A Limited", nse_symbol="A", first_seen_on=DAY, last_seen_on=DAY)

    def down(tickers):
        raise MarketDataError("no internet")
    monkeypatch.setattr(valuation, "fetch_quotes", down)
    run = valuation.fetch_prices()
    assert (run.status, run.done, run.failed) == ("finished", 0, 1) and "no internet" in run.log
    assert BatchRun.objects.count() == 1 and not PriceQuote.objects.exists()


@needs_database[1]
@pytest.mark.django_db
def test_a_single_new_price_does_not_keep_the_change_and_volume_of_an_older_one(monkeypatch):
    """F19: valuing with a fetch replaces the price; the change and volume of the last batch belong to the old one."""
    company = Company.objects.create(name="A Limited", nse_symbol="A", first_seen_on=DAY, last_seen_on=DAY)
    PriceQuote.objects.create(company=company, exchange="nse", ticker="A.NS", price=5, change_pct=1.5, volume=7,
                              as_of=date(2026, 12, 1), source="x", fetched_at=valuation.timezone.now())
    monkeypatch.setattr(valuation, "fetch_snapshot", lambda ticker: MarketSnapshot(ticker, DAY, 10.0, 2.0, 20.0))
    snapshot, problem = valuation.price_of(company, fetch=True)
    assert (snapshot.price, problem) == (10.0, "")
    q = PriceQuote.objects.get(company=company)
    assert (q.price, q.as_of, q.change_pct, q.volume) == (10.0, DAY, None, None)
