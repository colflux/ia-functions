"""Los `ajustes` de un agente: lo que el modelo recibe de las herramientas, sin cambiar nada más.

Sin red, base de datos ni modelos. Los resultados largos salen de las herramientas de verdad de
mcp_server sobre un backend de mentira, con nombres y valores inventados."""

import copy
import json
from datetime import date, timedelta

import pytest
import test_motor_arquitectura as motor
import test_orquestador_caracterizacion as car
import test_varios_agentes as varios

from app.domain.models import ToolCall
from app.domain.services.piezas.documentos_previos import DocumentosPrevios
from app.domain.services.piezas.resultados_compactos import ResultadosCompactos, compactar
from app.domain.services.piezas.turno import Ajuste, Turno
from app.domain.services.tool_registry import ToolRegistry

COMPACTOS = [{"resultados_compactos": {"max_sitios": 8, "max_filas": 5}}]
SITIOS = 120
dice, pide = car.dice, car.pide


def largo(resultado) -> int:
    """En caracteres, como lo serializan los adaptadores de los modelos."""
    return len(json.dumps(resultado, ensure_ascii=False, default=str))


def _filas():
    """120 sitios con dos unidades; el 7 tiene pocas mediciones y el valor más alto en umol."""
    filas = []
    for sitio in range(1, SITIOS + 1):
        for n in range(2 + sitio % 9):
            filas.append({"fecha": (date(2024, 1, 1) + timedelta(days=sitio + n)).isoformat(),
                          "valor": 99.5 if (sitio, n) == (7, 0) else round(sitio / 100 + n / 10, 4),
                          "unidad": "nmol_m2_s" if n % 2 else "umol_m2_s", "sitio_id": sitio,
                          "sitio_nombre": f"Sitio {sitio} (VEREDA INVENTADA {sitio % 30}, MUNICIPIO {sitio % 12})"})
    return filas


@pytest.fixture
def mediciones(monkeypatch):
    """consultar_mediciones de todos los sitios, con las filas del Excel si se pide."""
    from mcp_server import backend_client
    from mcp_server.tools.mediciones_gei import consultar_mediciones
    monkeypatch.setattr(backend_client, "get_mediciones", lambda **_: _filas())
    return lambda **argumentos: consultar_mediciones(gas="CH4", **argumentos)


# ── consultar_mediciones ───────────────────────────────────────────────────

def test_mediciones_de_mas_de_100_sitios_bajan_al_menos_80_por_ciento(mediciones):
    completo = mediciones()
    completo.pop("por_dia")  # lo quita el orquestador: no llega al modelo
    completo["aviso"], completo["registros_sin_valor"] = "Un aviso.", 4
    intacto = copy.deepcopy(completo)
    corto = compactar("consultar_mediciones", completo, 8, 5)
    print(f"\nantes {largo(completo)} caracteres, después {largo(corto)}")
    assert len(completo["sitios"]) == SITIOS and largo(corto) <= 0.2 * largo(completo)
    cambian = {"sitios", "mediciones", "nota_muestra"}
    assert {c: v for c, v in corto.items() if c not in {*cambian, "nota_sitios"}} == {
        c: v for c, v in completo.items() if c not in cambian}
    assert {"total_mediciones", "desde", "hasta", "por_unidad", "mayor_por_unidad", "aviso", "nota"} <= set(corto)
    assert corto["mayor_por_unidad"]["umol_m2_s"]["sitio_id"] == 7
    assert completo == intacto  # el Excel y las piezas de salida pueden tener el mismo


def test_mediciones_dice_que_quedo_fuera_y_como_acotar(mediciones):
    completo = mediciones()
    corto = compactar("consultar_mediciones", completo, 8, 5)
    assert corto["sitios"] == completo["sitios"][:8]  # ya vienen de más a menos mediciones
    assert corto["mediciones"] == completo["mediciones"][:5]
    assert "solo los 8 con más mediciones, de 120 en total: quedaron fuera 112" in corto["nota_sitios"]
    assert "acota por municipio, vereda o sitio" in corto["nota_sitios"]
    total = completo["total_mediciones"]
    assert f"solo las 5 más recientes, de {total} en total: quedaron fuera {total - 5}" in corto["nota_muestra"]
    # La nota de la herramienta hablaba de 10 filas, y ya no van 10.
    assert "10 más recientes" in completo["nota_muestra"] and "10 más recientes" not in corto["nota_muestra"]


