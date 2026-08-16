from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd
import streamlit as st

import calculations
import charts
import db
import ingestion
import pricing
from reporting import summary_pdf

st.set_page_config(page_title="Portfolio Analyzer", page_icon="📈", layout="wide")
db.initialize()

CURRENCY_SYMBOLS = {
    "USD": "$", "CAD": "C$", "AUD": "A$", "NZD": "NZ$", "SGD": "S$", "HKD": "HK$",
    "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥", "INR": "₹", "KRW": "₩",
    "CHF": "CHF ", "SEK": "kr ", "NOK": "kr ", "DKK": "kr ", "BRL": "R$", "MXN": "MX$",
    "ZAR": "R ", "THB": "฿", "TWD": "NT$", "AED": "AED ", "SAR": "SAR ",
}
CURRENCY_OPTIONS = list(CURRENCY_SYMBOLS)

base_currency = db.get_setting("base_currency", "USD")
if base_currency not in CURRENCY_OPTIONS:
    base_currency = "USD"


def currency_symbol() -> str:
    return CURRENCY_SYMBOLS.get(base_currency, f"{base_currency} ")


def money(value: float | None) -> str:
    return "—" if value is None or pd.isna(value) else f"{currency_symbol()}{value:,.2f}"


def percent(value: float | None) -> str:
    return "—" if value is None or pd.isna(value) else f"{value:.2%}"


def _confirm_import(to_import: pd.DataFrame, replace_mode: bool) -> None:
    """Runs as the Confirm-import button's on_click callback — callbacks execute
    BEFORE the script reruns, which is the only point a keyed widget's session_state
    (like st.tabs' "active_tab") can be reassigned; setting it later, inline after the
    button in the normal script body, raises since that widget already ran this pass."""
    count = db.replace_transactions(to_import) if replace_mode else db.append_transactions(to_import)
    st.session_state.pop("review_frame", None)
    st.session_state.pop("review_source_id", None)
    st.session_state["active_tab"] = "Portfolio Performance"
    st.session_state["last_active_tab"] = "Upload Transactions"
    st.session_state["import_success_message"] = f"Imported {count} transaction(s)."


def data_backup() -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, frame in db.export_all_data().items():
            archive.writestr(f"{name}.csv", frame.to_csv(index=False))
    return buffer.getvalue()


def _enter_app() -> None:
    st.session_state["entered_app"] = True


def render_landing_page() -> None:
    """The same marketing/help content as website/index.html, but as native Streamlit
    elements rather than an embedded iframe — an iframe is a separate document with its
    own independent light/dark resolution (that's what caused the app to show light while
    the embedded page showed dark), and it would sit BELOW this app's own title/currency/tab
    chrome rather than replacing it. Native content shares this page's one resolved theme
    and is the only away to make "Get Started" actually navigate into the app itself."""
    nav_left, nav_right = st.columns([4, 1])
    with nav_left:
        st.markdown("### 📈 Portfolio Analyzer")
    with nav_right:
        st.button("Get Started", type="primary", on_click=_enter_app, key="nav_get_started")

    st.divider()
    st.title("See your portfolio's true performance")
    st.write(
        "Upload your buy/sell transactions and "
        "Portfolio Analyzer turns them into real numbers: FIFO cost basis, realized and "
        "unrealized gains, and your true annualized return (XIRR), in whatever currency you "
        "hold. Nothing is ever uploaded to the cloud."
    )
    cta_col, note_col = st.columns([1, 3])
    with cta_col:
        st.button("Get Started", type="primary", on_click=_enter_app, key="hero_get_started")
    with note_col:
        st.caption("No sign-up needed · 100% local")

    st.divider()
    st.subheader("Built for one honest question")
    st.caption('Not "what\'s it worth today" — what did it actually return, in the currency you care about.')
    features = [
        ("📤", "Import your trades", "Upload a CSV of buy/sell transactions — no cloud vision API, nothing ever leaves your machine."),
        ("📈", "See your true return", "FIFO-based cost basis, realized and unrealized P&L, and a lifetime XIRR that blends every cash flow into one honest annualized number."),
        ("🔄", "Live pricing", "Current prices refresh from Yahoo Finance the moment you open the Performance tab, plus a manual refresh anytime."),
        ("🌍", "Any currency, one number", "Hold NSE, HKEX, or Tokyo listings alongside US stocks — pick one base currency and every figure converts using the exchange rate on the day each trade happened."),
    ]
    for col, (icon, feature_title, body) in zip(st.columns(4), features):
        with col:
            st.markdown(f"##### {icon} {feature_title}")
            st.caption(body)

    st.divider()
    st.subheader("Frequently asked questions")
    faqs = [
        ("What file formats can I upload?", "A CSV of your buy/sell transactions."),
        ("Does my data leave my computer?", "No. Your transactions, cached prices, and exchange rates are stored in a local database file on your machine. The only outbound connections are to Yahoo Finance, when refreshing prices or currency exchange rates."),
        ("Where do current prices come from?", "Live prices are fetched from Yahoo Finance automatically the moment you open the Performance tab, and can be refreshed manually anytime after that."),
        ("Can I hold stocks in more than one currency?", "Yes. Each ticker's own trading currency is detected automatically, and you choose one base currency to view everything in. Today's value converts at the live exchange rate; past investment, sales, and realized gains each convert at the rate on their own transaction date."),
        ("How is my return calculated?", "Total return uses XIRR, which accounts for the exact timing and size of every transaction — a more accurate measure than a simple percentage gain."),
        ("What if I only sell part of a position?", "Cost basis is tracked using FIFO — the earliest shares you bought are treated as the first ones sold."),
    ]
    for question, answer in faqs:
        with st.expander(question):
            st.write(answer)

    st.divider()
    st.caption("Runs 100% locally · your data never leaves your machine")


