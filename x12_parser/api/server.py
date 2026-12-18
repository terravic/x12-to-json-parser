"""
HTTP REST API and SSE Streaming Server for X12 Healthcare Parser.

Standard library http.server implementation providing OpenAPI 3.1 endpoints,
Server-Sent Events (/v1/events), and standalone dashboard serving.
"""

import argparse
import json
import os
import queue
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from typing import Any, Dict, NamedTuple, Optional, Sequence, Set, Tuple

from .. import __version__
from ..engine.base_parser import X12Parser
from ..ui.dashboard_generator import compute_dataset_telemetry, generate_html_dashboard


MAX_BODY_BYTES = 10 * 1024 * 1024

_API_DIR = Path(__file__).resolve().parent
_PACKAGE_DIR = _API_DIR.parent
_PROJECT_ROOT = _PACKAGE_DIR.parent
_STATIC_JSON_ROUTES = {
    "/openapi.json": (_API_DIR / "openapi.json", "OpenAPI definition not found"),
    "/v1/openapi.json": (_API_DIR / "openapi.json", "OpenAPI definition not found"),
    "/.well-known/ai-plugin.json": (_PACKAGE_DIR / "manifests" / "ai-plugin.json", "AI plugin manifest not found"),
    "/ai-plugin.json": (_PACKAGE_DIR / "manifests" / "ai-plugin.json", "AI plugin manifest not found"),
    "/skill-manifest.json": (_PACKAGE_DIR / "manifests" / "skill-manifest.json", "Skill manifest not found"),
    "/v1/skill-manifest.json": (_PACKAGE_DIR / "manifests" / "skill-manifest.json", "Skill manifest not found"),
}
_DASHBOARD_CANDIDATES = (
    _PROJECT_ROOT / "dashboard.html",
    _PACKAGE_DIR / "ui" / "x12_mapping_dashboard.html",
)
_DASHBOARD_GET_PATHS = frozenset({"/", "/dashboard", "/dashboard.html", "/ui", "/v1/dashboard"})
_PARSE_POST_PATHS = frozenset({"/v1/parse/x12", "/parse", "/dashboard", "/v1/dashboard/generate"})

_SSE_CLIENTS_LOCK = threading.Lock()
_SSE_CLIENTS: Set["queue.Queue[Optional[bytes]]"] = set()
_STATIC_FILE_CACHE_LOCK = threading.Lock()
_STATIC_FILE_CACHE: Dict[Path, Tuple[int, int, bytes]] = {}


class _ParseRequest(NamedTuple):
    raw_x12: str
    context: str
    source_path: str
    requested_format: str
    include_telemetry: bool


def _read_cached_file(file_path: Path) -> bytes:
    """Read a static file with fstat-backed mtime_ns/size cache invalidation (no TOCTOU)."""
    with file_path.open("rb") as f:
        st = os.fstat(f.fileno())
        with _STATIC_FILE_CACHE_LOCK:
            cached = _STATIC_FILE_CACHE.get(file_path)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                return cached[2]
        body = f.read()
    with _STATIC_FILE_CACHE_LOCK:
        _STATIC_FILE_CACHE[file_path] = (st.st_mtime_ns, st.st_size, body)
    return body


def _format_sse_event(event_name: str, payload: Any) -> bytes:
    serialized = json.dumps(payload, default=str)
    return f"event: {event_name}\ndata: {serialized}\n\n".encode("utf-8")


def _server_sse_registry(
    server: Any = None,
) -> Tuple[threading.Lock, Set["queue.Queue[Optional[bytes]]"]]:
    if server is not None and hasattr(server, "sse_clients_lock") and hasattr(server, "sse_clients"):
        return server.sse_clients_lock, server.sse_clients
    return _SSE_CLIENTS_LOCK, _SSE_CLIENTS


def _has_sse_clients(server: Any = None) -> bool:
    lock, clients = _server_sse_registry(server)
    with lock:
        return bool(clients)