def test_quedan_los_sitios_con_mas_mediciones_aunque_no_vengan_en_orden():
    sitios = [{"id": n, "mediciones": n} for n in (3, 9, 1, 7)]
    corto = compactar("consultar_mediciones", {"sitios": sitios}, 2, 5)
    assert [s["id"] for s in corto["sitios"]] == [9, 7]


# ── las demás herramientas ─────────────────────────────────────────────────

def test_datos_de_campo():
    filas = [{"Temperatura": n} for n in range(20)]
    completo = {"total": 340, "estadisticas": {"Temperatura": {"n": 340, "promedio": 9.5}}, "nota": "Ya calculados.",
                "filas_de_ejemplo": filas, "aviso_excel": "El Excel lleva 300."}
    corto = compactar("consultar_datos_campo", completo, 8, 5)
    nota = corto.pop("nota_muestra")
    assert corto == {**completo, "filas_de_ejemplo": filas[:5]}
    assert "solo 5 registros, de 340 en total: quedaron fuera 335" in nota and "acota por sitio o por fecha" in nota


def test_mediciones_del_chat():
    completo = {"total": 57, "mediciones": [{"registro": n} for n in range(30)], "nota": "Pendientes de validación.",
                "nota_muestra": "Se muestran las 30 más recientes de 57."}
    corto = compactar("consultar_mediciones_chat", completo, 8, 5)
    assert corto["total"] == 57 and corto["nota"] == completo["nota"] and len(corto["mediciones"]) == 5
    assert "solo las 5 más recientes, de 57 en total: quedaron fuera 52" in corto["nota_muestra"]
    assert "acota por sitio o por gas" in corto["nota_muestra"]


def test_listar_sitios(monkeypatch):
    from mcp_server import backend_client
    from mcp_server.tools.sitios import listar_sitios
    sitios = [{"id": n, "nombre": f"Sitio {n}", "vereda": "V", "municipio": "M", "departamento": "D"}
              for n in range(40)]
    monkeypatch.setattr(backend_client, "get_sitios", lambda filtro=None: sitios)
    monkeypatch.setattr(backend_client, "get_resumen", lambda *_, **__: {"features": []})
    completo = listar_sitios(filtro="sitio", limite=20)
    corto = compactar("listar_sitios", completo, 8, 5)
    assert corto["sitios"] == completo["sitios"][:8]
    assert (corto["total_sitios"], corto["mostrados"], corto["resumen"]) == (40, 8, "mostrando 8 de 40 sitios")
    assert corto["total_con_mediciones"] == 0 and corto["nota_datos"] == completo["nota_datos"]
    assert "quedaron fuera 32" in corto["nota_muestra"] and "acota por municipio" in corto["nota_muestra"]


def test_listar_sitios_conserva_todas_las_opciones_para_acotar():
    niveles = {"nivel": "vereda", "total_sitios": 80, "elige_uno_de": [{"nombre": f"V{n}"} for n in range(40)]}
    assert compactar("listar_sitios", niveles, 8, 5) is niveles


def test_listar_sitios_cercanos_no_presenta_lo_que_trajo_como_el_total():
    corto = compactar("listar_sitios", {"sitios": [{"id": n} for n in range(12)], "nota": "Cercanos."}, 8, 5)
    assert set(corto) == {"sitios", "nota", "nota_muestra"}
    assert "quedaron fuera 4" in corto["nota_muestra"] and "puede haber más" in corto["nota_muestra"]
    assert "en total" not in corto["nota_muestra"]


def test_archivos_por_terminos():
    filas = [f"2024-01-{n:02}\tCH4\t{n}" for n in range(1, 21)]
    tabla = {"tipo": "datos", "descripcion": "Flujos", "encabezado": "fecha\tgas\tvalor", "filas": filas,
             "filas_encontradas": 63}
    completo = {"archivos": [{"archivo": "a.xlsx", **tabla}, {"archivo": "b.xlsx", **tabla},
                             {"archivo": "c.txt", "fragmento": "Olía a huevo podrido."}], "nota": "Sin validar."}
    corto = compactar("consultar_archivos_subidos", completo, 8, 5)
    a, b, c = corto["archivos"]
    assert a["filas"] == filas[:5] and (a["filas_encontradas"], a["filas_omitidas"]) == (63, 58)
    assert b == {"archivo": "b.xlsx", "tipo": "datos", "descripcion": "Flujos", "filas_encontradas": 63,
                 "mismo_extracto_que": "a.xlsx"}
    assert c == completo["archivos"][2] and corto["nota"] == "Sin validar."
    assert "no la presentes como todas" in corto["nota_muestra"] and "agrega otro término" in corto["nota_muestra"]