if not st.session_state.get("entered_app", False):
    render_landing_page()
    st.stop()

title_col, currency_col = st.columns([4, 1])
with title_col:
    st.title("Portfolio Analyzer")
    st.caption("Local FIFO portfolio tracking · true returns across every currency")
with currency_col:
    base_currency = st.selectbox("Base currency", CURRENCY_OPTIONS, index=CURRENCY_OPTIONS.index(base_currency), help="All holdings, whatever currency they trade in, are converted into this currency for display.")
    db.set_setting("base_currency", base_currency)

upload_tab, historical_tab, performance_tab, analysis_tab = st.tabs(
    ["Upload Transactions", "At a Glance", "Portfolio Performance", "Stock Analysis"],
    on_change="rerun",
    key="active_tab",
)
# Detect the Upload -> Performance (or any -> Performance) transition, whether it came from
# a manual tab click or a future programmatic tab switch (e.g. after confirming an import).
# Reruns triggered by widgets already inside the Performance tab leave active_tab unchanged,
# so this only fires once per genuine transition, not on every interaction within the tab.
active_tab = st.session_state["active_tab"]
performance_tab_entered = active_tab == "Portfolio Performance" and st.session_state.get("last_active_tab") != "Portfolio Performance"
st.session_state["last_active_tab"] = active_tab

