"""Recomendación #11 — Informes y exportaciones programadas.

* Genera el informe financiero, de soporte o combinado en **Excel y PDF**
  (``report_builder``) con los datos de Neon.
* **Programación** semanal o mensual (tabla ``report_schedules``) con hora
  local (``REPORTS_TIMEZONE``, por defecto America/Santiago) y destinatarios.
* **Envío por correo** con los archivos adjuntos, usando el SMTP del proyecto
  (``SMTP_*``). Sin SMTP el envío queda ``skipped`` y el informe se puede
  descargar igual desde el panel.
* **Historial** de cada informe generado en ``report_runs``.

El scheduler interno (APScheduler) revisa los informes pendientes cada 5
minutos. Con Cloud Run en escala a cero, ``POST /api/v1/scheduler/tick``
permite que Cloud Scheduler despierte el servicio a la hora de envío.
"""

from __future__ import annotations

import asyncio
import json
import smtplib
import uuid
from datetime import datetime
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Iterable, Optional

import structlog
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models_db import Clinic, Invoice, MrrSnapshot, ReportRun, ReportSchedule, SupportTicket
from app.services import report_builder as rb

logger = structlog.get_logger(__name__)

MAX_RECIPIENTS = 20
MAX_SCHEDULE_RUNS_PER_TICK = 5
MIME = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}


class ReportValidationError(ValueError):
    """Datos inválidos de un informe o de su programación."""


def _tz() -> str:
    return getattr(settings, "reports_timezone", "") or "America/Santiago"


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _json_list(value: Any) -> list:
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


# ── Validaciones ────────────────────────────────────────────────────────────

def parse_recipients(raw: Any) -> list[str]:
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").replace(";", ",").split(",")
    emails = [e.strip() for e in items if str(e).strip()]
    invalid = [e for e in emails if "@" not in e or " " in e or e.startswith("@") or e.endswith("@")]
    if invalid:
        raise ReportValidationError(f"Correo no válido: {invalid[0]}")
    unique = list(dict.fromkeys(e.lower() for e in emails))
    if len(unique) > MAX_RECIPIENTS:
        raise ReportValidationError(f"Máximo {MAX_RECIPIENTS} destinatarios por informe.")
    return unique


def normalize_formats(formats: Iterable[str]) -> list[str]:
    selected = [f for f in dict.fromkeys(formats or []) if f in rb.FORMATS]
    if not selected:
        raise ReportValidationError("Elige al menos un formato: Excel o PDF.")
    return selected


def validate_schedule(data: dict) -> dict:
    if data.get("report_type") not in rb.REPORT_TYPES:
        raise ReportValidationError("Tipo de informe no válido.")
    if data.get("frequency") not in rb.FREQUENCIES:
        raise ReportValidationError("La frecuencia debe ser semanal o mensual.")
    name = (data.get("name") or "").strip()
    if not name:
        raise ReportValidationError("El informe programado necesita un nombre.")
    recipients = parse_recipients(data.get("recipients"))
    if not recipients:
        raise ReportValidationError("Agrega al menos un destinatario.")
    weekday = int(data.get("weekday", 0) or 0)
    day = int(data.get("day_of_month", 1) or 1)
    hour = int(data.get("hour_local", 8) if data.get("hour_local") is not None else 8)
    if not 0 <= weekday <= 6:
        raise ReportValidationError("El día de la semana debe estar entre 0 (lunes) y 6 (domingo).")
    if not 1 <= day <= 28:
        raise ReportValidationError("El día del mes debe estar entre 1 y 28.")
    if not 0 <= hour <= 23:
        raise ReportValidationError("La hora debe estar entre 0 y 23.")
    return {
        "name": name[:120],
        "report_type": data["report_type"],
        "formats": normalize_formats(data.get("formats") or []),
        "frequency": data["frequency"],
        "weekday": weekday,
        "day_of_month": day,
        "hour_local": hour,
        "recipients": recipients,
        "enabled": bool(data.get("enabled", True)),
    }


# ── Datos e informe ─────────────────────────────────────────────────────────

async def _all(db: AsyncSession, model: Any) -> list:
    return list((await db.execute(select(model))).scalars().all())


async def generate(db: AsyncSession, report_type: str, period: str,
                   now: Optional[datetime] = None) -> tuple[dict, datetime, datetime]:
    """Lee los datos y arma el informe (estructura, inicio y fin del período)."""
    if report_type not in rb.REPORT_TYPES:
        raise ReportValidationError("Tipo de informe no válido.")
    if period not in rb.PERIODS:
        raise ReportValidationError("Período no válido.")
    now = now or datetime.utcnow()
    start, end, label = rb.period_bounds(period, now, _tz())
    clinics = await _all(db, Clinic)
    sections = []
    if report_type in ("financial", "combined"):
        sections.append(rb.build_financial(clinics, await _all(db, Invoice), await _all(db, MrrSnapshot), start, end))
    if report_type in ("support", "combined"):
        from app.routers.sla import AT_RISK_RATIO, DEFAULT_SLA_HOURS, SLA_HOURS
        names = {c.clinic_id: c.name for c in clinics}
        sections.append(rb.build_support(await _all(db, SupportTicket), start, end, now,
                                         SLA_HOURS, DEFAULT_SLA_HOURS, AT_RISK_RATIO, names))
    return rb.build_report(report_type, sections, label, now), start, end


