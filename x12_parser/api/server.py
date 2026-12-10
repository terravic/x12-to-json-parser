"""
HTTP REST API and SSE Streaming Server for X12 Healthcare Parser.

Standard library http.server implementation providing OpenAPI 3.1 endpoints,
Server-Sent Events (/v1/events), and standalone dashboard serving.
"""

import argparse
import json
import os
import queue
import sys
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse
from typing import Any, List, Optional, Sequence

from ..engine.base_parser import X12Parser
from ..ui.dashboard_generator import compute_dataset_telemetry, generate_html_dashboard


MAX_BODY_BYTES = 10 * 1024 * 1024

_SSE_CLIENTS_LOCK = threading.Lock()
_SSE_CLIENTS: List["queue.Queue[Optional[str]]"] = []


class X12HTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server with graceful SSE client teardown on shutdown."""

    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.sse_shutdown = threading.Event()

    def shutdown(self) -> None:
        self.sse_shutdown.set()
        with _SSE_CLIENTS_LOCK:
            for q in _SSE_CLIENTS:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
        super().shutdown()


def broadcast_sse_event(event_name: str, payload: Any) -> None:
    """Broadcast a JSON event payload to all connected SSE subscribers."""
    serialized = json.dumps(payload, default=str)
    msg = f"event: {event_name}\ndata: {serialized}\n\n"
    with _SSE_CLIENTS_LOCK:
        stale = []
        for q in _SSE_CLIENTS:
            try:
                q.put_nowait(msg)
            except queue.Full:
                stale.append(q)
        for s in stale:
            if s in _SSE_CLIENTS:
                _SSE_CLIENTS.remove(s)


class X12APIRequestHandler(BaseHTTPRequestHandler):
    """Handles HTTP requests for X12 parsing API, SSE telemetry, and plugin manifests."""

    def _set_headers(self, status_code: int = 200, content_type: str = "application/json") -> None:
        self.send_response(status_code)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
        self.end_headers()

    def do_OPTIONS(self) -> None:
        self._set_headers(204)

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path

        if path in ("/v1/health", "/health"):
            self._set_headers(200)
            res = {"status": "healthy", "version": "1.0.0", "service": "X12_Healthcare_Parser"}
            self.wfile.write(json.dumps(res, indent=2).encode("utf-8"))

        elif path in ("/v1/events", "/events"):
            query_params = parse_qs(parsed_url.query)
            is_once = query_params.get("once", [""])[0] == "1"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close" if is_once else "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

            client_queue: "queue.Queue[Optional[str]]" = queue.Queue(maxsize=32)
            with _SSE_CLIENTS_LOCK:
                _SSE_CLIENTS.append(client_queue)

            shutdown_evt = getattr(self.server, "sse_shutdown", None)
            try:
                init_msg = json.dumps({"status": "connected", "service": "X12_Healthcare_Parser"})
                self.wfile.write(f"event: status\ndata: {init_msg}\n\n".encode("utf-8"))
                self.wfile.flush()

                # Support non-blocking single-shot check in tests via ?once=1
                if is_once:
                    return

                last_keepalive = time.monotonic()
                while not (shutdown_evt and shutdown_evt.is_set()):
                    try:
                        msg = client_queue.get(timeout=1.0)
                        if msg is None:
                            break
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        if shutdown_evt and shutdown_evt.is_set():
                            break
                        now = time.monotonic()
                        if now - last_keepalive >= 15.0:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            last_keepalive = now
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                self.close_connection = True
                with _SSE_CLIENTS_LOCK:
                    if client_queue in _SSE_CLIENTS:
                        _SSE_CLIENTS.remove(client_queue)

        elif path in ("/openapi.json", "/v1/openapi.json"):
            openapi_path = os.path.join(os.path.dirname(__file__), "openapi.json")
            if os.path.exists(openapi_path):
                with open(openapi_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self._set_headers(200)
                self.wfile.write(content.encode("utf-8"))
            else:
                self._send_error_json(404, "OpenAPI definition not found")

        elif path in ("/.well-known/ai-plugin.json", "/ai-plugin.json"):
            manifest_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "manifests", "ai-plugin.json")
            if os.path.exists(manifest_path):
                with open(manifest_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self._set_headers(200)
                self.wfile.write(content.encode("utf-8"))
            else:
                self._send_error_json(404, "AI plugin manifest not found")

        elif path in ("/skill-manifest.json", "/v1/skill-manifest.json"):
            manifest_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "manifests", "skill-manifest.json")
            if os.path.exists(manifest_path):
                with open(manifest_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self._set_headers(200)
                self.wfile.write(content.encode("utf-8"))
            else:
                self._send_error_json(404, "Skill manifest not found")

        elif path in ("/", "/dashboard", "/dashboard.html", "/ui", "/v1/dashboard"):
            project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
            candidates = [
                os.path.join(project_root, "dashboard.html"),
                os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "x12_mapping_dashboard.html"),
            ]
            served = False
            for cpath in candidates:
                if os.path.exists(cpath):
                    with open(cpath, "r", encoding="utf-8") as f:
                        content = f.read()
                    self._set_headers(200, content_type="text/html")
                    self.wfile.write(content.encode("utf-8"))
                    served = True
                    break
            if not served:
                html_content = generate_html_dashboard(title="EDI X12 Semantic Mapping Engine")
                self._set_headers(200, content_type="text/html")
                self.wfile.write(html_content.encode("utf-8"))

        else:
            self._send_error_json(404, f"Endpoint not found: {path}")

    def do_POST(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        query = parsed_url.query

        if path in ("/v1/parse/x12", "/parse", "/dashboard", "/v1/dashboard/generate"):
            raw_cl = self.headers.get("Content-Length")
            if raw_cl is None:
                self._send_error_json(400, "Empty request body. Please provide raw X12 EDI text.")
                return
            try:
                content_length = int(raw_cl)
            except ValueError:
                self._send_error_json(400, "Invalid Content-Length header.")
                return
            if content_length <= 0:
                self._send_error_json(400, "Empty or invalid request body length.")
                return
            if content_length > MAX_BODY_BYTES:
                self._send_error_json(413, f"Request body exceeds maximum allowed size of {MAX_BODY_BYTES} bytes.")
                return

            body_bytes = self.rfile.read(content_length)
            content_type = self.headers.get("Content-Type", "").lower()
            accept_header = self.headers.get("Accept", "").lower()
            query_params = parse_qs(query)

            raw_x12 = ""
            context = ""
            source_path = "api/live_stream.x12"
            requested_format = "json"
            include_telemetry = query_params.get("include_telemetry", [""])[0] == "1"
            query_format = query_params.get("format", [""])[0].lower()

            if query_format == "html" or path in ("/dashboard", "/v1/dashboard/generate"):
                requested_format = "html"
            elif "text/html" in accept_header and "application/json" not in accept_header:
                requested_format = "html"

            try:
                if "application/json" in content_type:
                    payload = json.loads(body_bytes.decode("utf-8"))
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
                    if payload.get("source_path"):
                        source_path = str(payload.get("source_path"))
                    if str(payload.get("format", "")).lower() == "html" or payload.get("dashboard") is True:
                        requested_format = "html"
                else:
                    raw_x12 = body_bytes.decode("utf-8")
            except Exception as e:
                self._send_error_json(400, f"Malformed request body: {str(e)}")
                return

            if not raw_x12 or not raw_x12.strip():
                self._send_error_json(400, "No raw X12 content provided in 'raw_x12' field or body.")
                return

            try:
                t0 = time.perf_counter()
                parsed_result = X12Parser.parse(raw_x12)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                has_x12_structure = bool(
                    parsed_result.get("interchange_header")
                    or (parsed_result.get("summary") or {}).get("total_transaction_sets_count", 0) > 0
                )
                if not has_x12_structure:
                    self._send_error_json(
                        400,
                        "Invalid X12 payload: no ISA interchange header or ST transaction set found.",
                    )
                    return
                if context:
                    parsed_result["request_context"] = context

                # Broadcast live incremental update to any connected SSE dashboard clients
                meta = compute_dataset_telemetry(
                    parsed_result,
                    raw_x12=raw_x12,
                    source_path=source_path,
                    parse_ms=elapsed_ms,
                )
                event_record = {
                    "id": f"sse_{int(time.time() * 1000)}_{meta['sha256'][:8]}",
                    "meta": meta,
                    "parsed_data": parsed_result,
                    "raw_x12": raw_x12,
                }
                broadcast_sse_event("parse_update", event_record)

                if requested_format == "html":
                    html_dashboard = X12Parser.generate_dashboard(
                        parsed_result,
                        raw_x12=raw_x12,
                        title="EDI X12 Semantic Mapping Engine",
                    )
                    self._set_headers(200, content_type="text/html")
                    self.wfile.write(html_dashboard.encode("utf-8"))
                elif include_telemetry:
                    self._set_headers(200, content_type="application/json")
                    self.wfile.write(json.dumps(event_record, indent=2, default=str).encode("utf-8"))
                else:
                    self._set_headers(200, content_type="application/json")
                    self.wfile.write(json.dumps(parsed_result, indent=2, default=str).encode("utf-8"))
            except Exception as e:
                self._send_error_json(400, f"X12 parsing error: {str(e)}")
        else:
            self._send_error_json(404, f"Endpoint not found: {path}")

    def _send_error_json(self, code: int, message: str) -> None:
        self._set_headers(code)
        err = {"error": message, "details": message, "status_code": code}
        self.wfile.write(json.dumps(err, indent=2).encode("utf-8"))

    def log_message(self, format: str, *args: Any) -> None:
        """Custom clean logging format."""
        sys.stderr.write(f"[X12-API] {self.address_string()} - {format % args}\n")


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the multi-threaded HTTP & SSE API server."""
    if not (1 <= port <= 65535):
        raise ValueError(f"Port must be between 1 and 65535, got {port}.")
    server_address = (host, port)
    httpd = X12HTTPServer(server_address, X12APIRequestHandler)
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
        httpd.server_close()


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
    port = args.port if args.port is not None else (args.positional_port if args.positional_port is not None else 8000)
    run_server(host=args.host, port=port)


if __name__ == "__main__":
    main()
