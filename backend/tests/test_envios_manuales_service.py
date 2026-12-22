from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.models.envios_manuales import EnvioSolicitudResponse
from backend.services.envios_manuales.archivo import ArchivoXlsxValidado
from backend.services.envios_manuales.service import (
    EnvioCompensacionError,
    EnviosManualesService,
)
from backend.tests.conftest import FakeBQ, param_values


class FakeStorage:
    bucket_name = "amplify-envios-manuales"

    def __init__(self):
        self.uploads = []
        self.deleted = []
        self.fail_upload = False
        self.fail_delete = False

    def upload_bytes(self, path, content, content_type, metadata=None):
        if self.fail_upload:
            raise RuntimeError("storage unavailable")
        self.uploads.append((path, content, content_type, metadata))

    def delete(self, path):
        if self.fail_delete:
            raise RuntimeError("cleanup unavailable")
        self.deleted.append(path)


SETTINGS = SimpleNamespace(
    BQ_PROJECT_ID="test-project",
    ENVIOS_DATASET="automatizacion_envios",
    ENVIOS_MAX_NOMBRE_LENGTH=64,
)
ARCHIVO = ArchivoXlsxValidado(
    nombre_archivo="carga.xlsx",
    contenido=b"synthetic xlsx",
    file_hash="abc123",
)


def _service(fake_bq=None, storage=None):
    return EnviosManualesService(
        fake_bq or FakeBQ([[]]),
        storage or FakeStorage(),
        SETTINGS,
    )


def test_crear_inserta_solicitud_y_evento_en_transaccion(fake_bq, monkeypatch):
    storage = FakeStorage()
    monkeypatch.setattr(
        "backend.services.envios_manuales.service.secrets.token_hex",
        lambda size: "a1b2c3d4",
    )

    result = _service(fake_bq, storage).crear_solicitud(
        nombre_envio="ENVIO_2026",
        nombre_template="Template uno",
        area="CRM",
        mid_id="520000687",
        sheet_name="Hoja 1",
        archivo=ARCHIVO,
        solicitante="persona@example.test",
    )

    assert result.request_id.startswith("REQ_") and result.request_id.endswith("_A1B2C3D4")
    assert result.estado == "RECIBIDO"
    assert result.existente is False
    object_path, content, _, metadata = storage.uploads[0]
    assert object_path == f"solicitudes/{result.request_id}/original.xlsx"
    assert content == ARCHIVO.contenido
    assert metadata == {"nombre_archivo_original": "carga.xlsx"}

    sql, params = fake_bq.transactions[0]
    assert "INSERT INTO `test-project.automatizacion_envios.solicitudes`" in sql
    assert "INSERT INTO `test-project.automatizacion_envios.bitacora_solicitudes`" in sql
    assert "BEGIN TRANSACTION" in sql and "COMMIT TRANSACTION" in sql
    assert "UPDATE" not in sql and "DELETE" not in sql
    assert "persona@example.test" not in sql
    assert param_values(params, "solicitante") == "persona@example.test"
    assert param_values(params, "pais") == "CL"
    assert param_values(params, "mid") == "520000687"
    assert param_values(params, "estado") == "RECIBIDO"
    assert param_values(params, "form_version") == 2
    assert param_values(params, "extras") == '{"nombre_template": "Template uno"}'
    assert "PARSE_JSON(@extras)" in sql
    extras_parameter = next(param for param in params if param.name == "extras")
    assert extras_parameter.type_ == "STRING"
    assert "@solicitante" in fake_bq.queries[0][0]


