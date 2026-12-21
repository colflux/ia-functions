"""Un solo agente de imágenes para la web y los grupos, con su modelo en el YAML.

Con actual.yaml el comportamiento lo fija test_archivos_y_grupos_caracterizacion.py. Aquí se
activan otras arquitecturas y se entra por las rutas HTTP con el container real. Gemini es un
doble en la salida HTTP: sin red, sin base de datos y sin modelos reales.
"""

from __future__ import annotations

import base64
import json
import logging

import httpx
import pytest
import test_archivos_y_grupos_caracterizacion as car
import test_arquitectura_archivos as archivos

from app import main
from app.adapters.arquitectura import cargador
from app.bootstrap import container as c
from app.config import settings
from app.domain.arquitectura import catalogo
from app.domain.arquitectura.prompts import rellenar
from app.domain.services.atributos_sitio import esquema_para_prompt
from app.domain.services.piezas.relacionar_imagen import CONSTRUCTORES_IMAGEN

mundo = car.mundo  # las fixtures de esas pruebas
activar = archivos.activar

DEL_ENV = "modelo-de-imagen-de-prueba"  # IMAGE_MODEL en la caracterización
LLAVE = "AIza" + "Falsa9012" * 3        # con aspecto de llave; no es real
MODELO = "    modelo: env_imagenes"
DETALLAR = "    en_segundo_plano:\n      - detallar_foto: { agente: imagenes, instruccion: detallar_foto }\n"
DICCIONARIO = "      - relacionar_diccionario: { parecido_minimo: 0.86, max_terminos: 2 }\n"
MEDICIONES = "      - relacionar_mediciones: { gases: [CO2, CH4] }\n"
# La web sigue con «imagenes»; los grupos pasan a otro agente, con otro modelo.
DOS_AGENTES = (
    ("    agente: imagenes\n    instruccion: observar_foto", "    agente: ojos\n    instruccion: observar_foto"),
    ("detallar_foto: { agente: imagenes,", "detallar_foto: { agente: ojos,"),
    ("    instrucciones: [revisar_imagen, observar_foto, detallar_foto]",
     "    instrucciones: [revisar_imagen]\n"
     "  ojos: { modelo: vision_b, instrucciones: [observar_foto, detallar_foto] }"),
)


def _es_gemini(peticion: httpx.Request) -> bool:
    return peticion.url.host == "generativelanguage.googleapis.com"


class HttpConUso(car.HttpFalso):
    """El doble de la caracterización, pero Gemini informa los tokens, como el de verdad.
    `error` es el cuerpo con el que rechaza todas las llamadas; `extra`, lo que cambia en sus
    respuestas."""

    error: dict | None = None
    extra: dict = {}

    def __call__(self, peticion: httpx.Request) -> httpx.Response:
        if self.error and _es_gemini(peticion):
            return httpx.Response(400, json=self.error, request=peticion)
        respuesta = super().__call__(peticion)
        if not _es_gemini(peticion) or respuesta.status_code != 200:
            return respuesta
        uso = {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200}
        return httpx.Response(200, json={**respuesta.json(), "usage": uso, **self.extra}, request=peticion)


@pytest.fixture
def fotos(activar, monkeypatch):
    """Activa una variante de actual.yaml con dos perfiles de Gemini disponibles."""
    monkeypatch.setattr(archivos, "PERFILES", "modelos:\n"
                        "  vision_a: { proveedor: gemini, modelo: gemini-a }\n"
                        "  vision_b: { proveedor: gemini, modelo: gemini-b }\n")
    monkeypatch.setattr(settings, "precios_llm", {"gemini-a": [1.0, 10.0]})

    def _activar(*cambios: tuple[str, str]) -> car.Mundo:
        m = activar(*cambios)
        m.http = HttpConUso(m.registro)
        return m

    return _activar


def _web_y_grupo(m) -> None:
    """Las tres instrucciones: una foto en la web y una en un grupo, con su detalle."""
    car._foto_web(m, car.REVISION)
    m.http.gemini = [car.OBSERVACION, car.DETALLE]
    car._foto_grupo(m)


