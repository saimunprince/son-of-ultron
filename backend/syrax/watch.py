"""Watch mode (plan item 204, visual tracking): the webcam stays open and only small facts are kept per frame.

Built 2026-12-01 with the owner's approval. camera.py takes one frame when the human asks; watch mode keeps the
camera open a few frames per second and derives three facts from each frame, then drops the frame:

- `face`   a frontal face is in view (OpenCV's bundled Haar cascade, cv2.data.haarcascades)
- `motion` the share of the picture that changed since the last frame, 0..1
- `hush`   the one gesture: a palm over the lens (the picture goes dark at once and stays dark HUSH_HOLD_S); it stops
           SYRAX speaking and nothing else (never E-STOP, never a task)

Privacy is the design, not an option (2026-12-01):
- OFF by default. Only the human turns it on, with a short typed or spoken command ("watch me", "camera on");
  `parse_command` is read by the server like presence.parse_command, so it is a command, never a task, and no tool
  of SYRAX's own (autonomous) work can reach it. `start` refuses any `by` that is not the human.
- Frames never leave this process: never written to disk, never journaled, never sent to a brain or to a UI. Only
  watch.started / watch.stopped {by, reason} and watch.hush are journaled; the journal's wire carries them to every
  face, so the browser UI shows a "camera on" badge while it is on.
- Auto-off after WATCH_MAX_S (30 min; SYRAX_WATCH_MAX_S overrides). E-STOP and the server's shutdown turn it off.
- A camera that cannot open gives a clear error and the mode stays off.

`latest()` is the read side for other modules (sensor fusion): the newest facts, or None when off or stale.
The capture loop runs in its own thread, so the event loop never waits on the camera.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger("syrax.watch")

WATCH_MAX_S = 30 * 60  # auto-off; SYRAX_WATCH_MAX_S overrides
WATCH_FPS = 4.0  # a few frames per second is enough for face / motion / a palm held 0.7 s
SNAPSHOT_TIMEOUT_S = 3.0  # watch mode reads a few frames a second; a snapshot waits for the next one
FRESH_S = 5.0  # latest() answers None when the newest frame is older than this
HUSH_HOLD_S = 0.7  # the palm stays over the lens this long
HUSH_COOLDOWN_S = 3.0  # one palm, one hush
DARK_RATIO = 0.35  # dark = under this share of the room's usual brightness ...
DARK_MAX = 45.0  # ... and under this mean (0..255), so a dim room is not a palm
BRIGHT_MIN = 50.0  # a baseline this bright or more is needed before a drop can count
BASELINE_FRAMES = 3  # frames that set the room's brightness before the gesture is armed
MOTION_PIXEL = 25  # a pixel changed when its grey level moved more than this
MAX_MISSES = 20  # frames in a row the camera gave nothing: it is gone
SMALL = (160, 120)  # brightness and motion are read on a small grey copy
FACE_SIZE = (320, 240)  # the face detector's copy
HUMAN_BY = ("text", "voice", "ui")  # who may turn it on: the human, by typing, speaking or the UI

_ON = re.compile(r"^(?:syrax[,.]?\s+)?(?:watch me|start watching(?: me)?|camera on|turn (?:on )?the camera(?: on)?|"
                 r"turn on (?:the )?camera|watch mode on)[.!]?$", re.I)
_OFF = re.compile(r"^(?:syrax[,.]?\s+)?(?:stop watching(?: me)?|don'?t watch me|camera off|turn (?:off )?the camera(?: off)?|"
                  r"turn off (?:the )?camera|watch mode off)[.!]?$", re.I)


class WatchError(RuntimeError):
    pass


def parse_command(text: str) -> Optional[str]:
    """"on" / "off" for a short watch command, or None when the text is anything else (then it may be a task)."""
    t = (text or "").strip()
    if len(t) > 40:
        return None
    if _ON.match(t):
        return "on"
    if _OFF.match(t):
        return "off"
    return None


def max_seconds() -> float:
    try:
        v = float(os.getenv("SYRAX_WATCH_MAX_S") or WATCH_MAX_S)
    except ValueError:
        v = float(WATCH_MAX_S)
    return v if v > 0 else float(WATCH_MAX_S)


class Watch:
    """One watch mode per process (the camera is one device)."""

    def __init__(self, cv2: Optional[Any] = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, fps: float = WATCH_FPS, index: int = 0):
        self._cv2 = cv2
        self.clock, self.wall, self.fps, self.index = clock, wall, fps, index
        self._lock = threading.Lock()
        self._on = False
        self._session = 0  # a stop names the session it ends, so a late auto-off never ends a newer one
        self._halt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._journal: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._since: Optional[float] = None
        self._max_s = float(WATCH_MAX_S)
        self._snap: Optional[dict] = None  # a pending snapshot() request
        self._reset_facts()

    def _reset_facts(self) -> None:
        self._facts: Optional[dict] = None
        self._prev = None
        self._baseline: Optional[float] = None
        self._bright_frames = 0
        self._dark_since: Optional[float] = None
        self._armed = False
        self._last_hush = float("-inf")

    @property
    def cv2(self) -> Any:
        if self._cv2 is None:
            import cv2  # opencv-python-headless, approved 2026-10-12 (camera.py)

            self._cv2 = cv2
        return self._cv2

    # ——— the read side ———

    def active(self) -> bool:
        return self._on

    def status(self) -> dict:
        return {"on": self._on, "since": self._since if self._on else None, "max_s": self._max_s}

    def latest(self) -> Optional[dict]:
        with self._lock:
            if not self._on or self._facts is None:
                return None
            facts = dict(self._facts)
        if self.wall() - facts["at"] > FRESH_S:
            return None
        return facts

    def snapshot(self, timeout: float = SNAPSHOT_TIMEOUT_S) -> Optional[bytes]:
        """A PNG of the next frame, for the desktop `camera` action only (one photo the human asked for, SYSTEM level).
        2026-12-01: while watch mode held the camera, that action failed with "another app is using it". Only this
        request encodes a frame; watch mode itself still keeps none. None when watch mode is off or no frame came."""
        if not self._on:
            return None
        req: dict = {"done": threading.Event(), "png": None}
        with self._lock:
            self._snap = req
        req["done"].wait(timeout)
        with self._lock:
            if self._snap is req:
                self._snap = None
        return req["png"]

    def _answer_snapshot(self, frame: Any) -> None:
        with self._lock:
            req, self._snap = self._snap, None
        if req is None:
            return
        try:
            ok, buf = self.cv2.imencode(".png", frame)
            req["png"] = bytes(buf.tobytes()) if ok else None
        finally:
            req["done"].set()

    # ——— on / off ———

    async def start(self, journal: Any, by: str) -> dict:
        """Open the camera and start watching. Raises PermissionError for anyone but the human, WatchError when the
        camera cannot open (the mode stays off)."""
        if by not in HUMAN_BY:
            raise PermissionError("watch mode is turned on by the human only")
        if self._on:
            return self.status()
        cap, cascade = await asyncio.to_thread(self._open)
        with self._lock:
            if self._on:  # two "watch me" at once: the second camera handle is let go
                cap.release()
                return self.status()
            self._session += 1
            session = self._session
            self._reset_facts()
            self._on = True
            self._halt = threading.Event()
            self._journal, self._loop = journal, asyncio.get_running_loop()
            self._since, self._max_s = self.wall(), max_seconds()
            self._thread = threading.Thread(target=self._run, args=(cap, cascade, session, self._halt),
                                            name="syrax-watch", daemon=True)
            self._thread.start()
        await journal.record("watch.started", {"by": by, "reason": "human command", "max_s": self._max_s})
        return self.status()

    async def stop(self, by: str, reason: str) -> bool:
        """Turn it off; False when it was not on. Safe from any caller (the human, E-STOP, the shutdown)."""
        thread, journal = self._thread, self._journal
        if not self._finish():
            return False
        if thread is not None and thread is not threading.current_thread():
            await asyncio.to_thread(thread.join, 3.0)
        if journal is not None:
            await journal.record("watch.stopped", {"by": by, "reason": reason})
        return True

    def _finish(self, session: Optional[int] = None) -> bool:
        with self._lock:
            if not self._on or (session is not None and session != self._session):
                return False
            self._on = False
            self._facts = None
            self._halt.set()
            return True

    def _open(self):
        cv2 = self.cv2
        backend = cv2.CAP_DSHOW if sys.platform == "win32" else 0  # as camera.py: DirectShow on Windows, V4L2 on Linux
        cap = cv2.VideoCapture(self.index, backend)
        if not cap.isOpened():
            cap.release()
            raise WatchError("no camera found, or another app is using it")
        try:  # the newest frame, not one a buffer kept from a second ago
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        cascade = None
        try:
            cascade = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
            if cascade.empty():
                cascade = None
        except Exception as e:
            log.warning(f"face detector unavailable, face stays false: {e}")
            cascade = None
        return cap, cascade

    # ——— the capture loop (its own thread) ———

    def _run(self, cap: Any, cascade: Any, session: int, halt: threading.Event) -> None:
        period = 1.0 / max(0.5, self.fps)
        started, misses, why = self.clock(), 0, None
        try:
            while not halt.is_set():
                t0 = self.clock()
                if t0 - started >= self._max_s:
                    why = f"auto-off after {self._max_s / 60:g} min"
                    break
                ok, frame = cap.read()
                if not ok or frame is None:
                    misses += 1
                    if misses >= MAX_MISSES:
                        why = "the camera stopped giving pictures"
                        break
                else:
                    misses = 0
                    if self.process(frame, t0, cascade, session):
                        self._emit("watch.hush", {"gesture": "palm over the lens", "by": "human"})
                    self._answer_snapshot(frame)
                frame = None  # the frame goes no further than this loop
                halt.wait(max(0.0, period - (self.clock() - t0)))
        except Exception as e:  # a camera error ends watch mode, never the server
            why = f"camera error: {type(e).__name__}"
        finally:
            try:
                cap.release()
            except Exception:
                pass
        if why and self._finish(session):
            self._emit("watch.stopped", {"by": "syrax", "reason": why})

    def _emit(self, type_: str, payload: dict) -> None:
        loop, journal = self._loop, self._journal
        if loop is None or journal is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(journal.record(type_, payload), loop)
        except RuntimeError:  # the loop is closing
            pass

    def process(self, frame: Any, now: float, cascade: Any = None, session: Optional[int] = None) -> bool:
        """Derive the facts of one frame and keep them; True when this frame completes the hush gesture."""
        cv2 = self.cv2
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if getattr(frame, "ndim", 2) == 3 else frame
        small = cv2.resize(gray, SMALL)
        mean = float(small.mean())
        prev, self._prev = self._prev, small
        motion = 0.0 if prev is None else float((cv2.absdiff(small, prev) > MOTION_PIXEL).mean())
        hush = self._gesture(mean, now)
        face = False
        if cascade is not None and self._dark_since is None:
            faces = cascade.detectMultiScale(cv2.resize(gray, FACE_SIZE), scaleFactor=1.2, minNeighbors=5, minSize=(30, 30))
            face = len(faces) > 0
        with self._lock:
            if session is None or session == self._session:
                self._facts = {"face": bool(face), "motion": round(min(1.0, max(0.0, motion)), 3), "at": self.wall()}
        return hush

    def _gesture(self, mean: float, now: float) -> bool:
        # a palm is a sudden drop against the room's usual brightness; a room that dims slowly moves the baseline
        # with it, so only a sharp drop counts (2026-12-01)
        base = self._baseline
        dark = (base is not None and self._bright_frames >= BASELINE_FRAMES and base >= BRIGHT_MIN
                and mean < DARK_MAX and mean < base * DARK_RATIO)
        if not dark:
            self._dark_since = None
            self._baseline = mean if base is None else base * 0.8 + mean * 0.2
            self._bright_frames += 1
            self._armed = True  # the hand left the lens: the next palm may hush again
            return False
        if self._dark_since is None:
            self._dark_since = now
        if self._armed and now - self._dark_since >= HUSH_HOLD_S and now - self._last_hush >= HUSH_COOLDOWN_S:
            self._armed, self._last_hush = False, now
            return True
        return False


_watch = Watch()


def latest() -> Optional[dict]:
    """{"face": bool, "motion": float, "at": epoch seconds} for the newest frame, or None when watch mode is off or
    no frame came in the last FRESH_S seconds. For other modules (sensor fusion); it never turns the camera on."""
    return _watch.latest()


def active() -> bool:
    return _watch.active()


def snapshot(timeout: float = SNAPSHOT_TIMEOUT_S) -> Optional[bytes]:
    """One PNG frame while watch mode holds the camera (the desktop camera action), or None."""
    return _watch.snapshot(timeout)


def status() -> dict:
    return _watch.status()


async def start(journal: Any, by: str) -> dict:
    return await _watch.start(journal, by)


async def stop(by: str, reason: str) -> bool:
    return await _watch.stop(by, reason)
