"""Small, self-contained PDF report generation."""
from __future__ import annotations

from io import BytesIO

from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas


def summary_pdf(summary: dict[str, float | None], best: str | None, worst: str | None, base_currency: str = "USD") -> bytes:
    buffer = BytesIO()
    page = canvas.Canvas(buffer, pagesize=letter)
    page.setTitle("Portfolio Analyzer Summary")
    page.setFont("Helvetica-Bold", 18)
    page.drawString(0.75 * inch, 10.2 * inch, "Portfolio Analyzer")
    page.setFont("Helvetica", 10)
    page.drawString(0.75 * inch, 9.9 * inch, f"Local portfolio summary — values in {base_currency}")
    items = [
        ("Lifetime investment", summary["investment"]),
        ("Total sales", summary["sales"]),
        ("Realized gain/loss", summary["realized"]),
        ("Current portfolio value", summary["value"]),
        ("XIRR", None if summary["xirr"] is None else summary["xirr"] * 100),
    ]
    y = 9.2
    page.setFont("Helvetica", 12)
    for label, amount in items:
        value = "Unavailable" if amount is None else (f"{amount:,.2f}%" if label == "XIRR" else f"{amount:,.2f} {base_currency}")
        page.drawString(0.85 * inch, y * inch, label)
        page.drawRightString(7.6 * inch, y * inch, value)
        y -= 0.42
    if best:
        page.drawString(0.85 * inch, y * inch, f"Best performer: {best}")
        y -= 0.32
    if worst:
        page.drawString(0.85 * inch, y * inch, f"Worst performer: {worst}")
    page.setFont("Helvetica-Oblique", 8)
    page.drawString(0.75 * inch, 0.6 * inch, "Prices are raw closing prices. Dividends and corporate actions are not included.")
    page.save()
    return buffer.getvalue()
