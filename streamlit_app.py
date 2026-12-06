"""Streamlit arcade wrapper and companion console for the Monster Hunter game."""

from __future__ import annotations

import ast
import atexit
import base64
from collections import deque
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pandas as pd
import streamlit as st

ROOT_DIR = Path(__file__).resolve().parent
BRIDGE_SCRIPT = ROOT_DIR / "game_bridge.py"
DEFAULT_STAGE = "10 full project"

_VIEWPORT_HTML = """
<div class="cabinet">
  <div class="toolbar">
    <div class="status-group">
      <span id="focus-pill" class="pill">Click screen to play with keyboard</span>
      <span id="stream-meta" class="meta"></span>
    </div>
    <label class="lock-toggle">
      <input id="global-lock" type="checkbox" checked />
      <span>Capture keyboard anywhere on page</span>
    </label>
  </div>

  <div id="screen-frame" class="screen-frame" tabindex="0">
    <img id="game-stream" alt="Monster Hunter live game stream" />
    <div id="overlay-msg" class="overlay-msg hidden">
      <span>Connecting to game stream...</span>
      <button id="retry-btn" type="button">Reconnect</button>
    </div>
  </div>

  <div class="controls-bar">
    <div class="dpad">
      <div class="dpad-spacer"></div>
      <button class="ctrl-btn" data-code="ArrowUp" type="button" title="Move Up (Up / W)">&#9650;</button>
      <div class="dpad-spacer"></div>
      <button class="ctrl-btn" data-code="ArrowLeft" type="button" title="Move Left (Left / A)">&#9664;</button>
      <button class="ctrl-btn" data-code="ArrowDown" type="button" title="Move Down (Down / S)">&#9660;</button>
      <button class="ctrl-btn" data-code="ArrowRight" type="button" title="Move Right (Right / D)">&#9654;</button>
    </div>

    <div class="action-buttons">
      <button class="ctrl-btn action primary" data-tap="Space" type="button">Space · Interact / Select</button>
      <button class="ctrl-btn action" data-tap="Enter" type="button">Enter · Monsterdex</button>
      <button class="ctrl-btn action" data-tap="Escape" type="button">Esc · Back</button>
    </div>
  </div>
</div>
"""

_VIEWPORT_CSS = """
:host {
  display: block;
  font-family: var(--st-font, system-ui, sans-serif);
  color: var(--st-text-color, #f1f5f9);
}

.cabinet {
  background: var(--st-secondary-background-color, #1e293b);
  border: 1px solid var(--st-border-color, #334155);
  border-radius: var(--st-base-radius, 8px);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}

.status-group {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  background: color-mix(in srgb, var(--st-border-color, #334155) 45%, transparent);
  border: 1px solid var(--st-border-color, #334155);
}

.pill.active {
  background: color-mix(in srgb, var(--st-primary-color, #3b82f6) 22%, transparent);
  border-color: var(--st-primary-color, #3b82f6);
}

.meta {
  opacity: 0.78;
  font-size: 12px;
}

.lock-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  user-select: none;
  font-size: 12px;
}

.screen-frame {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: #000000;
  border-radius: calc(var(--st-base-radius, 8px) - 2px);
  border: 2px solid var(--st-border-color, #334155);
  overflow: hidden;
  outline: none;
  display: flex;
  align-items: center;
  justify-content: center;
}

.screen-frame:focus {
  border-color: var(--st-primary-color, #3b82f6);
}

#game-stream {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
  image-rendering: pixelated;
  user-select: none;
  -webkit-user-drag: none;
}

.overlay-msg {
  position: absolute;
  inset: 0;
  background: rgba(15, 23, 42, 0.78);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  font-size: 14px;
}

.overlay-msg.hidden {
  display: none;
}

.controls-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.dpad {
  display: grid;
  grid-template-columns: repeat(3, 38px);
  grid-template-rows: repeat(2, 34px);
  gap: 4px;
}

.action-buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.ctrl-btn {
  background: var(--st-background-color, #0f172a);
  color: var(--st-text-color, #f1f5f9);
  border: 1px solid var(--st-border-color, #334155);
  border-radius: 6px;
  cursor: pointer;
  font-size: 13px;
  font-weight: 500;
  padding: 6px 12px;
  user-select: none;
  touch-action: none;
}

.ctrl-btn:hover {
  border-color: var(--st-primary-color, #3b82f6);
}

.ctrl-btn:active,
.ctrl-btn.pressed {
  background: var(--st-primary-color, #3b82f6);
  color: #ffffff;
  border-color: var(--st-primary-color, #3b82f6);
}

.ctrl-btn.action.primary {
  border-color: color-mix(in srgb, var(--st-primary-color, #3b82f6) 65%, var(--st-border-color, #334155));
}

#retry-btn {
  background: var(--st-primary-color, #3b82f6);
  color: #ffffff;
  border: none;
  border-radius: 6px;
  padding: 6px 14px;
  cursor: pointer;
  font-weight: 500;
}
"""

