from abc import ABC, abstractmethod

from app.domain.models import RetrievedChunk


class VectorStore(ABC):
    @abstractmethod
    def upsert(
        self,
        source: str,
        chunks: list[str],
        embeddings: list[list[float]],
        collection: str,
        apartados: list[str] | None = None,
        modelo: str | None = None,
    ) -> int:
        """Guarda una fuente nueva, con el apartado de cada fragmento y el modelo que
        calculó los vectores. Si la fuente ya existe no escribe nada y devuelve 0. Sin
        `modelo`, los vectores no se usan y se recalculan en el próximo arranque."""
        raise NotImplementedError

    @abstractmethod
    def search(
        self,
        query_embedding: list[float],
        top_k: int,
        collection: str,
        modelo: str,
    ) -> list[RetrievedChunk]:
        """Los más parecidos entre los que tienen vector de `modelo`: los vectores de
        otro modelo no son comparables, aunque tengan la misma dimensión."""
        raise NotImplementedError

    @abstractmethod
    def buscar_texto(self, terminos: list[str], prefijo_fuente: str, limite: int) -> list[RetrievedChunk]:
        """Fragmentos de fuentes que empiezan por `prefijo_fuente` y contienen
        TODOS los términos, tal cual (sin distinguir mayúsculas). Sirve donde la
        búsqueda por significado falla: fechas, coordenadas, códigos. Del más
        reciente al más antiguo. Sin términos, los `limite` primeros fragmentos de
        esas fuentes, en ese mismo orden."""
        raise NotImplementedError

    @abstractmethod
    def primeros_fragmentos(
        self, prefijo_fuente: str, limite: int, fuentes: list[str] | None = None
    ) -> list[RetrievedChunk]:
        """Primer fragmento de cada fuente (el que trae nombre, descripción y
        encabezados), de la más reciente a la más antigua."""
        raise NotImplementedError

    @abstractmethod
    def fuentes(self, prefijo_fuente: str) -> list[str]:
        """Fuentes distintas que empiezan por `prefijo_fuente`."""
        raise NotImplementedError

    @abstractmethod
    def borrar_fuente(self, fuente: str) -> int:
        """Borra todos los fragmentos de `fuente`; devuelve cuántos."""
        raise NotImplementedError

    @abstractmethod
    def fragmentos(self, fuente: str, coleccion: str | None = None) -> list[str]:
        """Texto de los fragmentos de `fuente` (de esa colección, si se da), en el
        orden en que se guardaron."""
        raise NotImplementedError

    @abstractmethod
    def reemplazar(self, fuente: str, chunks: list[str], embeddings: list[list[float]], collection: str,
                   apartados: list[str] | None = None, modelo: str | None = None) -> int:
        """Borra los fragmentos de `fuente` y escribe los nuevos en una sola
        transacción: nunca queda la fuente a medias. Devuelve cuántos escribió."""
        raise NotImplementedError

    @abstractmethod
    def pendientes_de_reindexar(self, limite: int) -> list[tuple[int, str]]:
        """Fragmentos cuyo vector está vacío: los vacía el arranque al cambiar de
        modelo de embeddings. Devuelve pares (id, texto)."""
        raise NotImplementedError

    @abstractmethod
    def guardar_embeddings(self, pares: list[tuple[int, list[float]]], modelo: str) -> None:
        """Escribe en lote los vectores de fragmentos existentes, recalculados con `modelo`."""
        raise NotImplementedError