def _modelos(m) -> list[str]:
    return [llamada["modelo"] for llamada in m.registro.gemini]


def _detalles(m) -> list[tuple[int, str]]:
    return [(e["id"], e["modelo"]) for e in m.registro.base if e["operacion"] == "guardar_detalle"]


def _filas(m) -> list[tuple[str, str]]:
    return [(r.componente, r.modelo) for r in m.consumo]


def _mensaje(m) -> str:
    return m.registro.respuestas[-1]["cuerpo"]["mensaje"]


# ── el modelo ─────────────────────────────────────────────────────────────

def test_el_modelo_de_las_tres_instrucciones_se_cambia_en_un_solo_lugar(fotos):
    m = fotos((MODELO, "    modelo: vision_a"))
    _web_y_grupo(m)
    assert _modelos(m) == ["gemini-a"] * 3
    assert _detalles(m) == [(1, "gemini-a")]
    # Cada llamada lleva solo su instrucción y su foto: ni las otras dos ni lo respondido antes.
    textos = cargador.cargar_arquitectura("actual").agentes["imagenes"].instrucciones
    esperados = [rellenar("imagen", textos["revisar_imagen"], descripcion=car.IMAGEN),
                 rellenar("foto_de_grupo", textos["observar_foto"], esquema=esquema_para_prompt()),
                 textos["detallar_foto"]]
    for llamada, texto in zip(m.registro.gemini, esperados, strict=True):
        (mensaje,) = llamada["mensajes"]
        assert mensaje["partes"] == [
            {"texto": texto}, {"imagen": "data:image/jpeg;base64", "sha256": car.sha(car.FOTO)}]


def test_la_web_y_los_grupos_con_agentes_y_modelos_distintos(fotos):
    m = fotos((MODELO, "    modelo: vision_a"), *DOS_AGENTES)
    _web_y_grupo(m)
    assert _modelos(m) == ["gemini-a", "gemini-b", "gemini-b"]
    assert _filas(m) == [("imagenes", "gemini-a"), ("agente:ojos", "gemini-b"), ("agente:ojos", "gemini-b")]
    assert _detalles(m) == [(1, "gemini-b")]


def test_la_instruccion_la_elige_la_definicion(fotos):
    m = fotos(("agente: imagenes, instruccion: detallar_foto }", "agente: imagenes, instruccion: otro_documento }"),
              ("observar_foto, detallar_foto]", "observar_foto, otro_documento]"))
    m.http.gemini = [car.OBSERVACION, car.DETALLE]
    car._foto_grupo(m)
    assert m.registro.gemini[1]["mensajes"][0]["partes"][0] == {"texto": "Otro documento."}


def test_completar_pendientes_usa_el_agente_del_paso(fotos):
    m = fotos(*DOS_AGENTES)
    car._pendientes(m)
    m.http.gemini = [car.DETALLE, car.DETALLE]
    assert m.pedir("POST", "/grupos/fotos/detallar", headers=car.GRUPOS) == {"pendientes": 3, "ia_disponible": True}
    assert _detalles(m) == [(1, "gemini-b"), (2, "gemini-b")]


def test_sin_el_paso_detallar_foto_no_se_detalla_nada(fotos):
    m = fotos((DETALLAR, ""), (", detallar_foto]", "]"))
    m.http.gemini = [car.OBSERVACION]
    car._foto_grupo(m)
    assert m.registro.base[0]["mensaje"]["ia_descripcion"] == car.OBSERVACION["descripcion"]
    car._pendientes(m)
    assert m.pedir("POST", "/grupos/fotos/detallar", headers=car.GRUPOS) == {"pendientes": 3, "ia_disponible": False}
    assert len(m.registro.gemini) == 1 and _detalles(m) == []


def test_con_un_perfil_y_sin_la_llave_no_arranca(fotos, monkeypatch):
    fotos((MODELO, "    modelo: vision_a"))
    monkeypatch.setattr(main, "init_schema", lambda: pytest.fail("no debe tocar la base"))
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(RuntimeError, match=r"modelos\.vision_a.*falta GEMINI_API_KEY.*imagenes"):
        main.on_startup()
    # Tampoco queda a medias si alguien arma el servicio sin pasar por el arranque.
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        c.get_observador_fotos()


