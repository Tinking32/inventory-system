"""Share column definitions between the planning views and the workbook."""

from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


def sections(data):
    rows = data["items"]
    identity = ["sku", "name", "quantity"]
    return {
        "Replenishment": (
            identity
            + ["used", "daily_usage", "days_remaining", "reorder_point", "suggested_order"],
            rows,
        ),
        "Inventory": (identity + ["price", "low_stock_threshold"], rows),
        "Month to date": (identity + ["month_units"], rows),
        "Low stock": (
            identity + ["low_stock_threshold", "suggested_order"],
            [r for r in rows if r["quantity"] < r["low_stock_threshold"]],
        ),
        "ABC": (
            identity + ["abc", "abc_units", "price", "usage_value", "cumulative_pct"],
            sorted(rows, key=lambda r: (-r["usage_value"], r["product_id"])),
        ),
        "Stock age": (
            identity + ["activity", "idle_days", "last_issue", "never_issued"],
            sorted(rows, key=lambda r: -(r["idle_days"] or 0)),
        ),
        "Signals": (
            identity + ["yesterday", "baseline_days", "baseline_avg", "z_score", "anomaly"],
            sorted(rows, key=lambda r: r["anomaly"] in ("Normal", "Insufficient history")),
        ),
    }


def workbook(data):
    book = Workbook(write_only=True)

    def sheet(name, headers, records):
        page = book.create_sheet(name)
        page.freeze_panes = "B2"
        page.sheet_view.showGridLines = False
        page.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(records) + 1}"
        titles = []
        for i, key in enumerate(headers, 1):
            page.column_dimensions[get_column_letter(i)].width = (
                36
                if key in ("name", "sku", "value", "last_issue", "anomaly")
                else max(16, len(key) + 6)
            )
            cell = WriteOnlyCell(page, key.replace("_", " ").title() if key != "sku" else "SKU")
            cell.fill = PatternFill("solid", fgColor="153954")
            cell.font = Font(bold=True, color="FFFFFF")
            titles.append(cell)
        page.append(titles)
        for row in records:
            cells = []
            for key in headers:
                value = row[key]
                if isinstance(value, datetime):
                    value = value.isoformat(timespec="seconds")
                cell = WriteOnlyCell(page)
                if isinstance(value, str):
                    cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                    cell.data_type = "s"
                else:
                    cell.value = value
                    if key in ("price", "usage_value", "cumulative_pct"):
                        cell.number_format = "#,##0.00"
                cells.append(cell)
            page.append(cells)

    for name, (columns, rows) in sections(data).items():
        sheet(name, columns, rows)
    sheet(
        "Parameters",
        ["parameter", "value"],
        [dict(parameter=k, value=v) for k, v in data.items() if k != "items"]
        + [dict(parameter="Calendar zone", value="UTC+08:00")],
    )
    content = BytesIO()
    book.save(content)
    return content.getvalue()
