"""Recomendación #11 — Construcción de informes (sin base de datos).

Este módulo es puro: recibe filas ya cargadas (clínicas, facturas, cierres de
MRR, tickets) y devuelve el informe como estructura, Excel o PDF. Así se puede
probar sin red ni base de datos. La lectura de datos, el envío por correo y la
programación viven en ``app/services/reports.py``.

Estructura de un informe::

    {"title": str, "period_label": str, "generated_at": str,
     "sections": [{"title": str, "kpis": [[etiqueta, valor], ...],
                   "tables": [{"title": str, "columns": [...], "rows": [[...]]}]}]}
"""

from __future__ import annotations

import calendar
import io
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

REPORT_TYPES = ("financial", "support", "combined")
FORMATS = ("xlsx", "pdf")
FREQUENCIES = ("weekly", "monthly")
PERIODS = ("last_7_days", "last_30_days", "previous_week", "previous_month", "current_month")

TITLES = {
    "financial": "Informe financiero",
    "support": "Informe de soporte",
    "combined": "Informe financiero y de soporte",
}

MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
_MONTH_NAMES = {m: i + 1 for i, m in enumerate(MONTHS_ES)}
_MONTH_NAMES.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTH_NAMES.update({m.lower(): i for i, m in enumerate(calendar.month_name) if m})


# ── Fechas y períodos ───────────────────────────────────────────────────────

def _naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _to_utc_naive(local_dt: datetime) -> datetime:
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def _local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=tz)


def period_bounds(kind: str, now_utc: datetime, tz_name: str = "America/Santiago") -> tuple[datetime, datetime, str]:
    """Rango [inicio, fin) en UTC naive y una etiqueta legible en español.

    Los límites se calculan en la hora local (por defecto Chile) para que
    "mes anterior" signifique el mes calendario que ve el usuario.
    """
    if kind not in PERIODS:
        raise ValueError(f"Período no válido: {kind}")
    tz = ZoneInfo(tz_name)
    now_local = now_utc.replace(tzinfo=timezone.utc).astimezone(tz)
    today = now_local.date()

    if kind == "last_7_days":
        start_d, end_d = today - timedelta(days=7), today
    elif kind == "last_30_days":
        start_d, end_d = today - timedelta(days=30), today
    elif kind == "previous_week":
        monday = today - timedelta(days=today.weekday())
        start_d, end_d = monday - timedelta(days=7), monday
    elif kind == "previous_month":
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        start_d, end_d = last_prev.replace(day=1), first_this
    else:  # current_month
        start_d = today.replace(day=1)
        end_d = today + timedelta(days=1)

    start = _to_utc_naive(_local_midnight(start_d, tz))
    end = _to_utc_naive(_local_midnight(end_d, tz))
    if kind in ("previous_month", "current_month"):
        label = f"{MONTHS_ES[start_d.month - 1].capitalize()} {start_d.year}"
        if kind == "current_month":
            label += f" (al {today.strftime('%d-%m-%Y')})"
    else:
        label = f"{start_d.strftime('%d-%m-%Y')} al {(end_d - timedelta(days=1)).strftime('%d-%m-%Y')}"
    return start, end, label


def scheduled_period(frequency: str) -> str:
    """Período que cubre un envío programado."""
    return "previous_week" if frequency == "weekly" else "previous_month"


def next_run(frequency: str, weekday: int, day_of_month: int, hour_local: int,
             after_utc: datetime, tz_name: str = "America/Santiago") -> datetime:
    """Próximo envío estrictamente posterior a `after_utc`, en UTC naive."""
    if frequency not in FREQUENCIES:
        raise ValueError("Frecuencia no válida")
    tz = ZoneInfo(tz_name)
    after_local = after_utc.replace(tzinfo=timezone.utc).astimezone(tz)
    hour = max(0, min(23, int(hour_local)))

    if frequency == "weekly":
        wd = max(0, min(6, int(weekday)))
        day = after_local.date() + timedelta(days=(wd - after_local.weekday()) % 7)
        candidate = datetime(day.year, day.month, day.day, hour, tzinfo=tz)
        if candidate <= after_local:
            day += timedelta(days=7)
            candidate = datetime(day.year, day.month, day.day, hour, tzinfo=tz)
    else:
        dom = max(1, min(28, int(day_of_month)))
        year, month = after_local.year, after_local.month
        candidate = datetime(year, month, dom, hour, tzinfo=tz)
        if candidate <= after_local:
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
            candidate = datetime(year, month, dom, hour, tzinfo=tz)
    return _to_utc_naive(candidate)


