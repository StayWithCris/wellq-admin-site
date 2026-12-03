"""Recomendación #7 completada: programación por clínica y avance en pantalla."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models_db import ActionLog, Clinic, ClinicSyncSchedule, SyncRun
from app.services import sync_service as svc


# ── Lógica pura ──────────────────────────────────────────────────────────────

def _sched(**kw):
    base = dict(enabled=True, frequency_hours=6, run_hour_utc=None, last_run_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_clinica_sin_ejecucion_previa_corresponde_ya():
    now = datetime(2026, 12, 1, 10, 0)
    assert svc.is_clinic_due(_sched(), now)


def test_clinica_apagada_nunca_corresponde():
    now = datetime(2026, 12, 1, 10, 0)
    assert not svc.is_clinic_due(_sched(enabled=False), now)
    assert svc.next_clinic_run(_sched(enabled=False), now) is None


def test_frecuencia_respeta_las_horas():
    now = datetime(2026, 12, 1, 10, 0)
    assert not svc.is_clinic_due(_sched(last_run_at=now - timedelta(hours=5)), now)
    assert svc.is_clinic_due(_sched(last_run_at=now - timedelta(hours=6)), now)


def test_diaria_con_hora_fija_espera_su_turno():
    # Turno a las 04:00 UTC; ayer ya corrió, ahora son las 03:00 → no toca.
    now = datetime(2026, 12, 1, 3, 0)
    s = _sched(frequency_hours=24, run_hour_utc=4, last_run_at=datetime(2026, 11, 30, 4, 1))
    assert not svc.is_clinic_due(s, now)
    assert svc.next_clinic_run(s, now) == datetime(2026, 12, 1, 4, 0)


def test_diaria_con_hora_fija_corre_si_el_turno_paso():
    now = datetime(2026, 12, 1, 9, 0)
    s = _sched(frequency_hours=24, run_hour_utc=4, last_run_at=datetime(2026, 11, 30, 4, 1))
    assert svc.is_clinic_due(s, now)


def test_diaria_con_hora_fija_no_repite_el_mismo_dia():
    now = datetime(2026, 12, 1, 9, 0)
    s = _sched(frequency_hours=24, run_hour_utc=4, last_run_at=datetime(2026, 12, 1, 4, 2))
    assert not svc.is_clinic_due(s, now)
    assert svc.next_clinic_run(s, now) == datetime(2026, 12, 2, 4, 0)


def test_hora_fija_solo_con_frecuencia_diaria():
    assert svc.normalize_run_hour(24, 3) == 3
    assert svc.normalize_run_hour(12, None) is None
    with pytest.raises(svc.ScheduleValidationError):
        svc.normalize_run_hour(12, 3)
    with pytest.raises(svc.ScheduleValidationError):
        svc.normalize_run_hour(24, 24)


def test_serializa_avance_de_la_ejecucion():
    run = SyncRun(run_id="sync-1", status="running", clinic_id="cl-1",
                  current_step="tickets", progress_done=3, progress_total=5,
                  started_at=datetime(2026, 12, 1, 10, 0))
    data = svc.serialize_run(run)
    assert data["clinic_id"] == "cl-1"
    assert data["current_step"] == "tickets"
    assert (data["progress_done"], data["progress_total"]) == (3, 5)


# ── API ─────────────────────────────────────────────────────────────────────

def _clinic(cid="cl-1", name="Clínica Uno"):
    return Clinic(clinic_id=cid, name=name, mongo_clinic_id=None)


def test_rutas_nuevas_registradas():
    from app.main import app
    paths = {getattr(r, "path", "") for r in app.routes}
    for p in (
        "/api/v1/sync/runs/active",
        "/api/v1/sync/clinics",
        "/api/v1/sync/clinics/{clinic_id}/schedule",
        "/api/v1/sync/clinics/{clinic_id}/run",
    ):
        assert p in paths, p


def test_listar_programacion_por_clinica(client, fake_db, auth_header):
    fake_db.data[Clinic] = [_clinic(), _clinic("cl-2", "Clínica Dos")]
    fake_db.data[ClinicSyncSchedule] = [
        ClinicSyncSchedule(clinic_id="cl-2", enabled=True, frequency_hours=12)
    ]
    r = client.get("/api/v1/sync/clinics", headers=auth_header)
    assert r.status_code == 200, r.text
    rows = r.json()["data"]
    assert [row["clinic_id"] for row in rows] == ["cl-2", "cl-1"]  # programadas primero
    assert rows[0]["enabled"] is True and rows[0]["frequency_hours"] == 12
    assert rows[1]["enabled"] is False


def test_guardar_programacion_y_auditoria(client, fake_db, auth_header):
    fake_db.data[Clinic] = [_clinic()]
    r = client.put(
        "/api/v1/sync/clinics/cl-1/schedule",
        json={"enabled": True, "frequency_hours": 24, "run_hour_utc": 4},
        headers=auth_header,
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["frequency_hours"] == 24 and data["run_hour_utc"] == 4
    assert any(isinstance(o, ClinicSyncSchedule) for o in fake_db.added)
    assert any(isinstance(o, ActionLog) and o.entity_type == "clinic_sync_schedule" for o in fake_db.added)


def test_hora_con_frecuencia_no_diaria_es_422(client, fake_db, auth_header):
    fake_db.data[Clinic] = [_clinic()]
    r = client.put(
        "/api/v1/sync/clinics/cl-1/schedule",
        json={"enabled": True, "frequency_hours": 6, "run_hour_utc": 4},
        headers=auth_header,
    )
    assert r.status_code == 422


def test_programar_clinica_inexistente_es_404(client, fake_db, auth_header):
    r = client.put(
        "/api/v1/sync/clinics/no-existe/schedule",
        json={"enabled": True, "frequency_hours": 6},
        headers=auth_header,
    )
    assert r.status_code == 404


def test_programar_requiere_token(client):
    r = client.put("/api/v1/sync/clinics/cl-1/schedule", json={"enabled": True, "frequency_hours": 6})
    assert r.status_code in (401, 403)


def test_sincronizar_una_clinica(client, fake_db, auth_header):
    fake_db.data[Clinic] = [_clinic()]
    r = client.post("/api/v1/sync/clinics/cl-1/run", headers=auth_header)
    assert r.status_code == 200, r.text
    run = r.json()["data"]
    assert run["clinic_id"] == "cl-1"
    assert run["progress_done"] == run["progress_total"] == 5
    assert run["current_step"] is None
    # El resultado queda en la programación de la clínica, no en la global.
    schedules = [o for o in fake_db.added if isinstance(o, ClinicSyncSchedule)]
    assert schedules and schedules[0].last_run_id == run["id"]


def test_ejecucion_activa_sin_ejecuciones(client, fake_db, auth_header):
    r = client.get("/api/v1/sync/runs/active", headers=auth_header)
    assert r.status_code == 200, r.text
    assert r.json()["data"] is None


def test_ejecucion_activa_con_avance(client, fake_db, auth_header):
    fake_db.data[SyncRun] = [
        SyncRun(run_id="sync-x", status="running", started_at=datetime.utcnow(),
                current_step="patients", progress_done=2, progress_total=5)
    ]
    r = client.get("/api/v1/sync/runs/active", headers=auth_header)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["id"] == "sync-x" and data["progress_done"] == 2
