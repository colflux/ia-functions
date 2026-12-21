"""Caracterización de la subida de archivos e imágenes y de los grupos de Telegram.

Fija lo que hace hoy el código para poder moverlo al motor sin cambiar nada. Se
entra por las rutas HTTP con el container real y solo se sustituye lo externo:

- el modelo de texto, en ``container.get_llm_provider``;
- Gemini (imágenes) y el backend, en la salida HTTP (``httpx.HTTPTransport``);
- la base de datos, el bucket, el índice (RAG) y las herramientas.

Sin red, sin base de datos y sin modelos reales: todas las respuestas de los
modelos son inventadas. Cualquier intento de abrir un socket hace fallar la prueba.

Cada escenario se compara con ``tests/dorados_archivos/<escenario>.json``. Los
dorados solo se reescriben a propósito:

    REGENERAR_DORADOS=1 pytest tests/test_archivos_y_grupos_caracterizacion.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import sys
import types
from dataclasses import asdict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("psycopg")
pytest.importorskip("pydantic_settings")

# Importar la app no debe cargar (ni exigir) el modelo de embeddings.
if "sentence_transformers" not in sys.modules:
    _falso = types.ModuleType("sentence_transformers")
    _falso.SentenceTransformer = MagicMock(name="SentenceTransformer")
    sys.modules["sentence_transformers"] = _falso

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# Las rutas se importan antes de sustituir nada: así sus nombres apuntan a lo real.
from app.api import routes  # noqa: E402
from app.bootstrap import container  # noqa: E402
from app.config import settings  # noqa: E402
from app.domain.models import ModelReply, RetrievedChunk  # noqa: E402
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible  # noqa: E402
from app.domain.services import preguntas_foto  # noqa: E402

DORADOS = Path(__file__).resolve().parent / "dorados_archivos"
REGENERAR = os.environ.get("REGENERAR_DORADOS") == "1"

FECHA = "2026-03-10T14:30:00+00:00"
SESION = {"Authorization": "Token sesion-de-prueba"}
GRUPOS = {"X-Grupos-Token": "token-grupos-de-prueba"}
CHAT, PRIVADO, AUTOR = -100200, 555, 42
FOTO = b"\xff\xd8\xff\xe0 foto inventada para las pruebas"
AUDIO = b"OggS audio inventado para las pruebas"
# JPEG de 1x1 con GPS EXIF (4.91 N, 73.80 O). Fijo, para que su sha no dependa de Pillow.
FOTO_CON_GPS = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/4QCIRXhpZgAATU0AKgAAAAgAAYglAAQAAAABAAAAGgAAAAAABAABAAIAAAACTgAAAAACAAUA"
    "AAADAAAAUAADAAIAAAACVwAAAAAEAAUAAAADAAAAaAAAAAAAAAAEAAAAAQAAADYAAAABAAAAJAAAAAEAAABJAAAAAQAAADAAAAAB"
    "AAAAAAAAAAH/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4z"
    "NDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/"
    "wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQID"
    "AAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZn"
    "aGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx"
    "8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJB"
    "UQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3"
    "eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6"
    "/9oADAMBAAIRAxEAPwDhKKKK4DzD/9k="
)

SITIOS = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.80, 4.91]},
           "properties": {"id": 105, "nombre": "Laguna Verde", "vereda": "Monquetiva", "municipio": "Guatavita",
                          "departamento": "Cundinamarca", "unidades_muestreo": [{"nombre": "Parcela Norte"}]}}]
CAMPOS_ETL = {
    "SubmuestraSuelo": [
        {"nombre": "profundidad_cm", "verbose_name": "Profundidad (cm)", "tipo": "entero", "requerido": True},
        {"nombre": "carbono", "verbose_name": "Carbono orgánico (%)", "tipo": "decimal", "requerido": True},
        {"nombre": "metodo", "verbose_name": "Método", "tipo": "opción", "requerido": True,
         "choices": [{"etiqueta": "Walkley-Black"}, {"etiqueta": "Combustión"}]},
        {"nombre": "notas", "verbose_name": "Notas", "tipo": "texto", "requerido": False},
    ],
}
# El listado de preguntas lo edita el equipo sin tocar código: las pruebas usan uno propio.
PREGUNTAS = """codigo;orden;alcance;categoria;pregunta;origen_en_el_instrumento;activa
C0-NOMBRE;1;persona;Caracterización individual;¿Cuál es su nombre?;Cat. 0;si
C1-AGUA;2;foto;Agua;¿Cómo ves el nivel del agua?;Cat. 1;si
C2-FAUNA;3;foto;Fauna;¿Ves animales?;Cat. 2;si
"""


def sha(contenido: bytes | str) -> str:
    return hashlib.sha256(contenido.encode() if isinstance(contenido, str) else contenido).hexdigest()


def _normalizar(valor):
    """Solo lo aleatorio: la fecha de hoy y el uuid de las claves de lo subido."""
    if isinstance(valor, str):
        valor = re.sub(r"(documentos/(?:_info/)?[a-z]+/)\d{4}-\d{2}-\d{2}-[0-9a-f]{8}-", r"\1<fecha>-<uuid>-", valor)
        return re.sub(r", el \d{2}/\d{2}/\d{4}", ", el <hoy>", valor)
    if isinstance(valor, dict):
        return {k: _normalizar(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_normalizar(v) for v in valor]
    if isinstance(valor, datetime):
        return valor.isoformat()
    return valor


# ── dobles ────────────────────────────────────────────────────────────────

CAIDO = object()  # el proveedor no atiende la llamada


class Registro:
    def __init__(self) -> None:
        self.modelo: list[dict] = []
        self.gemini: list[dict] = []
        self.respuestas: list[dict] = []
        self.bucket: list[dict] = []
        self.base: list[dict] = []
        self.indice: list[dict] = []
        self.consultas: list[dict] = []


class ModeloFalso(LLMProvider):
    def __init__(self, registro: Registro) -> None:
        self.registro = registro
        self.guion: list = []

    def converse(self, messages, tools, system=None) -> ModelReply:
        self.registro.modelo.append({
            "mensajes": [{"rol": m.role, "texto": m.text} for m in messages],
            "herramientas": [t.name for t in tools],
            "prompt_sha256": sha(system or ""),
        })
        assert self.guion, "llamada al modelo de texto que el escenario no esperaba"
        respuesta = self.guion.pop(0)
        if respuesta is CAIDO:
            raise ProveedorNoDisponible("modelo de prueba caído")
        return ModelReply(text=respuesta if isinstance(respuesta, str) else json.dumps(respuesta, ensure_ascii=False))


class HttpFalso:
    """Lo que sale por HTTP: Gemini (endpoint compatible con OpenAI) y el backend."""

    def __init__(self, registro: Registro) -> None:
        self.registro = registro
        self.gemini: list = []

    def __call__(self, peticion: httpx.Request) -> httpx.Response:
        host = peticion.url.host
        if host == "generativelanguage.googleapis.com":
            return self._gemini(peticion)
        if host == "backend.prueba":
            return self._backend(peticion)
        raise AssertionError(f"petición HTTP no esperada: {peticion.method} {peticion.url}")

    def _gemini(self, peticion: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(peticion.read())
        llamada = {"ruta": peticion.url.path, "modelo": cuerpo.pop("model"),
                   "temperatura": cuerpo.pop("temperature", None), "mensajes": []}
        for mensaje in cuerpo.pop("messages"):
            partes = []
            for parte in mensaje["content"]:
                if parte["type"] == "text":
                    partes.append({"texto": parte["text"]})
                else:
                    cabecera, datos = parte["image_url"]["url"].split(",", 1)
                    partes.append({"imagen": cabecera, "sha256": sha(base64.b64decode(datos))})
            llamada["mensajes"].append({"rol": mensaje["role"], "partes": partes})
        llamada["otros_parametros"] = cuerpo
        self.registro.gemini.append(llamada)
        assert self.gemini, "llamada a Gemini que el escenario no esperaba"
        respuesta = self.gemini[0]
        if respuesta is CAIDO:
            # Se queda en el guion: el cliente reintenta y todas las veces falla igual.
            return httpx.Response(503, headers={"retry-after-ms": "1"}, json={"error": "caído"}, request=peticion)
        self.gemini.pop(0)
        texto = respuesta if isinstance(respuesta, str) else json.dumps(respuesta, ensure_ascii=False)
        return httpx.Response(200, request=peticion, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": llamada["modelo"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": texto}}],
        })

    @staticmethod
    def _backend(peticion: httpx.Request) -> httpx.Response:
        cuerpos = {
            "/api/auth/me/": {"id": 7, "nivel": "reportador"},
            "/api/geo/sitios/": {"features": SITIOS},
            "/api/etl/campos-destino/": {"modelos": CAMPOS_ETL},
        }
        return httpx.Response(200, json=cuerpos[peticion.url.path], request=peticion)


class BucketFalso:
    def __init__(self, registro: Registro) -> None:
        self.registro = registro
        self.objetos: dict[str, bytes] = {}

    def subir(self, clave, contenido, tipo_contenido, metadatos):
        self.objetos[clave] = contenido
        anotado = {"operacion": "subir", "clave": clave, "tipo_contenido": tipo_contenido, "metadatos": metadatos}
        if tipo_contenido.startswith("text/plain") and len(contenido) < 20_000:
            anotado["texto"] = contenido.decode("utf-8")
        else:
            anotado.update(sha256=sha(contenido), bytes=len(contenido))
        self.registro.bucket.append(anotado)

    def borrar(self, clave):
        self.objetos.pop(clave, None)
        self.registro.bucket.append({"operacion": "borrar", "clave": clave})

    def leer(self, clave):
        return self.objetos.get(clave)

    def existe(self, clave):
        return clave in self.objetos


class IndiceFalso:
    TERMINOS = [  # (fuente, contenido, parecido)
        ("diccionario-12 Suelo negro", "Definición ecológica: suelo rico en materia orgánica. Uso: campo.", 0.93),
        ("diccionario-40 Agua de té", "Interpretación: agua oscura por taninos. Uso: campo.", 0.87),
        ("diccionario-7 Turba viva", "Definición ecológica: turba en formación. Uso: campo.", 0.855),
        ("diccionario-9 Pajonal", "Definición ecológica: pastos en macolla. Uso: campo.", 0.91),
    ]

    def __init__(self, registro: Registro) -> None:
        self.registro = registro
        self.parecidos: dict[str, int] = {}  # observación → término que le corresponde

    def ingest_document(self, source, text, collection="documents"):
        self.registro.indice.append({"fuente": source, "coleccion": collection, "texto": text})
        return 3

    def retrieve(self, question, top_k, min_score, collection="documents"):
        self.registro.consultas.append({"indice": question, "top_k": top_k, "min_score": min_score,
                                        "coleccion": collection})
        if question not in self.parecidos:
            return []
        fuente, contenido, parecido = self.TERMINOS[self.parecidos[question]]
        return [RetrievedChunk(source=fuente, content=contenido, score=parecido)] if parecido >= min_score else []

    def tiene_fuente(self, fuente):
        return False


class HerramientasFalsas:
    def __init__(self, registro: Registro) -> None:
        self.registro = registro

    def call_tool(self, nombre, argumentos):
        self.registro.consultas.append({"herramienta": nombre, "argumentos": argumentos})
        if argumentos["gas"] == "CO2":
            return {"total_mediciones": 12, "desde": "2025-01-04", "hasta": "2025-11-30",
                    "ambito": "Laguna Verde y alrededores"}
        return {"sin_datos": True, "ambito": "Laguna Verde y alrededores"}


class GruposFalsos:
    """La base de los grupos: responde con lo que el escenario prepare y anota lo que se le escribe."""

    def __init__(self, registro: Registro) -> None:
        self.registro = registro
        self.en_curso: dict | None = None
        self.guardado: dict | None = None  # el mensaje que devuelven las consultas
        self.pendientes: list[int] = []
        self.archivos: dict[int, tuple[str, str]] = {}
        self.clave_privada: str | None = None
        self.siguiente_id = 1

    def _anotar(self, operacion: str, **datos) -> None:
        self.registro.base.append({"operacion": operacion, **_normalizar(datos)})

    # lecturas
    def grupo_activo(self, chat_id):
        return {"sitio": "Laguna Verde", "nombre": "Grupo de prueba"}

    def foto_para(self, m):
        return m.foto_message_id if m.chat_origen is not None else 10

    def descripcion_en_curso(self, autor_id):
        return dict(self.en_curso) if self.en_curso else None

    def respondidas(self, autor_id, chat_id, foto, excluir=None):
        return set()

    def respondidas_persona(self, autor_id, excluir=None):
        return set()

    def respuestas_vigentes(self, autor_id, chat_id, foto):
        return []

    def mensaje(self, chat_id, message_id):
        return self.guardado

    def mensaje_privado(self, chat_origen, message_id):
        return self.guardado

    def mensaje_por_id(self, id_):
        return self.guardado

    def archivo_de(self, id_):
        return self.archivos.get(id_)

    def fotos_sin_detalle(self, limite=20):
        return [{"id": i} for i in self.pendientes[:limite]]

    # escrituras
    def guardar(self, m, archivo):
        self._anotar("guardar", mensaje=asdict(m), archivo=archivo)
        id_, self.siguiente_id = self.siguiente_id, self.siguiente_id + 1
        foto = m.message_id if m.tipo == "foto" else (m.foto_message_id or 10)
        return {"id": id_, "duplicado": False, "foto_message_id": foto}

    def guardar_detalle(self, id_, detalle, modelo):
        self._anotar("guardar_detalle", id=id_, detalle=detalle, modelo=modelo)

    def guardar_atributos(self, id_, atributos, es_descripcion=None):
        self._anotar("guardar_atributos", id=id_, atributos=atributos, es_descripcion=es_descripcion)

    def guardar_transcripcion(self, id_, texto, estado):
        self._anotar("guardar_transcripcion", id=id_, texto=texto, estado=estado)
        return True

    def marcar_respuesta(self, id_, estado):
        self._anotar("marcar_respuesta", id=id_, estado=estado)

    def borrar_privado(self, id_):
        self._anotar("borrar_privado", id=id_)
        return self.clave_privada

    def audio_listo(self, id_):
        self._anotar("audio_listo", id=id_)

    def esperar_audio(self, autor_id, id_):
        self._anotar("esperar_audio", autor_id=autor_id, id=id_)

    def aplicar_correccion(self, id_):
        self._anotar("aplicar_correccion", id=id_)
        return None

    def corregir(self, chat_id, message_id, texto, por):
        self._anotar("corregir", chat_id=chat_id, message_id=message_id, texto=texto, por=por)
        return True

    def corregir_privado(self, chat_origen, message_id, texto, por):
        self._anotar("corregir_privado", chat_origen=chat_origen, message_id=message_id, texto=texto, por=por)
        return True

    def corregir_registro(self, id_, texto, por):
        self._anotar("corregir_registro", id=id_, texto=texto, por=por)
        return True


# ── montaje ───────────────────────────────────────────────────────────────

def _modulos_app():
    return [m for n, m in list(sys.modules.items()) if m is not None and (n == "app" or n.startswith("app."))]


def _limpiar_caches() -> None:
    for modulo in _modulos_app():
        for valor in list(vars(modulo).values()):
            if callable(getattr(valor, "cache_clear", None)):
                valor.cache_clear()


def _sin_red(*args, **kwargs):
    raise AssertionError(f"la prueba intentó abrir una conexión de red: {args[1:]}")


class Mundo:
    def __init__(self, monkeypatch, tmp_path: Path) -> None:
        self.monkeypatch = monkeypatch
        self.registro = Registro()
        self.llm = ModeloFalso(self.registro)
        self.http = HttpFalso(self.registro)
        self.bucket = BucketFalso(self.registro)
        self.indice = IndiceFalso(self.registro)
        self.grupos = GruposFalsos(self.registro)

        monkeypatch.setattr(socket.socket, "connect", _sin_red)
        monkeypatch.setattr(socket.socket, "connect_ex", _sin_red)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, peticion: self.http(peticion))
        for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.delenv(proxy, raising=False)

        # Que nada dependa del .env ni del entorno de quien corre las pruebas.
        ajustes = {
            "llm_provider": "groq", "llm_respaldo": "", "groq_api_key": "", "cerebras_api_key": "",
            "anthropic_api_key": "", "gemini_api_key": "clave-inventada", "image_model": "modelo-de-imagen-de-prueba",
            "backend_api_base_url": "http://backend.prueba", "database_url": "postgresql://sin-base.invalid/x",
            "bucket_name": "bucket-de-prueba", "max_upload_mb": 25, "mcp_servers": "", "wiki_url": "",
            "grupos_token": GRUPOS["X-Grupos-Token"], "grupos_dias_audio": 5,
            "consumo_registro": False,  # el consumo no va en estos dorados
        }
        for nombre, valor in ajustes.items():
            if hasattr(settings, nombre):
                monkeypatch.setattr(settings, nombre, valor)
        preguntas = tmp_path / "preguntas.csv"
        preguntas.write_text(PREGUNTAS, encoding="utf-8")
        monkeypatch.setattr(preguntas_foto, "RUTA", preguntas)

        # El failover real delante del doble: «caído» se ve como en producción.
        from app.adapters.llm.failover import FailoverProvider
        self._sustituir("get_llm_provider", lru_cache(lambda: FailoverProvider([self.llm])))
        self._sustituir("get_almacen", lambda: self.bucket)
        self._sustituir("get_rag_service", lambda: self.indice)
        self._sustituir("get_tool_registry", lambda: HerramientasFalsas(self.registro))
        self._sustituir("get_observaciones_grupo", lambda: self.grupos)
        if hasattr(container, "get_consumo_repository"):
            self._sustituir("get_consumo_repository", lambda: MagicMock(name="ConsumoRepository"))
        _limpiar_caches()

        app = FastAPI()
        app.include_router(routes.router)
        self.cliente = TestClient(app, raise_server_exceptions=True)

    def _sustituir(self, nombre: str, doble) -> None:
        """Cambia `nombre` en el container y en cada módulo que ya lo había importado."""
        original = getattr(container, nombre)
        for modulo in _modulos_app():
            if vars(modulo).get(nombre) is original:
                self.monkeypatch.setattr(modulo, nombre, doble)

    # peticiones
    def pedir(self, metodo: str, ruta: str, **kwargs) -> dict:
        respuesta = self.cliente.request(metodo, ruta, **kwargs)
        self.registro.respuestas.append({"ruta": f"{metodo} {ruta}", "codigo": respuesta.status_code,
                                         "cuerpo": respuesta.json()})
        return respuesta.json()

    def describir(self, texto: str) -> dict:
        return self.pedir("POST", "/documentos/descripcion", json={"descripcion": texto}, headers=SESION)

    def subir(self, nombre: str, contenido: bytes, descripcion: str, lugar: str = "4.9100, -73.8000",
              tipo: str = "text/plain", **datos) -> dict:
        return self.pedir("POST", "/documentos", headers=SESION, files={"archivo": (nombre, contenido, tipo)},
                          data={"descripcion": descripcion, "lugar": lugar, **datos})

    def mensaje(self, tipo: str, archivo: tuple | None = None, **datos) -> dict:
        cuerpo = {"chat_id": CHAT, "message_id": 11, "fecha": FECHA, "tipo": tipo, "autor_id": AUTOR,
                  "autor_nombre": "Persona de prueba", **datos}
        return self.pedir("POST", "/grupos/mensajes", headers=GRUPOS, data={"datos": json.dumps(cuerpo)},
                          files={"archivo": archivo} if archivo else None)

    def privado(self, tipo: str, archivo: tuple | None = None, **datos) -> dict:
        return self.mensaje(tipo, archivo, chat_id=PRIVADO, chat_origen=PRIVADO, **datos)

    def describiendo(self) -> None:
        self.grupos.en_curso = {"chat_id": CHAT, "foto": 10, "sitio": "Laguna Verde", "etapa": None,
                                "revisando": None, "audio_en_espera": None, "desde": FECHA}

    def transcribir(self, estado: str, texto: str | None = None) -> dict:
        return self.pedir("POST", "/grupos/transcripcion", headers=GRUPOS,
                          json={"id": 5, "texto": texto, "estado": estado})

    def comparar(self, nombre: str) -> None:
        assert not self.llm.guion, "quedaron respuestas del modelo de texto sin usar"
        assert all(r is CAIDO for r in self.http.gemini), "quedaron respuestas de Gemini sin usar"
        obtenido = json.dumps(_normalizar(vars(self.registro)), ensure_ascii=False, indent=2) + "\n"
        ruta = DORADOS / f"{nombre}.json"
        if REGENERAR:
            DORADOS.mkdir(exist_ok=True)
            ruta.write_text(obtenido, encoding="utf-8")
            return
        assert ruta.exists(), f"falta el dorado {ruta.name} (se crea con REGENERAR_DORADOS=1)"
        assert json.loads(obtenido) == json.loads(ruta.read_text(encoding="utf-8")), f"cambió {nombre}"


@pytest.fixture
def mundo(monkeypatch, tmp_path):
    yield Mundo(monkeypatch, tmp_path)
    monkeypatch.undo()
    _limpiar_caches()


ESCENARIOS: dict = {}


def escenario(funcion):
    ESCENARIOS[funcion.__name__] = funcion
    return funcion


# ── descripción del archivo ───────────────────────────────────────────────

DESCRIPCION = "mediciones de flujos de CO2 en el humedal de la vereda"


@escenario
def descripcion_sirve(m):
    m.llm.guion = [{"relacionado": True, "motivo": "Son datos de campo."}]
    m.describir(DESCRIPCION)


@escenario
def descripcion_no_sirve(m):
    m.llm.guion = [{"relacionado": False, "motivo": "Habla de vehículos."}]
    m.describir("el catálogo de motos de este año")


@escenario
def descripcion_demasiado_corta(m):
    m.describir("  unos datos   ")


@escenario
def descripcion_modelo_caido(m):
    m.llm.guion = [CAIDO]
    m.describir(DESCRIPCION)


@escenario
def descripcion_respuesta_ilegible(m):
    m.llm.guion = ["no sé qué decir"]
    m.describir(DESCRIPCION)


# ── documentos ────────────────────────────────────────────────────────────

TEXTO = "Informe de campo del páramo: el suelo de la turbera guarda carbono.".encode()
INFORME = "un informe sobre el carbono del páramo"
CSV_FLUJOS = (b"sitio,latitud,longitud,fecha,gas,valor,unidad,condicion_luz\n"
              b"Laguna Verde,4.91,-73.80,2025-03-01,CO2,1.2,umol_m2_s,dia\n"
              b"Laguna Verde,4.91,-73.80,2025-03-01,CH4,0.4,umol_m2_s,noche\n")
CSV_SUELO = (b"sitio,profundidad_cm,carbono\nLaguna Verde,10,12.5\nPotrero Nuevo,20,9.1\n")
VEREDICTO = {"relacionado": True, "tipo": "documento", "coincide": True, "motivo": "Es un informe."}
DATOS = {**VEREDICTO, "tipo": "datos", "motivo": "Es una tabla de mediciones."}
COLUMNAS_FLUJOS = {c: {"columna": c} for c in
                   ("sitio", "latitud", "longitud", "fecha", "gas", "valor", "unidad", "condicion_luz")}


@escenario
def documento_aceptado(m):
    m.llm.guion = [VEREDICTO]
    m.subir("Informe Páramo.txt", TEXTO, INFORME, lugar="Páramo de Guerrero - vereda Monquetiva - Guatavita - Cundinamarca",
            latitud="4.9", longitud="-73.79", precision="12.4")


@escenario
def documento_no_relacionado(m):
    m.llm.guion = [{"relacionado": False, "tipo": "otro", "coincide": False, "motivo": "Es una receta."}]
    m.subir("receta.txt", b"Dos huevos y harina.", INFORME)


@escenario
def documento_no_coincide(m):
    m.llm.guion = [{**VEREDICTO, "coincide": False, "motivo": "Parece una entrevista."}]
    m.subir("informe.txt", TEXTO, "una tabla de mediciones de metano")


@escenario
def documento_datos_completos(m):
    m.llm.guion = [DATOS, {"categoria": "flujos", "campos": COLUMNAS_FLUJOS}]
    m.subir("flujos.csv", CSV_FLUJOS, DESCRIPCION, tipo="text/csv")


@escenario
def documento_datos_con_faltantes(m):
    campos = {**COLUMNAS_FLUJOS, "unidad": None, "condicion_luz": {"columna": "columna_que_no_existe"}}
    m.llm.guion = [DATOS, {"categoria": "flujos", "campos": campos}]
    m.subir("flujos.csv", CSV_FLUJOS, DESCRIPCION, tipo="text/csv")


@escenario
def documento_datos_completados_por_chat(m):
    campos = {**COLUMNAS_FLUJOS, "unidad": {"complemento": "umol por metro cuadrado por segundo"}}
    m.llm.guion = [DATOS, {"categoria": "flujos", "campos": campos}]
    m.subir("flujos.csv", CSV_FLUJOS, DESCRIPCION, tipo="text/csv",
            complementos="La unidad es umol/m2/s\n\n Fueron de día ")


@escenario
def documento_datos_suelo_sitio_nuevo(m):
    campos = {"sitio": {"columna": "sitio"}, "profundidad_cm": {"columna": "profundidad_cm"},
              "carbono": {"columna": "carbono"}, "metodo": None}
    m.llm.guion = [DATOS, {"categoria": "suelo", "campos": campos}]
    m.subir("suelo.csv", CSV_SUELO, "datos de carbono del suelo", tipo="text/csv")


@escenario
def documento_datos_sin_categoria(m):
    m.llm.guion = [DATOS, {"categoria": "otro", "campos": {}}]
    m.subir("ventas.csv", b"producto,precio\nqueso,1000\n", DESCRIPCION, tipo="text/csv")


@escenario
def documento_datos_validacion_ilegible(m):
    m.llm.guion = [DATOS, "no entendí"]
    m.subir("flujos.csv", CSV_FLUJOS, DESCRIPCION, tipo="text/csv")


@escenario
def documento_csv_grande(m):
    filas = "".join(f"Laguna Verde,4.91,-73.80,2025-03-{1 + i % 28:02d},CO2,{i % 97}.5,umol_m2_s,dia\n"
                    for i in range(8_000))
    contenido = (CSV_FLUJOS.split(b"\n")[0] + b"\n" + filas.encode())
    assert len(contenido) > 300_000
    m.llm.guion = [DATOS]  # sin segunda llamada: no pasa por el validador
    m.subir("grande.csv", contenido, DESCRIPCION, lugar="varios sitios", tipo="text/csv")


@escenario
def documento_mas_largo_que_la_muestra(m):
    texto = "".join(f"Párrafo {i}: el humedal guarda carbono en su turba.\n\n" for i in range(200))
    assert len(texto) > 6_000
    m.llm.guion = [VEREDICTO]
    m.subir("largo.txt", texto.encode(), INFORME)


@escenario
def documento_respuesta_ilegible(m):
    m.llm.guion = ["claro, se ve bien"]
    m.subir("informe.txt", TEXTO, INFORME)


@escenario
def documento_modelo_caido(m):
    m.llm.guion = [CAIDO]
    m.subir("informe.txt", TEXTO, INFORME)


# ── imágenes desde la web ─────────────────────────────────────────────────

IMAGEN = "una foto de la turbera de la vereda"
REVISION = {"relacionado": True, "coincide": True, "motivo": "Se ve una turbera.",
            "descripcion": "Turbera con pajonal y agua oscura.",
            "observaciones": ["turba desnuda", "suelo negro", "agua color té", "vegetación amarilla", "de más"]}


def _foto_web(m, respuesta, lugar="4.9100, -73.8000", contenido=FOTO, **datos):
    m.http.gemini = [respuesta]
    m.indice.parecidos = {"turba desnuda": 2, "suelo negro": 0, "agua color té": 1, "vegetación amarilla": 3}
    m.subir("Turbera 1.jpg", contenido, IMAGEN, lugar=lugar, tipo="image/jpeg", **datos)


@escenario
def imagen_aceptada(m):
    _foto_web(m, REVISION)


@escenario
def imagen_sin_punto(m):
    _foto_web(m, REVISION, lugar="Páramo - Guatavita - Cundinamarca")


@escenario
def imagen_con_gps(m):
    _foto_web(m, {**REVISION, "observaciones": []}, lugar="Páramo - Guatavita - Cundinamarca", contenido=FOTO_CON_GPS)


@escenario
def imagen_no_relacionada(m):
    _foto_web(m, {"relacionado": False, "coincide": False, "motivo": "Es un plato de comida.",
                  "descripcion": "Comida.", "observaciones": []})


@escenario
def imagen_no_coincide(m):
    _foto_web(m, {**REVISION, "coincide": False, "motivo": "Se ve un bosque."})


@escenario
def imagen_respuesta_ilegible(m):
    _foto_web(m, "una bonita foto")


@escenario
def imagen_gemini_caido(m):
    _foto_web(m, CAIDO)


@escenario
def imagen_sin_llave(m):
    m.monkeypatch.setattr(settings, "gemini_api_key", "")
    m.subir("Turbera 1.jpg", FOTO, IMAGEN, tipo="image/jpeg")


# ── grupos: fotos ─────────────────────────────────────────────────────────

OBSERVACION = {"relacionado": True, "descripcion": "Humedal con agua estancada y juncos.",
               "atributos": {"agua": "inundado", "vegetacion": ["juncos"], "certeza": "percibe",
                             "campo_inventado": "x"}}
DETALLE = {"general": "Una laguna rodeada de juncos.\nAl fondo, montañas.", "agua": "Oscura y quieta.",
           "no_se_puede_ver": "El olor.", "campo_inventado": "x"}


def _foto_grupo(m, contenido=FOTO):
    m.mensaje("foto", archivo=("f.jpg", contenido, "image/jpeg"), message_id=10, texto="Desde la orilla")


@escenario
def grupo_foto_sirve(m):
    m.http.gemini = [OBSERVACION, DETALLE]
    _foto_grupo(m)


@escenario
def grupo_foto_con_gps(m):
    m.http.gemini = [OBSERVACION, DETALLE]
    _foto_grupo(m, FOTO_CON_GPS)


@escenario
def grupo_foto_descartada(m):
    m.http.gemini = [{"relacionado": False, "descripcion": "Un perro en un sofá.", "atributos": None}]
    _foto_grupo(m)


@escenario
def grupo_foto_gemini_caido(m):
    m.http.gemini = [CAIDO]
    _foto_grupo(m)


@escenario
def grupo_foto_observacion_ilegible(m):
    m.http.gemini = ["se ve agua", DETALLE]
    _foto_grupo(m)


@escenario
def grupo_foto_sin_llave(m):
    m.monkeypatch.setattr(settings, "gemini_api_key", "")
    _foto_grupo(m)


@escenario
def grupo_foto_detalle_ilegible(m):
    m.http.gemini = [OBSERVACION, {"agua": "sin descripción general"}]
    _foto_grupo(m)


def _pendientes(m):
    """Tres fotos sin detalle; el archivo de la última ya no está en el bucket."""
    m.grupos.pendientes = [1, 2, 3]
    m.grupos.archivos = {1: ("telegram/x/fotos/1.jpg", "image/jpeg"), 2: ("telegram/x/fotos/2.bin", "application/octet-stream"),
                         3: ("telegram/x/fotos/3.jpg", "image/jpeg")}
    m.bucket.objetos = {"telegram/x/fotos/1.jpg": FOTO, "telegram/x/fotos/2.bin": FOTO + b" dos"}


@escenario
def grupo_completar_pendientes(m):
    _pendientes(m)
    m.http.gemini = [DETALLE, "ilegible"]
    m.pedir("POST", "/grupos/fotos/detallar", headers=GRUPOS)


@escenario
def grupo_completar_pendientes_sin_llave(m):
    m.monkeypatch.setattr(settings, "gemini_api_key", "")
    _pendientes(m)
    m.pedir("POST", "/grupos/fotos/detallar", headers=GRUPOS)


# ── grupos: textos ────────────────────────────────────────────────────────

FRASE = "El agua está muy alta y turbia, hay juncos"
ES_DESCRIPCION = {"descripcion": True, "atributos": {"agua": "inundado", "certeza": "percibe", "otro": "x"}}
NO_ES = {"descripcion": False, "atributos": {"agua": "inundado"}}


@escenario
def grupo_texto_describe(m):
    m.llm.guion = [ES_DESCRIPCION]
    m.mensaje("texto", texto=FRASE)


@escenario
def grupo_texto_no_describe(m):
    m.llm.guion = [NO_ES]
    m.mensaje("texto", texto="puedes describir la imagen")


@escenario
def grupo_privado_texto_no_describe(m):
    m.describiendo()
    m.grupos.respondidas_persona = lambda autor_id, excluir=None: {"C0-NOMBRE"}
    m.llm.guion = [NO_ES]
    m.privado("texto", texto="buenos días a todos")


@escenario
def grupo_respuesta_a_pregunta(m):
    """La persona ya respondió la caracterización: le toca la primera pregunta de la foto."""
    m.describiendo()
    m.grupos.respondidas_persona = lambda autor_id, excluir=None: {"C0-NOMBRE"}
    m.llm.guion = [ES_DESCRIPCION]
    m.privado("texto", texto="alto")


@escenario
def grupo_respuesta_sobre_la_persona(m):
    m.describiendo()
    m.privado("texto", texto="Rosa 45")


@escenario
def grupo_respuesta_no_se(m):
    m.describiendo()
    m.grupos.respondidas_persona = lambda autor_id, excluir=None: {"C0-NOMBRE"}
    m.privado("texto", texto="No sé")


@escenario
def grupo_mensaje_sin_contenido(m):
    m.mensaje("texto", texto="jajaja 😂")


@escenario
def grupo_modelo_caido(m):
    m.llm.guion = [CAIDO]
    m.mensaje("texto", texto=FRASE)


@escenario
def grupo_filtro_ilegible(m):
    m.llm.guion = ["sí, parece una descripción"]
    m.mensaje("texto", texto=FRASE)


# ── grupos: audios ────────────────────────────────────────────────────────

def _audio_guardado(m, alcance="foto", canal="privado", **otros):
    m.grupos.guardado = {"id": 5, "canal": canal, "pregunta_codigo": "C1-AGUA" if alcance == "foto" else "C0-NOMBRE",
                         "pregunta_texto": "¿Cómo ves el nivel del agua?" if alcance == "foto" else "¿Cuál es su nombre?",
                         "pregunta_alcance": alcance, "estado_respuesta": "respondida", "es_correccion": None, **otros}


@escenario
def grupo_audio_recibido(m):
    m.describiendo()
    m.privado("audio", archivo=("a.ogg", AUDIO, "audio/ogg"), duracion_s=4, esperar_transcripcion=True)


@escenario
def grupo_audio_transcrito(m):
    _audio_guardado(m)
    m.llm.guion = [ES_DESCRIPCION]
    m.transcribir("lista", "  el agua está alta  ")


@escenario
def grupo_audio_transcrito_en_el_grupo(m):
    m.grupos.guardado = {"id": 5, "canal": "grupo", "pregunta_codigo": None, "estado_respuesta": None}
    m.llm.guion = [NO_ES]
    m.transcribir("lista", "nos vemos mañana en la entrada")


@escenario
def grupo_audio_no_describe_se_borra(m):
    _audio_guardado(m)
    m.grupos.clave_privada = "telegram/laguna-verde/audios/2026-03-10/p555-11.ogg"
    m.llm.guion = [NO_ES]
    m.transcribir("lista", "nos vemos mañana")


@escenario
def grupo_audio_vacio(m):
    _audio_guardado(m)
    m.grupos.clave_privada = ""
    m.transcribir("vacia")


@escenario
def grupo_audio_no_se(m):
    _audio_guardado(m)
    m.transcribir("lista", "No sé.")


@escenario
def grupo_audio_sobre_la_persona(m):
    _audio_guardado(m, alcance="persona")
    m.transcribir("lista", "me llamo Rosa")


@escenario
def grupo_audio_corrige_respuesta(m):
    _audio_guardado(m, es_correccion=True)
    m.llm.guion = [ES_DESCRIPCION]
    m.transcribir("lista", "mejor dicho, está baja")


@escenario
def grupo_audio_modelo_caido(m):
    _audio_guardado(m)
    m.llm.guion = [CAIDO]
    m.transcribir("lista", "el agua está alta")


# ── grupos: correcciones de la transcripción ──────────────────────────────

CORRECCION = {"texto": "El agua está alta, con juncos", "por": " Equipo "}


def _corregir(m, ruta, guardado_alcance="foto", canal="privado"):
    _audio_guardado(m, alcance=guardado_alcance, canal=canal)
    if guardado_alcance == "foto":
        m.llm.guion = [ES_DESCRIPCION]
    m.pedir("POST", ruta, headers=GRUPOS, json=CORRECCION)


@escenario
def grupo_correccion(m):
    _corregir(m, f"/grupos/{CHAT}/mensajes/11/correccion", canal="grupo")


@escenario
def grupo_correccion_privada(m):
    _corregir(m, f"/grupos/privado/{PRIVADO}/mensajes/11/correccion")


@escenario
def grupo_correccion_por_registro(m):
    _corregir(m, "/grupos/registros/5/correccion")


@escenario
def grupo_correccion_modelo_caido(m):
    _audio_guardado(m, canal="grupo")
    m.llm.guion = [CAIDO]
    m.pedir("POST", f"/grupos/{CHAT}/mensajes/11/correccion", headers=GRUPOS, json=CORRECCION)


@escenario
def grupo_correccion_sobre_la_persona(m):
    _corregir(m, "/grupos/registros/5/correccion", guardado_alcance="persona")


# ── pruebas ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("nombre", list(ESCENARIOS))
def test_escenario(mundo, nombre):
    ESCENARIOS[nombre](mundo)
    mundo.comparar(nombre)


def test_no_sobran_dorados():
    assert sorted(p.stem for p in DORADOS.glob("*.json")) == sorted(ESCENARIOS)
