"""Comprueba sin gastar si la búsqueda encuentra el fragmento correcto.

    python -m evaluacion.medir_busqueda                          # el partido actual
    python -m evaluacion.medir_busqueda --comparar-con a6a1d37   # y el de ese commit, con las mismas páginas

Lee la wiki pública con el sincronizador del asistente (el mismo partido), calcula los vectores con el modelo
de embeddings local, busca con `RagService` y arma la búsqueda previa con la pieza `documentos_previos` y los
valores de la arquitectura. No llama a ningún modelo de lenguaje, a JEV ni al backend, y no necesita base de
datos: `MemoriaStore` ordena por coseno, como la consulta de pgvector. Solo mide la wiki y sus PDF; en
producción el índice tiene además los archivos subidos.

La copia de la wiki y los vectores quedan en evaluacion/busqueda/cache/, que git ignora.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import subprocess
import sys
import types
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

import yaml

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.adapters.tools.rag_tool_provider import RagToolProvider
from app.adapters.web.descarga_publica import descargar
from app.config import settings
from app.domain.models import RetrievedChunk
from app.domain.ports.clasificador_intencion import Clasificacion
from app.domain.ports.embedding_provider import EmbeddingProvider
from app.domain.ports.vector_store import VectorStore
from app.domain.services.piezas.documentos_previos import DocumentosPrevios
from app.domain.services.piezas.documentos_relevantes import DocumentosRelevantes
from app.domain.services.piezas.turno import Turno
from app.domain.services.rag_service import DEFAULT_COLLECTION, RagService
from app.domain.services.tool_registry import ToolRegistry
from app.domain.services.wiki import INDICE, SincronizadorWiki

CARPETA = Path(__file__).resolve().parent / "busqueda"
MODELO = "intfloat/multilingual-e5-base"  # el de producción
PUESTOS = (1, 2, 4, 8)
MINIMOS = (0.78, 0.79, 0.80, 0.81, 0.82, 0.83, 0.84)
# Cómo clasificaría la pregunta el clasificador, que aquí no se llama: cambia cuántos fragmentos se entregan.
ESCENARIOS = {
    "tema «documentos» claro": Clasificacion(es_del_tema=1.0, temas={"documentos": 1.0}),
    "ningún tema claro": Clasificacion(es_del_tema=1.0, temas={}),
}


# --- dobles de la base y de la red -----------------------------------------------------------------

@dataclass
class _Fila:
    fuente: str
    texto: str
    coleccion: str
    vector: list[float]
    modelo: str | None


class MemoriaStore(VectorStore):
    """Lo que la sincronización y la búsqueda usan del almacén, en memoria."""

    def __init__(self) -> None:
        self._filas: list[_Fila] = []

    def upsert(self, source, chunks, embeddings, collection, apartados=None, modelo=None) -> int:
        if self.fragmentos(source):
            return 0
        return self.reemplazar(source, chunks, embeddings, collection, apartados, modelo)

    def reemplazar(self, fuente, chunks, embeddings, collection, apartados=None, modelo=None) -> int:
        self.borrar_fuente(fuente)
        self._filas += [_Fila(fuente, t, collection, v, modelo) for t, v in zip(chunks, embeddings, strict=True)]
        return len(chunks)

    def search(self, query_embedding, top_k, collection, modelo) -> list[RetrievedChunk]:
        norma = math.hypot(*query_embedding)
        parecidos = [
            (math.fsum(a * b for a, b in zip(query_embedding, f.vector)) / (norma * math.hypot(*f.vector)), f)
            for f in self._filas if f.coleccion == collection and f.modelo == modelo
        ]
        parecidos.sort(key=lambda p: p[0], reverse=True)
        return [RetrievedChunk(source=f.fuente, content=f.texto, score=s) for s, f in parecidos[:top_k]]

    def fuentes(self, prefijo_fuente) -> list[str]:
        return list(dict.fromkeys(f.fuente for f in self._filas if f.fuente.startswith(prefijo_fuente)))

    def fragmentos(self, fuente, coleccion=None) -> list[str]:
        return [f.texto for f in self._filas if f.fuente == fuente and coleccion in (None, f.coleccion)]

    def borrar_fuente(self, fuente) -> int:
        antes = len(self._filas)
        self._filas = [f for f in self._filas if f.fuente != fuente]
        return antes - len(self._filas)

    def total(self) -> int:
        return len(self._filas)

    def buscar_texto(self, terminos, prefijo_fuente, limite):
        raise NotImplementedError("la medición no usa la búsqueda exacta")

    def primeros_fragmentos(self, prefijo_fuente, limite, fuentes=None):
        raise NotImplementedError("la medición no lista archivos")

    def pendientes_de_reindexar(self, limite):
        return []

    def guardar_embeddings(self, pares, modelo):
        raise NotImplementedError("la medición no reindexa")


class EmbeddingsGuardados(EmbeddingProvider):
    """Calcula solo lo que no está en `archivo`; el modelo se carga la primera vez que hace falta."""

    def __init__(self, cargar: Callable[[], EmbeddingProvider], archivo: Path) -> None:
        self._cargar = cargar
        self._archivo = archivo
        self._modelo: EmbeddingProvider | None = None
        self._vectores: dict[str, list[float]] = (
            json.loads(archivo.read_text(encoding="utf-8")) if archivo.is_file() else {})

    def embed(self, texts: list[str], kind: str = "passage") -> list[list[float]]:
        claves = [hashlib.sha256(f"{kind}\0{t}".encode()).hexdigest() for t in texts]
        faltan = {c: t for c, t in zip(claves, texts) if c not in self._vectores}
        if faltan:
            self._modelo = self._modelo or self._cargar()
            self._vectores.update(zip(faltan, self._modelo.embed(list(faltan.values()), kind=kind)))
            self._archivo.parent.mkdir(parents=True, exist_ok=True)
            self._archivo.write_text(json.dumps(self._vectores), encoding="utf-8")
        return [self._vectores[c] for c in claves]


def descarga_guardada(carpeta: Path, bajar: Callable[[str], bytes], actualizar: bool = False):
    """`bajar`, guardando cada respuesta: la siguiente vez no sale a la red. Un fallo no se guarda."""
    def descargar_o_leer(url: str) -> bytes:
        archivo = carpeta / hashlib.sha256(url.encode()).hexdigest()
        if archivo.is_file() and not actualizar:
            return archivo.read_bytes()
        contenido = bajar(url)
        carpeta.mkdir(parents=True, exist_ok=True)
        archivo.write_bytes(contenido)
        return contenido
    return descargar_o_leer


class _RagQueAnota(RagService):
    """El de producción, anotando qué le entrega la sincronización de cada fuente."""

    def __init__(self, embeddings, vector_store, modelo) -> None:
        super().__init__(embeddings, vector_store, modelo)
        self.entregado: dict[str, tuple[str, list]] = {}  # fuente → (encabezado, apartados)

    def actualizar_fuente(self, source, apartados, collection=DEFAULT_COLLECTION, encabezado=""):
        self.entregado[source] = (encabezado, list(apartados))
        return super().actualizar_fuente(source, apartados, collection, encabezado)


# --- índices ---------------------------------------------------------------------------------------

@dataclass
class Indice:
    rag: RagService
    store: MemoriaStore
    textos: dict[str, str]  # fuente → todo su texto, antes de partirlo


def indexar(embeddings, modelo: str, bajar, url_base: str, secciones: Sequence[str]) -> tuple[Indice, dict, list[str]]:
    """Sincroniza la wiki como el asistente: (índice, lo entregado por fuente, errores)."""
    store = MemoriaStore()
    rag = _RagQueAnota(embeddings, store, modelo)
    resumen = SincronizadorWiki(rag, store, url_base, bajar, secciones).sincronizar()
    textos = {fuente: "\n".join(f"{a.titulo}\n{a.texto}" for a in apartados)
              for fuente, (_, apartados) in rag.entregado.items()}
    return Indice(rag, store, textos), rag.entregado, resumen.errores


def _modulo_de(commit: str, ruta: str) -> types.ModuleType:
    """El módulo `ruta` como estaba en `commit` (solo lectura con `git show`)."""
    fuente = subprocess.run(["git", "show", f"{commit}:{ruta}"], cwd=CARPETA.parents[1], check=True,
                            capture_output=True, text=True).stdout
    modulo = types.ModuleType(f"_antes_{Path(ruta).stem}")
    sys.modules[modulo.__name__] = modulo  # dataclass busca ahí el módulo de cada clase
    exec(compile(fuente, f"{commit}:{ruta}", "exec"), modulo.__dict__)
    return modulo


def indexar_anterior(commit: str, embeddings, modelo: str, bajar, url_base: str, actual: Indice,
                     entregado: dict) -> Indice:
    """Las mismas fuentes del índice actual, con el texto y el partido de `commit`."""
    partir = _modulo_de(commit, "app/domain/services/chunking.py").chunk_text
    wiki = _modulo_de(commit, "app/domain/services/wiki.py")
    base = url_base.rstrip("/") + "/"
    _, paginas = wiki.paginas_del_indice(json.loads(bajar(base + INDICE)), base)
    store = MemoriaStore()
    for fuente, (encabezado, apartados) in entregado.items():
        if fuente in paginas:
            fragmentos = partir(paginas[fuente].cuerpo, paginas[fuente].encabezado)
        else:  # un PDF: su texto y su encabezado no cambiaron
            fragmentos = partir(apartados[0].texto, encabezado)
        store.reemplazar(fuente, fragmentos, embeddings.embed(fragmentos) if fragmentos else [],
                         DEFAULT_COLLECTION, modelo=modelo)
    return Indice(RagService(embeddings, store, modelo), store, actual.textos)


# --- medición --------------------------------------------------------------------------------------

def normalizar(texto: str) -> str:
    return " ".join(str(texto).split()).casefold()


def es_correcto(fuente: str, contenido: str, pregunta: dict, url_base: str) -> bool:
    base = url_base.rstrip("/") + "/"
    return any(fuente == urljoin(base, r["pagina"]) and normalizar(r["frase"]) in normalizar(contenido)
               for r in (pregunta, *pregunta.get("tambien", ())))


def cargar_preguntas(archivo: Path) -> tuple[list[dict], list[dict]]:
    datos = yaml.safe_load(archivo.read_text(encoding="utf-8"))
    con, sin = datos["con_respuesta"], datos["sin_respuesta"]
    ids = [p["id"] for p in (*con, *sin)]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{archivo}: hay identificadores repetidos")
    return con, sin


def frases_perdidas(preguntas: Sequence[dict], textos: dict[str, str], url_base: str) -> dict[str, list[str]]:
    """id → las páginas donde ya no está su frase (todas las aceptadas tienen que haber dejado de estar para
    que la pregunta no se pueda medir)."""
    base = url_base.rstrip("/") + "/"
    perdidas = {}
    for p in preguntas:
        referencias = (p, *p.get("tambien", ()))
        faltan = [r["pagina"] or "(portada)" for r in referencias
                  if normalizar(r["frase"]) not in normalizar(textos.get(urljoin(base, r["pagina"]), ""))]
        if faltan:
            perdidas[p["id"]] = faltan
    return perdidas


def buscar(indice: Indice, pregunta: dict, url_base: str) -> dict:
    """Los 8 más parecidos, sin mínimo: en qué puesto queda el correcto y con qué parecido."""
    hallados = indice.rag.retrieve(pregunta["pregunta"], max(PUESTOS), -1.0)
    puesto, parecido = None, None
    for n, f in enumerate(hallados, 1):
        if "frase" in pregunta and es_correcto(f.source, f.content, pregunta, url_base):
            puesto, parecido = n, f.score
            break
    return {"id": pregunta["id"], "puesto": puesto, "parecido_correcto": parecido,
            "mejor": hallados[0].score if hallados else 0.0,
            "primero": hallados[0].source if hallados else ""}


@dataclass
class Previa:
    """La búsqueda previa de `un-agente`, con sus valores."""
    previos: dict
    relevantes: dict

    @classmethod
    def de(cls, arquitectura: str) -> "Previa":
        agente = cargar_arquitectura(arquitectura).agentes["general"]
        previos = next(p for p in agente.antes if p.nombre == "documentos_previos").parametros
        relevantes = next(p for p in agente.ajustes if p.nombre == "documentos_relevantes").parametros
        return cls(dict(previos), dict(relevantes))

    def entregar(self, indice: Indice, texto: str, clasificacion: Clasificacion, top_k: int, min_score: float,
                 sin_tope: bool = False) -> dict:
        """Lo que la pieza le pone delante al modelo como resultado de buscar_documentos."""
        herramientas = ToolRegistry([RagToolProvider(indice.rag, top_k, min_score)])
        parametros = {**self.previos, **({"max_caracteres": None} if sin_tope else {})}
        turno = Turno(texto=texto, clasificacion=clasificacion, temas=tuple(clasificacion.temas),
                      disponibles=herramientas.list_tools(), ajustes=(DocumentosRelevantes(**self.relevantes),))
        DocumentosPrevios(herramientas, **parametros).preparar(turno)
        return next((m.tool_result for m in turno.mensajes if m.role == "tool"), {"resultados": []})


def medir_previa(previa: Previa, indice: Indice, preguntas, url_base: str, clasificacion, top_k, min_score) -> list[dict]:
    filas = []
    for p in preguntas:
        entrega = previa.entregar(indice, p["pregunta"], clasificacion, top_k, min_score)
        libre = previa.entregar(indice, p["pregunta"], clasificacion, top_k, min_score, sin_tope=True)
        correcto = [any("frase" in p and es_correcto(r["source"], r["content"], p, url_base)
                        for r in e["resultados"]) for e in (entrega, libre)]
        filas.append({"id": p["id"], "fragmentos": len(entrega["resultados"]),
                      "caracteres": len(json.dumps(entrega, ensure_ascii=False)) if "nota" in entrega else 0,
                      "correcto": correcto[0], "fuera_por_tope": correcto[1] and not correcto[0]})
    return filas


# --- informe ---------------------------------------------------------------------------------------

def aciertos(filas: Sequence[dict]) -> dict[int, int]:
    return {k: sum(f["puesto"] is not None and f["puesto"] <= k for f in filas) for k in PUESTOS}


def _reparto(valores: Sequence[float]) -> str:
    if not valores:
        return "sin datos"
    ordenados = sorted(valores)
    decil = lambda q: ordenados[round(q * (len(ordenados) - 1))]  # noqa: E731
    return (f"mín {ordenados[0]:.3f} · p10 {decil(0.1):.3f} · mediana {statistics.median(ordenados):.3f} · "
            f"p90 {decil(0.9):.3f} · máx {ordenados[-1]:.3f}")


def informe(nombre: str, indice: Indice, con: list[dict], sin: list[dict], previa: Previa, url_base: str,
            top_k: int, min_score: float, tipos: dict[str, str]) -> tuple[list[str], dict[int, int]]:
    filas = [buscar(indice, p, url_base) for p in con]
    ajenas = [buscar(indice, p, url_base) for p in sin]
    total = aciertos(filas)
    minimo, tope = previa.previos["parecido_minimo"], previa.previos.get("max_caracteres")
    lineas = [f"\n== {nombre}: {indice.store.total()} fragmentos ==",
              f"Fragmento correcto ({len(filas)} preguntas, sin parecido mínimo):"]
    lineas += [f"  {'de primero' if k == 1 else f'entre los {k}'}: {n} de {len(filas)}" for k, n in total.items()]
    for tipo in sorted({tipos[f["id"]] for f in filas}):
        del_tipo = [f for f in filas if tipos[f["id"]] == tipo]
        a = aciertos(del_tipo)
        lineas.append(f"    {tipo}: {a[1]} de primero, {a[4]} entre los 4, de {len(del_tipo)}")
    fallan = [f"{f['id']} (puesto {f['puesto'] or '>8'})" for f in filas if f["puesto"] is None or f["puesto"] > 4]
    lineas.append(f"  fuera de los 4: {', '.join(fallan) or 'ninguna'}")
    lineas += ["Parecido del primer resultado:",
               f"  con respuesta: {_reparto([f['mejor'] for f in filas])}",
               f"  sin respuesta: {_reparto([f['mejor'] for f in ajenas])}",
               "Parecido del fragmento correcto (si está entre los 8):",
               f"  {_reparto([f['parecido_correcto'] for f in filas if f['puesto']])}",
               "Según el parecido mínimo: el correcto llega (entre los 4) · sin respuesta que aun así reciben algo"]
    for m in MINIMOS:
        llega = sum(bool(f["puesto"]) and f["puesto"] <= 4 and f["parecido_correcto"] >= m for f in filas)
        recibe = sum(f["mejor"] >= m for f in ajenas)
        marca = "  ← el de la arquitectura" if m == minimo else ""
        lineas.append(f"  {m:.2f}: {llega} de {len(filas)} · {recibe} de {len(ajenas)}{marca}")
    for escenario, clasificacion in ESCENARIOS.items():
        dadas = medir_previa(previa, indice, con, url_base, clasificacion, top_k, min_score)
        sobran = medir_previa(previa, indice, sin, url_base, clasificacion, top_k, min_score)
        largos = [f["caracteres"] for f in (*dadas, *sobran)]
        con_texto = [f["caracteres"] for f in (*dadas, *sobran) if f["fragmentos"]]
        lineas += [f"Búsqueda previa, {escenario} (mínimo {minimo}, tope {tope} caracteres):",
                   f"  entrega el fragmento correcto: {sum(f['correcto'] for f in dadas)} de {len(dadas)}",
                   f"  el tope lo deja fuera: {sum(f['fuera_por_tope'] for f in dadas)} veces",
                   f"  caracteres por pregunta: mediana {statistics.median(largos):.0f}, máximo {max(largos)}"
                   f" (con fragmentos: mediana {statistics.median(con_texto or [0]):.0f})",
                   f"  fragmentos entregados, mediana: {statistics.median(f['fragmentos'] for f in dadas):g};"
                   f" sin respuesta que reciben alguno: {sum(bool(f['fragmentos']) for f in sobran)} de {len(sobran)}"]
    return lineas, total


def main(argv: Sequence[str] | None = None) -> int:
    opciones = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    opciones.add_argument("--preguntas", type=Path, default=CARPETA / "preguntas.yaml")
    opciones.add_argument("--cache", type=Path, default=CARPETA / "cache")
    opciones.add_argument("--modelo", default=MODELO)
    opciones.add_argument("--arquitectura", default="un-agente")
    opciones.add_argument("--wiki", default=settings.wiki_url or "https://colflux.github.io/context/")
    opciones.add_argument("--comparar-con", metavar="COMMIT", help="medir también el partido de ese commit")
    opciones.add_argument("--actualizar", action="store_true", help="volver a descargar la wiki")
    # Los de evaluacion/compose.eval.yml: la herramienta trae estos y la arquitectura recorta después.
    opciones.add_argument("--top-k", type=int, default=8)
    opciones.add_argument("--min-score", type=float, default=0.78)
    args = opciones.parse_args(argv)

    def cargar_modelo() -> EmbeddingProvider:
        from app.adapters.embeddings.sentence_transformers_provider import SentenceTransformersProvider
        return SentenceTransformersProvider(args.modelo)

    con, sin = cargar_preguntas(args.preguntas)
    embeddings = EmbeddingsGuardados(cargar_modelo, args.cache / f"vectores-{args.modelo.replace('/', '--')}.json")
    bajar = descarga_guardada(args.cache / "wiki", descargar, args.actualizar)
    indice, entregado, errores = indexar(embeddings, args.modelo, bajar, args.wiki,
                                         settings.wiki_secciones.split(","))
    print(f"Wiki: {args.wiki} · secciones {settings.wiki_secciones} · {len(indice.textos)} fuentes · "
          f"modelo {args.modelo}")
    for error in errores:
        print(f"AVISO la sincronización falló en: {error}")
    perdidas = frases_perdidas(con, indice.textos, args.wiki)
    for i, paginas in perdidas.items():
        print(f"AVISO {i}: la frase esperada ya no está en {', '.join(paginas)}")
    # La que no tiene ninguna página con su frase no se puede medir: contarla como fallo culparía a la búsqueda.
    tipos = {p["id"]: p.get("tipo", "otra") for p in con}
    medibles = [p for p in con if len(perdidas.get(p["id"], ())) < 1 + len(p.get("tambien", ()))]
    if len(medibles) < len(con):
        print(f"AVISO {len(con) - len(medibles)} preguntas sin ninguna frase vigente quedan fuera de la cuenta")
    if not medibles:
        print("No queda ninguna pregunta que medir: revisa el archivo de preguntas.")
        return 1

    previa = Previa.de(args.arquitectura)
    indices = {"Partido actual": indice}
    if args.comparar_con:
        indices[f"Partido de {args.comparar_con}"] = indexar_anterior(
            args.comparar_con, embeddings, args.modelo, bajar, args.wiki, indice, entregado)
    totales = {}
    for nombre, uno in indices.items():
        lineas, totales[nombre] = informe(nombre, uno, medibles, sin, previa, args.wiki, args.top_k,
                                          args.min_score, tipos)
        print("\n".join(lineas))
    if args.comparar_con:
        nuevo, antes = totales.values()
        print("\nActual menos " + args.comparar_con + ": "
              + ", ".join(f"{'primero' if k == 1 else f'entre {k}'} {nuevo[k] - antes[k]:+d}" for k in PUESTOS))
    print(f"\nCon {len(medibles)} preguntas, una o dos de diferencia no prueban nada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
