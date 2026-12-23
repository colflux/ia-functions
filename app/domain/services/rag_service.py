from collections.abc import Sequence

from app.domain.models import RetrievedChunk
from app.domain.ports.embedding_provider import EmbeddingProvider
from app.domain.ports.vector_store import VectorStore
from app.domain.services.chunking import Apartado, Fragmento, partir_apartados, partir_texto
from app.domain.services.perfil_datos import es_tabular

DEFAULT_COLLECTION = "documents"


class FuenteExistente(ValueError):
    """La fuente ya está guardada con otro contenido o en otra colección."""


class RagService:
    def __init__(self, embeddings: EmbeddingProvider, vector_store: VectorStore, modelo: str) -> None:
        """`modelo` es el nombre del modelo de `embeddings`: se guarda con cada vector y
        la búsqueda solo compara vectores de ese modelo."""
        self._embeddings = embeddings
        self._vector_store = vector_store
        self._modelo = modelo

    def ingest_document(self, source: str, text: str, collection: str = DEFAULT_COLLECTION) -> int:
        """Guarda una fuente nueva y devuelve cuántos fragmentos agregó. Si ya estaba con el
        mismo texto no agrega nada (0); si estaba con otro, FuenteExistente: aquí nunca se
        reemplaza ni se borra (eso es de `actualizar_fuente`)."""
        fragmentos = partir_texto(text, datos=es_tabular(source))
        if not fragmentos or self._ya_guardada(source, fragmentos, collection):
            return 0
        textos = [f.texto for f in fragmentos]
        guardados = self._vector_store.upsert(source, textos, self._embeddings.embed(textos), collection,
                                              [f.apartado for f in fragmentos], self._modelo)
        if not guardados:  # otra carga de la misma fuente terminó mientras se calculaban los vectores
            self._ya_guardada(source, fragmentos, collection)
        return guardados

    def _ya_guardada(self, source: str, fragmentos: list[Fragmento], collection: str) -> bool:
        if not self._vector_store.fragmentos(source):
            return False
        if self._vector_store.fragmentos(source, collection) != [f.texto for f in fragmentos]:
            raise FuenteExistente(
                f"La fuente «{source}» ya está guardada con otro contenido o en otra colección. "
                "No se cambió nada: usa otro nombre de fuente para guardar este texto.")
        return True

    def actualizar_fuente(self, source: str, apartados: Sequence[Apartado],
                          collection: str = DEFAULT_COLLECTION, encabezado: str = "") -> int | None:
        """Reemplaza los fragmentos de `source` por los de `apartados` en una sola
        transacción. `encabezado` se repite al comienzo de cada fragmento. Si los
        fragmentos no cambiaron no recalcula nada y devuelve None. Un único apartado sin
        título es un texto corrido (un PDF) y se parte como tal."""
        if len(apartados) == 1 and not apartados[0].titulo:
            fragmentos = partir_texto(apartados[0].texto, encabezado)
        else:
            fragmentos = partir_apartados(apartados, encabezado)
        textos = [f.texto for f in fragmentos]
        if textos == self._vector_store.fragmentos(source):
            return None
        embeddings = self._embeddings.embed(textos) if textos else []
        return self._vector_store.reemplazar(source, textos, embeddings, collection,
                                             [f.apartado for f in fragmentos], self._modelo)

    def retrieve(
        self,
        question: str,
        top_k: int,
        min_score: float,
        collection: str = DEFAULT_COLLECTION,
    ) -> list[RetrievedChunk]:
        query_embedding = self._embeddings.embed([question], kind="query")[0]
        matches = self._vector_store.search(query_embedding, top_k, collection, self._modelo)
        return [m for m in matches if m.score >= min_score]

    def tiene_fuente(self, fuente: str) -> bool:
        return fuente in self._vector_store.fuentes(fuente)

    def reindexar_pendientes(self, lote: int = 32) -> int:
        """Recalcula los vectores de los fragmentos que no tienen ninguno —
        por ejemplo después de cambiar de modelo de embeddings. El texto ya
        está guardado, así que no hace falta volver a subir los documentos."""
        total = 0
        while True:
            pendientes = self._vector_store.pendientes_de_reindexar(lote)
            if not pendientes:
                return total
            vectores = self._embeddings.embed([texto for _, texto in pendientes])
            pares = [(cid, v) for (cid, _), v in zip(pendientes, vectores)]
            self._vector_store.guardar_embeddings(pares, self._modelo)
            total += len(pendientes)
