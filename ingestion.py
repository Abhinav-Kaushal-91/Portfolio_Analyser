"""Flexible CSV parsing, column detection, and validation."""
from __future__ import annotations

import re
import shutil
from io import BytesIO
from pathlib import Path

import pandas as pd
import pytesseract
from PIL import Image, ImageOps

REQUIRED_COLUMNS = ["ticker", "date", "quantity", "price", "transaction_type"]
HEADER_ALIASES = {
    "ticker": {"ticker", "symbol", "stock", "code", "instrument"},
    "market": {"market", "exchange"},
    "date": {"date", "trade date", "transaction date", "execution date", "order date", "trade date time"},
    "quantity": {"quantity", "qty", "shares", "share", "units", "unit", "volume", "no of shares"},
    "price": {"price", "execution price", "rate", "price share", "trade price", "fill price", "average price", "avg price", "unit price"},
    "total_value": {"total", "amount", "value", "total value", "consideration", "total amount", "trade value", "gross amount"},
    "transaction_type": {"transaction type", "type", "side", "action", "transaction", "trade type", "buy sell", "b s"},
    "company_name": {"name", "company", "security", "description", "company name", "security name"},
    "exchange_rate": {"exchange rate", "fx rate", "fx", "rate of exchange"},
    "brokerage": {"brokerage", "fee", "commission", "brokerage fee", "fees"},
}
# Fields that must always be present (date/quantity/type), fields where exactly one
# of an alternate pair suffices (an identity column, a price-shaped column), and
# fields that are pure enrichment — all per the v2 ingestion synonym table.
ALWAYS_REQUIRED_FIELDS = ["date", "quantity", "transaction_type"]
IDENTITY_ALT_FIELDS = ["ticker", "company_name"]
PRICE_ALT_FIELDS = ["price", "total_value"]
OPTIONAL_FIELDS = ["market", "exchange_rate", "brokerage"]
ALL_TRANSACTION_FIELDS = ALWAYS_REQUIRED_FIELDS + IDENTITY_ALT_FIELDS + PRICE_ALT_FIELDS + OPTIONAL_FIELDS
SNAPSHOT_ALIASES = {
    "ticker": HEADER_ALIASES["ticker"] | {"equity symbol"},
    "company_name": HEADER_ALIASES["company_name"] | {"name of shares", "equity description"},
    "quantity": HEADER_ALIASES["quantity"] | {"total quantity", "total shares"},
    "book_cost": {"book cost", "booking cost", "cost basis", "adjusted cost base", "acb", "total cost", "position cost"},
    "cost_per_share": {"cost per share", "cost/share", "cost per unit", "avg cost per share", "average cost per share", "unit cost"},
    "market_value": {"market value", "current value", "total value"},
}
# A statement can show both a position's Total Quantity and a non-loaned "Quantity" (with
# a separate Quantity on Loan) side by side — Total Quantity is the real position size and
# should win automatically rather than forcing the user to pick between them every import.
SNAPSHOT_PREFERRED = {"quantity": {"total quantity", "total shares"}}
TYPE_VALUES = {"BUY": "BUY", "B": "BUY", "PURCHASE": "BUY", "BOUGHT": "BUY", "SELL": "SELL", "S": "SELL", "SALE": "SELL", "SOLD": "SELL"}
# Allows digit-leading symbols (e.g. Tokyo "7203.T", Hong Kong "0700.HK", Shanghai "601398.SS").
TICKER_PATTERN = re.compile(r"^[A-Z0-9]{1,8}(?:[.\-][A-Z0-9]{1,8})?$")
# Market grouping is derived from the ticker's own Yahoo-style suffix — no separate
# CSV market column is required. Unknown suffixes just group under the raw suffix text.
MARKET_SUFFIXES = {
    "": "United States",
    "TO": "Toronto Stock Exchange",
    "V": "TSX Venture",
    "CN": "Canadian Securities Exchange",
    "NE": "NEO Exchange",
    "NS": "NSE India",
    "BO": "BSE India",
    "HK": "Hong Kong",
    "T": "Tokyo",
    "SS": "Shanghai",
    "SZ": "Shenzhen",
    "L": "London",
    "DE": "Xetra (Germany)",
    "PA": "Paris",
    "AS": "Amsterdam",
    "MI": "Milan",
    "SW": "Switzerland",
    "AX": "ASX (Australia)",
    "NZ": "New Zealand",
    "SI": "Singapore",
    "KS": "Korea (KOSPI)",
    "KQ": "Korea (KOSDAQ)",
    "SA": "Brazil (B3)",
    "MX": "Mexico",
}


