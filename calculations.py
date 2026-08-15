"""FIFO accounting, portfolio metrics, currency conversion, and chart reconstruction."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import date

import pandas as pd
from pyxirr import xirr


class FXConverter:
    """Converts amounts from a ticker's native currency into the chosen base currency.

    Live rates are used for "as of today" figures (current value, current price).
    Historical daily rates are used for dated figures (transaction cash flows, past
    prices) so a currency's own movement over time is reflected correctly instead of
    rescaling every historical amount by today's rate.

    A ticker with no known native currency (not yet refreshed) is treated as already
    being in the base currency — a no-op conversion — so single-currency portfolios
    behave exactly as before this feature existed, and multi-currency ones degrade
    gracefully until a price refresh discovers their real currency.
    """

    def __init__(self, base_currency: str, live_rates: pd.DataFrame, history: pd.DataFrame):
        self.base = base_currency
        self._live: dict[str, float] = {"USD": 1.0}
        if not live_rates.empty:
            for row in live_rates.itertuples():
                if pd.notna(row.rate_usd):
                    self._live[row.currency] = float(row.rate_usd)
        self._history: dict[str, pd.Series] = {}
        if not history.empty:
            for currency, group in history.groupby("currency"):
                self._history[currency] = group.set_index("date")["rate_usd"].sort_index()

    def _usd_live(self, currency: str) -> float | None:
        return 1.0 if currency == "USD" else self._live.get(currency)

    def _usd_at(self, currency: str, when: pd.Timestamp) -> float | None:
        if currency == "USD":
            return 1.0
        series = self._history.get(currency)
        if series is None or series.empty:
            return self._usd_live(currency)
        position = series.index.searchsorted(when, side="right") - 1
        if position < 0:
            return float(series.iloc[0])
        return float(series.iloc[position])

    def live_rate(self, currency: str | None) -> float | None:
        if currency is None or currency == self.base:
            return 1.0
        c, b = self._usd_live(currency), self._usd_live(self.base)
        return None if c is None or b is None else c / b

    def historical_rate(self, currency: str | None, when) -> float | None:
        if currency is None or currency == self.base:
            return 1.0
        c, b = self._usd_at(currency, pd.Timestamp(when)), self._usd_at(self.base, pd.Timestamp(when))
        return None if c is None or b is None else c / b

    def to_base_live(self, amount: float | None, currency: str | None) -> float | None:
        if amount is None or pd.isna(amount):
            return None
        rate = self.live_rate(currency)
        return None if rate is None else amount * rate

    def to_base_at(self, amount: float | None, currency: str | None, when) -> float | None:
        if amount is None or pd.isna(amount):
            return None
        rate = self.historical_rate(currency, when)
        return None if rate is None else amount * rate


def ticker_currencies(prices: pd.DataFrame) -> dict[str, str]:
    """Best-known native trading currency per ticker, from the price cache."""
    if prices.empty or "currency" not in prices:
        return {}
    return {row.ticker: row.currency for row in prices.itertuples() if pd.notna(row.currency)}


def fifo_state(transactions: pd.DataFrame) -> tuple[dict[str, deque], dict[str, list[tuple[pd.Timestamp, float]]]]:
    lots: dict[str, deque] = defaultdict(deque)
    realized_events: dict[str, list[tuple[pd.Timestamp, float]]] = defaultdict(list)
    if transactions.empty:
        return lots, realized_events
    for _, row in transactions.sort_values(["date", "id"], kind="stable").iterrows():
        ticker, quantity, price = row["ticker"], float(row["quantity"]), float(row["price"])
        trade_date = pd.Timestamp(row["date"])
        if row["transaction_type"] == "BUY":
            lots[ticker].append([quantity, price, trade_date])
            continue
        remaining = quantity
        gain = 0.0
        while remaining > 1e-9 and lots[ticker]:
            lot_quantity, lot_price, lot_date = lots[ticker][0]
            matched = min(remaining, lot_quantity)
            gain += matched * (price - lot_price)
            lot_quantity -= matched
            remaining -= matched
            if lot_quantity <= 1e-9:
                lots[ticker].popleft()
            else:
                lots[ticker][0] = [lot_quantity, lot_price, lot_date]
        if remaining > 1e-9:
            raise ValueError(f"SELL exceeds available shares for {ticker}")
        realized_events[ticker].append((trade_date, gain))
    return lots, realized_events


def holdings(transactions: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> pd.DataFrame:
    lots, realized_events = fifo_state(transactions)
    currencies = ticker_currencies(prices)
    price_lookup = prices.set_index("ticker") if not prices.empty else pd.DataFrame()
    today = pd.Timestamp.today().normalize()
    rows = []
    for ticker, ticker_lots in lots.items():
        quantity = sum(lot[0] for lot in ticker_lots)
        if quantity <= 1e-9:
            continue
        currency = currencies.get(ticker)
        # Each lot's cost converts at its own purchase-date rate, so the base-currency
        # cost basis reflects the FX rate that actually applied when the shares were bought.
        lot_costs = [converter.to_base_at(lot[0] * lot[1], currency, lot[2]) for lot in ticker_lots]
        cost = None if any(c is None for c in lot_costs) else sum(lot_costs)
        oldest = min(lot[2] for lot in ticker_lots)
        weighted_days = sum(lot[0] * (today - lot[2]).days for lot in ticker_lots) / quantity
        cache = price_lookup.loc[ticker] if ticker in price_lookup.index else None
        manual = None if cache is None else cache.get("manual_override")
        close = None if cache is None else cache.get("close")
        current_price_native = manual if pd.notna(manual) else close
        current_price = converter.to_base_live(current_price_native, currency) if pd.notna(current_price_native) else None
        value = quantity * current_price if current_price is not None else None
        unrealized = (value - cost) if value is not None and cost is not None else None
        realized_amounts = [converter.to_base_at(amount, currency, when) for when, amount in realized_events.get(ticker, [])]
        realized = sum(r for r in realized_amounts if r is not None) if not any(r is None for r in realized_amounts) else None
        rows.append(
            {
                "Ticker": ticker,
                "Currency": currency or converter.base,
                "Quantity": quantity,
                "Average Cost": cost / quantity if cost is not None else None,
                "Current Price": current_price,
                "Current Value": value,
                "Unrealized P&L": unrealized,
                "Unrealized P&L %": unrealized / cost if unrealized is not None and cost else None,
                "Realized P&L": realized,
                "Oldest Lot Date": oldest.date(),
                "Days Held": (today - oldest).days,
                "Weighted Avg Days": round(weighted_days),
                "Price Status": "manual" if pd.notna(manual) else (cache.get("source_status") if cache is not None else "unavailable"),
                "Source": "Transaction ledger",
                "Snapshot as of": None,
                "As-of estimate": False,
            }
        )
    return pd.DataFrame(rows)


def summary(transactions: pd.DataFrame, holdings_frame: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> dict[str, float | None]:
    currencies = ticker_currencies(prices)
    if transactions.empty:
        investment = sales = 0.0
    else:
        buy_amounts = [
            converter.to_base_at(row.quantity * row.price, currencies.get(row.ticker), row.date)
            for row in transactions.loc[transactions.transaction_type == "BUY"].itertuples()
        ]
        sell_amounts = [
            converter.to_base_at(row.quantity * row.price, currencies.get(row.ticker), row.date)
            for row in transactions.loc[transactions.transaction_type == "SELL"].itertuples()
        ]
        investment = float(sum(a for a in buy_amounts if a is not None))
        sales = float(sum(a for a in sell_amounts if a is not None))
    realized = float(holdings_frame["Realized P&L"].sum()) if not holdings_frame.empty else 0.0
    value = float(holdings_frame["Current Value"].sum(min_count=1)) if not holdings_frame.empty else 0.0
    return {
        "investment": investment,
        "sales": sales,
        "realized": realized,
        "value": value,
        "xirr": portfolio_xirr(transactions, value, currencies, converter),
    }


def portfolio_xirr(
    transactions: pd.DataFrame, current_value: float | None, currencies: dict[str, str], converter: FXConverter
) -> float | None:
    if transactions.empty or current_value is None:
        return None
    ordered = transactions.sort_values(["date", "id"], kind="stable")
    dates: list[date] = []
    amounts: list[float] = []
    for row in ordered.itertuples():
        amount = converter.to_base_at(row.quantity * row.price, currencies.get(row.ticker), row.date)
        if amount is None:
            continue
        dates.append(pd.Timestamp(row.date).date())
        amounts.append(-amount if row.transaction_type == "BUY" else amount)
    if not dates:
        return None
    dates.append(date.today())
    amounts.append(current_value)
    if not any(amount < 0 for amount in amounts) or not any(amount > 0 for amount in amounts):
        return None
    try:
        return float(xirr(dates, amounts))
    except Exception:
        return None


def value_history(transactions: pd.DataFrame, history: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> pd.DataFrame:
    """Reconstruct base-currency value only on the trading dates supplied by cached prices."""
    if transactions.empty or history.empty:
        return pd.DataFrame(columns=["date", "portfolio_value", "net_cash_invested", "coverage"])
    currencies = ticker_currencies(prices)
    history = history.copy()
    history["date"] = pd.to_datetime(history["date"])
    wide_native = history.pivot(index="date", columns="ticker", values="close").sort_index()
    tickers = sorted(transactions.ticker.unique())
    wide_native = wide_native.reindex(columns=tickers)

    # Convert each ticker's native-currency daily close using that specific day's FX
    # rate (not today's), so past prices reflect the exchange rate that applied then.
    wide = pd.DataFrame(index=wide_native.index, columns=tickers, dtype=float)
    for ticker in tickers:
        currency = currencies.get(ticker)
        if currency is None or currency == converter.base:
            wide[ticker] = wide_native[ticker]
        else:
            rates = [converter.historical_rate(currency, when) for when in wide_native.index]
            wide[ticker] = wide_native[ticker] * pd.Series(rates, index=wide_native.index)

    tx = transactions.copy()
    tx["date"] = pd.to_datetime(tx["date"])
    tx["signed_quantity"] = tx.quantity.where(tx.transaction_type.eq("BUY"), -tx.quantity)
    native_cash_flow = (tx.quantity * tx.price).where(tx.transaction_type.eq("BUY"), -(tx.quantity * tx.price))
    # A cash flow that can't be converted (no FX rate for that date) contributes 0 to the
    # chart's running total rather than breaking it; this only affects the chart, not the
    # headline Lifetime Investment/Sales figures in summary(), which exclude it instead.
    tx["cash_flow"] = [
        converter.to_base_at(amount, currencies.get(ticker), when) or 0.0
        for amount, ticker, when in zip(native_cash_flow, tx.ticker, tx.date)
    ]
    quantities = pd.DataFrame(index=wide.index, columns=tickers, data=0.0)
    cash = pd.Series(index=wide.index, data=0.0)
    for trade_date, group in tx.groupby("date"):
        trading_date = wide.index[wide.index.searchsorted(pd.Timestamp(trade_date), side="left") :]
        if len(trading_date) == 0:
            continue
        target = trading_date[0]
        ticker_sums = group.groupby("ticker").signed_quantity.sum()
        quantities.loc[target, ticker_sums.index] += ticker_sums
        cash.loc[target] += group.cash_flow.sum()
    quantities = quantities.cumsum()
    cash = cash.cumsum()
    active = quantities.gt(1e-9)
    values = quantities * wide
    coverage = (~active | wide.notna()).all(axis=1)
    return pd.DataFrame(
        {"date": wide.index, "portfolio_value": values.sum(axis=1, min_count=1), "net_cash_invested": cash, "coverage": coverage}
    )


def fifo_state_v2(transactions: pd.DataFrame) -> tuple[dict[str, deque], dict[str, list[tuple]]]:
    """Like fifo_state, but tracks each lot's OWN recorded exchange rate — captured on
    the review screen at import time, not re-derived from fx_history later — so
    capital gain and currency gain can be decomposed from a rate the user actually saw
    and confirmed. Realized events keep both sides' matched price/rate so a sale's
    capital and currency components can be split the same way.
    """
    lots: dict[str, deque] = defaultdict(deque)  # each lot: [qty, price, date, exchange_rate]
    realized_events: dict[str, list[tuple]] = defaultdict(list)  # (date, matched_qty, buy_price, buy_fx, sell_price, sell_fx)
    if transactions.empty:
        return lots, realized_events
    for _, row in transactions.sort_values(["date", "id"], kind="stable").iterrows():
        ticker = row["ticker"]
        quantity, price = float(row["quantity"]), float(row["price"])
        fx = float(row["exchange_rate"]) if pd.notna(row.get("exchange_rate")) else 1.0
        trade_date = pd.Timestamp(row["date"])
        if row["transaction_type"] == "BUY":
            lots[ticker].append([quantity, price, trade_date, fx])
            continue
        remaining = quantity
        while remaining > 1e-9 and lots[ticker]:
            lot_quantity, lot_price, lot_date, lot_fx = lots[ticker][0]
            matched = min(remaining, lot_quantity)
            realized_events[ticker].append((trade_date, matched, lot_price, lot_fx, price, fx))
            lot_quantity -= matched
            remaining -= matched
            if lot_quantity <= 1e-9:
                lots[ticker].popleft()
            else:
                lots[ticker][0] = [lot_quantity, lot_price, lot_date, lot_fx]
        if remaining > 1e-9:
            raise ValueError(f"SELL exceeds available shares for {ticker}")
    return lots, realized_events


def holdings_v2(transactions: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter, include_closed: bool = False) -> pd.DataFrame:
    """Holdings with gain figures in base currency (price movement and FX movement
    blended together into one number — not decomposed, since the FX component depends
    on the exchange rate recorded per transaction and isn't broken out separately).
    A closed-out position (quantity 0) is included only when include_closed is True, in
    which case it carries realized figures but no current price/value/unrealized gain.
    """
    lots, realized_events = fifo_state_v2(transactions)
    currencies = ticker_currencies(prices)
    price_lookup = prices.set_index("ticker") if not prices.empty else pd.DataFrame()
    today = pd.Timestamp.today().normalize()
    rows = []
    for ticker, ticker_lots in lots.items():
        quantity = sum(lot[0] for lot in ticker_lots)
        is_closed = quantity <= 1e-9
        if is_closed and not include_closed:
            continue
        currency = currencies.get(ticker)

        realized_total = 0.0
        for _, matched, buy_price, buy_fx, sell_price, sell_fx in realized_events.get(ticker, []):
            realized_total += matched * (sell_price * sell_fx - buy_price * buy_fx)

        if is_closed:
            rows.append(
                {
                    "Ticker": ticker, "Currency": currency or converter.base, "Quantity": 0.0,
                    "Average Cost": None, "Cost Basis": None, "Current Price": None, "Current Value": None,
                    "Gain": None, "Income": 0.0,
                    "Unrealized P&L": None, "Unrealized P&L %": None,
                    "Realized P&L": realized_total, "Total Return": realized_total,
                    "Oldest Lot Date": None, "Days Held": None, "Weighted Avg Days": None,
                    "Price Status": "closed",
                }
            )
            continue

        native_cost = sum(lot[0] * lot[1] for lot in ticker_lots)
        cost_base = sum(lot[0] * lot[1] * lot[3] for lot in ticker_lots)
        oldest = min(lot[2] for lot in ticker_lots)
        weighted_days = sum(lot[0] * (today - lot[2]).days for lot in ticker_lots) / quantity

        cache = price_lookup.loc[ticker] if ticker in price_lookup.index else None
        manual = None if cache is None else cache.get("manual_override")
        close = None if cache is None else cache.get("close")
        current_price_native = manual if pd.notna(manual) else close
        live_fx = converter.live_rate(currency)
        has_price = pd.notna(current_price_native) and live_fx is not None
        current_price = (current_price_native * live_fx) if has_price else None
        value = quantity * current_price if current_price is not None else None
        unrealized = (value - cost_base) if value is not None else None

        rows.append(
            {
                "Ticker": ticker, "Currency": currency or converter.base, "Quantity": quantity,
                "Average Cost": native_cost / quantity, "Cost Basis": cost_base, "Current Price": current_price, "Current Value": value,
                "Gain": unrealized, "Income": 0.0,
                "Unrealized P&L": unrealized, "Unrealized P&L %": unrealized / cost_base if unrealized is not None and cost_base else None,
                "Realized P&L": realized_total, "Total Return": (unrealized or 0.0) + realized_total,
                "Oldest Lot Date": oldest.date(), "Days Held": (today - oldest).days, "Weighted Avg Days": round(weighted_days),
                "Price Status": "manual" if pd.notna(manual) else (cache.get("source_status") if cache is not None else "unavailable"),
            }
        )
    return pd.DataFrame(rows)


def _price_series_by_ticker(price_history: pd.DataFrame) -> dict[str, pd.Series]:
    if price_history.empty:
        return {}
    return {ticker: group.set_index("date")["close"].sort_index() for ticker, group in price_history.groupby("ticker")}


def _price_as_of(series_by_ticker: dict[str, pd.Series], ticker: str, when: pd.Timestamp) -> float | None:
    series = series_by_ticker.get(ticker)
    if series is None or series.empty:
        return None
    position = series.index.searchsorted(when, side="right") - 1
    return None if position < 0 else float(series.iloc[position])


def gains_as_of(
    transactions: pd.DataFrame, price_series: dict[str, pd.Series], currencies: dict[str, str], converter: FXConverter, as_of: pd.Timestamp
) -> dict[str, float]:
    """Gain for OPEN positions, reconstructed as of a past date: only transactions up to
    that date count, and each ticker's price/FX are looked up as of that date too (not
    today's), using each lot's own recorded purchase-time rate."""
    subset = transactions.loc[pd.to_datetime(transactions.date) <= as_of]
    lots, _ = fifo_state_v2(subset)
    capital = 0.0
    for ticker, ticker_lots in lots.items():
        quantity = sum(lot[0] for lot in ticker_lots)
        if quantity <= 1e-9:
            continue
        price_native = _price_as_of(price_series, ticker, as_of)
        if price_native is None:
            continue
        fx_then = converter.historical_rate(currencies.get(ticker), as_of)
        if fx_then is None:
            continue
        cost_base = sum(lot[0] * lot[1] * lot[3] for lot in ticker_lots)
        capital += price_native * quantity * fx_then - cost_base
    return {"capital": capital}


def growth_by_period(
    transactions: pd.DataFrame, price_history: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter,
    start: pd.Timestamp | None = None, end: pd.Timestamp | None = None, periods: int = 6,
) -> pd.DataFrame:
    """Incremental capital/income gain per period, for the 'Investment growth' charts —
    each bar is the CHANGE within that period, not a cumulative total, computed by
    reconstructing gains-as-of each period boundary and differencing consecutive ones."""
    if transactions.empty:
        return pd.DataFrame(columns=["period_start", "period_end", "label", "capital_gain", "income"])
    tx_dates = pd.to_datetime(transactions.date)
    start = pd.Timestamp(start) if start is not None else tx_dates.min()
    end = pd.Timestamp(end) if end is not None else pd.Timestamp.today().normalize()
    if end <= start:
        end = start + pd.Timedelta(days=1)
    boundaries = pd.date_range(start, end, periods=periods + 1)

    currencies = ticker_currencies(prices)
    price_series = _price_series_by_ticker(price_history)
    cumulative = [gains_as_of(transactions, price_series, currencies, converter, boundary) for boundary in boundaries]

    rows = []
    for i in range(1, len(boundaries)):
        prev, curr = cumulative[i - 1], cumulative[i]
        period_start, period_end = boundaries[i - 1], boundaries[i]
        label = f"{period_start:%d %b %y} to {period_end:%d %b %y}"
        rows.append(
            {
                "period_start": period_start, "period_end": period_end, "label": label,
                "capital_gain": curr["capital"] - prev["capital"], "income": 0.0,
            }
        )
    return pd.DataFrame(rows)


def summary_v2(holdings_frame: pd.DataFrame) -> dict[str, float]:
    """Portfolio-wide stat row: value from open positions, gain blended across
    open (unrealized) and closed (realized) positions alike."""
    if holdings_frame.empty:
        return {"value": 0.0, "gain": 0.0, "income": 0.0, "total_return": 0.0}
    raw_value = holdings_frame["Current Value"].sum(min_count=1)
    value = 0.0 if pd.isna(raw_value) else float(raw_value)
    gain = float(holdings_frame["Gain"].fillna(0).sum() + holdings_frame["Realized P&L"].fillna(0).sum())
    income = float(holdings_frame["Income"].fillna(0).sum())
    return {
        "value": value,
        "gain": gain,
        "income": income,
        "total_return": gain + income,
    }


def value_history_by_ticker(transactions: pd.DataFrame, history: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> pd.DataFrame:
    """Like value_history, but keeps each ticker's value as its own column instead of
    summing to one total — the source data for a value chart stacked by group."""
    if transactions.empty or history.empty:
        return pd.DataFrame()
    currencies = ticker_currencies(prices)
    history = history.copy()
    history["date"] = pd.to_datetime(history["date"])
    wide_native = history.pivot(index="date", columns="ticker", values="close").sort_index()
    tickers = sorted(transactions.ticker.unique())
    wide_native = wide_native.reindex(columns=tickers)
    wide = pd.DataFrame(index=wide_native.index, columns=tickers, dtype=float)
    for ticker in tickers:
        currency = currencies.get(ticker)
        if currency is None or currency == converter.base:
            wide[ticker] = wide_native[ticker]
        else:
            rates = [converter.historical_rate(currency, when) for when in wide_native.index]
            wide[ticker] = wide_native[ticker] * pd.Series(rates, index=wide_native.index)

    tx = transactions.copy()
    tx["date"] = pd.to_datetime(tx["date"])
    tx["signed_quantity"] = tx.quantity.where(tx.transaction_type.eq("BUY"), -tx.quantity)
    quantities = pd.DataFrame(index=wide.index, columns=tickers, data=0.0)
    for trade_date, group in tx.groupby("date"):
        trading_date = wide.index[wide.index.searchsorted(pd.Timestamp(trade_date), side="left") :]
        if len(trading_date) == 0:
            continue
        target = trading_date[0]
        ticker_sums = group.groupby("ticker").signed_quantity.sum()
        quantities.loc[target, ticker_sums.index] += ticker_sums
    quantities = quantities.cumsum()
    return quantities * wide


def snapshot_holdings(snapshots: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> pd.DataFrame:
    if snapshots.empty:
        return pd.DataFrame()
    currencies = ticker_currencies(prices)
    price_lookup = prices.set_index("ticker") if not prices.empty else pd.DataFrame()
    rows = []
    for row in snapshots.itertuples():
        currency = currencies.get(row.ticker)
        cache = price_lookup.loc[row.ticker] if row.ticker in price_lookup.index else None
        manual = None if cache is None else cache.get("manual_override")
        close = None if cache is None else cache.get("close")
        current_price_native = manual if pd.notna(manual) else close
        current_price = converter.to_base_live(current_price_native, currency) if pd.notna(current_price_native) else None
        as_of = pd.Timestamp(row.as_of_date)
        cost = converter.to_base_at(row.quantity * row.book_cost_per_share, currency, as_of)
        value = float(row.quantity * current_price) if current_price is not None else None
        pnl = (value - cost) if value is not None and cost is not None else None
        rows.append({
            "Ticker": row.ticker, "Currency": currency or converter.base, "Quantity": row.quantity,
            "Average Cost": cost / row.quantity if cost is not None else None,
            "Current Price": current_price, "Current Value": value, "Unrealized P&L": pnl,
            "Unrealized P&L %": pnl / cost if pnl is not None and cost else None, "Realized P&L": None,
            "Oldest Lot Date": as_of.date(), "Days Held": (pd.Timestamp.today().normalize() - as_of).days,
            "Weighted Avg Days": None, "Price Status": "manual" if pd.notna(manual) else (cache.get("source_status") if cache is not None else "unavailable"),
            "Source": "Imported snapshot", "Snapshot as of": as_of.date(), "As-of estimate": bool(row.as_of_estimated),
        })
    return pd.DataFrame(rows)


def snapshot_book_cost(snapshots: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> float | None:
    """Total book cost of snapshot-only holdings, each converted at its own as-of-date rate."""
    if snapshots.empty:
        return None
    currencies = ticker_currencies(prices)
    costs = [
        converter.to_base_at(row.quantity * row.book_cost_per_share, currencies.get(row.ticker), row.as_of_date)
        for row in snapshots.itertuples()
    ]
    known = [c for c in costs if c is not None]
    return sum(known) if known else None


def snapshot_xirr(snapshots: pd.DataFrame, snapshot_holdings_frame: pd.DataFrame, prices: pd.DataFrame, converter: FXConverter) -> float | None:
    if snapshots.empty or snapshot_holdings_frame.empty or snapshot_holdings_frame["Current Value"].isna().any():
        return None
    currencies = ticker_currencies(prices)
    dates: list[date] = []
    amounts: list[float] = []
    for row in snapshots.itertuples():
        cost = converter.to_base_at(row.quantity * row.book_cost_per_share, currencies.get(row.ticker), row.as_of_date)
        if cost is None:
            continue
        dates.append(pd.Timestamp(row.as_of_date).date())
        amounts.append(-cost)
    if not dates:
        return None
    dates.append(date.today())
    amounts.append(float(snapshot_holdings_frame["Current Value"].sum()))
    if len(set(dates)) == 1 or not any(amount > 0 for amount in amounts):
        return None
    try:
        return float(xirr(dates, amounts))
    except Exception:
        return None
