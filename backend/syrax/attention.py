"""Attention: one fused estimate of whether the human is at the computer (plan item 206, sensor fusion).

state() answers {"state": "active" | "idle" | "away" | "unknown", "confidence": 0..1, "signals": {...}, "at": ts}
from three signals, each of which may be missing:

1. OS input idle time (keyboard and mouse). GNOME (Wayland or X11): org.gnome.Mutter.IdleMonitor.GetIdletime over
   D-Bus through gdbus, the same tool gnomefocus.py uses; other X11 desktops: `xprintidle` when it is installed;
   Windows: GetLastInputInfo through ctypes; macOS and the rest: missing. The reading is cached for a few seconds,
   so a caller can ask often; callers on the event loop ask through asyncio.to_thread (gdbus is a subprocess).
2. The human's last message or voice command to SYRAX (proactive.last_human, from the journal).
3. The camera: syrax.watch.latest() -> {"face": bool, "motion": float, "at": epoch s} or None while watch mode is
   off. watch.py is built separately; it is imported lazily and anything wrong with it means "camera missing".

Fusion (fuse(), deterministic, first rule that matches wins; "activity" is the younger of input idle and the last
message to SYRAX):
  - no input reader, no camera reading and no message ever        -> unknown (0.0)
  - a face in the camera now                                       -> active
  - activity under ACTIVE_S (60 s)                                 -> active
  - a face seen within FACE_RECENT_S (2 min): reading or watching  -> active, whatever the input idle says
  - no input reader and no camera (only the journal)               -> unknown: silence to SYRAX is not absence
  - camera only, no face: face last seen over AWAY_S ago           -> away, else idle
  - activity up to AWAY_S (10 min)                                 -> idle
  - activity over AWAY_S, camera sees motion but no face           -> idle (someone is in the room)
  - activity over AWAY_S, no face or camera off                    -> away
The confidence says how much evidence agreed (a camera that sees no face makes "away" surer).

Only numbers and booleans are kept as signals: no window titles, no images, nothing the human typed.

2026-12-01: written for the proactive check-ins, which wait while the human is away and speak when they return.
"""

from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

ACTIVE_S = 60.0
AWAY_S = 600.0
FACE_RECENT_S = 120.0
CAMERA_FRESH_S = 30.0  # an older watch reading describes the past, not now
MOTION_S = 0.05  # watch's motion score at which a room with no face still counts as occupied
CACHE_S = 5.0
MISSING_CACHE_S = 60.0  # a reader that failed is not retried every few seconds (no gdbus, no session bus)
LIVE_SKEW_S = 60.0  # the OS idle clock describes the present only: a `now` further away than this cannot use it
OBSERVE_EVERY_S = 30.0

GNOME_IDLE = ["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
              "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
              "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime", "--timeout", "2"]

_lock = threading.Lock()
_idle_cache: Tuple[float, Optional[float]] = (0.0, None)  # (read at, idle seconds or None); read at 0 = never
_last_face_at: Optional[float] = None
_last_seen: Optional[dict] = None  # the latest observe() result, for /health
_baseline: Dict[str, str] = {}  # journal path -> the state last journaled as attention.changed


def reset() -> None:
    """Forget the cache and the remembered states (tests)."""
    global _idle_cache, _last_face_at, _last_seen
    with _lock:
        _idle_cache = (0.0, None)
        _last_face_at = None
        _last_seen = None
        _baseline.clear()


# ---- signal 1: OS input idle ----------------------------------------------------------------------------------------

