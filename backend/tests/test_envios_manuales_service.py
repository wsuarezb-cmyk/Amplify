from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.models.envios_manuales import EnvioSolicitudResponse
from backend.models.envios_manuales import (
    EnvioEstadoEvent,
    EnvioSolicitudDetalle,
    EnvioSolicitudListItem,
    EnviosSolicitudesResponse,
)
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


def test_listar_solicitudes_filtra_por_solicitante_y_pagina():
    created_at = datetime(2026, 12, 21, tzinfo=timezone.utc)
    fake_bq = FakeBQ([[
        {
            "request_id": "REQ_20261221_A1B2C3D4",
            "nombre_envio": "ENVIO_2026",
            "area": "CRM",
            "pais": "CL",
            "mid": "520000687",
            "created_at": created_at,
            "estado": "RECIBIDO",
            "estado_ts": created_at,
        },
        {"request_id": "REQ_20261220_E5F6A7B8"},
    ]])

    result = _service(fake_bq).listar_solicitudes(
        solicitante="persona@example.test",
        limit=1,
        offset=0,
    )

    assert result == EnviosSolicitudesResponse(
        items=[
            EnvioSolicitudListItem(
                request_id="REQ_20261221_A1B2C3D4",
                nombre_envio="ENVIO_2026",
                area="CRM",
                pais="CL",
                mid="520000687",
                created_at=created_at,
                estado="RECIBIDO",
                estado_ts=created_at,
            )
        ],
        has_more=True,
    )
    query, params = fake_bq.queries[0]
    assert "WHERE s.solicitante = @solicitante" in query
    assert "ROW_NUMBER() OVER (PARTITION BY request_id ORDER BY ts DESC)" in query
    assert "LIMIT @limit OFFSET @offset" in query
    assert "persona@example.test" not in query
    assert param_values(params, "solicitante") == "persona@example.test"
    assert param_values(params, "limit") == 2
    assert param_values(params, "offset") == 0


def test_listar_solicitudes_por_decidir_filtra_ultimos_estados():
    created_at = datetime(2026, 12, 21, tzinfo=timezone.utc)
    fake_bq = FakeBQ([[
        {
            "request_id": "REQ_20261221_A1B2C3D4",
            "nombre_envio": "ENVIO_QA",
            "area": "CRM",
            "pais": "CL",
            "mid": "520000687",
            "created_at": created_at,
            "estado": "QA_ERROR",
            "estado_ts": created_at,
            "estado_detalle": "Filas: 10",
        },
    ]])

    result = _service(fake_bq).listar_solicitudes_por_decidir(limit=25, offset=0)

    assert result.items[0].estado == "QA_ERROR"
    query, params = fake_bq.queries[0]
    assert "ROW_NUMBER() OVER (PARTITION BY request_id ORDER BY ts DESC)" in query
    assert "e.estado IN ('QA_ERROR', 'QA_ALERTA')" in query
    assert "Aprobado manualmente por" in query
    assert param_values(params, "limit") == 26
    assert param_values(params, "offset") == 0


def test_obtener_solicitud_filtra_por_solicitante_y_retorna_timeline():
    created_at = datetime(2026, 12, 20, tzinfo=timezone.utc)
    status_time = datetime(2026, 12, 21, tzinfo=timezone.utc)
    fake_bq = FakeBQ([[
        {
            "request_id": "REQ_20261220_A1B2C3D4",
            "nombre_envio": "ENVIO_2026",
            "area": "CRM",
            "pais": "CL",
            "mid": "520000687",
            "created_at": created_at,
            "estado": "RECIBIDO",
            "estado_ts": created_at,
        },
        {
            "request_id": "REQ_20261220_A1B2C3D4",
            "nombre_envio": "ENVIO_2026",
            "area": "CRM",
            "pais": "CL",
            "mid": "520000687",
            "created_at": created_at,
            "estado": "CARGADO",
            "estado_ts": status_time,
            "evento_detalle": "Archivo cargado correctamente",
        },
    ]])

    result = _service(fake_bq).obtener_solicitud(
        request_id="REQ_20261220_A1B2C3D4",
        solicitante="persona@example.test",
    )

    assert result == EnvioSolicitudDetalle(
        request_id="REQ_20261220_A1B2C3D4",
        nombre_envio="ENVIO_2026",
        area="CRM",
        pais="CL",
        mid="520000687",
        created_at=created_at,
        estado="CARGADO",
        estado_ts=status_time,
        eventos=[
            EnvioEstadoEvent(estado="RECIBIDO", ts=created_at),
            EnvioEstadoEvent(
                estado="CARGADO",
                ts=status_time,
                detalle="Archivo cargado correctamente",
            ),
        ],
    )
    query, params = fake_bq.queries[0]
    assert "s.request_id = @request_id" in query
    assert "s.solicitante = @solicitante" in query
    assert "b.detalle AS evento_detalle" in query
    assert "persona@example.test" not in query
    assert param_values(params, "request_id") == "REQ_20261220_A1B2C3D4"
    assert param_values(params, "solicitante") == "persona@example.test"
    assert param_values(params, "ver_todas") is False


def test_obtener_solicitud_admin_detecta_aprobacion_manual():
    created_at = datetime(2026, 12, 22, tzinfo=timezone.utc)
    fake_bq = FakeBQ([[
        {
            "request_id": "REQ_20261222_A1B2C3D4",
            "nombre_envio": "ENVIO_QA",
            "created_at": created_at,
            "estado": "QA_ALERTA",
            "estado_ts": created_at,
            "evento_detalle": "Aprobado manualmente por admin: revisión completa",
        },
    ]])

    result = _service(fake_bq).obtener_solicitud(
        request_id="REQ_20261222_A1B2C3D4",
        solicitante="admin@example.test",
        ver_todas=True,
        es_admin=True,
    )

    assert result.puede_decidir is False
    assert result.decision_manual == "APROBAR"
    assert result.eventos[0].decision_manual == "APROBAR"