with upload_tab:
    st.subheader("Import transactions")
    template = (Path(__file__).parent / "sample_data" / "transactions_template.csv").read_bytes()
    st.download_button("Download CSV template", template, "transactions_template.csv", "text/csv")
    st.markdown(
        "Columns can appear in any order, under any reasonable header:\n"
        "- Ticker **or** Company Name\n"
        "- Price per share **or** Total trade value\n"
        "- Optional: Market, Exchange Rate, Brokerage\n\n"
        "We'll auto-detect what's what and map the rest for you."
    )
    upload = st.file_uploader("Transaction file", type=["csv"], help="A CSV of a transaction or holdings table.")

    if upload:
        source_id = f"{upload.name}:{upload.size}"
        if st.session_state.get("review_source_id") != source_id:
            # A genuinely new file -- reset any in-progress review from a previous upload.
            st.session_state.review_source_id = source_id
            st.session_state.pop("review_frame", None)
            st.session_state.pop("snapshot_review_frame", None)

        try:
            raw = ingestion.read_csv(upload) if upload.name.lower().endswith(".csv") else ingestion.read_image(upload)
        except (UnicodeDecodeError, pd.errors.ParserError, ValueError, OSError) as error:
            st.error(f"This file could not be read: {error}")
            raw = None

        if raw is not None and raw.empty:
            st.error("This file has no transaction rows.")
        elif raw is not None and st.session_state.get("review_frame") is None and st.session_state.get("snapshot_review_frame") is None:
            import_kind = raw.attrs.get("import_kind", "transactions")
            if import_kind == "snapshot":
                st.info("Holdings snapshot detected. It will remain separate from transaction-history accounting.")
                mapping, attention = ingestion.detect_snapshot_mapping(raw)
                with st.expander("Detected columns (for troubleshooting OCR results)"):
                    st.write(f"Columns found: {list(raw.columns)}")
                    st.dataframe(raw.head(5), hide_index=True, width="stretch")
                detected_date = raw.attrs.get("as_of_date")
                with st.form("snapshot_import"):
                    snapshot_date = st.date_input("Statement as-of date", value=(detected_date.date() if detected_date is not None else pd.Timestamp.today().date()))
                    estimated = detected_date is None
                    if estimated:
                        st.caption("No statement as-of date was found; today will be saved as an estimate.")
                    selected = dict(mapping)
                    for field in attention:
                        options = ["— Select a column —", *[column for column in raw.columns if column not in selected.values()]]
                        selected[field] = st.selectbox(field.replace("_", " ").title(), options, key=f"snapshot_map_{field}")
                    apply_mapping = st.form_submit_button("Validate snapshot", type="primary")
                if apply_mapping:
                    selected = {field: column for field, column in selected.items() if column != "— Select a column —"}
                    parsed, errors = ingestion.parse_snapshot(raw, selected, pd.Timestamp(snapshot_date), upload.name, estimated)
                    if not errors.empty:
                        st.error("The file has validation errors.")
                        st.dataframe(errors, hide_index=True, width="stretch")
                    else:
                        # A row with no ticker but a company name gets a best-guess ticker here,
                        # always flagged for confirmation in the review grid below — never applied
                        # silently, since a wrong resolution would misattribute the whole position.
                        parsed = ingestion.resolve_missing_tickers(parsed)
                        st.session_state.snapshot_review_frame = parsed.reset_index(drop=True)
                        st.rerun()
            else:
                mapping, attention = ingestion.detect_transaction_mapping(raw)
                confirmed_mapping = None
                if attention:
                    st.warning("A few fields could not be identified confidently. Map the missing or ambiguous ones below (a Ticker or a Company Name, and a Price or a Total Value, are both accepted).")
                    with st.form("column_mapping"):
                        selected = dict(mapping)
                        for field in attention:
                            options = ["— Select a column —", *[c for c in raw.columns if c not in selected.values()]]
                            selected[field] = st.selectbox(field.replace("_", " ").title(), options, key=f"map_{field}")
                        apply_mapping = st.form_submit_button("Validate selected columns", type="primary")
                    if apply_mapping:
                        confirmed_mapping = {field: column for field, column in selected.items() if column != "— Select a column —"}
                else:
                    confirmed_mapping = mapping

                if confirmed_mapping:
                    price_is_total = None
                    if "price" in confirmed_mapping and "total_value" not in confirmed_mapping:
                        price_numeric = pd.to_numeric(raw[confirmed_mapping["price"]].astype(str).str.replace(",", "", regex=False).str.replace("$", "", regex=False), errors="coerce")
                        quantity_numeric = pd.to_numeric(raw[confirmed_mapping["quantity"]].astype(str).str.replace(",", "", regex=False), errors="coerce")
                        guessed_total = ingestion.detect_price_representation(price_numeric, quantity_numeric) == "total"
                        price_is_total = st.checkbox(
                            f"Treat '{confirmed_mapping['price']}' as a TOTAL trade value, not a per-share price",
                            value=guessed_total,
                            help="Guessed from typical per-share price ranges — please confirm before importing.",
                        )
                    parsed, errors = ingestion.parse_transactions_v2(raw, confirmed_mapping, price_is_total=price_is_total)
                    if not errors.empty:
                        st.error("The file has validation errors.")
                        st.dataframe(errors, hide_index=True, width="stretch")
                    elif not parsed.empty:
                        with st.spinner("Resolving companies to tickers and looking up currencies…"):
                            parsed = ingestion.resolve_missing_tickers(parsed)
                            batch_tickers = sorted({t for t in parsed.ticker if t and str(t).upper() != "NAN"})
                            price_results = pricing.refresh_current(batch_tickers) if batch_tickers else {}
                            batch_currencies = calculations.ticker_currencies(db.current_prices())
                            # The default Exchange Rate needs actual FX data to look up — without
                            # this, fx_rates()/fx_history() are empty for any currency not already
                            # cached from a prior Performance-tab refresh, historical_rate() returns
                            # None, and "None or 1.0" was silently defaulting every non-base-currency
                            # row's rate to 1.0 (wrong), which is exactly what threw off Currency
                            # Gain and Total Return downstream.
                            currencies_needed = set(batch_currencies.values()) | {base_currency}
                            pricing.refresh_fx_current(currencies_needed)
                            pricing.refresh_fx_history(currencies_needed, parsed.date.min())
                            batch_converter = calculations.FXConverter(base_currency, db.fx_rates(), db.fx_history())
                            parsed["exchange_rate"] = [
                                batch_converter.historical_rate(batch_currencies.get(ticker), when) or 1.0
                                for ticker, when in zip(parsed.ticker, parsed.date)
                            ]
                            parsed["brokerage_currency"] = [batch_currencies.get(ticker, base_currency) for ticker in parsed.ticker]
                            parsed["Select"] = False
                        unresolved = int((parsed.ticker.isna() | parsed.ticker.isin(["", "NAN"])).sum())
                        if unresolved:
                            st.warning(f"{unresolved} row(s) need a ticker entered manually in the review grid below — no confident match was found.")
                        guessed = int(parsed.get("ticker_guessed", pd.Series(dtype=bool)).sum())
                        if guessed:
                            st.info(f"{guessed} row(s) had their ticker guessed from a company name — please confirm it's correct below.")
                        # A soft warning, not a block: Yahoo Finance can fail transiently (rate
                        # limiting, a momentary outage — see the CAD FX case) as easily as it can
                        # fail because the ticker is genuinely wrong, and we can't tell those apart
                        # from here. Blocking import on this would risk rejecting a real trade.
                        unverified_tickers = sorted(t for t, status in price_results.items() if status != "updated")
                        if unverified_tickers:
                            st.warning(f"Yahoo Finance couldn't find a current price for: {', '.join(unverified_tickers)}. Double-check these tickers are correct before importing — a typo or delisted symbol will otherwise sit in your portfolio with no price data.")
                        st.session_state.review_frame = parsed.drop(columns=["ticker_guessed"], errors="ignore").reset_index(drop=True)
                        st.rerun()

    review = st.session_state.get("review_frame")
    if review is not None and not review.empty:
        st.markdown("#### Review accepted trades")
        st.caption("Review the trades below to ensure all columns have been populated with the correct information.")

        # The counter + delete button sit ABOVE the editor visually, but their correct
        # state depends on checkbox clicks the editor only reports AFTER it runs — so
        # reserve the slot with st.empty() and fill it in below, once `edited` is known.
        # (Computing selected_count from the pre-edit `review` instead reads last run's
        # state, so a just-checked box wouldn't enable the button until a second click.)
        counter_slot = st.empty()

        edited = st.data_editor(
            review,
            key="review_editor",
            hide_index=True,
            width="stretch",
            column_order=["Select", "ticker", "company_name", "date", "transaction_type", "quantity", "price", "exchange_rate", "brokerage_fee", "brokerage_currency"],
            column_config={
                "Select": st.column_config.CheckboxColumn(""),
                "ticker": st.column_config.TextColumn("Instrument", help="The ticker's own suffix (e.g. .NS, .V, .HK) determines its market — no separate market field needed."),
                "company_name": st.column_config.TextColumn("Company", disabled=True),
                "date": st.column_config.DateColumn("Date", format="YYYY-MM-DD"),
                "transaction_type": st.column_config.SelectboxColumn("Type", options=["BUY", "SELL"]),
                "quantity": st.column_config.NumberColumn("Quantity", format="%.4f"),
                "price": st.column_config.NumberColumn("Price", format="%.4f"),
                "exchange_rate": st.column_config.NumberColumn("Exchange Rate", format="%.4f", help=f"Native currency -> {base_currency}, at the trade date. Defaulted from historical FX data; edit if needed."),
                "brokerage_fee": st.column_config.NumberColumn("Brokerage", format="%.2f"),
                "brokerage_currency": st.column_config.SelectboxColumn("Brokerage Currency", options=CURRENCY_OPTIONS),
            },
        )
        st.session_state.review_frame = edited

        selected_count = int(edited["Select"].sum())
        with counter_slot.container():
            counter_col, delete_col = st.columns([4, 1])
            counter_col.markdown(f"**{selected_count} / {len(edited)} trades selected**")
            with delete_col:
                if st.button("Delete selected", disabled=selected_count == 0, width="stretch", key="delete_selected"):
                    st.session_state.review_frame = edited.loc[~edited["Select"]].reset_index(drop=True)
                    st.rerun()

        row_errors = ingestion.validate_transaction_rows(edited)
        if not row_errors.empty:
            st.error("Fix these rows before importing:")
            st.dataframe(row_errors, hide_index=True, width="stretch")

        existing = db.transactions()
        mode = st.radio("Import mode", ["Append to existing data", "Replace all existing data"], horizontal=True)
        to_import = edited.drop(columns=["Select"])
        validation_frame = to_import if mode.startswith("Replace") else pd.concat([existing, to_import], ignore_index=True)
        sell_errors = ingestion.validate_no_oversells(validation_frame) if row_errors.empty else pd.DataFrame()
        if row_errors.empty and not sell_errors.empty:
            st.error("Import would create an unsupported short position.")
            st.dataframe(sell_errors, hide_index=True, width="stretch")

        # Lands on Performance so the freshly imported trades are immediately visible —
        # entering that tab also auto-refreshes prices (see performance_tab_entered below).
        st.button(
            "Confirm import", type="primary", disabled=not row_errors.empty or not sell_errors.empty,
            on_click=_confirm_import, args=(to_import, mode.startswith("Replace")),
        )

    snapshot_review = st.session_state.get("snapshot_review_frame")
    if snapshot_review is not None and not snapshot_review.empty:
        st.markdown("#### Review snapshot positions")
        st.caption("Review the positions below to ensure the ticker matches the correct security.")

        unresolved = int((snapshot_review.ticker.isna() | snapshot_review.ticker.isin(["", "NAN"])).sum())
        guessed = int(snapshot_review.get("ticker_guessed", pd.Series(dtype=bool)).sum())
        if unresolved:
            st.warning(f"{unresolved} row(s) still need a ticker entered manually below — no confident match was found from the company name.")
        if guessed:
            st.info(f"{guessed} row(s) had their ticker guessed from the company name — please confirm it's correct below.")

        edited_snapshot = st.data_editor(
            snapshot_review,
            key="snapshot_review_editor",
            hide_index=True,
            width="stretch",
            column_order=["ticker", "company_name", "quantity", "book_cost_per_share", "as_of_date", "as_of_estimated"],
            column_config={
                "ticker": st.column_config.TextColumn("Ticker", help="The ticker's own suffix (e.g. .NS, .V, .HK) determines its market."),
                "company_name": st.column_config.TextColumn("Company", disabled=True),
                "quantity": st.column_config.NumberColumn("Quantity", format="%.4f", disabled=True),
                "book_cost_per_share": st.column_config.NumberColumn("Cost / Share", format="%.4f", disabled=True),
                "as_of_date": st.column_config.DateColumn("As of", format="YYYY-MM-DD", disabled=True),
                "as_of_estimated": st.column_config.CheckboxColumn("Estimated date", disabled=True),
            },
        )
        st.session_state.snapshot_review_frame = edited_snapshot

        snapshot_row_errors = ingestion.validate_snapshot_rows(edited_snapshot)
        if not snapshot_row_errors.empty:
            st.error("Fix these rows before importing:")
            st.dataframe(snapshot_row_errors, hide_index=True, width="stretch")

        if st.button("Confirm snapshot import", type="primary", disabled=not snapshot_row_errors.empty):
            count = db.replace_holdings_snapshots(edited_snapshot.drop(columns=["ticker_guessed"], errors="ignore"))
            st.session_state.pop("snapshot_review_frame", None)
            st.session_state.pop("review_source_id", None)
            st.success(f"Imported {count} snapshot position(s). Refresh prices on the Performance tab when ready.")

