# Portfolio Analyzer — Product Requirements Document

**Status:** Describes the app as currently built (retrospective PRD).
**Owner:** Abhinav
**Last updated:** 2026-08-14

---

## Executive Summary

Portfolio Analyzer is a local-only, single-user Streamlit app that gives retail investors an accurate, currency-normalized picture of their portfolio's true performance — FIFO cost basis, realized/unrealized P&L, and lifetime XIRR — computed from imported transaction history spanning any mix of brokerages, currencies, and global exchanges. Data enters via CSV upload or a screenshot of a brokerage statement (parsed with local OCR, no cloud vision API), lives in a local SQLite file, and the only network calls are to Yahoo Finance for prices, FX rates, and company metadata — no cloud storage, no account, no telemetry.

The product is organized into four tabs, covering the full loop from data import to headline performance metrics, a detailed grouped holdings view with charts, and lightweight per-ticker research:

- **Upload Transactions** — import via CSV or screenshot, with auto column-mapping and review before commit.
- **At a Glance** — lifetime summary metrics, best/worst performers, PDF and backup export.
- **Portfolio Performance** — detailed grouped holdings, growth charts, and manual price overrides.
- **Stock Analysis** — per-ticker analyst ratings, price targets, and fundamentals.

**Current state:** the core loop (import → FIFO/XIRR calculation → performance view) is fully built and usable end-to-end. The main open gaps are that dividend/income tracking isn't implemented yet (present in the data model but hardcoded to zero), two calculation engines (v1 and v2) currently coexist across the "At a Glance" and "Portfolio Performance" tabs rather than being unified, and there's no restore-from-backup path. Full detail on these is in §11 (Known Gaps / Follow-Up Items).

---

## 1. Overview

Portfolio Analyzer is a local, single-user web app (Streamlit) for tracking the true performance of a personal stock/ETF portfolio — not just its current value, but what it has actually returned, in whichever currency the user cares about. It supports holdings spread across multiple brokerages, currencies, and global exchanges, and computes FIFO cost basis, realized/unrealized P&L, and lifetime XIRR from imported transaction history.

The app runs entirely on the user's machine (`uv run streamlit run app.py`, `localhost:8501`), stores all data in a local SQLite file, and makes network calls only to Yahoo Finance for prices, FX rates, and company metadata. Transaction data can be entered via CSV or a screenshot of a brokerage statement, parsed with local OCR (no cloud vision API).

## 2. Problem Statement

Retail investors holding assets across multiple brokerages, currencies, and countries have no easy way to see a single, accurate performance number:

- Brokerage apps report performance only for their own account, in their own currency.
- Spreadsheets require manual FX conversion and don't track FIFO lots or XIRR correctly.
- Cloud portfolio trackers require uploading brokerage data to a third party.

Portfolio Analyzer solves this by letting the user import raw transaction/holdings data from any source and computing consistent, currency-normalized performance metrics locally.

## 3. Goals

- Let a user import transaction history (CSV or screenshot) from any brokerage, in any currency, for any Yahoo-Finance-covered ticker, with minimal manual data entry.
- Compute accurate FIFO cost basis, realized/unrealized P&L, and lifetime XIRR, correctly handling multi-currency trades via historical FX rates.
- Show current portfolio value and performance broken down by market, currency, sector, industry, investment type, or country.
- Keep all data local — no cloud storage, no account, no telemetry.
- Provide basic per-ticker research context (analyst ratings, price targets, fundamentals) without leaving the app.

## 4. Non-Goals

- Multi-user or multi-portfolio support (one SQLite file = one portfolio, no auth).
- Dividend/income tracking (explicitly deferred — see §12).
- Corporate action handling (splits, mergers, spin-offs) or dividend-adjusted historical pricing.
- Real-time/intraday pricing (daily closes only).
- Acting as a brokerage, executing trades, or providing investment advice.

## 5. Target User

An individual retail investor who:
- Holds positions across more than one brokerage and/or currency/country.
- Wants an accurate lifetime return figure (XIRR), not just "current value minus deposits."
- Is comfortable uploading a CSV or screenshot of their own statements.
- Prefers a local tool over a cloud SaaS product for privacy reasons.

## 6. Information Architecture

The app has a gated landing page (shown until the user clicks "Get Started") followed by four tabs, in order:

1. **Upload Transactions**
2. **At a Glance**
3. **Portfolio Performance**
4. **Stock Analysis**

Confirming an import on the Upload tab automatically navigates the user to the Portfolio Performance tab (regardless of tab order/position, since navigation targets the tab by name).

---

## 7. Functional Requirements

### 7.1 Upload Transactions

**Purpose:** get transaction or holdings data into the system with minimal friction, regardless of source format.

