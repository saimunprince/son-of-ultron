"""Watch mode (watch.py, plan 204): the webcam stays open only while the human wants it, only small facts are kept
(face, motion, a palm-over-the-lens hush), frames go nowhere, and SYRAX's own work cannot open it. A fake cv2 stands
in: no real camera is ever opened here."""

import asyncio
import json
import pathlib
import re
import sys
import time

import numpy as np
import pytest

from syrax import presence, watch
from syrax.journal import Journal
from syrax.test_bridge import ORIGIN, TestClient, boot, get_journal, recv_until, script, server  # noqa: F401


def frame(v):
    return np.full((120, 160, 3), v, dtype=np.uint8)


class FakeCap:
    def __init__(self, frames, opened=True, loop_last=True):
        self.frames, self.opened, self.loop_last = list(frames), opened, loop_last
        self.released, self.reads = False, 0

    def isOpened(self):
        return self.opened

    def set(self, prop, value):
        return True

    def read(self):
        self.reads += 1
        if self.frames:
            f = self.frames.pop(0) if (len(self.frames) > 1 or not self.loop_last) else self.frames[0]
            return True, f
        return False, None

    def release(self):
        self.released = True


class FakeCascade:
    def __init__(self, faces):
        self.faces = faces

    def empty(self):
        return False

    def detectMultiScale(self, img, **kw):
        return [(10, 10, 40, 40)] if self.faces else []


class FakeCV2:
    CAP_DSHOW = 700
    CAP_PROP_BUFFERSIZE = 38
    COLOR_BGR2GRAY = 6

    class data:
        haarcascades = "/fake-cascades/"

    def __init__(self, cap=None, faces=False):
        self.cap, self.faces, self.opened_with, self.writes = cap, faces, None, []

    def VideoCapture(self, index, backend):
        self.opened_with = (index, backend)
        return self.cap

    def CascadeClassifier(self, path):
        assert path.endswith("haarcascade_frontalface_default.xml")
        return FakeCascade(self.faces)

    def cvtColor(self, img, code):
        return img.mean(axis=2)

    def resize(self, img, size):
        return img

    def absdiff(self, a, b):
        return np.abs(a.astype(float) - b.astype(float))

    # any of these would put a frame somewhere: watch mode must never call them
    def imwrite(self, *a, **k):
        self.writes.append("imwrite")
        raise AssertionError("a frame was written to disk")

    def imencode(self, *a, **k):
        self.writes.append("imencode")
        raise AssertionError("a frame was encoded")

    def VideoWriter(self, *a, **k):
        self.writes.append("VideoWriter")
        raise AssertionError("a video writer was opened")


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


# ——— the commands ———

@pytest.mark.parametrize("text,want", [
    ("watch me", "on"), ("Watch me.", "on"), ("syrax, watch me", "on"), ("camera on", "on"), ("turn on the camera", "on"),
    ("start watching", "on"), ("stop watching", "off"), ("camera off", "off"), ("Camera off!", "off"),
    ("turn off the camera", "off"), ("don't watch me", "off"),
])
def test_short_commands_turn_it_on_or_off(text, want):
    assert watch.parse_command(text) == want
    assert presence.parse_command(text) is None  # never mistaken for a visibility command


@pytest.mark.parametrize("text", ["watch me fix the camera driver and tell me what breaks", "can you watch the logs?",
                                  "is the camera on?", "camera", "watch", ""])
def test_anything_else_is_not_a_watch_command(text):
    assert watch.parse_command(text) is None


# ——— the facts and latest() ———

