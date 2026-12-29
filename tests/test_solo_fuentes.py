"""El bot responde solo con lo que consultó: sin explicaciones de memoria, sin negar lo que no miró, sin juntar dos
unidades y sin anunciar listas que no escribe. Los casos no son del banco de evaluación."""
import pytest
from test_afirmar_de_mas import METANO, NOCHE

from app.domain.models import Message, ToolSpec
from app.domain.services.piezas.cuantas_muestra import CuantasMuestra
from app.domain.services.piezas.lo_consultado import LoConsultado
from app.domain.services.piezas.mirar_los_datos import INDICACION, INDICACION_FUENTES, MirarLosDatos
from app.domain.services.piezas.sin_confirmar_de_mas import SinConfirmarDeMas
from app.domain.services.piezas.sin_nombres_internos import en_palabras
from app.domain.services.piezas.solo_de_las_fuentes import NO_ESTA, SoloDeLasFuentes
from app.domain.services.piezas.turno import Turno
from app.domain.services.piezas.unidades_aparte import UnidadesAparte
from mcp_server import backend_client
from mcp_server.tools.mediciones_gei import SIN_SITIO, consultar_mediciones

WIKI = {"resultados": [{"source": "wiki", "content": "Las sabanas inundables se cubren de agua varios meses al año. El suelo "
                        "saturado guarda materia orgánica y libera metano durante las lluvias."}]}


def _turno(*resultados, texto="¿qué pasa en las sabanas?", temas=("documentos",)):
    turno = Turno(texto, mensajes=[Message(role="tool", tool_name=n, tool_result=r) for n, r in resultados])
    turno.temas = temas
    turno.disponibles = [ToolSpec(n, "", {}) for n in ("buscar_documentos", "consultar_mediciones", "listar_sitios")]
    turno.herramientas_usadas = [n for n, _ in resultados]
    return turno


# ── de memoria ───────────────────────────────────────────────────────────────

DE_LA_WIKI = "Las sabanas inundables guardan materia orgánica en el suelo saturado y liberan metano en las lluvias."
INVENTADA = "Los chigüiros y las garzas aportan nutrientes que aceleran la fotosíntesis de los pastos nativos."


def test_lo_que_no_esta_en_las_fuentes_se_pide_de_nuevo_y_si_vuelve_se_quita():
    pieza, turno = SoloDeLasFuentes(0.45), _turno(("buscar_documentos", WIKI))
    pedido = pieza.pedir_de_nuevo(turno, f"{DE_LA_WIKI} {INVENTADA}")
    assert INVENTADA in pedido and DE_LA_WIKI not in pedido
    assert pieza.aplicar(turno, f"{DE_LA_WIKI} {INVENTADA}") == DE_LA_WIKI
    assert pieza.aplicar(turno, INVENTADA) == NO_ESTA


@pytest.mark.parametrize("respuesta", [
    DE_LA_WIKI,
    "No encontré en las fuentes cómo influyen los chigüiros ni las garzas en los pastos nativos.",
    "¿Quieres que revise las mediciones de alguna vereda o de algún municipio en particular?",
    "Claro que sí.",
])
def test_lo_que_tiene_respaldo_o_no_afirma_nada_queda_igual(respuesta):
    pieza, turno = SoloDeLasFuentes(0.45), _turno(("buscar_documentos", WIKI))
    assert pieza.pedir_de_nuevo(turno, respuesta) is None and pieza.aplicar(turno, respuesta) == respuesta


def test_en_general_no_se_salva_por_decir_que_no_se_mide():
    turno = _turno(("buscar_documentos", WIKI))
    frase = "En general, el radón varía según la geología granítica y la ventilación, pero no hay registros."
    assert SoloDeLasFuentes(0.45).pedir_de_nuevo(turno, frase)


def test_si_admite_que_es_conocimiento_general_se_pide_de_nuevo():
    turno = _turno(("buscar_documentos", WIKI))
    assert SoloDeLasFuentes(0.45).pedir_de_nuevo(turno, f"{DE_LA_WIKI} (Esta información es conocimiento general.)")


def test_los_nombres_que_van_en_renglones_de_la_wiki_se_encuentran():
    lugares = {"resultados": [{"content": "Pasto\nNariño\nVisita\n\nMocoa\nPutumayo\nTerritorio\n\nTunja\nBoyacá\nVisita"}]}
    turno = _turno(("buscar_documentos", lugares))
    assert SoloDeLasFuentes(0.45).pedir_de_nuevo(turno, "Va a Pasto (Nariño), Mocoa (Putumayo) y Tunja (Boyacá).") is None


def test_un_saludo_no_se_revisa():
    assert SoloDeLasFuentes(0.45).pedir_de_nuevo(_turno(temas=()), INVENTADA) is None


