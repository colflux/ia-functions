"""Lo que el modelo afirma sin que los datos lo digan: una expresión «confirmada» por un máximo, un método de medición
que nadie registró, y un municipio tomado como sitio al consultar el clima."""
import pytest

from app.domain.models import Message
from app.domain.services.piezas.decir_que_es_del_proyecto import DecirQueEsDelProyecto
from app.domain.services.piezas.diccionario_previo import dice_la_expresion
from app.domain.services.piezas.sin_confirmar_de_mas import SinConfirmarDeMas
from app.domain.services.piezas.sin_suponer_metodo import NO_SE_SABE, SinSuponerMetodo
from app.domain.services.piezas.turno import Turno
from mcp_server.tools import datos

METANO = "MUY ALTO si Flujo de CH4 ≥ 0.0735 µmol/m²/s (≥ 73.5 nmol/m²/s)"
NOCHE = ("FUERTE si (Condición de luz = Noche) Y (Flujo de CO2 ≥ 3.145 µmol/m²/s (≥ 0.498 g/m²/h)). MUY FUERTE si "
         "(Condición de luz = Noche) Y (Flujo de CO2 ≥ 6.197 µmol/m²/s (≥ 0.982 g/m²/h))")
RANGO = "APAGADA si (Flujo de CO2 entre -0.665 y 3.145 µmol/m²/s) Y (Flujo de CH4 < 0.00188 µmol/m²/s (< 1.88 nmol/m²/s))"


def comparar(regla, gas, mayores, coincidencia="el mismo"):
    fila = {"termino": "“Olor a pantano” / pantano", "coincidencia": coincidencia,
            "content": f"Regla cuantitativa: {regla}. Interpretación: x"}
    turno = Turno("¿es cierto?", mensajes=[Message(role="tool", tool_name="buscar_diccionario",
                                                   tool_result={"resultados": [fila]})])
    resultado = {"gas": gas, "mayor_por_unidad": {u: {"valor": v} for u, v in mayores.items()}}
    SinConfirmarDeMas().al_usar_herramienta(turno, "consultar_mediciones", {}, resultado)
    return turno, resultado


@pytest.mark.parametrize("regla,gas,mayores,dice", [
    (METANO, "CH4", {"umol_m2_s": 38.5}, "no quiere decir que pase en todo el lugar"),
    (METANO, "CH4", {"nmol_m2_s": 60}, "Ninguna de esas mediciones llega"),  # en su unidad, sin convertir
    (NOCHE, "CO2", {"umol_m2_s": 4}, "solo para mediciones de noche"),       # pasa «fuerte», no «muy fuerte»
])
def test_el_codigo_entrega_la_conclusion(regla, gas, mayores, dice):
    turno, resultado = comparar(regla, gas, mayores)
    assert dice in turno.comparacion[0] and "«Olor a pantano»" in turno.comparacion[0]
    assert dice in resultado["comparacion_con_el_diccionario"]


@pytest.mark.parametrize("regla,gas,mayores,coincidencia", [
    (METANO, "CO2", {"umol_m2_s": 38.5}, "el mismo"),      # la regla es de otro gas
    (METANO, "CH4", {"sin unidad": 38.5}, "el mismo"),     # sin unidad no hay con qué comparar
    (METANO, "CH4", {"umol_m2_s": 38.5}, "parecido"),      # no es la expresión preguntada
    (RANGO, "CO2", {"umol_m2_s": 38.5}, "el mismo"),       # un rango no se resuelve con el valor más alto
])
def test_si_no_se_puede_comparar_no_dice_nada(regla, gas, mayores, coincidencia):
    turno, resultado = comparar(regla, gas, mayores, coincidencia)
    assert turno.comparacion is None and "comparacion_con_el_diccionario" not in resultado
    assert SinConfirmarDeMas().aplicar(turno, "Sí, los datos lo confirman.") == "Sí, los datos lo confirman."