def test_registrar_decision_inserta_evento_append_only_con_identidad_iap():
    fake_bq = FakeBQ()
    expected_ts = "2026-12-22T10:11:12.123456Z"

    affected = _service(fake_bq).registrar_decision(
        request_id="REQ_20261222_A1B2C3D4",
        accion="APROBAR",
        motivo="Revisado por el equipo de calidad",
        estado_esperado="QA_ERROR",
        ts_esperado=expected_ts,
        usuario_email="admin.usuario@example.test",
    )

    assert affected == 1
    query, params = fake_bq.dml_queries[0]
    assert query.lstrip().startswith("INSERT INTO")
    assert "u.ts = @ts_esperado" in query
    assert "u.estado IN ('QA_ERROR', 'QA_ALERTA')" in query
    assert "UPDATE" not in query and "DELETE" not in query
    assert param_values(params, "estado_nuevo") == "QA_ALERTA"
    assert param_values(params, "detalle") == (
        "Aprobado manualmente por admin.usuario: Revisado por el equipo de calidad"
    )
    assert param_values(params, "request_id") == "REQ_20261222_A1B2C3D4"
    assert param_values(params, "estado_esperado") == "QA_ERROR"
    assert param_values(params, "ts_esperado").isoformat() == "2026-12-22T10:11:12.123456+00:00"


def test_registrar_decision_devuelve_cero_si_cambio_el_estado():
    fake_bq = FakeBQ()
    fake_bq.dml_result = 0

    affected = _service(fake_bq).registrar_decision(
        request_id="REQ_20261222_A1B2C3D4",
        accion="RECHAZAR",
        motivo="No cumple las condiciones definidas",
        estado_esperado="QA_ALERTA",
        ts_esperado="2026-12-22T10:11:12Z",
        usuario_email="admin@example.test",
    )

    assert affected == 0
    assert param_values(fake_bq.dml_queries[0][1], "estado_nuevo") == "RECHAZADO"


def test_obtener_solicitud_enmascara_correos_y_limita_detalle():
    created_at = datetime(2026, 12, 21, tzinfo=timezone.utc)
    detalle = f"Contacto: persona.apellido@example.test {'x' * 1100}"
    fake_bq = FakeBQ([[
        {
            "request_id": "REQ_20261221_A1B2C3D4",
            "nombre_envio": "ENVIO_2026",
            "area": "CRM",
            "pais": "CL",
            "mid": "520000687",
            "created_at": created_at,
            "estado": "QA_ERROR",
            "estado_ts": created_at,
            "evento_detalle": detalle,
        },
    ]])

    result = _service(fake_bq).obtener_solicitud(
        request_id="REQ_20261221_A1B2C3D4",
        solicitante="persona@example.test",
    )

    sanitized = result.eventos[0].detalle
    assert "persona.apellido@example.test" not in sanitized
    assert "•••@example.test" in sanitized
    assert len(sanitized) == 1000


def test_obtener_solicitud_no_devuelve_una_solicitud_ajena():
    fake_bq = FakeBQ([[]])

    result = _service(fake_bq).obtener_solicitud(
        request_id="REQ_20261220_A1B2C3D4",
        solicitante="persona@example.test",
    )

    assert result is None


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


class DownloadStorage(FakeStorage):
    def __init__(self, content):
        super().__init__()
        self.content = content
        self.requested = []

    def download_bytes(self, path):
        self.requested.append(path)
        return self.content


def test_data_extension_se_lee_de_la_ruta_acordada():
    storage = DownloadStorage(b"contenido-de")

    result = _service(FakeBQ([]), storage).descargar_data_extension(
        request_id="REQ_20261222_A1B2C3D4",
        nombre_envio="ENVIO_2026",
    )

    assert result == ("DE_ENVIO_2026.xlsx", b"contenido-de")
    assert storage.requested == [
        "solicitudes/REQ_20261222_A1B2C3D4/salida/DE_ENVIO_2026.xlsx"
    ]


@pytest.mark.parametrize("nombre", [None, "", "../otro", 'a"b', "a\r\nb"])
def test_data_extension_no_usa_nombres_inseguros(nombre):
    storage = DownloadStorage(b"contenido-de")

    result = _service(FakeBQ([]), storage).descargar_data_extension(
        request_id="REQ_20261222_A1B2C3D4",
        nombre_envio=nombre,
    )

    assert result is None
    assert storage.requested == []


@pytest.mark.parametrize(
    ("estados", "esperado"),
    [(["QA_ALERTA", "SUBIDO"], True), (["SUBIDO", "ERROR_ENVIO"], False)],
)
def test_data_extension_solo_disponible_si_ultimo_estado_es_subido(estados, esperado):
    rows = [
        {
            "request_id": "REQ_20261222_A1B2C3D4",
            "created_at": datetime(2026, 12, 22, tzinfo=timezone.utc),
            "estado": estado,
            "estado_ts": datetime(2026, 12, 22, hora, tzinfo=timezone.utc),
        }
        for hora, estado in enumerate(estados)
    ]

    result = _service(FakeBQ([rows])).obtener_solicitud(
        request_id="REQ_20261222_A1B2C3D4",
        solicitante="persona@example.test",
    )

    assert result.puede_descargar_de is esperado
