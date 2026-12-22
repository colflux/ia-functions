"""``evaluacion.medir_seleccion``: comprueba sin red ni llaves la selección y el prompt de «un-agente».

Las probabilidades son inventadas y se escriben con la misma clave que usa ``medir_intencion``. La red está
bloqueada y las llaves vacías por ``conftest.py``."""

import json
import os

import pytest

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.adapters.clasificacion.jev import ClasificadorJev
from app.domain.ports.clasificador_intencion import TEMAS
from app.domain.services.piezas.seleccion_herramientas import SeleccionHerramientas
from evaluacion import medir_seleccion as ms
from evaluacion.medir_intencion import Caso, _textos_clasificador, clave

DEFINICION = cargar_arquitectura("un-agente")
DATOS = Caso("P1", "¿cuánto metano hubo en el punto 4?", frozenset({"datos"}))
CAMPO = Caso("P2", "¿qué significa anaeróbico y qué dice la wiki?", frozenset({"campo", "documentos"}))
DICTADO = Caso("P3", "anote 4 de co2 en el punto 12", frozenset({"carga"}))
FUERA = Caso("P4", "¿quién ganó el mundial?", frozenset())


def fila(caso, **temas):
    return {"clave": clave(caso, DEFINICION.clasificador.modelo, _textos_clasificador()), "id": caso.id, "ok": True,
            "es_del_tema": 0.9, "temas": {t: temas.get(t, 0.05) for t in TEMAS}}


@pytest.fixture
def archivo(tmp_path):
    def escribir(*filas):
        ruta = tmp_path / "respuestas.jsonl"
        ruta.write_text("".join(json.dumps(f) + "\n" for f in filas), encoding="utf-8")
        return ruta
    return escribir


@pytest.fixture
def propias(monkeypatch):
    def poner(*casos):
        monkeypatch.setattr(ms, "casos_propios", lambda nombre: list(casos) if nombre == ms.AJUSTE else [])
    return poner


def test_corre_sin_red_ni_llaves(archivo, propias, capsys, monkeypatch):
    def prohibido(*args, **kwargs):
        raise AssertionError("no se puede crear el cliente de JEV")

    monkeypatch.setattr(ClasificadorJev, "__init__", prohibido)
    assert os.environ["TYPESAFE_API_KEY"] == os.environ["CEREBRAS_API_KEY"] == ""
    propias(DATOS, FUERA)
    ruta = archivo(fila(DATOS, datos=0.9), fila(FUERA))
    antes = ruta.read_bytes()

    assert ms.main(["--respuestas", str(ruta)]) == 0
    salida = capsys.readouterr().out
    assert "Preguntas: 2; con temas: 1" in salida
    assert "todas las herramientas de sus temas: 1 de 1" in salida
    assert ruta.read_bytes() == antes and list(ruta.parent.iterdir()) == [ruta]  # solo lee


def test_usa_la_seleccion_y_el_prompt_del_motor(archivo, monkeypatch):
    hechas = ms.guardadas(archivo(fila(DATOS, datos=0.9)))
    [r] = ms.medir(DEFINICION, [DATOS], hechas)
    general = DEFINICION.agentes["general"]
    primera = general.herramientas.primera_vuelta
    assert set(r.ofrecidas) == set(primera.siempre) | set(primera.por_tema["datos"])
    assert r.bloques == ("registro",) and len(r.prompt) < len(general.prompt)

    # Si cambia la selección del motor, cambia lo que se mide.
    monkeypatch.setattr(SeleccionHerramientas, "primera_vuelta", lambda self, turno: turno.disponibles[:1])
    [r] = ms.medir(DEFINICION, [DATOS], hechas)
    assert len(r.ofrecidas) == 1 and r.por_limites == r.ofrecidas


def test_dice_cuales_no_las_reciben_y_separa_el_motor_de_los_limites(archivo, propias, capsys):
    propias(DATOS, CAMPO, DICTADO)
    ruta = archivo(fila(DATOS, datos=0.9), fila(CAMPO, campo=0.9), fila(DICTADO, carga=0.9))
    assert ms.main(["--respuestas", str(ruta)]) == 0
    salida = capsys.readouterr().out
    assert "todas las herramientas de sus temas: 1 de 3" in salida
    assert "Solo por los límites: 2 de 3" in salida and "faltan P2" in salida
    assert "faltan consultar_archivos_subidos, consultar_observaciones_grupo" in salida
    assert "P3 «anote 4 de co2 en el punto 12» (carga): contestada con un texto fijo" in salida
    assert "con el bloque «registro»: 1" in salida and "con el bloque «excel»: 0" in salida
    assert "se ahorran" in salida


def test_con_sesion_va_la_de_los_grupos(archivo):
    hechas = ms.guardadas(archivo(fila(DATOS, datos=0.9)))
    [sin], [con] = ms.medir(DEFINICION, [DATOS], hechas), ms.medir(DEFINICION, [DATOS], hechas, con_sesion=True)
    assert set(con.ofrecidas) - set(sin.ofrecidas) == {"consultar_observaciones_grupo"}


def test_sin_probabilidades_no_cuenta_como_cubierta(archivo, propias, capsys):
    propias(DATOS, CAMPO)
    # La de CAMPO está, pero quedó de otros textos del clasificador (otra clave) y la otra falló.
    vieja = {**fila(CAMPO, campo=0.9, documentos=0.9), "clave": "otra"}
    fallida = {**fila(CAMPO), "ok": False}
    assert ms.main(["--respuestas", str(archivo(fila(DATOS, datos=0.9), vieja, fallida))]) == 1
    salida = capsys.readouterr().out
    assert "todas las herramientas de sus temas: 1 de 2" in salida
    assert "SIN PROBABILIDADES guardadas: 1 (no cuentan como cubiertas): P2" in salida
    assert "Solo por los límites: 1 de 2" in salida


@pytest.mark.parametrize("contenido,mensaje", [
    (None, "no existe el archivo de probabilidades"),
    ("", "no tiene ninguna respuesta de JEV utilizable"),
    ('[1]\n{"ok": true, "clave": "x", "es_del_tema": 0.5, "temas": {"datos": "mucho"}}\n{cortada',
     "no tiene ninguna respuesta de JEV utilizable"),
])
def test_archivo_que_no_sirve(tmp_path, capsys, contenido, mensaje):
    ruta = tmp_path / "respuestas.jsonl"
    if contenido is not None:
        ruta.write_text(contenido, encoding="utf-8")
    assert ms.main(["--respuestas", str(ruta)]) == 2
    captura = capsys.readouterr()
    assert mensaje in captura.err and captura.out == ""


def test_una_arquitectura_sin_temas_se_rechaza(archivo, capsys):
    assert ms.main(["--respuestas", str(archivo(fila(DATOS))), "--arquitectura", "actual"]) == 2
    assert "no elige herramientas por tema" in capsys.readouterr().err


def test_el_banco_se_informa_aparte(archivo, propias, capsys, monkeypatch):
    propias(DATOS)
    monkeypatch.setattr(ms, "casos_banco", lambda: [Caso("B1", "¿qué dice la wiki?", None)])
    ruta = archivo(fila(DATOS, datos=0.9))
    assert ms.main(["--respuestas", str(ruta), "--banco"]) == 1
    salida = capsys.readouterr().out
    assert "Solo informe: el banco no sirve para elegir límites." in salida
    assert "mixtas sin lista de temas, que no se pueden comprobar: 1" in salida
