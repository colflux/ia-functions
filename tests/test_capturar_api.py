"""Captura de la API pública con dobles HTTP (httpx.MockTransport): sin red ni llaves."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from evaluacion import capturar_api as cap
from evaluacion.copia_api import FORMATO, cargar_copia, sha256_respuestas

BASE = "https://api-publica.colflux.test"


class Doble:
    """Backend de mentira: anota cada petición y responde según la ruta."""

    def __init__(self):
        self.peticiones: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.peticiones.append(req)
        ruta = req.url.path
        if ruta == "/api/auth/me/":
            return httpx.Response(401, json={"detail": "Las credenciales de autenticación no se proveyeron."})
        if ruta == "/api/geo/sitios/":
            return httpx.Response(200, json={"type": "FeatureCollection", "features": [{"properties": {"id": 105}}]})
        if ruta == "/api/proyectos/":
            return httpx.Response(200, json=[{"id": 3, "nombre": "Uno"}, {"id": 9, "nombre": "Dos"}])
        if ruta == "/api/etl/campos-destino/":
            return httpx.Response(200, json={"modelos": {}})
        if ruta == "/api/geo/series/":
            return httpx.Response(500, text="<html>error del servidor</html>")
        if ruta.startswith("/api/proyectos/"):
            return httpx.Response(200, json={"results": [], "vista": req.url.params["vista"]})
        return httpx.Response(200, json={"ruta": ruta, "consulta": str(req.url.query, "utf-8")})


@pytest.fixture
def doble():
    return Doble()


def _capturar(doble, rutas=cap.RUTAS_BASE, **extra):
    return cap.capturar(BASE + "/", list(rutas), transporte=httpx.MockTransport(doble), dormir=lambda s: None,
                        ahora=lambda: datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc), **extra)


def test_solo_get_por_la_lista_blanca_y_sin_llaves(doble):
    doc = _capturar(doble)
    assert {r.method for r in doble.peticiones} == {"GET"}
    assert [r.url.path for r in doble.peticiones] == [
        "/api/geo/sitios/", "/api/geo/resumen/", "/api/geo/series/", "/api/proyectos/", "/api/auth/me/",
        "/api/etl/campos-destino/"]
    for r in doble.peticiones:
        assert not {"authorization", "cookie", "x-api-key"} & {k.lower() for k in r.headers}
        assert str(r.url).startswith(BASE + "/api/")
    assert set(doc["respuestas"]) == set(cap.RUTAS_BASE)


def test_guarda_fecha_base_url_sha256_y_el_codigo_de_cada_ruta(doble):
    doc = _capturar(doble)
    assert doc["formato"] == FORMATO and doc["fecha"] == "2026-12-10T15:00:00Z" and doc["base_url"] == BASE
    assert doc["sha256"] == sha256_respuestas(doc["respuestas"])
    assert doc["respuestas"]["/api/auth/me/"]["estado"] == 401
    assert doc["respuestas"]["/api/geo/sitios/"]["estado"] == 200
    # un 500 no aborta la captura y su cuerpo (no JSON) queda como texto
    assert doc["respuestas"]["/api/geo/series/"] == {"estado": 500, "cuerpo": "<html>error del servidor</html>"}


def test_error_de_red_se_guarda_sin_abortar():
    def falla(req):
        raise httpx.ConnectError("sin ruta al host")

    doc = cap.capturar(BASE, ["/api/proyectos/"], transporte=httpx.MockTransport(falla), dormir=lambda s: None)
    r = doc["respuestas"]["/api/proyectos/"]
    assert r["estado"] is None and "ConnectError" in r["error"]


def test_datos_de_cada_proyecto_y_vista_solo_con_datos(doble):
    sin = _capturar(doble, ["/api/proyectos/"])
    assert list(sin["respuestas"]) == ["/api/proyectos/"]
    doble.peticiones.clear()
    doc = _capturar(doble, ["/api/proyectos/"], datos=True)
    rutas = list(doc["respuestas"])
    assert len(rutas) == 1 + 2 * len(cap.VISTAS_DATOS)
    assert "/api/proyectos/9/datos/?vista=cos&limite=5" in rutas
    assert all(cap.ruta_permitida(r) for r in rutas)


@pytest.mark.parametrize("ruta", [
    "/api/ia-carga/lotes/", "/api/auth/login/", "/admin/", "/api/geo/sitios", "/api/proyectos/abc/datos/",
    "/api/proyectos/1/datos/../../auth/", "//otro.host/api/geo/sitios/", "https://otro.host/api/geo/sitios/",
    "api/geo/sitios/", "/api/geo/sitios/ x", "/api/geo/sitios/#a", "/api/geo/sitios/\\x",
])
def test_rutas_fuera_de_la_lista_blanca_se_rechazan_sin_pedir_nada(doble, ruta):
    assert not cap.ruta_permitida(ruta)
    with pytest.raises(cap.ErrorCaptura, match="lista blanca"):
        _capturar(doble, [ruta])
    assert doble.peticiones == []


@pytest.mark.parametrize("ruta", [
    "/api/geo/resumen/?nivel=sitio",
    "/api/geo/resumen/?nivel=sitio&gas=CH4&sitio=105&categoria=flujos",
    "/api/geo/resumen/?nivel=departamento&categoria=cos",
    "/api/geo/series/?gas=CO2&sitio=105&desde=2024-01-01&hasta=2024-12-31T23:59:59",
    "/api/geo/series/?gas=N2O&vereda=3&municipio=7&departamento=2",
    "/api/proyectos/9/datos/?vista=submuestra_gei&limite=5&offset=10&sitio=105",
])
def test_consultas_con_claves_permitidas(ruta):
    assert cap.ruta_permitida(ruta)


@pytest.mark.parametrize("ruta", [
    "/api/geo/resumen/?token=abc",                          # clave fuera de la lista
    "/api/proyectos/9/datos/?vista=cos&filtros=x",          # filtros lleva JSON: no se captura
    "/api/geo/resumen/?nivel=sitio&nivel=municipio",        # clave repetida
    "/api/geo/resumen/?nivel",                              # sin «=»
    "/api/geo/resumen/?nivel=",                             # valor vacío
    "/api/geo/resumen/?nivel=sitio&",                       # par vacío
    "/api/geo/resumen/?",                                   # «?» sin consulta
    "/api/geo/resumen/?nivel=%2Fadmin",                     # valor codificado
    "/api/geo/resumen/?nivel=a+b",
    "/api/geo/resumen/?nivel=sitio;gas=CO2",
    "/api/geo/resumen/?nivel=<script>",
    "/api/geo/resumen/?nivel='1",
    "/api/geo/resumen/?nivel=sitió",                        # fuera de ASCII
    "/api/geo/resumen/?NIVEL=sitio",
])
def test_consultas_con_claves_o_valores_no_permitidos(doble, ruta):
    assert not cap.ruta_permitida(ruta)
    with pytest.raises(cap.ErrorCaptura, match="lista blanca"):
        _capturar(doble, [ruta])
    assert doble.peticiones == []


@pytest.mark.parametrize("url", ["", "ftp://x", "https://api.test/api", "https://api.test/?a=1",
                                 "https://usuario:clave@api.test"])
def test_base_url_invalida(url):
    with pytest.raises(cap.ErrorCaptura):
        cap.normalizar_base(url)


def test_la_copia_se_escribe_y_el_ejecutor_la_puede_leer(doble, tmp_path):
    doc = _capturar(doble)
    destino = cap.escribir(doc, tmp_path / "datos" / "copia_api.json")
    assert (destino.stat().st_mode & 0o777) == 0o600
    copia = cargar_copia(destino)
    assert copia.base_url == BASE and copia.sha256 == doc["sha256"]
    assert copia.cuerpo("/api/proyectos/")[0]["id"] == 3
    assert not list(tmp_path.rglob("*.tmp"))


def test_la_salida_dentro_del_repo_solo_en_resultados_o_datos(tmp_path):
    assert cap.validar_salida(tmp_path / "x.json") == (tmp_path / "x.json").resolve()
    assert cap.validar_salida(cap.RESULTADOS / "copia.json").name == "copia.json"
    # evaluacion/datos/: la carpeta de la copia en la guía, ignorada por git como resultados/
    assert cap.validar_salida(cap.DATOS / "copia_api.json") == (cap.DATOS / "copia_api.json").resolve()
    assert cap.validar_salida(cap.RAIZ / "evaluacion" / "datos" / "copia_api.json").name == "copia_api.json"
    with pytest.raises(cap.ErrorCaptura, match="dentro del repositorio"):
        cap.validar_salida(cap.RAIZ / "copia_api.json")


def test_linea_de_comandos_con_banco_y_sin_red(doble, tmp_path, monkeypatch, capsys):
    (tmp_path / "b.yaml").write_text("""
