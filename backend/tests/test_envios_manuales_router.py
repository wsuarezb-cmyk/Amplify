from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.dependencies import get_current_user
from backend.models.auth import UserContext
from backend.models.envios_manuales import (
    EnvioEstadoEvent,
    EnvioSolicitudDetalle,
    EnvioSolicitudListItem,
    EnvioSolicitudResponse,
    EnviosSolicitudesResponse,
)
from backend.routers import envios_manuales
from backend.services.envios_manuales.catalogos import obtener_catalogos


def _xlsx_bytes():
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>")
        archive.writestr("xl/workbook.xml", b"<workbook/>")
    return output.getvalue()


def _app(user):
    app = FastAPI()
    app.include_router(envios_manuales.router, prefix="/api/envios")
    app.dependency_overrides[get_current_user] = lambda: user
    return app


def test_catalogos_contienen_areas_y_mids_compartidos():
    catalogos = obtener_catalogos()

    assert catalogos.areas == ["CRM", "Comercial", "Sellers"]
    assert catalogos.paises == ["CL", "CO", "PE"]
    assert len(catalogos.mids) == 7
    assert catalogos.mids[1].mid_id == "520002550"
    assert catalogos.mids[1].pais == "CL"


def test_get_solicitudes_lista_solo_la_identidad_autenticada(monkeypatch):
    user = UserContext(
        user_id="test-user",
        email="iap.user@example.test",
        full_name="Usuario Prueba",
        role="VIEWER",
    )
    captured = {}

    class FakeService:
        def listar_solicitudes(self, **kwargs):
            captured.update(kwargs)
            return EnviosSolicitudesResponse(
                items=[
                    EnvioSolicitudListItem(
                        request_id="REQ_20261221_A1B2C3D4",
                        nombre_envio="ENVIO_2026",
                        created_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
                        estado="RECIBIDO",
                    )
                ],
                has_more=False,
            )

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(user)).get("/api/envios/solicitudes?limit=10&offset=0")

    assert response.status_code == 200
    assert response.json()["items"][0]["request_id"] == "REQ_20261221_A1B2C3D4"
    assert response.json()["has_more"] is False
    assert captured == {
        "solicitante": "iap.user@example.test",
        "limit": 10,
        "offset": 0,
    }


def test_get_solicitud_retorna_linea_de_tiempo(monkeypatch):
    user = UserContext(
        user_id="test-user",
        email="iap.user@example.test",
        full_name="Usuario Prueba",
        role="VIEWER",
    )
    captured = {}

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            captured.update(kwargs)
            created_at = datetime(2026, 12, 21, tzinfo=timezone.utc)
            return EnvioSolicitudDetalle(
                request_id="REQ_20261221_A1B2C3D4",
                nombre_envio="ENVIO_2026",
                created_at=created_at,
                estado="RECIBIDO",
                estado_ts=created_at,
                eventos=[EnvioEstadoEvent(estado="RECIBIDO", ts=created_at)],
            )

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(user)).get(
        "/api/envios/solicitudes/REQ_20261221_A1B2C3D4"
    )

    assert response.status_code == 200
    assert response.json()["eventos"] == [
        {
            "estado": "RECIBIDO",
            "ts": "2026-12-21T00:00:00Z",
            "detalle": None,
            "decision_manual": None,
        }
    ]
    assert captured == {
        "request_id": "REQ_20261221_A1B2C3D4",
        "solicitante": "iap.user@example.test",
        "ver_todas": False,
        "es_admin": False,
    }