def read_csv(upload: BytesIO) -> pd.DataFrame:
    return pd.read_csv(upload)


def _repair_headers(raw_headers: list[str]) -> list[str]:
    """Keep genuine header text; placeholder only the blank/duplicate cells."""
    seen: set[str] = set()
    headers = []
    for index, header in enumerate(raw_headers):
        name = header if header and header not in seen else f"Column {index + 1}"
        seen.add(name)
        headers.append(name)
    return headers


def _looks_like_data_row(row: list[str]) -> bool:
    """A real ledger/position row always has a number; a wrapped header line never does."""
    return any(re.search(r"\d", cell) for cell in row if cell)


def _locate_tesseract() -> None:
    """pytesseract needs the system OCR binary; find it if it isn't already on PATH."""
    if shutil.which("tesseract"):
        return
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ):
        if Path(candidate).exists():
            pytesseract.pytesseract.tesseract_cmd = candidate
            return


_locate_tesseract()


def _cluster_positions(values: list[float], min_gap: float, gap_multiplier: float) -> list[int]:
    """Group nearby 1D word-center positions into row or column clusters."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    gaps = [values[order[i + 1]] - values[order[i]] for i in range(len(order) - 1)]
    typical_gap = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    threshold = max(typical_gap * gap_multiplier, min_gap)
    labels = [0] * len(values)
    cluster = 0
    for i in range(1, len(order)):
        if values[order[i]] - values[order[i - 1]] > threshold:
            cluster += 1
        labels[order[i]] = cluster
    return labels


def _merge_row_phrases(row_words: pd.DataFrame) -> list[tuple[float, str]]:
    """Merge adjacent words on one visual line into phrases, splitting only at wider-than-a-space gaps."""
    ordered = row_words.sort_values("cx")
    phrases: list[tuple[float, str]] = []
    text: str | None = None
    left = right = prev_right = None
    for _, word in ordered.iterrows():
        word_left, word_right = float(word.left), float(word.left) + float(word.width)
        if prev_right is not None and word_left - prev_right > 18.0:
            phrases.append(((left + right) / 2.0, text))
            text = left = None
        text = f"{text} {word.text}" if text else str(word.text)
        left = word_left if left is None else left
        right = word_right
        prev_right = word_right
    if text is not None:
        phrases.append(((left + right) / 2.0, text))
    return phrases


def _rows_from_words(words: pd.DataFrame) -> list[list[str]]:
    """Reconstruct a row/column text grid from OCR word boxes using two-level position clustering.

    Words are first merged into phrases along each visual line using a tight
    (single-space-sized) gap, then those phrases are clustered into columns using
    a wider (column-gutter-sized) gap. A single threshold can't do both jobs at
    once: the gap inside a multi-word header ("Market Price* ($)") is often close
    in size to the gap between adjacent, tightly-packed columns.
    """
    words = words.copy()
    words["cx"] = words.left + words.width / 2.0
    words["cy"] = words.top + words.height / 2.0
    words["row"] = _cluster_positions(words.cy.tolist(), min_gap=8.0, gap_multiplier=1.6)

    phrases: list[tuple[int, float, str]] = []
    for row_id, group in words.groupby("row"):
        for cx, text in _merge_row_phrases(group):
            phrases.append((row_id, cx, text))
    if not phrases:
        return []

    col_labels = _cluster_positions([cx for _, cx, _ in phrases], min_gap=45.0, gap_multiplier=1.8)
    n_rows = max(row for row, _, _ in phrases) + 1
    n_cols = max(col_labels) + 1
    grid = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    for (row_id, _, text), col_id in zip(phrases, col_labels):
        grid[row_id][col_id] = f"{grid[row_id][col_id]} {text}".strip() if grid[row_id][col_id] else text
    return [row for row in grid if any(cell for cell in row)]


def read_image(upload: BytesIO) -> pd.DataFrame:
    """Extract the most likely ledger or holdings-snapshot table from a screenshot via local OCR."""
    upload.seek(0)
    image = ImageOps.grayscale(Image.open(upload))
    if image.width < 1500:
        scale = 1500 / image.width
        image = image.resize((int(image.width * scale), int(image.height * scale)), Image.Resampling.LANCZOS)

    data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DATAFRAME)
    words = data[(pd.to_numeric(data.conf, errors="coerce") > 0) & data.text.astype(str).str.strip().ne("")]
    if words.empty:
        raise ValueError("No readable text was found in this image.")

    rows = _rows_from_words(words)
    if len(rows) < 2:
        raise ValueError("Could not detect a table with a header and at least one data row.")

    header_row, body = rows[0], rows[1:]
    # A column header that wraps onto a second visual line (e.g. "Market" / "Price* ($)")
    # gets reconstructed as its own row rather than a newline inside one cell. Rejoin it.
    if body and not _looks_like_data_row(body[0]):
        header_row = [f"{top} {bottom}".strip() for top, bottom in zip(header_row, body[0])]
        body = body[1:]
    headers = _repair_headers(header_row)
    # Section labels, footnotes, and totals rows fill only a couple of cells;
    # real rows populate most of the columns.
    min_filled = len(headers) // 2 + 1
    body = [row for row in body if sum(1 for cell in row if cell) >= min_filled]
    if not body:
        raise ValueError("No table rows had enough recognized text to use.")
    # Only now that noise rows are gone can we tell a genuinely empty column
    # (clustering artifact) from one that merely has no data in a decorative row.
    keep = [c for c in range(len(headers)) if any(row[c] for row in body)]
    headers = [headers[c] for c in keep]
    body = [[row[c] for c in keep] for row in body]

    table = pd.DataFrame(body, columns=headers)
    table.attrs["import_kind"] = "snapshot" if is_snapshot_table(table) else "transactions"
    table.attrs["as_of_date"] = extract_as_of_date(pytesseract.image_to_string(image))
    return table


def _normalise_header(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()


def _numeric_ratio(series: pd.Series) -> float:
    values = series.dropna()
    if values.empty:
        return 0.0
    return float(pd.to_numeric(values.astype(str).str.replace(",", "", regex=False).str.replace("$", "", regex=False), errors="coerce").notna().mean())


def _date_ratio(series: pd.Series) -> float:
    values = series.dropna()
    if values.empty:
        return 0.0
    text = values.astype(str).str.strip()
    # Do not treat arbitrary quantities (for example 10) as Unix-epoch dates.
    date_shaped = text.str.contains(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}", regex=True)
    return float((pd.to_datetime(values, errors="coerce", format="mixed").notna() & date_shaped).mean())


def _type_ratio(series: pd.Series) -> float:
    values = series.dropna().astype(str).str.strip().str.upper()
    return float(values.isin(TYPE_VALUES).mean()) if not values.empty else 0.0


def _ticker_ratio(series: pd.Series) -> float:
    values = series.dropna().astype(str).str.strip().str.upper()
    # B/S are common buy/sell abbreviations, not useful ticker evidence.
    values = values.loc[~values.isin(TYPE_VALUES)]
    return float(values.str.match(TICKER_PATTERN).mean()) if not values.empty else 0.0


NUMERIC_FIELDS = {"quantity", "price", "total_value", "exchange_rate", "brokerage"}
FREE_TEXT_FIELDS = {"company_name", "market"}


def _score(field: str, column: str, series: pd.Series) -> float:
    header = _normalise_header(column)
    aliases = HEADER_ALIASES[field]
    if header in aliases:
        return 100.0
    header_score = 75.0 if any(alias in header or header in alias for alias in aliases) else 0.0
    if field == "date":
        data_score = 65.0 * _date_ratio(series)
    elif field == "transaction_type":
        data_score = 65.0 * _type_ratio(series)
    elif field == "ticker":
        data_score = 65.0 * _ticker_ratio(series)
    elif field in FREE_TEXT_FIELDS:
        # Free text (a name, a short exchange code) has no reliable content signal
        # distinct from any other text column — a header match is the only evidence.
        data_score = 0.0
    else:
        # Numeric content alone cannot reliably distinguish quantity from price from a fee.
        data_score = 15.0 * _numeric_ratio(series)
    return max(header_score, data_score)


def _header_match(column: str, aliases: set[str]) -> bool:
    header = _normalise_header(column)
    return header in aliases or any(alias in header or header in alias for alias in aliases)


_BLANK_HEADER_PLACEHOLDER = re.compile(r"^column \d+$")


def detect_snapshot_mapping(raw: pd.DataFrame) -> tuple[dict[str, str], dict[str, list[str]]]:
    mapping: dict[str, str] = {}
    attention: dict[str, list[str]] = {}
    claimed: set[str] = set()
    for field, aliases in SNAPSHOT_ALIASES.items():
        candidates = []
        for column in raw.columns:
            column = str(column)
            if column in claimed or not _header_match(column, aliases):
                continue
            normalised = _normalise_header(column)
            score = 100 if normalised in aliases else 75
            if normalised in SNAPSHOT_PREFERRED.get(field, set()):
                score += 10
            candidates.append((score, column))
        candidates.sort(reverse=True)
        best_score = candidates[0][0] if candidates else 0
        best = [column for score, column in candidates if score == best_score]
        if len(best) == 1:
            mapping[field] = best[0]
            claimed.add(best[0])
        else:
            attention[field] = [column for _, column in candidates]
    # Some statements give the company/security-name column no header at all
    # (e.g. a "Portfolio Assets"-style export where every other column is
    # labeled but the name column is bare text on the left). A truly blank
    # header is repaired into a "Column N" placeholder upstream (_repair_headers)
    # -- a real header never reads that literally -- so a single leftover
    # placeholder column that's mostly non-numeric text is almost certainly it.
    if "company_name" not in mapping and not attention.get("company_name"):
        blank_text_columns = [
            str(column) for column in raw.columns
            if str(column) not in claimed
            and _BLANK_HEADER_PLACEHOLDER.match(_normalise_header(column))
            and _numeric_ratio(raw[column]) < 0.3
        ]
        if len(blank_text_columns) == 1:
            mapping["company_name"] = blank_text_columns[0]
            claimed.add(blank_text_columns[0])
            attention.pop("company_name", None)
    return mapping, attention


def is_snapshot_table(raw: pd.DataFrame) -> bool:
    mapping, _ = detect_snapshot_mapping(raw)
    headers = {_normalise_header(column) for column in raw.columns}
    has_ledger_fields = any(_header_match(column, HEADER_ALIASES["date"]) or _header_match(column, HEADER_ALIASES["transaction_type"]) for column in headers)
    has_identity = "ticker" in mapping or "company_name" in mapping
    has_cost_info = "book_cost" in mapping or "cost_per_share" in mapping
    return has_identity and has_cost_info and {"quantity", "market_value"}.issubset(mapping) and not has_ledger_fields


def extract_as_of_date(text: str) -> pd.Timestamp | None:
    match = re.search(r"(?:as of|statement date|period ending)\s*:?\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}[-/]\d{1,2}[-/]\d{1,2})", text, re.IGNORECASE)
    if not match:
        return None
    parsed = pd.to_datetime(match.group(1), errors="coerce", format="mixed")
    return None if pd.isna(parsed) else pd.Timestamp(parsed)


def parse_snapshot(raw: pd.DataFrame, mapping: dict[str, str], as_of_date: pd.Timestamp, source_filename: str, as_of_estimated: bool) -> tuple[pd.DataFrame, pd.DataFrame]:
    has_ticker, has_company = "ticker" in mapping, "company_name" in mapping
    has_book_cost, has_cost_per_share = "book_cost" in mapping, "cost_per_share" in mapping
    if not (has_ticker or has_company):
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Map a Symbol/Ticker or a Name/Description column"]})
    if not (has_book_cost or has_cost_per_share):
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Map a Book Cost or a Cost Per Share column"]})
    if "quantity" not in mapping:
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Map a Quantity column"]})
    if len(set(mapping.values())) != len(mapping.values()):
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Each field must use a different column"]})
    frame = pd.DataFrame({field: raw[column] for field, column in mapping.items()})
    frame["ticker"] = frame.ticker.astype(str).str.strip().str.upper() if has_ticker else ""
    frame["company_name"] = frame.company_name.astype(str).str.strip() if has_company else None
    frame["quantity"] = pd.to_numeric(frame.quantity.astype(str).str.replace(",", "", regex=False), errors="coerce")
    if has_cost_per_share:
        # Given directly by the statement — more accurate than deriving it from a
        # total, which compounds whatever rounding the statement itself already did.
        frame["book_cost_per_share"] = pd.to_numeric(frame.cost_per_share.astype(str).str.replace(",", "", regex=False).str.replace("$", "", regex=False), errors="coerce")
    else:
        book = pd.to_numeric(frame.book_cost.astype(str).str.replace(",", "", regex=False).str.replace("$", "", regex=False), errors="coerce")
        # Wealthsimple's Book Cost is the position's total cost, so persist cost per share.
        frame["book_cost_per_share"] = book / frame.quantity
    errors = []
    for index, row in frame.iterrows():
        row_errors = []
        has_identity = (row.ticker and row.ticker != "NAN") or (isinstance(row.company_name, str) and row.company_name.strip())
        if not has_identity: row_errors.append("ticker or company name is required")
        if pd.isna(row.quantity) or row.quantity <= 0: row_errors.append("quantity must be positive")
        if pd.isna(row.book_cost_per_share) or row.book_cost_per_share < 0: row_errors.append("cost must be zero or positive")
        if row_errors: errors.append({"row": index + 2, "error": "; ".join(row_errors)})
    frame["as_of_date"] = as_of_date
    frame["as_of_estimated"] = int(as_of_estimated)
    frame["source_filename"] = source_filename
    return frame[["ticker", "company_name", "quantity", "book_cost_per_share", "as_of_date", "as_of_estimated", "source_filename"]], pd.DataFrame(errors)


def detect_transaction_mapping(raw: pd.DataFrame) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Return confident automatic mappings plus fields needing user attention.

    Unlike a plain required-column list, identity (ticker/company name) and price
    (price/total value) each need only ONE side of their pair — the other is only
    flagged if neither side of the pair was found.
    """
    candidates_by_field = {
        field: sorted(
            ((score, str(column)) for column in raw.columns if (score := _score(field, str(column), raw[column])) > 0),
            reverse=True,
        )
        for field in ALL_TRANSACTION_FIELDS
    }
    mapping: dict[str, str] = {}
    claimed: set[str] = set()
    # Fields with a strong content signal (not just a header name) go first, so a
    # weakly-scored free-text field never steals a column a stronger field also wants.
    priority = ["date", "transaction_type", "ticker", "quantity", "price", "total_value",
                "company_name", "exchange_rate", "brokerage", "market"]
    for field in priority:
        candidates = [(score, column) for score, column in candidates_by_field[field] if column not in claimed]
        if not candidates:
            continue
        best_score, best_column = candidates[0]
        second_score = candidates[1][0] if len(candidates) > 1 else 0.0
        confident = best_score >= 75 or (best_score >= 60 and best_score - second_score >= 20)
        if confident:
            mapping[field] = best_column
            claimed.add(best_column)

    attention: dict[str, list[str]] = {}
    for field in ALWAYS_REQUIRED_FIELDS:
        if field not in mapping:
            attention[field] = [c for _, c in candidates_by_field[field] if c not in claimed][:3]
    if not any(field in mapping for field in IDENTITY_ALT_FIELDS):
        attention["ticker"] = [c for _, c in candidates_by_field["ticker"] if c not in claimed][:3]
        attention["company_name"] = [c for _, c in candidates_by_field["company_name"] if c not in claimed][:3]
    if not any(field in mapping for field in PRICE_ALT_FIELDS):
        attention["price"] = [c for _, c in candidates_by_field["price"] if c not in claimed][:3]
        attention["total_value"] = [c for _, c in candidates_by_field["total_value"] if c not in claimed][:3]
    return mapping, attention


