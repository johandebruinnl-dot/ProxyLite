"""Dependency-free localhost web server for the Proxy Appliance Configurator."""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from configurator.proxy_config import (  # type: ignore
        ConfigError,
        DEFAULT_PROFILE,
        FLOPPY_SIZE,
        build_config_image,
        build_config_xml,
        import_config_image,
        route_plan,
        validate_profile,
    )
    from configurator.deployment import (  # type: ignore
        DeploymentError,
        create_bundle,
        deployment_plan,
        detect_capabilities,
        run_deployment,
    )
else:
    from .proxy_config import (
        ConfigError,
        DEFAULT_PROFILE,
        FLOPPY_SIZE,
        build_config_image,
        build_config_xml,
        import_config_image,
        route_plan,
        validate_profile,
    )
    from .deployment import DeploymentError, create_bundle, deployment_plan, detect_capabilities, run_deployment


_SOURCE_STATIC_DIR = Path(__file__).resolve().parent / "static"
_BUNDLED_STATIC_DIR = Path(getattr(sys, "_MEIPASS", "")) / "configurator" / "static"
STATIC_DIR = _BUNDLED_STATIC_DIR if getattr(sys, "frozen", False) and _BUNDLED_STATIC_DIR.is_dir() else _SOURCE_STATIC_DIR
MAX_REQUEST = 2 * 1024 * 1024
STATIC_FILES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/styles.css": "styles.css",
}


class ConfiguratorHandler(BaseHTTPRequestHandler):
    server_version = "ProxyConfigurator/1.0"

    def log_message(self, format: str, *args: object) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}")

    def _send(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'")
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, value: object) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ConfigError(["Invalid Content-Length header."]) from exc
        if length <= 0:
            raise ConfigError(["Request body is empty."])
        if length > MAX_REQUEST:
            raise ConfigError(["Request body exceeds the 2 MB limit."])
        return self.rfile.read(length)

    def _profile(self) -> dict:
        try:
            value = json.loads(self._body())
        except json.JSONDecodeError as exc:
            raise ConfigError([f"Invalid JSON: {exc.msg}."]) from exc
        if not isinstance(value, dict):
            raise ConfigError(["Profile must be a JSON object."])
        return value

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/default":
            self._json(HTTPStatus.OK, {"profile": DEFAULT_PROFILE, "floppySize": FLOPPY_SIZE})
            return
        if path == "/api/deploy/capabilities":
            self._json(HTTPStatus.OK, detect_capabilities())
            return
        filename = STATIC_FILES.get(path)
        if not filename:
            self._json(HTTPStatus.NOT_FOUND, {"errors": ["Not found."]})
            return
        body = (STATIC_DIR / filename).read_bytes()
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        self._send(HTTPStatus.OK, body, content_type)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        try:
            if path == "/api/validate":
                profile = self._profile()
                result = validate_profile(profile)
                xml = build_config_xml(result["profile"])
                self._json(HTTPStatus.OK, {
                    "valid": True,
                    "profile": result["profile"],
                    "warnings": result["warnings"],
                    "routes": route_plan(result["profile"]),
                    "xml": xml.decode("utf-8"),
                })
                return
            if path == "/api/export":
                image = build_config_image(self._profile())
                self._send(HTTPStatus.OK, image, "application/octet-stream", {
                    "Content-Disposition": 'attachment; filename="config.vfd"',
                    "X-Config-SHA256": hashlib.sha256(image).hexdigest(),
                })
                return
            if path == "/api/import":
                profile = import_config_image(self._body())
                result = validate_profile(profile)
                self._json(HTTPStatus.OK, {
                    "profile": result["profile"],
                    "warnings": [
                        "Credentials and SSH host keys are intentionally not imported. Generated configurations lock local accounts by default.",
                        *result["warnings"],
                    ],
                })
                return
            if path in {"/api/deploy/plan", "/api/deploy/bundle", "/api/deploy/run"}:
                request = self._profile()
                profile = request.get("profile")
                deployment = request.get("deployment")
                iso_path = request.get("isoPath")
                if not isinstance(profile, dict) or not isinstance(deployment, dict):
                    raise ConfigError(["Deployment request must contain profile and deployment objects."])
                if path == "/api/deploy/plan":
                    self._json(HTTPStatus.OK, deployment_plan(profile, deployment, iso_path))
                    return
                if path == "/api/deploy/bundle":
                    archive, filename = create_bundle(profile, deployment, iso_path)
                    self._send(HTTPStatus.OK, archive, "application/zip", {
                        "Content-Disposition": f'attachment; filename="{filename}"',
                        "X-Bundle-SHA256": hashlib.sha256(archive).hexdigest(),
                    })
                    return
                self._json(HTTPStatus.OK, run_deployment(profile, deployment, iso_path))
                return
            self._json(HTTPStatus.NOT_FOUND, {"errors": ["Not found."]})
        except ConfigError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"valid": False, "errors": exc.errors})
        except DeploymentError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"valid": False, "errors": exc.errors, "details": exc.details})
        except Exception as exc:  # keep malformed requests from terminating the local UI
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"valid": False, "errors": [f"Unexpected server error: {exc}."]})


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Proxy Appliance Configurator on localhost.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="TCP port (default: 8787)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the web browser automatically")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), ConfiguratorHandler)
    url = f"http://{args.host}:{server.server_port}/"
    print(f"Proxy Appliance Configurator is running at {url}")
    print("Press Ctrl+C to stop it. Profiles stay in your browser unless you export them.")
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping configurator.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