GAIN_COLUMNS = ["Gain", "Income", "Total Return"]
TOTAL_ROW_STYLE = "font-weight: 700; background-color: rgba(140,140,140,0.18)"


GROUP_BY_OPTIONS = ["Market", "Currency", "Sector", "Industry", "Investment Type", "Country", "No grouping"]


def build_investments_table(holdings_frame: pd.DataFrame, group_by: str, base_currency: str, metadata: pd.DataFrame) -> dict:
    """Splits holdings into per-group sections (Market/Currency/Sector/Industry/Investment
    Type/Country) or one flat section — the group value becomes a section header instead
    of a column repeated on every row — each ending in its own "Total" row, plus one
    grand-total row for the whole portfolio. A hidden _row_kind column drives highlighting
    without becoming a visible column."""
    if holdings_frame.empty:
        return {"sections": [], "grand_total": None}
    frame = holdings_frame.copy()
    frame["Market"] = frame.Ticker.map(ingestion.market_for_ticker)
    meta = metadata.set_index("ticker") if not metadata.empty else pd.DataFrame(columns=["sector", "industry", "country", "quote_type"])
    frame["Sector"] = frame.Ticker.map(meta["sector"] if "sector" in meta else {}).fillna("Unknown")
    frame["Industry"] = frame.Ticker.map(meta["industry"] if "industry" in meta else {}).fillna("Unknown")
    frame["Country"] = frame.Ticker.map(meta["country"] if "country" in meta else {}).fillna("Unknown")
    frame["Investment Type"] = frame.Ticker.map(meta["quote_type"] if "quote_type" in meta else {}).fillna("Unknown")
    frame["_row_kind"] = "position"

    def _totalize(rows: pd.DataFrame, label: str) -> pd.DataFrame:
        # float("nan") rather than None: a bare None here stays a Python object through
        # the later pd.concat with the float-typed position rows, which upcasts the whole
        # column to object dtype and makes NumberColumn render the literal word "None"
        # instead of leaving the cell blank.
        total = {column: (rows[column].sum(min_count=1) if column in GAIN_COLUMNS + ["Current Value", "Quantity", "Cost Basis"] else float("nan")) for column in frame.columns}
        total["Ticker"], total["_row_kind"] = label, "total"
        return pd.DataFrame([total])

    if group_by != "No grouping":
        order = frame.groupby(group_by)["Current Value"].sum(min_count=1).fillna(0).sort_values(ascending=False).index
        sections = []
        for key in order:
            group = frame.loc[frame[group_by] == key].sort_values("Current Value", ascending=False, na_position="last")
            sections.append((key, pd.concat([group, _totalize(group, "Total")], ignore_index=True)))
    else:
        positions = frame.sort_values("Current Value", ascending=False, na_position="last").reset_index(drop=True)
        sections = [(None, positions)]

    grand_total = _totalize(frame, f"Grand Total ({base_currency})")
    return {"sections": sections, "grand_total": grand_total}


