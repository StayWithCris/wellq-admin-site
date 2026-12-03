"""Mejora #19 (completada) — Comunicados multicanal a clínicas.

Complementa las notificaciones de incidentes (``incident_notifier``), que
avisan al equipo interno, con comunicados dirigidos a las clínicas cliente:

* **Plantillas reutilizables** (``notification_templates``) con variables
  ``{{clinica}}``, ``{{contacto}}`` y ``{{fecha}}``.
* **Canales**:
  - ``email``: un correo personalizado por clínica al ``contact_email`` (o,
    si falta, al ``billing_email``). Sin SMTP o sin correo queda ``skipped``.
  - ``in_app``: deja el aviso en la bandeja de la clínica (tabla
    ``notifications``, canal ``in_app``), que es la que lee la aplicación de
    la clínica. Se cuenta como entregado al quedar guardado.
  - ``slack``: un resumen del comunicado al canal interno del equipo.
* **Seguimiento de entrega**: una fila por clínica y canal en
  ``notifications`` (``campaign_id``) con estado ``sent``/``failed``/
  ``skipped`` y el motivo; los totales quedan en ``notification_campaigns``.

SMS y push no se implementan: requieren un proveedor pagado (Twilio,
Firebase) y el informe los marca como opcionales.
"""

from __future__ import annotations

import html
import json
import uuid
from datetime import datetime
from typing import Any, Iterable, Optional

import structlog
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models_db import Clinic, Notification, NotificationCampaign, NotificationTemplate
from app.services import incident_notifier

logger = structlog.get_logger(__name__)

CHANNELS = ("email", "in_app", "slack")
AUDIENCE_TYPES = ("all", "tier", "status", "clinics")
TIERS = ("trial", "smb", "enterprise")
STATUSES = ("active", "warning", "critical")
MAX_RECIPIENTS = 200
VARIABLES = ("clinica", "contacto", "fecha")


class CommsValidationError(ValueError):
    """Datos inválidos para una plantilla o un comunicado."""


# ── Utilidades ──────────────────────────────────────────────────────────────

def _json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def normalize_channels(channels: Iterable[str]) -> list[str]:
    selected = [c for c in dict.fromkeys(channels or []) if c in CHANNELS]
    if not selected:
        raise CommsValidationError("Elige al menos un canal: correo, in-app o Slack.")
    return selected


def render(text: str, clinic: Any, now: Optional[datetime] = None) -> str:
    """Reemplaza las variables de la plantilla con los datos de la clínica."""
    now = now or datetime.utcnow()
    values = {
        "clinica": getattr(clinic, "name", None) or getattr(clinic, "clinic_id", "") or "",
        "contacto": getattr(clinic, "contact_name", None) or "equipo",
        "fecha": now.strftime("%d-%m-%Y"),
    }
    out = text or ""
    for key, value in values.items():
        out = out.replace("{{" + key + "}}", str(value)).replace("{{ " + key + " }}", str(value))
    return out


def to_html(body: str) -> str:
    """Cuerpo en texto plano → HTML seguro (escapado y con saltos de línea)."""
    paragraphs = [html.escape(p).replace("\n", "<br>") for p in (body or "").split("\n\n")]
    inner = "".join(f"<p style=\"margin:0 0 12px\">{p}</p>" for p in paragraphs if p.strip())
    return (
        "<div style=\"font-family:Arial,sans-serif;font-size:14px;color:#111\">"
        f"{inner}<p style=\"color:#666;font-size:12px;margin-top:20px\">WellQ</p></div>"
    )


def clinic_email(clinic: Any) -> Optional[str]:
    for attr in ("contact_email", "billing_email"):
        value = (getattr(clinic, attr, None) or "").strip()
        if value and "@" in value:
            return value
    return None


# ── Plantillas ──────────────────────────────────────────────────────────────

def serialize_template(t: NotificationTemplate) -> dict:
    return {
        "id": t.template_id,
        "name": t.name,
        "subject": t.subject,
        "body": t.body,
        "channels": _json_list(t.channels),
        "created_by": t.created_by,
        "created_at": _iso(t.created_at),
        "updated_at": _iso(t.updated_at),
    }


def _validate_template(name: str, subject: str, body: str) -> None:
    if not (name or "").strip():
        raise CommsValidationError("La plantilla necesita un nombre.")
    if not (subject or "").strip():
        raise CommsValidationError("La plantilla necesita un asunto.")
    if not (body or "").strip():
        raise CommsValidationError("La plantilla necesita un mensaje.")


async def list_templates(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(select(NotificationTemplate).order_by(NotificationTemplate.name))).scalars().all()
    return [serialize_template(t) for t in sorted(rows, key=lambda t: (t.name or "").lower())]


async def get_template(db: AsyncSession, template_id: str) -> Optional[NotificationTemplate]:
    rows = (await db.execute(
        select(NotificationTemplate).where(NotificationTemplate.template_id == template_id)
    )).scalars().all()
    return next((t for t in rows if t.template_id == template_id), None)


