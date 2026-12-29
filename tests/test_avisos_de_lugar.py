"""El ajuste `avisos_de_lugar`: lo que el modelo lee de los lugares, corregido por código.

Sin red, base de datos ni modelos. Los resultados salen de las herramientas de verdad de mcp_server
sobre un backend de mentira, con nombres inventados."""

import copy
import shutil
from pathlib import Path

import pytest
import test_motor_arquitectura as motor
import test_orquestador_caracterizacion as car
import test_varios_agentes as varios
import yaml

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.arquitectura.definicion import ErrorArquitectura
from app.domain.services.piezas.avisos_de_lugar import AvisosDeLugar

AVISOS = {"avisos_de_lugar": {"proyectos": ["SWAMP", "IDEAM"]}}
COMPACTOS = {"resultados_compactos": {"max_sitios": 8, "max_filas": 5}}
dice, pide = car.dice, car.pide
pieza = AvisosDeLugar(["SWAMP", "IDEAM"])


def sitio(n, nombre, municipio=None, departamento=None, vereda=None):
    return {"id": n, "nombre": nombre, "municipio": municipio, "departamento": departamento, "vereda": vereda,
            "latitud": None, "longitud": None}


def calostros(cuantos=13):
    """Los 3 primeros tienen municipio; los demás son series sin él."""
    return [sitio(n, f"Calostros {n}", *(("Villa Inventada", "Depto A") if n <= 3 else ()))
            for n in range(1, cuantos + 1)]


@pytest.fixture
def backend(monkeypatch):
    """Las herramientas de verdad sobre los sitios que se pongan en la lista que devuelve."""
    from mcp_server import backend_client, geografia
    sitios = []

    def get_sitios(filtro=None):
        return [s for s in sitios if not filtro or geografia.normalizar(filtro) in geografia.normalizar(
            f"{s['nombre']} {s['vereda'] or ''} {s['municipio'] or ''}")]

    monkeypatch.setattr(backend_client, "get_sitios", get_sitios)
    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **__: {
        "features": [{"properties": {"id": s["id"], "promedio": 1.0}} for s in sitios]})
    monkeypatch.setattr(backend_client, "get_geo_ids", lambda: [
        {c: s[c] for c in ("vereda", "municipio", "departamento")} for s in sitios])
    monkeypatch.setattr(backend_client, "get_proyectos", lambda: [{"id": 3, "nombre": "SWAMP"}, {"id": 9, "nombre": "IDEAM"}])
    monkeypatch.setattr(backend_client, "get_mediciones", lambda **_: [])
    return sitios


def buscar(**argumentos):
    from mcp_server.tools.sitios import listar_sitios
    resultado = listar_sitios(**argumentos)
    intacto = copy.deepcopy(resultado)
    ajustado = pieza.ajustar("listar_sitios", resultado, argumentos)
    assert resultado == intacto  # el que recibe no se modifica
    return ajustado


# ── nombres repetidos ──────────────────────────────────────────────────────

def test_cuenta_todos_los_registros_del_nombre(backend):
    backend += calostros()
    aviso = buscar(filtro="calostros", limite=50)["registros_con_ese_nombre"]
    assert (aviso["total"], aviso["contados"], aviso["sin_municipio"]) == (13, 13, 10)
    assert aviso["municipios"] == [{"municipio": "Villa Inventada", "departamento": "Depto A", "registros": 3}]
    assert "no los llames duplicados" in aviso["nota"] and "solo entregó" not in aviso["nota"]


def test_si_la_herramienta_entrego_una_parte_usa_su_total_y_lo_dice(backend):
    backend += calostros(58)
    aviso = buscar(filtro="Calostros")["registros_con_ese_nombre"]
    assert (aviso["total"], aviso["contados"], aviso["sin_municipio"]) == (58, 10, 7)
    assert "encontró 58 registros, pero esta consulta solo entregó 10" in aviso["nota"]


@pytest.mark.parametrize("filtro,sitios", [
    ("Calostros", [sitio(1, "Calostros", "M")]),                        # uno solo
    ("Villa", [sitio(1, "Alfa", "Villa"), sitio(2, "Beta", "Villa")]),  # es el municipio, no el nombre
    # El nombre que el servidor le pone al que no tiene repite el municipio.
    ("Villa", [sitio(1, "Sitio 1 (Villa)", "Villa"), sitio(2, "Sitio 2 (Villa)", "Villa")]),
    ("2", [sitio(2, "Parcela 2"), sitio(3, "Parcela 22")]),
])
def test_sin_nombres_repetidos_no_hay_aviso(backend, filtro, sitios):
    backend += sitios
    assert "registros_con_ese_nombre" not in buscar(filtro=filtro)


