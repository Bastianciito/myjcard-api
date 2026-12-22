import ipaddress
from collections.abc import Iterable

from opentelemetry import propagate, trace
from starlette.types import Scope

HEALTHZ_PATH = "/api/v1/healthz"
PROBE_METHOD = "GET"


def _is_loopback(host: object) -> bool:
    if not isinstance(host, str):
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_container_probe(method: object, path: object, client_host: object, *, traced: bool) -> bool:
    return (
        not traced and method == PROBE_METHOD and path == HEALTHZ_PATH and _is_loopback(client_host)
    )


def _carries_trace_context(headers: Iterable[tuple[bytes, bytes]]) -> bool:
    carrier = {name.decode("latin-1"): value.decode("latin-1") for name, value in headers}
    return trace.get_current_span(propagate.extract(carrier)).get_span_context().is_valid


def is_container_probe_request(scope: Scope) -> bool:
    client = scope.get("client")
    host = client[0] if client else None
    if not is_container_probe(scope.get("method"), scope.get("path"), host, traced=False):
        return False
    return not _carries_trace_context(scope.get("headers", []))