async def create_template(db: AsyncSession, *, name: str, subject: str, body: str,
                          channels: Iterable[str], created_by: Optional[str]) -> NotificationTemplate:
    _validate_template(name, subject, body)
    now = datetime.utcnow()
    template = NotificationTemplate(
        template_id=f"tpl-{uuid.uuid4().hex[:10]}",
        name=name.strip()[:120],
        subject=subject.strip()[:200],
        body=body.strip(),
        channels=json.dumps(normalize_channels(channels)),
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    db.add(template)
    await db.commit()
    return template


async def update_template(db: AsyncSession, template: NotificationTemplate, *, name: str,
                          subject: str, body: str, channels: Iterable[str]) -> NotificationTemplate:
    _validate_template(name, subject, body)
    template.name = name.strip()[:120]
    template.subject = subject.strip()[:200]
    template.body = body.strip()
    template.channels = json.dumps(normalize_channels(channels))
    template.updated_at = datetime.utcnow()
    await db.commit()
    return template


# ── Audiencia ───────────────────────────────────────────────────────────────

def normalize_audience(audience: Optional[dict]) -> dict:
    audience = audience or {}
    kind = audience.get("type") or "all"
    if kind not in AUDIENCE_TYPES:
        raise CommsValidationError("Tipo de audiencia no válido.")
    values = [str(v) for v in (audience.get("values") or []) if str(v).strip()]
    allowed = {"tier": TIERS, "status": STATUSES}.get(kind)
    if allowed is not None:
        values = [v for v in values if v in allowed]
    if kind != "all" and not values:
        raise CommsValidationError("Elige al menos un valor para la audiencia.")
    return {"type": kind, "values": values if kind != "all" else []}


def matches_audience(clinic: Any, audience: dict) -> bool:
    if getattr(clinic, "is_deleted", False) or getattr(clinic, "status", None) == "churned":
        return False
    kind, values = audience["type"], set(audience["values"])
    if kind == "all":
        return True
    if kind == "tier":
        return getattr(clinic, "tier", None) in values
    if kind == "status":
        return getattr(clinic, "status", None) in values
    return getattr(clinic, "clinic_id", None) in values


async def resolve_audience(db: AsyncSession, audience: dict) -> list[Clinic]:
    rows = (await db.execute(select(Clinic).where(Clinic.is_deleted.is_(False)))).scalars().all()
    return sorted([c for c in rows if matches_audience(c, audience)], key=lambda c: (c.name or "").lower())


async def audience_preview(db: AsyncSession, audience: Optional[dict]) -> dict:
    normalized = normalize_audience(audience)
    clinics = await resolve_audience(db, normalized)
    with_email = sum(1 for c in clinics if clinic_email(c))
    return {
        "audience": normalized,
        "total": len(clinics),
        "with_email": with_email,
        "without_email": len(clinics) - with_email,
        "too_many": len(clinics) > MAX_RECIPIENTS,
        "max_recipients": MAX_RECIPIENTS,
        "sample": [{"clinic_id": c.clinic_id, "name": c.name, "email": clinic_email(c)} for c in clinics[:8]],
    }


# ── Envío de un comunicado ──────────────────────────────────────────────────

def _delivery(campaign: NotificationCampaign, clinic: Any, channel: str, subject: str,
              body: str, sent_by: Optional[str]) -> Notification:
    return Notification(
        notification_id=f"notif-{uuid.uuid4().hex[:12]}",
        title=subject[:255],
        message=body,
        channel=channel,
        status="pending",
        recipient_clinic_id=getattr(clinic, "clinic_id", ""),
        sent_by=sent_by or "system",
        sender_name="WellQ Admin",
        created_at=datetime.utcnow(),
        campaign_id=campaign.campaign_id,
    )


def _campaign_status(c: NotificationCampaign, channels: list[str]) -> str:
    delivered = c.email_sent + c.in_app_delivered + (1 if c.slack_status == "sent" else 0)
    problems = c.email_failed + (1 if c.slack_status == "failed" else 0)
    if delivered == 0:
        return "failed"
    if problems or c.email_skipped:
        return "partial"
    return "sent"


async def send_campaign(
    db: AsyncSession,
    *,
    subject: str,
    body: str,
    channels: Iterable[str],
    audience: Optional[dict],
    template_id: Optional[str] = None,
    created_by: Optional[str] = None,
) -> NotificationCampaign:
    """Envía un comunicado y registra la entrega por clínica y canal.

    Un fallo en un envío se registra y se sigue con el resto; nunca se
    interrumpe el comunicado completo por una clínica.
    """
    if not (subject or "").strip() or not (body or "").strip():
        raise CommsValidationError("El comunicado necesita asunto y mensaje.")
    selected = normalize_channels(channels)
    normalized = normalize_audience(audience)
    clinics = await resolve_audience(db, normalized)
    if not clinics:
        raise CommsValidationError("La audiencia elegida no tiene clínicas.")
    if len(clinics) > MAX_RECIPIENTS:
        raise CommsValidationError(
            f"La audiencia tiene {len(clinics)} clínicas; el máximo por comunicado es {MAX_RECIPIENTS}."
        )

    now = datetime.utcnow()
    campaign = NotificationCampaign(
        campaign_id=f"cmp-{uuid.uuid4().hex[:10]}",
        template_id=template_id,
        subject=subject.strip()[:200],
        body=body.strip(),
        channels=json.dumps(selected),
        audience=json.dumps(normalized, ensure_ascii=False),
        total_clinics=len(clinics),
        status="sending",
        created_by=created_by,
        created_at=now,
    )
    db.add(campaign)
    await db.commit()

    smtp_ready = incident_notifier.email_configured()
    for clinic in clinics:
        subject_c = render(campaign.subject, clinic, now)
        body_c = render(campaign.body, clinic, now)

        if "in_app" in selected:
            row = _delivery(campaign, clinic, "in_app", subject_c, body_c, created_by)
            row.status, row.sent_at, row.detail = "sent", datetime.utcnow(), "Guardado en la bandeja de la clínica."
            db.add(row)
            campaign.in_app_delivered += 1

        if "email" in selected:
            row = _delivery(campaign, clinic, "email", subject_c, body_c, created_by)
            address = clinic_email(clinic)
            row.recipient_email = address
            if not smtp_ready:
                row.status, row.detail = "skipped", "SMTP no configurado (SMTP_USER / SMTP_APP_PASSWORD)."
                campaign.email_skipped += 1
            elif not address:
                row.status, row.detail = "skipped", "La clínica no tiene correo de contacto ni de facturación."
                campaign.email_skipped += 1
            else:
                try:
                    await incident_notifier.transport.send_email([address], subject_c, body_c, to_html(body_c))
                    row.status, row.sent_at, row.detail = "sent", datetime.utcnow(), None
                    campaign.email_sent += 1
                except Exception as exc:  # noqa: BLE001 — se registra y se sigue
                    row.status, row.detail = "failed", f"Error SMTP: {exc}"[:500]
                    campaign.email_failed += 1
            db.add(row)

    if "slack" in selected:
        if not incident_notifier.slack_configured():
            campaign.slack_status = "skipped"
        else:
            text = (
                f"*Comunicado enviado:* {campaign.subject}\n"
                f"{len(clinics)} clínica(s) · correo enviado: {campaign.email_sent} · "
                f"in-app: {campaign.in_app_delivered} · por {created_by or 'system'}"
            )
            try:
                await incident_notifier.transport.send_slack(settings.slack_webhook_url.strip(), {"text": text})
                campaign.slack_status = "sent"
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudo publicar el comunicado en Slack", error=str(exc))
                campaign.slack_status = "failed"

    campaign.status = _campaign_status(campaign, selected)
    campaign.completed_at = datetime.utcnow()
    await db.commit()
    logger.info("Comunicado enviado", campaign_id=campaign.campaign_id, status=campaign.status,
                clinics=len(clinics))
    return campaign


# ── Consultas ───────────────────────────────────────────────────────────────

def serialize_campaign(c: NotificationCampaign) -> dict:
    try:
        audience = json.loads(c.audience or "{}")
    except (TypeError, ValueError):
        audience = {}
    return {
        "id": c.campaign_id,
        "template_id": c.template_id,
        "subject": c.subject,
        "body": c.body,
        "channels": _json_list(c.channels),
        "audience": audience,
        "total_clinics": c.total_clinics,
        "email": {"sent": c.email_sent, "failed": c.email_failed, "skipped": c.email_skipped},
        "in_app_delivered": c.in_app_delivered,
        "slack_status": c.slack_status,
        "status": c.status,
        "created_by": c.created_by,
        "created_at": _iso(c.created_at),
        "completed_at": _iso(c.completed_at),
    }


def serialize_delivery(n: Notification) -> dict:
    return {
        "id": n.notification_id,
        "clinic_id": n.recipient_clinic_id,
        "channel": n.channel,
        "status": n.status,
        "recipient_email": getattr(n, "recipient_email", None),
        "detail": getattr(n, "detail", None),
        "sent_at": _iso(n.sent_at),
    }


async def list_campaigns(db: AsyncSession, limit: int = 20) -> list[dict]:
    rows = (await db.execute(
        select(NotificationCampaign).order_by(desc(NotificationCampaign.created_at)).limit(limit)
    )).scalars().all()
    return [serialize_campaign(c) for c in rows]


async def get_campaign(db: AsyncSession, campaign_id: str) -> Optional[dict]:
    rows = (await db.execute(
        select(NotificationCampaign).where(NotificationCampaign.campaign_id == campaign_id)
    )).scalars().all()
    campaign = next((c for c in rows if c.campaign_id == campaign_id), None)
    if campaign is None:
        return None
    deliveries = (await db.execute(
        select(Notification).where(Notification.campaign_id == campaign_id)
    )).scalars().all()
    names = {
        c.clinic_id: c.name
        for c in (await db.execute(select(Clinic))).scalars().all()
    }
    data = serialize_campaign(campaign)
    data["deliveries"] = [
        {**serialize_delivery(d), "clinic_name": names.get(d.recipient_clinic_id)}
        for d in deliveries
        if getattr(d, "campaign_id", None) == campaign_id
    ]
    return data
