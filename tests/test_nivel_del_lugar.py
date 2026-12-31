"""«¿Hay metano en Monquetiva?»: el modelo la pedía como municipio y es una vereda. Contestaba que no hay mediciones."""
import pytest

from mcp_server import backend_client
from mcp_server.geografia import en_su_nivel
from mcp_server.tools import mediciones, mediciones_gei, sitios

SITIOS = [
    {"id": 105, "nombre": "Sitio 105", "vereda": "MONQUETIVA", "municipio": "GUATAVITA", "departamento": "Cundinamarca",
     "latitud": 4.9, "longitud": -73.8},
    {"id": 700, "nombre": "Palacios", "vereda": "Mundo Nuevo", "municipio": "LA CALERA", "departamento": "Cundinamarca",
     "latitud": 4.6, "longitud": -73.8},
]
# Solo los lugares con mediciones: Mundo Nuevo no sale.
CON_MEDICIONES = [{"vereda": "MONQUETIVA", "vereda_id": 7, "municipio": "GUATAVITA", "municipio_id": 3,
                   "departamento": "Cundinamarca", "departamento_id": 1}]


@pytest.fixture(autouse=True)
def plataforma(monkeypatch):
    monkeypatch.setattr(backend_client, "get_sitios", lambda filtro=None: list(SITIOS))
    monkeypatch.setattr(backend_client, "get_geo_ids", lambda: list(CON_MEDICIONES))


@pytest.mark.parametrize("pedido,resuelto", [
    (("", "Monquetiva", ""), ("Monquetiva", "", "")),
    (("Guatavita", "", ""), ("", "Guatavita", "")),
    (("", "Cundinamarca", ""), ("", "", "Cundinamarca")),
    (("", "mundo nuevo", ""), ("mundo nuevo", "", "")),                       # sin mediciones, pero con sitios
    (("Monquetiva", "Monquetiva", ""), ("Monquetiva", "", "")),
    (("Monquetiva", "Guatavita", "Cundinamarca"), ("Monquetiva", "Guatavita", "Cundinamarca")),
    (("", "Guata", ""), ("", "Guata", "")),                                   # parecido en su nivel: no se toca
    (("", "Bogotá", ""), ("", "Bogotá", "")),                                 # no existe: que lo diga la herramienta
    (("Mundo Nuevo", "Monquetiva", ""), ("Mundo Nuevo", "Monquetiva", "")),   # su nivel ya trae otro nombre
    (("", "", ""), ("", "", "")),
    ((None, None, None), ("", "", "")),
])
def test_cada_nombre_va_a_su_nivel(pedido, resuelto):
    assert en_su_nivel(*pedido) == resuelto


def test_si_estan_bien_no_consulta_nada_mas(monkeypatch):
    monkeypatch.setattr(backend_client, "get_geo_ids", lambda: pytest.fail("consulta de más"))
    en_su_nivel("Monquetiva", "Guatavita", "")


def test_listar_sitios_encuentra_la_vereda_pedida_como_municipio(monkeypatch):
    monkeypatch.setattr(sitios, "_ids_con_mediciones", lambda *a: {105})
    assert [s["id"] for s in sitios.listar_sitios(municipio="Monquetiva")["sitios"]] == [105]
    assert sitios.listar_sitios(municipio="Bogotá")["sin_resultados"]


def test_las_mediciones_se_piden_con_la_vereda(monkeypatch):
    pedidos = []

    def get_mediciones(**params):
        pedidos.append(params)
        return []
    monkeypatch.setattr(backend_client, "get_mediciones", get_mediciones)
    mediciones_gei.consultar_mediciones(gas="CH4", municipio="Monquetiva")
    assert pedidos[0]["vereda"] == 7 and not pedidos[0].get("municipio")


def test_el_promedio_se_pide_con_la_vereda(monkeypatch):
    lugares = []
    monkeypatch.setattr(mediciones, "_por_unidad", lambda gas, desde, hasta, sitio_id=None, **lugar: lugares.append(lugar) or [])
    monkeypatch.setattr(backend_client, "get_resumen", lambda *a, **k: {"features": []})
    mediciones.consultar_promedio(variable="CH4", municipio="Monquetiva")
    assert lugares == [{"vereda": 7}]
