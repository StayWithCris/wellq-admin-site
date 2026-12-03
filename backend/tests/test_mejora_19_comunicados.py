"""Mejora #19 completada: plantillas, comunicados a clínicas y seguimiento de entrega."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.models_db import ActionLog, Clinic, Notification, NotificationCampaign, NotificationTemplate
from app.services import clinic_comms as comms
from app.services import incident_notifier


# ── Lógica pura ──────────────────────────────────────────────────────────────

def test_render_reemplaza_variables():
    clinic = SimpleNamespace(name="Clínica Sur", clinic_id="cl-1", contact_name="Ana")
    out = comms.render("Hola {{contacto}} de {{clinica}}, hoy {{ fecha }}", clinic, datetime(2026, 12, 1))
    assert out == "Hola Ana de Clínica Sur, hoy 01-12-2026"


def test_render_sin_contacto_usa_equipo():
    clinic = SimpleNamespace(name="X", clinic_id="x", contact_name=None)
    assert comms.render("Hola {{contacto}}", clinic) == "Hola equipo"


def test_html_escapa_el_contenido():
    html = comms.to_html("<script>alert(1)</script>\nlinea 2")
    assert "<script>" not in html and "&lt;script&gt;" in html and "<br>" in html


def test_correo_de_contacto_o_facturacion():
    assert comms.clinic_email(SimpleNamespace(contact_email="a@x.cl", billing_email="b@x.cl")) == "a@x.cl"
    assert comms.clinic_email(SimpleNamespace(contact_email="", billing_email="b@x.cl")) == "b@x.cl"
    assert comms.clinic_email(SimpleNamespace(contact_email="sin-arroba", billing_email=None)) is None


def test_audiencia_valida():
    assert comms.normalize_audience(None) == {"type": "all", "values": []}
    assert comms.normalize_audience({"type": "tier", "values": ["smb", "otro"]}) == {"type": "tier", "values": ["smb"]}
    with pytest.raises(comms.CommsValidationError):
        comms.normalize_audience({"type": "status", "values": []})
    with pytest.raises(comms.CommsValidationError):
        comms.normalize_audience({"type": "pais", "values": ["CL"]})


def test_audiencia_excluye_clinicas_de_baja():
    aud = {"type": "all", "values": []}
    assert comms.matches_audience(SimpleNamespace(is_deleted=False, status="active"), aud)
    assert not comms.matches_audience(SimpleNamespace(is_deleted=False, status="churned"), aud)
    assert not comms.matches_audience(SimpleNamespace(is_deleted=True, status="active"), aud)


def test_canales_validos():
    assert comms.normalize_channels(["email", "email", "sms", "slack"]) == ["email", "slack"]
    with pytest.raises(comms.CommsValidationError):
        comms.normalize_channels(["sms"])


# ── API ─────────────────────────────────────────────────────────────────────

class _FakeTransport:
    def __init__(self, fail_for=()):
        self.emails = []
        self.slack = []
        self.fail_for = set(fail_for)

    async def send_email(self, recipients, subject, text, html_body):
        if recipients[0] in self.fail_for:
            raise RuntimeError("buzón lleno")
        self.emails.append((recipients, subject, text))

    async def send_slack(self, url, payload):
        self.slack.append(payload)


def _clinics():
    return [
        Clinic(clinic_id="cl-1", name="Clínica Uno", tier="smb", status="active", contact_email="uno@x.cl", contact_name="Ana"),
        Clinic(clinic_id="cl-2", name="Clínica Dos", tier="enterprise", status="active", contact_email=None, billing_email=None),
        Clinic(clinic_id="cl-3", name="Clínica Tres", tier="smb", status="churned", contact_email="tres@x.cl"),
    ]


def test_rutas_registradas():
    from app.main import app
    paths = {getattr(r, "path", "") for r in app.routes}
    for p in ("/api/v1/communications/templates", "/api/v1/communications/campaigns",
              "/api/v1/communications/audience", "/api/v1/communications/preview"):
        assert p in paths, p


def test_requiere_token(client):
    assert client.post("/api/v1/communications/campaigns", json={}).status_code in (401, 403)
    assert client.get("/api/v1/communications/templates").status_code in (401, 403)


def test_crear_plantilla(client, fake_db, auth_header):
    r = client.post("/api/v1/communications/templates", headers=auth_header, json={
        "name": "Mantención", "subject": "Mantención programada", "body": "Hola {{clinica}}", "channels": ["email", "in_app"],
    })
    assert r.status_code == 201, r.text
    assert r.json()["data"]["channels"] == ["email", "in_app"]
    assert any(isinstance(o, NotificationTemplate) for o in fake_db.added)
    assert any(isinstance(o, ActionLog) and o.entity_type == "notification_template" for o in fake_db.added)


def test_audiencia_cuenta_correos(client, fake_db, auth_header):
    fake_db.data[Clinic] = _clinics()
    r = client.post("/api/v1/communications/audience", headers=auth_header, json={"type": "all", "values": []})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["total"] == 2          # la clínica de baja no cuenta
    assert data["with_email"] == 1 and data["without_email"] == 1


def test_enviar_comunicado_registra_entregas(client, fake_db, auth_header, monkeypatch):
    fake_db.data[Clinic] = _clinics()
    transport = _FakeTransport()
    monkeypatch.setattr(incident_notifier, "transport", transport)
    monkeypatch.setattr(incident_notifier, "email_configured", lambda: True)
    monkeypatch.setattr(incident_notifier, "slack_configured", lambda: True)
    monkeypatch.setattr(comms.settings, "slack_webhook_url", "https://hooks.slack.com/services/x")

    r = client.post("/api/v1/communications/campaigns", headers=auth_header, json={
        "subject": "Aviso para {{clinica}}", "body": "Hola {{contacto}}",
        "channels": ["email", "in_app", "slack"], "audience": {"type": "all", "values": []},
    })
    assert r.status_code == 201, r.text
    c = r.json()["data"]
    assert c["total_clinics"] == 2
    assert c["email"] == {"sent": 1, "failed": 0, "skipped": 1}
    assert c["in_app_delivered"] == 2
    assert c["slack_status"] == "sent"
    assert c["status"] == "partial"     # una clínica sin correo
    assert transport.emails[0][1] == "Aviso para Clínica Uno"
    assert transport.emails[0][2] == "Hola Ana"
    rows = [o for o in fake_db.added if isinstance(o, Notification)]
    assert {(n.recipient_clinic_id, n.channel, n.status) for n in rows} == {
        ("cl-1", "in_app", "sent"), ("cl-1", "email", "sent"),
        ("cl-2", "in_app", "sent"), ("cl-2", "email", "skipped"),
    }
    assert any(isinstance(o, NotificationCampaign) for o in fake_db.added)


def test_fallo_de_correo_no_detiene_el_comunicado(client, fake_db, auth_header, monkeypatch):
    fake_db.data[Clinic] = _clinics()[:1]
    monkeypatch.setattr(incident_notifier, "transport", _FakeTransport(fail_for={"uno@x.cl"}))
    monkeypatch.setattr(incident_notifier, "email_configured", lambda: True)
    r = client.post("/api/v1/communications/campaigns", headers=auth_header, json={
        "subject": "S", "body": "B", "channels": ["email", "in_app"], "audience": {"type": "all"},
    })
    assert r.status_code == 201, r.text
    c = r.json()["data"]
    assert c["email"]["failed"] == 1 and c["in_app_delivered"] == 1 and c["status"] == "partial"


def test_sin_smtp_el_correo_queda_omitido(client, fake_db, auth_header, monkeypatch):
    fake_db.data[Clinic] = _clinics()[:1]
    monkeypatch.setattr(incident_notifier, "email_configured", lambda: False)
    r = client.post("/api/v1/communications/campaigns", headers=auth_header, json={
        "subject": "S", "body": "B", "channels": ["email"], "audience": {"type": "all"},
    })
    assert r.status_code == 201, r.text
    c = r.json()["data"]
    assert c["email"]["skipped"] == 1 and c["status"] == "failed"


def test_audiencia_vacia_es_422(client, fake_db, auth_header):
    r = client.post("/api/v1/communications/campaigns", headers=auth_header, json={
        "subject": "S", "body": "B", "channels": ["in_app"], "audience": {"type": "all"},
    })
    assert r.status_code == 422