@pytest.mark.parametrize("respuesta,queda", [
    ("Sí, hay valores de 38 µmol/m²/s.", "Hay valores de 38 µmol/m²/s."),
    ("El máximo fue 38. Por lo tanto, los datos confirman que huele así.", "El máximo fue 38."),
])
def test_quita_la_afirmacion_y_pone_la_conclusion(respuesta, queda):
    turno, _ = comparar(METANO, "CH4", {"umol_m2_s": 38.5})
    assert SinConfirmarDeMas().aplicar(turno, respuesta) == f"{queda}\n\n{turno.comparacion[0]}"


def test_no_repite_la_conclusion_si_el_resto_ya_la_dice():
    turno, _ = comparar(METANO, "CH4", {"umol_m2_s": 38.5})
    resto = "Son mediciones puntuales, no todo el lugar."
    assert SinConfirmarDeMas().aplicar(turno, f"Los datos lo confirman. {resto}") == resto


def test_una_respuesta_prudente_queda_igual_y_si_calla_la_hora_se_agrega():
    turno, _ = comparar(METANO, "CH4", {"umol_m2_s": 38.5})
    prudente = "Hay valores altos, pero eso no confirma que pase en toda la vereda."
    assert SinConfirmarDeMas().aplicar(turno, prudente) == prudente
    turno, _ = comparar(NOCHE, "CO2", {"umol_m2_s": 66.5})
    con_hora = "El máximo fue 66,5, pero no se sabe si fue de noche."
    assert SinConfirmarDeMas().aplicar(turno, con_hora) == con_hora
    assert turno.comparacion[0] in SinConfirmarDeMas().aplicar(turno, "El límite, de noche, es 3,1. El máximo fue 66,5.")


def metodo(pregunta, respuesta, resultado=None):
    turno, pieza = Turno(pregunta), SinSuponerMetodo()
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {}, {"metodo": "no lo supongas"} if resultado is None else resultado)
    return pieza.aplicar(turno, respuesta)


@pytest.mark.parametrize("pregunta,respuesta,queda", [
    ("¿hay datos de torres?", "Sí, en la plataforma hay mediciones de torres EC. El máximo es 66.", f"{NO_SE_SABE} El máximo es 66."),
    ("¿cuánto midieron las cámaras en Guatavita?", "El máximo es 66.", f"El máximo es 66.\n\n{NO_SE_SABE}"),
    ("¿qué es una torre?", "Una torre es un mástil donde se registran datos en varios sitios.",
     f"Una torre es un mástil donde se registran datos en varios sitios.\n\n{NO_SE_SABE}"),
    ("¿hay datos de torres?", "En COLFLUX hay 200 datos, pero no se sabe si son de torre.",
     "En COLFLUX hay 200 datos, pero no se sabe si son de torre."),
    ("¿hay datos de torres?", "Hay 200 datos. Los datos no indican si se midieron con torre.",
     "Hay 200 datos. Los datos no indican si se midieron con torre."),
    ("¿hay datos de torres?", "Sí, la plataforma contiene mediciones de torres. El máximo es 51.", f"{NO_SE_SABE} El máximo es 51."),
    ("¿hay datos de cámaras?", "Las cámaras aportaron 300 registros (según la wiki).", NO_SE_SABE),
    ("¿hay datos de torres?", "La wiki de COLFLUX explica cómo procesar los datos de torres.",
     f"La wiki de COLFLUX explica cómo procesar los datos de torres.\n\n{NO_SE_SABE}"),
    ("¿cuánto CO2 hay?", "En la plataforma hay mediciones de torres.", "En la plataforma hay mediciones de torres."),
    ("la foto la tomé con la cámara, ¿cuánto CO2 hay?", "El máximo es 66.", "El máximo es 66."),
])
def test_no_atribuye_las_mediciones_a_un_metodo(pregunta, respuesta, queda):
    assert metodo(pregunta, respuesta) == queda


def test_si_la_herramienta_no_dice_que_no_lo_sabe_no_se_toca():
    respuesta = "En la plataforma hay mediciones de torres."
    assert metodo("¿hay torres?", respuesta, {}) == respuesta


