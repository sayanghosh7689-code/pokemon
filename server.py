"""Standalone web server that contains and runs Monster Hunter in the browser."""

from __future__ import annotations

import argparse
import ast
import atexit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT_DIR = Path(__file__).resolve().parent
WEB_INDEX = ROOT_DIR / "web" / "index.html"
BRIDGE_SCRIPT = ROOT_DIR / "game_bridge.py"
DEFAULT_STAGE = "10 full project"


def _find_game_python() -> str:
    candidates = [
        ROOT_DIR / DEFAULT_STAGE / ".venv" / "Scripts" / "python.exe",
        ROOT_DIR / DEFAULT_STAGE / ".venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def list_stages() -> list[str]:
    stages = [
        p.name
        for p in ROOT_DIR.iterdir()
        if p.is_dir() and (p / "code" / "main.py").is_file()
    ]

    def _sort_key(name: str) -> tuple[int, str]:
        prefix = name.split(" ", 1)[0].split("_", 1)[0]
        try:
            return (-int(prefix), name)
        except ValueError:
            return (0, name)

    return sorted(stages, key=_sort_key)


def load_stage_metadata(stage_name: str) -> dict:
    stage_dir = ROOT_DIR / stage_name
    game_data_path = stage_dir / "code" / "game_data.py"
    monsters: dict = {}
    attacks: dict = {}
    trainers: dict = {}

    if game_data_path.is_file():
        tree = ast.parse(game_data_path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name == "MONSTER_DATA":
                    monsters = ast.literal_eval(node.value)
                elif name == "ATTACK_DATA":
                    attacks = ast.literal_eval(node.value)
                elif name == "TRAINER_DATA":
                    trainers = ast.literal_eval(node.value)

    maps_dir = stage_dir / "data" / "maps"
    maps = sorted(p.stem for p in maps_dir.glob("*.tmx")) if maps_dir.is_dir() else []
    return {
        "monsters": monsters,
        "attacks": attacks,
        "trainers": trainers,
        "maps": maps,
    }


class GameManager:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self.stage: str = DEFAULT_STAGE
        self.fps: int = 30

    def is_running(self) -> bool:
        with self.lock:
            return self.proc is not None and self.proc.poll() is None

    def status(self) -> dict:
        with self.lock:
            running = self.proc is not None and self.proc.poll() is None
            exit_code = None if self.proc is None else self.proc.poll()
            return {
                "running": running,
                "stage": self.stage,
                "fps": self.fps,
                "exit_code": exit_code,
            }

    def stop(self) -> None:
        with self.lock:
            proc = self.proc
            port = self.port
            self.proc = None
            self.port = None

        if proc is None:
            return

        if proc.poll() is None and port is not None:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/quit",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=1.0).read()
                proc.wait(timeout=2.0)
            except Exception:
                pass

        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def start(self, stage_name: str, fps: int, mute: bool) -> tuple[bool, str]:
        self.stop()
        stage_dir = ROOT_DIR / stage_name
        if not (stage_dir / "code" / "main.py").is_file():
            return False, f"Invalid stage: {stage_name}"

        port = _pick_free_port()
        cmd = [
            _find_game_python(),
            "-u",
            str(BRIDGE_SCRIPT),
            "--project-dir",
            str(stage_dir),
            "--port",
            str(port),
            "--fps",
            str(fps),
        ]
        if mute:
            cmd.append("--mute")

        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        for _ in range(40):
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                return False, f"Game exited early (code {proc.returncode}):\n{out}"
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if payload.get("frame_seq", 0) > 0:
                        break
            except Exception:
                time.sleep(0.2)

        with self.lock:
            self.proc = proc
            self.port = port
            self.stage = stage_name
            self.fps = fps
        return True, "Game started."


def make_handler(manager: GameManager):
    class ArcadeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: dict | list) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                body = WEB_INDEX.read_bytes()
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/stages":
                self._send_json(200, {"stages": list_stages(), "default": DEFAULT_STAGE})
                return

            if path == "/api/status":
                self._send_json(200, manager.status())
                return

            if path == "/api/monsterdex":
                qs = urllib.parse.parse_qs(parsed.query)
                stage = qs.get("stage", [DEFAULT_STAGE])[0]
                if stage not in list_stages():
                    self._send_json(404, {"error": "stage not found"})
                    return
                self._send_json(200, load_stage_metadata(stage))
                return

            if path.startswith("/api/icon/"):
                rel = urllib.parse.unquote(path[len("/api/icon/") :])
                parts = rel.split("/", 1)
                if len(parts) == 2 and parts[0] in list_stages():
                    icon_file = (ROOT_DIR / parts[0] / "graphics" / "icons" / parts[1]).resolve()
                    if icon_file.is_file() and str(icon_file).startswith(str(ROOT_DIR)):
                        data = icon_file.read_bytes()
                        self.close_connection = True
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(data)
                        return
                self._send_json(404, {"error": "icon not found"})
                return

            if path == "/snapshot":
                with manager.lock:
                    port = manager.port
                if port is None:
                    self._send_json(503, {"error": "game not running"})
                    return
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/snapshot", timeout=2) as upstream:
                        data = upstream.read()
                        self.close_connection = True
                        self.send_response(200)
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(data)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(data)
                except Exception:
                    self._send_json(503, {"error": "snapshot unavailable"})
                return

            if path == "/stream":
                with manager.lock:
                    port = manager.port
                if port is None:
                    self._send_json(503, {"error": "game not running"})
                    return
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/stream", timeout=5) as upstream:
                        self.close_connection = True
                        self.send_response(200)
                        self.send_header("Content-Type", upstream.headers.get("Content-Type", "multipart/x-mixed-replace; boundary=frame"))
                        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        while True:
                            chunk = upstream.read(8192)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            self.wfile.flush()
                except Exception:
                    return
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid json"})
                return

            if path == "/api/start":
                stage = payload.get("stage", DEFAULT_STAGE)
                fps = int(payload.get("fps", 30))
                mute = bool(payload.get("mute", False))
                ok, msg = manager.start(stage, fps, mute)
                self._send_json(200 if ok else 500, {"ok": ok, "message": msg, "status": manager.status()})
                return

            if path == "/api/stop":
                manager.stop()
                self._send_json(200, {"ok": True, "status": manager.status()})
                return

            if path == "/input":
                with manager.lock:
                    port = manager.port
                if port is None:
                    self._send_json(200, {"ok": False})
                    return
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/input",
                        data=raw,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    urllib.request.urlopen(req, timeout=0.3).read()
                except Exception:
                    pass
                self._send_json(200, {"ok": True})
                return

            self._send_json(404, {"error": "not found"})

    return ArcadeHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Monster Hunter Web Arcade")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()

    manager = GameManager()
    atexit.register(manager.stop)

    class ReusableServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = ReusableServer((args.host, args.port), make_handler(manager))
    print(f"Monster Hunter Web Arcade running at http://localhost:{args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        manager.stop()
        server.server_close()


if __name__ == "__main__":
    main()
