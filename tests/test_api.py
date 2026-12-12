import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
import tempfile
import time
from urllib.request import urlopen

from http.server import ThreadingHTTPServer

from irsimulator.api import create_handler
from irsimulator.cli import seed_profiles
from irsimulator.profiles import ProfileStore
from irsimulator.simulator import Simulation


class APITests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        path = Path(self.temporary.name) / "profiles.json"
        seed_profiles(ProfileStore(path))
        simulation = Simulation(path)
        self.token = "test-only-api-token-1234"
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            create_handler(simulation.controller, self.token),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.connection = HTTPConnection(
            "127.0.0.1", self.server.server_address[1], timeout=5
        )

    def tearDown(self) -> None:
        self.connection.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temporary.cleanup()

    def request(self, method: str, path: str, body: dict | None = None):
        payload = json.dumps(body) if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}"}
        if payload:
            headers["Content-Type"] = "application/json"
        self.connection.request(method, path, payload, headers)
        response = self.connection.getresponse()
        return response.status, json.loads(response.read())

    def test_health_and_transmit(self) -> None:
        self.assertEqual(self.request("GET", "/health")[0], 200)
        status, payload = self.request(
            "POST", "/transmit",
            {"profile_id": "living-room-tv", "command": "power"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["delivered"])

    def test_rejects_bad_json_shape(self) -> None:
        self.connection.request(
            "POST", "/profiles", "[]", {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            }
        )
        response = self.connection.getresponse()
        self.assertEqual(response.status, 400)
        self.assertIn("error", json.loads(response.read()))

    def test_posted_profile_is_immediately_transmittable(self) -> None:
        status, profile = self.request("POST", "/profiles", {
            "id": "new-tv",
            "name": "New TV",
            "brand": "Acme",
            "protocol": "NEC",
            "address": 42,
            "commands": {"power": 7},
        })
        self.assertEqual(status, 201)
        self.assertEqual(profile["id"], "new-tv")
        status, event = self.request(
            "POST", "/transmit", {"profile_id": "new-tv", "command": "power"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(event["delivered"])

    def test_protected_endpoint_rejects_missing_token(self) -> None:
        self.connection.request("GET", "/profiles")
        response = self.connection.getresponse()
        self.assertEqual(response.status, 401)
        self.assertEqual(response.getheader("WWW-Authenticate"),
                         'Bearer realm="irsimulator"')
        response.read()

    def test_health_is_public_but_readiness_tracks_blocking_faults(self) -> None:
        status, payload = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(self.request("POST", "/faults", {"fault": "offline"})[0], 200)
        status, payload = self.request("GET", "/ready")
        self.assertEqual(status, 503)
        self.assertEqual(payload["blocking_faults"], ["offline"])
        self.assertEqual(self.request("POST", "/faults/clear")[0], 200)
        self.assertEqual(self.request("GET", "/ready")[0], 200)

    def test_request_size_limit_prevents_large_bodies(self) -> None:
        self.connection.request(
            "POST", "/profiles", " " * (256 * 1024 + 1), {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            }
        )
        response = self.connection.getresponse()
        self.assertEqual(response.status, 413)
        response.read()


class LifecycleTests(unittest.TestCase):
    def test_sigterm_drains_server_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            port_socket = socket.socket()
            port_socket.bind(("127.0.0.1", 0))
            port = port_socket.getsockname()[1]
            port_socket.close()
            process = subprocess.Popen([
                sys.executable, "-m", "irsimulator",
                "--profiles", os.path.join(temporary, "profiles.json"),
                "serve", "--host", "127.0.0.1", "--port", str(port),
            ], cwd=Path(__file__).parents[1])
            try:
                for _ in range(50):
                    try:
                        with urlopen(
                            f"http://127.0.0.1:{port}/health", timeout=0.2
                        ):
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    self.fail("server did not become healthy")
                process.terminate()
                self.assertEqual(process.wait(timeout=5), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    unittest.main()