- User can download a blank CSV template.
- User can upload a `.csv` file, or a screenshot (`.png/.jpg/.jpeg`) of a transaction or holdings table.
- The system auto-detects column meaning (ticker, date, quantity, price/total value, type, company name, market, exchange rate, brokerage fee) from flexible header synonyms and content shape; when confidence is low, the user is prompted to manually map the ambiguous fields.
- The system auto-detects whether an uploaded file is a **transaction ledger** or a **holdings snapshot** (a statement with no per-trade history) and routes to the appropriate import flow.
- **Transaction import:**
  - Ambiguous "price" columns are auto-classified as per-share vs. total trade value, with a user-confirmable checkbox.
  - Company-name-only rows get an auto-suggested ticker (via Yahoo Finance search), always flagged for user confirmation.
  - Each row's native trading currency and historical FX rate (as of the trade date) are auto-populated and editable.
  - The system warns (without blocking) on unresolved tickers, guessed tickers, and tickers Yahoo Finance could not price-verify.
- **Snapshot import:** user confirms/edits a statement "as-of" date (auto-extracted from OCR text where possible) and maps ticker/quantity/book-cost/market-value columns. Snapshot data is stored separately from transaction history and never blended into lifetime investment/sales/XIRR figures.
- Before committing, the user reviews and edits all rows in an editable grid; rows can be selected and bulk-deleted.
- Validation blocks import when required fields are missing/invalid, or when a SELL would exceed the shares available (no unsupported short positions).
- Import mode: **Append** to existing data, or **Replace** all existing data (replace also clears cached prices/history, forcing a fresh refresh).
- On successful import, the user is shown a success message and taken directly to the Portfolio Performance tab.

### 7.2 At a Glance

**Purpose:** a lightweight, always-available summary of lifetime portfolio performance and data export.