def test_latest_contract_face_motion_and_at():
    w = watch.Watch(cv2=FakeCV2(faces=True), wall=lambda: 1000.0)
    assert w.latest() is None  # off
    w._on = True
    assert w.latest() is None  # on, but no frame yet
    w.process(frame(120), 0.0, FakeCascade(True))
    got = w.latest()
    assert got == {"face": True, "motion": 0.0, "at": 1000.0}
    assert set(got) == {"face", "motion", "at"} and isinstance(got["motion"], float) and isinstance(got["face"], bool)
    w.process(frame(200), 0.25, FakeCascade(False))
    got = w.latest()
    assert got["face"] is False and got["motion"] == 1.0  # every pixel changed
    w.process(frame(200), 0.5, FakeCascade(False))
    assert w.latest()["motion"] == 0.0
    got["face"] = "edited"
    assert w.latest()["face"] is False  # a copy: a caller cannot change the facts


def test_latest_is_none_when_the_newest_frame_is_stale():
    now = [1000.0]
    w = watch.Watch(cv2=FakeCV2(), wall=lambda: now[0])
    w._on = True
    w.process(frame(120), 0.0)
    assert w.latest() is not None
    now[0] += watch.FRESH_S + 0.1
    assert w.latest() is None


def test_module_latest_keeps_its_signature():
    import inspect

    sig = inspect.signature(watch.latest)
    assert list(sig.parameters) == [] and "Optional[dict]" in str(sig.return_annotation)


# ——— hush: a palm over the lens ———

def feed(w, values, start=0.0, step=0.25):
    hushes = []
    for i, v in enumerate(values):
        t = start + i * step
        if w.process(frame(v), t):
            hushes.append(t)
    return hushes


def test_a_palm_held_over_the_lens_hushes_once():
    w = watch.Watch(cv2=FakeCV2())
    # bright room at 0, .25, .5, .75; palm from 1.0; 0.7 s later (1.75) it hushes, once while it stays
    hushes = feed(w, [130, 128, 132, 130, 5, 4, 5, 4, 3, 4, 5])
    assert hushes == [1.75]


def test_a_short_dark_blink_or_a_slow_dimming_is_not_a_hush():
    w = watch.Watch(cv2=FakeCV2())
    assert feed(w, [130, 130, 130, 130, 5, 5, 130, 130]) == []  # dark 0.5 s only
    w2 = watch.Watch(cv2=FakeCV2())
    assert feed(w2, [130 - i * 4 for i in range(32)]) == []  # the room dims slowly down to 6
    w3 = watch.Watch(cv2=FakeCV2())
    assert feed(w3, [5] * 12) == []  # a dark room from the start has no bright baseline


def test_the_hand_must_leave_before_the_next_hush():
    w = watch.Watch(cv2=FakeCV2())
    values = [130] * 4 + [5] * 12 + [130] * 4 + [5] * 4
    hushes = feed(w, values)
    assert len(hushes) == 2 and hushes[1] - hushes[0] >= watch.HUSH_COOLDOWN_S


# ——— on / off, journaled ———

def payloads(j, type_):
    return [e["payload"] for e in j.events_of_type(type_, limit=20)]


def test_on_and_off_are_journaled_with_by_and_reason_and_frames_go_nowhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    j = Journal(tmp_path / "j.db")
    cap = FakeCap([frame(120)])
    cv2 = FakeCV2(cap, faces=True)
    w = watch.Watch(cv2=cv2, fps=50)
    before = sorted(p.name for p in tmp_path.iterdir())

    async def go():
        st = await w.start(j, by="text")
        assert st["on"] is True and w.active()
        assert await asyncio.to_thread(wait_for, lambda: w.latest() is not None)
        facts = w.latest()
        assert facts["face"] is True
        assert await w.stop(by="voice", reason="human command") is True
        assert await w.stop(by="voice", reason="again") is False  # already off

    asyncio.run(go())
    assert cap.released and w.latest() is None and not w.active()
    assert cv2.opened_with == (0, cv2.CAP_DSHOW if sys.platform == "win32" else 0)  # DirectShow on Windows, V4L2 elsewhere (host check 12-09)
    assert payloads(j, "watch.started") == [{"by": "text", "reason": "human command", "max_s": watch.WATCH_MAX_S}]
    assert payloads(j, "watch.stopped") == [{"by": "voice", "reason": "human command"}]
    assert cv2.writes == []
    # nothing new on disk beside the journal's own files, and nothing frame-sized in the journal
    after = sorted(p.name for p in tmp_path.iterdir())
    assert [n for n in after if n not in before and not n.startswith("j.db")] == []
    for e in j.events_of_type("watch.started", limit=5) + j.events_of_type("watch.stopped", limit=5):
        assert len(json.dumps(e["payload"])) < 200


