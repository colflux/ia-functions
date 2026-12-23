"""El diccionario previo dice si cada término es el preguntado o solo parecido.

Los términos son inventados y las herramientas son dobles: sin modelos ni red."""

import shutil
import time

import pytest
import test_orquestador_caracterizacion as car
from test_motor_arquitectura import specs

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.domain.services.piezas import Servicios, construir
from app.domain.services.piezas.diccionario_previo import (
    DUDOSO, EL_MISMO, NOTA, NOTA_DUDOSA, NOTA_NO_ESTA, PARECIDO, DiccionarioPrevio,
)
from app.domain.services.piezas.turno import Turno
from app.domain.services.tool_registry import ToolRegistry

VINAGRE = "diccionario-90 Olor a vinagre"
BARRO = "diccionario-91 Barro / “El barro está cantando”"


def entregado(pregunta, *titulos, **opciones):
    terminos = car.diccionario(*((t, 0.9) for t in titulos))
    turno = Turno(pregunta, disponibles=specs("buscar_diccionario"))
    herramientas = car._Herramientas({"buscar_diccionario": terminos})
    DiccionarioPrevio(ToolRegistry([herramientas]), 0.86, 2, **opciones).preparar(turno)
    return turno.mensajes[-1].tool_result, terminos


@pytest.mark.parametrize("pregunta", [
    "¿Qué significa huele a vinagre?", "¿qué quiere decir que huela a vinagre?", "¿Qué es el olor a vinagre?",
    "¿Qué significa «Huele a vinagre» en el páramo?", "¿qué significa que el agua huela a vinagre?",
    "el sitio huele a vinagre",
])
def test_huele_a_y_olor_a_son_el_mismo_termino(pregunta):
    recibido, _ = entregado(pregunta, VINAGRE, marcar_parecidos=True)
    assert [f["coincidencia"] for f in recibido["resultados"]] == [EL_MISMO]
    assert recibido["nota"] == NOTA


@pytest.mark.parametrize("pregunta,titulo", [
    ("¿Qué es el barro morado?", BARRO),
    ("¿qué significa olor a vinagre dulce?", VINAGRE),
])
def test_con_un_adjetivo_que_no_esta_es_parecido_y_el_modelo_lo_sabe(pregunta, titulo):
    recibido, _ = entregado(pregunta, titulo, marcar_parecidos=True)
    [fila] = recibido["resultados"]
    assert fila["coincidencia"] == PARECIDO and fila["termino"] == titulo.split(" ", 1)[1]
    assert recibido["nota"] == NOTA_NO_ESTA


@pytest.mark.parametrize("pregunta,titulo", [
    ("¿Qué es el olor a vinagre y por qué aparece?", VINAGRE),
    ("¿Qué es el barro y para qué sirve?", BARRO),
    ("¿Qué significa olor a vinagre en COLFLUX?", VINAGRE),
    ("¿Qué es COLFLUX y qué es el barro?", BARRO),
    ("que es el barro por favor", BARRO),
    ("¿Qué es el barro para la gente del campo?", BARRO),
    ("¿Qué significa el barro exactamente?", BARRO),
    ("¿Qué significa cuando el suelo tiene olor a vinagre?", VINAGRE),
    ("¿qué es esto? huele a vinagre", VINAGRE),
])
def test_lo_que_viene_despues_del_termino_no_lo_vuelve_otro(pregunta, titulo):
    recibido, _ = entregado(pregunta, titulo, marcar_parecidos=True)
    assert [f["coincidencia"] for f in recibido["resultados"]] == [EL_MISMO]
    assert recibido["nota"] == NOTA


HIRVIENDO = "diccionario-92 “El humedal está hirviendo”"


@pytest.mark.parametrize("pregunta,titulo", [
    ("¿Qué es barro acá?", BARRO),
    ("¿Qué significa que el humedal esté hirviendo mucho?", HIRVIENDO),
    ("¿Qué es el barro profesor?", BARRO),
    ("¿Qué es el barro, pues, profesora?", BARRO),
    ("¿Qué es el barro un poco?", BARRO),
    ("¿Qué significa que el humedal esté hirviendo bastante ya?", HIRVIENDO),
    ("¿Qué es el barro por acá doctora?", BARRO),
])
def test_las_palabras_de_relleno_no_lo_vuelven_otro(pregunta, titulo):
    recibido, _ = entregado(pregunta, titulo, marcar_parecidos=True)
    assert [f["coincidencia"] for f in recibido["resultados"]] == [EL_MISMO]
    assert recibido["nota"] == NOTA