- Heading: **"Portfolio Summary"**.
- Summary metrics: Total Invested, Total Sells, Current Portfolio Value, Total Return (realized + unrealized), XIRR, Total Sold (count).
- Best/worst performer callouts by unrealized P&L %.
- If holdings-snapshot data exists: book cost of snapshot-only holdings (shown separately) and a snapshot-to-today return, not blended into the main lifetime XIRR.
- Export actions: **Download PDF summary**, **Download all data backup (ZIP)** (one CSV per underlying data table — the app's only backup mechanism; there is currently no restore-from-backup path).
- Empty state when no transactions or snapshots exist yet.

### 7.3 Portfolio Performance

**Purpose:** the primary, most detailed view of current holdings and performance.

- Controls: manual "Refresh prices" button; date-range preset (Today / 7D / 12M / YTD / FY / All); "Group by" (Market / Currency / Sector / Industry / Investment Type / Country / No grouping); "Include closed positions" toggle; "Show graph" toggle.
- Prices, FX rates, and metadata auto-refresh when the tab is entered or the date range changes, in addition to the manual button — refresh failures degrade gracefully to cached/manual values with a non-blocking warning.
- Headline stats (always reflect the whole portfolio, independent of table filters): Portfolio value, Gain (with % of cost basis), Income (currently always 0 — not yet supported), Total Return.
- Optional investment growth chart with 5 view types: Value–Line, Growth–Stacked, Growth–Column, Value–Stacked, Treemap.
- Investments table: grouped by the selected dimension, each group subtotaled, with a portfolio grand total. Configurable to show values in $ or %, and to show/hide individual columns (Price, Quantity, Gain, Income, Total Return).
- Per-ticker manual price override (in the ticker's native currency), taking priority over the live/cached price everywhere in the app; clearing is done by entering 0.
- Empty state when no transactions exist yet.

### 7.4 Stock Analysis

**Purpose:** quick per-holding research context, without leaving the app.

- Ticker selector limited to tickers already present in the user's transaction history.
- Analyst ratings (Buy/Hold/Sell breakdown + consensus), with an explicit "no coverage" state for tickers without analyst coverage.
- 12-month price targets (High/Mean/Low vs. current price), shown only when all values are available.
- Financial health metrics (P/E trailing & forward, Debt/Equity, Current/Quick Ratio, ROE, Profit Margin, Revenue/Earnings Growth), each shown only when available.
- Data is refreshed at most every 15 minutes per ticker.
- Disclaimer: informational only, not investment advice.
- Empty state when no transactions exist yet.

---

## 8. Data & Calculations Requirements

### 8.1 Ingestion rules
- Recognize common header synonyms for every field (ticker, date, quantity, price, total value, type, company, FX rate, brokerage fee) across CSV and OCR-extracted tables.
- Support any ticker covered by Yahoo Finance, including non-US formats (e.g. `7203.T`, `0700.HK`, `601398.SS`); infer a human-readable market name from 24 known exchange suffixes, degrading gracefully (raw suffix) for unrecognized ones.
- OCR screenshot import must run fully locally (no cloud vision API) and reconstruct a table grid from raw word positions, tolerating multi-word/wrapped headers.
- Required fields: date, quantity, transaction type, and at least one of (ticker, company name) and one of (price, total value). Market, FX rate, and brokerage fee are optional enrichment.

### 8.2 Calculations
- FIFO lot matching per ticker; a SELL exceeding held quantity must be rejected at import time (never silently allowed).
- Metrics: Average Cost, Cost Basis, Current Price, Current Value, Unrealized P&L (and %), Realized P&L, Gain, Income, Total Return, Days Held, Oldest Lot Date, Weighted Avg Days Held, Price Status.
- Portfolio-level: lifetime Investment, Sales, Realized, Value, XIRR, Gain, Income, Total Return.
- XIRR computed from the full multi-currency cash-flow history (each flow converted at its own transaction-date FX rate) plus a final "current value" flow; degenerate cash-flow sets (e.g. all-positive) must return "unavailable" rather than error.
- All currency conversion for historical dates must use the FX rate as of that date, not today's rate.

### 8.3 Pricing & currency
- Prices and FX rates are sourced from Yahoo Finance and cached locally (SQLite), so the app is usable offline between refreshes.
- A failed refresh must never blank out a price — the last known value is kept and flagged as stale.
- Supported base currencies (with display symbol/formatting): USD, CAD, AUD, NZD, SGD, HKD, EUR, GBP, JPY, CNY, INR, KRW, CHF, SEK, NOK, DKK, BRL, MXN, ZAR, THB, TWD, AED, SAR. A traded ticker's native currency is not restricted to this list.

### 8.4 Persistence
- Single local SQLite database (`data/portfolio.db`), not version-controlled.
- Tables: transactions, price_cache, price_history, price_refresh_log, holdings_snapshot, settings, fx_cache, fx_history, ticker_metadata.
- "Replace all existing data" on import must also clear cached prices/history so figures are recomputed from a clean state.

---

## 9. Non-Functional Requirements

- **Privacy:** no data leaves the user's machine except calls to Yahoo Finance (prices, FX, metadata, ticker search) and local OCR processing. No telemetry, no account/login.
- **Resilience:** any external fetch failure (pricing, FX, metadata, analyst data) must degrade to cached/manual data with a visible but non-blocking warning — the UI must never fail to render because of a network issue.
- **Theming:** light/dark themes following OS preference.
- **Performance:** analyst/fundamental data cached at least 15 minutes per ticker to avoid redundant calls; ticker metadata (sector/industry/etc.) cached indefinitely since it rarely changes.
- **Platform:** Python ≥3.11, dependency-managed via `uv`.

---

## 10. Out of Scope (Current Version)

- Dividends/income (no transaction type for it yet).
- Corporate actions and split/dividend-adjusted pricing.
- Real-time/intraday quotes.
- Multi-user, multi-portfolio, or cloud sync.
- Restore-from-backup (export only, today).
- Capital-gain vs. currency-gain breakdown in the UI (the underlying per-lot data exists but is not yet surfaced as separate figures).

## 11. Known Gaps / Follow-Up Items

These reflect the current state of the codebase and are candidates for a future revision of this PRD or a cleanup pass:

1. **Two calculation engines**: "At a Glance" still runs on an older calculation path than "Portfolio Performance," which can make the two tabs' numbers diverge in edge cases. Needs a decision: unify onto one engine, or formally document the split.
2. **PDF export reflects "At a Glance" figures**, not the richer Portfolio Performance metrics — worth aligning once (1) is resolved.
3. **Income is fully unimplemented** — wired through the data model and charts but hardcoded to zero; needs a dividend transaction type to actually deliver.
4. Two chart functions (allocation donut, P&L% heatmap) exist in code but aren't currently shown in any tab.
5. An older date-range preset system exists unused alongside the one actually wired into the Performance tab.
6. The "Value – Stacked" growth chart always groups by Market, regardless of the user's selected "Group by" control elsewhere on the same tab.
7. No automated test suite exists yet.

---

## 12. Appendix — Tech Stack

| Layer | Choice |
|---|---|
| UI | Streamlit |
| Charts | Plotly (custom shared theme/palette) |
| Data | pandas |
| Prices/FX/metadata | yfinance (Yahoo Finance) |
| OCR | pytesseract + Pillow (local Tesseract) |
| XIRR | pyxirr |
| PDF export | reportlab |
| Storage | SQLite (stdlib `sqlite3`) |
| Packaging | uv |
