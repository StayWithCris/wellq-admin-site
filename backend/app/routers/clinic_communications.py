"""Mejora #19 (completada) — Comunicados multicanal a clínicas.

GET    /api/v1/communications/templates            Plantillas                 [platform.view]
POST   /api/v1/communications/templates            Crear plantilla            [platform.manage]
PUT    /api/v1/communications/templates/{id}       Editar plantilla           [platform.manage]
DELETE /api/v1/communications/templates/{id}       Eliminar plantilla         [platform.manage]
POST   /api/v1/communications/preview              Vista previa con variables [platform.view]
POST   /api/v1/communications/audience             Clínicas que recibirían    [platform.view]
POST   /api/v1/communications/campaigns            Enviar comunicado          [platform.manage]
GET    /api/v1/communications/campaigns            Comunicados enviados       [platform.view]
GET    /api/v1/communications/campaigns/{id}       Detalle y entregas         [platform.view]

La lógica vive en ``app/services/clinic_comms.py``.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.neon import get_db
from app.models_db import Clinic
from app.services import clinic_comms as svc
from app.services.sync_service import record_audit
from .auth import require_permission
from .dependencies import get_current_user

router = APIRouter(prefix="/api/v1/communications", tags=["Comunicados a clínicas"])

Channel = Literal["email", "in_app", "slack"]


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10000)
    channels: list[Channel] = Field(default_factory=lambda: ["email", "in_app"])


class AudienceIn(BaseModel):
    type: Literal["all", "tier", "status", "clinics"] = "all"
    values: list[str] = Field(default_factory=list, max_length=500)


class PreviewIn(BaseModel):
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=10000)
    clinic_id: Optional[str] = None


class CampaignIn(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10000)
    channels: list[Channel] = Field(min_length=1)
    audience: AudienceIn = Field(default_factory=AudienceIn)
    template_id: Optional[str] = None


def _email(user: Optional[dict]) -> str:
    return (user or {}).get("email") or "system"


def _user_id(user: Optional[dict]) -> Optional[str]:
    return (user or {}).get("user_id")


# ── Plantillas ──────────────────────────────────────────────────────────────

@router.get("/templates", dependencies=[Depends(require_permission("platform.view"))])
async def list_templates(db: AsyncSession = Depends(get_db)):
    return {"data": await svc.list_templates(db), "variables": list(svc.VARIABLES)}


@router.post("/templates", status_code=201, dependencies=[Depends(require_permission("platform.manage"))])
async def create_template(body: TemplateIn, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(get_current_user)):
    try:
        template = await svc.create_template(
            db, name=body.name, subject=body.subject, body=body.body,
            channels=body.channels, created_by=_email(user),
        )
    except svc.CommsValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await record_audit(db, action="CREATE", entity_type="notification_template",
                       entity_id=template.template_id, entity_name=template.name,
                       admin_user_id=_user_id(user), admin_email=_email(user),
                       changes={"after": {"name": template.name, "subject": template.subject}})
    return {"status": "success", "data": svc.serialize_template(template)}


@router.put("/templates/{template_id}", dependencies=[Depends(require_permission("platform.manage"))])
async def update_template(template_id: str, body: TemplateIn, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(get_current_user)):
    template = await svc.get_template(db, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Plantilla no encontrada")
    before = {"name": template.name, "subject": template.subject}
    try:
        await svc.update_template(db, template, name=body.name, subject=body.subject,
                                  body=body.body, channels=body.channels)
    except svc.CommsValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await record_audit(db, action="UPDATE", entity_type="notification_template",
                       entity_id=template_id, entity_name=template.name,
                       admin_user_id=_user_id(user), admin_email=_email(user),
                       changes={"before": before, "after": {"name": template.name, "subject": template.subject}})
    return {"status": "success", "data": svc.serialize_template(template)}


@router.delete("/templates/{template_id}", dependencies=[Depends(require_permission("platform.manage"))])
async def delete_template(template_id: str, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(get_current_user)):
    template = await svc.get_template(db, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Plantilla no encontrada")
    name = template.name
    await db.delete(template)
    await db.commit()
    await record_audit(db, action="HARD_DELETE", entity_type="notification_template",
                       entity_id=template_id, entity_name=name,
                       admin_user_id=_user_id(user), admin_email=_email(user))
    return {"status": "success"}


# ── Vista previa y audiencia ────────────────────────────────────────────────

@router.post("/preview", dependencies=[Depends(require_permission("platform.view"))])
async def preview(body: PreviewIn, db: AsyncSession = Depends(get_db)):
    clinics = (await db.execute(select(Clinic).where(Clinic.is_deleted.is_(False)))).scalars().all()
    clinic = next((c for c in clinics if c.clinic_id == body.clinic_id), None) if body.clinic_id else None
    clinic = clinic or (clinics[0] if clinics else None)
    sample = clinic or type("Muestra", (), {"name": "Clínica de ejemplo", "clinic_id": "demo",
                                             "contact_name": "Equipo de la clínica"})()
    rendered_body = svc.render(body.body, sample)
    return {"data": {
        "clinic_id": getattr(sample, "clinic_id", None),
        "clinic_name": getattr(sample, "name", None),
        "subject": svc.render(body.subject, sample),
        "body": rendered_body,
        "html": svc.to_html(rendered_body),
    }}


@router.post("/audience", dependencies=[Depends(require_permission("platform.view"))])
async def audience(body: AudienceIn, db: AsyncSession = Depends(get_db)):
    try:
        return {"data": await svc.audience_preview(db, body.model_dump())}
    except svc.CommsValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ── Comunicados ─────────────────────────────────────────────────────────────

@router.post("/campaigns", status_code=201, dependencies=[Depends(require_permission("platform.manage"))])
async def send_campaign(body: CampaignIn, db: AsyncSession = Depends(get_db),
                        user: dict = Depends(get_current_user)):
    try:
        campaign = await svc.send_campaign(
            db, subject=body.subject, body=body.body, channels=body.channels,
            audience=body.audience.model_dump(), template_id=body.template_id,
            created_by=_email(user),
        )
    except svc.CommsValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    data = svc.serialize_campaign(campaign)
    await record_audit(db, action="CREATE", entity_type="notification_campaign",
                       entity_id=campaign.campaign_id, entity_name=campaign.subject,
                       admin_user_id=_user_id(user), admin_email=_email(user),
                       changes={"after": {"channels": data["channels"], "audience": data["audience"],
                                          "total_clinics": data["total_clinics"], "status": data["status"]}})
    return {"status": "success", "data": data}


@router.get("/campaigns", dependencies=[Depends(require_permission("platform.view"))])
async def list_campaigns(limit: int = Query(20, ge=1, le=100), db: AsyncSession = Depends(get_db)):
    return {"data": await svc.list_campaigns(db, limit)}


@router.get("/campaigns/{campaign_id}", dependencies=[Depends(require_permission("platform.view"))])
async def get_campaign(campaign_id: str, db: AsyncSession = Depends(get_db)):
    data = await svc.get_campaign(db, campaign_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Comunicado no encontrado")
    return {"data": data}
