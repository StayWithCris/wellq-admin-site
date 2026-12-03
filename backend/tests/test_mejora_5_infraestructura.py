"""Recomendación #5 completada: telemetría de infraestructura y topología."""
from app.services import infra_telemetry as infra


def test_niveles_de_uso():
    assert infra.level(None) == "unknown"
    assert infra.level(10) == "ok"
    assert infra.level(70) == "warning"
    assert infra.level(95) == "critical"


def test_limite_de_memoria_del_contenedor():
    assert infra.parse_memory_limit("536870912") == 536870912
    assert infra.parse_memory_limit("max") is None
    assert infra.parse_memory_limit("9223372036854771712") is None   # cgroup v1 sin límite
    assert infra.parse_memory_limit(None) is None


def test_cuota_de_cpu():
    assert infra.parse_cpu_quota("200000 100000") == 2.0
    assert infra.parse_cpu_quota("max 100000") is None
    assert infra.parse_cpu_quota("") is None


def test_memoria_residente():
    assert infra.parse_rss_kb("Name:\tpython\nVmRSS:\t  123456 kB\n") == 123456
    assert infra.parse_rss_kb("Name: x") is None


def test_series_de_cloud_monitoring():
    payload = {"timeSeries": [
        {"points": [
            {"interval": {"endTime": "2026-12-01T10:02:00Z"}, "value": {"doubleValue": 0.42}},
            {"interval": {"endTime": "2026-12-01T10:01:00Z"}, "value": {"doubleValue": 0.30}},
        ]},
        {"points": [{"interval": {"endTime": "2026-12-01T10:02:00Z"}, "value": {"doubleValue": 0.50}}]},
    ]}
    series = infra.parse_time_series(payload, factor=100)
    assert series == [{"t": "2026-12-01T10:01:00Z", "v": 30.0}, {"t": "2026-12-01T10:02:00Z", "v": 50.0}]
    assert infra.parse_time_series({}) == []


def test_resumen_api_neon():
    data = infra.summarize_neon(
        {"name": "wellq", "region_id": "aws-sa-east-1", "pg_version": 16, "synthetic_storage_size": 52428800},
        [{"id": "ep-1", "type": "read_write", "current_state": "idle",
          "autoscaling_limit_min_cu": 0.25, "autoscaling_limit_max_cu": 1}],
    )
    assert data["storage_mb"] == 50.0
    assert data["active"] is False
    assert data["compute"][0]["state"] == "idle"


def test_pool_sin_engine():
    assert infra.pool_stats(None)["available"] is False


def test_pool_con_metricas():
    class _Pool:
        _max_overflow = 5
        def size(self): return 5
        def checkedout(self): return 8
        def overflow(self): return 3
    stats = infra.pool_stats(type("E", (), {"pool": _Pool()})())
    assert stats["capacity"] == 10 and stats["in_use"] == 8 and stats["usage_percent"] == 80.0


def test_topologia_marca_neon_por_conexiones():
    snap = {
        "api": {"cpu_percent": 20, "memory_percent": 30},
        "pool": {"usage_percent": 40},
        "database": {"available": True, "connections_percent": 95, "running_queries": []},
        "cloud_run": {"configured": False},
        "neon_api": {"configured": False},
        "services": {"mongodb": False, "gemini": True, "smtp": True, "slack": False},
    }
    nodes = {n["id"]: n["status"] for n in infra.build_topology(snap)["nodes"]}
    assert nodes["neon"] == "critical"
    assert nodes["api"] == "ok"
    assert nodes["cloud_run"] == "off"
    assert nodes["mongodb"] == "off" and nodes["gemini"] == "ok"


def test_consulta_larga_pone_neon_en_alerta():
    snap = {
        "api": {}, "pool": {},
        "database": {"available": True, "connections_percent": 10,
                     "running_queries": [{"seconds": 45}]},
        "cloud_run": {}, "neon_api": {}, "services": {},
    }
    nodes = {n["id"]: n["status"] for n in infra.build_topology(snap)["nodes"]}
    assert nodes["neon"] == "warning"


def test_endpoint_infraestructura(client, fake_db, auth_header):
    r = client.get("/api/platform/telemetry/infrastructure", headers=auth_header)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "ok"
    assert "cpu_percent" in data["api"] and "memory_mb" in data["api"]
    assert data["database"]["available"] is False          # sesión de pruebas, sin PostgreSQL
    assert data["cloud_run"]["configured"] is False        # sin GCP_PROJECT_ID
    assert data["neon_api"]["configured"] is False         # sin NEON_API_KEY
    assert {n["id"] for n in data["topology"]["nodes"]} >= {"api", "neon", "cloud_run"}


def test_endpoint_infraestructura_requiere_token(client):
    assert client.get("/api/platform/telemetry/infrastructure").status_code in (401, 403)
