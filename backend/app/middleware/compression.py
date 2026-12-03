"""Compresión gzip de respuestas JSON (optimización de carga del panel).

Las listas del panel (clínicas, facturas, usuarios, analítica) pesan decenas
o cientos de KB en JSON y bajan a ~10-20 % con gzip, lo que acorta la carga en
redes lentas.

Las conexiones SSE (telemetría en vivo #5 y asistente #20) NO se comprimen:
el GZipMiddleware de Starlette junta el contenido antes de enviarlo y eso
rompería el streaming. Se detectan por el header ``Accept: text/event-stream``,
que envían ambos clientes del frontend.
"""

from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

MIN_SIZE_BYTES = 1000  # respuestas más chicas no ganan nada al comprimirse
# Nota: el middleware de telemetría (#5) entrega las respuestas en modo
# streaming y, en ese caso, Starlette comprime aunque sean chicas. El costo
# es mínimo (unos bytes de cabecera) y la respuesta sigue siendo válida.


class SelectiveGZipMiddleware:
    def __init__(self, app: ASGIApp, minimum_size: int = MIN_SIZE_BYTES) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not _wants_event_stream(scope):
            await self.gzip(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _wants_event_stream(scope: Scope) -> bool:
    for name, value in scope.get("headers", []):
        if name == b"accept" and b"text/event-stream" in value:
            return True
    return False