def detect_price_representation(price_values: pd.Series, quantity_values: pd.Series) -> str:
    """Guess whether a column mapped as 'price' is actually a total trade value.

    A 'Price' column that's really a total looks implausible as a per-share price
    (too large) but becomes plausible once divided by quantity — and that only
    matters when quantity often exceeds 1 (a single-share trade can't tell the two
    apart, since total and per-share price are the same number).
    """
    valid = price_values.notna() & quantity_values.notna() & (quantity_values > 0)
    if valid.sum() == 0:
        return "per_share"
    price, qty = price_values[valid], quantity_values[valid]
    # $5,000/share comfortably covers ordinary retail stock prices (even pre-split
    # AMZN/GOOGL/NVDA highs) without also covering "shares x price" totals, which
    # for a multi-hundred/thousand-share retail trade routinely land well above it.
    ceiling = 5_000
    as_is_plausible = ((price >= 0.01) & (price <= ceiling)).mean()
    as_total_plausible = (((price / qty) >= 0.01) & ((price / qty) <= ceiling)).mean()
    if as_total_plausible > as_is_plausible + 0.2 and (qty > 1).mean() > 0.3:
        return "total"
    return "per_share"


def resolve_company_name_to_ticker(name: str) -> tuple[str | None, str | None]:
    """Best-guess ticker for a free-text company/security name, via Yahoo's own search.

    Always a guess to be confirmed, never applied silently — a wrong resolution
    would corrupt cost basis or misattribute the trade to the wrong company entirely.
    """
    import yfinance as yf

    try:
        results = yf.Search(name, max_results=5).quotes
    except Exception:
        return None, None
    equities = [r for r in results if r.get("quoteType") in ("EQUITY", "ETF")]
    if not equities:
        return None, None
    best = equities[0]
    return best.get("symbol"), best.get("longname") or best.get("shortname")


