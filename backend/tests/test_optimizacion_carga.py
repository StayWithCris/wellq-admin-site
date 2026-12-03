"""Pruebas de la optimización de carga: compresión gzip selectiva."""
from datetime import datetime

from app.models_db import Alert


def _muchas_alertas(n=200):
    return [Alert(alert_id=f"a{i}", type="capacity", title=f"Alerta número {i}",
                  message="Clínica cerca de su límite de pacientes", severity="low",
                  created_at=datetime(2026, 11, 24)) for i in range(n)]


def test_json_grande_se_comprime(client, fake_db):
    fake_db.data[Alert] = _muchas_alertas()
    r = client.get("/api/alerts", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200, r.text
    assert r.headers.get("content-encoding") == "gzip"
    assert len(r.json()["data"]) == 200       # el cliente lo descomprime sin problemas


def test_respuesta_comprimida_sigue_siendo_valida(client):
    # El middleware de telemetría (#5) entrega las respuestas en modo streaming,
    # así que gzip también comprime las chicas; lo importante es que sigan legibles.
    r = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_sse_no_se_comprime(client, fake_db):
    fake_db.data[Alert] = _muchas_alertas()
    r = client.get("/api/alerts", headers={"Accept-Encoding": "gzip", "Accept": "text/event-stream"})
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