def test_a_camera_that_cannot_open_leaves_it_off(tmp_path):
    j = Journal(tmp_path / "j.db")
    cap = FakeCap([], opened=False)
    w = watch.Watch(cv2=FakeCV2(cap))
    with pytest.raises(watch.WatchError, match="no camera found"):
        asyncio.run(w.start(j, by="voice"))
    assert not w.active() and w.latest() is None and cap.released
    assert payloads(j, "watch.started") == []


@pytest.mark.parametrize("by", ["autonomy", "agent", "syrax", "routine", "background", ""])
def test_syrax_own_work_cannot_turn_it_on(tmp_path, by):
    j = Journal(tmp_path / "j.db")
    cv2 = FakeCV2(FakeCap([frame(120)]))
    w = watch.Watch(cv2=cv2)
    with pytest.raises(PermissionError):
        asyncio.run(w.start(j, by=by))
    assert cv2.opened_with is None and not w.active()  # the camera was never even opened


def test_no_tool_or_own_work_module_reaches_watch_mode():
    # only the server's command path (a human's typed or spoken words) imports watch.py: no tool, no loop of SYRAX's own
    rx = re.compile(r"^\s*(?:from syrax import [^\n]*\bwatch\b|from syrax\.watch import|import syrax\.watch|"
                    r"from \. import [^\n]*\bwatch\b|from \.watch import)", re.M)
    root = pathlib.Path(watch.__file__).parent
    users = sorted(str(p.relative_to(root)) for p in root.rglob("*.py")
                   if not p.name.startswith("test_") and p.name != "watch.py" and rx.search(p.read_text(encoding="utf-8")))
    # 2026-12-01: attention.py (sensor fusion) reads the newest facts, and only that: it never turns the camera on
    # 2026-12-01: the desktop camera action (SYSTEM level, a photo the human asked for) takes one frame from it
    assert users == ["attention.py", "desktop.py", "server.py"]
    camera_action = (root / "desktop.py").read_text(encoding="utf-8")
    assert set(re.findall(r"\bwatch\.(\w+)", camera_action)) <= {"active", "snapshot"}
    fusion = (root / "attention.py").read_text(encoding="utf-8")
    assert set(re.findall(r"\bwatch\.(\w+)", fusion)) <= {"latest", "py"}


def test_it_turns_itself_off_after_the_max_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SYRAX_WATCH_MAX_S", "0.3")
    j = Journal(tmp_path / "j.db")
    cap = FakeCap([frame(120)])
    w = watch.Watch(cv2=FakeCV2(cap), fps=50)

    async def go():
        st = await w.start(j, by="text")
        assert st["max_s"] == 0.3
        for _ in range(200):
            if not w.active() and payloads(j, "watch.stopped"):
                break
            await asyncio.sleep(0.02)

    asyncio.run(go())
    assert not w.active() and w.latest() is None and cap.released
    assert payloads(j, "watch.stopped") == [{"by": "syrax", "reason": "auto-off after 0.005 min"}]


def test_max_time_defaults_to_30_minutes(monkeypatch):
    monkeypatch.delenv("SYRAX_WATCH_MAX_S", raising=False)
    assert watch.max_seconds() == 1800
    monkeypatch.setenv("SYRAX_WATCH_MAX_S", "nonsense")
    assert watch.max_seconds() == 1800


