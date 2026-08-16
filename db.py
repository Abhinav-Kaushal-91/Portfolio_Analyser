"""SQLite persistence for Portfolio Analyzer."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

DB_PATH = Path(__file__).parent / "data" / "portfolio.db"


def connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def initialize() -> None:
    with connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                company_name TEXT,
                date TEXT NOT NULL,
                quantity REAL NOT NULL CHECK(quantity > 0),
                price REAL NOT NULL CHECK(price >= 0),
                transaction_type TEXT NOT NULL CHECK(transaction_type IN ('BUY', 'SELL')),
                exchange_rate REAL NOT NULL DEFAULT 1.0 CHECK(exchange_rate > 0),
                brokerage_fee REAL,
                brokerage_currency TEXT,
                uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_transactions_ticker_date
                ON transactions(ticker, date, id);

            CREATE TABLE IF NOT EXISTS price_cache (
                ticker TEXT PRIMARY KEY,
                close REAL,
                fetched_at TEXT,
                manual_override REAL,
                source_status TEXT NOT NULL DEFAULT 'unavailable',
                error_message TEXT
            );

            CREATE TABLE IF NOT EXISTS price_history (
                ticker TEXT NOT NULL,
                date TEXT NOT NULL,
                close REAL NOT NULL,
                PRIMARY KEY (ticker, date)
            );
            CREATE INDEX IF NOT EXISTS idx_price_history_ticker_date
                ON price_history(ticker, date);

            CREATE TABLE IF NOT EXISTS price_refresh_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                refreshed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                price_kind TEXT NOT NULL,
                ticker TEXT,
                status TEXT NOT NULL,
                message TEXT
            );

            CREATE TABLE IF NOT EXISTS holdings_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                company_name TEXT,
                quantity REAL NOT NULL CHECK(quantity > 0),
                book_cost_per_share REAL NOT NULL CHECK(book_cost_per_share >= 0),
                as_of_date TEXT NOT NULL,
                as_of_estimated INTEGER NOT NULL DEFAULT 0,
                source_filename TEXT NOT NULL,
                imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_holdings_snapshot_ticker ON holdings_snapshot(ticker);

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fx_cache (
                currency TEXT PRIMARY KEY,
                rate_usd REAL,
                fetched_at TEXT,
                source_status TEXT NOT NULL DEFAULT 'unavailable',
                error_message TEXT
            );

            CREATE TABLE IF NOT EXISTS fx_history (
                currency TEXT NOT NULL,
                date TEXT NOT NULL,
                rate_usd REAL NOT NULL,
                PRIMARY KEY (currency, date)
            );
            CREATE INDEX IF NOT EXISTS idx_fx_history_currency_date ON fx_history(currency, date);

            CREATE TABLE IF NOT EXISTS ticker_metadata (
                ticker TEXT PRIMARY KEY,
                sector TEXT,
                industry TEXT,
                country TEXT,
                quote_type TEXT,
                fetched_at TEXT,
                source_status TEXT NOT NULL DEFAULT 'unavailable'
            );
            """
        )
        # price_cache predates per-ticker currency tracking; add the column for existing databases.
        with connection() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(price_cache)")}
            if "currency" not in columns:
                conn.execute("ALTER TABLE price_cache ADD COLUMN currency TEXT")
        # holdings_snapshot predates company-name capture; add the column for existing databases.
        with connection() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(holdings_snapshot)")}
            if "company_name" not in columns:
                conn.execute("ALTER TABLE holdings_snapshot ADD COLUMN company_name TEXT")


TRANSACTION_COLUMNS = [
    "ticker", "company_name", "date", "quantity", "price", "transaction_type",
    "exchange_rate", "brokerage_fee", "brokerage_currency",
]


def transactions() -> pd.DataFrame:
    with connection() as conn:
        frame = pd.read_sql_query(
            "SELECT id, ticker, company_name, date, quantity, price, transaction_type, "
            "exchange_rate, brokerage_fee, brokerage_currency, uploaded_at "
            "FROM transactions ORDER BY date, id",
            conn,
        )
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
    return frame


def append_transactions(frame: pd.DataFrame) -> int:
    records = frame.reindex(columns=TRANSACTION_COLUMNS).copy()
    records["date"] = pd.to_datetime(records["date"]).dt.strftime("%Y-%m-%d")
    records["exchange_rate"] = records["exchange_rate"].fillna(1.0)
    with connection() as conn:
        records.to_sql("transactions", conn, if_exists="append", index=False)
    return len(records)


def replace_transactions(frame: pd.DataFrame) -> int:
    with connection() as conn:
        conn.execute("DELETE FROM transactions")
        conn.execute("DELETE FROM price_cache")
        conn.execute("DELETE FROM price_history")
    return append_transactions(frame)


def holdings_snapshots() -> pd.DataFrame:
    with connection() as conn:
        frame = pd.read_sql_query("SELECT * FROM holdings_snapshot ORDER BY ticker, id", conn)
    if not frame.empty:
        frame["as_of_date"] = pd.to_datetime(frame["as_of_date"])
    return frame


def replace_holdings_snapshots(frame: pd.DataFrame) -> int:
    records = frame[["ticker", "company_name", "quantity", "book_cost_per_share", "as_of_date", "as_of_estimated", "source_filename"]].copy()
    records["as_of_date"] = pd.to_datetime(records["as_of_date"]).dt.strftime("%Y-%m-%d")
    with connection() as conn:
        conn.execute("DELETE FROM holdings_snapshot")
        records.to_sql("holdings_snapshot", conn, if_exists="append", index=False)
    return len(records)


def current_prices() -> pd.DataFrame:
    with connection() as conn:
        return pd.read_sql_query("SELECT * FROM price_cache ORDER BY ticker", conn)


