"""Market data via yfinance (needs internet). Values converted to ₹ crore / crore shares.

Yahoo's figures are unofficial, so a snapshot carries its source and date, and the share count is
only a check on the filings. Only the ticker is sent. A price can always be entered by hand instead.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

CRORE = 1e7
SOURCE = "Yahoo Finance"
QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"      # what yfinance asks for one share; it takes many
QUOTE_BATCH = 100                       # shares in one request
IST = timezone(timedelta(hours=5, minutes=30))


class MarketDataError(RuntimeError):
    """No usable price could be fetched."""


def bse_ids(folder: Path | None = None) -> dict[str, str]:
    """BSE code → BSE's short name (Security Id), from ``input/companies.csv``, else the newest BSE list; empty without one."""
    from finlib.sources.companies import INPUT, newest_file
    from finlib.sources.listing import COMPANIES, read_companies

    if (listing := (folder or INPUT) / COMPANIES.name).exists():
        return {r["bse_code"]: r["bse_id"].upper() for r in read_companies(listing) if r["bse_code"] and r["bse_id"]}
    path = newest_file(folder or INPUT, "equity_bse")
    if path is None:
        return {}
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = ({(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if not isinstance(v, list)}
                for r in csv.DictReader(fh))
        return {r["security code"]: r["security id"].upper() for r in rows if r.get("security code") and r.get("security id")}


def yahoo_ticker(nse_symbol: str | None = None, bse_id: str | None = None, bse_code: str | None = None) -> str:
    """Yahoo's name of a share: 'ITC' on NSE → 'ITC.NS'; only on BSE → its short name, 'ANDHRAPET.BO'.

    Yahoo has no data under BSE's numeric codes ('500012.BO' is empty, even '500325.BO' for Reliance).
    """
    if nse_symbol:
        return f"{nse_symbol.strip().upper()}.NS"
    if bse_id:
        return f"{bse_id.strip().upper()}.BO"
    if bse_code:
        raise MarketDataError(f"BSE {bse_code}: Yahoo needs BSE's short name (Security Id), which is not known")
    raise MarketDataError("no NSE symbol or BSE short name to ask Yahoo for")


def nse_ticker(symbol: str, ids: dict[str, str] | None = None) -> str:
    """A key of the command line → Yahoo ticker: NSE symbol 'ITC' → 'ITC.NS'; a BSE code → BSE's short name with '.BO'."""
    symbol = symbol.strip().upper()
    if symbol.endswith((".NS", ".BO")):
        return symbol
    if symbol.isdigit():
        found = (bse_ids() if ids is None else ids).get(symbol)
        return yahoo_ticker(bse_id=found, bse_code=symbol)
    return yahoo_ticker(nse_symbol=symbol)


@dataclass
class MarketSnapshot:
    ticker: str
    as_of: date                             # day of the price, not of the request
    price: float
    shares_cr: float | None = None
    market_cap_cr: float | None = None
    source: str = SOURCE


def fetch_snapshot(symbol: str) -> MarketSnapshot:
    """The last closing (or running) price, not adjusted for dividends. ``symbol``: a key (see :func:`nse_ticker`) or a ticker."""
    import yfinance as yf

    ticker = nse_ticker(symbol)
    try:
        share = yf.Ticker(ticker)
        closes = share.history(period="1mo", auto_adjust=False)["Close"].dropna()
    except Exception as exc:  # noqa: BLE001 — the library raises many kinds of errors
        raise MarketDataError(f"{ticker}: {type(exc).__name__}: {exc}") from exc
    if closes.empty:
        raise MarketDataError(f"{ticker}: no price found; enter price by hand")

    def get(key: str) -> float | None:
        try:
            v = share.fast_info[key]
        except Exception:  # noqa: BLE001
            return None
        return float(v) if v else None

    currency = None
    try:
        currency = share.fast_info["currency"]
    except Exception:  # noqa: BLE001
        pass
    if currency not in (None, "INR"):
        raise MarketDataError(f"{ticker}: the price is in {currency}, not INR")
    shares, mcap = get("shares"), get("marketCap")
    return MarketSnapshot(ticker, closes.index[-1].date(), round(float(closes.iloc[-1]), 2),
                          shares / CRORE if shares else None, mcap / CRORE if mcap else None)


@dataclass
class Quote:
    snapshot: MarketSnapshot
    change_pct: float | None = None         # in per cent, since the close before
    volume: int | None = None


def fetch_quotes(tickers: list[str], get=None) -> dict[str, Quote]:
    """Price, shares, market value, change and volume of up to ``QUOTE_BATCH`` tickers, in one request.

    A ticker without a price in rupees is left out. ``get`` replaces the request in tests.
    """
    try:
        if get is None:
            from yfinance.data import YfData

            get = YfData().get_raw_json
        rows = get(QUOTE_URL, params={"symbols": ",".join(tickers), "formatted": "false"})["quoteResponse"]["result"] or []
    except Exception as exc:  # noqa: BLE001 — the library raises many kinds of errors
        raise MarketDataError(f"{len(tickers)} quotes from {tickers[0]}: {type(exc).__name__}: {exc}") from exc
    out = {}
    for q in rows:
        price, at = q.get("regularMarketPrice"), q.get("regularMarketTime")
        if q.get("currency") != "INR" or not price or not at:
            continue
        shares, cap, volume = q.get("sharesOutstanding"), q.get("marketCap"), q.get("regularMarketVolume")
        snapshot = MarketSnapshot(q["symbol"], datetime.fromtimestamp(at, IST).date(), round(float(price), 2),
                                  shares / CRORE if shares else None, cap / CRORE if cap else None)
        out[q["symbol"]] = Quote(snapshot, q.get("regularMarketChangePercent"), None if volume is None else int(volume))
    return out