def test_a_camera_that_stops_giving_pictures_ends_watch_mode(tmp_path):
    j = Journal(tmp_path / "j.db")
    cap = FakeCap([frame(120)], loop_last=False)  # one frame, then nothing
    w = watch.Watch(cv2=FakeCV2(cap), fps=200)

    async def go():
        await w.start(j, by="text")
        for _ in range(200):
            if payloads(j, "watch.stopped"):
                break
            await asyncio.sleep(0.02)

    asyncio.run(go())
    assert not w.active() and cap.released
    assert payloads(j, "watch.stopped") == [{"by": "syrax", "reason": "the camera stopped giving pictures"}]


# ——— over the socket: a command, never a task; hush reaches the faces; E-STOP turns it off ———

def test_watch_me_over_the_socket_is_not_a_task_hushes_and_estop_turns_it_off(script, monkeypatch):
    monkeypatch.setattr(watch, "HUSH_HOLD_S", 0.2)
    cap = FakeCap([frame(130)] * 8 + [frame(4)] * 40 + [frame(130)])
    w = watch.Watch(cv2=FakeCV2(cap), fps=30)
    monkeypatch.setattr(watch, "_watch", w)
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        hello = boot(ws)
        assert hello["watch"]["on"] is False
        before = len(get_journal().tasks(limit=500))
        ws.send_json({"type": "task", "text": "watch me", "voice": True})
        ev, _ = recv_until(ws, "watch")
        assert ev["event"] == "started" and ev["by"] == "voice"
        note, _ = recv_until(ws, "notice")
        assert "Camera on" in note["text"] and "Nothing is saved" in note["text"]
        for _ in range(60):  # the palm: hush reaches every face
            ev, _ = recv_until(ws, "watch")
            if ev["event"] == "hush":
                break
        assert ev["event"] == "hush"
        assert watch.latest() is not None
        ws.send_json({"type": "estop", "note": "test"})
        for _ in range(60):
            ev, _ = recv_until(ws, "watch")
            if ev["event"] == "stopped":
                break
        assert ev["event"] == "stopped" and ev["by"] == "estop" and ev["reason"] == "emergency stop"
        assert not watch.active() and watch.latest() is None and cap.released
        ws.send_json({"type": "task", "text": "camera on"})  # E-STOP on: it stays off
        note, _ = recv_until(ws, "notice")
        assert "Emergency stop" in note["text"] and not watch.active()
        ws.send_json({"type": "task", "text": "camera off"})
        note, _ = recv_until(ws, "notice")
        assert "not watching" in note["text"]
        assert len(get_journal().tasks(limit=500)) == before  # no task was started


def test_a_camera_that_cannot_open_over_the_socket_says_so(script, monkeypatch):
    monkeypatch.setattr(watch, "_watch", watch.Watch(cv2=FakeCV2(FakeCap([], opened=False))))
    with TestClient(server.app).websocket_connect("/ws", headers=ORIGIN) as ws:
        boot(ws)
        ws.send_json({"type": "task", "text": "camera on"})
        note, _ = recv_until(ws, "notice")
        assert "Watch mode is off" in note["text"] and "no camera found" in note["text"]
        assert not watch.active()


def test_a_photo_the_human_asks_for_comes_from_watch_mode_and_only_then_a_frame_is_encoded(tmp_path):
    # 2026-12-01: watch mode holds the camera; the desktop camera action gets one frame from it instead of failing
    class Encoding(FakeCV2):
        def imencode(self, ext, img):
            self.writes.append("imencode")
            return True, np.frombuffer(b"PNGDATA", dtype=np.uint8)

    j = Journal(tmp_path / "j.db")
    cv = Encoding(FakeCap([frame(120)]))
    w = watch.Watch(cv2=cv, fps=50)
    assert w.snapshot(timeout=0.1) is None  # off: nothing

    async def go():
        await w.start(j, by="text")
        await asyncio.sleep(0.1)
        assert cv.writes == []  # frames before the request were never encoded
        png = await asyncio.to_thread(w.snapshot, 2.0)
        await w.stop(by="text", reason="test")
        return png

    assert asyncio.run(go()) == b"PNGDATA"
    assert cv.writes == ["imencode"]