# Fixed per-column widths so a table with fewer visible columns (the standalone grand-total
# row, which blanks Ticker/Price rather than showing them) still lines up underneath a table
# that shows all of them — st.dataframe otherwise auto-sizes each table's columns independently
# from its own content, which drifts as soon as two tables don't share the same column set.
COLUMN_WIDTHS = {"Ticker": "medium", "Current Price": "small", "Quantity": "small", "Current Value": "medium", "Gain": "small", "Income": "small", "Total Return": "medium"}


def render_positions_table(
    table: pd.DataFrame, column_order: list[str], money_format: str, gain_format: str,
    blank_columns: list[str] | None = None, blank_headers: list[str] | None = None,
) -> None:
    """Renders one section's (or the grand-total's) positions as a styled dataframe —
    gains colored green/red, the total row bold with a highlighted background, and
    columns that don't apply to a total row (e.g. Price) left genuinely blank instead
    of showing a stray 'None'.

    `blank_columns`: for rows where _row_kind is "total", force this column's content
    blank — applied per-row (not the whole column) so a per-section Total row can blank
    its Price while the real position rows above it keep theirs. Belt-and-suspenders
    alongside _totalize's own NaN, since a NaN sitting in an otherwise object-dtyped,
    Styler-wrapped column has still been observed rendering as a literal "None".

    `blank_headers`: columns whose header label is also blanked — only appropriate when
    every row in this call is a total row (the standalone grand-total table), since a
    per-section table's header is shared with its real position rows above the total."""
    blank_columns = blank_columns or []
    blank_headers = blank_headers or []
    display_table = table.copy()
    total_mask = display_table["_row_kind"] == "total"
    for column in blank_columns:
        if column in display_table.columns:
            display_table.loc[total_mask, column] = float("nan") if pd.api.types.is_numeric_dtype(display_table[column]) else " "

    styled = display_table.style.map(
        lambda v: f"color: {charts.GOOD_COLOR}" if isinstance(v, (int, float)) and v > 0 else (f"color: {charts.CRITICAL_COLOR}" if isinstance(v, (int, float)) and v < 0 else ""),
        subset=[c for c in GAIN_COLUMNS if c in display_table.columns],
    ).apply(
        lambda row: [TOTAL_ROW_STYLE if row["_row_kind"] == "total" else "" for _ in row],
        axis=1,
    )
    header = lambda label, column: " " if column in blank_headers else label
    st.dataframe(
        styled,
        column_order=column_order,
        column_config={
            "Ticker": st.column_config.TextColumn(header("Ticker", "Ticker"), width=COLUMN_WIDTHS["Ticker"]),
            "Current Price": st.column_config.NumberColumn(header("Price", "Current Price"), format=money_format, width=COLUMN_WIDTHS["Current Price"]),
            "Quantity": st.column_config.NumberColumn(header("Quantity", "Quantity"), format="%.4f", width=COLUMN_WIDTHS["Quantity"]),
            "Current Value": st.column_config.NumberColumn(header("Value", "Current Value"), format=money_format, width=COLUMN_WIDTHS["Current Value"]),
            "Gain": st.column_config.NumberColumn(header("Gain", "Gain"), format=gain_format, width=COLUMN_WIDTHS["Gain"]),
            "Income": st.column_config.NumberColumn(header("Income", "Income"), format=gain_format, width=COLUMN_WIDTHS["Income"]),
            "Total Return": st.column_config.NumberColumn(header("Total Return", "Total Return"), format=gain_format, width=COLUMN_WIDTHS["Total Return"]),
        },
        hide_index=True,
        width="stretch",
    )