def test_si_no_consulto_nada_se_le_pide_buscar():
    assert MirarLosDatos(0.5).pedir_de_nuevo(_turno(), f"{DE_LA_WIKI} {INVENTADA}") == INDICACION_FUENTES
    for respuesta in ("Escribe tu pregunta y te ayudo.", f"No puedo ayudarte con eso: {INVENTADA} {INVENTADA}"):
        assert MirarLosDatos(0.5).pedir_de_nuevo(_turno(), respuesta) is None


# ── negar sin mirar ──────────────────────────────────────────────────────────

CO2 = ("consultar_mediciones", {"gas": "CO2", "total_mediciones": 9, "maximos": [0.31, 3.0]})


@pytest.mark.parametrize("respuesta,queda", [
    ("Tiene 9 mediciones de CO2. No aparecen datos de otros gases.", "Tiene 9 mediciones de CO2."),
    ("Tiene 9 mediciones de CO₂. No hay mediciones de metano ni de biomasa.", "Tiene 9 mediciones de CO₂."),
    ("Tiene 9 mediciones de CO2. No hay datos de noche.", "Tiene 9 mediciones de CO2. No hay datos de noche."),
    ("No hay mediciones de metano.", "No hay mediciones de metano."),  # es toda la respuesta
])
def test_no_niega_lo_que_no_consulto(respuesta, queda):
    assert LoConsultado().aplicar(_turno(CO2), respuesta) == queda


def test_si_lo_consulto_lo_puede_negar():
    turno = _turno(CO2, ("consultar_mediciones", {"gas": "CH4", "sin_datos": True}))
    assert LoConsultado().aplicar(turno, "Hay 9 de CO2. No hay metano.") == "Hay 9 de CO2. No hay metano."


def test_la_produccion_de_biomasa_es_una_sola_categoria():
    turno = _turno(("consultar_promedio", {"categoria": "produccion", "sin_datos": True}))
    respuesta = "No encontré datos de producción de biomasa en Nariño. Dime otro lugar y lo busco."
    assert LoConsultado().aplicar(turno, respuesta) == respuesta
    assert LoConsultado().aplicar(turno, "Hay 3 de producción. No hay datos de biomasa.") == "Hay 3 de producción."


def test_tras_ver_solo_la_lista_de_sitios_no_dice_que_faltan_mediciones():
    turno = _turno(("listar_sitios", {"sitios": [{"id": 7}]}), texto="cuéntame del sitio 7")
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, "El sitio 7 está en Tota. No encontré mediciones allí.") == INDICACION


def test_tampoco_despues_de_ver_solo_el_diccionario():
    turno = _turno(("buscar_diccionario", {"resultados": []}), temas=("campo",))
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, "Indica poco oxígeno. El sitio 7 no tiene mediciones de metano.") == INDICACION
    assert MirarLosDatos(0.5).pedir_de_nuevo(turno, "Indica poco oxígeno. El diccionario no tiene más datos.") is None


# ── unidades ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("respuesta,queda", [
    ("El mayor es 4,2 µmol/m²/s (≈ 0,31 g/m²/h).", "El mayor es 4,2 µmol/m²/s y, en otra medición, 0,31 g/m²/h."),
    ("Llegó a 12 nmol/m²/s, es decir 3 µmol/m²/s.", "Llegó a 12 nmol/m²/s y, en otra medición, 3 µmol/m²/s."),
    ("El mayor es 4.2 µmol m⁻² s⁻¹ (también 0.31 g m⁻² h⁻¹).",
     "El mayor es 4.2 µmol m⁻² s⁻¹ y, en otra medición, 0.31 g m⁻² h⁻¹."),
])
def test_dos_unidades_no_son_la_misma_medicion(respuesta, queda):
    assert UnidadesAparte().aplicar(_turno(CO2), respuesta) == queda


def test_una_conversion_del_modelo_se_quita():
    assert UnidadesAparte().aplicar(_turno(CO2), "Llegó a 88,2 nmol/m²/s, que equivale a unos 0,088 µmol/m²/s.") == \
        "Llegó a 88,2 nmol/m²/s."


def test_el_limite_del_diccionario_si_trae_las_dos():
    turno = _turno(("buscar_diccionario", {"resultados": [{"content": METANO}]}))
    texto = "Es alto desde 0,0735 µmol/m²/s (73,5 nmol/m²/s)."
    assert UnidadesAparte().aplicar(turno, texto) == texto


# ── listas que no están ──────────────────────────────────────────────────────