class X12HTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server with per-instance SSE registry and graceful shutdown."""

    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.sse_shutdown = threading.Event()
        self.sse_clients_lock = threading.Lock()
        self.sse_clients: Set["queue.Queue[Optional[bytes]]"] = set()

    def shutdown(self) -> None:
        self.sse_shutdown.set()
        with self.sse_clients_lock:
            for client_queue in self.sse_clients:
                try:
                    client_queue.put_nowait(None)
                except queue.Full:
                    pass
        super().shutdown()


def broadcast_sse_event(event_name: str, payload: Any, server: Any = None) -> None:
    """Broadcast a JSON event payload to all connected SSE subscribers for the target server."""
    if not _has_sse_clients(server):
        return
    frame = _format_sse_event(event_name, payload)
    lock, clients = _server_sse_registry(server)
    with lock:
        stale = []
        for client_queue in clients:
            try:
                client_queue.put_nowait(frame)
            except queue.Full:
                stale.append(client_queue)
        clients.difference_update(stale)


class X12APIRequestHandler(BaseHTTPRequestHandler):
    """Handles HTTP requests for X12 parsing API, SSE telemetry, and plugin manifests."""

    timeout = 30

    def _set_headers(
        self,
        status_code: int = 200,
        content_type: str = "application/json",
        content_length: Optional[int] = None,
    ) -> None:
        self.send_response(status_code)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        if content_length is not None:
            self.send_header("Content-Length", str(content_length))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
        self.end_headers()

    def do_OPTIONS(self) -> None:
        self._set_headers(204, content_length=0)

    def _send_bytes(self, status_code: int, body: bytes, content_type: str = "application/json") -> None:
        self._set_headers(status_code, content_type=content_type, content_length=len(body))
        self.wfile.write(body)

    def _send_json(self, status_code: int, payload: Any) -> None:
        self._send_bytes(status_code, json.dumps(payload, indent=2).encode("utf-8"))

    def _send_file(self, file_path: Path, content_type: str, not_found_message: str) -> None:
        try:
            body = _read_cached_file(file_path)
        except OSError:
            self._send_error_json(404, not_found_message)
            return
        self._send_bytes(200, body, content_type=content_type)

    def _handle_sse_stream(self, query: str) -> None:
        query_params = parse_qs(query)
        is_once = query_params.get("once", [""])[0] == "1"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close" if is_once else "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        client_queue: Optional["queue.Queue[Optional[bytes]]"] = None
        sse_lock, sse_clients = _server_sse_registry(self.server)
        shutdown_evt = getattr(self.server, "sse_shutdown", None)
        is_shutting_down = (lambda: shutdown_evt.is_set()) if shutdown_evt is not None else (lambda: False)
        try:
            self.wfile.write(
                _format_sse_event("status", {"status": "connected", "service": "X12_Healthcare_Parser"})
            )
            self.wfile.flush()

            # Support non-blocking single-shot check in tests via ?once=1
            if is_once:
                return

            client_queue = queue.Queue(maxsize=32)
            with sse_lock:
                if is_shutting_down():
                    client_queue = None
                    return
                sse_clients.add(client_queue)

            last_keepalive = time.monotonic()
            while not is_shutting_down():
                try:
                    frame = client_queue.get(timeout=1.0)
                except queue.Empty:
                    if is_shutting_down():
                        break
                    now = time.monotonic()
                    if now - last_keepalive >= 15.0:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_keepalive = now
                    continue
                if frame is None:
                    break
                self.wfile.write(frame)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.close_connection = True
            if client_queue is not None:
                with sse_lock:
                    sse_clients.discard(client_queue)

    def _handle_dashboard_get(self) -> None:
        for candidate in _DASHBOARD_CANDIDATES:
            try:
                body = _read_cached_file(candidate)
            except OSError:
                continue
            self._send_bytes(200, body, content_type="text/html")
            return
        html_content = generate_html_dashboard(title="EDI X12 Semantic Mapping Engine")
        self._send_bytes(200, html_content.encode("utf-8"), content_type="text/html")

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path

        if path in ("/v1/health", "/health"):
            self._send_json(200, {"status": "healthy", "version": __version__, "service": "X12_Healthcare_Parser"})
        elif path in ("/v1/events", "/events"):
            self._handle_sse_stream(parsed_url.query)
        elif path in _STATIC_JSON_ROUTES:
            file_path, not_found_message = _STATIC_JSON_ROUTES[path]
            self._send_file(file_path, "application/json", not_found_message)
        elif path in _DASHBOARD_GET_PATHS:
            self._handle_dashboard_get()
        else:
            self._send_error_json(404, f"Endpoint not found: {path}")

    def _read_request_body(self) -> Optional[bytes]:
        raw_content_length = self.headers.get("Content-Length")
        if raw_content_length is None:
            self._send_error_json(400, "Empty request body. Please provide raw X12 EDI text.")
            return None
        try:
            content_length = int(raw_content_length)
        except ValueError:
            self._send_error_json(400, "Invalid Content-Length header.")
            return None
        if content_length <= 0:
            self._send_error_json(400, "Empty or invalid request body length.")
            return None
        if content_length > MAX_BODY_BYTES:
            self._send_error_json(413, f"Request body exceeds maximum allowed size of {MAX_BODY_BYTES} bytes.")
            return None
        try:
            body = self.rfile.read(content_length)
        except (socket.timeout, TimeoutError):
            self._send_error_json(408, "Timed out while reading request body.")
            return None
        if len(body) < content_length:
            self._send_error_json(400, "Incomplete request body: connection closed before Content-Length bytes received.")
            return None
        return body

    def _decode_parse_request(self, body_bytes: bytes, path: str, query: str) -> Optional[_ParseRequest]:
        content_type = self.headers.get("Content-Type", "").lower()
        accept_header = self.headers.get("Accept", "").lower()
        query_params = parse_qs(query)

        context = ""
        source_path = "api/live_stream.x12"
        include_telemetry = query_params.get("include_telemetry", [""])[0] == "1"
        query_format = query_params.get("format", [""])[0].lower()

        if query_format == "html" or path in ("/dashboard", "/v1/dashboard/generate"):
            requested_format = "html"
        elif query_format == "json":
            requested_format = "json"
        elif "text/html" in accept_header and "application/json" not in accept_header:
            requested_format = "html"
        else:
            requested_format = "json"

        try:
            if "application/json" in content_type:
                payload = json.loads(body_bytes)
                if not isinstance(payload, dict):
                    raise ValueError("Expected JSON object request body.")
                raw_val = payload.get("raw_x12", "")
                if not isinstance(raw_val, str):
                    raise ValueError("Field 'raw_x12' must be a string.")
                raw_x12 = raw_val
                ctx_val = payload.get("context", "")
                if ctx_val is not None and not isinstance(ctx_val, str):
                    raise ValueError("Field 'context' must be a string.")
                context = ctx_val or ""
                src_val = payload.get("source_path")
                if src_val is not None and not isinstance(src_val, str):
                    raise ValueError("Field 'source_path' must be a string.")
                if src_val:
                    source_path = src_val
                fmt_val = payload.get("format")
                if fmt_val is not None and not isinstance(fmt_val, str):
                    raise ValueError("Field 'format' must be a string.")
                dash_val = payload.get("dashboard")
                if dash_val is not None and not isinstance(dash_val, bool):
                    raise ValueError("Field 'dashboard' must be a boolean.")
                fmt_lower = (fmt_val or "").lower()
                if fmt_lower == "html" or dash_val is True:
                    requested_format = "html"
                elif fmt_lower == "json" and path not in ("/dashboard", "/v1/dashboard/generate"):
                    requested_format = "json"
            else:
                raw_x12 = body_bytes.decode("utf-8")
        except Exception as e:
            self._send_error_json(400, f"Malformed request body: {e}")
            return None

        if not raw_x12 or raw_x12.isspace():
            self._send_error_json(400, "No raw X12 content provided in 'raw_x12' field or body.")
            return None

        return _ParseRequest(raw_x12, context, source_path, requested_format, include_telemetry)

    def do_POST(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path not in _PARSE_POST_PATHS:
            self._send_error_json(404, f"Endpoint not found: {path}")
            return

        body_bytes = self._read_request_body()
        if body_bytes is None:
            return
        req = self._decode_parse_request(body_bytes, path, parsed_url.query)
        if req is None:
            return

        try:
            t0 = time.perf_counter()
            parsed_result = X12Parser.parse(req.raw_x12)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            has_x12_structure = bool(
                parsed_result.get("interchange_header")
                or parsed_result["summary"].get("total_transaction_sets_count", 0) > 0
            )
            if not has_x12_structure:
                self._send_error_json(
                    400,
                    "Invalid X12 payload: no ISA interchange header or ST transaction set found.",
                )
                return
            if req.context:
                parsed_result["request_context"] = req.context

            has_subscribers = _has_sse_clients(self.server)
            needs_telemetry = has_subscribers or req.include_telemetry
            meta: Optional[Dict[str, Any]] = None
            event_record: Optional[Dict[str, Any]] = None

            if needs_telemetry or req.requested_format == "html":
                meta = compute_dataset_telemetry(
                    parsed_result,
                    raw_x12=req.raw_x12,
                    source_path=req.source_path,
                    parse_ms=elapsed_ms,
                )
                if needs_telemetry:
                    event_record = {
                        "id": f"sse_{int(time.time() * 1000)}_{meta['sha256'][:8]}",
                        "meta": meta,
                        "parsed_data": parsed_result,
                        "raw_x12": req.raw_x12,
                    }
                    if has_subscribers:
                        broadcast_sse_event("parse_update", event_record, server=self.server)

            if req.requested_format == "html":
                html_dashboard = generate_html_dashboard(
                    parsed_result,
                    raw_x12=req.raw_x12,
                    title="EDI X12 Semantic Mapping Engine",
                    source_path=req.source_path,
                    _precomputed_meta=meta,
                )
                self._send_bytes(200, html_dashboard.encode("utf-8"), content_type="text/html")
            elif req.include_telemetry:
                self._send_json(200, event_record)
            else:
                self._send_json(200, parsed_result)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            self._send_error_json(400, f"X12 parsing error: {e}")

    def _send_error_json(self, code: int, message: str) -> None:
        self._send_json(code, {"error": message, "details": message, "status_code": code})

    def log_message(self, format: str, *args: Any) -> None:
        """Custom clean logging format."""
        sys.stderr.write(f"[X12-API] {self.address_string()} - {format % args}\n")


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the multi-threaded HTTP & SSE API server."""
    if not (1 <= port <= 65535):
        raise ValueError(f"Port must be between 1 and 65535, got {port}.")
    with X12HTTPServer((host, port), X12APIRequestHandler) as httpd:
        print("==================================================")
        print(f"X12 Healthcare Parser API & SSE Server at http://{host}:{port}")
        print(f"  - Dashboard UI:    http://{host}:{port}/dashboard")
        print(f"  - SSE Live Stream: http://{host}:{port}/v1/events")
        print(f"  - Health Check:    http://{host}:{port}/v1/health")
        print(f"  - Parse Endpoint:  POST http://{host}:{port}/v1/parse/x12")
        print("==================================================")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down server...")
            httpd.shutdown()


def _parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid port number: {value!r}") from exc
    if not (1 <= port <= 65535):
        raise argparse.ArgumentTypeError(f"Port must be between 1 and 65535, got {port}")
    return port


def main(argv: Optional[Sequence[str]] = None) -> None:
    """CLI entrypoint for `x12-server` and `python3 -m x12_parser.api.server`."""
    parser = argparse.ArgumentParser(
        description="Run the X12 Healthcare Parser HTTP REST & SSE server."
    )
    parser.add_argument(
        "positional_port",
        nargs="?",
        type=_parse_port,
        help="Optional port number (shorthand for --port)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1)",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=_parse_port,
        default=None,
        help="TCP port to listen on (default: 8000)",
    )
    args = parser.parse_args(argv)
    if args.port is not None and args.positional_port is not None and args.port != args.positional_port:
        parser.error(f"Conflicting ports specified: positional {args.positional_port} vs --port {args.port}")
    port = args.port if args.port is not None else args.positional_port
    if port is None:
        port = 8000
    run_server(host=args.host, port=port)


if __name__ == "__main__":
    main()
