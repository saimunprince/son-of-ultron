"""SYRAX lets go of the keyboard and mouse while the human uses them (2026-12-24).

Between two of SYRAX's own typing or clicking steps the human may take the mouse: to stop it, to help, or to do
something else. Before each step the input idle time is read (attention.read_idle_s: GNOME's idle monitor, Windows'
GetLastInputInfo). Input that came AFTER SYRAX's own last step ended is the human's. Then SYRAX waits until the
human has been still for QUIET_S; when they are still busy after WAIT_S the step is not done and the answer says so.

The first step of a run is never held: the human has just typed or said the request. Where the idle time cannot be
read (macOS, an X11 desktop without the idle monitor) nothing is held: the corner failsafe is still there.
SYRAX_HANDS_YIELD=0 turns it off.
"""

import os
import threading
import time
from typing import Callable, Optional

QUIET_S = 2.0   # the human has let go when nothing was pressed or moved for this long
WAIT_S = 8.0    # how long one step waits for that
MARGIN_S = 0.5  # input this close after SYRAX's own step is that step's own (the portal delivers it late)
RECENT_S = 120.0  # steps further apart than this are not one run
STEP_S = 0.25

_lock = threading.Lock()
_own_end = 0.0  # when SYRAX's own last typing or clicking step ended; 0 = none yet


class Yielded(RuntimeError):
    """The human is using the keyboard or mouse: the step was not done."""


def enabled() -> bool:
    return os.environ.get("SYRAX_HANDS_YIELD", "1").strip().lower() not in ("0", "false", "no", "off")


def reset() -> None:
    global _own_end
    with _lock:
        _own_end = 0.0


def done(now: Optional[float] = None) -> None:
    """SYRAX's own step ended now."""
    global _own_end
    with _lock:
        _own_end = time.time() if now is None else now


def human_since(idle: Optional[float], now: float, own_end: float) -> bool:
    """Input after SYRAX's own last step, given the idle time read at `now`."""
    if idle is None or not own_end or now - own_end > RECENT_S:
        return False
    return (now - idle) > own_end + MARGIN_S


def before(reader: Optional[Callable[[], Optional[float]]] = None, clock: Callable[[], float] = time.time,
           sleep: Callable[[float], None] = time.sleep) -> str:
    """Call before a typing or clicking step (blocking). "" when the step may go; a note when it waited for the
    human to let go; Yielded when the human is still busy after WAIT_S."""
    if not enabled():
        return ""
    if reader is None:
        from syrax.attention import read_idle_s as reader
    with _lock:
        own_end = _own_end
    start = clock()
    try:
        idle = reader()
    except Exception:
        return ""
    if not human_since(idle, start, own_end):
        return ""
    while True:
        now = clock()
        if idle is None or idle >= QUIET_S:
            return f" (Waited {now - start:.1f} s first: the human was using the keyboard or mouse.)"
        if now - start >= WAIT_S:
            raise Yielded("stopped: the human is using the keyboard or mouse, so SYRAX let go and this step was NOT "
                          f"done (waited {WAIT_S:.0f} s). Do not press on: tell the human what is left and go on when they say so")
        sleep(STEP_S)
        try:
            idle = reader()
        except Exception:
            idle = None