def _in_period(value: Optional[datetime], start: datetime, end: datetime) -> bool:
    value = _naive_utc(value)
    return value is not None and start <= value < end


# ── Sección financiera ──────────────────────────────────────────────────────

def _money(value: float) -> float:
    return round(float(value or 0), 2)


def _month_index(value: Any) -> int:
    text = str(value or "").strip().lower()
    if text.isdigit():
        return int(text)
    return _MONTH_NAMES.get(text, _MONTH_NAMES.get(text[:3], 0))


def build_financial(clinics: Iterable[Any], invoices: Iterable[Any], snapshots: Iterable[Any],
                    start: datetime, end: datetime) -> dict:
    clinics = [c for c in clinics if not getattr(c, "is_deleted", False)]
    active = [c for c in clinics if getattr(c, "status", "active") != "churned"]
    churned_in_period = [
        c for c in clinics
        if getattr(c, "status", None) == "churned"
        and _in_period(getattr(c, "deleted_at", None) or getattr(c, "updated_at", None), start, end)
    ]
    mrr = sum(float(getattr(c, "mrr", 0) or 0) for c in active)
    period_invoices = [i for i in invoices if _in_period(getattr(i, "issued_at", None), start, end)]
    by_status: dict[tuple[str, str], list[float]] = defaultdict(list)
    for inv in period_invoices:
        by_status[(getattr(inv, "status", "—") or "—", getattr(inv, "currency", "USD") or "USD")].append(
            float(getattr(inv, "amount", 0) or 0)
        )
    status_count = Counter((getattr(i, "status", "") or "").lower() for i in period_invoices)

    tiers: dict[str, list[Any]] = defaultdict(list)
    for c in active:
        tiers[getattr(c, "tier", "—") or "—"].append(c)

    official = [s for s in snapshots if getattr(s, "clinic_id", None) is None]
    with_source = [s for s in official if getattr(s, "source", None)]
    history = sorted(with_source or official,
                     key=lambda s: (int(getattr(s, "period_year", 0) or 0), _month_index(getattr(s, "period_month", ""))))[-12:]

    top = sorted(active, key=lambda c: float(getattr(c, "mrr", 0) or 0), reverse=True)[:10]

    return {
        "title": "Finanzas",
        "kpis": [
            ["MRR actual (USD)", _money(mrr)],
            ["ARR estimado (USD)", _money(mrr * 12)],
            ["Clínicas activas", len(active)],
            ["Clínicas dadas de baja en el período", len(churned_in_period)],
            ["Facturas emitidas en el período", len(period_invoices)],
            ["Monto facturado en el período", _money(sum(sum(v) for v in by_status.values()))],
            ["Facturas pagadas / pendientes / vencidas",
             f"{status_count.get('paid', 0)} / {status_count.get('pending', 0)} / {status_count.get('overdue', 0)}"],
        ],
        "tables": [
            {
                "title": "Clínicas activas por plan",
                "columns": ["Plan", "Clínicas", "MRR (USD)"],
                "rows": [[tier, len(rows), _money(sum(float(getattr(c, "mrr", 0) or 0) for c in rows))]
                         for tier, rows in sorted(tiers.items())],
            },
            {
                "title": "Facturas del período por estado",
                "columns": ["Estado", "Moneda", "Cantidad", "Monto"],
                "rows": [[st, cur, len(vals), _money(sum(vals))] for (st, cur), vals in sorted(by_status.items())],
            },
            {
                "title": "Historial de MRR (últimos 12 meses)",
                "columns": ["Mes", "Año", "MRR total", "Nuevo", "Expansión", "Contracción", "Churn", "Crec. %"],
                "rows": [[getattr(s, "period_month", ""), getattr(s, "period_year", ""),
                          _money(getattr(s, "total_mrr", 0)), _money(getattr(s, "new_business", 0)),
                          _money(getattr(s, "expansion", 0)), _money(getattr(s, "contraction", 0)),
                          _money(getattr(s, "churn", 0)), _money(getattr(s, "monthly_growth_percentage", 0))]
                         for s in history],
            },
            {
                "title": "10 clínicas con mayor MRR",
                "columns": ["Clínica", "Plan", "Estado", "MRR (USD)"],
                "rows": [[getattr(c, "name", ""), getattr(c, "tier", ""), getattr(c, "status", ""),
                          _money(getattr(c, "mrr", 0))] for c in top],
            },
        ],
    }