# ── «sin dato» ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("nivel,argumentos,campo,sueltos", [
    ("departamento", {}, "sin_departamento_registrado",
     [sitio(2, "b", "M1", None, "V1"), sitio(3, "c", "M1", "Depto B", "V2")]),
    ("municipio", {"departamento": "Depto A"}, "sin_municipio_registrado",
     [sitio(2, "b", None, "Depto A", "V1"), sitio(3, "c", "M2", "Depto A", "V2")]),
    ("vereda", {"municipio": "M1", "limite": 1}, "sin_vereda_registrada",
     [sitio(2, "b", "M1", "Depto A", None), sitio(3, "c", "M1", "Depto A", "V2")]),
])
def test_sin_dato_sale_de_la_lista_y_los_totales_cuadran(backend, nivel, argumentos, campo, sueltos):
    backend += [sitio(1, "a", "M1", "Depto A", "V1"), *sueltos]
    resultado = buscar(**argumentos)
    assert resultado["nivel"] == nivel
    assert "sin dato" not in [g["nombre"] for g in resultado["elige_uno_de"]]
    aparte = resultado[campo]
    assert aparte["sitios"] == 1 and aparte["con_mediciones"] == 1 and f"no son un {nivel}" in aparte["nota"]
    assert sum(g["sitios"] for g in resultado["elige_uno_de"]) + aparte["sitios"] == resultado["total_sitios"]


def test_sin_dato_en_un_promedio_agrupado_por_departamento():
    resultado = {"agrupado_por": "departamento", "grupos": [{"nombre": "Depto A", "n": 3, "promedio": 1},
                                                           {"nombre": None, "n": 2, "promedio": 5}]}
    ajustado = pieza.ajustar("consultar_promedio", resultado, {})
    assert [g["nombre"] for g in ajustado["grupos"]] == ["Depto A"]
    assert ajustado["sin_departamento_registrado"]["n"] == 2


# ── un proyecto buscado como sitio ─────────────────────────────────────────

def _herramientas():
    from mcp_server.tools.datos import consultar_datos_campo
    from mcp_server.tools.mediciones import consultar_promedio, consultar_ultima_medicion
    from mcp_server.tools.mediciones_gei import consultar_mediciones
    from mcp_server.tools.sitios import listar_sitios
    return {f.__name__: f for f in (consultar_datos_campo, consultar_promedio, consultar_ultima_medicion,
                                    consultar_mediciones, listar_sitios)}


@pytest.mark.parametrize("herramienta,argumentos,proyecto", [
    ("listar_sitios", {"filtro": "SWAMP"}, "SWAMP"),
    ("listar_sitios", {"municipio": "proyecto swamp"}, "SWAMP"),
    ("consultar_mediciones", {"gas": "CO2", "sitio": "SWAMP", "desde": "2023-01-01", "hasta": "2023-12-31"}, "SWAMP"),
    ("consultar_mediciones", {"gas": "CO2", "vereda": "IDEAM"}, "IDEAM"),
    ("consultar_promedio", {"variable": "CO2", "sitio": "IDEAM"}, "IDEAM"),
    ("consultar_ultima_medicion", {"variable": "CO2", "sitio": "SWAMP"}, "SWAMP"),
    ("consultar_datos_campo", {"tipo": "clima", "proyecto": "SWAMP", "sitio": "IDEAM", "fecha": "2023"}, "IDEAM"),
])
def test_un_proyecto_como_sitio_recibe_la_consulta_correcta(backend, herramienta, argumentos, proyecto):
    backend += [sitio(1, "Alfa", "M", "D", "V")]
    resultado = _herramientas()[herramienta](**argumentos)
    aviso = pieza.ajustar(herramienta, resultado, argumentos)["aviso_proyecto"]
    assert f"«{proyecto}» es un proyecto" in aviso
    assert f"consultar_datos_campo con proyecto='{proyecto}'" in aviso and "tipo='clima'" in aviso
    assert ("fecha='2023'" in aviso) == bool({"desde", "fecha"} & set(argumentos))