# ── el consumo ────────────────────────────────────────────────────────────

def test_cada_llamada_deja_una_fila_con_su_costo(fotos):
    m = fotos((MODELO, "    modelo: vision_a"))
    _web_y_grupo(m)
    assert len(m.consumo) == len(m.registro.gemini) == 3
    for fila in m.consumo:
        assert (fila.componente, fila.proveedor, fila.modelo) == ("imagenes", "gemini", "gemini-a")
        assert (fila.tokens_entrada, fila.tokens_salida, fila.estimado) == (1000, 200, False)
        assert fila.costo_usd == pytest.approx(0.003)
        assert fila.origen == "produccion" and fila.conversacion_id is None


def test_actual_anota_el_modelo_del_env_y_sin_precio_no_inventa_costo(fotos):
    m = fotos()
    _web_y_grupo(m)
    assert _filas(m) == [("imagenes", DEL_ENV)] * 3
    assert {r.costo_usd for r in m.consumo} == {None}


def test_sin_usage_se_estima_sin_contar_la_imagen(fotos):
    m = fotos()
    m.http = car.HttpFalso(m.registro)  # este no informa tokens
    m.http.gemini = [{**car.OBSERVACION, "relacionado": False}]
    car._foto_grupo(m, car.FOTO * 10_000)
    (fila,) = m.consumo
    assert fila.estimado and 0 < fila.tokens_entrada < 2_000


def test_si_el_registro_falla_la_foto_se_procesa_igual(fotos, caplog):
    m = fotos()
    c.get_consumo_repository().registrar.side_effect = RuntimeError("la base de consumo no responde")
    with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
        _web_y_grupo(m)
    assert m.registro.respuestas[0]["cuerpo"]["aceptado"] and m.registro.respuestas[1]["cuerpo"]["guardado"]
    assert _detalles(m) == [(1, DEL_ENV)]
    assert caplog.text.count("no se pudo registrar la llamada de imagenes") == 3


def test_con_el_registro_apagado_no_hay_filas(fotos, monkeypatch):
    m = fotos()
    monkeypatch.setattr(settings, "consumo_registro", False)
    _web_y_grupo(m)
    assert m.consumo == [] and len(m.registro.gemini) == 3


def test_una_llamada_que_falla_no_deja_fila(fotos):
    """Como en los de texto: no se cobró nada. La web avisa y no guarda; el grupo sí guarda."""
    m = fotos()
    car._foto_web(m, car.CAIDO)
    assert m.registro.respuestas[-1]["codigo"] == 502 and m.bucket.objetos == {}
    car._foto_grupo(m)
    assert m.registro.respuestas[-1]["cuerpo"]["guardado"] and len(m.bucket.objetos) == 1
    assert m.consumo == []


def test_una_respuesta_bloqueada_se_anota_y_es_ilegible(fotos):
    """Gemini puede contestar sin ninguna opción: se cobra, y no se entiende."""
    m = fotos()
    m.http.extra = {"choices": []}
    car._foto_web(m, car.REVISION)
    assert m.registro.respuestas[-1]["codigo"] == 502 and m.bucket.objetos == {}
    assert _filas(m) == [("imagenes", DEL_ENV)]


# ── lo que nunca queda escrito ────────────────────────────────────────────

def test_ni_la_imagen_ni_la_llave_quedan_en_el_log_ni_en_las_filas(fotos, monkeypatch, caplog):
    foto = base64.b64encode(car.FOTO).decode()
    m = fotos()
    monkeypatch.setattr(settings, "gemini_api_key", LLAVE)
    with caplog.at_level(logging.DEBUG):  # todo, también lo de las librerías
        _web_y_grupo(m)
        assert len(m.consumo) == 3
        # Un error de Gemini puede repetir la llave y lo que se le envió.
        m.http.error = {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                  "message": f"Consumer 'api_key:{LLAVE}' suspended; invalid value \"{foto}\""}}
        m.subir("otra.jpg", car.FOTO + b" otra", car.IMAGEN, tipo="image/jpeg")
        assert m.registro.respuestas[-1]["codigo"] == 502
        car._foto_grupo(m)
    assert "gemini: HTTP 400 INVALID_ARGUMENT" in caplog.text  # la causa sí queda
    escrito = "".join((caplog.text, repr(m.consumo), json.dumps(m.registro.respuestas),
                       *(str(vars(r)) for r in caplog.records)))
    for secreto in (LLAVE, foto[:24], repr(car.FOTO)[2:-1]):
        assert secreto not in escrito


