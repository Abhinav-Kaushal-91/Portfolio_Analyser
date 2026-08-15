"""Shared Plotly theme and color system — every chart imports this instead of
hardcoding layout colors. See the dataviz skill for the palette this implements:
categorical ticker identity (fixed slot order), a reserved good/critical status
pair, and one chart-chrome token set."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio

# Categorical ticker-identity palette. Fixed order, never cycled, never reassigned
# by rank — slots 1-7 go to individually-shown tickers, slot 8 is reserved for the
# folded "Other" bucket rather than generating a 9th hue.
CATEGORICAL_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"]
TICKER_COLORS = CATEGORICAL_COLORS[:7]
OTHER_COLOR = CATEGORICAL_COLORS[7]
OTHER_LABEL = "Other"

# Gain/loss status — reserved meaning, never reused for ticker identity.
GOOD_COLOR = "#0ca30c"
CRITICAL_COLOR = "#d03b3b"
WARNING_COLOR = "#fab219"
DIVERGING_MIDPOINT = "#f0efec"

# Shared chart chrome.
CHART_SURFACE = "#fcfcfb"
GRIDLINE = "#e1e0d9"
BASELINE = "#c3c2b7"
MUTED_INK = "#898781"
PRIMARY_INK = "#0b0b0b"

CHART_TEMPLATE = go.layout.Template(
    layout=go.Layout(
        font={"family": "system-ui, -apple-system, 'Segoe UI', sans-serif", "color": PRIMARY_INK, "size": 13},
        paper_bgcolor=CHART_SURFACE,
        plot_bgcolor=CHART_SURFACE,
        colorway=TICKER_COLORS,
        xaxis={
            "gridcolor": GRIDLINE, "linecolor": BASELINE, "zerolinecolor": BASELINE,
            "tickfont": {"color": MUTED_INK}, "title": {"font": {"color": MUTED_INK}},
            "showspikes": True, "spikemode": "across", "spikethickness": 1,
            "spikecolor": BASELINE, "spikedash": "solid", "spikesnap": "cursor",
        },
        yaxis={
            "gridcolor": GRIDLINE, "linecolor": BASELINE, "zerolinecolor": BASELINE,
            "tickfont": {"color": MUTED_INK}, "title": {"font": {"color": MUTED_INK}},
        },
        legend={"font": {"color": PRIMARY_INK}, "bgcolor": "rgba(0,0,0,0)"},
        hoverlabel={"bgcolor": CHART_SURFACE, "font": {"color": PRIMARY_INK}, "bordercolor": BASELINE},
        hovermode="x unified",
        margin={"l": 8, "r": 8, "t": 36, "b": 8},
    )
)
pio.templates["portfolio_analyzer"] = CHART_TEMPLATE

RANGE_PRESETS = ["1M", "3M", "6M", "YTD", "1Y", "All"]
PERFORMANCE_RANGE_PRESETS = ["Today", "7D", "12M", "YTD", "FY", "All"]


def resolve_performance_date_range(preset: str, earliest: pd.Timestamp | None) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Turn a Performance-tab range preset into an explicit (start, end)."""
    end = pd.Timestamp.today().normalize()
    fallback_start = earliest if earliest is not None else end
    if preset == "Today":
        start = end
    elif preset == "7D":
        start = end - pd.Timedelta(days=7)
    elif preset == "12M":
        start = end - pd.DateOffset(months=12)
    elif preset == "YTD":
        start = pd.Timestamp(year=end.year, month=1, day=1)
    elif preset == "FY":
        start = pd.Timestamp(year=end.year, month=1, day=1)
    else:
        start = fallback_start
    return max(start, fallback_start), end


def resolve_date_range(preset: str) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """Turn a range preset into an explicit (start, end) the chart's x-axis can use."""
    if preset == "All":
        return None
    end = pd.Timestamp.today().normalize()
    if preset == "1M":
        start = end - pd.DateOffset(months=1)
    elif preset == "3M":
        start = end - pd.DateOffset(months=3)
    elif preset == "6M":
        start = end - pd.DateOffset(months=6)
    elif preset == "1Y":
        start = end - pd.DateOffset(years=1)
    elif preset == "YTD":
        start = pd.Timestamp(year=end.year, month=1, day=1)
    else:
        return None
    return start, end


