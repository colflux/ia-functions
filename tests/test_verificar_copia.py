"""Verificación de la copia de la API después de la corrida, con dobles HTTP: sin red ni llaves."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from evaluacion import capturar_api as cap
from evaluacion import verificar_copia as ver
from evaluacion.copia_api import cargar_copia, sha256_respuestas
from evaluacion.esquema import ARCHIVO_CORRIDA, ESQUEMA

BASE = "https://api-publica.colflux.test"
RUTAS = ["/api/geo/sitios/", "/api/proyectos/", "/api/auth/me/",
         "/api/proyectos/3/datos/?vista=cos&limite=5"]


class Doble:
    """Backend de mentira cuyos datos se pueden cambiar entre la captura y la verificación."""

    def __init__(self):
        self.peticiones: list[httpx.Request] = []
        self.sitios = [{"properties": {"id": 105}}]
        self.caida: set[str] = set()

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.peticiones.append(req)
        ruta = req.url.path
        if ruta in self.caida:
            raise httpx.ConnectError("sin ruta al host")
        if ruta == "/api/auth/me/":
            return httpx.Response(401, json={"detail": "Las credenciales de autenticación no se proveyeron."})
        if ruta == "/api/geo/sitios/":
            return httpx.Response(200, json={"type": "FeatureCollection", "features": self.sitios})
        if ruta == "/api/proyectos/":
            return httpx.Response(200, json=[{"id": 3, "nombre": "Uno"}])
        return httpx.Response(200, json={"results": [], "vista": req.url.params.get("vista")})


@pytest.fixture
def doble():
    return Doble()


@pytest.fixture
def corrida(doble, tmp_path):
    """Una copia capturada con el doble y una corrida que la usó."""
    doc = cap.capturar(BASE, RUTAS, transporte=httpx.MockTransport(doble), dormir=lambda s: None,
                       ahora=lambda: datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc))
    ruta_copia = cap.escribir(doc, tmp_path / "datos" / "copia_api.json")
    carpeta = tmp_path / "resultados" / "prueba"
    carpeta.mkdir(parents=True)
    contenido = json.dumps({"esquema": ESQUEMA, "corrida": {"id": "prueba"},
                            "copia_api": cargar_copia(ruta_copia).registro(), "resultados": []})
    (carpeta / ARCHIVO_CORRIDA).write_text(contenido, encoding="utf-8")
    doble.peticiones.clear()
    return {"copia": ruta_copia, "carpeta": carpeta, "contenido": contenido}


def _verificar(doble, copia, **extra):
    pausas: list[float] = []
    doc = ver.verificar(cargar_copia(copia), transporte=httpx.MockTransport(doble), dormir=pausas.append,
                        ahora=lambda: datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc), **extra)
    return doc, pausas


def test_sin_cambios_pide_las_mismas_rutas_solo_get_y_con_pausa(doble, corrida):
    doc, pausas = _verificar(doble, corrida["copia"], pausa_s=1.5)
    assert {r.method for r in doble.peticiones} == {"GET"}
    assert [str(r.url).removeprefix(BASE) for r in doble.peticiones] == RUTAS
    for r in doble.peticiones:
        assert not {"authorization", "cookie", "x-api-key"} & {k.lower() for k in r.headers}
    assert pausas == [1.5] * (len(RUTAS) - 1)
    copia = cargar_copia(corrida["copia"])
    assert doc == {
        "fecha": "2026-12-11T09:30:00Z", "base_url": BASE, "fecha_copia": "2026-12-10T12:00:00Z",
        "rutas_verificadas": len(RUTAS), "sha256_copia": copia.sha256, "sha256_ahora": copia.sha256,
        "sin_cambios": True, "rutas_cambiadas": [], "rutas_con_error": [],
    }
    # la huella es la misma función canónica de la copia
    assert doc["sha256_ahora"] == sha256_respuestas(copia.respuestas)


def test_con_cambios_lista_las_rutas_que_cambiaron(doble, corrida):
    doble.sitios = [{"properties": {"id": 105}}, {"properties": {"id": 7}}]
    doc, _ = _verificar(doble, corrida["copia"])
    assert not doc["sin_cambios"] and doc["sha256_ahora"] != doc["sha256_copia"]
    assert doc["rutas_cambiadas"] == ["/api/geo/sitios/"] and doc["rutas_con_error"] == []


def test_error_de_red_va_aparte_y_no_como_cambio(doble, corrida):
    doble.caida = {"/api/proyectos/"}
    doc, _ = _verificar(doble, corrida["copia"])
    assert doc["rutas_con_error"] == ["/api/proyectos/"] and doc["rutas_cambiadas"] == []
    assert not doc["sin_cambios"]


def _main(doble, monkeypatch, *argv):
    real = httpx.Client
    monkeypatch.setattr(cap.httpx, "Client", lambda **k: real(**{**k, "transport": httpx.MockTransport(doble)}))
    return ver.main([*argv, "--pausa", "0"])


@pytest.mark.parametrize("cambio,codigo,mensaje", [
    (None, 0, "no cambiaron"),
    ("datos", 1, "CAMBIARON en 1 ruta: /api/geo/sitios/"),
    ("red", 2, "error de red"),
])
def test_linea_de_comandos_escribe_en_la_corrida_sin_tocar_corrida_json(
        doble, corrida, monkeypatch, capsys, cambio, codigo, mensaje):
    if cambio == "datos":
        doble.sitios = []
    elif cambio == "red":
        doble.caida = {"/api/auth/me/"}
    # acepta la carpeta o el corrida.json
    destino = corrida["carpeta"] / (ARCHIVO_CORRIDA if cambio == "datos" else "")
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(destino)) == codigo
    assert mensaje in capsys.readouterr().out
    verificacion = json.loads((corrida["carpeta"] / ver.ARCHIVO_VERIFICACION).read_text(encoding="utf-8"))
    assert verificacion["sin_cambios"] is (cambio is None)
    assert (corrida["carpeta"] / ARCHIVO_CORRIDA).read_text(encoding="utf-8") == corrida["contenido"]
    assert not list(corrida["carpeta"].glob("*.tmp"))


def test_copia_distinta_de_la_de_la_corrida_es_error_sin_pedir_nada(doble, corrida, monkeypatch, capsys, tmp_path):
    respuestas = {"/api/proyectos/": {"estado": 200, "cuerpo": []}}
    otra = cap.escribir({"formato": "colflux-copia-api/1", "fecha": "2026-12-01T00:00:00Z", "base_url": BASE,
                         "sha256": sha256_respuestas(respuestas), "respuestas": respuestas}, tmp_path / "otra.json")
    assert _main(doble, monkeypatch, "--copia", str(otra), "--corrida", str(corrida["carpeta"])) == 2
    assert "no es la que usó la corrida" in capsys.readouterr().err
    assert doble.peticiones == [] and not (corrida["carpeta"] / ver.ARCHIVO_VERIFICACION).exists()


def test_errores_de_entrada_dan_codigo_2(doble, corrida, monkeypatch, capsys, tmp_path):
    # copia editada a mano (la huella no coincide)
    editada = tmp_path / "editada.json"
    datos = json.loads(corrida["copia"].read_text(encoding="utf-8"))
    datos["respuestas"]["/api/proyectos/"]["cuerpo"] = []
    editada.write_text(json.dumps(datos), encoding="utf-8")
    assert _main(doble, monkeypatch, "--copia", str(editada), "--corrida", str(corrida["carpeta"])) == 2
    # carpeta sin corrida.json
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(tmp_path)) == 2
    # corrida sin copia de la API
    sin_copia = tmp_path / "sin_copia"
    sin_copia.mkdir()
    (sin_copia / ARCHIVO_CORRIDA).write_text(json.dumps({"esquema": ESQUEMA, "copia_api": None}), encoding="utf-8")
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(sin_copia)) == 2
    err = capsys.readouterr().err
    assert "sha256 no coincide" in err and "no tiene corrida.json" in err and "no usó copia" in err
    assert doble.peticiones == []


def test_corrida_que_no_existe_u_otro_archivo_se_rechaza(doble, corrida, monkeypatch, capsys):
    # antes, una ruta inexistente dentro de una corrida se aceptaba como si fuera esa corrida
    for ruta in (corrida["carpeta"] / "no_existe", corrida["carpeta"].parent / "A0-r9",
                 corrida["carpeta"] / "corrida.juez.json"):
        assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(ruta)) == 2
    (corrida["carpeta"] / "otro.json").write_text("{}", encoding="utf-8")
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida",
                 str(corrida["carpeta"] / "otro.json")) == 2
    err = capsys.readouterr().err
    assert err.count("no existe. Pasa la carpeta de la corrida") == 3 and "no es un corrida.json" in err
    assert doble.peticiones == []


def test_consola_con_fechas_de_colombia_singular_y_que_hacer_si_cambio(doble, corrida, monkeypatch, capsys):
    doble.caida = {"/api/auth/me/"}
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 2
    salida = capsys.readouterr().out
    # la copia es del 10 de diciembre, 12:00 UTC = 7:00 a. m. en Colombia (el formato del informe)
    assert "Copia del 10 de diciembre de 2026, 7:00 a. m. (hora de Colombia)" in salida and "T12:00" not in salida
    assert "No se pudo pedir 1 ruta (error de red): /api/auth/me/" in salida
    doble.caida, doble.sitios = set(), []
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 1
    salida = capsys.readouterr().out
    assert ("las repeticiones hechas con esta copia no sirven (el informe saldrá NO VÁLIDO): captura una copia "
            "nueva") in salida and "repite las corridas" in salida


def test_fecha_legible():
    assert ver.fecha_legible("2026-12-11T03:30:00+00:00") == "10 de diciembre de 2026, 10:30 p. m. (hora de Colombia)"
    assert ver.fecha_legible("2026-12-10T17:05:00Z") == "10 de diciembre de 2026, 12:05 p. m. (hora de Colombia)"
    assert ver.fecha_legible("2026-12-10T05:47:00Z") == "10 de diciembre de 2026, 12:47 a. m. (hora de Colombia)"
    assert ver.fecha_legible("no es fecha") == "no es fecha" and ver.fecha_legible(None) == "fecha desconocida"


def test_ayuda_sin_marcas(capsys):
    with pytest.raises(SystemExit):
        ver.main(["--help"])
    ayuda = capsys.readouterr().out
    assert "``" not in ayuda and "::" not in ayuda and ".venv/bin/python -m evaluacion.verificar_copia --copia evaluacion/datos/copia_api.json \\\n" in ayuda


def test_ruta_fuera_de_la_lista_blanca_en_la_copia_no_se_pide(doble, tmp_path):
    respuestas = {"/api/auth/login/": {"estado": 200, "cuerpo": {}}}
    copia = cap.escribir({"formato": "colflux-copia-api/1", "fecha": "x", "base_url": BASE,
                          "sha256": sha256_respuestas(respuestas), "respuestas": respuestas}, tmp_path / "c.json")
    with pytest.raises(cap.ErrorCaptura, match="lista blanca"):
        _verificar(doble, copia)
    assert doble.peticiones == []


def test_servidor_distinto_del_de_la_corrida_es_error_sin_pedir_nada(doble, corrida, monkeypatch, capsys):
    datos = json.loads(corrida["contenido"])
    datos["copia_api"]["base_url"] = "https://otro-servidor.test"
    (corrida["carpeta"] / ARCHIVO_CORRIDA).write_text(json.dumps(datos), encoding="utf-8")
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 2
    err = capsys.readouterr().err
    assert "No se pudo verificar la copia:" in err and "https://otro-servidor.test" in err and BASE in err
    assert doble.peticiones == [] and not (corrida["carpeta"] / ver.ARCHIVO_VERIFICACION).exists()


def test_muestra_el_servidor_antes_de_pedir_y_nunca_none(doble, corrida, monkeypatch, capsys):
    doble.caida = {"/api/proyectos/"}
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 2
    err = capsys.readouterr().err
    primera = err.splitlines()[0]
    assert BASE in primera and "solo GET" in primera
    assert "None" not in err and "sin respuesta (error de red) /api/proyectos/" in err


def test_una_verificacion_fallida_no_pisa_la_buena_y_todo_queda_en_el_historial(doble, corrida, monkeypatch, capsys):
    carpeta = corrida["carpeta"]
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(carpeta)) == 0
    buena = (carpeta / ver.ARCHIVO_VERIFICACION).read_text(encoding="utf-8")
    doble.caida = {"/api/geo/sitios/"}
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(carpeta)) == 2
    assert (carpeta / ver.ARCHIVO_VERIFICACION).read_text(encoding="utf-8") == buena
    assert "Se conserva la verificación anterior" in capsys.readouterr().out
    historial = [json.loads(l) for l in (carpeta / ver.ARCHIVO_HISTORIAL).read_text(encoding="utf-8").splitlines()]
    assert [h["rutas_con_error"] for h in historial] == [[], ["/api/geo/sitios/"]]
    # una concluyente posterior (con cambios) sí reemplaza a la vigente
    doble.caida, doble.sitios = set(), []
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(carpeta)) == 1
    vigente = json.loads((carpeta / ver.ARCHIVO_VERIFICACION).read_text(encoding="utf-8"))
    assert vigente["rutas_cambiadas"] == ["/api/geo/sitios/"]
    salida = capsys.readouterr().out
    assert "Qué hacer:" in salida and "capturar_api" in salida
    assert len((carpeta / ver.ARCHIVO_HISTORIAL).read_text(encoding="utf-8").splitlines()) == 3


def test_sin_verificacion_anterior_la_fallida_se_guarda_como_pendiente(doble, corrida, monkeypatch):
    doble.caida = {"/api/geo/sitios/"}
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 2
    vigente = json.loads((corrida["carpeta"] / ver.ARCHIVO_VERIFICACION).read_text(encoding="utf-8"))
    assert vigente["rutas_con_error"] == ["/api/geo/sitios/"]


def test_error_del_sistema_en_espanol(doble, corrida, monkeypatch, capsys, tmp_path):
    assert _main(doble, monkeypatch, "--copia", str(tmp_path / "no_existe.json"),
                 "--corrida", str(corrida["carpeta"])) == 2
    err = capsys.readouterr().err
    assert "No se pudo verificar la copia: no se pudo leer la copia de la API" in err and "no existe" in err
    assert "No such file" not in err


def test_misma_hora_que_el_informe():
    from evaluacion.informe import fecha_legible as del_informe
    for iso in ("2026-12-10T22:47:00Z", "2026-12-10T05:00:00Z", "2026-12-10T17:30:00+00:00"):
        assert ver.fecha_legible(iso) == del_informe(iso) + " (hora de Colombia)"


def test_frases_de_la_consola_terminan_en_punto(doble, corrida, monkeypatch, capsys):
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 0
    out, err = capsys.readouterr()
    assert err.splitlines()[0].endswith(".")
    assert out.strip() and all(l.rstrip().endswith(".") for l in out.splitlines() if l.strip())
    doble.sitios = []
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 1
    out = capsys.readouterr().out
    assert all(l.rstrip().endswith(".") for l in out.splitlines() if l.strip())
    datos = json.loads(corrida["contenido"])
    datos["copia_api"] = None
    (corrida["carpeta"] / ARCHIVO_CORRIDA).write_text(json.dumps(datos), encoding="utf-8")
    assert _main(doble, monkeypatch, "--copia", str(corrida["copia"]), "--corrida", str(corrida["carpeta"])) == 2
    assert capsys.readouterr().err.strip() == ("No se pudo verificar la copia: la corrida no usó copia de la API "
                                               "(--copia-api): no hay nada que verificar.")