def test_archivos_en_lista_se_nombran_todos():
    completo = {"archivos": [{"archivo": f"{n}.txt", "comienzo": f"Texto {n}"} for n in range(12)], "nota": "Todos."}
    corto = compactar("consultar_archivos_subidos", completo, 8, 5)
    assert [a["archivo"] for a in corto["archivos"]] == [f"{n}.txt" for n in range(12)]
    assert sum("comienzo" in a for a in corto["archivos"]) == 5
    assert corto["nota_muestra"].startswith("7 de los 12 archivos van sin su comienzo")


def test_fragmentos_de_documentos_repetidos():
    def f(fuente, texto, score):
        return {"source": fuente, "content": texto, "score": score}
    completo = {"resultados": [f("a.pdf", "El páramo  guarda\ncarbono en el suelo.", 0.9),
                               f("b.pdf", "Otro texto.", 0.8), f("copia.pdf", "El páramo guarda carbono", 0.7),
                               f("a.pdf", "carbono en el suelo.", 0.6)],
                "nota": "Material de consulta."}
    corto = compactar("buscar_documentos", completo, 8, 5)
    assert corto == {"nota": "Material de consulta.", "resultados": [
        {**completo["resultados"][0], "tambien_en": ["copia.pdf"]}, completo["resultados"][1]]}
    assert "tambien_en" not in completo["resultados"][0]


@pytest.mark.parametrize("herramienta,resultado", [
    ("consultar_mediciones", {"sitios": [{"id": 1}], "mediciones": [{"valor": 1}], "nota": "x"}),
    ("consultar_mediciones", {"sin_datos": True, "nota": "No hay."}),
    ("consultar_mediciones", {"error": "Gas no reconocido."}),
    ("consultar_datos_campo", {"por_proyecto": [{"proyecto": str(n)} for n in range(40)]}),
    ("consultar_mediciones_chat", {"sin_datos": True}),
    ("listar_sitios", {"sin_resultados": True}),
    ("consultar_archivos_subidos", {"archivos": [], "mensaje": "Nada."}),
    ("consultar_archivos_subidos", {"archivo": "a.txt", "contenido": "x" * 4000}),
    ("buscar_documentos", {"resultados": []}),
    # Sin regla propia pasa igual, por largo que sea.
    ("consultar_observaciones_grupo", {"fotos": [{"foto": n} for n in range(90)]}),
])
def test_lo_que_ya_cabe_o_no_tiene_regla_pasa_igual(herramienta, resultado):
    intacto = copy.deepcopy(resultado)
    assert compactar(herramienta, resultado, 8, 5) == intacto


# ── dentro del motor ───────────────────────────────────────────────────────

def con_ajuste(ajustes, cambiar=lambda d: None):
    def cambio(d):
        cambiar(d)
        if ajustes is not None:
            d["agentes"]["general"]["ajustes"] = ajustes
    return motor.definir(cambio)


def vistos(llamada) -> dict:
    return {m.tool_name: m.tool_result for m in llamada["mensajes"] if m.role == "tool"}


def _responder(ajustes, resultado, argumentos):
    reglas = car._Reglas({("CH4", "umol_m2_s", 99.5): car._regla("“Olor a huevo podrido” / Azufre")})
    descargas = car._Descargas({"archivo": "datos.xlsx"})
    modelo = motor.Modelo(pide(("consultar_mediciones", argumentos)), dice("Hay metano."))
    bot, _, conversaciones = motor.armar(con_ajuste(ajustes), modelo, {"consultar_mediciones": resultado},
                                         reglas=reglas, descargas=descargas)
    return bot.respond("flujos de CH4", "ana"), conversaciones.turnos, descargas.llamadas, vistos(modelo.llamadas[1])


@pytest.mark.parametrize("exportar", [False, True])
def test_excel_fuentes_frase_y_oferta_salen_iguales(mediciones, exportar):
    resultado = {**mediciones(exportar=exportar), "sources": [{"source": "a.xlsx", "content": "x", "score": 1.0}]}
    argumentos = {"gas": "CH4", "exportar": exportar}
    *sin, dato_sin = _responder(None, resultado, argumentos)
    *con, dato_con = _responder(COMPACTOS, resultado, argumentos)
    assert con == sin
    salida, _, excel = con
    assert "Olor a huevo podrido" in salida["answer"] and len(salida["sources"]) == 2
    assert ("Excel" in salida["answer"]) == (not exportar)
    assert bool(excel) == exportar and bool(salida["descargas"]) == exportar
    if exportar:
        ((hoja,),) = excel
        assert len(hoja["filas"]) == len(_filas())
    corto, completo = dato_con["consultar_mediciones"], dato_sin["consultar_mediciones"]
    assert len(completo["sitios"]) == SITIOS and len(corto["sitios"]) == 8
    # Lo que las piezas le anotan al modelo también llega.
    assert corto["diccionario_de_campo"] == completo["diccionario_de_campo"]
    assert corto.get("excel") == completo.get("excel") and "exportar" not in corto


