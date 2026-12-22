import os

BACKEND_API_BASE_URL = os.environ.get("BACKEND_API_BASE_URL", "http://host.docker.internal:8000")
MCP_PORT = int(os.environ.get("MCP_PORT", "8000"))
# Segundos que se guardan en memoria la lista de sitios y los resúmenes del backend; 0 = nada.
MCP_CACHE_SEGUNDOS = float(os.environ.get("MCP_CACHE_SEGUNDOS") or 300)