def ticker_color_map(holdings_frame: pd.DataFrame) -> dict[str, str]:
    """Stable ticker -> color, ranked by descending position size over the FULL
    (unfiltered) holdings. Compute once from the full universe and reuse across every
    filtered view — a ticker keeps its color no matter what the ticker/performance
    filters currently hide, since the identity channel must never repaint on a filter
    change. Positions beyond the first 7 share the reserved "Other" color."""
    if holdings_frame.empty:
        return {}
    ranked = holdings_frame.assign(_rank_value=holdings_frame["Current Value"].fillna(0).abs()).sort_values(
        ["_rank_value", "Ticker"], ascending=[False, True]
    )
    mapping: dict[str, str] = {}
    for position, ticker in enumerate(ranked.Ticker.tolist()):
        mapping[ticker] = TICKER_COLORS[position] if position < len(TICKER_COLORS) else OTHER_COLOR
    return mapping


def fold_small_positions(holdings_frame: pd.DataFrame, color_map: dict[str, str]) -> pd.DataFrame:
    """Individual rows for tickers with a named color slot; everything else summed
    into one "Other" row, so a donut/heatmap never grows past 7 slices + Other
    regardless of how many tickers are actually in the (possibly filtered) frame."""
    if holdings_frame.empty:
        return holdings_frame
    frame = holdings_frame.copy()
    frame["_cost"] = frame["Average Cost"] * frame["Quantity"]
    is_named = frame.Ticker.map(color_map).isin(TICKER_COLORS)
    rows = frame.loc[is_named].to_dict("records")
    folded = frame.loc[~is_named]
    if not folded.empty:
        cost = folded["_cost"].sum()
        value = folded["Current Value"].sum(min_count=1)
        pnl = folded["Unrealized P&L"].sum(min_count=1)
        rows.append(
            {
                "Ticker": OTHER_LABEL,
                "Current Value": value,
                "Unrealized P&L": pnl,
                "Unrealized P&L %": (pnl / cost) if cost else None,
                "_cost": cost,
            }
        )
    return pd.DataFrame(rows)


def donut_figure(holdings_frame: pd.DataFrame, color_map: dict[str, str], currency_symbol: str) -> go.Figure:
    frame = holdings_frame.loc[holdings_frame["Current Value"].notna()]
    frame = fold_small_positions(frame, color_map)
    frame = frame.sort_values("Current Value", ascending=False)
    colors = [color_map.get(ticker, OTHER_COLOR) for ticker in frame.Ticker]
    figure = go.Figure(
        go.Pie(
            labels=frame.Ticker,
            values=frame["Current Value"],
            hole=0.55,
            marker={"colors": colors, "line": {"color": CHART_SURFACE, "width": 2}},
            textinfo="label+percent",
            textfont={"color": PRIMARY_INK},
            hovertemplate=f"<b>%{{label}}</b><br>{currency_symbol}%{{value:,.2f}} (%{{percent}})<extra></extra>",
        )
    )
    figure.update_layout(template="portfolio_analyzer", title="Allocation by ticker", height=360, showlegend=True)
    return figure


def heatmap_figure(holdings_frame: pd.DataFrame, color_map: dict[str, str]) -> go.Figure | None:
    """One cell per ticker (folded to 7 + Other), colored by unrealized P&L % on a
    green<->gray<->red diverging scale with equal steps either side of zero."""
    frame = holdings_frame.loc[holdings_frame["Unrealized P&L %"].notna()]
    frame = fold_small_positions(frame, color_map)
    frame = frame.loc[frame["Unrealized P&L %"].notna()].sort_values("Ticker").reset_index(drop=True)
    if frame.empty:
        return None
    tickers = frame.Ticker.tolist()
    values = frame["Unrealized P&L %"].tolist()
    max_abs = max(max(abs(v) for v in values), 1e-6)
    figure = go.Figure(
        go.Heatmap(
            x=tickers,
            y=["Unrealized P&L %"],
            z=[values],
            zmin=-max_abs,
            zmax=max_abs,
            colorscale=[[0.0, CRITICAL_COLOR], [0.5, DIVERGING_MIDPOINT], [1.0, GOOD_COLOR]],
            colorbar={"title": {"text": "P&L %"}, "tickformat": ".0%", "thickness": 14, "len": 0.8, "outlinewidth": 0},
            xgap=3,
            ygap=3,
            hovertemplate="<b>%{x}</b><br>Unrealized P&L: %{z:.2%}<extra></extra>",
        )
    )
    for ticker, value in zip(tickers, values):
        intensity = abs(value) / max_abs
        text_color = "#ffffff" if intensity > 0.35 else PRIMARY_INK
        figure.add_annotation(x=ticker, y="Unrealized P&L %", text=f"{value:+.1%}", showarrow=False, font={"color": text_color, "size": 12})
    figure.update_layout(
        template="portfolio_analyzer",
        title="Unrealized P&L % by ticker",
        height=180,
        yaxis={"visible": False},
        margin={"l": 8, "r": 8, "t": 40, "b": 8},
    )
    return figure