@pytest.mark.parametrize("pregunta", [
    "¿Qué es barro" + " pues" * 6400 + " morado",
    "¿Qué es barro " + "a" * 32000,
    "¿Qué es barro" + " y" * 16000 + " morado",
    "¿Qué es el barro " * 1900,
])
def test_un_texto_largo_se_marca_pronto(pregunta):
    antes = time.perf_counter()
    entregado(pregunta, BARRO, marcar_parecidos=True)
    assert time.perf_counter() - antes < 0.2


@pytest.mark.parametrize("pregunta", [
    "¿Qué es el barro en llamas?", "¿Qué es el barro que sale cuando llueve?", "¿Qué es el barro o el lodo?",
])
def test_si_no_esta_claro_que_sea_otro_no_se_niega(pregunta):
    recibido, _ = entregado(pregunta, BARRO, marcar_parecidos=True)
    assert [f["coincidencia"] for f in recibido["resultados"]] == [DUDOSO]
    assert recibido["nota"] == NOTA + NOTA_DUDOSA


def test_con_dos_preguntadas_no_se_niega_ninguna_en_bloque():
    recibido, _ = entregado("¿Qué es COLFLUX y qué es el humo azul?", BARRO, marcar_parecidos=True)
    assert recibido["nota"] != NOTA_NO_ESTA and recibido["nota"].startswith(NOTA)


def test_con_varios_cada_uno_lleva_su_marca():
    recibido, _ = entregado("¿qué significa que el barro está cantando?", BARRO, VINAGRE, marcar_parecidos=True)
    assert [f["coincidencia"] for f in recibido["resultados"]] == [EL_MISMO, PARECIDO]
    assert recibido["nota"].startswith(NOTA) and "no está" in recibido["nota"]


def test_la_nota_no_repite_lo_que_escribio_la_persona():
    recibido, _ = entregado("¿Qué es el barro zanahoria?", BARRO, marcar_parecidos=True)
    assert "zanahoria" not in recibido["nota"]


def test_apagada_entrega_lo_mismo_de_antes():
    recibido, terminos = entregado("¿Qué es el barro morado?", BARRO)
    assert recibido == {"resultados": terminos["resultados"], "nota": NOTA}
    assert "coincidencia" not in terminos["resultados"][0]


def con_la_opcion(tmp_path, valor):
    """Un-agente con ese valor escrito en `marcar_parecidos`."""
    texto = (CARPETA / "un-agente.yaml").read_text(encoding="utf-8")
    assert texto.count("marcar_parecidos: true") == 1
    carpeta = tmp_path / CARPETA.name
    shutil.copytree(CARPETA, carpeta)
    (carpeta / "un-agente.yaml").write_text(texto.replace("marcar_parecidos: true", f"marcar_parecidos: {valor}"),
                                            encoding="utf-8")
    return cargar_arquitectura("un-agente", carpeta)


@pytest.mark.parametrize("escrito,valor", [("true", True), ("false", False)])
def test_lo_escrito_en_el_yaml_llega_a_la_pieza(tmp_path, escrito, valor):
    antes = con_la_opcion(tmp_path, escrito).agentes["general"].antes
    [definida] = [p for p in antes if p.nombre == "diccionario_previo"]
    assert definida.parametros["marcar_parecidos"] is valor
    [pieza] = construir([definida], Servicios(tools=ToolRegistry([])))
    assert pieza._marcar_parecidos is valor


@pytest.mark.parametrize("escrito", ['"si"', "1"])
def test_un_valor_que_no_es_true_ni_false_da_un_error_claro(tmp_path, escrito):
    with pytest.raises(ValueError, match="marcar_parecidos: debe ser true o false"):
        con_la_opcion(tmp_path, escrito)
