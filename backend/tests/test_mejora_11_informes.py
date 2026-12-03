"""Recomendación #11 — Informes y exportaciones programadas."""
import io
from datetime import datetime, timedelta
from types import SimpleNamespace as N

import pytest

from app.models_db import ActionLog, Clinic, Invoice, ReportRun, ReportSchedule, SupportTicket
from app.services import report_builder as rb
from app.services import reports as svc

NOW = datetime(2026, 12, 1, 13, 0)   # 10:00 en Chile (UTC-3 en verano)


# ── Períodos y programación (lógica pura) ───────────────────────────────────

def test_mes_anterior_en_hora_de_chile():
    start, end, label = rb.period_bounds("previous_month", NOW)
    assert (start, end) == (datetime(2026, 11, 1, 3, 0), datetime(2026, 12, 1, 3, 0))
    assert label == "Noviembre 2026"


def test_semana_anterior_es_de_lunes_a_domingo():
    start, end, _ = rb.period_bounds("previous_week", NOW)   # NOW es martes
    assert start == datetime(2026, 11, 23, 3, 0) and end == datetime(2026, 11, 30, 3, 0)


def test_periodo_invalido():
    with pytest.raises(ValueError):
        rb.period_bounds("ayer", NOW)


def test_proximo_envio_mensual():
    # Día 1 a las 08:00 de Chile = 11:00 UTC.
    assert rb.next_run("monthly", 0, 1, 8, datetime(2026, 11, 30, 12)) == datetime(2026, 12, 1, 11, 0)
    assert rb.next_run("monthly", 0, 1, 8, datetime(2026, 12, 1, 11, 0)) == datetime(2027, 1, 1, 11, 0)


def test_proximo_envio_semanal():
    # Martes → el lunes siguiente a las 08:00 de Chile.
    assert rb.next_run("weekly", 0, 1, 8, NOW) == datetime(2026, 12, 7, 11, 0)


def test_periodo_de_cada_frecuencia():
    assert rb.scheduled_period("weekly") == "previous_week"
    assert rb.scheduled_period("monthly") == "previous_month"


# ── Contenido del informe ───────────────────────────────────────────────────

def _clinics():
    return [
        N(clinic_id="c1", name="Uno", tier="smb", status="active", mrr=100, is_deleted=False, deleted_at=None, updated_at=NOW),
        N(clinic_id="c2", name="Dos", tier="enterprise", status="churned", mrr=50, is_deleted=False,
          deleted_at=datetime(2026, 11, 10), updated_at=NOW),
    ]


def test_seccion_financiera():
    start, end, _ = rb.period_bounds("previous_month", NOW)
    invoices = [N(status="paid", currency="USD", amount=100, issued_at=datetime(2026, 11, 5)),
                N(status="overdue", currency="USD", amount=30, issued_at=datetime(2026, 11, 6)),
                N(status="paid", currency="USD", amount=999, issued_at=datetime(2026, 10, 6))]
    section = rb.build_financial(_clinics(), invoices, [], start, end)
    kpis = dict(section["kpis"])
    assert kpis["MRR actual (USD)"] == 100.0           # la clínica dada de baja no suma
    assert kpis["ARR estimado (USD)"] == 1200.0
    assert kpis["Clínicas dadas de baja en el período"] == 1
    assert kpis["Monto facturado en el período"] == 130.0   # la factura de octubre queda fuera
    assert kpis["Facturas pagadas / pendientes / vencidas"] == "1 / 0 / 1"


def test_seccion_soporte_y_sla():
    start, end, _ = rb.period_bounds("previous_month", NOW)
    tickets = [
        N(ticket_id="t1", title="Error", clinic_id="c1", status="Open", category="Bug",
          reported_at=NOW - timedelta(hours=30), closed_at=None, responder_name="Ana"),
        N(ticket_id="t2", title="Cobro", clinic_id="c1", status="Closed", category="Billing",
          reported_at=datetime(2026, 11, 3), closed_at=datetime(2026, 11, 4), responder_name=None),
        N(ticket_id="t3", title="Lento", clinic_id="c1", status="Closed", category="Bug",
          reported_at=datetime(2026, 11, 3), closed_at=datetime(2026, 11, 6), responder_name="Ana"),
    ]
    section = rb.build_support(tickets, start, end, NOW, {"Bug": 24, "Billing": 48}, clinic_names={"c1": "Uno"})
    kpis = dict(section["kpis"])
    assert kpis["Tickets cerrados en el período"] == 2
    assert kpis["Cumplimiento de SLA (cerrados en el período)"] == "50.0 %"
    assert kpis["Tickets abiertos vencidos"] == 1
    assert section["tables"][1]["rows"][0][1] == "Uno"


def test_excel_y_pdf_se_generan():
    start, end, label = rb.period_bounds("previous_month", NOW)
    report = rb.build_report("combined", [rb.build_financial(_clinics(), [], [], start, end),
                                          rb.build_support([], start, end, NOW, {})], label, NOW)
    xlsx = rb.render_xlsx(report)
    pdf = rb.render_pdf(report)
    assert xlsx[:2] == b"PK" and pdf[:4] == b"%PDF"
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(xlsx))
    assert wb.sheetnames[0] == "Resumen" and len(wb.sheetnames) > 3
    assert rb.filename(report, "pdf") == "wellq-informe-combined-noviembre-2026.pdf"