def value_over_time_figure(
    history_frame: pd.DataFrame, currency_symbol: str, date_range: tuple[pd.Timestamp, pd.Timestamp] | None = None
) -> go.Figure:
    """Portfolio value and net cash invested on ONE shared dollar y-axis (never dual-axis)."""
    figure = go.Figure()
    clean = history_frame.loc[history_frame.coverage].copy()
    figure.add_trace(
        go.Scatter(
            x=clean.date,
            y=clean.portfolio_value,
            mode="lines",
            name="Portfolio value",
            line={"width": 3, "color": TICKER_COLORS[0]},
            hovertemplate=f"Portfolio value: {currency_symbol}%{{y:,.2f}}<extra></extra>",
        )
    )
    figure.add_trace(
        go.Scatter(
            x=clean.date,
            y=clean.net_cash_invested,
            mode="lines",
            name="Net cash invested",
            line={"width": 2, "dash": "dash", "color": TICKER_COLORS[1]},
            hovertemplate=f"Net cash invested: {currency_symbol}%{{y:,.2f}}<extra></extra>",
        )
    )
    figure.update_layout(
        template="portfolio_analyzer", height=420, margin={"l": 8, "r": 8, "t": 36, "b": 56},
        legend={"orientation": "h", "y": -0.18, "yanchor": "top", "x": 0.5, "xanchor": "center"},
    )
    # "~s" gives SI-abbreviated ticks (0, 1k, 2k, -1k, ...) instead of long raw numbers.
    figure.update_yaxes(tickprefix=currency_symbol, tickformat="~s", separatethousands=True)
    if date_range is not None:
        figure.update_xaxes(range=list(date_range))
    return figure


# Capital/Income gain always wear the same identity colors across both growth-chart
# styles, so a reader doesn't have to re-learn the legend switching views.
GAIN_SERIES = [("Capital gain", "capital_gain", TICKER_COLORS[1]), ("Income", "income", TICKER_COLORS[4])]


def growth_figure(growth_frame: pd.DataFrame, currency_symbol: str, stacked: bool = True) -> go.Figure:
    """Investment growth: incremental Capital/Income gain per period, bars
    extending above or below zero by sign. Stacked (relative barmode) or grouped columns."""
    figure = go.Figure()
    for name, column, color in GAIN_SERIES:
        figure.add_trace(
            go.Bar(
                x=growth_frame.label, y=growth_frame[column], name=name, marker_color=color,
                hovertemplate=f"{name}: {currency_symbol}%{{y:,.2f}}<extra></extra>",
            )
        )
    figure.update_layout(
        template="portfolio_analyzer", height=420, barmode="relative" if stacked else "group",
        margin={"l": 8, "r": 8, "t": 36, "b": 56},
        legend={"orientation": "h", "y": -0.18, "yanchor": "top", "x": 0.5, "xanchor": "center"},
    )
    # "~s" gives SI-abbreviated ticks (0, 1k, 2k, -1k, ...) instead of long raw numbers.
    figure.update_yaxes(tickprefix=currency_symbol, tickformat="~s", separatethousands=True, zeroline=True, zerolinewidth=1, zerolinecolor=BASELINE)
    figure.update_xaxes(showspikes=False)
    return figure


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    """Plotly's color validator accepts rgba()/hex6/named colors but NOT the CSS4
    8-digit hex-with-alpha shorthand, so build the wash explicitly instead."""
    r, g, b = int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
    return f"rgba({r},{g},{b},{alpha})"


def value_stacked_figure(values_by_group: pd.DataFrame, currency_symbol: str) -> go.Figure:
    """Portfolio value over time, stacked by group (e.g. market) instead of one total line."""
    figure = go.Figure()
    for index, column in enumerate(values_by_group.columns):
        color = TICKER_COLORS[index % len(TICKER_COLORS)]
        figure.add_trace(
            go.Scatter(
                x=values_by_group.index, y=values_by_group[column], name=str(column),
                mode="lines", stackgroup="value", line={"width": 0.5, "color": color},
                fillcolor=_hex_to_rgba(color, 0.25),
                hovertemplate=f"{column}: {currency_symbol}%{{y:,.2f}}<extra></extra>",
            )
        )
    figure.update_layout(
        template="portfolio_analyzer", height=420, margin={"l": 8, "r": 8, "t": 36, "b": 56},
        legend={"orientation": "h", "y": -0.18, "yanchor": "top", "x": 0.5, "xanchor": "center"},
    )
    figure.update_yaxes(tickprefix=currency_symbol, tickformat="~s", separatethousands=True)
    return figure