def upsert_current_price(
    ticker: str, close: float | None, status: str, currency: str | None = None, error: str | None = None
) -> None:
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO price_cache(ticker, close, fetched_at, source_status, currency, error_message)
            VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                close=excluded.close, fetched_at=excluded.fetched_at, source_status=excluded.source_status,
                currency=COALESCE(excluded.currency, price_cache.currency), error_message=excluded.error_message
            """,
            (ticker, close, status, currency, error),
        )


def mark_price_stale(ticker: str, error: str) -> None:
    """Record a failed refresh without discarding the last known close."""
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO price_cache(ticker, source_status, error_message)
            VALUES (?, 'stale', ?)
            ON CONFLICT(ticker) DO UPDATE SET
                source_status='stale', error_message=excluded.error_message
            """,
            (ticker, error),
        )


def set_manual_override(ticker: str, price: float | None) -> None:
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO price_cache(ticker, manual_override, source_status)
            VALUES (?, ?, 'manual')
            ON CONFLICT(ticker) DO UPDATE SET manual_override=excluded.manual_override
            """,
            (ticker, price),
        )


def upsert_price_history(frame: pd.DataFrame) -> int:
    if frame.empty:
        return 0
    records = frame[["ticker", "date", "close"]].copy()
    records["date"] = pd.to_datetime(records["date"]).dt.strftime("%Y-%m-%d")
    values = list(records.itertuples(index=False, name=None))
    with connection() as conn:
        conn.executemany(
            "INSERT INTO price_history(ticker, date, close) VALUES (?, ?, ?) "
            "ON CONFLICT(ticker, date) DO UPDATE SET close=excluded.close",
            values,
        )
    return len(values)


def price_history() -> pd.DataFrame:
    with connection() as conn:
        frame = pd.read_sql_query("SELECT ticker, date, close FROM price_history ORDER BY date", conn)
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
    return frame


def last_history_dates() -> dict[str, pd.Timestamp]:
    with connection() as conn:
        rows = conn.execute("SELECT ticker, MAX(date) AS date FROM price_history GROUP BY ticker").fetchall()
    return {row["ticker"]: pd.Timestamp(row["date"]) for row in rows}


def log_refresh(kind: str, status: str, ticker: str | None = None, message: str | None = None) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO price_refresh_log(price_kind, ticker, status, message) VALUES (?, ?, ?, ?)",
            (kind, ticker, status, message),
        )


def get_setting(key: str, default: str | None = None) -> str | None:
    with connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def fx_rates() -> pd.DataFrame:
    with connection() as conn:
        return pd.read_sql_query("SELECT * FROM fx_cache ORDER BY currency", conn)


def upsert_fx_rate(currency: str, rate_usd: float | None, status: str, error: str | None = None) -> None:
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO fx_cache(currency, rate_usd, fetched_at, source_status, error_message)
            VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?)
            ON CONFLICT(currency) DO UPDATE SET
                rate_usd=excluded.rate_usd, fetched_at=excluded.fetched_at,
                source_status=excluded.source_status, error_message=excluded.error_message
            """,
            (currency, rate_usd, status, error),
        )


def mark_fx_stale(currency: str, error: str) -> None:
    """Record a failed FX refresh without discarding the last known rate."""
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO fx_cache(currency, source_status, error_message)
            VALUES (?, 'stale', ?)
            ON CONFLICT(currency) DO UPDATE SET source_status='stale', error_message=excluded.error_message
            """,
            (currency, error),
        )


def upsert_fx_history(frame: pd.DataFrame) -> int:
    if frame.empty:
        return 0
    records = frame[["currency", "date", "rate_usd"]].copy()
    records["date"] = pd.to_datetime(records["date"]).dt.strftime("%Y-%m-%d")
    values = list(records.itertuples(index=False, name=None))
    with connection() as conn:
        conn.executemany(
            "INSERT INTO fx_history(currency, date, rate_usd) VALUES (?, ?, ?) "
            "ON CONFLICT(currency, date) DO UPDATE SET rate_usd=excluded.rate_usd",
            values,
        )
    return len(values)


def fx_history() -> pd.DataFrame:
    with connection() as conn:
        frame = pd.read_sql_query("SELECT currency, date, rate_usd FROM fx_history ORDER BY date", conn)
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
    return frame


def last_fx_history_dates() -> dict[str, pd.Timestamp]:
    with connection() as conn:
        rows = conn.execute("SELECT currency, MAX(date) AS date FROM fx_history GROUP BY currency").fetchall()
    return {row["currency"]: pd.Timestamp(row["date"]) for row in rows}


def ticker_metadata() -> pd.DataFrame:
    with connection() as conn:
        return pd.read_sql_query("SELECT * FROM ticker_metadata ORDER BY ticker", conn)


def upsert_ticker_metadata(
    ticker: str, sector: str | None, industry: str | None, country: str | None, quote_type: str | None, status: str
) -> None:
    with connection() as conn:
        conn.execute(
            """
            INSERT INTO ticker_metadata(ticker, sector, industry, country, quote_type, fetched_at, source_status)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                sector=excluded.sector, industry=excluded.industry, country=excluded.country,
                quote_type=excluded.quote_type, fetched_at=excluded.fetched_at, source_status=excluded.source_status
            """,
            (ticker, sector, industry, country, quote_type, status),
        )


def export_all_data() -> dict[str, pd.DataFrame]:
    return {
        "transactions": transactions(),
        "holdings_snapshot": holdings_snapshots(),
        "current_prices": current_prices(),
        "price_history": price_history(),
        "fx_rates": fx_rates(),
        "fx_history": fx_history(),
        "ticker_metadata": ticker_metadata(),
    }
