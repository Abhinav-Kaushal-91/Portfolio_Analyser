"""Yahoo Finance price retrieval with cache-friendly historical updates."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import yfinance as yf

import db


def refresh_current(tickers: list[str]) -> dict[str, str]:
    results = {}
    for ticker in tickers:
        try:
            handle = yf.Ticker(ticker)
            frame = handle.history(period="5d", auto_adjust=False)
            if frame.empty or frame["Close"].dropna().empty:
                raise ValueError("No closing price returned")
            price = float(frame["Close"].dropna().iloc[-1])
            try:
                currency = handle.fast_info.get("currency")
            except Exception:
                currency = None
            db.upsert_current_price(ticker, price, "live", currency=currency)
            db.log_refresh("current", "success", ticker)
            results[ticker] = "updated"
        except Exception as exc:
            db.mark_price_stale(ticker, str(exc))
            db.log_refresh("current", "error", ticker, str(exc))
            results[ticker] = f"failed: {exc}"
    return results


def fetch_analyst_snapshot(ticker: str) -> dict:
    """One-shot analyst-ratings + price-target + fundamentals snapshot for a single
    ticker, fetched live (not cached — unlike sector/industry, ratings and price
    targets are meant to be current, and this is only ever fetched for one ticker
    at a time on the Analysis tab, not the whole portfolio on every refresh).

    Coverage is genuinely absent for many small/micro-caps (no analyst follows them),
    not just occasionally missing — callers should render an explicit "no coverage"
    state rather than treat a blank result as a fetch failure.
    """
    handle = yf.Ticker(ticker)
    try:
        info = handle.get_info()
    except Exception:
        info = {}

    ratings = None
    try:
        recent = handle.recommendations
        if recent is not None and not recent.empty:
            row = recent.iloc[0]
            buy, hold, sell = int(row.get("strongBuy", 0)) + int(row.get("buy", 0)), int(row.get("hold", 0)), int(row.get("sell", 0)) + int(row.get("strongSell", 0))
            if buy + hold + sell > 0:
                ratings = {"buy": buy, "hold": hold, "sell": sell}
    except Exception:
        ratings = None

    def _num(key: str) -> float | None:
        value = info.get(key)
        return float(value) if isinstance(value, (int, float)) else None

    return {
        "currency": info.get("currency"),
        "current_price": _num("currentPrice") or _num("regularMarketPrice"),
        "recommendation_key": info.get("recommendationKey"),
        "recommendation_mean": _num("recommendationMean"),
        "analyst_count": info.get("numberOfAnalystOpinions"),
        "ratings": ratings,
        "target_high": _num("targetHighPrice"),
        "target_low": _num("targetLowPrice"),
        "target_mean": _num("targetMeanPrice"),
        "trailing_pe": _num("trailingPE"),
        "forward_pe": _num("forwardPE"),
        "debt_to_equity": _num("debtToEquity"),
        "current_ratio": _num("currentRatio"),
        "quick_ratio": _num("quickRatio"),
        "return_on_equity": _num("returnOnEquity"),
        "profit_margins": _num("profitMargins"),
        "revenue_growth": _num("revenueGrowth"),
        "earnings_growth": _num("earningsGrowth"),
    }


def refresh_ticker_metadata(tickers: list[str]) -> dict[str, str]:
    """Fetch sector/industry/country/investment-type once per ticker and cache indefinitely.

    Unlike price, this data essentially never changes day to day, and get_info() is a
    much heavier call than history() — so callers should only pass tickers missing from
    db.ticker_metadata(), not the full holdings list on every refresh.
    """
    results = {}
    for ticker in tickers:
        try:
            info = yf.Ticker(ticker).get_info()
            db.upsert_ticker_metadata(
                ticker,
                info.get("sector"),
                info.get("industry"),
                info.get("country"),
                info.get("quoteType"),
                "live",
            )
            db.log_refresh("metadata", "success", ticker)
            results[ticker] = "updated"
        except Exception as exc:
            db.upsert_ticker_metadata(ticker, None, None, None, None, "stale")
            db.log_refresh("metadata", "error", ticker, str(exc))
            results[ticker] = f"failed: {exc}"
    return results


def refresh_fx_current(currencies: set[str]) -> dict[str, str]:
    """Fetch live value-in-USD for each currency; USD itself never needs a fetch."""
    results = {}
    for currency in currencies - {"USD"}:
        try:
            frame = yf.Ticker(f"{currency}USD=X").history(period="5d", auto_adjust=False)
            if frame.empty or frame["Close"].dropna().empty:
                raise ValueError("No FX rate returned")
            rate = float(frame["Close"].dropna().iloc[-1])
            db.upsert_fx_rate(currency, rate, "live")
            db.log_refresh("fx", "success", currency)
            results[currency] = "updated"
        except Exception as exc:
            db.mark_fx_stale(currency, str(exc))
            db.log_refresh("fx", "error", currency, str(exc))
            results[currency] = f"failed: {exc}"
    return results


def refresh_fx_history(currencies: set[str], earliest_date: pd.Timestamp) -> tuple[int, list[str]]:
    """Backfill/append daily value-in-USD history for each non-USD currency, mirroring refresh_history."""
    currencies = currencies - {"USD"}
    if not currencies:
        return 0, []
    last_dates = db.last_fx_history_dates()
    missing_starts = {
        currency: (last_dates[currency] + timedelta(days=1) if currency in last_dates else pd.Timestamp(earliest_date))
        for currency in currencies
    }
    fx_tickers = {currency: f"{currency}USD=X" for currency in currencies}
    start = min(missing_starts.values()).strftime("%Y-%m-%d")
    end = (pd.Timestamp.today().normalize() + timedelta(days=1)).strftime("%Y-%m-%d")
    errors: list[str] = []
    try:
        downloaded = yf.download(tickers=list(fx_tickers.values()), start=start, end=end, auto_adjust=False, progress=False, group_by="ticker")
    except Exception as exc:
        for currency in currencies:
            db.log_refresh("fx_history", "error", currency, str(exc))
        return 0, [str(exc)]
    rows = []
    for currency, fx_ticker in fx_tickers.items():
        try:
            closes = downloaded["Close"] if len(fx_tickers) == 1 else downloaded[fx_ticker]["Close"]
            closes = closes.dropna()
            closes = closes.loc[closes.index >= pd.Timestamp(missing_starts[currency])]
            rows.extend({"currency": currency, "date": day, "rate_usd": float(close)} for day, close in closes.items())
            db.log_refresh("fx_history", "success", currency)
        except Exception as exc:
            errors.append(f"{currency}: {exc}")
            db.log_refresh("fx_history", "error", currency, str(exc))
    return db.upsert_fx_history(pd.DataFrame(rows)) if rows else 0, errors


def refresh_history(transactions: pd.DataFrame) -> tuple[int, list[str]]:
    if transactions.empty:
        return 0, []
    starts = transactions.groupby("ticker").date.min().to_dict()
    last_dates = db.last_history_dates()
    missing_starts = {
        ticker: (last_dates[ticker] + timedelta(days=1) if ticker in last_dates else pd.Timestamp(first))
        for ticker, first in starts.items()
    }
    tickers = list(missing_starts)
    # One batched call starts at the oldest required gap. Extra returned rows are discarded below.
    start = min(missing_starts.values()).strftime("%Y-%m-%d")
    end = (pd.Timestamp.today().normalize() + timedelta(days=1)).strftime("%Y-%m-%d")
    errors: list[str] = []
    try:
        downloaded = yf.download(tickers=tickers, start=start, end=end, auto_adjust=False, progress=False, group_by="ticker")
    except Exception as exc:
        for ticker in tickers:
            db.log_refresh("history", "error", ticker, str(exc))
        return 0, [str(exc)]
    rows = []
    for ticker in tickers:
        try:
            if len(tickers) == 1:
                closes = downloaded["Close"]
            else:
                closes = downloaded[ticker]["Close"]
            closes = closes.dropna()
            closes = closes.loc[closes.index >= pd.Timestamp(missing_starts[ticker])]
            rows.extend({"ticker": ticker, "date": day, "close": float(close)} for day, close in closes.items())
            db.log_refresh("history", "success", ticker)
        except Exception as exc:
            errors.append(f"{ticker}: {exc}")
            db.log_refresh("history", "error", ticker, str(exc))
    return db.upsert_price_history(pd.DataFrame(rows)) if rows else 0, errors