def _run(cmd: list) -> Optional[str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def parse_gdbus_idle(out: Optional[str]) -> Optional[float]:
    """gdbus prints `(uint64 37406,)` (milliseconds)."""
    if not out:
        return None
    text = out.strip().strip("()").rstrip(",").replace("uint64", "").strip()
    try:
        ms = int(text)
    except ValueError:
        return None
    return ms / 1000.0 if ms >= 0 else None


def linux_idle_s(run: Callable[[list], Optional[str]] = _run, which: Callable[[str], Optional[str]] = shutil.which) -> Optional[float]:
    if which("gdbus"):
        s = parse_gdbus_idle(run(GNOME_IDLE))
        if s is not None:
            return s
    if which("xprintidle"):  # X11 outside GNOME, only when the small tool is already there (no new dependency)
        out = (run(["xprintidle"]) or "").strip()
        if out.isdigit():
            return int(out) / 1000.0
    return None


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def windows_idle_s(windll: Any = None) -> Optional[float]:
    """GetLastInputInfo: the tick count of the last input in this session; both counters wrap at 2^32 ms."""
    try:
        if windll is None:
            windll = ctypes.windll  # type: ignore[attr-defined]
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick = windll.kernel32.GetTickCount()
    except Exception:
        return None
    return ((int(tick) - int(info.dwTime)) & 0xFFFFFFFF) / 1000.0


def read_idle_s() -> Optional[float]:
    """Seconds since the last keyboard or mouse input on this machine, None when it cannot be read here."""
    if sys.platform.startswith("linux"):
        return linux_idle_s()
    if sys.platform == "win32":
        return windows_idle_s()
    return None


def idle_s(now: Optional[float] = None, reader: Optional[Callable[[], Optional[float]]] = None) -> Optional[float]:
    """The cached input idle time. Blocking (a subprocess on Linux): call it off the event loop."""
    global _idle_cache
    wall = time.time()
    if now is not None and abs(now - wall) > LIVE_SKEW_S:
        return None
    with _lock:
        at, value = _idle_cache
        fresh = at and wall - at < (CACHE_S if value is not None else MISSING_CACHE_S)
        if fresh and reader is None:
            return None if value is None else value + (wall - at)
    value = (reader or read_idle_s)()
    with _lock:
        _idle_cache = (wall, value)
    return value


# ---- signal 3: the camera (watch.py, optional) ----------------------------------------------------------------------

def camera(now: float) -> Optional[dict]:
    """watch.latest() when watch mode is on and the reading is fresh; None otherwise (module absent or broken)."""
    try:
        from syrax import watch  # type: ignore[attr-defined]
        reading = watch.latest()
    except (ImportError, AttributeError):
        return None
    except Exception:
        return None
    if not isinstance(reading, dict):
        return None
    try:
        at = float(reading.get("at"))
        out = {"face": bool(reading.get("face")), "motion": float(reading.get("motion") or 0.0), "at": at}
    except (TypeError, ValueError):
        return None
    if not -5.0 <= now - at <= CAMERA_FRESH_S:
        return None
    return out


# ---- fusion -----------------------------------------------------------------------------------------------------------

def fuse(input_idle_s: Optional[float], human_age_s: Optional[float], cam: Optional[dict],
         face_age_s: Optional[float]) -> Tuple[str, float, str]:
    """(state, confidence, rule). Pure: the table in the module docstring."""
    cam_on = cam is not None
    face_now = bool(cam and cam.get("face"))
    motion = float(cam.get("motion") or 0.0) if cam else 0.0
    ages = [a for a in (input_idle_s, human_age_s) if a is not None]
    activity = min(ages) if ages else None

    if input_idle_s is None and not cam_on and human_age_s is None:
        return "unknown", 0.0, "no signal"
    if face_now:
        return "active", 0.95 if activity is not None and activity < ACTIVE_S else 0.85, "face now"
    if input_idle_s is not None and input_idle_s < ACTIVE_S:
        return "active", 0.9, "input"
    if human_age_s is not None and human_age_s < ACTIVE_S:
        return "active", 0.8, "spoke to SYRAX"
    if face_age_s is not None and face_age_s <= FACE_RECENT_S:
        return "active", 0.7, "face seen recently"
    if input_idle_s is None and not cam_on:
        return "unknown", 0.2, "only the journal"
    if input_idle_s is None:  # camera only, and no face in it
        if activity is not None and activity <= AWAY_S:
            return "idle", 0.5, "spoke recently, no face"
        if face_age_s is not None and face_age_s > AWAY_S:
            return "away", 0.6, "no face for long"
        return "idle", 0.4, "no face"
    if activity <= AWAY_S:
        return "idle", 0.8 if cam_on else 0.7, "input idle"
    if cam_on and motion >= MOTION_S:
        return "idle", 0.5, "long input idle, motion"
    return "away", 0.95 if cam_on else 0.8, "long input idle" + (", no face" if cam_on else "")


def state(now: Optional[float] = None, journal: Any = None, human_at: Optional[float] = None,
          idle_reader: Optional[Callable[[], Optional[float]]] = None) -> dict:
    """The fused estimate. `journal` (or `human_at`) gives the last message to SYRAX. Blocking: off the event loop."""
    global _last_face_at
    now = time.time() if now is None else float(now)
    if human_at is None and journal is not None:
        from syrax.proactive import last_human
        try:
            human_at = last_human(journal)
        except Exception:
            human_at = None
    human_age = now - human_at if human_at and now >= human_at else None
    idle = idle_s(now, idle_reader)
    cam = camera(now)
    with _lock:
        if cam and cam["face"]:
            _last_face_at = max(_last_face_at or 0.0, cam["at"])
        face_at = _last_face_at
    face_age = now - face_at if face_at is not None and now >= face_at else None
    st, conf, rule = fuse(idle, human_age, cam, face_age)
    signals = {
        "input_idle_s": None if idle is None else round(idle, 1),
        "human_age_s": None if human_age is None else round(human_age, 1),
        "camera": None if cam is None else {"face": cam["face"], "motion": round(cam["motion"], 3)},
        "face_age_s": None if face_age is None else round(face_age, 1),
        "rule": rule,
    }
    return {"state": st, "confidence": conf, "signals": signals, "at": now}


def _key(journal: Any) -> str:
    return str(getattr(journal, "path", id(journal)))


def observe(journal: Any, now: Optional[float] = None, idle_reader: Optional[Callable[[], Optional[float]]] = None) -> dict:
    """state() plus "changed": the attention.changed payload when the state differs from the one last journaled
    ({from, to, signals}), else None. The caller journals it (await journal.record), so the event fans out like any
    other. Blocking: off the event loop."""
    global _last_seen
    seen = state(now, journal, idle_reader=idle_reader)
    key = _key(journal)
    with _lock:
        before = _baseline.get(key)
    if before is None:  # after a restart: the last state the journal knows, "unknown" when it knows none
        before = "unknown"
        try:
            rows = journal.events_of_type("attention.changed", limit=1)
            if rows:
                before = str(rows[-1]["payload"].get("to") or "unknown")
        except Exception:
            pass
    changed = None
    if seen["state"] != before:
        changed = {"from": before, "to": seen["state"], "signals": seen["signals"]}
    with _lock:
        _baseline[key] = seen["state"]
        _last_seen = {k: seen[k] for k in ("state", "confidence", "at")}
    return {**seen, "changed": changed}


def last() -> Optional[dict]:
    """The latest observed {state, confidence, at} (no I/O), None before the first observation."""
    with _lock:
        return dict(_last_seen) if _last_seen else None
