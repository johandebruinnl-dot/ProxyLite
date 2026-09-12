from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from configurator.server import ConfiguratorHandler  # noqa: E402


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_directory = tempfile.TemporaryDirectory()
        cls.iso_path = Path(cls.temp_directory.name) / "hvproxy.iso"
        cls.iso_path.write_bytes(b"test iso")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ConfiguratorHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        cls.temp_directory.cleanup()

    def request(self, path, method="GET", body=None, content_type="application/json"):
        data = None if body is None else (json.dumps(body).encode() if isinstance(body, dict) else body)
        request = urllib.request.Request(
            self.base_url + path,
            method=method,
            data=data,
            headers={"Content-Type": content_type} if data is not None else {},
        )
        # Capability discovery starts short-lived PowerShell processes on Windows.
        # Cold starts on developer machines can exceed three seconds even when the
        # endpoint is healthy, so keep the integration-test timeout realistic.
        return urllib.request.urlopen(request, timeout=15)

    def test_static_page_and_security_headers(self):
        with self.request("/") as response:
            body = response.read().decode()
            self.assertIn("Proxy Appliance Configurator", body)
            self.assertIn("What the downstream side actually means", body)
            self.assertIn("Router / direct", body)
            self.assertIn("Do not assign the masquerade address to the VM", body)
            self.assertIn('id="guide-branch-targets"', body)
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])

    def test_default_validate_and_export_flow(self):
        with self.request("/api/default") as response:
            profile = json.load(response)["profile"]
        with self.request("/api/validate", "POST", profile) as response:
            result = json.load(response)
            self.assertTrue(result["valid"])
            self.assertEqual(len(result["routes"]), 1)
        with self.request("/api/export", "POST", profile) as response:
            image = response.read()
            self.assertEqual(len(image), 1_474_560)
            self.assertEqual(len(response.headers["X-Config-SHA256"]), 64)

    def test_deployment_capabilities_and_workstation_plan(self):
        with self.request("/api/default") as response:
            profile = json.load(response)["profile"]
        with self.request("/api/deploy/capabilities") as response:
            capabilities = json.load(response)
            self.assertIn("workstation", capabilities)
            self.assertIn("hyperv", capabilities)
        deployment = {
            "target": "workstation",
            "name": "API Plan Test",
            "memoryMb": 1024,
            "externalNetwork": "nat",
            "isolatedNetworks": ["VMnet1"],
        }
        request = {"profile": profile, "deployment": deployment, "isoPath": str(self.iso_path)}
        with self.request("/api/deploy/plan", "POST", request) as response:
            result = json.load(response)
            self.assertEqual(result["target"], "workstation")
            self.assertEqual(len(result["actions"]), 5)

    def test_import_source_vfd(self):
        source = ROOT / "config.vfd"
        if not source.exists():
            self.skipTest("Source appliance config is not present")
        with self.request("/api/import", "POST", source.read_bytes(), "application/octet-stream") as response:
            result = json.load(response)
            self.assertEqual(result["profile"]["hostname"], "DR-VL10")
            self.assertTrue(any("credentials" in warning.lower() for warning in result["warnings"]))

    def test_invalid_profile_returns_400(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/api/validate", "POST", {"profileVersion": 1, "isolatedNetworks": []}).read()
        error = caught.exception
        self.assertEqual(error.code, 400)
        result = json.loads(error.read())
        error.close()
        self.assertFalse(result["valid"])
        self.assertTrue(result["errors"])


if __name__ == "__main__":
    unittest.main()