rubrica: [{id: r, descripcion: d, escala: {min: 0, max: 1}}]
preguntas:
  - {id: A, tipo: datos, texto: "sitio {s}", respuesta_esperada: y,
     parametros: {s: "copia:/api/geo/sitios/|features[0].properties.id"},
     valores_esperados: ["copia:/api/geo/series/?gas=CH4&sitio=105|resultados|contar"]}
""")
    real = httpx.Client
    monkeypatch.setattr(cap.httpx, "Client", lambda **k: real(**{**k, "transport": httpx.MockTransport(doble)}))
    monkeypatch.setattr(cap.time, "sleep", lambda s: None)
    salida = tmp_path / "copia.json"
    assert cap.main(["--salida", str(salida), "--base-url", BASE, "--banco", str(tmp_path), "--pausa", "0"]) == 0
    assert "/api/geo/series/?gas=CH4&sitio=105" in json.loads(salida.read_text())["respuestas"]
    assert "sha256" in capsys.readouterr().out
    # sin base-url o con salida dentro del repo: error claro, sin pedir nada
    monkeypatch.delenv("EVAL_API_PUBLICA_URL", raising=False)
    capsys.readouterr()
    assert cap.main(["--salida", str(tmp_path / "otra.json")]) == 2
    assert "falta EVAL_API_PUBLICA_URL" in capsys.readouterr().err
    assert cap.main(["--salida", str(cap.RAIZ / "copia.json"), "--base-url", BASE]) == 2


def _main_con_doble(monkeypatch, manejador, *args):
    real = httpx.Client
    monkeypatch.setattr(cap.httpx, "Client", lambda **k: real(**{**k, "transport": httpx.MockTransport(manejador)}))
    monkeypatch.setattr(cap.time, "sleep", lambda s: None)
    return cap.main(["--pausa", "0", *args])


def test_toma_eval_api_publica_url_y_no_backend_api_base_url(doble, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EVAL_API_PUBLICA_URL", BASE)
    monkeypatch.setenv("BACKEND_API_BASE_URL", "http://host.docker.internal:8000")  # la del stack local
    assert _main_con_doble(monkeypatch, doble, "--salida", str(tmp_path / "c.json")) == 0
    assert json.loads((tmp_path / "c.json").read_text())["base_url"] == BASE
    assert f"Se captura de {BASE} (EVAL_API_PUBLICA_URL del .env)." in capsys.readouterr().err
    assert {str(r.url.host) for r in doble.peticiones} == {"api-publica.colflux.test"}


@pytest.mark.parametrize("url", ["http://host.docker.internal:8000", "http://localhost:8000", "http://127.0.0.1",
                                 "http://api.localhost"])
def test_direccion_local_se_rechaza_sin_pedir(doble, tmp_path, monkeypatch, capsys, url):
    monkeypatch.setenv("EVAL_API_PUBLICA_URL", url)
    assert _main_con_doble(monkeypatch, doble, "--salida", str(tmp_path / "c.json")) == 2
    err = capsys.readouterr().err
    assert "es local" in err and "EVAL_API_PUBLICA_URL" in err and doble.peticiones == []
    assert not (tmp_path / "c.json").exists()


def test_completar_en_la_variable_es_falta(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EVAL_API_PUBLICA_URL", "COMPLETAR")
    assert cap.main(["--salida", str(tmp_path / "c.json")]) == 2
    assert "falta EVAL_API_PUBLICA_URL" in capsys.readouterr().err


def test_sin_respuesta_de_ninguna_ruta_no_escribe_la_copia(tmp_path, monkeypatch, capsys):
    def caida(req):
        raise httpx.ConnectError("sin conexión", request=req)
    monkeypatch.setenv("EVAL_API_PUBLICA_URL", BASE)
    assert _main_con_doble(monkeypatch, caida, "--salida", str(tmp_path / "c.json")) == 2
    err = capsys.readouterr().err
    assert "5 de 5 rutas de datos sin respuesta o con error del servidor" in err
    assert "la copia no se escribió. Revisa EVAL_API_PUBLICA_URL" in err
    assert not (tmp_path / "c.json").exists()


def test_mas_de_la_mitad_con_error_no_escribe_y_pocas_si(doble, tmp_path, monkeypatch):
    # 1 de 5 con error (series): sirve; el 401 de /api/auth/me/ no cuenta como falla
    assert cap.rutas_fallidas(_capturar(doble)["respuestas"]) == (["/api/geo/series/"], 5)

    def casi_caida(req):
        if req.url.path in ("/api/geo/sitios/", "/api/geo/resumen/"):
            return httpx.Response(502, text="pasarela")
        return doble(req)  # además, /api/geo/series/ da 500: 3 de 5
    monkeypatch.setenv("EVAL_API_PUBLICA_URL", BASE)
    assert _main_con_doble(monkeypatch, casi_caida, "--salida", str(tmp_path / "c.json")) == 2
    assert not (tmp_path / "c.json").exists()


def test_validar_salida_nombra_lo_que_se_guarda():
    with pytest.raises(cap.ErrorCaptura, match="la corrida no puede quedar dentro del repositorio .*evaluacion/datos/"):
        cap.validar_salida(cap.RAIZ / "evaluacion", que="la corrida")
    assert cap.validar_salida(cap.RESULTADOS / "x") == (cap.RESULTADOS / "x").resolve()


def test_ayuda_sin_marcas(capsys):
    with pytest.raises(SystemExit):
        cap.main(["--help"])
    ayuda = capsys.readouterr().out
    assert "``" not in ayuda and "::" not in ayuda and "copia_api.json \\\n" in ayuda