# ── relacionar la imagen ──────────────────────────────────────────────────

def test_el_parecido_cambia_los_terminos(fotos):
    m = fotos((DICCIONARIO, DICCIONARIO.replace("0.86", "0.9")))
    car._foto_web(m, car.REVISION)
    assert "«Suelo negro»" in _mensaje(m) and "«Pajonal»" in _mensaje(m)
    assert "«Agua de té»" not in _mensaje(m)  # 0,87
    assert {q["min_score"] for q in m.registro.consultas if "indice" in q} == {0.9}


@pytest.mark.parametrize("maximo", [1, 3])
def test_el_maximo_de_terminos(fotos, maximo):
    m = fotos((DICCIONARIO, DICCIONARIO.replace("max_terminos: 2", f"max_terminos: {maximo}")))
    car._foto_web(m, car.REVISION)
    assert _mensaje(m).count("En el diccionario de campo") == maximo


def test_los_gases_y_su_orden(fotos):
    m = fotos((MEDICIONES, MEDICIONES.replace("[CO2, CH4]", "[N2O, CO2]")))
    car._foto_web(m, car.REVISION)
    assert [q["argumentos"]["gas"] for q in m.registro.consultas if "herramienta" in q] == ["N2O", "CO2"]
    assert "N2O: sin mediciones; CO2: 12 mediciones" in _mensaje(m) and "CH4" not in _mensaje(m)


def test_las_piezas_van_en_el_orden_de_la_definicion(fotos):
    m = fotos((DICCIONARIO + MEDICIONES, MEDICIONES + DICCIONARIO))
    car._foto_web(m, car.REVISION)
    assert _mensaje(m).index("Mediciones que ya hay") < _mensaje(m).index("En el diccionario de campo")


@pytest.mark.parametrize("quitar, queda, falta", [
    (DICCIONARIO, "Mediciones que ya hay", "En el diccionario de campo"),
    (MEDICIONES, "En el diccionario de campo", "Mediciones que ya hay"),
], ids=["diccionario", "mediciones"])
def test_quitar_una_pieza_quita_solo_lo_suyo(fotos, quitar, queda, falta):
    m = fotos((quitar, ""))
    car._foto_web(m, car.REVISION)
    assert queda in _mensaje(m) and falta not in _mensaje(m)


def test_sin_piezas_la_imagen_se_guarda_sin_relacion(fotos):
    m = fotos(("    despues:\n" + DICCIONARIO + MEDICIONES, ""))
    car._foto_web(m, car.REVISION)
    assert m.registro.respuestas[-1]["cuerpo"]["aceptado"] and m.registro.consultas == []
    assert "Relación con lo que ya hay" not in _mensaje(m) + m.registro.indice[0]["texto"]


# ── una sola pieza ────────────────────────────────────────────────────────

def test_una_sola_pieza_le_envia_imagenes_a_gemini():
    app = cargador.CARPETA.parent
    envian = [r.relative_to(app).as_posix() for r in app.rglob("*.py") if "image_url" in r.read_text(encoding="utf-8")]
    assert envian == ["adapters/vision/gemini_imagenes.py"]
    grupos = (app / "api/grupos.py").read_text(encoding="utf-8").lower()
    assert not [x for x in ("image_model", "gemini_api_key", "app.adapters", "openai") if x in grupos]


def test_estan_todas_las_piezas_de_imagen_del_catalogo():
    assert set(CONSTRUCTORES_IMAGEN) == {n for n, p in catalogo.PIEZAS.items() if p.entrada == "imagen"}