with performance_tab:
    transactions = db.transactions()
    if transactions.empty:
        st.info("Upload transactions to see your portfolio.")
    else:
        snapshots_for_tickers = db.holdings_snapshots()
        # A ticker that only exists as a snapshot holding (never bought via an imported
        # transaction) still needs its price/currency refreshed and needs to be selectable
        # for a manual override — both use this same list below.
        snapshot_tickers = snapshots_for_tickers.ticker.unique().tolist() if not snapshots_for_tickers.empty else []
        tickers = sorted(set(transactions.ticker.unique()) | set(snapshot_tickers))

        # Filter row renders BEFORE the refresh trigger below, so a changed date range
        # can join the manual button and the tab-entry transition as a refresh trigger.
        top_left, range_col, group_col, closed_col, graph_col = st.columns([1, 2, 2, 2, 2])
        with top_left:
            manual_refresh = st.button("Refresh prices", type="primary")
        with range_col:
            date_preset = st.segmented_control("Date range", options=charts.PERFORMANCE_RANGE_PRESETS, default="All") or "All"
        with group_col:
            group_by = st.selectbox("Group by", GROUP_BY_OPTIONS)
        with closed_col:
            include_closed = st.checkbox("Include closed positions", value=False)
        with graph_col:
            show_graph = st.checkbox("Show graph", value=True)

        previous_date_preset = st.session_state.get("last_date_preset")
        date_range_changed = previous_date_preset is not None and previous_date_preset != date_preset
        st.session_state["last_date_preset"] = date_preset
        refresh = manual_refresh or performance_tab_entered or date_range_changed

        import_message = st.session_state.pop("import_success_message", None)
        if import_message:
            st.success(import_message)

        if refresh:
            try:
                with st.spinner("Fetching current and missing historical prices…"):
                    current_result = pricing.refresh_current(tickers)
                    history_count, history_errors = pricing.refresh_history(transactions)
                    # Sector/industry/country/investment-type essentially never change, so
                    # this only pays the (heavier) metadata-fetch cost once per ticker ever,
                    # not on every refresh — unlike price, which is fetched for all tickers above.
                    existing_metadata = db.ticker_metadata()
                    known_metadata = set(existing_metadata.ticker) if not existing_metadata.empty else set()
                    new_tickers = [t for t in tickers if t not in known_metadata]
                    if new_tickers:
                        pricing.refresh_ticker_metadata(new_tickers)
                    currencies_needed = set(calculations.ticker_currencies(db.current_prices()).values()) | {base_currency}
                    fx_result = pricing.refresh_fx_current(currencies_needed)
                    earliest_date = transactions.date.min() if not transactions.empty else pd.Timestamp.today()
                    fx_history_count, fx_history_errors = pricing.refresh_fx_history(currencies_needed, earliest_date)
                failures = [f"{ticker}: {message}" for ticker, message in current_result.items() if message != "updated"]
                fx_failures = [f"{currency}: {message}" for currency, message in fx_result.items() if message != "updated"]
                if failures or history_errors or fx_failures or fx_history_errors:
                    st.warning("Some data could not be refreshed. Cached/manual values remain in use. " + " | ".join(failures + history_errors + fx_failures + fx_history_errors))
                else:
                    st.success(f"Updated live prices, stored {history_count} historical close(s), and refreshed {len(currencies_needed - {'USD'})} currency rate(s).")
            except Exception as error:
                st.warning(f"Price refresh failed and was skipped: {error}. Showing cached/manual values.")

        cached_prices = db.current_prices()
        converter = calculations.FXConverter(base_currency, db.fx_rates(), db.fx_history())

        holdings = calculations.holdings_v2(transactions, cached_prices, converter, include_closed=include_closed)
        earliest_date = transactions.date.min()
        range_start, range_end = charts.resolve_performance_date_range(date_preset, earliest_date)

        # "Include closed positions" controls which rows the table below shows — it
        # shouldn't also silently drop a fully-closed position's realized gain from the
        # portfolio-wide stat row, so the stats always look at the complete picture.
        stats_holdings = holdings if include_closed else calculations.holdings_v2(transactions, cached_prices, converter, include_closed=True)
        stats = calculations.summary_v2(stats_holdings)
        stat_cols = st.columns(4)
        cost_base_total = float(holdings["Cost Basis"].sum(min_count=1)) if not holdings.empty and "Cost Basis" in holdings else 0.0
        stat_cols[0].metric("Portfolio value", money(stats["value"]))
        stat_cols[1].metric("Gain", money(stats["gain"]), percent(stats["gain"] / cost_base_total if cost_base_total else None))
        stat_cols[2].metric("Income", money(stats["income"]), help="Not yet supported — needs a dividend transaction type")
        stat_cols[3].metric("Total return", money(stats["total_return"]), percent(stats["total_return"] / cost_base_total if cost_base_total else None))

        color_map = charts.ticker_color_map(holdings)

        # Investment growth sits ABOVE the investments table — Value-Line is the base/default
        # view (a straightforward "what's it worth over time"); the other 4 are opt-in.
        # Only the chart-type picker is right-aligned; the chart itself stays full width.
        if show_graph:
            growth_header_col, growth_type_col = st.columns([4, 1])
            with growth_header_col:
                st.markdown("#### Investment growth")
            with growth_type_col:
                chart_type = st.selectbox("Chart type", ["Value - Line", "Growth - Stacked", "Growth - Column", "Value - Stacked", "Treemap"], label_visibility="collapsed")
            if chart_type in ("Growth - Stacked", "Growth - Column"):
                st.caption("Since first purchase · Open positions only")
                growth = calculations.growth_by_period(transactions, db.price_history(), cached_prices, converter, start=range_start, end=range_end, periods=6)
                if growth.empty:
                    st.info("Refresh prices to build the growth chart.")
                else:
                    st.plotly_chart(charts.growth_figure(growth, currency_symbol(), stacked=chart_type.endswith("Stacked")), width="stretch")
            elif chart_type == "Value - Line":
                history = calculations.value_history(transactions, db.price_history(), cached_prices, converter)
                if history.empty:
                    st.info("Refresh prices to build the trading-day portfolio history.")
                else:
                    st.plotly_chart(charts.value_over_time_figure(history, currency_symbol(), (range_start, range_end)), width="stretch")
            elif chart_type == "Value - Stacked":
                by_ticker = calculations.value_history_by_ticker(transactions, db.price_history(), cached_prices, converter)
                if by_ticker.empty:
                    st.info("Refresh prices to build the trading-day portfolio history.")
                else:
                    by_market = by_ticker.rename(columns=ingestion.market_for_ticker).T.groupby(level=0).sum().T
                    st.plotly_chart(charts.value_stacked_figure(by_market.loc[range_start:range_end], currency_symbol()), width="stretch")
            else:
                treemap = charts.treemap_figure(holdings, color_map, currency_symbol())
                if treemap is None:
                    st.info("No priced positions to chart yet.")
                else:
                    st.plotly_chart(treemap, width="stretch")

        header_col, controls_col = st.columns([5, 2])
        with header_col:
            st.markdown("#### Your investments")
        with controls_col:
            # View toggle and Edit table sit right next to each other (tight gap) rather
            # than spread across their own wide columns, and Edit table is content-sized
            # (not stretched) so it reads as a small secondary control, not a headline one.
            view_col, edit_col = st.columns([2, 1], gap="small")
            with view_col:
                value_view = st.segmented_control("View", ["$", "%"], default="$", key="table_value_view", label_visibility="collapsed") or "$"
            with edit_col:
                with st.popover("Edit table"):
                    visible_optional = st.multiselect(
                        "Columns", ["Price", "Quantity", "Gain", "Income", "Total Return"],
                        default=["Price", "Quantity", "Gain", "Income", "Total Return"],
                    )
        investments = build_investments_table(holdings, group_by, base_currency, db.ticker_metadata())
        if not investments["sections"]:
            st.info("No positions match the current filters.")
        else:
            money_format = f"{currency_symbol()}%.2f"
            gain_format = "percent" if value_view == "%" else money_format
            column_order = ["Ticker", "Current Price", "Quantity", "Current Value", *GAIN_COLUMNS]
            column_order = [c for c in column_order if c == "Ticker" or c == "Current Value" or c.replace("Current ", "") in visible_optional or c in visible_optional]

            def _prep(section_table: pd.DataFrame) -> pd.DataFrame:
                prepped = section_table.copy()
                if value_view == "%":
                    for column in GAIN_COLUMNS:
                        prepped[column] = prepped[column] / prepped["Cost Basis"]
                return prepped

            for section_key, section_table in investments["sections"]:
                if section_key is not None:
                    st.markdown(f"**{section_key}**")
                render_positions_table(_prep(section_table), column_order, money_format, gain_format, blank_columns=["Current Price"])

            st.markdown("**Portfolio total**")
            render_positions_table(
                _prep(investments["grand_total"]), column_order, money_format, gain_format,
                blank_columns=["Ticker", "Current Price"], blank_headers=["Ticker", "Current Price"],
            )
            st.caption(f"Grouped by {group_by.lower()} · Percentage returns use the simple method · All amounts in {base_currency} unless otherwise specified.")

        with st.expander("Manual price override"):
            st.caption("Enter the override in the ticker's own native trading currency, not the base currency — it gets converted for display like any other fetched price.")
            override_ticker = st.selectbox("Ticker", tickers, key="override_ticker")
            existing_override = cached_prices.loc[cached_prices.ticker.eq(override_ticker), "manual_override"]
            default = float(existing_override.iloc[0]) if not existing_override.empty and pd.notna(existing_override.iloc[0]) else 0.0
            override = st.number_input("Override price (0 clears override)", min_value=0.0, value=default, step=0.01)
            if st.button("Save override"):
                db.set_manual_override(override_ticker, None if override == 0 else override)
                st.success("Override saved. Reload the tab to reflect it.")