def test_validaciones_de_programacion():
    assert svc.parse_recipients("a@x.cl; B@x.cl, a@x.cl") == ["a@x.cl", "b@x.cl"]
    with pytest.raises(svc.ReportValidationError):
        svc.parse_recipients("sin-arroba")
    with pytest.raises(svc.ReportValidationError):
        svc.normalize_formats(["docx"])
    with pytest.raises(svc.ReportValidationError):
        svc.validate_schedule({"name": "X", "report_type": "financial", "frequency": "monthly",
                               "formats": ["pdf"], "recipients": []})


# ── API ─────────────────────────────────────────────────────────────────────

class _FakeMailer:
    def __init__(self):
        self.sent = []

    async def send(self, recipients, subject, text, attachments):
        self.sent.append((recipients, subject, [a[0] for a in attachments]))


def _seed(fake_db):
    fake_db.data[Clinic] = [Clinic(clinic_id="c1", name="Uno", tier="smb", status="active", mrr=100)]
    fake_db.data[Invoice] = []
    fake_db.data[SupportTicket] = []


def test_rutas_registradas():
    from app.main import app
    paths = {getattr(r, "path", "") for r in app.routes}
    for p in ("/api/v1/reports/download", "/api/v1/reports/schedules", "/api/v1/reports/runs",
              "/api/v1/reports/schedules/{schedule_id}/send", "/api/v1/scheduler/tick"):
        assert p in paths, p


@pytest.mark.parametrize("fmt,magic,mime", [("pdf", b"%PDF", "application/pdf"),
                                            ("xlsx", b"PK", "spreadsheetml")])
def test_descargar_informe(client, fake_db, auth_header, fmt, magic, mime):
    _seed(fake_db)
    r = client.get(f"/api/v1/reports/download?report_type=combined&period=previous_month&format={fmt}",
                   headers=auth_header)
    assert r.status_code == 200, r.text
    assert r.content[: len(magic)] == magic
    assert mime in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"]
    assert any(isinstance(o, ReportRun) and o.trigger == "download" for o in fake_db.added)


def test_descarga_requiere_token(client):
    assert client.get("/api/v1/reports/download").status_code in (401, 403)


def test_programar_informe(client, fake_db, auth_header):
    r = client.post("/api/v1/reports/schedules", headers=auth_header, json={
        "name": "Cierre mensual", "report_type": "combined", "formats": ["xlsx", "pdf"],
        "frequency": "monthly", "day_of_month": 1, "hour_local": 8, "recipients": ["gerencia@x.cl"],
    })
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["next_run_at"] is not None and data["recipients"] == ["gerencia@x.cl"]
    assert any(isinstance(o, ReportSchedule) for o in fake_db.added)
    assert any(isinstance(o, ActionLog) and o.entity_type == "report_schedule" for o in fake_db.added)


def test_programar_sin_destinatarios_es_422(client, fake_db, auth_header):
    r = client.post("/api/v1/reports/schedules", headers=auth_header, json={
        "name": "X", "report_type": "financial", "formats": ["pdf"], "frequency": "weekly", "recipients": [],
    })
    assert r.status_code == 422


def test_enviar_ahora_adjunta_archivos(client, fake_db, auth_header, monkeypatch):
    _seed(fake_db)
    mailer = _FakeMailer()
    monkeypatch.setattr(svc, "mailer", mailer)
    monkeypatch.setattr(svc, "email_configured", lambda: True)
    fake_db.data[ReportSchedule] = [ReportSchedule(
        schedule_id="rsch-1", name="Mensual", report_type="combined", formats='["xlsx", "pdf"]',
        frequency="monthly", day_of_month=1, hour_local=8, recipients="a@x.cl", enabled=True,
    )]
    r = client.post("/api/v1/reports/schedules/rsch-1/send", headers=auth_header)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "sent"
    recipients, subject, files = mailer.sent[0]
    assert recipients == ["a@x.cl"]
    assert sorted(f.rsplit(".", 1)[1] for f in files) == ["pdf", "xlsx"]


def test_sin_smtp_queda_omitido(client, fake_db, auth_header, monkeypatch):
    _seed(fake_db)
    monkeypatch.setattr(svc, "email_configured", lambda: False)
    r = client.post("/api/v1/reports/send", headers=auth_header, json={
        "report_type": "financial", "period": "previous_month", "formats": ["pdf"], "recipients": ["a@x.cl"],
    })
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "skipped"


def test_tick_del_programador_envia_lo_pendiente(client, fake_db, monkeypatch):
    from app.config import settings
    _seed(fake_db)
    monkeypatch.setattr(settings, "scheduler_token", "token-de-prueba")
    monkeypatch.setattr(svc, "email_configured", lambda: False)
    due = ReportSchedule(schedule_id="rsch-2", name="Semanal", report_type="support", formats='["pdf"]',
                         frequency="weekly", weekday=0, hour_local=8, recipients="a@x.cl", enabled=True,
                         next_run_at=datetime.utcnow() - timedelta(minutes=1))
    fake_db.data[ReportSchedule] = [due]

    assert client.post("/api/v1/scheduler/tick", headers={"X-Scheduler-Token": "otro"}).status_code == 401
    r = client.post("/api/v1/scheduler/tick", headers={"X-Scheduler-Token": "token-de-prueba"})
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["report_runs"]) == 1
    assert due.next_run_at > datetime.utcnow()       # quedó reprogramado
    assert due.last_status == "skipped"


def test_tick_sin_token_configurado_es_503(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "scheduler_token", "")
    assert client.post("/api/v1/scheduler/tick", headers={"X-Scheduler-Token": "x"}).status_code == 503
