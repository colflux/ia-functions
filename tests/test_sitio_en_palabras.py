"""El número de un sitio dicho en palabras encuentra el sitio; un nombre con un número, no se toca."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("httpx")

from mcp_server import backend_client  # noqa: E402
from mcp_server.tools.datos import consultar_datos_campo  # noqa: E402
from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion  # noqa: E402
from mcp_server.tools.mediciones_gei import consultar_mediciones  # noqa: E402
from mcp_server.tools.sitios import listar_sitios  # noqa: E402
from tests import doble_backend  # noqa: E402

ESCRITURAS = ["ciento cinco", "sitio ciento cinco", "Sitio Ciento Cinco", "número ciento cinco",
              "NUMERO CIENTO CINCO", "sitio número ciento cinco", "  ciéntó   cinco  "]


@pytest.fixture(autouse=True)
def backend(monkeypatch):
    monkeypatch.setattr(backend_client, "BACKEND_API_BASE_URL", doble_backend.BASE)
    return doble_backend.instalar(monkeypatch)


@pytest.mark.parametrize("sitio", ESCRITURAS)
def test_las_cinco_herramientas_encuentran_el_sitio(sitio):
    assert [s["id"] for s in listar_sitios(filtro=sitio)["sitios"]] == [105]
    assert consultar_mediciones(sitio=sitio)["ambito"] == "sitio Calostros"
    assert consultar_promedio(variable="CO2", sitio=sitio)["sitio"] == "Calostros"
    assert consultar_ultima_medicion(variable="CO2", sitio=sitio)["sitio"] == "Calostros"
    assert consultar_datos_campo(tipo="clima", proyecto="Proyecto Ejemplo", sitio=sitio)["sitio"] == "Calostros"


@pytest.mark.parametrize("texto,numero", [
    ("cero", 0), ("uno", 1), ("dieciséis", 16), ("veintidós", 22), ("treinta", 30),
    ("treinta y uno", 31), ("cien", 100), ("ciento dieciocho", 118), ("doscientos", 200),
    ("doscientos cincuenta y cuatro", 254), ("mil", 1000), ("mil cinco", 1005),
    ("veintiún mil uno", 21001),
])
def test_numeros_en_palabras(texto, numero):
    from mcp_server.texto import en_cifras
    assert en_cifras(texto) == str(numero)


@pytest.mark.parametrize("texto", [
    "Tres Esquinas", "sitio Tres Esquinas", "Dos Quebradas", "Calostros", "Parcela dos", "cinco ciento",
    "ciento", "un mil", "treinta cinco", "ciento cinco y", "sitio", "número", "105", "sitio 105",
    "Parcela 2", "", None,
])
def test_lo_demas_vuelve_tal_cual(texto):
    from mcp_server.texto import en_cifras
    assert en_cifras(texto) is texto


@pytest.mark.parametrize("sitio", ["105", "sitio 105", "Calostros", "calostros"])
def test_nombres_y_cifras_siguen_igual(sitio):
    assert consultar_mediciones(sitio=sitio)["ambito"] == "sitio Calostros"
    assert consultar_promedio(variable="CO2", sitio=sitio)["sitio"] == "Calostros"


def test_un_numero_sin_sitio_no_encuentra_nada():
    assert "error" in consultar_mediciones(sitio="novecientos")
    assert listar_sitios(filtro="novecientos")["sin_resultados"]


@pytest.mark.parametrize("texto", [
    "sitio" + " " * 32000 + ")", "el sitio número" + " " * 32000 + "(", "id" + " \t\n" * 11000 + ")",
    "sitio" + " " * 32000 + "x", "105" + " " * 32000 + "x", "5 " + "(" * 32000 + "x", "el" + " " * 32000 + "x",
    "sitio n" + " " * 32000 + "x", "uno " * 8000,
], ids=["cierra", "abre", "saltos", "letra", "cifras", "parentesis", "el", "n", "palabras"])
def test_un_texto_largo_se_lee_pronto(texto):
    from mcp_server.texto import en_cifras
    for leer in (en_cifras, backend_client.numero_de_sitio):
        antes = time.perf_counter()
        leer(texto)
        assert time.perf_counter() - antes < 0.2