# ── Sección de soporte ──────────────────────────────────────────────────────

def _is_closed(ticket: Any) -> bool:
    return (getattr(ticket, "status", "") or "").lower() == "closed"


def build_support(tickets: Iterable[Any], start: datetime, end: datetime, now: datetime,
                  sla_hours: dict[str, int], default_sla_hours: int = 72,
                  at_risk_ratio: float = 0.75, clinic_names: Optional[dict[str, str]] = None) -> dict:
    tickets = list(tickets)
    clinic_names = clinic_names or {}
    now = _naive_utc(now)

    def hours_for(cat: Optional[str]) -> int:
        return sla_hours.get((cat or "").strip(), default_sla_hours)

    created = [t for t in tickets if _in_period(getattr(t, "reported_at", None), start, end)]
    closed = [t for t in tickets if _is_closed(t) and _in_period(getattr(t, "closed_at", None), start, end)]
    open_now = [t for t in tickets if not _is_closed(t)]

    def met(t: Any) -> bool:
        took = (_naive_utc(t.closed_at) - _naive_utc(t.reported_at)).total_seconds() / 3600
        return took <= hours_for(getattr(t, "category", None))

    closed_with_dates = [t for t in closed if getattr(t, "reported_at", None) and getattr(t, "closed_at", None)]
    met_count = sum(1 for t in closed_with_dates if met(t))
    compliance = round(100.0 * met_count / len(closed_with_dates), 1) if closed_with_dates else None

    risky = []
    for t in open_now:
        reported = _naive_utc(getattr(t, "reported_at", None))
        if reported is None:
            continue
        hours = hours_for(getattr(t, "category", None))
        elapsed = max((now - reported).total_seconds() / 3600, 0.0)
        ratio = elapsed / hours if hours else 1.0
        if ratio >= at_risk_ratio:
            risky.append((ratio, t, elapsed, "Vencido" if ratio >= 1 else "En riesgo"))
    risky.sort(key=lambda r: r[0], reverse=True)

    categories = sorted({(getattr(t, "category", None) or "Sin categoría") for t in tickets})
    cat_rows = []
    for cat in categories:
        def same(t: Any) -> bool:
            return (getattr(t, "category", None) or "Sin categoría") == cat
        c_closed = [t for t in closed_with_dates if same(t)]
        c_met = sum(1 for t in c_closed if met(t))
        cat_rows.append([
            cat,
            sum(1 for t in created if same(t)),
            len(c_closed),
            sum(1 for t in open_now if same(t)),
            round(100.0 * c_met / len(c_closed), 1) if c_closed else "—",
        ])

    responders: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for t in open_now:
        responders[getattr(t, "responder_name", None) or "Sin asignar"][0] += 1
    for t in closed:
        responders[getattr(t, "responder_name", None) or "Sin asignar"][1] += 1

    return {
        "title": "Soporte",
        "kpis": [
            ["Tickets creados en el período", len(created)],
            ["Tickets cerrados en el período", len(closed)],
            ["Tickets abiertos ahora", len(open_now)],
            ["Cumplimiento de SLA (cerrados en el período)", f"{compliance} %" if compliance is not None else "Sin datos"],
            ["Tickets abiertos vencidos", sum(1 for r in risky if r[3] == "Vencido")],
        ],
        "tables": [
            {
                "title": "Tickets por categoría",
                "columns": ["Categoría", "Creados", "Cerrados", "Abiertos ahora", "SLA cumplido %"],
                "rows": cat_rows,
            },
            {
                "title": "Tickets abiertos vencidos o en riesgo",
                "columns": ["Ticket", "Clínica", "Categoría", "Horas abierto", "Estado"],
                "rows": [[getattr(t, "title", "") or getattr(t, "ticket_id", ""),
                          clinic_names.get(getattr(t, "clinic_id", ""), getattr(t, "clinic_id", "")),
                          getattr(t, "category", None) or "Sin categoría", round(elapsed, 1), state]
                         for _, t, elapsed, state in risky[:20]],
            },
            {
                "title": "Carga por responsable",
                "columns": ["Responsable", "Abiertos ahora", "Cerrados en el período"],
                "rows": [[name, v[0], v[1]] for name, v in sorted(responders.items())],
            },
        ],
    }


