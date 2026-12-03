"""Recomendación #11 — Informes y exportaciones programadas.

GET    /api/v1/reports/download                 Descargar Excel o PDF ahora     [billing.view / tickets.view]
POST   /api/v1/reports/send                     Enviar por correo ahora          [billing.edit]
GET    /api/v1/reports/schedules                Informes programados            [billing.view o tickets.view]
POST   /api/v1/reports/schedules                Programar un informe            [billing.edit]
PUT    /api/v1/reports/schedules/{id}           Editar / pausar                 [billing.edit]
DELETE /api/v1/reports/schedules/{id}           Eliminar                        [billing.edit]
POST   /api/v1/reports/schedules/{id}/send      Enviar ese informe ahora        [billing.edit]
GET    /api/v1/reports/runs                     Historial de informes           [billing.view o tickets.view]

El informe financiero (y el combinado) exige ``billing.view``; el de soporte
(y el combinado) exige ``tickets.view``.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.neon import get_db
from app.services import report_builder as rb
from app.services import reports as svc
from app.services.sync_service import record_audit
from .auth import require_permission
from .dependencies import get_current_user

router = APIRouter(prefix="/api/v1/reports", tags=["Informes programados"])

ReportType = Literal["financial", "support", "combined"]
Period = Literal["last_7_days", "last_30_days", "previous_week", "previous_month", "current_month"]
Format = Literal["xlsx", "pdf"]


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    report_type: ReportType = "combined"
    formats: list[Format] = Field(default_factory=lambda: ["xlsx", "pdf"], min_length=1)
    frequency: Literal["weekly", "monthly"] = "monthly"
    weekday: int = Field(default=0, ge=0, le=6)
    day_of_month: int = Field(default=1, ge=1, le=28)
    hour_local: int = Field(default=8, ge=0, le=23)
    recipients: list[str] = Field(default_factory=list, max_length=svc.MAX_RECIPIENTS)
    enabled: bool = True


class SendIn(BaseModel):
    report_type: ReportType = "combined"
    period: Period = "previous_month"
    formats: list[Format] = Field(default_factory=lambda: ["xlsx", "pdf"], min_length=1)
    recipients: list[str] = Field(min_length=1, max_length=svc.MAX_RECIPIENTS)


def _email(user: Optional[dict]) -> str:
    return (user or {}).get("email") or "system"


def _user_id(user: Optional[dict]) -> Optional[str]:
    return (user or {}).get("user_id")


def _has(user: dict, permission: str) -> bool:
    perms = user.get("permissions") or []
    if user.get("role") == "super_admin" and not perms:
        return True   # mismo criterio que require_permission (super_admin sin RBAC cargado)
    return permission in perms


def _check_type(user: dict, report_type: str) -> None:
    needed = []
    if report_type in ("financial", "combined"):
        needed.append("billing.view")
    if report_type in ("support", "combined"):
        needed.append("tickets.view")
    missing = [p for p in needed if not _has(user, p)]
    if missing:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail=f"Acceso denegado: se requiere el permiso '{missing[0]}'")


def _check_any_view(user: dict) -> None:
    if not (_has(user, "billing.view") or _has(user, "tickets.view")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Acceso denegado: se requiere 'billing.view' o 'tickets.view'")


# ── Descarga y envío inmediato ──────────────────────────────────────────────

@router.get("/download", summary="Descargar el informe en Excel o PDF")
async def download_report(
    report_type: ReportType = Query("combined"),
    period: Period = Query("previous_month"),
    format: Format = Query("pdf"),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    _check_type(user, report_type)
    report, start, end = await svc.generate(db, report_type, period)
    content = svc.render(report, format)
    await svc.record_download(db, report_type=report_type, fmt=format, start=start, end=end,
                              created_by=_email(user))
    return Response(
        content=content,
        media_type=svc.MIME[format],
        headers={"Content-Disposition": f'attachment; filename="{rb.filename(report, format)}"'},
    )


@router.post("/send", summary="Enviar un informe por correo ahora",
             dependencies=[Depends(require_permission("billing.edit"))])
async def send_report(body: SendIn, db: AsyncSession = Depends(get_db),
                      user: dict = Depends(get_current_user)):
    _check_type(user, body.report_type)
    try:
        recipients = svc.parse_recipients(body.recipients)
        formats = svc.normalize_formats(body.formats)
    except svc.ReportValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    run = await svc.deliver(db, report_type=body.report_type, formats=formats, period=body.period,
                            recipients=recipients, trigger="manual", created_by=_email(user))
    return {"status": "success", "data": svc.serialize_run(run)}


# ── Programación ────────────────────────────────────────────────────────────

@router.get("/schedules", summary="Informes programados")
async def list_schedules(db: AsyncSession = Depends(get_db), user: dict = Depends(get_current_user)):
    _check_any_view(user)
    return {"data": await svc.list_schedules(db)}


@router.post("/schedules", status_code=201, summary="Programar un informe",
             dependencies=[Depends(require_permission("billing.edit"))])
async def create_schedule(body: ScheduleIn, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(get_current_user)):
    try:
        schedule = await svc.create_schedule(db, body.model_dump(), _email(user))
    except svc.ReportValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    data = svc.serialize_schedule(schedule)
    await record_audit(db, action="CREATE", entity_type="report_schedule", entity_id=schedule.schedule_id,
                       entity_name=schedule.name, admin_user_id=_user_id(user), admin_email=_email(user),
                       changes={"after": {k: data[k] for k in ("report_type", "frequency", "formats", "recipients")}})
    return {"status": "success", "data": data}


@router.put("/schedules/{schedule_id}", summary="Editar o pausar un informe programado",
            dependencies=[Depends(require_permission("billing.edit"))])
async def update_schedule(schedule_id: str, body: ScheduleIn, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(get_current_user)):
    schedule = await svc.get_schedule(db, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Informe programado no encontrado")
    before = svc.serialize_schedule(schedule)
    try:
        await svc.update_schedule(db, schedule, body.model_dump())
    except svc.ReportValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    after = svc.serialize_schedule(schedule)
    keys = ("name", "report_type", "frequency", "formats", "recipients", "enabled")
    await record_audit(db, action="UPDATE", entity_type="report_schedule", entity_id=schedule_id,
                       entity_name=schedule.name, admin_user_id=_user_id(user), admin_email=_email(user),
                       changes={"before": {k: before[k] for k in keys}, "after": {k: after[k] for k in keys}})
    return {"status": "success", "data": after}


@router.delete("/schedules/{schedule_id}", summary="Eliminar un informe programado",
               dependencies=[Depends(require_permission("billing.edit"))])
async def delete_schedule(schedule_id: str, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(get_current_user)):
    schedule = await svc.get_schedule(db, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Informe programado no encontrado")
    name = schedule.name
    await db.delete(schedule)
    await db.commit()
    await record_audit(db, action="HARD_DELETE", entity_type="report_schedule", entity_id=schedule_id,
                       entity_name=name, admin_user_id=_user_id(user), admin_email=_email(user))
    return {"status": "success"}


@router.post("/schedules/{schedule_id}/send", summary="Enviar ahora un informe programado",
             dependencies=[Depends(require_permission("billing.edit"))])
async def send_schedule_now(schedule_id: str, db: AsyncSession = Depends(get_db),
                            user: dict = Depends(get_current_user)):
    schedule = await svc.get_schedule(db, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Informe programado no encontrado")
    _check_type(user, schedule.report_type)
    run = await svc.run_schedule(db, schedule, trigger="manual", created_by=_email(user))
    return {"status": "success", "data": svc.serialize_run(run)}


@router.get("/runs", summary="Historial de informes")
async def list_runs(limit: int = Query(20, ge=1, le=100), db: AsyncSession = Depends(get_db),
                    user: dict = Depends(get_current_user)):
    _check_any_view(user)
    return {"data": await svc.list_runs(db, limit)}