def render(report: dict, fmt: str) -> bytes:
    return rb.render_xlsx(report) if fmt == "xlsx" else rb.render_pdf(report)


# ── Correo con adjuntos ─────────────────────────────────────────────────────

def email_configured() -> bool:
    return bool(settings.smtp_user and settings.smtp_app_password)


class _Mailer:
    """Envío real por SMTP. En pruebas se reemplaza por un doble sin red."""

    def _send_sync(self, recipients: list[str], subject: str, text: str,
                   attachments: list[tuple[str, bytes, str]]) -> None:
        msg = MIMEMultipart()
        msg["Subject"] = subject
        msg["From"] = f"{settings.smtp_from_name} <{settings.smtp_from_email or settings.smtp_user}>"
        msg["To"] = ", ".join(recipients)
        msg.attach(MIMEText(text, "plain", "utf-8"))
        for name, content, mime in attachments:
            part = MIMEApplication(content, _subtype=mime.split("/")[-1])
            part.add_header("Content-Disposition", "attachment", filename=name)
            msg.attach(part)
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            server.starttls()
            server.login(settings.smtp_user, settings.smtp_app_password)
            server.send_message(msg)

    async def send(self, recipients: list[str], subject: str, text: str,
                   attachments: list[tuple[str, bytes, str]]) -> None:
        await asyncio.to_thread(self._send_sync, recipients, subject, text, attachments)


mailer = _Mailer()


async def deliver(db: AsyncSession, *, report_type: str, formats: list[str], period: str,
                  recipients: list[str], trigger: str, created_by: Optional[str],
                  schedule_id: Optional[str] = None, now: Optional[datetime] = None) -> ReportRun:
    """Genera el informe, lo envía por correo y deja el registro en `report_runs`."""
    report, start, end = await generate(db, report_type, period, now)
    run = ReportRun(
        run_id=f"rep-{uuid.uuid4().hex[:10]}",
        schedule_id=schedule_id,
        trigger=trigger,
        report_type=report_type,
        formats=json.dumps(formats),
        period_start=start,
        period_end=end,
        recipients=", ".join(recipients),
        created_by=created_by,
        created_at=datetime.utcnow(),
    )
    if not email_configured():
        run.status, run.detail = "skipped", "SMTP no configurado (SMTP_USER / SMTP_APP_PASSWORD)."
    elif not recipients:
        run.status, run.detail = "skipped", "Sin destinatarios."
    else:
        try:
            attachments = [(rb.filename(report, fmt), render(report, fmt), MIME[fmt]) for fmt in formats]
            text = (
                f"Hola,\n\nAdjuntamos el {rb.TITLES[report_type].lower()} de WellQ Admin "
                f"correspondiente a {report['period_label']}.\n\n"
                "Este correo se generó automáticamente desde el panel de administración."
            )
            await mailer.send(recipients, f"{report['title']} · {report['period_label']}", text, attachments)
            run.status, run.detail = "sent", f"Enviado a {len(recipients)} destinatario(s)."
        except Exception as exc:  # noqa: BLE001 — se registra y se sigue
            logger.warning("No se pudo enviar el informe", error=str(exc))
            run.status, run.detail = "failed", f"Error al enviar: {exc}"[:500]
    db.add(run)
    await db.commit()
    return run


async def record_download(db: AsyncSession, *, report_type: str, fmt: str, start: datetime,
                          end: datetime, created_by: Optional[str]) -> None:
    db.add(ReportRun(
        run_id=f"rep-{uuid.uuid4().hex[:10]}", trigger="download", report_type=report_type,
        formats=json.dumps([fmt]), period_start=start, period_end=end, status="generated",
        created_by=created_by, created_at=datetime.utcnow(),
    ))
    await db.commit()


# ── Programación ────────────────────────────────────────────────────────────

def serialize_schedule(s: ReportSchedule) -> dict:
    return {
        "id": s.schedule_id,
        "name": s.name,
        "report_type": s.report_type,
        "formats": _json_list(s.formats),
        "frequency": s.frequency,
        "weekday": s.weekday,
        "day_of_month": s.day_of_month,
        "hour_local": s.hour_local,
        "timezone": _tz(),
        "recipients": [r for r in (s.recipients or "").split(",") if r],
        "enabled": s.enabled,
        "next_run_at": _iso(s.next_run_at),
        "last_run_at": _iso(s.last_run_at),
        "last_status": s.last_status,
        "created_by": s.created_by,
    }


