from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from zipfile import BadZipFile, ZipFile


_MAX_UNCOMPRESSED_MULTIPLIER = 10
_MAX_FILENAME_LENGTH = 255


@dataclass(frozen=True)
class ArchivoXlsxValidado:
    nombre_archivo: str
    contenido: bytes
    file_hash: str


def _sanitize_filename(filename: str) -> str:
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(
        character
        for character in basename
        if character >= " " and character != "\x7f"
    )[:_MAX_FILENAME_LENGTH]


def validar_archivo_xlsx(
    filename: str,
    content: bytes,
    max_file_bytes: int,
) -> ArchivoXlsxValidado:
    safe_filename = _sanitize_filename(filename)
    if not safe_filename.lower().endswith(".xlsx"):
        raise ValueError("El archivo debe tener extensión .xlsx.")
    if not content:
        raise ValueError("El archivo está vacío.")
    if len(content) > max_file_bytes:
        raise ValueError(
            f"El archivo supera el tamaño máximo permitido de "
            f"{max_file_bytes // (1024 * 1024)} MB."
        )
    if not content.startswith(b"PK"):
        raise ValueError("El archivo no tiene una firma de Excel válida.")

    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            names = {entry.filename.lower() for entry in entries}
            if any(name.endswith("vbaproject.bin") for name in names):
                raise ValueError("No se permiten archivos Excel con macros.")
            if "xl/workbook.xml" not in names:
                raise ValueError("El archivo no contiene un libro Excel válido.")
            max_uncompressed_bytes = max_file_bytes * _MAX_UNCOMPRESSED_MULTIPLIER
            if sum(entry.file_size for entry in entries) > max_uncompressed_bytes:
                raise ValueError("El contenido descomprimido del archivo es demasiado grande.")
    except BadZipFile as exc:
        raise ValueError("El archivo no es un Excel .xlsx válido.") from exc

    return ArchivoXlsxValidado(
        nombre_archivo=safe_filename,
        contenido=content,
        file_hash=sha256(content).hexdigest(),
    )
