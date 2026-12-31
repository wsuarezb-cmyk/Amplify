from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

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
        {"estado": "RECIBIDO", "ts": "2026-12-21T00:00:00Z", "detalle": None}
    ]
    assert captured == {
        "request_id": "REQ_20261221_A1B2C3D4",
        "solicitante": "iap.user@example.test",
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