def serialize_run(r: ReportRun) -> dict:
    return {
        "id": r.run_id,
        "schedule_id": r.schedule_id,
        "trigger": r.trigger,
        "report_type": r.report_type,
        "formats": _json_list(r.formats),
        "period_start": _iso(r.period_start),
        "period_end": _iso(r.period_end),
        "status": r.status,
        "recipients": r.recipients,
        "detail": r.detail,
        "created_by": r.created_by,
        "created_at": _iso(r.created_at),
    }


def _apply(schedule: ReportSchedule, data: dict, now: datetime) -> None:
    schedule.name = data["name"]
    schedule.report_type = data["report_type"]
    schedule.formats = json.dumps(data["formats"])
    schedule.frequency = data["frequency"]
    schedule.weekday = data["weekday"]
    schedule.day_of_month = data["day_of_month"]
    schedule.hour_local = data["hour_local"]
    schedule.recipients = ",".join(data["recipients"])
    schedule.enabled = data["enabled"]
    schedule.updated_at = now
    schedule.next_run_at = (
        rb.next_run(data["frequency"], data["weekday"], data["day_of_month"], data["hour_local"], now, _tz())
        if data["enabled"] else None
    )


async def list_schedules(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(select(ReportSchedule).order_by(ReportSchedule.name))).scalars().all()
    return [serialize_schedule(s) for s in sorted(rows, key=lambda s: (s.name or "").lower())]


async def get_schedule(db: AsyncSession, schedule_id: str) -> Optional[ReportSchedule]:
    rows = (await db.execute(
        select(ReportSchedule).where(ReportSchedule.schedule_id == schedule_id)
    )).scalars().all()
    return next((s for s in rows if s.schedule_id == schedule_id), None)


async def create_schedule(db: AsyncSession, payload: dict, created_by: Optional[str]) -> ReportSchedule:
    data = validate_schedule(payload)
    now = datetime.utcnow()
    schedule = ReportSchedule(schedule_id=f"rsch-{uuid.uuid4().hex[:10]}", created_by=created_by, created_at=now)
    _apply(schedule, data, now)
    db.add(schedule)
    await db.commit()
    return schedule


async def update_schedule(db: AsyncSession, schedule: ReportSchedule, payload: dict) -> ReportSchedule:
    _apply(schedule, validate_schedule(payload), datetime.utcnow())
    await db.commit()
    return schedule


async def list_runs(db: AsyncSession, limit: int = 20) -> list[dict]:
    rows = (await db.execute(select(ReportRun).order_by(desc(ReportRun.created_at)).limit(limit))).scalars().all()
    return [serialize_run(r) for r in rows]


async def run_schedule(db: AsyncSession, schedule: ReportSchedule, *, trigger: str,
                       created_by: Optional[str], now: Optional[datetime] = None) -> ReportRun:
    now = now or datetime.utcnow()
    run = await deliver(
        db,
        report_type=schedule.report_type,
        formats=_json_list(schedule.formats) or ["pdf"],
        period=rb.scheduled_period(schedule.frequency),
        recipients=[r for r in (schedule.recipients or "").split(",") if r],
        trigger=trigger,
        created_by=created_by,
        schedule_id=schedule.schedule_id,
        now=now,
    )
    schedule.last_run_at = now
    schedule.last_status = run.status
    if trigger == "scheduled":
        schedule.next_run_at = rb.next_run(schedule.frequency, schedule.weekday, schedule.day_of_month,
                                           schedule.hour_local, now, _tz())
    await db.commit()
    return run


async def run_due_schedules(db: AsyncSession, now: Optional[datetime] = None) -> list[ReportRun]:
    """Envía los informes programados cuya hora ya llegó (los llama el scheduler)."""
    now = now or datetime.utcnow()
    rows = (await db.execute(select(ReportSchedule).where(ReportSchedule.enabled.is_(True)))).scalars().all()
    due = sorted(
        [s for s in rows if s.enabled and s.next_run_at is not None and s.next_run_at <= now],
        key=lambda s: s.next_run_at,
    )
    runs = []
    for schedule in due[:MAX_SCHEDULE_RUNS_PER_TICK]:
        # Se mueve la próxima ejecución ANTES de enviar: si dos procesos
        # revisan a la vez, el segundo ya no lo ve pendiente.
        schedule.next_run_at = rb.next_run(schedule.frequency, schedule.weekday, schedule.day_of_month,
                                           schedule.hour_local, now, _tz())
        await db.commit()
        try:
            runs.append(await run_schedule(db, schedule, trigger="scheduled", created_by="scheduler", now=now))
        except Exception as exc:  # noqa: BLE001 — un informe no debe frenar los demás
            logger.warning("Falló un informe programado", schedule_id=schedule.schedule_id, error=str(exc))
    return runs