@pytest.mark.parametrize("nombre", ["Parcela SWAMP", "SWAMP 2"])
@pytest.mark.parametrize("herramienta", ["listar_sitios", "consultar_mediciones"])
def test_un_sitio_real_con_el_nombre_del_proyecto_no_lo_dispara(backend, nombre, herramienta):
    backend += [sitio(1, nombre, "M", "D")]
    for buscado in ("SWAMP", nombre):
        argumentos = {"filtro" if herramienta == "listar_sitios" else "sitio": buscado}
        resultado = _herramientas()[herramienta](**argumentos)
        assert "aviso_proyecto" not in pieza.ajustar(herramienta, resultado, argumentos)


@pytest.mark.parametrize("argumentos,resultado", [
    ({"sitio": "Otro lugar"}, {"error": "Ningún sitio coincide con Otro lugar"}),
    ({"sitio": "Parcela SWAMP"}, {"error": "Ningún sitio coincide con Parcela SWAMP"}),
    ({"sitio": "SWAMP"}, {"error": "'SWAMP' coincide con varios sitios.", "candidatos": []}),
    ({"sitio": "SWAMP"}, {"sin_datos": True}),
])
def test_solo_avisa_si_se_busco_el_proyecto_y_no_existe(argumentos, resultado):
    assert pieza.ajustar("consultar_mediciones", resultado, argumentos) == resultado


# ── en la definición y en el motor ─────────────────────────────────────────

def _con(*ajustes):
    def cambio(d):
        d["agentes"]["general"]["ajustes"] = list(ajustes)
    return motor.definir(cambio)


def _vistos(llamada):
    return {m.tool_name: m.tool_result for m in llamada["mensajes"] if m.role == "tool"}


def test_con_resultados_compactos_cuenta_antes_del_recorte(backend):
    from mcp_server.tools.sitios import listar_sitios
    backend += calostros()
    argumentos = {"filtro": "Calostros", "limite": 50}
    modelo = motor.Modelo(pide(("listar_sitios", argumentos)), dice("Hay 13."))
    bot, _, _ = motor.armar(_con(AVISOS, COMPACTOS), modelo, {"listar_sitios": listar_sitios(**argumentos)})
    bot.respond("¿dónde queda Calostros?", "ana")
    visto = _vistos(modelo.llamadas[1])["listar_sitios"]
    assert len(visto["sitios"]) == 8 and visto["registros_con_ese_nombre"]["contados"] == 13


def test_en_un_agente_de_una_mixta():
    nada = {"sin_resultados": True, "mensaje": "Nada."}
    caso = varios.Caso(
        definicion=varios.definir(cambiar=lambda d: d["agentes"]["datos"].update(ajustes=[AVISOS, COMPACTOS])),
        resultados={"listar_sitios": nada, "buscar_documentos": {"resultados": []}},
        datos=varios.Modelo(pide(("listar_sitios", {"filtro": "SWAMP"})), varios.hallazgos()),
        documentos=varios.Modelo(pide(("buscar_documentos", {"texto": "x"})), varios.hallazgos()),
        union=varios.Modelo(dice("Es un proyecto.")))
    caso.preguntar()
    assert "es un proyecto" in _vistos(caso.modelos["datos"].llamadas[1])["listar_sitios"]["aviso_proyecto"]


@pytest.fixture
def cargar(tmp_path):
    def cargar(*ajustes):
        from app import arquitecturas
        carpeta = tmp_path / "arquitecturas"
        shutil.copytree(Path(arquitecturas.__file__).parent, carpeta, dirs_exist_ok=True)
        datos = yaml.safe_load((carpeta / "actual.yaml").read_text(encoding="utf-8"))
        datos["agentes"]["general"]["ajustes"] = list(ajustes)
        (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
        return cargar_arquitectura("actual", carpeta).agentes["general"].ajustes
    return cargar


def test_los_proyectos_salen_del_yaml(cargar):
    avisos, _ = cargar(AVISOS, COMPACTOS)
    assert (avisos.nombre, avisos.parametros) == ("avisos_de_lugar", {"proyectos": ("SWAMP", "IDEAM")})


@pytest.mark.parametrize("ajustes,dice_que", [
    ([COMPACTOS, AVISOS], "va antes de «resultados_compactos»"),
    (["avisos_de_lugar"], "falta el parámetro «proyectos»"),
    ([{"avisos_de_lugar": {"proyectos": []}}], "la lista está vacía"),
])
def test_definiciones_que_no_valen(cargar, ajustes, dice_que):
    with pytest.raises(ErrorArquitectura, match=dice_que):
        cargar(*ajustes)


def test_el_bot_de_hoy_no_lo_trae():
    assert cargar_arquitectura("actual").agentes["general"].ajustes == ()