_VIEWPORT_JS = """
const instances = new WeakMap();

const CAPTURED_CODES = new Set([
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "KeyW",
  "KeyA",
  "KeyS",
  "KeyD",
  "Space",
  "Enter",
  "Escape",
]);

export default function (component) {
  const { data, parentElement, setTriggerValue } = component;
  const screen = parentElement.querySelector("#screen-frame");
  const img = parentElement.querySelector("#game-stream");
  const focusPill = parentElement.querySelector("#focus-pill");
  const streamMeta = parentElement.querySelector("#stream-meta");
  const globalLock = parentElement.querySelector("#global-lock");
  const overlay = parentElement.querySelector("#overlay-msg");
  const retryBtn = parentElement.querySelector("#retry-btn");

  if (!screen || !img) return;

  let state = instances.get(parentElement);
  if (!state) {
    state = {
      baseUrl: "",
      streamKey: "",
      relay: false,
      focused: false,
      setTriggerValue,
      cleanupListeners: null,
    };
    instances.set(parentElement, state);
  }

  state.setTriggerValue = setTriggerValue;
  state.relay = Boolean(data?.relay);

  const port = data?.port;
  const sessionToken = data?.session_token ?? "";
  const fps = data?.fps ?? 30;
  const stage = data?.stage ?? "";
  const nextBaseUrl = port ? `http://127.0.0.1:${port}` : "";
  const nextStreamKey = `${nextBaseUrl}:${sessionToken}:${state.relay}`;

  if (streamMeta) {
    const transport = state.relay ? "cloud relay" : `${fps} FPS`;
    streamMeta.textContent = `${stage} · ${transport}`;
  }

  const sendInput = (payload) => {
    if (state.relay) {
      if (state.setTriggerValue) {
        state.setTriggerValue("input_event", { ...payload, ts: Date.now() });
      }
      return;
    }
    if (!state.baseUrl) return;
    fetch(`${state.baseUrl}/input`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(() => {});
  };

  const updateFocusPill = () => {
    if (!focusPill) return;
    const active = state.focused || Boolean(globalLock && globalLock.checked);
    focusPill.classList.toggle("active", active);
    focusPill.textContent = active
      ? "Keyboard controls active (Arrows / WASD, Space, Enter, Esc)"
      : "Click screen or check box to capture keyboard";
  };

  if (state.relay) {
    state.baseUrl = nextBaseUrl;
    state.streamKey = nextStreamKey;
    if (data?.frame_b64) {
      if (overlay) overlay.classList.add("hidden");
      img.src = `data:image/jpeg;base64,${data.frame_b64}`;
    }
  } else if (state.baseUrl !== nextBaseUrl || state.streamKey !== nextStreamKey) {
    state.baseUrl = nextBaseUrl;
    state.streamKey = nextStreamKey;
    if (nextBaseUrl) {
      if (overlay) overlay.classList.add("hidden");
      img.src = `${nextBaseUrl}/stream?t=${encodeURIComponent(sessionToken)}`;
    }
  }

  if (!state.cleanupListeners) {
    const onFocus = () => {
      state.focused = true;
      updateFocusPill();
    };

    const onBlur = () => {
      state.focused = false;
      updateFocusPill();
      sendInput({ type: "release_all" });
    };

    const onScreenClick = () => {
      screen.focus();
    };

    const shouldCaptureKey = (e) => {
      const target = e.target;
      const tag = target && target.tagName ? target.tagName.toUpperCase() : "";
      if (tag === "INPUT" && target.type !== "checkbox") return false;
      if (tag === "TEXTAREA" || tag === "SELECT") return false;
      return state.focused || Boolean(globalLock && globalLock.checked);
    };

    const onKeyDown = (e) => {
      if (!CAPTURED_CODES.has(e.code)) return;
      if (!shouldCaptureKey(e)) return;
      e.preventDefault();
      if (e.repeat) return;
      sendInput({ type: "keydown", code: e.code });
    };

    const onKeyUp = (e) => {
      if (!CAPTURED_CODES.has(e.code)) return;
      if (!shouldCaptureKey(e)) return;
      e.preventDefault();
      sendInput({ type: "keyup", code: e.code });
    };

    const onWindowBlur = () => {
      sendInput({ type: "release_all" });
    };

    const onImgError = () => {
      if (!state.relay && overlay) overlay.classList.remove("hidden");
    };

    const onImgLoad = () => {
      if (overlay) overlay.classList.add("hidden");
    };

    const onRetry = () => {
      if (state.relay || !state.baseUrl) return;
      if (overlay) overlay.classList.add("hidden");
      img.src = `${state.baseUrl}/stream?t=${Date.now()}`;
    };

    const onLockChange = () => {
      updateFocusPill();
    };

    screen.addEventListener("focus", onFocus);
    screen.addEventListener("blur", onBlur);
    screen.addEventListener("click", onScreenClick);
    window.addEventListener("keydown", onKeyDown, { passive: false });
    window.addEventListener("keyup", onKeyUp, { passive: false });
    window.addEventListener("blur", onWindowBlur);
    img.addEventListener("error", onImgError);
    img.addEventListener("load", onImgLoad);
    if (retryBtn) retryBtn.addEventListener("click", onRetry);
    if (globalLock) globalLock.addEventListener("change", onLockChange);

    const btnCleanups = [];
    parentElement.querySelectorAll(".ctrl-btn").forEach((btn) => {
      const holdCode = btn.getAttribute("data-code");
      const tapCode = btn.getAttribute("data-tap");

      if (holdCode) {
        const down = (ev) => {
          ev.preventDefault();
          btn.classList.add("pressed");
          if (state.relay) {
            sendInput({ type: "tap", code: holdCode });
          } else {
            sendInput({ type: "keydown", code: holdCode });
          }
        };
        const up = () => {
          btn.classList.remove("pressed");
          if (!state.relay) {
            sendInput({ type: "keyup", code: holdCode });
          }
        };
        btn.addEventListener("pointerdown", down);
        btn.addEventListener("pointerup", up);
        btn.addEventListener("pointerleave", up);
        btn.addEventListener("pointercancel", up);
        btnCleanups.push(() => {
          btn.removeEventListener("pointerdown", down);
          btn.removeEventListener("pointerup", up);
          btn.removeEventListener("pointerleave", up);
          btn.removeEventListener("pointercancel", up);
        });
      } else if (tapCode) {
        const tap = (ev) => {
          ev.preventDefault();
          sendInput({ type: "tap", code: tapCode });
        };
        btn.addEventListener("click", tap);
        btnCleanups.push(() => btn.removeEventListener("click", tap));
      }
    });

    state.cleanupListeners = () => {
      sendInput({ type: "release_all" });
      screen.removeEventListener("focus", onFocus);
      screen.removeEventListener("blur", onBlur);
      screen.removeEventListener("click", onScreenClick);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onWindowBlur);
      img.removeEventListener("error", onImgError);
      img.removeEventListener("load", onImgLoad);
      if (retryBtn) retryBtn.removeEventListener("click", onRetry);
      if (globalLock) globalLock.removeEventListener("change", onLockChange);
      btnCleanups.forEach((fn) => fn());
    };
  }

  updateFocusPill();

  return () => {
    if (state.cleanupListeners) {
      state.cleanupListeners();
      state.cleanupListeners = null;
    }
    instances.delete(parentElement);
  };
}
"""

