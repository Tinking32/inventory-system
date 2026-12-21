"""Opt-in OTLP/HTTP traces. Never record payloads, URLs, headers or exception text."""

import os
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_w3c = TraceContextTextMapPropagator()
tracer = trace.NoOpTracer()


def configure_tracing():
    global tracer
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if not endpoint:
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": "inventory"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=3)))
    tracer = provider.get_tracer("inventory")
    return provider


@contextmanager
def span(name, **kwargs):
    with tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False, **kwargs
    ) as current:
        try:
            yield current
        except BaseException:
            current.set_status(trace.StatusCode.ERROR)
            raise


class TraceMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in {"/metrics", "/healthz", "/check_health"}:
            return await self.app(scope, receive, send)
        parent = dict(scope["headers"]).get(b"traceparent", b"").decode("ascii", "ignore")
        context = _w3c.extract({"traceparent": parent})
        with span("http.request", context=context, kind=trace.SpanKind.SERVER) as current:

            async def observe(message):
                if message["type"] == "http.response.start":
                    status = message["status"]
                    route = getattr(scope.get("route"), "path", "unmatched")
                    current.update_name(f"{scope['method']} {route}")
                    current.set_attribute("http.response.status_code", status)
                    if status >= 500:
                        current.set_status(trace.StatusCode.ERROR)
                    if current.is_recording():
                        tid = format(current.get_span_context().trace_id, "032x")
                        message.setdefault("headers", []).append((b"x-trace-id", tid.encode()))
                await send(message)

            await self.app(scope, receive, observe)


def gateway_headers():
    headers = {}
    _w3c.inject(headers)
    return headers
