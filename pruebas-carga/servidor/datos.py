"""Reemplaza a colflux.com en las pruebas: responde los GET desde la copia del 22 de diciembre."""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

COPIA = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "/copia.json", encoding="utf-8"))["respuestas"]
EXACTAS = {(urlsplit(k).path, tuple(sorted(parse_qsl(urlsplit(k).query)))): v for k, v in COPIA.items()}
SERIES = COPIA["/api/geo/series/"]["cuerpo"]["resultados"]
RESUMEN = COPIA["/api/geo/resumen/?nivel=sitio"]["cuerpo"]
LUGAR = {f["properties"]["id"]: f["properties"] for f in RESUMEN["features"]}
faltantes = {}


def responder(ruta: str):
    partes = urlsplit(ruta)
    q = dict(parse_qsl(partes.query))
    exacta = EXACTAS.get((partes.path, tuple(sorted(q.items()))))
    if exacta:
        return exacta["estado"], exacta["cuerpo"]
    if partes.path == "/api/geo/series/":
        def sirve(m):
            lugar = LUGAR.get(m["sitio_id"], {})
            return (("gas" not in q or m["gas"] == q["gas"]) and ("sitio" not in q or str(m["sitio_id"]) == q["sitio"])
                    and ("desde" not in q or (m["fecha"] or "") >= q["desde"])
                    and ("hasta" not in q or (m["fecha"] or "9") <= q["hasta"])
                    and all(k not in q or str(lugar.get(k)) == q[k] or str(m.get(k + "_id")) == q[k]
                            for k in ("vereda", "municipio", "departamento")))
        filas = [m for m in SERIES if sirve(m)]
        return 200, {"count": len(filas), "resultados": filas}
    faltantes[ruta] = faltantes.get(ruta, 0) + 1
    return 404, {"error": "No está en la copia de pruebas."}


class Manejador(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        estado, cuerpo = (200, faltantes) if self.path == "/faltantes" else responder(self.path)
        datos = json.dumps(cuerpo, ensure_ascii=False).encode()
        self.send_response(estado)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def log_message(self, *_):
        pass


def probar():
    assert len(responder("/api/geo/sitios/")[1]["features"]) == 492
    todas = responder("/api/geo/series/")[1]["count"]
    # Una consulta que se filtra aquí debe dar lo mismo que la capturada de la plataforma.
    for q in ({"gas": "CO2", "sitio": "105"}, {"gas": "CH4", "desde": "2024-01-01", "hasta": "2024-12-31"}):
        clave = ("/api/geo/series/", tuple(sorted(q.items())))
        real = EXACTAS.pop(clave)["cuerpo"]["resultados"]
        propia = responder("/api/geo/series/?" + urlencode(q))[1]["resultados"]
        assert sorted(map(str, real)) == sorted(map(str, propia)), (q, len(real), len(propia))
    assert responder("/api/no-existe/")[0] == 404
    print("datos.py correcto:", todas, "mediciones")


if __name__ == "__main__":
    if "--probar" in sys.argv:
        probar()
    else:
        ThreadingHTTPServer(("0.0.0.0", 9000), Manejador).serve_forever()