def test_sin_la_clave_el_modelo_recibe_lo_de_siempre(mediciones):
    resultado = mediciones()
    *_, dato = _responder(None, resultado, {"gas": "CH4"})
    assert {c: v for c, v in dato["consultar_mediciones"].items() if c != "diccionario_de_campo"} == \
        {c: v for c, v in resultado.items() if c != "por_dia"}  # detalle para las piezas: el modelo no lo recibe


def test_en_una_consulta_encadenada():
    tambien = {"herramienta": "consultar_archivos_subidos", "argumentos": {"terminos": ["CH4"]}}
    archivos = {"archivos": [{"archivo": "a.xlsx", "filas": [f"fila {n}" for n in range(30)], "filas_encontradas": 30}],
                "sources": [{"source": "a.xlsx", "content": "fila 0", "score": 1.0}]}
    modelo = motor.Modelo(pide(("consultar_mediciones", {})), dice("Está en un archivo."))
    bot, _, _ = motor.armar(con_ajuste(COMPACTOS), modelo, {
        "consultar_mediciones": {"sin_datos": True, "consultar_tambien": tambien},
        "consultar_archivos_subidos": archivos})
    salida = bot.respond("flujos de CH4", "ana")
    (archivo,) = vistos(modelo.llamadas[1])["consultar_archivos_subidos"]["archivos"]
    assert len(archivo["filas"]) == 5 and archivo["filas_omitidas"] == 25
    assert salida["tools_used"] == ["consultar_mediciones", "consultar_archivos_subidos"]
    assert [f["source"] for f in salida["sources"]] == ["a.xlsx"]


def test_en_cada_agente_de_una_mixta(mediciones):
    """El ajuste es de cada agente: aquí lo tiene «datos» y no «documentos»."""
    documentos = {"resultados": [{"source": f"{n}.pdf", "content": "Lo mismo.", "score": 0.9} for n in range(2)]}
    caso = varios.Caso(
        definicion=varios.definir(cambiar=lambda d: d["agentes"]["datos"].update(ajustes=COMPACTOS)),
        resultados={"consultar_mediciones": mediciones(), "buscar_documentos": documentos},
        datos=varios.Modelo(pide(("consultar_mediciones", {})), varios.hallazgos()),
        documentos=varios.Modelo(pide(("buscar_documentos", {"texto": "x"})), varios.hallazgos()),
        union=varios.Modelo(dice("Hay metano.")))
    assert caso.preguntar()["answer"].startswith("Hay metano.")
    assert len(vistos(caso.modelos["datos"].llamadas[1])["consultar_mediciones"]["sitios"]) == 8
    assert vistos(caso.modelos["documentos"].llamadas[1])["buscar_documentos"] == documentos


def test_en_la_busqueda_previa_de_documentos():
    repetidos = [{"source": f"{n}.pdf", "content": "Lo mismo.", "score": 0.9} for n in range(3)]
    herramientas = car._Herramientas({"buscar_documentos": {"resultados": repetidos, "sources": repetidos}})
    turno = Turno("páramos", disponibles=motor.specs("buscar_documentos"), ajustes=(ResultadosCompactos(8, 5),))
    DocumentosPrevios(ToolRegistry([herramientas]), 0.5, 10).preparar(turno)
    (unico,) = turno.mensajes[-1].tool_result["resultados"]
    assert unico["tambien_en"] == ["1.pdf", "2.pdf"] and turno.fuentes == repetidos


def test_un_ajuste_que_falla_no_deja_a_la_persona_sin_respuesta():
    class Roto(Ajuste):
        def ajustar(self, herramienta, resultado):
            raise KeyError("x")

    turno = Turno("", ajustes=(Roto(), ResultadosCompactos(1, 1)))
    turno.agregar_resultado(ToolCall("consultar_mediciones", {}), {"sitios": [{"id": 1}, {"id": 2}]})
    assert turno.mensajes[-1].tool_result["sitios"] == [{"id": 1}]  # los demás ajustes siguen