def test_get_solicitud_ajena_responde_404(monkeypatch):
    user = UserContext(
        user_id="test-user",
        email="iap.user@example.test",
        full_name="Usuario Prueba",
        role="VIEWER",
    )

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            return None

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(user)).get(
        "/api/envios/solicitudes/REQ_20261221_A1B2C3D4"
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Solicitud no encontrada."


def test_post_usa_identidad_autenticada_y_acepta_un_xlsx(monkeypatch):
    user = UserContext(
        user_id="test-user",
        email="iap.user@example.test",
        full_name="Usuario Prueba",
        role="ADMIN",
    )
    captured = {}

    class FakeService:
        def crear_solicitud(self, **kwargs):
            captured.update(kwargs)
            return EnvioSolicitudResponse(
                request_id="REQ_20261215_A1B2C3D4",
                estado="RECIBIDO",
                created_at=datetime(2026, 12, 15, tzinfo=timezone.utc),
            )

    monkeypatch.setattr(
        envios_manuales,
        "get_settings",
        lambda: SimpleNamespace(
            ENVIOS_GCS_BUCKET="amplify-envios-manuales",
            ENVIOS_MAX_FILE_BYTES=1024 * 1024,
        ),
    )
    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())

    response = TestClient(_app(user)).post(
        "/api/envios/solicitudes",
        data={
            "nombre_envio": "ENVIO_2026",
            "nombre_template": "Template uno",
            "area": "CRM",
            "mid_id": "520000687",
            "sheet_name": "Hoja 1",
            "solicitante": "spoofed@example.test",
        },
        files={
            "archivo": (
                "carga.xlsx",
                _xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    assert response.status_code == 201
    assert response.json()["request_id"] == "REQ_20261215_A1B2C3D4"
    assert captured["solicitante"] == "iap.user@example.test"
    assert captured["archivo"].nombre_archivo == "carga.xlsx"


def test_post_rechaza_mas_de_un_archivo(monkeypatch):
    user = UserContext(
        user_id="test-user",
        email="iap.user@example.test",
        full_name="Usuario Prueba",
        role="ADMIN",
    )
    monkeypatch.setattr(
        envios_manuales,
        "get_settings",
        lambda: SimpleNamespace(
            ENVIOS_GCS_BUCKET="amplify-envios-manuales",
            ENVIOS_MAX_FILE_BYTES=1024 * 1024,
        ),
    )
    response = TestClient(_app(user)).post(
        "/api/envios/solicitudes",
        data={
            "nombre_envio": "ENVIO_2026",
            "nombre_template": "Template uno",
            "area": "CRM",
            "mid_id": "520000687",
            "sheet_name": "Hoja 1",
        },
        files=[
            ("archivo", ("uno.xlsx", _xlsx_bytes(), "application/octet-stream")),
            ("archivo", ("dos.xlsx", _xlsx_bytes(), "application/octet-stream")),
        ],
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Adjunta exactamente un archivo .xlsx."


def test_get_por_aprobar_solo_admin(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )
    captured = {}

    class FakeService:
        def listar_solicitudes_por_decidir(self, **kwargs):
            captured.update(kwargs)
            return EnviosSolicitudesResponse(items=[], has_more=False)

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    admin_response = TestClient(_app(admin)).get(
        "/api/envios/solicitudes/por-aprobar?limit=10&offset=0"
    )

    assert admin_response.status_code == 200
    assert admin_response.json() == {"items": [], "has_more": False}
    assert captured == {"limit": 10, "offset": 0}

    viewer = UserContext(
        user_id="viewer",
        email="viewer@example.test",
        full_name="Usuario de prueba",
        role="VIEWER",
    )
    viewer_response = TestClient(_app(viewer)).get(
        "/api/envios/solicitudes/por-aprobar"
    )
    assert viewer_response.status_code == 403


def test_post_decision_usa_identidad_iap_e_ignora_usuario_del_body(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin.usuario@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )
    created_at = datetime(2026, 12, 22, tzinfo=timezone.utc)
    captured = {}

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            captured["visibility"] = kwargs
            return EnvioSolicitudDetalle(
                request_id="REQ_20261222_A1B2C3D4",
                created_at=created_at,
                estado="QA_ERROR",
                estado_ts=created_at,
                eventos=[EnvioEstadoEvent(estado="QA_ERROR", ts=created_at)],
                puede_decidir=True,
            )

        def registrar_decision(self, **kwargs):
            captured["decision"] = kwargs
            return 1

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(admin)).post(
        "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/decision",
        json={
            "accion": "APROBAR",
            "motivo": "Revisado por el equipo de calidad",
            "estado_esperado": "QA_ERROR",
            "ts_esperado": "2026-12-22T10:11:12.123456Z",
            "usuario": "falso@example.test",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "request_id": "REQ_20261222_A1B2C3D4",
        "estado": "QA_ALERTA",
    }
    assert captured["visibility"]["ver_todas"] is True
    assert captured["decision"]["usuario_email"] == "admin.usuario@example.test"
    assert captured["decision"]["ts_esperado"] == "2026-12-22T10:11:12.123456Z"


def test_post_decision_rechaza_usuario_sin_rol_admin(monkeypatch):
    viewer = UserContext(
        user_id="viewer",
        email="viewer@example.test",
        full_name="Usuario de prueba",
        role="VIEWER",
    )
    monkeypatch.setattr(
        envios_manuales,
        "_get_service",
        lambda: (_ for _ in ()).throw(AssertionError("service must not be called")),
    )
    response = TestClient(_app(viewer)).post(
        "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/decision",
        json={
            "accion": "APROBAR",
            "motivo": "Revisado por el equipo de calidad",
            "estado_esperado": "QA_ERROR",
            "ts_esperado": "2026-12-22T10:11:12Z",
        },
    )
    assert response.status_code == 403


def test_post_decision_devuelve_404_si_solicitud_no_visible(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            return None

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(admin)).post(
        "/api/envios/solicitudes/REQ_INEXISTENTE/decision",
        json={
            "accion": "RECHAZAR",
            "motivo": "No cumple las condiciones definidas",
            "estado_esperado": "QA_ALERTA",
            "ts_esperado": "2026-12-22T10:11:12Z",
        },
    )
    assert response.status_code == 404


def test_post_decision_devuelve_409_si_estado_dejo_de_ser_decidible(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )
    captured = []

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            return EnvioSolicitudDetalle(
                request_id="REQ_20261222_A1B2C3D4",
                created_at=datetime(2026, 12, 22, tzinfo=timezone.utc),
                estado="QA_ALERTA",
                estado_ts=datetime(2026, 12, 22, tzinfo=timezone.utc),
                eventos=[EnvioEstadoEvent(estado="QA_ALERTA")],
                puede_decidir=False,
            )

        def registrar_decision(self, **kwargs):
            captured.append(kwargs)
            return 1

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(admin)).post(
        "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/decision",
        json={
            "accion": "APROBAR",
            "motivo": "Revisado por el equipo de calidad",
            "estado_esperado": "QA_ALERTA",
            "ts_esperado": "2026-12-22T10:11:12Z",
        },
    )
    assert response.status_code == 409
    assert captured == []


def test_post_decision_devuelve_409_si_dml_no_inserta(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            return EnvioSolicitudDetalle(
                request_id="REQ_20261222_A1B2C3D4",
                created_at=datetime(2026, 12, 22, tzinfo=timezone.utc),
                estado="QA_ERROR",
                estado_ts=datetime(2026, 12, 22, tzinfo=timezone.utc),
                eventos=[EnvioEstadoEvent(estado="QA_ERROR")],
                puede_decidir=True,
            )

        def registrar_decision(self, **kwargs):
            return 0

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(admin)).post(
        "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/decision",
        json={
            "accion": "APROBAR",
            "motivo": "Revisado por el equipo de calidad",
            "estado_esperado": "QA_ERROR",
            "ts_esperado": "2026-12-22T10:11:12Z",
        },
    )
    assert response.status_code == 409
    assert "estado cambió" in response.json()["detail"]


def test_post_decision_rechaza_motivo_fuera_de_regla(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )
    response = TestClient(_app(admin)).post(
        "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/decision",
        json={
            "accion": "APROBAR",
            "motivo": "corto",
            "estado_esperado": "QA_ERROR",
            "ts_esperado": "2026-12-22T10:11:12Z",
        },
    )
    assert response.status_code == 422


def test_post_decision_rechaza_motivo_con_salto_o_mas_de_500(monkeypatch):
    admin = UserContext(
        user_id="admin",
        email="admin@example.test",
        full_name="Admin de prueba",
        role="ADMIN",
    )
    client = TestClient(_app(admin))
    for motivo in (
        "Motivo con\nsalto de línea",
        "x" * 501,
    ):
        response = client.post(
            "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/decision",
            json={
                "accion": "RECHAZAR",
                "motivo": motivo,
                "estado_esperado": "QA_ALERTA",
                "ts_esperado": "2026-12-22T10:11:12Z",
            },
        )
        assert response.status_code == 422


@pytest.mark.parametrize(
    ("role", "visible", "disponible", "archivo", "status"),
    [
        ("VIEWER", True, True, ("DE_ENVIO_2026.xlsx", b"PK\x03\x04de"), 200),
        ("ADMIN", True, True, ("DE_ENVIO_2026.xlsx", b"PK\x03\x04de"), 200),
        ("VIEWER", False, True, None, 404),
        ("VIEWER", True, False, None, 409),
        ("VIEWER", True, True, None, 404),
    ],
)
def test_get_data_extension_respeta_visibilidad_estado_y_existencia(
    monkeypatch, role, visible, disponible, archivo, status
):
    user = UserContext(
        user_id="test-user",
        email="iap.user@example.test",
        full_name="Usuario Prueba",
        role=role,
    )
    captured = {}

    class FakeService:
        def obtener_solicitud(self, **kwargs):
            captured.update(kwargs)
            if not visible:
                return None
            return EnvioSolicitudDetalle(
                request_id="REQ_20261222_A1B2C3D4",
                nombre_envio="ENVIO_2026",
                created_at=datetime(2026, 12, 22, tzinfo=timezone.utc),
                eventos=[],
                puede_descargar_de=disponible,
            )

        def descargar_data_extension(self, **kwargs):
            assert visible and disponible
            return archivo

    monkeypatch.setattr(envios_manuales, "_get_service", lambda: FakeService())
    response = TestClient(_app(user)).get(
        "/api/envios/solicitudes/REQ_20261222_A1B2C3D4/data-extension"
    )

    assert response.status_code == status
    assert captured["ver_todas"] is (role == "ADMIN")
    assert captured["solicitante"] == "iap.user@example.test"
    if status == 200:
        assert response.content == archivo[1]
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-disposition"] == (
            'attachment; filename="DE_ENVIO_2026.xlsx"'
        )