@pytest.fixture
def clima(monkeypatch):
    pedidos = []
    sitios = [{"id": n, "nombre": f"Guatavita_{n}"} for n in range(77)]

    def get_datos(proyecto, vista, limite=5, sitio=None, filtros=None):
        pedidos.append(sitio)
        return {"total": 4959, "filas": [], "columnas": []}
    monkeypatch.setattr(datos.backend_client, "get_datos", get_datos)
    monkeypatch.setattr(datos.backend_client, "resolve_proyecto", lambda nombre: ({"id": 3, "nombre": "SWAMP"}, None))
    monkeypatch.setattr(datos.backend_client, "get_sitios",
                        lambda filtro=None: [s for s in sitios if str(filtro or "").lower().split(",")[0] in s["nombre"].lower()])
    monkeypatch.setattr(datos.backend_client, "get_proyectos", lambda: [{"id": 3, "nombre": "SWAMP"}])
    monkeypatch.setattr(datos, "nivel_de", lambda t: {"guatavita": "municipio", "monquetiva": "vereda"}.get(t.strip().lower(), ""))
    return lambda sitio: (datos.consultar_datos_campo("clima", proyecto="SWAMP", sitio=sitio), pedidos)


@pytest.mark.parametrize("lugar,es", [("Guatavita", "Guatavita es un municipio"), ("Monquetiva", "Monquetiva es una vereda"),
                                      ("Monquetiva, Guatavita", "Monquetiva es una vereda")])
def test_un_lugar_que_contiene_sitios_da_los_datos_del_proyecto(clima, lugar, es):
    resultado, pedidos = clima(lugar)
    assert resultado["total"] == 4959 and resultado["sitio"] == "todos los sitios" and pedidos == [None]
    assert es in resultado["aviso"] and "no los separa por" in resultado["alcance"]


def test_un_sitio_sigue_igual_y_un_nombre_repetido_pide_concretar(clima):
    assert "aviso" not in clima("Guatavita_12")[0]
    resultado, pedidos = clima("7")  # el sitio 7, no los que llevan un 7 en el nombre
    assert resultado["sitio"] == "Guatavita_7" and pedidos[-1] == 7
    assert "Demasiados" in clima("Guatavita_")[0]["error"]
    nadie = clima("don Aurelio")[0]  # no es un sitio: van también los del proyecto
    assert "Ningún sitio" in nadie["error"] and nadie["del_proyecto"]["total"] == 4959


@pytest.mark.parametrize("sitio", ["Guatavita", "Guatavita_12", ""])
def test_si_el_proyecto_no_tiene_ese_dato_consulta_el_unico_que_si(clima, monkeypatch, sitio):
    """El diccionario dice que el clima es del IDEAM, y ese proyecto no tiene."""
    proyectos = [{"id": 9, "nombre": "IDEAM"}, {"id": 3, "nombre": "SWAMP"}]
    con_datos = {3}
    monkeypatch.setattr(datos.backend_client, "get_proyectos", lambda: proyectos)
    monkeypatch.setattr(datos.backend_client, "resolve_proyecto",
                        lambda nombre: (next(p for p in proyectos if p["nombre"] == nombre), None))
    monkeypatch.setattr(datos.backend_client, "get_datos", lambda proyecto, *a, **k: {
        "total": 4959 if proyecto in con_datos else 0, "filas": [], "columnas": []})
    monkeypatch.setattr(datos.backend_client, "get_sitios", lambda filtro=None: [
        {"id": n, "nombre": f"Guatavita_{n}"} for n in range(77) if (filtro or "") in f"Guatavita_{n}"])

    def consultar():
        return datos.consultar_datos_campo("clima", proyecto="IDEAM", sitio=sitio)
    resultado = consultar()
    assert resultado["proyecto"] == "SWAMP" and resultado["total"] == 4959
    assert resultado["aviso"].startswith("IDEAM no tiene") and ("es un municipio" in resultado["aviso"]) == (sitio == "Guatavita")
    proyectos.append({"id": 13, "nombre": "MOM"})
    con_datos.add(13)  # con dos no se elige por la persona
    assert [p["proyecto"] for p in consultar()["por_proyecto"]] == ["SWAMP", "MOM"]
    con_datos.clear()
    assert consultar()["total"] == 0 and "por_proyecto" not in consultar()


