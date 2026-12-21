from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from backend.services.envios_manuales.archivo import validar_archivo_xlsx


def _xlsx_bytes(extra_files=None):
    files = {
        "[Content_Types].xml": b"<Types/>",
        "xl/workbook.xml": b"<workbook/>",
    }
    files.update(extra_files or {})
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


def test_acepta_xlsx_y_sanitiza_ruta_del_nombre():
    content = _xlsx_bytes()

    result = validar_archivo_xlsx(r"C:\fakepath\envio.xlsx", content, 1024)

    assert result.nombre_archivo == "envio.xlsx"
    assert result.contenido == content
    assert result.file_hash


@pytest.mark.parametrize(
    ("filename", "content", "limit", "message"),
    [
        ("envio.xlsm", _xlsx_bytes(), 1024, "extensión .xlsx"),
        ("envio.xlsx", b"", 1024, "vacío"),
        ("envio.xlsx", b"no es zip", 1024, "firma"),
        ("envio.xlsx", b"PKbroken", 1024, "Excel .xlsx válido"),
        ("envio.xlsx", _xlsx_bytes(), 10, "tamaño máximo"),
        (
            "envio.xlsx",
            _xlsx_bytes({"xl/vbaProject.bin": b"macro"}),
            1024,
            "macros",
        ),
    ],
)
def test_rechaza_archivos_invalidos(filename, content, limit, message):
    with pytest.raises(ValueError, match=message):
        validar_archivo_xlsx(filename, content, limit)


def test_rechaza_zip_sin_workbook():
    invalid_content = BytesIO()
    with ZipFile(invalid_content, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>")

    with pytest.raises(ValueError, match="libro Excel válido"):
        validar_archivo_xlsx("envio.xlsx", invalid_content.getvalue(), 1024)


def test_rechaza_zip_bomb_por_tamano_descomprimido():
    content = _xlsx_bytes({"xl/sharedStrings.xml": b"A" * 20000})

    with pytest.raises(ValueError, match="descomprimido"):
        validar_archivo_xlsx("envio.xlsx", content, 1024)