@pytest.mark.parametrize("respuesta,queda", [
    ("Hay 40 sitios. Aquí se listan los 5 con más registros.", "Hay 40 sitios."),
    ("Hay 40 sitios. Las cinco mediciones más recientes aparecen en la respuesta.", "Hay 40 sitios."),
    ("Hay 40 sitios. A continuación se muestran tres:\n- Uno\n- Dos\n- Tres",
     "Hay 40 sitios. A continuación se muestran tres:\n- Uno\n- Dos\n- Tres"),
    ("Aquí se muestran las 2 más altas: 4 µmol/m²/s y 3 µmol/m²/s.",
     "Aquí se muestran las 2 más altas: 4 µmol/m²/s y 3 µmol/m²/s."),
])
def test_no_anuncia_lo_que_no_muestra(respuesta, queda):
    assert CuantasMuestra().aplicar(_turno(), respuesta) == queda


# ── nombres internos ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("texto,queda", [
    ("Eso se hace con las herramientas consultar_mediciones, consultar_promedio, listar_sitios, etc. Dime cuál.",
     "Eso se hace con las mediciones y la lista de sitios de COLFLUX. Dime cuál."),
    ("Usé `buscar_documentos` y `buscar_diccionario`.", "Usé los documentos y el diccionario de campo de COLFLUX."),
])
def test_varias_herramientas_se_dicen_una_vez(texto, queda):
    assert en_palabras(texto) == queda


# ── de día, de noche y en qué fechas ─────────────────────────────────────────

def _fila(fecha, valor, luz="noche", sitio=7, unidad="umol_m2_s", gas="CO2"):
    return {"fecha": fecha, "valor": valor, "unidad": unidad, "gas": gas, "condicion_luz": luz, "sitio_id": sitio,
            "sitio_nombre": f"Sitio {sitio}" if sitio else None}


@pytest.fixture
def filas(monkeypatch):
    datos = [_fila("2024-03-01", 5.0), _fila("2024-03-01", 9.0, "dia"), _fila("2024-04-02", 1.0),
             _fila("2024-05-03", 2.0, None, None)]
    monkeypatch.setattr(backend_client, "get_mediciones", lambda **_: datos)
    return datos


def test_la_consulta_dice_la_luz_y_lo_que_no_es_de_ningun_sitio(filas):
    resultado = consultar_mediciones("CO2")
    assert resultado["por_luz"]["noche"] == {"mediciones": 2, "maximo_por_unidad": {"umol_m2_s": 5.0}}
    assert resultado["por_luz"]["día"]["mediciones"] == resultado["por_luz"]["sin dato"]["mediciones"] == 1
    assert [m.get("luz") for m in resultado["mediciones"]] == [None, "noche", "noche", "día"]
    assert SIN_SITIO in {s["nombre"] for s in resultado["sitios"]} and "solo de CO2" in resultado["nota"]


def test_sin_condicion_de_luz_el_resultado_no_la_menciona(filas):
    for fila in filas:
        fila["condicion_luz"] = None
    resultado = consultar_mediciones("CO2")
    assert "por_luz" not in resultado and not any("luz" in m for m in resultado["mediciones"])


def _con_regla(regla, argumentos=None):
    fila = {"termino": "“Olor a pantano” / pantano", "coincidencia": "el mismo",
            "content": f"Regla cuantitativa: {regla}. Interpretación: x"}
    turno = _turno(("buscar_diccionario", {"resultados": [fila]}))
    resultado = consultar_mediciones("CO2", **(argumentos or {}))
    SinConfirmarDeMas().al_usar_herramienta(turno, "consultar_mediciones", argumentos or {}, resultado)
    return turno, resultado


def test_una_regla_de_noche_se_compara_con_las_de_noche(filas):
    turno, _ = _con_regla(NOCHE)
    conclusion, sin_la_hora = turno.comparacion
    assert "de noche" in conclusion and "1 de los 2 días medidos (2024-03-01)" in conclusion and not sin_la_hora
    filas[0]["valor"] = 0.1  # el único alto es de día: de noche no se cumple
    assert "ningún valor llega" in _con_regla(NOCHE)[0].comparacion[0]


def test_si_juzga_el_lugar_por_un_solo_valor_se_le_pide_consultar():
    fila = {"termino": "olor", "coincidencia": "el mismo", "content": f"Regla cuantitativa: {METANO}. Interpretación: x"}
    turno, pieza = _turno(("buscar_diccionario", {"resultados": [fila]})), SinConfirmarDeMas()
    juzga = "El último valor fue 0,004 µmol/m²/s, así que ese olor no se esperaría."
    assert "CH4" in pieza.pedir_de_nuevo(turno, juzga)
    assert pieza.pedir_de_nuevo(turno, "Ese olor indica muy poco oxígeno.") is None
    turno.herramientas_usadas.append("consultar_mediciones")
    assert pieza.pedir_de_nuevo(turno, juzga) is None