@pytest.mark.parametrize("titulo,texto,la_dice", [
    ("Olor a pantano", "un vecino dice que en Guatavita huele a pantano, ¿es cierto?", True),
    ("“La zona está viva”", "¿la zona ya está muy viva en Monquetiva?", True),
    ("Agua café / color té", "el agua del pozo está color té", True),
    ("El suelo está frío", "¿qué temperatura tiene el suelo del páramo más frío?", False),  # las palabras, sueltas
    ("El suelo está frío", "el suelo no está frío", False),
    ("Páramo", "¿cuánto CO2 hay en el páramo?", False),  # una sola palabra no es una expresión
])
def test_reconoce_la_expresion_si_trae_todas_sus_palabras_seguidas(titulo, texto, la_dice):
    assert dice_la_expresion({"source": f"diccionario-99 {titulo}"}, texto) == la_dice


def test_compara_tambien_el_termino_que_busco_el_modelo():
    fila = {"source": "diccionario-01 Olor a pantano", "content": f"Regla cuantitativa: {METANO}. Interpretación: x"}
    turno = Turno("dicen que huele a pantano, ¿es cierto?", mensajes=[
        Message(role="tool", tool_name="buscar_diccionario", tool_result={"resultados": [fila]})])
    SinConfirmarDeMas().al_usar_herramienta(turno, "consultar_mediciones", {}, {
        "gas": "CH4", "mayor_por_unidad": {"umol_m2_s": {"valor": 9}}})
    assert "«Olor a pantano»" in turno.comparacion[0]


def test_dice_que_es_de_todo_el_proyecto_si_la_respuesta_lo_calla():
    pieza, turno, alcance = DecirQueEsDelProyecto(), Turno("¿qué temperatura hay en Cundinamarca?"), "Son de todo el proyecto."
    pieza.al_usar_herramienta(turno, "consultar_datos_campo", {}, {"total": 9, "alcance": alcance})
    assert pieza.aplicar(turno, "Hay 9 registros.") == f"Hay 9 registros.\n\n{alcance}"
    for igual in ("Hay 9 registros de todo el proyecto SWAMP.", "Hay 9, que no se pueden separar por municipio.", "No lo sé."):
        assert pieza.aplicar(turno, igual) == igual
    pieza.al_usar_herramienta(turno, "consultar_datos_campo", {}, {"total": 3})  # después miró un sitio
    assert pieza.aplicar(turno, "Hay 3 registros.") == "Hay 3 registros."


@pytest.mark.parametrize("respuesta,queda", [
    ("El máximo es 8.99 µmol/m²/s y 0.62 g/m²/h, ambos sobre el límite, lo que confirma una emisión alta. Fin.",
     "El máximo es 8.99 µmol/m²/s y 0.62 g/m²/h, ambos sobre el límite. Fin."),
    ("Los datos confirman un máximo de 8,99 µmol/m²/s.", "Los datos confirman un máximo de 8,99 µmol/m²/s."),
])
def test_nunca_quita_una_cifra(respuesta, queda):
    turno, _ = comparar(METANO, "CH4", {"umol_m2_s": 38.5})
    assert SinConfirmarDeMas().aplicar(turno, respuesta).startswith(queda)


@pytest.mark.parametrize("sitio,sitios,regla,gas,compara", [
    ("105", [{}], METANO, "CH4", False),      # un sitio: que pasa el límite es el dato
    ("105", [{}], NOCHE, "CO2", True),        # la hora sigue sin saberse
    ("428,429", [{}, {}], METANO, "CH4", True),
    ("Guatavita", [{}] * 9, METANO, "CH4", True),
])
def test_con_un_solo_sitio_no_interviene(sitio, sitios, regla, gas, compara):
    fila = {"termino": "x y", "coincidencia": "el mismo", "content": f"Regla cuantitativa: {regla}. Interpretación: x"}
    turno = Turno("¿?", mensajes=[Message(role="tool", tool_name="buscar_diccionario", tool_result={"resultados": [fila]})])
    SinConfirmarDeMas().al_usar_herramienta(turno, "consultar_mediciones", {"sitio": sitio}, {
        "gas": gas, "sitios": sitios, "mayor_por_unidad": {"umol_m2_s": {"valor": 9}}})
    assert bool(turno.comparacion) == compara