def treemap_figure(holdings_frame: pd.DataFrame, color_map: dict[str, str], currency_symbol: str) -> go.Figure | None:
    """Allocation treemap: tile size = current value, tile color = ticker identity."""
    frame = holdings_frame.loc[holdings_frame["Current Value"].notna()]
    if frame.empty:
        return None
    colors = [color_map.get(ticker, OTHER_COLOR) for ticker in frame.Ticker]
    figure = go.Figure(
        go.Treemap(
            labels=frame.Ticker,
            values=frame["Current Value"],
            parents=[""] * len(frame),
            marker={"colors": colors, "line": {"color": CHART_SURFACE, "width": 2}},
            textinfo="label+text+percent root",
            text=[f"{currency_symbol}{value:,.2f}" for value in frame["Current Value"]],
            hovertemplate=f"<b>%{{label}}</b><br>{currency_symbol}%{{value:,.2f}} (%{{percentRoot}})<extra></extra>",
        )
    )
    figure.update_layout(template="portfolio_analyzer", height=420, margin={"l": 8, "r": 8, "t": 36, "b": 8})
    return figure


RATING_LABELS = {"buy": "Buy", "hold": "Hold", "sell": "Sell"}
RATING_COLORS = {"buy": GOOD_COLOR, "hold": WARNING_COLOR, "sell": CRITICAL_COLOR}


def analyst_ratings_donut(buy: int, hold: int, sell: int, consensus_label: str | None) -> go.Figure:
    """Buy/Hold/Sell analyst-rating breakdown. Buy/Sell reuse the app's existing
    good/critical status colors; Hold takes the same reference palette's warning
    step, since this is a state (good -> critical), not a series identity."""
    counts = {"buy": buy, "hold": hold, "sell": sell}
    figure = go.Figure(
        go.Pie(
            labels=[f"{RATING_LABELS[key]} · {count}" for key, count in counts.items()],
            values=list(counts.values()),
            hole=0.65,
            marker={"colors": [RATING_COLORS[key] for key in counts], "line": {"color": CHART_SURFACE, "width": 2}},
            textinfo="none",
            sort=False,
            direction="clockwise",
            hovertemplate="%{label}<extra></extra>",
        )
    )
    if consensus_label:
        # No explicit font color: st.plotly_chart's own theme layer adapts layout.font.color
        # (and everything that inherits it) to light/dark automatically, but this annotation
        # sits over the donut's transparent hole rather than a colored slice — a hardcoded
        # color here would opt it out of that and go unreadable in dark mode.
        figure.add_annotation(text=f"<b>{consensus_label}</b>", showarrow=False, font={"size": 20}, x=0.5, y=0.5)
    figure.update_layout(template="portfolio_analyzer", height=280, showlegend=True, margin={"l": 8, "r": 8, "t": 16, "b": 8})
    return figure


def price_target_bars(high: float, mean: float, low: float, current: float, currency_symbol: str) -> go.Figure:
    """Highest/Average/Lowest 12-month analyst price targets as horizontal bars
    (one series, so a single categorical hue — position/length carries the value,
    not color), against a dashed reference line at the current price."""
    rows = [("Highest", high), ("Average", mean), ("Lowest", low)]
    labels = [name for name, _ in rows]
    values = [value for _, value in rows]
    deltas = [(value / current - 1) if current else None for value in values]
    text = [f"{currency_symbol}{value:,.2f} ({delta:+.2%})" if delta is not None else f"{currency_symbol}{value:,.2f}" for value, delta in zip(values, deltas)]
    figure = go.Figure(
        go.Bar(
            x=values, y=labels, orientation="h", marker_color=TICKER_COLORS[0],
            text=text, textposition="inside", insidetextanchor="end", textfont={"color": "#ffffff"},
            hovertemplate="%{y}: " + currency_symbol + "%{x:,.2f}<extra></extra>",
        )
    )
    if current:
        figure.add_vline(x=current, line_dash="dot", line_color=BASELINE, line_width=1.5)
        figure.add_annotation(
            x=current, y=1, yref="paper", yanchor="bottom", showarrow=False,
            text=f"Current {currency_symbol}{current:,.2f}", font={"color": MUTED_INK, "size": 12},
        )
    figure.update_layout(
        template="portfolio_analyzer", height=280, showlegend=False,
        margin={"l": 8, "r": 8, "t": 36, "b": 8},
        yaxis={"autorange": "reversed"},
    )
    figure.update_xaxes(tickprefix=currency_symbol, separatethousands=True)
    return figure
