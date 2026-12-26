import json
import os
import socket
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from time import monotonic, time
from typing import Any

import grpc  # type: ignore[import-untyped]
from app.config import Settings
from app.infra.db.engine import create_app_engine
from app.infra.observability.telemetry import Telemetry, configure_telemetry
from fastapi import FastAPI
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2 as metrics_messages
from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2_grpc as metrics_service
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as trace_messages
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc as trace_service

SPANS_OF_SEVERAL_BATCHES = 1500


class Collector(
    trace_service.TraceServiceServicer,
    metrics_service.MetricsServiceServicer,
):
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.spans: list[str] = []
        self.metrics: list[str] = []

    def Export(self, request: Any, context: grpc.ServicerContext) -> Any:  # noqa: N802
        if isinstance(request, metrics_messages.ExportMetricsServiceRequest):
            scopes = [scope for part in request.resource_metrics for scope in part.scope_metrics]
            self.metrics += [metric.name for scope in scopes for metric in scope.metrics]
            return metrics_messages.ExportMetricsServiceResponse()
        if self.failures > 0:
            self.failures -= 1
            context.abort(grpc.StatusCode.UNAVAILABLE, "not yet")
        found = [scope for part in request.resource_spans for scope in part.scope_spans]
        self.spans += [span.name for scope in found for span in scope.spans]
        return trace_messages.ExportTraceServiceResponse()


@contextmanager
def silent() -> Iterator[tuple[int, Collector]]:
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1], Collector(0)


@contextmanager
def closed() -> Iterator[tuple[int, Collector]]:
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield reserved.getsockname()[1], Collector(0)


@contextmanager
def working(failures: int = 0) -> Iterator[tuple[int, Collector]]:
    collector = Collector(failures)
    server = grpc.server(ThreadPoolExecutor(max_workers=2))
    trace_service.add_TraceServiceServicer_to_server(collector, server)  # type: ignore[no-untyped-call]
    metrics_service.add_MetricsServiceServicer_to_server(collector, server)  # type: ignore[no-untyped-call]
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield port, collector
    finally:
        server.stop(grace=None).wait()


def started(port: int) -> Telemetry:
    os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = f"http://127.0.0.1:{port}"
    settings = Settings()
    engine = create_app_engine(settings.database_url.get_secret_value())
    found = configure_telemetry(FastAPI(), engine, settings)
    assert found is not None
    return found


def record(telemetry: Telemetry, spans: int) -> None:
    tracer = telemetry.tracer_provider.get_tracer("test")
    for number in range(spans):
        tracer.start_span(f"span {number}").end()
    telemetry.meter_provider.get_meter("test").create_counter("last.count").add(1)


CASES: dict[str, Callable[[], AbstractContextManager[tuple[int, Collector]]]] = {
    "silent": silent,
    "closed": closed,
    "working": working,
    "retried": lambda: working(failures=1),
}


def main(case: str) -> None:
    with CASES[case]() as (port, collector):
        telemetry = started(port)
        record(telemetry, SPANS_OF_SEVERAL_BATCHES)
        if case == "retried":
            telemetry.tracer_provider.force_flush()
        before_the_stop = len(collector.spans)
        start = monotonic()
        telemetry.shutdown()
        elapsed = monotonic() - start
        found = {
            "elapsed": elapsed,
            "stopped_at": time(),
            "before_the_stop": before_the_stop,
            "spans": len(collector.spans),
            "metrics": collector.metrics,
        }
    sys.stdout.write(json.dumps(found))


if __name__ == "__main__":
    main(sys.argv[1])