_GAME_VIEWPORT = st.components.v2.component(
    "monster_hunter_viewport",
    html=_VIEWPORT_HTML,
    css=_VIEWPORT_CSS,
    js=_VIEWPORT_JS,
)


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


def _is_local_host() -> bool:
    host = (st.context.headers.get("Host") or "").lower()
    return host.startswith("localhost") or host.startswith("127.0.0.1")


@dataclass
class GameProcessManager:
    """Manages a single background game process (embedded bridge or desktop window)."""

    proc: subprocess.Popen | None = None
    mode: str = "embedded_local"
    stage: str = DEFAULT_STAGE
    port: int | None = None
    fps: int = 30
    session_token: str = ""
    last_frame_b64: str = ""
    log_lines: deque[str] = field(default_factory=lambda: deque(maxlen=200))
    lock: threading.Lock = field(default_factory=threading.Lock)

    def is_running(self) -> bool:
        with self.lock:
            return self.proc is not None and self.proc.poll() is None

    def _spawn_log_reader(self, proc: subprocess.Popen) -> None:
        def _reader() -> None:
            if proc.stdout is None:
                return
            try:
                for line in proc.stdout:
                    cleaned = line.rstrip("\r\n")
                    if cleaned:
                        with self.lock:
                            self.log_lines.append(cleaned)
            except Exception:
                pass

        thread = threading.Thread(target=_reader, daemon=True)
        thread.start()

    def stop(self) -> None:
        with self.lock:
            proc = self.proc
            port = self.port
            mode = self.mode
            self.proc = None
            self.port = None
            self.last_frame_b64 = ""

        if proc is None:
            return

        if proc.poll() is None and mode in {"embedded_local", "embedded_relay"} and port is not None:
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

    def start(self, stage_name: str, mode_label: str, fps: int, mute: bool) -> tuple[bool, str]:
        self.stop()
        stage_dir = ROOT_DIR / stage_name
        python_exe = _find_game_python()

        with self.lock:
            self.log_lines.clear()
            self.last_frame_b64 = ""

        if mode_label in {"Embedded (local stream)", "Embedded (cloud relay)"}:
            mode_key = "embedded_relay" if mode_label == "Embedded (cloud relay)" else "embedded_local"
            port = _pick_free_port()
            cmd = [
                python_exe,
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
            self._spawn_log_reader(proc)

            ready = False
            for _ in range(40):
                if proc.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.5) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                        if payload.get("frame_seq", 0) > 0:
                            ready = True
                            break
                except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
                    time.sleep(0.2)

            if proc.poll() is not None:
                logs = self.get_logs()
                return False, f"Game exited early (code {proc.returncode}).\n{logs}"

            with self.lock:
                self.proc = proc
                self.mode = mode_key
                self.stage = stage_name
                self.port = port
                self.fps = fps
                self.session_token = str(time.time_ns())

            if not ready:
                return True, "Started game bridge (stream warming up)."
            return True, f"Game running in browser ({mode_label})."

        # Desktop window mode
        env = dict(os.environ)
        if mute:
            env["SDL_AUDIODRIVER"] = "dummy"

        proc = subprocess.Popen(
            [python_exe, "-u", "main.py"],
            cwd=str(stage_dir / "code"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        self._spawn_log_reader(proc)
        time.sleep(0.6)
        if proc.poll() is not None:
            logs = self.get_logs()
            return False, f"Desktop window exited early (code {proc.returncode}).\n{logs}"

        with self.lock:
            self.proc = proc
            self.mode = "desktop"
            self.stage = stage_name
            self.port = None
            self.fps = fps
            self.session_token = str(time.time_ns())
        return True, f"Desktop window launched (PID {proc.pid})."

    def get_snapshot_b64(self) -> str:
        with self.lock:
            port = self.port
            fallback = self.last_frame_b64
        if port is None:
            return fallback
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/snapshot", timeout=0.4) as resp:
                encoded = base64.b64encode(resp.read()).decode("ascii")
            with self.lock:
                self.last_frame_b64 = encoded
            return encoded
        except Exception:
            return fallback

    def send_input(self, payload: dict) -> None:
        with self.lock:
            port = self.port
        if port is None:
            return
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/input",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=0.3).read()
        except Exception:
            pass

    def get_logs(self) -> str:
        with self.lock:
            return "\n".join(self.log_lines)

    def get_exit_code(self) -> int | None:
        with self.lock:
            return None if self.proc is None else self.proc.poll()


@st.cache_resource
def get_game_manager() -> GameProcessManager:
    mgr = GameProcessManager()
    atexit.register(mgr.stop)
    return mgr


@st.cache_data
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


@st.cache_data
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
    audio_dir = stage_dir / "audio"
    maps = sorted(p.stem for p in maps_dir.glob("*.tmx")) if maps_dir.is_dir() else []
    audio_files = sorted(p.name for p in audio_dir.iterdir() if p.is_file()) if audio_dir.is_dir() else []

    return {
        "monsters": monsters,
        "attacks": attacks,
        "trainers": trainers,
        "maps": maps,
        "audio": audio_files,
    }


def render_monsterdex(stage_name: str, metadata: dict) -> None:
    monsters = metadata["monsters"]
    attacks = metadata["attacks"]
    if not monsters:
        st.caption("This stage does not define `MONSTER_DATA` yet.")
        return

    elements = sorted({m["stats"]["element"] for m in monsters.values()})
    selected_elements = st.pills(
        "Filter by element",
        elements,
        selection_mode="multi",
        default=elements,
    )

    rows = []
    for name, info in monsters.items():
        stats = info["stats"]
        if selected_elements and stats["element"] not in selected_elements:
            continue
        evolve = info.get("evolve")
        evolve_label = f"{evolve[0]} (Lv {evolve[1]})" if evolve else "Final form"
        rows.append(
            {
                "Monster": name,
                "Element": stats["element"],
                "Health": stats["max_health"],
                "Energy": stats["max_energy"],
                "Attack": stats["attack"],
                "Defense": stats["defense"],
                "Recovery": stats["recovery"],
                "Speed": stats["speed"],
                "Evolution": evolve_label,
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        st.caption("No monsters match the selected element filter.")
        return

    selection = st.dataframe(
        df,
        column_config={
            "Monster": st.column_config.TextColumn("Monster", pinned=True),
            "Element": st.column_config.TextColumn("Element"),
            "Health": st.column_config.ProgressColumn("HP", min_value=0, max_value=35, format="%d"),
            "Energy": st.column_config.ProgressColumn("Energy", min_value=0, max_value=30, format="%d"),
            "Attack": st.column_config.ProgressColumn("Attack", min_value=0, max_value=8, format="%.1f"),
            "Defense": st.column_config.ProgressColumn("Defense", min_value=0, max_value=20, format="%d"),
            "Recovery": st.column_config.NumberColumn("Recovery", format="%.2f"),
            "Speed": st.column_config.NumberColumn("Speed", format="%.2f"),
            "Evolution": st.column_config.TextColumn("Evolution"),
        },
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
    )

    selected_rows = selection.selection.rows if selection and selection.selection else []
    selected_name = df.iloc[selected_rows[0]]["Monster"] if selected_rows else df.iloc[0]["Monster"]
    selected_info = monsters[selected_name]
    icon_path = ROOT_DIR / stage_name / "graphics" / "icons" / f"{selected_name}.png"

    with st.container(border=True):
        left, right = st.columns([1, 3], vertical_alignment="center")
        with left:
            if icon_path.is_file():
                st.image(str(icon_path), width=96)
            st.subheader(selected_name)
            st.badge(selected_info["stats"]["element"].capitalize(), color="blue")
        with right:
            abilities = selected_info.get("abilities", {})
            ability_rows = []
            for unlock_lv, atk_name in sorted(abilities.items()):
                atk = attacks.get(atk_name, {})
                ability_rows.append(
                    {
                        "Unlock level": unlock_lv,
                        "Ability": atk_name,
                        "Element": atk.get("element", "normal"),
                        "Target": atk.get("target", "opponent"),
                        "Power / Effect": atk.get("amount", 0),
                        "Energy cost": atk.get("cost", 0),
                    }
                )
            st.dataframe(pd.DataFrame(ability_rows), hide_index=True)


def render_overview(metadata: dict) -> None:
    cols = st.columns(4)
    with cols[0].container(border=True):
        st.metric("Monsters", len(metadata["monsters"]))
    with cols[1].container(border=True):
        st.metric("Attacks", len(metadata["attacks"]))
    with cols[2].container(border=True):
        st.metric("NPCs & trainers", len(metadata["trainers"]))
    with cols[3].container(border=True):
        st.metric("Maps", len(metadata["maps"]))

    map_col, trainer_col = st.columns([1, 2])
    with map_col.container(border=True, height="stretch"):
        st.subheader("TMX maps")
        if metadata["maps"]:
            st.dataframe(pd.DataFrame({"Map": metadata["maps"]}), hide_index=True)
        else:
            st.caption("No maps in this stage.")

    with trainer_col.container(border=True, height="stretch"):
        st.subheader("Trainers & NPCs")
        trainer_rows = []
        for tid, tinfo in metadata["trainers"].items():
            party = tinfo.get("monsters", {})
            party_str = ", ".join(f"{name} (Lv {lv})" for _, (name, lv) in sorted(party.items()))
            trainer_rows.append(
                {
                    "ID": tid,
                    "Biome": tinfo.get("biome") or "indoor",
                    "Party": party_str or "Healer / NPC",
                }
            )
        if trainer_rows:
            st.dataframe(pd.DataFrame(trainer_rows), hide_index=True)
        else:
            st.caption("No trainer data in this stage.")


@st.fragment(run_every=0.5)
def render_cloud_relay_viewport(manager: GameProcessManager) -> None:
    def _on_relay_input() -> None:
        state_val = st.session_state.get("monster-hunter-relay-viewport")
        evt = None
        if isinstance(state_val, dict):
            evt = state_val.get("input_event")
        elif state_val is not None:
            evt = getattr(state_val, "input_event", None)
        if isinstance(evt, dict):
            manager.send_input(evt)

    frame_b64 = manager.get_snapshot_b64()
    _GAME_VIEWPORT(
        key="monster-hunter-relay-viewport",
        data={
            "relay": True,
            "frame_b64": frame_b64,
            "port": manager.port,
            "stage": manager.stage,
            "fps": manager.fps,
            "session_token": manager.session_token,
        },
        on_input_event_change=_on_relay_input,
    )


@st.fragment(run_every="2s")
def live_process_monitor(manager: GameProcessManager) -> None:
    running = manager.is_running()
    exit_code = manager.get_exit_code()
    if not running and exit_code is not None:
        st.warning(f"Game process stopped (exit code {exit_code}).", icon=":material/info:")

    exp = st.expander("Console output", on_change="rerun")
    if exp.open:
        with exp:
            logs = manager.get_logs()
            st.code(logs or "No console output yet.", language="text")


def main() -> None:
    st.set_page_config(
        page_title="Monster Hunter Arcade",
        page_icon=":material/sports_esports:",
        layout="wide",
    )

    manager = get_game_manager()
    stages = list_stages()
    if not stages:
        st.error("No runnable project stages containing `code/main.py` were found.", icon=":material/error:")
        return

    default_idx = stages.index(DEFAULT_STAGE) if DEFAULT_STAGE in stages else 0
    is_local = _is_local_host()
    mode_options = ["Embedded (local stream)", "Embedded (cloud relay)", "Desktop window"]
    default_mode = "Embedded (local stream)" if is_local else "Embedded (cloud relay)"

    with st.sidebar:
        st.header("Arcade settings")
        selected_stage = st.selectbox("Project stage", stages, index=default_idx)
        run_mode = (
            st.selectbox(
                "Display mode",
                mode_options,
                index=mode_options.index(default_mode),
                help="Use 'Embedded (cloud relay)' when hosted on share.streamlit.io (single port).",
            )
            or default_mode
        )
        mute_audio = st.toggle("Mute audio", value=not is_local)
        fps = 30
        if run_mode != "Desktop window":
            default_fps = 30 if run_mode == "Embedded (local stream)" else 15
            fps = st.slider("Stream FPS", min_value=10, max_value=60, value=default_fps, step=5)

        st.space("small")
        st.caption("Controls")
        st.markdown(
            """
            - **Arrow keys / WASD**: Move & navigate menus
            - **Space**: Interact, talk, confirm attack
            - **Enter**: Toggle Monster Index
            - **Esc**: Go back in battle menus
            """
        )

    is_running = manager.is_running()

    with st.container(horizontal=True, vertical_alignment="center"):
        st.title("Monster Hunter")
        if is_running:
            st.badge(f"Running · {manager.stage}", icon=":material/play_circle:", color="green")
        else:
            st.badge("Stopped", icon=":material/pause_circle:", color="gray")

    st.caption(f"Selected stage: `{selected_stage}` · Display mode: `{run_mode}`")

    with st.container(horizontal=True):
        start_label = "Restart game" if is_running else "Start game"
        if st.button(start_label, type="primary", icon=":material/play_arrow:"):
            with st.spinner("Starting Monster Hunter..."):
                ok, msg = manager.start(selected_stage, run_mode, fps, mute_audio)
            if ok:
                st.toast(msg, icon=":material/check_circle:")
                st.rerun()
            else:
                st.error(msg, icon=":material/error:")

        if st.button("Stop game", icon=":material/stop:", disabled=not is_running):
            manager.stop()
            st.toast("Game stopped.", icon=":material/stop_circle:")
            st.rerun()

    play_tab, dex_tab, overview_tab = st.tabs(
        ["Play", "Monsterdex", "Project overview"],
        on_change="rerun",
    )

    if play_tab.open:
        with play_tab:
            if manager.is_running():
                if manager.mode == "embedded_local" and manager.port is not None:
                    _GAME_VIEWPORT(
                        key="monster-hunter-viewport",
                        data={
                            "relay": False,
                            "port": manager.port,
                            "stage": manager.stage,
                            "fps": manager.fps,
                            "session_token": manager.session_token,
                        },
                    )
                elif manager.mode == "embedded_relay" and manager.port is not None:
                    render_cloud_relay_viewport(manager)
                else:
                    with st.container(border=True):
                        st.subheader("Desktop window active")
                        st.write(f"Running `{manager.stage}` in a native Pygame-CE window.")
                        st.caption("Close the game window or click Stop game above when finished.")

                live_process_monitor(manager)
            else:
                with st.container(border=True):
                    preview_col, info_col = st.columns([1, 2], vertical_alignment="center")
                    preview_img = ROOT_DIR / selected_stage / "graphics" / "backgrounds" / "forest.png"
                    if preview_img.is_file():
                        preview_col.image(str(preview_img))
                    with info_col:
                        st.subheader("Ready to play")
                        st.write(
                            "Click **Start game** to play directly inside this browser cabinet. "
                            "Use **Embedded (local stream)** for 30–60 FPS locally, or **Embedded (cloud relay)** "
                            "when deploying to `share.streamlit.io`."
                        )
                        if st.button(
                            "Launch now",
                            type="primary",
                            icon=":material/sports_esports:",
                            key="launch_card_btn",
                        ):
                            with st.spinner("Starting Monster Hunter..."):
                                ok, msg = manager.start(selected_stage, run_mode, fps, mute_audio)
                            if ok:
                                st.toast(msg, icon=":material/check_circle:")
                                st.rerun()
                            else:
                                st.error(msg, icon=":material/error:")

    if dex_tab.open:
        with dex_tab:
            metadata = load_stage_metadata(selected_stage)
            render_monsterdex(selected_stage, metadata)

    if overview_tab.open:
        with overview_tab:
            metadata = load_stage_metadata(selected_stage)
            render_overview(metadata)


if __name__ == "__main__":
    main()