def resolve_missing_tickers(frame: pd.DataFrame) -> pd.DataFrame:
    """Fill in a ticker guess for any row that has a company name but no ticker yet.

    Adds a `ticker_guessed` flag column so the review screen can visibly mark rows
    that need a human to confirm the resolution, rather than trusting it blindly.
    """
    frame = frame.copy()
    frame["ticker_guessed"] = False
    blank = frame.ticker.isna() | frame.ticker.isin(["", "NAN"])
    needs_resolution = frame.loc[blank & frame.company_name.notna(), "company_name"].unique()
    if len(needs_resolution) == 0:
        return frame
    resolved = {name: resolve_company_name_to_ticker(name) for name in needs_resolution}
    for index, row in frame.loc[blank & frame.company_name.notna()].iterrows():
        guess, _ = resolved.get(row.company_name, (None, None))
        if guess:
            frame.loc[index, "ticker"] = guess
            frame.loc[index, "ticker_guessed"] = True
    return frame


def market_for_ticker(ticker: str) -> str:
    """Human-readable market name derived from a ticker's exchange suffix — no new CSV input needed."""
    if not isinstance(ticker, str) or "." not in ticker:
        return MARKET_SUFFIXES[""]
    suffix = ticker.rsplit(".", 1)[1].upper()
    return MARKET_SUFFIXES.get(suffix, suffix)


