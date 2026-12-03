"""Recomendación #5 (completada) — Telemetría de infraestructura.

La primera parte de la #5 (``telemetry_service``) mide la latencia de la API y
transmite registros en vivo. Este módulo agrega lo que pedía el informe sobre
la infraestructura:

1. **Contenedor de la API** (sin credenciales): CPU y memoria del proceso,
   límite de memoria del contenedor (cgroup) y tiempo encendido.
2. **Pool de conexiones** de SQLAlchemy hacia Neon (5 + 5 de desborde).
3. **Base de datos Neon** vía SQL (sin credenciales extra): conexiones usadas
   frente a ``max_connections``, consultas en curso con su duración, tamaño de
   la base y, si está la extensión ``pg_stat_statements``, las consultas más
   lentas en promedio.
4. **Cloud Run** (opcional): CPU, memoria, instancias, solicitudes por segundo
   y latencia p95 desde la API de Cloud Monitoring. Requiere
   ``GCP_PROJECT_ID`` y que la cuenta de servicio de Cloud Run tenga el rol
   *Monitoring Viewer*.
5. **API de Neon** (opcional): estado del cómputo (activo / en reposo),
   unidades de cómputo y almacenamiento. Requiere ``NEON_API_KEY`` y
   ``NEON_PROJECT_ID``.

Las partes opcionales sin configurar responden ``configured: false`` con el
motivo: el panel lo muestra como "no configurado", nunca como error.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import structlog

from app.config import settings

try:  # `resource` no existe en Windows (desarrollo local); en Cloud Run sí.
    import resource
except ImportError:  # pragma: no cover
    resource = None

logger = structlog.get_logger(__name__)

PROCESS_STARTED = time.time()
MONITORING_URL = "https://monitoring.googleapis.com/v3/projects/{project}/timeSeries"
NEON_API_URL = "https://console.neon.tech/api/v2"
EXTERNAL_CACHE_SECONDS = 60

# Umbrales de uso (porcentaje) para el color de cada nodo de la topología.
WARNING_PCT = 70.0
CRITICAL_PCT = 90.0


def level(pct: Optional[float]) -> str:
    """ok < 70 % ≤ warning < 90 % ≤ critical. Sin dato → unknown."""
    if pct is None:
        return "unknown"
    if pct >= CRITICAL_PCT:
        return "critical"
    if pct >= WARNING_PCT:
        return "warning"
    return "ok"


def _pct(part: Optional[float], whole: Optional[float]) -> Optional[float]:
    if part is None or not whole:
        return None
    return round(100.0 * float(part) / float(whole), 1)


# ── 1. Contenedor de la API ─────────────────────────────────────────────────

_cpu_sample: dict[str, float] = {}


def _read_first(paths: list[str]) -> Optional[str]:
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            continue
    return None


def parse_memory_limit(raw: Optional[str]) -> Optional[int]:
    """Límite del cgroup en bytes. "max" o valores absurdos (sin límite) → None."""
    if not raw or raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 0 < value < 1 << 50 else None


def parse_cpu_quota(raw: Optional[str]) -> Optional[float]:
    """cgroup v2 ``cpu.max`` ("200000 100000") → 2.0 CPUs; "max …" → None."""
    if not raw:
        return None
    parts = raw.split()
    if len(parts) != 2 or parts[0] == "max":
        return None
    try:
        return round(int(parts[0]) / int(parts[1]), 2)
    except (ValueError, ZeroDivisionError):
        return None


def parse_rss_kb(status_text: Optional[str]) -> Optional[int]:
    """Memoria residente (VmRSS, en kB) desde /proc/self/status."""
    for line in (status_text or "").splitlines():
        if line.startswith("VmRSS:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def process_stats() -> dict:
    """CPU y memoria del proceso de la API (sin credenciales ni dependencias)."""
    times = os.times()
    cpu_seconds = times.user + times.system
    now = time.monotonic()
    cpu_pct = None
    prev = _cpu_sample.get("cpu"), _cpu_sample.get("at")
    if prev[0] is not None and now > prev[1]:
        cpu_pct = round(100.0 * (cpu_seconds - prev[0]) / (now - prev[1]), 1)
    _cpu_sample.update(cpu=cpu_seconds, at=now)

    rss_kb = parse_rss_kb(_read_first(["/proc/self/status"]))
    if rss_kb is None and resource is not None:
        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # kB en Linux (pico)
    limit = parse_memory_limit(_read_first([
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ]))
    cpu_quota = parse_cpu_quota(_read_first(["/sys/fs/cgroup/cpu.max"]))
    cpus = cpu_quota or float(os.cpu_count() or 1)
    rss_mb = round(rss_kb / 1024, 1) if rss_kb else None
    limit_mb = round(limit / (1024 * 1024), 1) if limit else None
    cpu_of_quota = round(cpu_pct / cpus, 1) if cpu_pct is not None else None
    return {
        "cpu_percent": cpu_of_quota,          # % del CPU disponible para el contenedor
        "cpus": cpus,
        "memory_mb": rss_mb,
        "memory_limit_mb": limit_mb,
        "memory_percent": _pct(rss_mb, limit_mb),
        "uptime_seconds": int(time.time() - PROCESS_STARTED),
        "pid": os.getpid(),
    }


# ── 2. Pool de conexiones ───────────────────────────────────────────────────

def pool_stats(engine: Any) -> dict:
    if engine is None:
        return {"available": False, "reason": "Neon no está inicializado."}
    pool = getattr(engine, "pool", None) or getattr(getattr(engine, "sync_engine", None), "pool", None)
    try:
        size = int(pool.size())
        checked_out = int(pool.checkedout())
        overflow = max(int(pool.overflow()), 0)
        max_overflow = int(getattr(pool, "_max_overflow", 0) or 0)
    except Exception as exc:  # noqa: BLE001 — otros tipos de pool
        return {"available": False, "reason": f"Pool sin métricas: {exc}"}
    capacity = size + max_overflow
    return {
        "available": True,
        "size": size,
        "max_overflow": max_overflow,
        "capacity": capacity,
        "in_use": checked_out,
        "overflow": overflow,
        "usage_percent": _pct(checked_out, capacity),
    }


# ── 3. Neon vía SQL ─────────────────────────────────────────────────────────

def _is_postgres(db: Any) -> bool:
    try:
        bind = db.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"
    except Exception:  # noqa: BLE001 — sesión de pruebas o sin conexión
        return False


async def database_stats(db: Any) -> dict:
    """Conexiones, consultas en curso y tamaño, leídos con SQL de solo lectura."""
    if not _is_postgres(db):
        return {"available": False, "reason": "Sin conexión a PostgreSQL."}
    from sqlalchemy import text

    try:
        row = (await db.execute(text(
            "SELECT current_setting('max_connections')::int AS max_conn, "
            "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS total, "
            "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active') AS active, "
            "pg_database_size(current_database()) AS size_bytes"
        ))).mappings().first()
        queries = (await db.execute(text(
            "SELECT pid, usename, state, wait_event_type, "
            "EXTRACT(EPOCH FROM (now() - query_start))::float AS seconds, left(query, 300) AS query "
            "FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND state <> 'idle' AND query_start IS NOT NULL ORDER BY query_start ASC LIMIT 10"
        ))).mappings().all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudieron leer las estadísticas de Neon", error=str(exc))
        return {"available": False, "reason": f"Consulta de estadísticas falló: {exc}"[:300]}

    slow = None
    try:
        has_ext = (await db.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements')"
        ))).scalar()
        if has_ext:
            async with db.begin_nested():
                slow_rows = (await db.execute(text(
                    "SELECT left(query, 200) AS query, calls, "
                    "round(mean_exec_time::numeric, 1)::float AS mean_ms, "
                    "round(total_exec_time::numeric, 1)::float AS total_ms "
                    "FROM pg_stat_statements ORDER BY mean_exec_time DESC LIMIT 5"
                ))).mappings().all()
            slow = [dict(r) for r in slow_rows]
    except Exception as exc:  # noqa: BLE001 — permisos o extensión ausente
        logger.info("pg_stat_statements no disponible", error=str(exc))
        slow = None

    max_conn = int(row["max_conn"]) if row else None
    total = int(row["total"]) if row else None
    return {
        "available": True,
        "max_connections": max_conn,
        "connections": total,
        "active_connections": int(row["active"]) if row else None,
        "connections_percent": _pct(total, max_conn),
        "size_mb": round(int(row["size_bytes"]) / (1024 * 1024), 1) if row and row["size_bytes"] is not None else None,
        "running_queries": [
            {
                "pid": q["pid"],
                "user": q["usename"],
                "state": q["state"],
                "wait": q["wait_event_type"],
                "seconds": round(float(q["seconds"] or 0), 2),
                "query": q["query"],
            }
            for q in queries
        ],
        "slowest_statements": slow,
        "pg_stat_statements": slow is not None,
    }


# ── 4. Cloud Run vía Cloud Monitoring (opcional) ────────────────────────────

_cache: dict[str, tuple[float, Any]] = {}
_token: dict[str, Any] = {}


def _cached(key: str) -> Optional[Any]:
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < EXTERNAL_CACHE_SECONDS:
        return hit[1]
    return None


def _store(key: str, value: Any) -> Any:
    _cache[key] = (time.monotonic(), value)
    return value


def _google_token() -> str:
    """Token de la cuenta de servicio (en Cloud Run lo entrega el metadata server)."""
    if _token.get("value") and _token.get("expires", 0) > time.time() + 60:
        return _token["value"]
    import google.auth
    from google.auth.transport.requests import Request

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/monitoring.read"])
    credentials.refresh(Request())
    expiry = getattr(credentials, "expiry", None)
    _token["value"] = credentials.token
    _token["expires"] = expiry.replace(tzinfo=timezone.utc).timestamp() if expiry else time.time() + 300
    return credentials.token


CLOUD_RUN_METRICS = {
    # clave: (tipo de métrica, alineador, reductor, factor)
    "cpu_percent": ("run.googleapis.com/container/cpu/utilizations", "ALIGN_PERCENTILE_95", "REDUCE_MAX", 100.0),
    "memory_percent": ("run.googleapis.com/container/memory/utilizations", "ALIGN_PERCENTILE_95", "REDUCE_MAX", 100.0),
    "instances": ("run.googleapis.com/container/instance_count", "ALIGN_MAX", "REDUCE_SUM", 1.0),
    "requests_per_second": ("run.googleapis.com/request_count", "ALIGN_RATE", "REDUCE_SUM", 1.0),
    "latency_p95_ms": ("run.googleapis.com/request_latencies", "ALIGN_PERCENTILE_95", "REDUCE_MAX", 1.0),
}


def parse_time_series(payload: dict, factor: float = 1.0) -> list[dict]:
    """Respuesta de timeSeries.list → [{"t": iso, "v": número}] en orden cronológico."""
    points: dict[str, float] = {}
    for series in payload.get("timeSeries") or []:
        for point in series.get("points") or []:
            when = (point.get("interval") or {}).get("endTime")
            value = point.get("value") or {}
            raw = value.get("doubleValue", value.get("int64Value"))
            if when is None or raw is None:
                continue
            number = float(raw) * factor
            points[when] = max(points.get(when, number), number)
    return [{"t": t, "v": round(v, 2)} for t, v in sorted(points.items())]


async def cloud_run_metrics() -> dict:
    project = (getattr(settings, "gcp_project_id", "") or "").strip()
    service = (getattr(settings, "cloud_run_service", "") or "").strip()
    region = (getattr(settings, "cloud_run_region", "") or "").strip()
    if not project or not service:
        return {"configured": False, "reason": "Falta GCP_PROJECT_ID o CLOUD_RUN_SERVICE."}
    cached = _cached("cloud_run")
    if cached is not None:
        return cached

    import httpx

    try:
        token = await asyncio.to_thread(_google_token)
    except Exception as exc:  # noqa: BLE001
        return _store("cloud_run", {"configured": False, "reason": f"Sin credenciales de Google: {exc}"[:300]})

    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=30)
    result: dict[str, Any] = {"configured": True, "service": service, "region": region, "series": {}}
    async with httpx.AsyncClient(timeout=10) as client:
        for key, (metric, aligner, reducer, factor) in CLOUD_RUN_METRICS.items():
            filt = f'metric.type="{metric}" AND resource.labels.service_name="{service}"'
            if region:
                filt += f' AND resource.labels.location="{region}"'
            params = {
                "filter": filt,
                "interval.startTime": start.isoformat().replace("+00:00", "Z"),
                "interval.endTime": end.isoformat().replace("+00:00", "Z"),
                "aggregation.alignmentPeriod": "60s",
                "aggregation.perSeriesAligner": aligner,
                "aggregation.crossSeriesReducer": reducer,
            }
            try:
                resp = await client.get(MONITORING_URL.format(project=project), params=params,
                                        headers={"Authorization": f"Bearer {token}"})
                if resp.status_code == 403:
                    return _store("cloud_run", {
                        "configured": False,
                        "reason": "La cuenta de servicio no tiene el rol Monitoring Viewer.",
                    })
                resp.raise_for_status()
                series = parse_time_series(resp.json(), factor)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Cloud Monitoring falló", metric=metric, error=str(exc))
                series = []
            result["series"][key] = series
            result[key] = series[-1]["v"] if series else None
    return _store("cloud_run", result)


# ── 5. API de Neon (opcional) ───────────────────────────────────────────────

def summarize_neon(project: dict, endpoints: list[dict]) -> dict:
    compute = [
        {
            "id": e.get("id"),
            "type": e.get("type"),
            "state": e.get("current_state"),
            "min_cu": e.get("autoscaling_limit_min_cu"),
            "max_cu": e.get("autoscaling_limit_max_cu"),
            "last_active": e.get("last_active"),
            "suspend_timeout_seconds": e.get("suspend_timeout_seconds"),
        }
        for e in endpoints
    ]
    storage = project.get("synthetic_storage_size")
    return {
        "configured": True,
        "project_name": project.get("name"),
        "region": project.get("region_id"),
        "pg_version": project.get("pg_version"),
        "storage_mb": round(storage / (1024 * 1024), 1) if isinstance(storage, (int, float)) else None,
        "compute": compute,
        "active": any(c["state"] == "active" for c in compute),
    }


async def neon_api_info() -> dict:
    key = (getattr(settings, "neon_api_key", "") or "").strip()
    project_id = (getattr(settings, "neon_project_id", "") or "").strip()
    if not key or not project_id:
        return {"configured": False, "reason": "Falta NEON_API_KEY o NEON_PROJECT_ID."}
    cached = _cached("neon_api")
    if cached is not None:
        return cached

    import httpx

    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            project_resp = await client.get(f"{NEON_API_URL}/projects/{project_id}", headers=headers)
            endpoints_resp = await client.get(f"{NEON_API_URL}/projects/{project_id}/endpoints", headers=headers)
        if project_resp.status_code in (401, 403):
            return _store("neon_api", {"configured": False, "reason": "NEON_API_KEY rechazada por Neon."})
        project_resp.raise_for_status()
        endpoints_resp.raise_for_status()
        data = summarize_neon(project_resp.json().get("project") or {},
                              endpoints_resp.json().get("endpoints") or [])
    except Exception as exc:  # noqa: BLE001
        data = {"configured": False, "reason": f"No se pudo consultar la API de Neon: {exc}"[:300]}
    return _store("neon_api", data)


# ── Topología ───────────────────────────────────────────────────────────────

def build_topology(snapshot: dict) -> dict:
    """Nodos y conexiones con su estado, para el diagrama del panel."""
    proc = snapshot.get("api", {})
    pool = snapshot.get("pool", {})
    database = snapshot.get("database", {})
    cloud = snapshot.get("cloud_run", {})
    neon = snapshot.get("neon_api", {})
    services = snapshot.get("services", {})

    api_pct = max(
        [v for v in (proc.get("cpu_percent"), proc.get("memory_percent"), pool.get("usage_percent")) if v is not None],
        default=None,
    )
    if cloud.get("configured"):
        cloud_pct = max([v for v in (cloud.get("cpu_percent"), cloud.get("memory_percent")) if v is not None], default=None)
    else:
        cloud_pct = None

    if not database.get("available"):
        db_status = "unknown"
    else:
        db_status = level(max(
            [v for v in (database.get("connections_percent"), pool.get("usage_percent")) if v is not None],
            default=None,
        ))
        if any((q.get("seconds") or 0) > 30 for q in database.get("running_queries") or []):
            db_status = "warning" if db_status == "ok" else db_status

    def svc(name: str) -> str:
        return "ok" if services.get(name) else "off"

    nodes = [
        {"id": "frontend", "status": "ok"},
        {"id": "api", "status": level(api_pct)},
        {"id": "cloud_run", "status": level(cloud_pct) if cloud.get("configured") else "off"},
        {"id": "neon", "status": "idle" if neon.get("configured") and not neon.get("active") else db_status},
        {"id": "mongodb", "status": svc("mongodb")},
        {"id": "gemini", "status": svc("gemini")},
        {"id": "email", "status": svc("smtp")},
        {"id": "slack", "status": svc("slack")},
    ]
    edges = [
        ["frontend", "api"], ["cloud_run", "api"], ["api", "neon"], ["api", "mongodb"],
        ["api", "gemini"], ["api", "email"], ["api", "slack"],
    ]
    return {"nodes": nodes, "edges": edges}


async def snapshot(db: Any, engine: Any) -> dict:
    """Foto completa de la infraestructura para el panel."""
    database, cloud, neon = await asyncio.gather(
        database_stats(db), cloud_run_metrics(), neon_api_info()
    )
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "api": process_stats(),
        "pool": pool_stats(engine),
        "database": database,
        "cloud_run": cloud,
        "neon_api": neon,
        "services": {
            "mongodb": bool(getattr(settings, "mongodb_uri", "")),
            "gemini": bool(getattr(settings, "gemini_api_key", "")),
            "smtp": bool(getattr(settings, "smtp_user", "") and getattr(settings, "smtp_app_password", "")),
            "slack": (getattr(settings, "slack_webhook_url", "") or "").strip().startswith("https://"),
        },
    }
    data["topology"] = build_topology(data)
    return data
