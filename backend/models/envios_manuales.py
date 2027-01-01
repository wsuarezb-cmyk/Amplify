from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator


class MidOption(BaseModel):
    nombre_mid: str
    mid_id: str
    pais: str


class EnviosCatalogosResponse(BaseModel):
    areas: list[str]
    mids: list[MidOption]
    paises: list[str]


class EnvioSolicitudResponse(BaseModel):
    request_id: str
    estado: str
    created_at: datetime
    existente: bool = False


class EnvioEstadoEvent(BaseModel):
    estado: str
    ts: datetime | None = None
    detalle: str | None = None
    decision_manual: Literal["APROBAR", "RECHAZAR"] | None = None


class EnvioSolicitudListItem(BaseModel):
    request_id: str
    nombre_envio: str | None = None
    area: str | None = None
    pais: str | None = None
    mid: str | None = None
    created_at: datetime
    estado: str | None = None
    estado_ts: datetime | None = None
    decision_manual: Literal["APROBAR", "RECHAZAR"] | None = None


class EnviosSolicitudesResponse(BaseModel):
    items: list[EnvioSolicitudListItem]
    has_more: bool


class EnvioSolicitudDetalle(EnvioSolicitudListItem):
    eventos: list[EnvioEstadoEvent]
    puede_decidir: bool = False
    puede_descargar_de: bool = False


class EnvioDecisionRequest(BaseModel):
    accion: Literal["APROBAR", "RECHAZAR"]
    motivo: str
    estado_esperado: str
    ts_esperado: str

    @field_validator("motivo")
    @classmethod
    def validar_motivo(cls, value: str) -> str:
        motivo = value.strip()
        if "\n" in motivo or "\r" in motivo:
            raise ValueError("El motivo no puede contener saltos de línea.")
        if len(motivo) > 500:
            raise ValueError("El motivo no puede superar 500 caracteres.")
        if len("".join(motivo.split())) < 10:
            raise ValueError("El motivo debe tener al menos 10 caracteres sin contar espacios.")
        return motivo

    @field_validator("ts_esperado")
    @classmethod
    def validar_ts_esperado(cls, value: str) -> str:
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("El timestamp esperado no es válido.") from exc
        if timestamp.tzinfo is None:
            raise ValueError("El timestamp esperado debe incluir zona horaria.")
        return value


class EnvioDecisionResponse(BaseModel):
    request_id: str
    estado: str