def parse_transactions_v2(
    raw: pd.DataFrame, mapping: dict[str, str], price_is_total: bool | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Parse a mapped transaction file into the v2 schema (ticker, company_name,
    exchange_rate, brokerage_fee alongside the original v1 fields).

    `price_is_total`: None auto-detects per-row via `detect_price_representation`;
    True/False overrides it (the review screen's confirm/reject of the auto-guess).
    """
    has_ticker, has_company = "ticker" in mapping, "company_name" in mapping
    has_price, has_total = "price" in mapping, "total_value" in mapping
    if not (has_ticker or has_company):
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Map a Ticker or Company Name column"]})
    if not (has_price or has_total):
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Map a Price or Total Value column"]})
    missing = [field for field in ALWAYS_REQUIRED_FIELDS if field not in mapping]
    if missing:
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": [f"Missing mappings: {', '.join(missing)}"]})
    if len(set(mapping.values())) != len(mapping.values()):
        return pd.DataFrame(), pd.DataFrame({"row": ["File"], "error": ["Each field must use a different column"]})

    frame = pd.DataFrame({field: raw[source] for field, source in mapping.items()})

    def clean_number(series: pd.Series) -> pd.Series:
        return pd.to_numeric(series.astype(str).str.replace(",", "", regex=False).str.replace("$", "", regex=False), errors="coerce")

    frame["date"] = pd.to_datetime(frame["date"], errors="coerce", format="mixed")
    frame["quantity"] = clean_number(frame["quantity"])
    frame["transaction_type"] = frame["transaction_type"].astype(str).str.strip().str.upper().map(TYPE_VALUES).fillna("")
    frame["ticker"] = frame["ticker"].astype(str).str.strip().str.upper() if has_ticker else ""
    frame["company_name"] = frame["company_name"].astype(str).str.strip() if has_company else None

    if has_total:
        frame["total_value"] = clean_number(frame["total_value"])
    if has_price:
        frame["price"] = clean_number(frame["price"])
        auto_total = price_is_total if price_is_total is not None else detect_price_representation(frame["price"], frame["quantity"]) == "total"
        if auto_total:
            frame["price"] = frame["price"] / frame["quantity"]
    else:
        frame["price"] = frame["total_value"] / frame["quantity"]

    frame["exchange_rate"] = clean_number(frame["exchange_rate"]).fillna(1.0) if "exchange_rate" in mapping else 1.0
    frame["brokerage_fee"] = clean_number(frame["brokerage"]) if "brokerage" in mapping else None
    frame["brokerage_currency"] = None

    errors: list[dict[str, str | int]] = []
    for index, row in frame.iterrows():
        row_errors = []
        has_identity = (row.ticker and row.ticker != "NAN") or (isinstance(row.company_name, str) and row.company_name.strip())
        if not has_identity: row_errors.append("ticker or company name is required")
        if pd.isna(row["date"]): row_errors.append("date is invalid")
        if pd.isna(row["quantity"]) or row["quantity"] <= 0: row_errors.append("quantity must be positive")
        if pd.isna(row["price"]) or row["price"] < 0: row_errors.append("price must be zero or positive")
        if row["transaction_type"] not in {"BUY", "SELL"}: row_errors.append("transaction type must be BUY or SELL")
        if row_errors: errors.append({"row": index + 2, "error": "; ".join(row_errors)})

    keep = ["ticker", "company_name", "date", "quantity", "price", "transaction_type", "exchange_rate", "brokerage_fee", "brokerage_currency"]
    return frame[keep], pd.DataFrame(errors)


def validate_transaction_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Re-check a review grid after the user has hand-edited it — same rules as
    parse_transactions_v2, since inline edits can reintroduce blanks or bad values."""
    errors = []
    for index, row in frame.iterrows():
        row_errors = []
        ticker = str(row.get("ticker") or "").strip()
        if not ticker or ticker.upper() == "NAN": row_errors.append("ticker is required (resolve or enter manually)")
        if pd.isna(row.get("date")): row_errors.append("date is invalid")
        quantity = row.get("quantity")
        if pd.isna(quantity) or quantity <= 0: row_errors.append("quantity must be positive")
        price = row.get("price")
        if pd.isna(price) or price < 0: row_errors.append("price must be zero or positive")
        if row.get("transaction_type") not in {"BUY", "SELL"}: row_errors.append("type must be BUY or SELL")
        rate = row.get("exchange_rate")
        if pd.isna(rate) or rate <= 0: row_errors.append("exchange rate must be positive")
        if row_errors: errors.append({"row": index + 1, "error": "; ".join(row_errors)})
    return pd.DataFrame(errors)


def validate_snapshot_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Re-check a snapshot review grid after ticker edits — only ticker is editable there,
    so this only needs to catch rows a name-based guess couldn't resolve and the user hasn't
    filled in by hand yet."""
    errors = []
    for index, row in frame.iterrows():
        ticker = str(row.get("ticker") or "").strip()
        if not ticker or ticker.upper() == "NAN":
            errors.append({"row": index + 1, "error": "ticker is required (resolve or enter manually)"})
    return pd.DataFrame(errors)


def validate_no_oversells(frame: pd.DataFrame) -> pd.DataFrame:
    """Return errors if any sale would create a short position."""
    errors = []
    balances: dict[str, float] = {}
    ordered = frame.sort_values(["date", "id"] if "id" in frame else ["date"], kind="stable")
    for index, row in ordered.iterrows():
        ticker = row["ticker"]
        balance = balances.get(ticker, 0.0) + (row["quantity"] if row["transaction_type"] == "BUY" else -row["quantity"])
        if balance < -1e-9:
            errors.append({"row": index + 2 if isinstance(index, int) else str(index), "error": f"SELL exceeds available {ticker} shares"})
        balances[ticker] = balance
    return pd.DataFrame(errors)
