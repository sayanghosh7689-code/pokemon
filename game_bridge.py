"""Headless Pygame-CE bridge that streams frames over MJPEG and accepts HTTP input."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import runpy
import sys
import threading
import time


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Monster Hunter headlessly with MJPEG stream.")
    parser.add_argument("--project-dir", required=True, help="Path to the project stage directory.")
    parser.add_argument("--port", type=int, default=8502, help="HTTP port for MJPEG stream and input.")
    parser.add_argument("--fps", type=int, default=30, help="Target stream FPS.")
    parser.add_argument("--mute", action="store_true", help="Mute SDL audio output.")
    return parser.parse_args()


class _VirtualKeys:
    """Drop-in ScancodeWrapper-compatible mapping backed by virtual and real keys."""

    def __init__(self, active_set: set[int], real_keys) -> None:
        self._active = active_set
        self._real = real_keys

    def __getitem__(self, key_code: int) -> bool:
        if key_code in self._active:
            return True
        try:
            return bool(self._real[key_code])
        except Exception:
            return False


def main() -> None:
    args = parse_args()
    project_dir = Path(args.project_dir).resolve()
    code_dir = project_dir / "code"
    main_script = code_dir / "main.py"
    if not main_script.is_file():
        raise FileNotFoundError(f"Could not find game entrypoint: {main_script}")

    os.environ["SDL_VIDEODRIVER"] = "dummy"
    if args.mute or sys.platform != "win32":
        os.environ["SDL_AUDIODRIVER"] = "dummy"

    import pygame  # noqa: E402

    key_map: dict[str, int] = {
        "ArrowUp": pygame.K_UP,
        "KeyW": pygame.K_UP,
        "w": pygame.K_UP,
        "W": pygame.K_UP,
        "ArrowDown": pygame.K_DOWN,
        "KeyS": pygame.K_DOWN,
        "s": pygame.K_DOWN,
        "S": pygame.K_DOWN,
        "ArrowLeft": pygame.K_LEFT,
        "KeyA": pygame.K_LEFT,
        "a": pygame.K_LEFT,
        "A": pygame.K_LEFT,
        "ArrowRight": pygame.K_RIGHT,
        "KeyD": pygame.K_RIGHT,
        "d": pygame.K_RIGHT,
        "D": pygame.K_RIGHT,
        "Space": pygame.K_SPACE,
        " ": pygame.K_SPACE,
        "Enter": pygame.K_RETURN,
        "Escape": pygame.K_ESCAPE,
    }

    input_lock = threading.Lock()
    held_keys: set[int] = set()
    pending_just_pressed: set[int] = set()
    active_just_pressed: set[int] = set()
    tap_deadlines: dict[int, float] = {}
    quit_requested = False

    frame_cond = threading.Condition()
    latest_jpeg: bytes = b""
    frame_seq = 0
    frame_interval = 1.0 / max(1, min(args.fps, 60))
    last_encode_time = 0.0

    orig_event_get = pygame.event.get
    orig_get_pressed = pygame.key.get_pressed
    orig_get_just_pressed = getattr(pygame.key, "get_just_pressed", None)
    orig_display_update = pygame.display.update
    orig_display_flip = pygame.display.flip
    orig_set_mode = pygame.display.set_mode
    orig_clock_cls = pygame.time.Clock

    class _CappedClock:
        def __init__(self, *c_args, **c_kwargs) -> None:
            self._clock = orig_clock_cls(*c_args, **c_kwargs)

        def tick(self, framerate: float = 0) -> int:
            return self._clock.tick(framerate or args.fps)

        def __getattr__(self, name: str):
            return getattr(self._clock, name)

    def capture_frame() -> None:
        nonlocal latest_jpeg, frame_seq, last_encode_time
        now = time.monotonic()
        if now - last_encode_time < frame_interval:
            return
        surf = pygame.display.get_surface()
        if surf is None:
            return
        if surf.get_width() > 640:
            surf = pygame.transform.scale(surf, (640, 360))
        buf = io.BytesIO()
        pygame.image.save(surf, buf, "JPG")
        data = buf.getvalue()
        last_encode_time = now
        with frame_cond:
            latest_jpeg = data
            frame_seq += 1
            frame_cond.notify_all()

    def hooked_event_get(*ev_args, **ev_kwargs):
        events = orig_event_get(*ev_args, **ev_kwargs)
        now = time.monotonic()
        with input_lock:
            expired = [k for k, deadline in tap_deadlines.items() if now >= deadline]
            for k in expired:
                tap_deadlines.pop(k, None)
                held_keys.discard(k)
            active_just_pressed.clear()
            active_just_pressed.update(pending_just_pressed)
            pending_just_pressed.clear()
            should_quit = quit_requested
        if should_quit:
            events = list(events) + [pygame.event.Event(pygame.QUIT)]
        return events

    def hooked_get_pressed():
        real = orig_get_pressed()
        with input_lock:
            snapshot = set(held_keys)
        return _VirtualKeys(snapshot, real)

    def hooked_get_just_pressed():
        real = orig_get_just_pressed() if orig_get_just_pressed else orig_get_pressed()
        with input_lock:
            snapshot = set(active_just_pressed)
        return _VirtualKeys(snapshot, real)

    def hooked_display_update(*up_args, **up_kwargs):
        orig_display_update(*up_args, **up_kwargs)
        capture_frame()

    def hooked_display_flip():
        orig_display_flip()
        capture_frame()

    def hooked_set_mode(*sm_args, **sm_kwargs):
        surf = orig_set_mode(*sm_args, **sm_kwargs)
        capture_frame()
        return surf

    pygame.event.get = hooked_event_get
    pygame.key.get_pressed = hooked_get_pressed
    if orig_get_just_pressed is not None:
        pygame.key.get_just_pressed = hooked_get_just_pressed
    pygame.display.set_mode = hooked_set_mode
    pygame.display.update = hooked_display_update
    pygame.display.flip = hooked_display_flip
    pygame.time.Clock = _CappedClock

    class BridgeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *msg_args) -> None:  # noqa: A002
            return

        def _send_cors_headers(self) -> None:
            self.close_connection = True
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Connection", "close")

        def _send_json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/health":
                with frame_cond:
                    seq = frame_seq
                self._send_json(
                    200,
                    {"status": "running", "frame_seq": seq, "project": project_dir.name, "fps": args.fps},
                )
                return

            if path == "/snapshot":
                with frame_cond:
                    data = latest_jpeg
                if not data:
                    self._send_json(503, {"status": "starting"})
                    return
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/stream":
                self.send_response(200)
                self._send_cors_headers()
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()

                last_sent_seq = -1
                try:
                    while True:
                        with frame_cond:
                            if frame_seq == last_sent_seq or not latest_jpeg:
                                frame_cond.wait(timeout=0.5)
                            data = latest_jpeg
                            seq = frame_seq
                        if not data or seq == last_sent_seq:
                            continue
                        last_sent_seq = seq
                        header = (
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            + f"Content-Length: {len(data)}\r\n\r\n".encode("ascii")
                        )
                        self.wfile.write(header)
                        self.wfile.write(data)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                    return

            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal quit_requested
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid json"})
                return

            if path == "/quit":
                with input_lock:
                    quit_requested = True
                self._send_json(200, {"ok": True})
                return

            if path == "/input":
                action = payload.get("type")
                code = payload.get("code", "")
                key_code = key_map.get(code)
                with input_lock:
                    if action == "release_all":
                        held_keys.clear()
                        tap_deadlines.clear()
                    elif key_code is not None:
                        if action == "keydown":
                            if key_code not in held_keys:
                                pending_just_pressed.add(key_code)
                            held_keys.add(key_code)
                        elif action == "keyup":
                            held_keys.discard(key_code)
                            tap_deadlines.pop(key_code, None)
                        elif action == "tap":
                            pending_just_pressed.add(key_code)
                            held_keys.add(key_code)
                            tap_deadlines[key_code] = time.monotonic() + 0.2
                self._send_json(200, {"ok": True})
                return

            self._send_json(404, {"error": "not found"})

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = ReusableThreadingHTTPServer(("127.0.0.1", args.port), BridgeHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    print(f"Bridge listening on http://127.0.0.1:{args.port} for {project_dir.name}", flush=True)

    main_src = main_script.read_text(encoding="utf-8", errors="ignore")
    run_cwd = code_dir if ("'..'" in main_src or '".."' in main_src) else project_dir
    os.chdir(run_cwd)
    sys.path.insert(0, str(code_dir))
    try:
        runpy.run_path(str(main_script), run_name="__main__")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
