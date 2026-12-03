"""Disparo externo del programador (Recomendaciones #7 y #11).

POST /api/v1/scheduler/tick   Header ``X-Scheduler-Token: <SCHEDULER_TOKEN>``

Cloud Run escala a cero cuando no hay tráfico: el scheduler interno
(APScheduler) solo corre mientras el contenedor está encendido. Para que las
sincronizaciones por clínica y los informes programados salgan a su hora,
Google Cloud Scheduler puede llamar a este endpoint cada 15 minutos; la
llamada despierta el servicio y ejecuta lo pendiente.

Si ``SCHEDULER_TOKEN`` está vacío el endpoint responde 503 (desactivado).
"""

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.neon import get_db
from app.services.sync_scheduler import run_scheduled_tick

router = APIRouter(prefix="/api/v1/scheduler", tags=["Programador"])


@router.post("/tick", summary="Ejecutar sincronizaciones e informes pendientes")
async def scheduler_tick(
    x_scheduler_token: str = Header(default="", alias="X-Scheduler-Token"),
    db: AsyncSession = Depends(get_db),
):
    expected = (settings.scheduler_token or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="SCHEDULER_TOKEN no configurado: disparo externo desactivado.")
    if not hmac.compare_digest(x_scheduler_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Token del programador inválido.")
    return {"status": "success", "data": await run_scheduled_tick(db)}
