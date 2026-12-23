import logging
import threading

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.bootstrap.container import avisar_mcp_caidos, get_rag_service, verificar_arquitectura
from app.db.session import init_schema

logger = logging.getLogger("uvicorn.error")

app = FastAPI(title="colflux IA engine")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)


def _reindexar(rag) -> None:
    try:
        reindexados = rag.reindexar_pendientes()
    except Exception:
        logger.exception("RAG no se pudieron recalcular todos los vectores: los fragmentos que faltan "
                         "no salen en la búsqueda por significado hasta el próximo arranque")
        return
    if reindexados:
        print(f"[schema] {reindexados} fragmentos reindexados con el modelo actual", flush=True)


@app.on_event("startup")
def on_startup() -> None:
    # Antes de tocar la base: con una arquitectura inválida el servicio no arranca.
    verificar_arquitectura()
    avisar_mcp_caidos()
    init_schema()
    # El modelo se carga aquí; los vectores pendientes, aparte: pueden tardar minutos y el
    # chat atiende mientras tanto (la búsqueda omite los fragmentos sin vector).
    threading.Thread(target=_reindexar, args=(get_rag_service(),), name="reindexar", daemon=True).start()


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