RECOMMENDATION_LABELS = {"strong_buy": "Strong Buy", "buy": "Buy", "hold": "Hold", "sell": "Sell", "strong_sell": "Strong Sell"}
# Fundamentals fields paired with their own formatter: most of yfinance's ratio fields
# are plain multiples (P/E, current ratio) but ROE/margins/growth are fractions meant
# to read as percentages, and debtToEquity is already a percentage-scaled number rather
# than a 0-1 fraction — using one blanket ":.2%" format across all of them would silently
# misrepresent whichever fields don't match its assumption.
HEALTH_FIELDS = [
    ("Trailing P/E", "trailing_pe", lambda v: f"{v:.2f}"),
    ("Forward P/E", "forward_pe", lambda v: f"{v:.2f}"),
    ("Debt / Equity", "debt_to_equity", lambda v: f"{v:.1f}%"),
    ("Current Ratio", "current_ratio", lambda v: f"{v:.2f}"),
    ("Quick Ratio", "quick_ratio", lambda v: f"{v:.2f}"),
    ("Return on Equity", "return_on_equity", lambda v: f"{v:.2%}"),
    ("Profit Margin", "profit_margins", lambda v: f"{v:.2%}"),
    ("Revenue Growth", "revenue_growth", lambda v: f"{v:.2%}"),
    ("Earnings Growth", "earnings_growth", lambda v: f"{v:.2%}"),
]


@st.cache_data(ttl=900, show_spinner="Fetching analyst data…")
def _cached_analyst_snapshot(ticker: str) -> dict:
    return pricing.fetch_analyst_snapshot(ticker)


