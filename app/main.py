from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.bootstrap.container import avisar_mcp_caidos, get_rag_service, verificar_arquitectura
from app.db.session import init_schema

app = FastAPI(title="colflux IA engine")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)


@app.on_event("startup")
def on_startup() -> None:
    # Antes de tocar la base: con una arquitectura inválida el servicio no arranca.
    verificar_arquitectura()
    avisar_mcp_caidos()
    init_schema()
    reindexados = get_rag_service().reindexar_pendientes()
    if reindexados:
        print(f"[schema] {reindexados} fragmentos reindexados con el modelo actual", flush=True)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
