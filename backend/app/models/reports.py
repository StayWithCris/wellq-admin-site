"""Recomendación #11 — Informes y exportaciones programadas."""

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel


class ReportSchedule(SQLModel, table=True):
    """Informe que se genera y envía por correo de forma periódica.

    - report_type: financial | support | combined
    - formats: JSON, p. ej. ["xlsx", "pdf"]
    - frequency: weekly (usa `weekday`, 0 = lunes) | monthly (usa `day_of_month`, 1-28)
    - hour_local: hora del envío en la zona REPORTS_TIMEZONE (por defecto America/Santiago)
    - recipients: correos separados por coma
    """
    __tablename__ = "report_schedules"

    id: Optional[int]                = Field(default=None, primary_key=True)
    schedule_id: str                 = Field(unique=True, index=True)
    name: str                        = Field()
    report_type: str                 = Field(default="combined")
    formats: str                     = Field(default='["xlsx", "pdf"]')
    frequency: str                   = Field(default="monthly")
    weekday: int                     = Field(default=0)
    day_of_month: int                = Field(default=1)
    hour_local: int                  = Field(default=8)
    recipients: str                  = Field(default="", sa_column=Column(Text))
    enabled: bool                    = Field(default=True)
    next_run_at: Optional[datetime]  = Field(default=None, index=True)   # UTC
    last_run_at: Optional[datetime]  = Field(default=None)
    last_status: Optional[str]       = Field(default=None)
    created_by: Optional[str]        = Field(default=None)
    created_at: datetime             = Field(default_factory=datetime.utcnow)
    updated_at: datetime             = Field(default_factory=datetime.utcnow)


class ReportRun(SQLModel, table=True):
    """Historial de informes generados (programados, enviados a mano o descargados)."""
    __tablename__ = "report_runs"

    id: Optional[int]              = Field(default=None, primary_key=True)
    run_id: str                    = Field(unique=True, index=True)
    schedule_id: Optional[str]     = Field(default=None, index=True)
    trigger: str                   = Field(default="manual")      # scheduled | manual | download
    report_type: str               = Field()
    formats: str                   = Field(default="[]")
    period_start: datetime         = Field()
    period_end: datetime           = Field()
    status: str                    = Field(default="generated")   # sent | failed | skipped | generated
    recipients: Optional[str]      = Field(default=None, sa_column=Column(Text))
    detail: Optional[str]          = Field(default=None, sa_column=Column(Text))
    created_by: Optional[str]      = Field(default=None)
    created_at: datetime           = Field(default_factory=datetime.utcnow)
