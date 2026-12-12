from __future__ import annotations

import hmac
import json
import logging
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlparse

from .profiles import Profile
from .simulator import SimulationError, VirtualController


class APIError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class SimulatorHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def create_handler(
    controller: VirtualController,
    api_token: str | None = None,
    max_request_bytes: int = 256 * 1024,
) -> type[BaseHTTPRequestHandler]:
    if max_request_bytes <= 0:
        raise ValueError("max_request_bytes must be positive")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "irsimulator"
        sys_version = ""

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch(self._get)

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch(self._post)

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch(self._delete)

        def _dispatch(self, operation: Any) -> None:
            try:
                self._authorize()
                status, payload = operation()
                self._send(status, payload)
            except (APIError, KeyError, ValueError, SimulationError) as exc:
                self.close_connection = True
                self._send(getattr(exc, "status", 400), {"error": str(exc)})
            except Exception:
                logging.exception(
                    "Unhandled simulator request failure method=%s path=%s",
                    self.command,
                    self.path,
                )
                self._send(500, {"error": "internal server error"})

        def _get(self) -> tuple[int, Any]:
            path = urlparse(self.path).path
            if path == "/health":
                return 200, {"status": "ok", "faults": controller.fault_snapshot()}
            if path == "/ready":
                faults = set(controller.fault_snapshot())
                ready = "offline" not in faults and "power_loss" not in faults
                return (200 if ready else 503), {
                    "status": "ready" if ready else "not_ready",
                    "blocking_faults": sorted(faults & {"offline", "power_loss"}),
                }
            if path == "/profiles":
                return 200, [item.to_dict() for item in controller.profiles.values()]
            if path == "/metrics":
                return 200, controller.metrics()
            if path == "/state":
                return 200, controller.appliance_snapshot()
            raise APIError("not found", 404)

        def _post(self) -> tuple[int, dict[str, Any]]:
            path = urlparse(self.path).path
            if path == "/faults/clear":
                controller.clear_faults()
                return 200, {"status": "cleared"}
            if path not in {"/transmit", "/learn", "/profiles", "/faults"}:
                raise APIError("not found", 404)
            body = self._body()
            if path == "/transmit":
                event = controller.transmit(
                    body["profile_id"], body["command"],
                    body.get("appliance_id"),
                )
                return 200, {
                    "delivered": event.delivered,
                    "appliance_id": event.appliance_id,
                    "pulse_count": len(event.pulses),
                }
            if path == "/learn":
                profile = controller.learn(
                    body["profile_id"], body["name"], body["brand"],
                    body["command"], body["pulses"], body.get("frequency_hz", 38000),
                )
                return 201, profile.to_dict()
            if path == "/profiles":
                profile = Profile.from_dict(body)
                controller.profile_store.save(profile)
                controller.register_profile(profile)
                return 201, profile.to_dict()
            if path == "/faults":
                controller.inject(body["fault"])
                return 200, {"fault": body["fault"]}
            raise APIError("not found", 404)

        def _delete(self) -> tuple[int, dict[str, Any]]:
            path = urlparse(self.path).path
            prefix = "/profiles/"
            if path.startswith(prefix):
                profile_id = path[len(prefix):]
                if not profile_id:
                    raise APIError("profile id is required")
                if not controller.delete_profile(profile_id):
                    raise APIError("profile not found", 404)
                return 200, {"deleted": profile_id}
            raise APIError("not found", 404)

        def _body(self) -> dict[str, Any]:
            content_type = self.headers.get("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise APIError("Content-Type must be application/json", 415)
            if self.headers.get("Transfer-Encoding"):
                raise APIError("Transfer-Encoding is not supported")
            length = self.headers.get("Content-Length")
            if not length:
                raise APIError("JSON request body is required")
            try:
                byte_count = int(length)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
                raise APIError(f"invalid Content-Length: {length}") from exc
            if byte_count < 0:
                raise APIError("Content-Length cannot be negative")
            if byte_count > max_request_bytes:
                raise APIError(
                    f"request body exceeds {max_request_bytes} bytes", 413
                )
            try:
                body = json.loads(self.rfile.read(byte_count))
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
                raise APIError(f"invalid JSON body: {exc}") from exc
            if not isinstance(body, dict):
                raise APIError("JSON body must be an object")
            return body

        def _send(self, status: int, payload: Any) -> None:
            data = json.dumps(payload, sort_keys=True).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 401:
                self.send_header("WWW-Authenticate", 'Bearer realm="irsimulator"')
            self.send_header("Content-Length", str(len(data)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def _authorize(self) -> None:
            if api_token is None or (
                self.command == "GET" and urlparse(self.path).path in {"/health", "/ready"}
            ):
                return
            supplied = self.headers.get("Authorization", "")
            expected = f"Bearer {api_token}"
            if not hmac.compare_digest(supplied, expected):
                raise APIError("valid bearer token required", 401)

        def log_message(self, format: str, *args: Any) -> None:
            logging.info(
                "HTTP request client=%s message=%s",
                self.address_string(),
                format % args,
            )

    return Handler


def serve(controller: VirtualController, host: str = "127.0.0.1",
          port: int = 8765, api_token: str | None = None,
          max_request_bytes: int = 256 * 1024) -> None:
    if not _is_loopback_host(host) and not api_token:
        raise ValueError(
            "a bearer token is required when binding to a non-loopback address"
        )
    if not _is_loopback_host(host) and api_token and len(api_token) < 16:
        raise ValueError("the network bearer token must contain at least 16 characters")
    server = SimulatorHTTPServer(
        (host, port), create_handler(controller, api_token, max_request_bytes)
    )

    def request_shutdown(signum: int, _frame: Any) -> None:
        logging.info("Shutdown requested signal=%s", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    logging.info("IR simulator listening host=%s port=%s", host, port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False

