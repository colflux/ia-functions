from pgvector.utils import Vector

from app.db.session import get_connection
from app.domain.models import RetrievedChunk
from app.domain.ports.vector_store import VectorStore


CON_TILDE = "áéíóúüñàèìòù"
SIN_TILDE = "aeiouunaeiou"


def _literal(texto: str) -> str:
    """Escapa los comodines de LIKE para buscar el texto tal cual."""
    return texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sin_tildes(texto: str) -> str:
    return texto.lower().translate(str.maketrans(CON_TILDE, SIN_TILDE))


def _bloquear_fuente(conn, fuente: str) -> None:
    """Hasta el fin de la transacción nadie más escribe esa fuente: dos cargas a la vez
    no la duplican."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (fuente,))


def _insertar(conn, fuente: str, chunks: list[str], embeddings: list[list[float]], collection: str,
              apartados: list[str] | None, modelo: str | None) -> None:
    filas = zip(chunks, embeddings, apartados or [None] * len(chunks), strict=True)
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO document_chunks (source, content, collection, embedding, section, embedding_model) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [(fuente, chunk, collection, Vector(vector), apartado or None, modelo)
             for chunk, vector, apartado in filas],
        )


class PgVectorStore(VectorStore):
    def upsert(
        self,
        source: str,
        chunks: list[str],
        embeddings: list[list[float]],
        collection: str,
        apartados: list[str] | None = None,
        modelo: str | None = None,
    ) -> int:
        with get_connection() as conn:
            with conn.transaction():
                _bloquear_fuente(conn, source)
                if conn.execute("SELECT 1 FROM document_chunks WHERE source = %s LIMIT 1", (source,)).fetchone():
                    return 0
                _insertar(conn, source, chunks, embeddings, collection, apartados, modelo)
        return len(chunks)

    def search(
        self,
        query_embedding: list[float],
        top_k: int,
        collection: str,
        modelo: str,
    ) -> list[RetrievedChunk]:
        vector = Vector(query_embedding)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT source, content, 1 - (embedding <=> %s) AS score
                    FROM document_chunks
                    WHERE collection = %s AND embedding IS NOT NULL AND embedding_model = %s
                    ORDER BY embedding <=> %s
                    LIMIT %s
                    """,
                    (vector, collection, modelo, vector, top_k),
                )
                rows = cur.fetchall()
        return [RetrievedChunk(source=r[0], content=r[1], score=r[2]) for r in rows]

    def buscar_texto(self, terminos: list[str], prefijo_fuente: str, limite: int) -> list[RetrievedChunk]:
        # Sin distinguir mayúsculas ni tildes: "doña" encuentra "dona" y al revés.
        # Sin términos se lee un archivo desde el comienzo, pasando su clave como
        # prefijo: si no cabe entero, lo que queda fuera es el final.
        patrones = [f"%{_literal(_sin_tildes(t))}%" for t in terminos]
        condicion = "AND translate(lower(content), %s, %s) LIKE ALL(%s::text[])" if patrones else ""
        parametros = (CON_TILDE, SIN_TILDE, patrones) if patrones else ()
        orden = "DESC" if patrones else "ASC"
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT source, content FROM (
                        SELECT id, source, content
                        FROM document_chunks
                        WHERE source LIKE %s {condicion}
                        ORDER BY id {orden}
                        LIMIT %s
                    ) AS encontrados
                    ORDER BY id DESC
                    """,
                    (f"{_literal(prefijo_fuente)}%", *parametros, limite),
                )
                rows = cur.fetchall()
        return [RetrievedChunk(source=r[0], content=r[1], score=1.0) for r in rows]

    def primeros_fragmentos(
        self, prefijo_fuente: str, limite: int, fuentes: list[str] | None = None
    ) -> list[RetrievedChunk]:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT source, content
                    FROM document_chunks
                    WHERE id IN (
                        SELECT min(id) FROM document_chunks
                        WHERE source LIKE %s AND (%s::text[] IS NULL OR source = ANY(%s::text[]))
                        GROUP BY source
                    )
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (f"{_literal(prefijo_fuente)}%", fuentes, fuentes, limite),
                )
                rows = cur.fetchall()
        return [RetrievedChunk(source=r[0], content=r[1], score=1.0) for r in rows]

    def fuentes(self, prefijo_fuente: str) -> list[str]:
        with get_connection() as conn:
            filas = conn.execute(
                "SELECT DISTINCT source FROM document_chunks WHERE source LIKE %s",
                (f"{_literal(prefijo_fuente)}%",),
            ).fetchall()
        return [f[0] for f in filas]

    def borrar_fuente(self, fuente: str) -> int:
        with get_connection() as conn:
            cur = conn.execute("DELETE FROM document_chunks WHERE source = %s", (fuente,))
            return cur.rowcount

    def fragmentos(self, fuente: str, coleccion: str | None = None) -> list[str]:
        with get_connection() as conn:
            filas = conn.execute(
                "SELECT content FROM document_chunks "
                "WHERE source = %s AND (%s::text IS NULL OR collection = %s) ORDER BY id",
                (fuente, coleccion, coleccion),
            ).fetchall()
        return [f[0] for f in filas]

    def reemplazar(self, fuente: str, chunks: list[str], embeddings: list[list[float]], collection: str,
                   apartados: list[str] | None = None, modelo: str | None = None) -> int:
        with get_connection() as conn:
            with conn.transaction():
                _bloquear_fuente(conn, fuente)
                conn.execute("DELETE FROM document_chunks WHERE source = %s", (fuente,))
                _insertar(conn, fuente, chunks, embeddings, collection, apartados, modelo)
        return len(chunks)

    def pendientes_de_reindexar(self, limite: int) -> list[tuple[int, str]]:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, content FROM document_chunks "
                    "WHERE embedding IS NULL ORDER BY id LIMIT %s",
                    (limite,),
                )
                return [(r[0], r[1]) for r in cur.fetchall()]

    def guardar_embeddings(self, pares: list[tuple[int, list[float]]], modelo: str) -> None:
        if not pares:
            return
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    "UPDATE document_chunks SET embedding = %s, embedding_model = %s WHERE id = %s",
                    [(Vector(vector), modelo, chunk_id) for chunk_id, vector in pares],
                )