with analysis_tab:
    analysis_transactions = db.transactions()
    if analysis_transactions.empty:
        st.info("Upload transactions to see stock analysis.")
    else:
        analysis_tickers = sorted(analysis_transactions.ticker.unique())
        selected_ticker = st.selectbox("Ticker", analysis_tickers, key="analysis_ticker")
        snapshot = _cached_analyst_snapshot(selected_ticker)
        native_symbol = CURRENCY_SYMBOLS.get(snapshot["currency"], f"{snapshot['currency']} " if snapshot["currency"] else "")

        ratings_col, targets_col = st.columns(2)
        with ratings_col, st.container(border=True):
            st.markdown("#### Analyst ratings")
            if snapshot["ratings"]:
                ratings = snapshot["ratings"]
                total = ratings["buy"] + ratings["hold"] + ratings["sell"]
                st.caption(f"Based on {total} analyst rating(s) for {selected_ticker} in the most recent period.")
                consensus = RECOMMENDATION_LABELS.get((snapshot["recommendation_key"] or "").lower())
                st.plotly_chart(charts.analyst_ratings_donut(ratings["buy"], ratings["hold"], ratings["sell"], consensus), width="stretch")
            else:
                st.caption(f"No analyst coverage found for {selected_ticker}.")
                st.info("This ticker doesn't have analyst ratings on Yahoo Finance — common for small/micro-cap stocks.")

        with targets_col, st.container(border=True):
            st.markdown("#### 12-month forecast")
            if snapshot["target_high"] and snapshot["target_low"] and snapshot["target_mean"] and snapshot["current_price"]:
                analyst_count = snapshot["analyst_count"] or "multiple"
                st.caption(f"Based on {analyst_count} Wall Street analyst 12-month price target(s) for {selected_ticker}.")
                st.plotly_chart(
                    charts.price_target_bars(snapshot["target_high"], snapshot["target_mean"], snapshot["target_low"], snapshot["current_price"], native_symbol),
                    width="stretch",
                )
            else:
                st.caption(f"No price targets found for {selected_ticker}.")
                st.info("Analyst price targets aren't available for this ticker.")

        st.markdown("#### Financial health")
        available_health = [(label, snapshot[key], fmt) for label, key, fmt in HEALTH_FIELDS if snapshot[key] is not None]
        if not available_health:
            st.caption(f"No fundamentals data available for {selected_ticker}.")
        else:
            health_cols = st.columns(3)
            for index, (label, value, fmt) in enumerate(available_health):
                with health_cols[index % 3]:
                    st.metric(label, fmt(value))
        st.caption("Ratings, price targets, and fundamentals are sourced from Yahoo Finance and are for informational purposes only — not investment advice.")

with historical_tab:
    transactions = db.transactions()
    snapshots = db.holdings_snapshots()
    if transactions.empty and snapshots.empty:
        st.info("Upload transactions or a holdings snapshot to see results.")
    else:
        hist_prices = db.current_prices()
        hist_converter = calculations.FXConverter(base_currency, db.fx_rates(), db.fx_history())
        ledger_holdings = calculations.holdings(transactions, hist_prices, hist_converter)
        snapshot_holdings = calculations.snapshot_holdings(snapshots, hist_prices, hist_converter)
        metrics = calculations.summary(transactions, ledger_holdings, hist_prices, hist_converter)

        if ledger_holdings.empty:
            unrealized_total = 0.0
        else:
            raw_unrealized = ledger_holdings["Unrealized P&L"].sum(min_count=1)
            unrealized_total = 0.0 if pd.isna(raw_unrealized) else float(raw_unrealized)
        total_return_amount = metrics["realized"] + unrealized_total
        total_sold_count = int((transactions.transaction_type == "SELL").sum())

        with st.container(border=True):
            st.markdown("### Portfolio Summary")
            st.caption(f"All figures in {base_currency}.")
            top_row = st.columns(3)
            bottom_row = st.columns(3)
            with top_row[0], st.container(border=True):
                st.metric("Total Invested", money(metrics["investment"]))
            with top_row[1], st.container(border=True):
                st.metric("Total Sells", money(metrics["sales"]))
            with top_row[2], st.container(border=True):
                st.metric("Current Portfolio Value", money(metrics["value"]))
            with bottom_row[0], st.container(border=True):
                st.metric("Total Return", money(total_return_amount), help="Realized + unrealized gain/loss combined.")
            with bottom_row[1], st.container(border=True):
                st.metric("XIRR", percent(metrics["xirr"]))
            with bottom_row[2], st.container(border=True):
                st.metric("Total Sold (Count)", str(total_sold_count), help="Number of SELL transactions.")

        performers = ledger_holdings.dropna(subset=["Unrealized P&L %"]) if not ledger_holdings.empty else ledger_holdings
        best_text = worst_text = None
        if not performers.empty:
            best = performers.loc[performers["Unrealized P&L %"].idxmax()]
            worst = performers.loc[performers["Unrealized P&L %"].idxmin()]
            best_text = f"{best.Ticker} ({best['Unrealized P&L %']:.2%})"
            worst_text = f"{worst.Ticker} ({worst['Unrealized P&L %']:.2%})"
            a, b = st.columns(2)
            a.success(f"Best performer: {best_text}")
            b.warning(f"Worst performer: {worst_text}")

        st.download_button("Download PDF summary", summary_pdf(metrics, best_text, worst_text, base_currency), "portfolio_summary.pdf", "application/pdf")
        st.download_button("Download all data backup (ZIP)", data_backup(), "portfolio_backup.zip", "application/zip")
        if not snapshots.empty:
            snapshot_book_cost = calculations.snapshot_book_cost(snapshots, hist_prices, hist_converter)
            st.metric("Book cost of snapshot-only holdings", money(snapshot_book_cost), help="Excluded from lifetime investment, sales, realized P&L, and primary XIRR because no transaction history was imported.")
            snapshot_return = calculations.snapshot_xirr(snapshots, snapshot_holdings, hist_prices, hist_converter)
            dates = pd.to_datetime(snapshots.as_of_date).dt.date.unique()
            date_label = str(dates[0]) if len(dates) == 1 else "snapshot dates"
            st.metric(f"Return since {date_label}", percent(snapshot_return), help="Two-point XIRR: negative snapshot book cost on the statement date and positive current value today. It is not blended into lifetime XIRR.")