def test_solicitud_repetida_en_ventana_devuelve_existente_sin_subir():
    created_at = datetime(2026, 12, 15, tzinfo=timezone.utc)
    fake_bq = FakeBQ([[{
        "request_id": "REQ_20261215_A1B2C3D4",
        "created_at": created_at,
        "estado": "QA_OK",
    }]])
    storage = FakeStorage()

    result = _service(fake_bq, storage).crear_solicitud(
        nombre_envio="ENVIO_2026",
        nombre_template="Template uno",
        area="CRM",
        mid_id="520000687",
        sheet_name="Hoja 1",
        archivo=ARCHIVO,
        solicitante="persona@example.test",
    )

    assert result == EnvioSolicitudResponse(
        request_id="REQ_20261215_A1B2C3D4",
        estado="QA_OK",
        created_at=created_at,
        existente=True,
    )
    assert storage.uploads == []
    assert fake_bq.transactions == []
    query = fake_bq.queries[0][0]
    assert "INTERVAL 4 HOUR" in query
    assert "WITH candidata AS" in query
    assert "LEFT JOIN `test-project.automatizacion_envios.bitacora_solicitudes`" in query
    assert "ORDER BY b.ts DESC" in query
    assert "(SELECT b.estado" not in query


def test_solicitud_repetida_sin_estado_en_bitacora_falla():
    created_at = datetime(2026, 12, 15, tzinfo=timezone.utc)
    fake_bq = FakeBQ([[{
        "request_id": "REQ_20261215_A1B2C3D4",
        "created_at": created_at,
        "estado": None,
    }]])
    storage = FakeStorage()

    with pytest.raises(RuntimeError, match="no tiene un estado en la bitácora"):
        _service(fake_bq, storage).crear_solicitud(
            nombre_envio="ENVIO_2026",
            nombre_template="Template uno",
            area="CRM",
            mid_id="520000687",
            sheet_name="Hoja 1",
            archivo=ARCHIVO,
            solicitante="persona@example.test",
        )

    assert storage.uploads == []
    assert fake_bq.transactions == []


def test_falla_de_gcs_no_inserta_en_bigquery(fake_bq):
    storage = FakeStorage()
    storage.fail_upload = True

    with pytest.raises(RuntimeError, match="storage unavailable"):
        _service(fake_bq, storage).crear_solicitud(
            nombre_envio="ENVIO_2026",
            nombre_template="Template uno",
            area="CRM",
            mid_id="520000687",
            sheet_name="Hoja 1",
            archivo=ARCHIVO,
            solicitante="persona@example.test",
        )

    assert fake_bq.transactions == []


def test_falla_de_bigquery_borra_objeto_subido(fake_bq):
    fake_bq.transaction_error = RuntimeError("bigquery unavailable")
    storage = FakeStorage()

    with pytest.raises(RuntimeError, match="bigquery unavailable"):
        _service(fake_bq, storage).crear_solicitud(
            nombre_envio="ENVIO_2026",
            nombre_template="Template uno",
            area="CRM",
            mid_id="520000687",
            sheet_name="Hoja 1",
            archivo=ARCHIVO,
            solicitante="persona@example.test",
        )

    assert len(storage.uploads) == 1
    assert storage.deleted == [storage.uploads[0][0]]


def test_falla_de_compensacion_se_informa(fake_bq):
    fake_bq.transaction_error = RuntimeError("bigquery unavailable")
    storage = FakeStorage()
    storage.fail_delete = True

    with pytest.raises(EnvioCompensacionError, match="no se pudo completar la limpieza"):
        _service(fake_bq, storage).crear_solicitud(
            nombre_envio="ENVIO_2026",
            nombre_template="Template uno",
            area="CRM",
            mid_id="520000687",
            sheet_name="Hoja 1",
            archivo=ARCHIVO,
            solicitante="persona@example.test",
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("area", "Otra", "área válida"),
        ("mid_id", "999", "MID activo"),
    ],
)
def test_rechaza_catalogos_no_permitidos(fake_bq, field, value, message):
    values = {
        "nombre_envio": "ENVIO_2026",
        "nombre_template": "Template uno",
        "area": "CRM",
        "mid_id": "520000687",
        "sheet_name": "Hoja 1",
        "archivo": ARCHIVO,
        "solicitante": "persona@example.test",
    }
    values[field] = value

    with pytest.raises(ValueError, match=message):
        _service(fake_bq, FakeStorage()).crear_solicitud(**values)

    assert fake_bq.queries == []
