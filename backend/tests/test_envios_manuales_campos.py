import pytest

from backend.services.envios_manuales.campos import validar_nombre_envio


@pytest.mark.parametrize("value", ["Envio-01", "envio_2026", "A" * 64])
def test_acepta_nombre_envio_con_caracteres_permitidos(value):
    assert validar_nombre_envio(value, 64) == value


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "obligatorio"),
        ("envio con espacio", "solo puede contener"),
        ("envio.csv", "solo puede contener"),
        ("A" * 65, "no puede superar 64"),
        ("envío", "solo puede contener"),
    ],
)
def test_rechaza_nombre_envio_invalido(value, message):
    with pytest.raises(ValueError, match=message):
        validar_nombre_envio(value, 64)
