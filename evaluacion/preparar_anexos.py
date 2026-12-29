"""Paso «preparar anexos»: carga la entrevista de ejemplo en la base de evaluación.

Va antes de correr y solo con EVAL_BASE_DESECHABLE=1 (nunca contra producción). Indexa el
archivo como lo haría una subida real desde el chat: con RagService.ingest_document, en la
colección documents, con la fuente ``documentos/entrevista/<fecha>-<sha8>-<archivo>`` y el
texto precedido de «Archivo: …» y «Descripción de quien subió el archivo: …». No sube nada al
bucket ni llama al modelo. Repetirlo reemplaza la fuente anterior del mismo archivo.

    EVAL_BASE_DESECHABLE=1 python -m evaluacion.preparar_anexos [--archivo entrevista_ejemplo.txt]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from evaluacion.corrida import resolver_anexos, ruta_anexo

ARCHIVO_POR_DEFECTO = "entrevista_ejemplo.txt"
TIPO = "entrevista"
COLECCION = "documents"
PREFIJO = f"documentos/{TIPO}/"
DESCRIPCION = ("Entrevista de ejemplo cargada como anexo local de la evaluación del asistente "
               "(no es una subida real).")


class PreparacionInvalida(RuntimeError):
    pass


@dataclass
class Preparado:
    fuente: str
    sha256: str
    fragmentos: int
    reemplazadas: list[str]


def fuente_de(nombre: str, contenido: bytes, hoy: date | None = None) -> str:
    sha8 = hashlib.sha256(contenido).hexdigest()[:8]
    return f"{PREFIJO}{(hoy or date.today()):%Y-%m-%d}-{sha8}-{nombre}"


def texto_indexado(nombre: str, texto: str, descripcion: str = DESCRIPCION) -> str:
    """Mismo encabezado que pone la subida real (CargaDocumentos.subir)."""
    return f"Archivo: {nombre}\nDescripción de quien subió el archivo: {descripcion.strip()}\n\n{texto}"


def preparar(ruta: Path, rag, store, *, descripcion: str = DESCRIPCION, hoy: date | None = None) -> Preparado:
    """Indexa el anexo y retira las versiones anteriores del mismo archivo."""
    if os.environ.get("EVAL_BASE_DESECHABLE") != "1":
        raise PreparacionInvalida("Preparar anexos escribe en document_chunks: solo con EVAL_BASE_DESECHABLE=1 "
                                  "y contra la base de evaluación, nunca la de producción.")
    contenido = ruta.read_bytes()
    texto = contenido.decode("utf-8").strip()
    if not texto:
        raise PreparacionInvalida(f"{ruta.name} está vacío")
    nombre = ruta.name
    fuente = fuente_de(nombre, contenido, hoy)
    anteriores = [f for f in store.fuentes(PREFIJO) if f.endswith(f"-{nombre}")]
    if fuente in anteriores:
        store.borrar_fuente(fuente)
    fragmentos = rag.ingest_document(fuente, texto_indexado(nombre, texto, descripcion), COLECCION)
    if not fragmentos:
        raise PreparacionInvalida(f"{nombre} no produjo fragmentos")
    reemplazadas = [f for f in anteriores if f != fuente]
    for vieja in reemplazadas:
        store.borrar_fuente(vieja)
    return Preparado(fuente, hashlib.sha256(contenido).hexdigest(), fragmentos, reemplazadas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archivo", default=ARCHIVO_POR_DEFECTO,
                        help="nombre del anexo en la carpeta de anexos (EVALUACION_ANEXOS)")
    parser.add_argument("--descripcion", default=DESCRIPCION)
    args = parser.parse_args(argv)

    ruta = ruta_anexo(args.archivo, resolver_anexos())
    if ruta is None:
        print(f"No encontré {args.archivo} en {resolver_anexos()}: las preguntas que lo citan se omitirán "
              "en la corrida. Cópialo allí (no se versiona) o apunta EVALUACION_ANEXOS a él.", file=sys.stderr)
        return 2
    from app.adapters.vectorstore.pgvector_store import PgVectorStore
    from app.bootstrap.container import get_rag_service
    from evaluacion.guardias import GuardiaBaseDatos

    try:
        # Solo document_chunks; el resto de tablas protegidas sigue bloqueado.
        with GuardiaBaseDatos(permitir_document_chunks=True):
            r = preparar(ruta, get_rag_service(), PgVectorStore(), descripcion=args.descripcion)
    except PreparacionInvalida as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Anexo cargado: {r.fuente} ({r.fragmentos} fragmentos, sha256 {r.sha256}).")
    if r.reemplazadas:
        print("Reemplazó a:", *r.reemplazadas, sep="\n  ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