def build_report(report_type: str, sections: list[dict], period_label: str,
                 generated_at: Optional[datetime] = None) -> dict:
    if report_type not in REPORT_TYPES:
        raise ValueError("Tipo de informe no válido")
    generated_at = generated_at or datetime.utcnow()
    return {
        "type": report_type,
        "title": f"WellQ Admin — {TITLES[report_type]}",
        "period_label": period_label,
        "generated_at": generated_at.strftime("%d-%m-%Y %H:%M UTC"),
        "sections": sections,
    }


def filename(report: dict, ext: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", f"{report['type']}-{report['period_label']}".lower()).strip("-")
    return f"wellq-informe-{slug}.{ext}"


# ── Excel ───────────────────────────────────────────────────────────────────

def _sheet_title(text: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]\*\?/\\:]", "", text)[:28] or "Hoja"
    title, n = base, 2
    while title in used:
        title = f"{base[:25]} {n}"
        n += 1
    used.add(title)
    return title


def render_xlsx(report: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    bold = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="E5E7EB")
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"
    used = {"Resumen"}
    ws["A1"] = report["title"]
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Período: {report['period_label']}"
    ws["A3"] = f"Generado: {report['generated_at']}"
    row = 5
    for section in report["sections"]:
        ws.cell(row=row, column=1, value=section["title"]).font = Font(bold=True, size=12)
        row += 1
        for label, value in section["kpis"]:
            ws.cell(row=row, column=1, value=label)
            ws.cell(row=row, column=2, value=value).alignment = Alignment(horizontal="right")
            row += 1
        row += 1
    ws.column_dimensions["A"].width = 48
    ws.column_dimensions["B"].width = 22

    for section in report["sections"]:
        for table in section["tables"]:
            sheet = wb.create_sheet(_sheet_title(table["title"], used))
            sheet.cell(row=1, column=1, value=f"{section['title']} — {table['title']}").font = Font(bold=True, size=12)
            for col, name in enumerate(table["columns"], start=1):
                cell = sheet.cell(row=3, column=col, value=name)
                cell.font, cell.fill = bold, header_fill
            if not table["rows"]:
                sheet.cell(row=4, column=1, value="Sin datos en el período.")
            for r, values in enumerate(table["rows"], start=4):
                for col, value in enumerate(values, start=1):
                    sheet.cell(row=r, column=col, value=value)
            for col, name in enumerate(table["columns"], start=1):
                width = max([len(str(name))] + [len(str(v[col - 1])) for v in table["rows"] if len(v) >= col])
                sheet.column_dimensions[get_column_letter(col)].width = min(max(width + 2, 10), 60)
            sheet.freeze_panes = "A4"

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# ── PDF ─────────────────────────────────────────────────────────────────────

def render_pdf(report: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    cell_style = styles["BodyText"].clone("cell", fontSize=8, leading=10)
    h2 = styles["Heading2"].clone("h2k", keepWithNext=1)
    h4 = styles["Heading4"].clone("h4k", keepWithNext=1)
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm,
                            topMargin=1.6 * cm, bottomMargin=1.6 * cm, title=report["title"])
    width = A4[0] - doc.leftMargin - doc.rightMargin

    def esc(value: Any) -> str:
        return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    story: list[Any] = [
        Paragraph(esc(report["title"]), styles["Title"]),
        Paragraph(f"Período: {esc(report['period_label'])} · Generado: {esc(report['generated_at'])}", styles["Normal"]),
        Spacer(1, 0.4 * cm),
    ]
    grid = TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9CA3AF")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E5E7EB")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ])
    for section in report["sections"]:
        story.append(Paragraph(esc(section["title"]), h2))
        kpis = [[Paragraph(esc(k), cell_style), Paragraph(esc(v), cell_style)] for k, v in section["kpis"]]
        kpi_table = Table(kpis, colWidths=[width * 0.65, width * 0.35])
        kpi_table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9CA3AF")),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
        ]))
        story += [kpi_table, Spacer(1, 0.3 * cm)]
        for table in section["tables"]:
            story.append(Paragraph(esc(table["title"]), h4))
            if not table["rows"]:
                story += [Paragraph("Sin datos en el período.", styles["Normal"]), Spacer(1, 0.2 * cm)]
                continue
            data = [[Paragraph(esc(c), cell_style) for c in table["columns"]]]
            data += [[Paragraph(esc(v), cell_style) for v in row] for row in table["rows"]]
            ncols = len(table["columns"])
            t = Table(data, colWidths=[width / ncols] * ncols, repeatRows=1)
            t.setStyle(grid)
            story += [t, Spacer(1, 0.3 * cm)]

    def footer(canvas, doc_):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(A4[0] - doc.rightMargin, 1 * cm, f"Página {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
