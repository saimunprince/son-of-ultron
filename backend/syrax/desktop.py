"""SYRAX desktop control for the human's own session (GNOME/Linux or Windows).

One tool, many actions: open websites/files/apps in the human's desktop, volume,
media, screenshots, notifications, clipboard, file search, system info, lock.
Nothing destructive (no shutdown, no killing processes, no deleting files).

Linux talks to the session over the usual CLIs (xdg-open, gtk-launch, wpctl,
playerctl, notify-send, wl-copy, loginctl). Windows uses the shell
(os.startfile), Start Menu shortcuts, virtual media/volume keys, PIL for
screenshots and PowerShell for notifications and the clipboard. macOS uses
`open`, /Applications, osascript (volume, Music, notifications, lock),
screencapture and pbcopy/pbpaste.
"""

from __future__ import annotations

import asyncio
import base64
import configparser
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from app.config import config
from app.tool.base import BaseTool, ToolResult

from syrax import sysinfo

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
MAC_APP_DIRS = ["/Applications", "/System/Applications", "/System/Applications/Utilities", str(Path.home() / "Applications")]

APP_DIRS = [
    "/usr/share/applications",
    "/usr/local/share/applications",
    str(Path.home() / ".local/share/applications"),
    "/var/lib/snapd/desktop/applications",
    "/var/lib/flatpak/exports/share/applications",
    str(Path.home() / ".local/share/flatpak/exports/share/applications"),
]
WIN_START_MENUS = [
    os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Microsoft", "Windows", "Start Menu", "Programs"),
    os.path.join(os.environ.get("APPDATA", str(Path.home() / "AppData/Roaming")), "Microsoft", "Windows", "Start Menu", "Programs"),
]
WIN_SKIP_WORDS = ("uninstall", "readme", "release notes", "help", "documentation", "website")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".next", "vendor"}

# Windows virtual-key codes for the media/volume keys (keybd_event).
VK = {"mute": 0xAD, "vol_down": 0xAE, "vol_up": 0xAF, "next": 0xB0, "prev": 0xB1, "stop": 0xB2, "play_pause": 0xB3}


NO_MEDIA = "No media session is open: nothing is playing or paused in any app."


def local_clock(now=None) -> str:
    """This machine's local date, time and UTC offset, e.g. 'Wednesday 2026-10-28 15:18:05 (UTC+06:00)'."""
    import datetime as _dt

    t = (now or _dt.datetime.now()).astimezone()
    off = t.strftime("%z")
    return f"{t.strftime('%A %Y-%m-%d %H:%M:%S')} (UTC{off[:3]}:{off[3:]})"


def resolve_zone(place: str) -> Optional[str]:
    """An IANA zone for a zone name or a city in one ('Tokyo' -> 'Asia/Tokyo'), or None. Live 2026-11-01: asked the
    time in Tokyo, the brain did the zone arithmetic itself and was 11 hours off; the zone database knows."""
    import zoneinfo

    want = re.sub(r"\s+", "_", (place or "").strip()).lower()
    if not want:
        return None
    try:
        zones = sorted(zoneinfo.available_timezones())
    except Exception:
        return None
    for z in zones:
        if z.lower() == want:
            return z
    city = [z for z in zones if z.rsplit("/", 1)[-1].lower() == want and not z.startswith("Etc/")]
    return city[0] if city else None


def zone_clock(zone: str, now=None) -> str:
    """The date, time and offset in `zone` now (or at `now`), in local_clock's form."""
    import datetime as _dt
    import zoneinfo

    t = (now or _dt.datetime.now().astimezone()).astimezone(zoneinfo.ZoneInfo(zone))
    off = t.strftime("%z")
    return f"{t.strftime('%A %Y-%m-%d %H:%M:%S')} (UTC{off[:3]}:{off[3:]})"


def session_env() -> Dict[str, str]:
    """Environment that reaches the graphical session even from a service."""
    env = dict(os.environ)
    if WINDOWS:
        return env
    uid = os.getuid()
    runtime = env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
    if "WAYLAND_DISPLAY" not in env and os.path.exists(f"{runtime}/wayland-0"):
        env["WAYLAND_DISPLAY"] = "wayland-0"
    env.setdefault("DISPLAY", ":0")
    return env


async def _run(*args: str, timeout: float = 15, stdin: Optional[bytes] = None, detach: bool = False,
               extra_env: Optional[Dict[str, str]] = None, quiet: bool = False) -> tuple:
    """(exit code, stdout, stderr). quiet: the output is not read, for a program that leaves a child holding its
    pipes (wl-copy and xclip stay behind to serve the clipboard; reading their pipes waited for the timeout,
    found by the host check 2026-11-05)."""
    env = session_env()
    if extra_env:
        env.update(extra_env)
    if detach:
        kw = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
        await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, env=env, **kw,
        )
        return 0, "", ""
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if WINDOWS else {}
    pipe = asyncio.subprocess.DEVNULL if quiet else asyncio.subprocess.PIPE
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=pipe, stderr=pipe, env=env, **kw,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "", "timed out"
    return proc.returncode, (out or b"").decode(errors="replace").strip(), (err or b"").decode(errors="replace").strip()


async def _powershell(script: str, timeout: float = 15, extra_env: Optional[Dict[str, str]] = None) -> tuple:
    prelude = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8; "
    return await _run("powershell", "-NoProfile", "-NonInteractive", "-Command", prelude + script, timeout=timeout, extra_env=extra_env)


# Windows' own media sessions (Global System Media Transport Controls): which app plays what and whether it plays,
# read and driven through PowerShell's WinRT bridge, no package. Live 2026-10-25: "play some random music" opened a
# YouTube search page, "play it your self" pressed the play/pause key (a toggle: it pauses what plays) and said
# "Media play sent.", and the answers said "Media is playing" four times while the human said it was not.
# $env:SYRAX_MEDIA_CMD: "" reads only; play | pause | toggle | next | previous | stop act on the current session first.
# 2026-11-25 (Mark-LVII idea): seek moves the current session's position to $env:SYRAX_MEDIA_SEEK ("+30", "-10" relative,
# "80" absolute seconds) through TryChangePlaybackPositionAsync; the answer carries the position before and after
# (the timeline's last position plus the time since it was written while it plays), so the tool can prove the move.
MEDIA_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(5000) | Out-Null; $task.Result }
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime] | Out-Null
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$cmd = $env:SYRAX_MEDIA_CMD
$cur = $mgr.GetCurrentSession()
function Pos($s) { $tl = $s.GetTimelineProperties(); $p = $tl.Position.TotalSeconds; if ("$($s.GetPlaybackInfo().PlaybackStatus)" -eq 'Playing') { $p += ([DateTimeOffset]::Now - $tl.LastUpdatedTime).TotalSeconds }; [math]::Round($p, 1) }
$done = $null
$before = $null
if ($cur -and $cmd) {
  if ($cmd -eq 'seek') {
    $before = Pos $cur
    $s = $env:SYRAX_MEDIA_SEEK
    $t = if ($s -match '^[+-]') { $before + [double]$s } else { [double]$s }
    if ($t -lt 0) { $t = 0 }
    $op = $cur.TryChangePlaybackPositionAsync([long]($t * 10000000))
  } else {
    $op = switch ($cmd) { 'play' { $cur.TryPlayAsync() } 'pause' { $cur.TryPauseAsync() } 'toggle' { $cur.TryTogglePlayPauseAsync() } 'next' { $cur.TrySkipNextAsync() } 'previous' { $cur.TrySkipPreviousAsync() } 'stop' { $cur.TryStopAsync() } }
  }
  $done = Await $op ([bool])
  Start-Sleep -Milliseconds 900
}
$out = @()
foreach ($x in $mgr.GetSessions()) {
  $p = Await ($x.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
  $out += [pscustomobject]@{ app = $x.SourceAppUserModelId; status = "$($x.GetPlaybackInfo().PlaybackStatus)"; title = $p.Title }
}
$after = if ($cur -and $cmd -eq 'seek') { Pos $cur } else { $null }
[pscustomobject]@{ current = $(if ($cur) { $cur.SourceAppUserModelId } else { $null }); done = $done; before = $before; position = $after; sessions = $out } | ConvertTo-Json -Depth 4 -Compress
"""
MEDIA_COMMANDS = {"play": "play", "pause": "pause", "toggle": "toggle", "next": "next", "previous": "previous", "prev": "previous",
                  "stop": "stop"}
# live 2026-10-26: asked what plays, the brain called media "get" first, the word volume and dark_mode take
MEDIA_READS = ("status", "", "get", "state", "now", "current", "info", "what")
MEDIA_KEYS = {"play": "play_pause", "pause": "play_pause", "toggle": "play_pause", "next": "next", "previous": "prev", "prev": "prev",
              "stop": "stop"}


def media_app(app_id: object) -> str:
    """A session's app as a person names it: "Chrome", "Spotify", "Microsoft.ZuneMusic" (the package, not its id)."""
    name = str(app_id or "").split("!")[0]
    name = re.sub(r"_[a-z0-9]{13}$", "", name)  # a store package's publisher hash
    name = re.sub(r"(?i)\.exe$", "", name)
    return name[:40] or "an app"


def media_report(data: dict) -> str:
    """Every media session Windows knows, as the tool's answer: "Playing: 'Sajde' in Chrome." (a title that looks
    private is not written down, presence.redact); "Playing: " opens a session that plays (agent.py PLAYING_READ)."""
    from syrax import presence

    sessions = [x for x in (data.get("sessions") or []) if isinstance(x, dict)]
    if not sessions:
        return NO_MEDIA
    parts = []
    for x in sessions:
        title = presence.redact(str(x.get("title") or "")) or "an untitled item"
        parts.append(f"{str(x.get('status') or 'Unknown')}: '{title}' in {media_app(x.get('app'))}")
    return "; ".join(parts) + "."


def front_read() -> tuple:
    """One read of the window in front: (front_window's words, its title when it is SYRAX's own (winctl.is_own) else "")."""
    if not WINDOWS:
        return _gnome_front_read()
    try:
        from syrax import presence, winctl

        w = winctl.foreground()
    except Exception:
        return None, ""
    if not w:
        return "", ""
    title = presence.redact(str(w.get("title") or "")) or "an untitled window"
    return f"'{title}' ({w.get('process') or 'unknown program'})", (title if winctl.is_own(w) else "")


def front_window() -> Optional[str]:
    """"'Title' (Program.exe)" of the window in front; "" when nothing is; None when it cannot be read (or off Windows).
    A title that looks private is not written down (presence.redact)."""
    return front_read()[0]


def own_front_refusal(title: str) -> str:
    """Keys, text and clicks are refused while SYRAX's own window is in front. Live 2026-10-25 all 12 desktop calls ran
    with "SYRAX - Google Chrome" in front: "hello" and Enter went into SYRAX's own chat, the php2shell text was typed
    into it twice, and alt+f4 for Notepad was pressed at SYRAX's own window."""
    return (f"the window in front is SYRAX's own ({title}): bring the target to the front first with desktop window focus "
            "<part of its title> or launch_app, then try again")


def in_front() -> str:
    """" In front now: 'Title' (Program.exe)." after a hands action, so the answer can say where the keys and clicks
    landed. Live 2026-10-25: "Typed 5 characters into the focused window.", Enter, and the answer "Message sent to
    bro bhi on Telegram." "" when unreadable."""
    w = front_window()
    if w is None:
        return ""
    return f" In front now: {w}." if w else " Nothing is in front now."


# Idea from Mark-LVII, 2026-11-26: after a click, keys or typed text, say whether the screen visibly changed, as
# evidence. "Left-clicked at 412,630." only said the mouse went down; whether Save did anything was never seen. One small
# grayscale glance before the action and one a moment after it (SCREEN_WAIT_S) are compared. A pixel counts when its gray
# moved more than SCREEN_PIXEL_DELTA (of 255); the screen "changed" when at least SCREEN_CHANGED_MIN of the pixels did.
# 0.5 %: at 256x144 a blinking text cursor or a ticking clock is a handful of pixels (well under 0.1 %), a dialog, a menu
# or a new page is many percent. A change smaller than that (a checkbox can be one) is named "a tiny spot", not hidden.
# No glance (no display, the Wayland portal not allowed, an error, tests) adds nothing and never fails the action. Each
# glance is cut at SCREEN_GLANCE_S, so the check adds at most SCREEN_GLANCE_S * 2 + SCREEN_WAIT_S (about 2.5 s).
SCREEN_WAIT_S = float(os.getenv("SYRAX_SCREEN_WAIT_S") or 0.5)
SCREEN_GLANCE_S = 1.0
SCREEN_SIZE = (256, 144)
SCREEN_PIXEL_DELTA = 32
SCREEN_CHANGED_MIN = 0.005
SCREEN_UNCHANGED_LINE = "Nothing on the screen changed after this"
_PORTAL_ALLOWED: Optional[bool] = None  # GNOME's portal answers without asking the human (permission store), per process


def _portal_allowed() -> bool:
    """Whether GNOME's Screenshot portal may be used for a glance: only when it will not ask the human (a dialog popping
    up before a click would take the click). True once the permission store says yes for host apps, or a portal
    screenshot worked in this process (_do_screenshot)."""
    global _PORTAL_ALLOWED
    if _PORTAL_ALLOWED is None:
        _PORTAL_ALLOWED = False
        # default off (2026-11-26): on GNOME a portal capture may flash the screen or play the shutter sound on every
        # click; SYRAX_SCREEN_PORTAL=1 turns it on
        if os.getenv("SYRAX_SCREEN_PORTAL", "0") == "1" and shutil.which("gdbus"):
            try:
                r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.impl.portal.PermissionStore",
                                    "--object-path", "/org/freedesktop/impl/portal/PermissionStore", "--method",
                                    "org.freedesktop.impl.portal.PermissionStore.Lookup", "screenshot", "screenshot"],
                                   capture_output=True, text=True, timeout=3)
                _PORTAL_ALLOWED = "'': ['yes']" in r.stdout
            except (OSError, subprocess.SubprocessError):
                pass
    return _PORTAL_ALLOWED


def _small_gray(img):
    return img.convert("L").resize(SCREEN_SIZE, reducing_gap=2.0)


def _glance_file(fn) -> object:
    """Run `fn(path)` to write a screenshot into a temporary file, and read it small and gray."""
    import tempfile

    from PIL import Image

    fd, tmp = tempfile.mkstemp(prefix="syrax-glance-", suffix=".png")
    os.close(fd)
    try:
        fn(tmp)
        with Image.open(tmp) as img:
            return _small_gray(img)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def glance(timeout: float = SCREEN_GLANCE_S) -> Optional[object]:
    """The screen now, as a small grayscale PIL image (SCREEN_SIZE), through the capture SYRAX already uses on this
    system: Pillow's ImageGrab on Windows and on X11, screencapture on macOS, grim/spectacle/scrot on other Linux
    desktops, and GNOME's Screenshot portal on Wayland when it will not ask (_portal_allowed). Without any of them
    (GNOME Wayland with the portal off) a Fingerprint of the accessibility tree and the window in front (tree_glance)
    stands in, compared by tree_change. None when the screen cannot be read; never raises. Never in tests: SYRAX_NO_REAL_INPUT=1 reads nothing."""
    if os.getenv("SYRAX_NO_REAL_INPUT") == "1" or os.getenv("SYRAX_SCREEN_CHECK", "1") == "0":
        return None
    try:
        from PIL import Image, ImageGrab

        def run(*args):
            subprocess.run(args, capture_output=True, timeout=timeout, check=True)

        if WINDOWS:
            return _small_gray(ImageGrab.grab(all_screens=True))
        if MACOS:
            return _glance_file(lambda p: run("screencapture", "-x", p))
        if _x11():
            return _small_gray(ImageGrab.grab())
        for tool, args in (("grim", ()), ("spectacle", ("-b", "-n", "-f", "-o")), ("scrot", ("-o",))):
            if shutil.which(tool):
                try:
                    return _glance_file(lambda p: run(tool, *args, p))
                except (OSError, subprocess.SubprocessError, ValueError):
                    continue
        if _portal_allowed():
            got = _portal_screenshot(timeout=timeout)
            try:
                with Image.open(got) as img:
                    return _small_gray(img)
            finally:
                os.remove(got)  # the portal saves into ~/Pictures: a glance leaves nothing there
        return tree_glance(timeout)
    except Exception:
        return None


# GNOME Wayland without the portal (it flashes, so it is off unless SYRAX_SCREEN_PORTAL=1, 2026-11-26) read no pixels,
# and the screen check said nothing on Linux. Tested on this PC (2026-11-26): wmctrl/xdotool are not installed and see
# no Wayland windows anyway; org.gnome.Shell.Introspect.GetWindows answers "GetWindows is not allowed"; SYRAX's focus
# extension (gnomefocus) answers the focused window's title and class; the AT-SPI accessibility bus answers through the
# system python3's PyGObject (the venv has none) in about 0.2 s, read-only, without a flash: every app's windows and
# titles, GNOME Shell's own tree (a notification banner, a menu, the overview, a dialog change its shape) and the tree of
# the active window (rich for GTK apps; Chrome and VS Code show only their frame without accessibility turned on). So a
# Fingerprint of hashes (no title or text is kept) stands in for the glance. It is coarse: a change it sees is a real
# change, but a change it misses (pixels inside a window that exposes no tree) is common, so a Fingerprint that did not
# move never says SCREEN_UNCHANGED_LINE (claims.SCREEN_UNCHANGED would turn the act into "no outcome" on weak evidence).
# A part that could not be read, or was cut short, is not compared: unknown is never "unchanged".
TREE_WHAT = {
    "focus": "the window in front changed",
    "windows": "a window opened, closed, changed its title or took the focus",
    "front": "the contents of the window in front changed",
    "shell": "a GNOME menu, dialog, notification or the overview appeared or went away",
}
TREE_NO_CHANGE_LINE = ("No change was seen in the windows, the focus or the accessibility tree after this (the pixels were "
                       "not read, so a change drawn inside a window can be missed).")


class Fingerprint:
    """A flash-free stand-in for a glance on GNOME Wayland: {part: hash} of the parts that were read whole."""

    def __init__(self, parts: Dict[str, str]):
        self.parts = dict(parts)

    def __repr__(self) -> str:
        return f"Fingerprint({sorted(self.parts)})"


def _tree_parts(timeout: float) -> Dict[str, str]:
    """The accessibility tree's hashes from _atspi_glance.py (system python3), only the parts read whole; {} when the
    helper or the accessibility bus is missing, or it failed or ran out of time."""
    from syrax import linuxinput

    if not Path(linuxinput.SYSTEM_PY).exists():
        return {}
    budget = max(0.2, min(0.7, timeout - 0.3))
    try:
        r = subprocess.run([linuxinput.SYSTEM_PY, str(Path(__file__).with_name("_atspi_glance.py")), f"{budget:.2f}"],
                           capture_output=True, text=True, timeout=timeout)
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {}
    if not isinstance(out, dict) or not out.get("ok") or not isinstance(out.get("parts"), dict):
        return {}
    got = {}
    for name, value in out["parts"].items():
        if name in TREE_WHAT and isinstance(value, list) and len(value) == 2 and value[1] is True and value[0]:
            got[name] = str(value[0])
    return got


def tree_glance(timeout: float = SCREEN_GLANCE_S) -> Optional[Fingerprint]:
    """A Fingerprint of the screen on Linux without pixels: the focused window from SYRAX's focus extension
    (gnomefocus) and the AT-SPI tree (_tree_parts). None when neither could be read, or SYRAX_SCREEN_TREE=0."""
    if WINDOWS or MACOS or os.getenv("SYRAX_SCREEN_TREE", "1") == "0" or os.getenv("SYRAX_NO_REAL_INPUT") == "1":
        return None
    import hashlib

    from syrax import gnomefocus

    parts: Dict[str, str] = {}
    try:
        w = gnomefocus.read()
    except Exception:
        w = None
    if w is not None:  # {} (nothing in front) is a state too
        parts["focus"] = hashlib.sha1(json.dumps(w, sort_keys=True).encode()).hexdigest()
    parts.update(_tree_parts(timeout))
    return Fingerprint(parts) if parts else None


def tree_change(before, after) -> Optional[List[str]]:
    """The parts (TREE_WHAT) that differ between two Fingerprints, [] when every part both read is the same; None when
    either is missing or not a Fingerprint, or they share no part."""
    if not isinstance(before, Fingerprint) or not isinstance(after, Fingerprint):
        return None
    both = [k for k in TREE_WHAT if k in before.parts and k in after.parts]
    if not both:
        return None
    return [k for k in both if before.parts[k] != after.parts[k]]


def tree_change_note(changed: Optional[List[str]]) -> str:
    """" The screen changed: ... (seen in the accessibility tree ...)." for parts from tree_change; a no-change line
    that is never SCREEN_UNCHANGED_LINE for []; "" when nothing was compared."""
    if changed is None:
        return ""
    if not changed:
        return f" {TREE_NO_CHANGE_LINE}"
    return f" The screen changed: {'; '.join(TREE_WHAT[k] for k in changed)} (seen in the accessibility tree, without a screenshot)."


def screen_change(before, after) -> Optional[float]:
    """The share of the screen (0..1) whose gray moved more than SCREEN_PIXEL_DELTA between two glances; None when
    either is missing or they cannot be compared."""
    if before is None or after is None or getattr(before, "size", None) != getattr(after, "size", 0):
        return None  # Pillow's difference would compare only the overlap of two sizes
    try:
        from PIL import ImageChops

        moved = ImageChops.difference(before, after).point(lambda v: 255 if v > SCREEN_PIXEL_DELTA else 0)
        return moved.histogram()[255] / float(before.size[0] * before.size[1])
    except Exception:
        return None


def screen_change_note(share: Optional[float]) -> str:
    """" The screen changed (N% of it)." / " Nothing on the screen changed after this." for a share from screen_change;
    "" when nothing was compared."""
    if share is None:
        return ""
    if share >= SCREEN_CHANGED_MIN:
        pct = share * 100
        return f" The screen changed ({pct:.0f}% of it)." if pct >= 10 else f" The screen changed ({pct:.1f}% of it)."
    if share > 0:
        return (f" {SCREEN_UNCHANGED_LINE}, beyond a tiny spot (under {SCREEN_CHANGED_MIN * 100:g}% of it, as small as a "
                "cursor, a clock or a checkbox).")
    return f" {SCREEN_UNCHANGED_LINE}."


def _press_keys(*names: str, times: int = 1) -> None:
    """Tap virtual keys in the human's session (Windows only)."""
    import ctypes
    user32 = ctypes.windll.user32
    for _ in range(times):
        for n in names:
            user32.keybd_event(VK[n], 0, 0, 0)
            user32.keybd_event(VK[n], 0, 2, 0)  # KEYEVENTF_KEYUP


async def _osascript(*lines: str, timeout: float = 15) -> tuple:
    args: List[str] = []
    for ln in lines:
        args += ["-e", ln]
    return await _run("osascript", *args, timeout=timeout)


def _as_str(text: str) -> str:
    """Quote text for AppleScript."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _mac_installed_apps() -> List[dict]:
    apps, seen = [], set()
    for d in MAC_APP_DIRS:
        for path in glob.glob(os.path.join(d, "*.app")):
            name = Path(path).stem
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            apps.append({"id": path, "name": name, "generic": "", "keywords": "", "exec": ""})
    return apps


def installed_apps() -> List[dict]:
    if WINDOWS:
        return _win_installed_apps()
    if MACOS:
        return _mac_installed_apps()
    apps, seen = [], set()
    for d in APP_DIRS:
        for path in glob.glob(f"{d}/*.desktop"):
            desktop_id = os.path.basename(path)
            if desktop_id in seen:
                continue
            cp = configparser.RawConfigParser(strict=False, interpolation=None)
            try:
                cp.read(path, encoding="utf-8")
                e = cp["Desktop Entry"]
            except Exception:
                continue
            if e.get("NoDisplay", "false").lower() == "true" or e.get("Type", "Application") != "Application":
                continue
            seen.add(desktop_id)
            apps.append({
                "id": desktop_id,
                "name": e.get("Name", desktop_id),
                "generic": e.get("GenericName", ""),
                "keywords": e.get("Keywords", ""),
                "exec": e.get("Exec", "").split(" ")[0],
            })
    return apps


def _win_installed_apps() -> List[dict]:
    """Start Menu shortcuts (.lnk), which is what the Start search shows too, then the Start apps that have no
    shortcut on disk (Microsoft Store apps, _win_start_apps)."""
    apps, seen = [], set()
    for root in WIN_START_MENUS:
        for path in glob.glob(os.path.join(root, "**", "*.lnk"), recursive=True):
            name = Path(path).stem
            key = name.lower()
            if key in seen or any(w in key for w in WIN_SKIP_WORDS):
                continue
            seen.add(key)
            folder = Path(path).parent.name if Path(path).parent != Path(root) else ""
            apps.append({"id": path, "name": name, "generic": folder, "keywords": "", "exec": ""})
    for a in _win_start_apps():
        key = a["name"].lower()
        if key in seen or any(w in key for w in WIN_SKIP_WORDS):
            continue
        seen.add(key)
        apps.append(a)
    return apps


APPS_FOLDER = "shell:AppsFolder\\"
START_APPS_TTL_S = 600.0
_start_apps: Dict[str, object] = {"at": float("-inf"), "apps": []}  # never read yet


def _win_start_apps(now: Optional[float] = None) -> List[dict]:
    """The Start apps Windows lists that are not a shortcut file: Microsoft Store apps (WhatsApp, Spotify or Netflix
    from the Store), from Get-StartApps, launched through shell:AppsFolder\\<AppID>. Live 2026-10-25: Prince asked for
    WhatsApp, launch_app found no shortcut, and SYRAX answered that WhatsApp was not installed; it was
    (5319275A.WhatsAppDesktop). An AppID that is a path is a shortcut the .lnk scan has, or a document. Read once every
    START_APPS_TTL_S; nothing when PowerShell does not answer."""
    now = time.time() if now is None else now
    if now - float(_start_apps["at"]) < START_APPS_TTL_S:
        return list(_start_apps["apps"])  # type: ignore[arg-type]
    apps: List[dict] = []
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                            "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                           capture_output=True, timeout=20)
        rows = json.loads(p.stdout.decode("utf-8", errors="replace").strip() or "[]")
        for r in [rows] if isinstance(rows, dict) else rows:
            name, appid = str(r.get("Name") or "").strip(), str(r.get("AppID") or "").strip()
            if not name or not appid or "\\" in appid or "/" in appid or re.search(r"(?i)\.(exe|lnk|url|chm|txt|pdf|html?|msc)$", appid):
                continue
            apps.append({"id": APPS_FOLDER + appid, "name": name, "generic": "", "keywords": "", "exec": ""})
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        apps = []
    _start_apps.update(at=now, apps=apps)
    return list(apps)


ALIASES = {
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "chrome": "google chrome", "google": "google chrome",
    "file manager": "files", "explorer": "files", "nautilus": "files",
    "whatsapp": "whatsapp web", "settings": "settings", "terminal": "terminal",
}
# Windows: things the Start Menu has no shortcut for but every machine can run.
WIN_BUILTINS = {
    "files": "explorer.exe", "file manager": "explorer.exe", "explorer": "explorer.exe",
    "settings": "ms-settings:", "terminal": "wt.exe", "notepad": "notepad.exe", "calculator": "calc.exe",
    "calc": "calc.exe", "paint": "mspaint.exe", "task manager": "taskmgr.exe", "cmd": "cmd.exe",
    "powershell": "powershell.exe", "edge": "msedge.exe", "microsoft edge": "msedge.exe", "camera": "microsoft.windows.camera:",
}


# Mark-LVII idea (2026-11-25, reimplemented): a launch is proven by a new process, not by the launcher's exit code.
# gtk-launch returns 0 even when the app dies at once, and "Launched X." was then a claim nothing had checked.
LAUNCH_WAIT_S = 8.0
_LAUNCH_SKIP = {"env", "sh", "bash", "flatpak", "snap", "run", "gtk-launch", "python", "python3", "java"}


def launch_keys(app: dict) -> set:
    """Lower-case words a process of `app` is expected to carry in its name or command line."""
    keys = set()
    exe = os.path.basename(str(app.get("exec") or "")).lower()
    if exe and exe not in _LAUNCH_SKIP:
        keys.add(exe)
    stem = str(app.get("id") or "").rsplit("/", 1)[-1].removesuffix(".desktop").lower()
    if stem:
        keys.add(stem)  # flatpak / reverse-DNS ids appear in the command line
        last = stem.rsplit(".", 1)[-1]
        if len(last) >= 4:
            keys.add(last)
    name = re.sub(r"[^a-z0-9]", "", str(app.get("name") or "").lower())
    if len(name) >= 4:
        keys.add(name)
    return {k for k in keys if len(k) >= 3}


def _process_table() -> Dict[int, str]:
    """{pid: "name cmdline"} in lower case; empty when processes cannot be read."""
    try:
        import psutil
    except ImportError:
        return {}
    table: Dict[int, str] = {}
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            info = p.info
            table[info["pid"]] = f"{info.get('name') or ''} {' '.join(info.get('cmdline') or [])}".lower()
        except Exception:  # noqa: BLE001 - a process may vanish while read
            continue
    return table


def _matches(text: str, keys: set) -> bool:
    return any(k in text for k in keys)


async def verify_launch(name: str, keys: set, before: Dict[int, str], wait: float = LAUNCH_WAIT_S) -> str:
    """The launch result, checked: a new matching process, an app that was already running, or not verified."""
    if not keys or not before:
        return f"Launched {name}."
    deadline = time.monotonic() + wait
    while True:
        now = _process_table()
        if any(_matches(t, keys) for pid, t in now.items() if pid not in before):
            return f"Launched {name}: it is running now."
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.5)
    if any(_matches(t, keys) for t in before.values()):
        return f"{name} was already running; it was asked to open again (a window may have come forward)."
    return (f"Asked to launch {name}, but no {name} process appeared within {wait:g} seconds: not verified. "
            f"Check with a screenshot or the window list before saying it is open.")


def match_app(query: str, apps: Optional[List[dict]] = None) -> Optional[dict]:
    q = " ".join(query.lower().split())
    if not q:
        return None
    apps = apps if apps is not None else installed_apps()
    if ALIASES.get(q, q) != q:
        # an alias first ("whatsapp" is "whatsapp web" where the web app is installed), then the words as said:
        # live 2026-10-25, Windows has the WhatsApp Store app and no "WhatsApp Web"
        return _match_app(ALIASES[q], apps) or _match_app(q, apps)
    return _match_app(q, apps)


def _match_app(q: str, apps: List[dict]) -> Optional[dict]:
    qwords = q.split()
    best, best_score = None, 0
    for a in apps:
        name = a["name"].lower()
        nwords = set(re.findall(r"[\w+]+", name))
        keywords = {k.strip().lower() for k in a["keywords"].split(";") if k.strip()}
        hay = f"{name} {a['generic'].lower()} {' '.join(keywords)} {a['id'].lower()} {os.path.basename(a['exec']).lower()}"
        if q == name:
            score = 100
        elif name.startswith(q):
            score = 80
        elif all(w in nwords for w in qwords):
            score = 70
        elif q in name:
            score = 60
        elif q.replace(" ", "") in keywords:
            score = 50
        elif q in hay or all(w in hay for w in qwords):
            score = 40
        else:
            continue
        # Android (Waydroid) and site-app shortcuts lose to real desktop apps
        if a["id"].startswith("waydroid.") and "android" not in q:
            score -= 45
        if score > best_score:
            best, best_score = a, score
    return best


def _win_builtin(query: str) -> Optional[str]:
    q = " ".join(query.lower().split())
    return WIN_BUILTINS.get(q) or WIN_BUILTINS.get(ALIASES.get(q, ""))


def _looks_like_url(t: str) -> bool:
    return bool(re.match(r"^(https?://|www\.)", t) or re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", t))


VOLUME_STEP = re.compile(r"^(\+|-|up|down)\s*(?:by\s*)?(\d{1,3})$")  # "+30", "-20", "up 30", "down by 15"
VOLUME_READ = re.compile(r"Volume (\d+)%( \(muted\))?\.")
# 2026-11-25 (Mark-LVII idea): media "seek +30" / "seek -10" moves by seconds, "seek 1:20" / "seek 80" goes to a place
SEEK = re.compile(r"^seek\s*(?:to\s*)?([+-])?\s*((?:\d+:)?(?:\d+:)?\d+(?:\.\d+)?)\s*s?$")
# hotkey "ctrl+tab x3" or "down*5": the same keys several times (Mark-LVII idea, 2026-11-25), capped so a typo is not
# a key storm; the gap lets the app take each press as its own
HOTKEY_REPEAT = re.compile(r"^(.*?\S)\s*(?:\*|\sx)\s*(\d+)$", re.I)
HOTKEY_MAX_TIMES = 20
HOTKEY_GAP = 0.08
SEEK_SETTLE = 0.3  # the player writes its new position a moment after a seek


def _float(text: object) -> Optional[float]:
    try:
        return float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None


def parse_seek(value: str) -> tuple:
    """media "seek +30" -> ("+", 30.0), "seek -10" -> ("-", 10.0), "seek 1:20" -> ("", 80.0). ValueError otherwise."""
    m = SEEK.match(" ".join(str(value or "").lower().split()))
    if not m:
        raise ValueError("seek needs seconds or a time: 'seek +30' (forward), 'seek -10' (back), 'seek 1:20' or "
                         "'seek 80' (to that place).")
    secs = 0.0
    for part in m.group(2).split(":"):
        secs = secs * 60 + float(part)
    return m.group(1) or "", secs


def clock(secs: Optional[float]) -> str:
    """83.4 -> "1:23", 3725 -> "1:02:05": a position as a player shows it."""
    s = max(0, int(round(float(secs or 0))))
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"


def seek_report(sign: str, secs: float, before: Optional[float], after: Optional[float], where: str = "") -> str:
    """"Seeked +30s: position 1:20 -> 1:50." (undo.py reads the "position A -> B" to go back)."""
    asked = f"{sign}{secs:g}s" if sign else f"to {clock(secs)}"
    where = f" in {where}" if where else ""
    if after is None:
        return f"Seek {asked} sent{where}; the position could not be read back."
    if before is None:
        return f"Seeked {asked}{where}: position now {clock(after)}."
    return f"Seeked {asked}{where}: position {clock(before)} -> {clock(after)}."


def hotkey_repeat(value: str) -> tuple:
    """"ctrl+tab x3" / "down*5" -> ("ctrl+tab", 3); a plain combination is pressed once. ValueError past the cap."""
    v = str(value or "").strip()
    m = HOTKEY_REPEAT.match(v)
    if not m:
        return v, 1
    times = int(m.group(2))
    if not 1 <= times <= HOTKEY_MAX_TIMES:
        raise ValueError(f"hotkey repeats 1 to {HOTKEY_MAX_TIMES} times (e.g. 'ctrl+tab x3' or 'down*5'), not {times}.")
    return m.group(1).strip(), times


def _press_times(fn, spec: str, times: int) -> str:
    """The hands backend's hotkey `times` times with HOTKEY_GAP between; a failure part-way says how many went out."""
    for i in range(times):
        try:
            fn(spec)
        except Exception as e:
            if not i:
                raise
            raise RuntimeError(f"{e} (after {i} of {times} presses of {spec.lower()})") from e
        if i < times - 1:
            time.sleep(HOTKEY_GAP)
    return f"Pressed {spec.lower()} {times} times."


class DesktopControl(BaseTool):
    name: str = "desktop"
    description: str = (
        "Control the human's own computer (GNOME/Linux, Windows or macOS). Use this when they want something to happen "
        "on THEIR screen: open a website in their browser, open a file/folder/app, set volume, "
        "play/pause music, take a screenshot, show a notification, read/write the clipboard, find "
        "files, check battery/CPU/RAM/disk and the time (here or in another city: system_info with that city as target), lock the screen. Whether an app is installed: list_apps with its name "
        "(on Windows Microsoft Store apps such as WhatsApp included), never a file search. On Windows also: type text into the focused window "
        "(type_text), press keys (hotkey, e.g. ctrl+c, alt+tab), click at screen pixels (click) or on what the screen shows by its words (click_text: a button, menu, tab, link or text; find_text only says where it is), switch dark mode "
        "(dark_mode) and turn the display off (display_off); the human stops typing and clicking by moving the "
        "mouse to the top-left corner, and SYRAX waits or lets go when the human uses the keyboard or mouse between its steps."
        " When the human asks for a dry run, each step is refused with what it would have been: list the steps, do nothing. To delete the human's own files, use trash: it goes to the Recycle Bin and can be restored. camera takes one photo with the webcam when the human asks to be seen; you see the photo. view shows you an image or a video file (target: its path; a file the human dropped or pasted is in uploads): you see the picture, or six frames of the video. phone uses the human's Android phone (connected over adb, its apps already signed in, WhatsApp too) the way a human does: value status, screen (you see a picture), ui (what the screen shows and where, with x,y), tap (target: the words on it, e.g. Send, or 'x,y' in the picture's pixels), type (target: the text; English letters only), key (target: back, home, recents, enter, delete...), swipe (target: up, down, left, right), open (target: an app name or a link, e.g. https://wa.me/8801XXXXXXXXX?text=Hi opens that WhatsApp chat with the text written). Read the screen again after every step to see what happened. (Use the browser_* tools only when YOU need to read or operate a web page.)"
    )
    parameters: dict = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "open", "launch_app", "list_apps", "volume", "media", "screenshot",
                    "notify", "clipboard_get", "clipboard_set", "find_files", "system_info", "lock_screen", "window",
                    "type_text", "hotkey", "click", "click_text", "find_text", "dark_mode", "display_off", "trash", "untrash", "camera", "phone", "view",
                ],
            },
            "target": {"type": "string", "description": "open: URL, file or folder. launch_app/list_apps: app name (Store apps included). find_files: name pattern. system_info: a city or time zone (Tokyo, Europe/London) to also read the time there. click: 'x,y' screen pixels. click_text/find_text: the words on the control or the screen, e.g. Save. trash: the file or folder to move to the Recycle Bin. untrash: the original path of a trashed file, to put it back (Linux)."},
            "value": {"type": "string", "description": "volume: 0-100, 'up', 'down', '+N' or '-N' (by N points, e.g. +30), 'mute', 'unmute', 'get'. media: status (what plays in which app), play, pause, toggle, next, previous, stop, 'seek +30' / 'seek -10' (seconds) or 'seek 1:20' (to that place); each answer says what plays after it. notify/clipboard_set: text. window: list, focus, minimize, maximize, restore, left, right (target = part of the window title). type_text: the text. hotkey: keys joined by +, e.g. ctrl+shift+s; 'ctrl+tab x3' or 'down*5' presses it that many times (max 20). click: left, right, middle or double. dark_mode: on, off or get. phone: status, screen, ui, tap, type, key, swipe or open."},
            "folder": {"type": "string", "description": "find_files: folder to search (default: home)."},
        },
        "required": ["action"],
    }

    async def execute(self, action: str, target: str = "", value: str = "", folder: str = "") -> ToolResult:
        handler = getattr(self, f"_do_{action}", None)
        if handler is None:
            return ToolResult(error=f"Unknown desktop action '{action}'.")
        try:
            return await handler(target=(target or "").strip(), value=(value or "").strip(), folder=(folder or "").strip())
        except Exception as e:
            return ToolResult(error=f"desktop {action} failed: {e}")

    # ——— actions ———
    async def _do_view(self, target: str, **_) -> ToolResult:
        """An image or a video file, shown to the brain (2026-11-04: the human could drop a picture but SYRAX never saw it)."""
        if not target:
            return ToolResult(error="view needs the path of an image or a video.")
        path = Path(os.path.expanduser(target))
        if not path.is_absolute():
            path = Path(config.workspace_root) / path
        if not path.is_file():
            return ToolResult(error=f"No file at {path}.")
        kind = media_kind(path)
        if kind == "image":
            data, size = await asyncio.to_thread(image_for_brain, path.read_bytes())
            return ToolResult(output=f"Showing the image {path.name} ({size[0]}x{size[1]}).", base64_image=data)
        if kind == "video":
            try:
                data, note = await video_for_brain(path)
            except RuntimeError as e:
                return ToolResult(error=str(e))
            return ToolResult(output=f"Showing six frames of the video {path.name}, left to right, top to bottom: {note}.",
                              base64_image=data)
        return ToolResult(error=f"{path.name} is not an image or a video SYRAX can show.")

    async def _do_phone(self, target: str, value: str, **_) -> ToolResult:
        from syrax import android

        cmd, target = phone_args(value, target)
        try:
            if cmd == "status":
                return ToolResult(output=await android.describe())
            if cmd == "screen":
                path, data = await android.screenshot(Path(config.workspace_root) / "screenshots")
                return ToolResult(output=f"Phone screen saved to {path}. Positions in this picture are what tap takes.",
                                  base64_image=data)
            if cmd == "ui":
                return ToolResult(output=android.render_ui(await android.ui()))
            if cmd == "tap":
                return ToolResult(output=await android.tap(target))
            if cmd == "type":
                return ToolResult(output=await android.type_text(target))
            if cmd == "key":
                return ToolResult(output=await android.key(target))
            if cmd == "swipe":
                return ToolResult(output=await android.swipe(target))
            if cmd == "open":
                return ToolResult(output=await android.open_app(target))
        except android.PhoneError as e:
            return ToolResult(error=str(e))
        return ToolResult(error=f"Unknown phone command '{value}': value is one of status, screen, ui, tap, type, key, "
                                "swipe or open, and target is what it acts on (tap: the words on the button or 'x,y'; "
                                "open: an app name or a link).")

    async def _do_open(self, target: str, **_) -> ToolResult:
        if not target:
            return ToolResult(error="open needs a target (URL, file or folder).")
        t = os.path.expanduser(target)
        if t.lower().startswith("file://"):
            # quality case browser_read, 2026-11-01: "file:///…/page.html" was "not a URL, an existing path or an app"
            from urllib.parse import urlparse
            from urllib.request import url2pathname

            u = urlparse(t)  # Windows test run 2026-11-05: "/C:/x/page%20one.html" is no path there; url2pathname makes it C:\x\page one.html
            local = url2pathname(u.path)  # POSIX: unquote; Windows: C:\\...
            if WINDOWS and u.netloc and u.netloc != "localhost":
                local = "\\\\" + u.netloc + local  # file://server/share/x
            if os.path.exists(local):
                t = local
        if _looks_like_url(t) and not os.path.exists(t):
            if not t.startswith("http"):
                t = "https://" + t
        elif not os.path.exists(t):
            app = match_app(target)
            if app or (WINDOWS and _win_builtin(target)):
                return await self._do_launch_app(target=target)
            return ToolResult(error=f"Nothing to open: '{target}' is not a URL, an existing path or an installed app.")
        if WINDOWS:
            os.startfile(t)  # the shell's own "open" verb
        elif MACOS:
            await _run("open", t)
        else:
            await _run("xdg-open", t, detach=True)
        return ToolResult(output=f"Opened {t} on the desktop.")

    async def _do_launch_app(self, target: str, **_) -> ToolResult:
        if WINDOWS:
            return await self._win_launch_app(target)
        if MACOS:
            app = match_app(target)
            if app:
                code, _, err = await _run("open", "-a", app["id"])
                return ToolResult(output=f"Launched {app['name']}.") if code == 0 else ToolResult(error=err or "launch failed")
            code, _, err = await _run("open", "-a", target)  # let LaunchServices try the raw name
            return ToolResult(output=f"Launched {target}.") if code == 0 else ToolResult(error=f"No installed app matches '{target}'. Try list_apps.")
        app = match_app(target)
        if not app:
            return ToolResult(error=f"No installed app matches '{target}'. Try list_apps.")
        keys = launch_keys(app)
        before = _process_table()
        code, _, err = await _run("gtk-launch", app["id"].removesuffix(".desktop"), timeout=10)
        if code != 0:
            exe = shutil.which(app["exec"]) if app["exec"] else None
            if not exe:
                return ToolResult(error=f"Could not launch {app['name']}: {err or code}")
            await _run(exe, detach=True)
        return ToolResult(output=await verify_launch(app["name"], keys, before))

    async def _win_launch_app(self, target: str) -> ToolResult:
        builtin = _win_builtin(target)
        if builtin:
            os.startfile(builtin)
            return ToolResult(output=f"Launched {target}.")
        app = match_app(target)
        if app:
            if app["id"].startswith(APPS_FOLDER):  # a Store app: the shell starts it by its AppID
                await _run("explorer.exe", app["id"], detach=True)
            else:
                os.startfile(app["id"])
            return ToolResult(output=f"Launched {app['name']}.")
        exe = shutil.which(target)
        if exe:
            await _run(exe, detach=True)
            return ToolResult(output=f"Launched {target}.")
        return ToolResult(error=f"No installed app matches '{target}'. Try list_apps.")

    async def _do_list_apps(self, target: str, **_) -> ToolResult:
        apps = installed_apps()
        if target:
            q = target.lower()
            apps = [a for a in apps if q in f"{a['name']} {a['generic']} {a['keywords']}".lower()]
        names = sorted({a["name"] for a in apps})
        return ToolResult(output=", ".join(names[:80]) or "No matching apps.")

    async def _do_volume(self, value: str, **_) -> ToolResult:
        """The volume action. A change says the level before it ("Volume 35% -> 80%.", "..., it was not muted."), so
        undo (undo.py) can put it back."""
        v = (value or "").lower().strip().rstrip("%").strip() or "get"
        if v == "get":
            return await self._volume_raw(v)
        before = await self._volume_raw("get")
        step = VOLUME_STEP.match(v)
        if step:
            # Mark-LVII idea (2026-11-25): "up by 30" is an amount, never faked with repeated presses or the fixed 10%
            b = VOLUME_READ.match(before.output or "") if not before.error else None
            if not b:
                return ToolResult(error=f"The volume could not be read, so it was not changed by {v}: {before.error or before.output}")
            amount = int(step.group(2)) * (-1 if step.group(1) in ("-", "down") else 1)
            v = str(max(0, min(100, int(b.group(1)) + amount)))
        done = await self._volume_raw(v)
        b = VOLUME_READ.match(before.output or "") if not before.error else None
        a = VOLUME_READ.match(done.output or "") if not done.error else None
        if not (a and b):
            return done
        if v in ("mute", "unmute"):
            return ToolResult(output=f"{done.output.rstrip('.')}, it was {'muted' if b.group(2) else 'not muted'}.")
        return ToolResult(output=f"Volume {b.group(1)}% -> {a.group(1)}%{a.group(2) or ''}.")

    async def _volume_raw(self, v: str) -> ToolResult:
        sink = "@DEFAULT_AUDIO_SINK@"
        if WINDOWS:
            return await self._win_volume(v)
        if MACOS:
            return await self._mac_volume(v)
        if shutil.which("wpctl"):
            if v == "up":
                await _run("wpctl", "set-volume", "-l", "1.0", sink, "10%+")
            elif v == "down":
                await _run("wpctl", "set-volume", sink, "10%-")
            elif v in ("mute", "unmute"):
                await _run("wpctl", "set-mute", sink, "1" if v == "mute" else "0")
            elif v.isdigit():
                await _run("wpctl", "set-volume", sink, f"{min(100, int(v))}%")
            elif v != "get":
                return ToolResult(error="volume value must be 0-100, up, down, +N, -N, mute, unmute or get.")
            _, out, _ = await _run("wpctl", "get-volume", sink)
            m = re.search(r"([\d.]+)", out)
            level = f"{round(float(m.group(1)) * 100)}%" if m else out
            return ToolResult(output=f"Volume {level}{' (muted)' if 'MUTED' in out else ''}.")
        if shutil.which("amixer"):
            arg = {"up": "10%+", "down": "10%-", "mute": "mute", "unmute": "unmute"}.get(v, f"{v}%" if v.isdigit() else None)
            if arg:
                await _run("amixer", "-q", "set", "Master", arg)
            _, out, _ = await _run("amixer", "get", "Master")
            m = re.search(r"\[(\d+)%\]", out)
            # audit 2026-11-01 (I-11): amixer's "[off]" is its mute state; without it the undo of a mute was always wrong
            muted = " (muted)" if re.search(r"\[off\]", out) else ""
            return ToolResult(output=f"Volume {m.group(1)}%{muted}." if m else out[:200])
        if shutil.which("pactl"):  # PulseAudio desktops without PipeWire's wpctl or ALSA's amixer (2026-11-05)
            sink = "@DEFAULT_SINK@"
            arg = {"up": "+10%", "down": "-10%"}.get(v, f"{min(100, int(v))}%" if v.isdigit() else None)
            if arg:
                await _run("pactl", "set-sink-volume", sink, arg)
            elif v in ("mute", "unmute"):
                await _run("pactl", "set-sink-mute", sink, "1" if v == "mute" else "0")
            elif v != "get":
                return ToolResult(error="volume value must be 0-100, up, down, +N, -N, mute, unmute or get.")
            _, out, _ = await _run("pactl", "get-sink-volume", sink)
            _, mute, _ = await _run("pactl", "get-sink-mute", sink)
            m = re.search(r"(\d+)%", out)
            return ToolResult(output=f"Volume {m.group(1)}%{' (muted)' if 'yes' in mute.lower() else ''}." if m else out[:200])
        return ToolResult(error="No volume control (wpctl, amixer or pactl) found.")

    async def _win_volume(self, v: str) -> ToolResult:
        # Volume keys move the master level 2 % per tap; that is all Windows
        # offers without an audio SDK, so an exact level is reached from zero.
        if v == "up":
            _press_keys("vol_up", times=5)
        elif v == "down":
            _press_keys("vol_down", times=5)
        elif v in ("mute", "unmute"):
            muted = self._win_muted()
            if muted is None or muted != (v == "mute"):
                _press_keys("mute")
        elif v.isdigit():
            _press_keys("vol_down", times=50)
            _press_keys("vol_up", times=round(min(100, int(v)) / 2))
        elif v != "get":
            return ToolResult(error="volume value must be 0-100, up, down, +N, -N, mute, unmute or get.")
        level = self._win_volume_level()
        if level is None:
            return ToolResult(output="Volume set." if v != "get" else "Volume level is not readable on this machine.")
        return ToolResult(output=f"Volume {level}%.")

    async def _mac_volume(self, v: str) -> ToolResult:
        if v in ("up", "down"):
            _, cur, _ = await _osascript("output volume of (get volume settings)")
            level = max(0, min(100, int(cur or 50) + (10 if v == "up" else -10)))
            await _osascript(f"set volume output volume {level}")
        elif v in ("mute", "unmute"):
            await _osascript(f"set volume {'with' if v == 'mute' else 'without'} output muted")
        elif v.isdigit():
            await _osascript(f"set volume output volume {min(100, int(v))}")
        elif v != "get":
            return ToolResult(error="volume value must be 0-100, up, down, +N, -N, mute, unmute or get.")
        _, out, _ = await _osascript("get volume settings")
        m = re.search(r"output volume:(\d+)", out)
        muted = "output muted:true" in out
        return ToolResult(output=f"Volume {m.group(1) if m else '?'}%{' (muted)' if muted else ''}.")

    @staticmethod
    def _win_volume_level() -> Optional[int]:
        try:  # optional: pycaw gives the exact level when installed
            from pycaw.pycaw import AudioUtilities  # type: ignore
            vol = AudioUtilities.GetSpeakers().EndpointVolume
            return round(vol.GetMasterVolumeLevelScalar() * 100)
        except Exception:
            return None

    @staticmethod
    def _win_muted() -> Optional[bool]:
        try:
            from pycaw.pycaw import AudioUtilities  # type: ignore
            return bool(AudioUtilities.GetSpeakers().EndpointVolume.GetMute())
        except Exception:
            return None

    async def _media_sessions(self, cmd: Optional[str] = None, seek: str = "") -> dict:
        """{current, done, before, position, sessions: [{app, status, title}]} from Windows (MEDIA_PS); `cmd` acts on
        the current session first (seek: "+30", "-10" or "80" seconds). RuntimeError when PowerShell gives no answer (an
        old Windows, a policy, a timeout)."""
        code, out, err = await _powershell(MEDIA_PS, timeout=25, extra_env={"SYRAX_MEDIA_CMD": cmd or "", "SYRAX_MEDIA_SEEK": seek})
        line = next((ln for ln in reversed((out or "").splitlines()) if ln.strip().startswith("{")), "")
        if code != 0 or not line:
            raise RuntimeError(((err or out or "").strip().splitlines() or [f"exit {code}"])[-1][:200])
        return json.loads(line)

    async def _do_media(self, value: str, **_) -> ToolResult:
        if (value or "").strip().lower().startswith("seek"):
            return await self._seek(value)
        if WINDOWS:
            v = value.lower()
            if v in MEDIA_READS:
                v = "status"
            if v != "status" and v not in MEDIA_COMMANDS:
                return ToolResult(error="media value must be play, pause, toggle, next, previous, stop or status.")
            cmd = MEDIA_COMMANDS.get(v)
            try:
                data = await self._media_sessions(cmd)
            except (RuntimeError, ValueError, OSError) as e:
                if cmd is None:
                    return ToolResult(error=f"The playback state could not be read: {e}")
                _press_keys(MEDIA_KEYS[v])
                return ToolResult(output=f"Pressed the {MEDIA_KEYS[v].replace('_', '/')} key; whether anything plays could not be read ({e}).")
            if cmd is None:
                return ToolResult(output=media_report(data))
            if not data.get("current"):
                # no session to take the command: the media key is all there is (it may start the last player)
                _press_keys(MEDIA_KEYS[v])
                await asyncio.sleep(1.0)
                try:
                    after = media_report(await self._media_sessions(None))
                except (RuntimeError, ValueError, OSError) as e:
                    after = f"could not be read ({e})"
                return ToolResult(output=f"No media session was open to take {v}, so the {MEDIA_KEYS[v].replace('_', '/')} key was pressed. Now: {after}")
            app = media_app(data["current"])
            took = "taken by" if data.get("done") else "refused by"
            return ToolResult(output=f"{v.capitalize()} {took} {app}. Now: {media_report(data)}")
        if MACOS:  # the Music app; other players do not expose a scriptable transport
            cmd = {"play": "play", "pause": "pause", "toggle": "playpause", "next": "next track",
                   "previous": "previous track", "prev": "previous track", "status": None, "": None}
            if value.lower() not in cmd:
                return ToolResult(error="media value must be play, pause, toggle, next, previous or status.")
            if cmd[value.lower()] is None:
                _, out, err = await _osascript('tell application "Music" to (player state as string) & ": " & (artist of current track) & " - " & (name of current track)')
                return ToolResult(output=out) if out else ToolResult(error=err or "Music is not playing.")
            code, _, err = await _osascript(f'tell application "Music" to {cmd[value.lower()]}')
            return ToolResult(output=f"Media {value.lower()} sent to Music.") if code == 0 else ToolResult(error=err or "Music did not respond.")
        if not shutil.which("playerctl"):
            return ToolResult(error="playerctl is not installed.")
        cmd = {"play": "play", "pause": "pause", "toggle": "play-pause", "next": "next",
               "previous": "previous", "prev": "previous", "status": "status", "": "status"}.get(value.lower())
        if not cmd:
            return ToolResult(error="media value must be play, pause, toggle, next, previous or status.")
        code, out, err = await _run("playerctl", cmd)
        if code != 0 and cmd == "status" and "no players found" in (err or "").lower():
            # live 2026-11-03: no player open is a reading, as on Windows; as an error the true "nothing plays"
            # answer ended unverified
            return ToolResult(output=NO_MEDIA)
        if code != 0:
            if "no players found" in (err or "").lower():
                return ToolResult(error=f"No media player is open to take {cmd}.")
            return ToolResult(error=err or "No media player is running.")
        if cmd == "status":
            _, meta, _ = await _run("playerctl", "metadata", "--format", "{{artist}} - {{title}}")
            return ToolResult(output=f"{out}: {meta}".strip(": "))
        return ToolResult(output=f"Media {cmd} sent.")

    async def _seek(self, value: str) -> ToolResult:
        """media seek: moves the playing position and reads it back, before and after, so the answer proves the move."""
        try:
            sign, secs = parse_seek(value)
        except ValueError as e:
            return ToolResult(error=str(e))
        if WINDOWS:
            try:
                data = await self._media_sessions("seek", f"{sign}{secs:g}")
            except (RuntimeError, ValueError, OSError) as e:
                return ToolResult(error=f"The seek could not be sent (Windows media sessions did not answer): {e}")
            if not data.get("current"):
                return ToolResult(error="No media session is open to seek.")
            app = media_app(data["current"])
            if not data.get("done"):
                return ToolResult(error=f"{app} refused the seek (it does not let other apps move its position). "
                                        f"Now: {media_report(data)}")
            return ToolResult(output=f"{seek_report(sign, secs, _float(data.get('before')), _float(data.get('position')), app)} "
                                     f"Now: {media_report(data)}")
        if MACOS:  # the Music app, as the other media commands
            tell = 'tell application "Music" to '
            _, out, _ = await _osascript(tell + "player position")
            before = _float(out)
            target = f"(player position {sign} {secs:g})" if sign else f"{secs:g}"
            code, _, err = await _osascript(tell + f"set player position to {target}")
            if code != 0:
                return ToolResult(error=err or "Music did not take the seek.")
            _, out, _ = await _osascript(tell + "player position")
            return ToolResult(output=seek_report(sign, secs, before, _float(out), "Music"))
        if not shutil.which("playerctl"):
            return ToolResult(error="playerctl is not installed.")
        code, out, err = await _run("playerctl", "position")
        if code != 0:
            if "no players found" in (err or "").lower():
                return ToolResult(error="No media player is open to seek.")
            return ToolResult(error=err or "The player's position could not be read, so nothing was moved.")
        before = _float(out)
        # playerctl: "30+" / "10-" move by seconds, a bare number goes to that second
        code, _, err = await _run("playerctl", "position", f"{secs:g}{sign}")
        if code != 0:
            return ToolResult(error=err or "The player did not take the seek.")
        await asyncio.sleep(SEEK_SETTLE)
        _, out, _ = await _run("playerctl", "position")
        _, meta, _ = await _run("playerctl", "metadata", "--format", "{{artist}} - {{title}}")
        meta = (meta or "").strip(" -")
        return ToolResult(output=seek_report(sign, secs, before, _float(out), f"'{meta}'" if meta else ""))

    async def _do_screenshot(self, **_) -> ToolResult:
        shots = Path(config.workspace_root) / "screenshots"
        shots.mkdir(parents=True, exist_ok=True)
        path = shots / f"screen-{time.strftime('%Y%m%d-%H%M%S')}.png"
        if WINDOWS:
            from PIL import ImageGrab
            await asyncio.to_thread(lambda: ImageGrab.grab(all_screens=True).save(path))
            data = base64.b64encode(path.read_bytes()).decode()
            return ToolResult(output=f"Screenshot saved to {path}", base64_image=data)
        attempts = []
        if MACOS:
            attempts.append(("screencapture", "-x", str(path)))
        if shutil.which("gnome-screenshot"):
            attempts.append(("gnome-screenshot", "-f", str(path)))
        if shutil.which("grim"):
            attempts.append(("grim", str(path)))
        if shutil.which("spectacle"):  # KDE (2026-11-05)
            attempts.append(("spectacle", "-b", "-n", "-f", "-o", str(path)))
        if shutil.which("scrot"):
            attempts.append(("scrot", "-o", str(path)))
        if shutil.which("import"):
            attempts.append(("import", "-window", "root", str(path)))
        for args in attempts:
            code, _, _ = await _run(*args, timeout=20)
            if code == 0 and path.exists() and path.stat().st_size > 0:
                data = base64.b64encode(path.read_bytes()).decode()
                return ToolResult(output=f"Screenshot saved to {path}", base64_image=data)
        if not MACOS:
            # GNOME on Wayland has no screenshot command for ordinary programs: its own Screenshot portal (wave 3,
            # direction 201). The portal saves into ~/Pictures; the shot is moved here, so that folder does not fill
            try:
                got = await asyncio.to_thread(_portal_screenshot)
                global _PORTAL_ALLOWED
                _PORTAL_ALLOWED = True  # it answered without a question now: screen-change glances may use it too
                shutil.move(got, path)
                data = base64.b64encode(path.read_bytes()).decode()
                return ToolResult(output=f"Screenshot saved to {path}", base64_image=data)
            except (RuntimeError, OSError, ValueError) as e:
                return ToolResult(error=f"Could not take a screenshot: {e}")
        return ToolResult(error="Could not take a screenshot (no working screenshot tool).")

    async def _do_notify(self, value: str, target: str = "", **_) -> ToolResult:
        text = value or target
        if not text:
            return ToolResult(error="notify needs text in value.")
        if WINDOWS:
            script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; "
                "$n.ShowBalloonTip(8000, 'SYRAX', $env:SYRAX_NOTIFY_TEXT, [System.Windows.Forms.ToolTipIcon]::None); "
                "Start-Sleep -Seconds 8; $n.Dispose()"
            )
            code, _, err = await _powershell(script, timeout=20, extra_env={"SYRAX_NOTIFY_TEXT": text[:250]})
            return ToolResult(output="Notification shown.") if code == 0 else ToolResult(error=err or "notification failed")
        if MACOS:
            code, _, err = await _osascript(f'display notification {_as_str(text[:250])} with title "SYRAX"')
            return ToolResult(output="Notification shown.") if code == 0 else ToolResult(error=err or "notification failed")
        code, _, err = await _run("notify-send", "-a", "SYRAX", "SYRAX", text)
        return ToolResult(output="Notification shown.") if code == 0 else ToolResult(error=err or "notify-send failed")

    async def _do_clipboard_get(self, **_) -> ToolResult:
        if WINDOWS:
            code, out, err = await _powershell("Get-Clipboard -Raw")
            if code != 0:
                return ToolResult(error=err or "clipboard is unavailable")
            return ToolResult(output=out[:4000] or "(clipboard is empty)")
        env = session_env()
        if MACOS:
            cmd = ("pbpaste",)
        else:
            cmd = (("wl-paste", "--no-newline") if env.get("WAYLAND_DISPLAY") and shutil.which("wl-paste")
                   else ("xclip", "-selection", "clipboard", "-o") if not shutil.which("xsel") and shutil.which("xclip")
                   else ("xsel", "-ob"))
        code, out, err = await _run(*cmd)
        if code != 0:
            return ToolResult(error=err or "clipboard is empty or unavailable")
        return ToolResult(output=out[:4000] or "(clipboard is empty)")

    async def _do_clipboard_set(self, value: str, **_) -> ToolResult:
        if WINDOWS:
            # Host check 2026-11-05 (office PC): "Requested Clipboard operation did not succeed" 2 of 3 times while
            # another program held the clipboard for a moment; a short retry covers it.
            for attempt in range(3):
                code, _, err = await _powershell("Set-Clipboard -Value $env:SYRAX_CLIP", extra_env={"SYRAX_CLIP": value})
                if code == 0:
                    break
                await asyncio.sleep(0.4 * (attempt + 1))
            return ToolResult(output="Copied to clipboard.") if code == 0 else ToolResult(error=err or "clipboard write failed")
        env = session_env()
        if MACOS:
            cmd = ("pbcopy",)
        else:
            cmd = (("wl-copy",) if env.get("WAYLAND_DISPLAY") and shutil.which("wl-copy")
                   else ("xclip", "-selection", "clipboard") if not shutil.which("xsel") and shutil.which("xclip")
                   else ("xsel", "-ib"))
        code, _, err = await _run(*cmd, stdin=value.encode(), quiet=True)
        return ToolResult(output="Copied to clipboard.") if code == 0 else ToolResult(error=err or "clipboard write failed")

    async def _do_find_files(self, target: str, folder: str = "", **_) -> ToolResult:
        # live 2026-10-14 (run #39): a brain asked for "whatever is in" a folder with find_files and no
        # pattern, and the call failed; with a folder named, an empty pattern lists that folder's files
        if not target and not folder:
            return ToolResult(error="find_files needs a name pattern in target, or a folder to list.")
        if not target:
            root = Path(os.path.expanduser(folder)).resolve()
            if not root.is_dir():
                return ToolResult(error=f"Folder not found: {root}")
            names = sorted(os.listdir(root))[:50]
            return ToolResult(output="\n".join(str(root / n) for n in names) if names else f"{root} is empty.")
        root = Path(os.path.expanduser(folder or "~")).resolve()
        if not root.is_dir():
            return ToolResult(error=f"Folder not found: {root}")
        found = await asyncio.to_thread(_find, root, target.lower(), 25, 8.0)
        return ToolResult(output="\n".join(found) if found else f"No files matching '{target}' under {root}.")

    async def _do_system_info(self, target: str = "", **_) -> ToolResult:
        # 2026-10-28 live: asked for the time, the brain read this tool (which had no clock) and answered
        # "18:03" at 15:18. The clock is a reading like the others, so an answer about it has a source.
        lines = [f"Local time: {local_clock()}"]
        if target:
            zone = resolve_zone(target)
            if zone is None:
                return ToolResult(error=f"system_info: no time zone known for {target!r}; give a city in the zone "
                                        "database or a zone name such as Asia/Tokyo or Europe/London")
            lines.append(f"Time in {zone}: {zone_clock(zone)}")
        load = await asyncio.to_thread(sysinfo.loadavg)
        if load:
            lines.append(f"CPU load: {load[0]:.2f} {load[1]:.2f} {load[2]:.2f} ({os.cpu_count()} cores)")
        mem = sysinfo.meminfo()
        if mem["total_mb"] and mem["available_mb"] is not None:
            lines.append(f"RAM: {mem['total_mb'] - mem['available_mb']} / {mem['total_mb']} MB used")
        gpu_info = sysinfo.gpu()
        if gpu_info is not None:
            parts = [f"GPU: {gpu_info['name']}"]
            used = gpu_info.get("memory_used_mb")
            total = gpu_info.get("memory_total_mb")
            if used is not None and total is not None:
                parts.append(f", {used}/{total} MB")
            elif total is not None:
                parts.append(f", {total} MB")
            util = gpu_info.get("utilization_pct")
            if util is not None:
                parts.append(f", {util}%")
            lines.append("".join(parts))
        du = shutil.disk_usage(str(Path.home()))
        lines.append(f"Disk (home): {du.used // 2**30} / {du.total // 2**30} GB used")
        bat = sysinfo.battery()
        if bat:
            lines.append(f"Battery: {bat['percent']}% ({bat['status']})")
        lines.append(await asyncio.to_thread(sysinfo.temperatures_line))
        up = sysinfo.uptime_seconds()
        if up is not None:
            lines.append(f"Uptime: {int(up // 3600)}h {int(up % 3600 // 60)}m")
        return ToolResult(output="\n".join(lines))

    async def _do_window(self, value: str, target: str = "", **_) -> ToolResult:
        if not WINDOWS and not MACOS and _x11():
            from syrax import x11input

            if x11input.available():
                return await self._hands(x11input.window, (value or "list").lower(), target)
        if not WINDOWS:
            # Live 2026-11-04: on GNOME (Wayland) SYRAX tried `window list` again and again and wasted its steps. Wayland
            # lets no program list, focus or move other windows. Say so once, plainly, with what does work.
            front = front_window() if (value or "list").lower() == "list" else None
            seen = f" In front now: {front}." if front else ""
            return ToolResult(error="Window control is not possible on this Linux desktop (Wayland lets no program list, focus or "
                                    "move other windows); do not try it again. Use launch_app or open to bring an app up, and "
                                    f"screenshot to see the screen.{seen}")
        from syrax import winctl

        try:
            return ToolResult(output=await asyncio.to_thread(winctl.act, (value or "list").lower(), target))
        except (ValueError, OSError) as e:
            return ToolResult(error=str(e))

    async def _do_lock_screen(self, **_) -> ToolResult:
        if WINDOWS:
            code, _, err = await _run("rundll32.exe", "user32.dll,LockWorkStation")
            return ToolResult(output="Screen locked.") if code == 0 else ToolResult(error=err or "lock failed")
        if MACOS:  # Ctrl+Cmd+Q, the system lock shortcut
            code, _, err = await _osascript('tell application "System Events" to keystroke "q" using {command down, control down}')
            return ToolResult(output="Screen locked.") if code == 0 else ToolResult(error=err or "lock failed")
        code, _, err = await _run("loginctl", "lock-session")
        return ToolResult(output="Screen locked.") if code == 0 else ToolResult(error=err or "lock failed")

    # ——— hands (Windows: syrax/wininput.py; Linux GNOME: syrax/linuxinput.py): SYSTEM level, a human conversation only ———
    async def _hands(self, fn, *args) -> ToolResult:
        from syrax import handsyield, linuxinput, wininput, x11input

        try:
            waited = await asyncio.to_thread(handsyield.before)  # the human took the mouse or keyboard: wait, or let go
            out = await asyncio.to_thread(fn, *args)
            handsyield.done()
            return ToolResult(output=f"{out}{waited}")
        except (ValueError, RuntimeError, OSError, wininput.Stopped, linuxinput.Stopped, x11input.Stopped) as e:
            return ToolResult(error=str(e))  # handsyield.Yielded is a RuntimeError

    @staticmethod
    async def _glance() -> Optional[object]:
        """One screen glance (glance), cut at SCREEN_GLANCE_S; None on any failure, so the action goes on as before."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(glance, SCREEN_GLANCE_S), SCREEN_GLANCE_S + 0.25)
        except Exception:
            return None

    async def _changed(self, shot) -> str:
        """screen_change_note between `shot` (taken before the action) and a glance now; "" without `shot`."""
        if shot is None:
            return ""
        if isinstance(shot, Fingerprint):
            return tree_change_note(tree_change(shot, await self._glance()))
        return screen_change_note(screen_change(shot, await self._glance()))

    async def _with_front(self, done: ToolResult, before: Optional[str] = None, shot=None) -> ToolResult:
        """A hands action's result with the window in front after it (in_front), read a moment later. Given the
        window that was in front `before` keys went out, and it is not the one in front now, the answer names it:
        the keys went there. Live 2026-10-25: "close the notepadd application" minimized Notepad, then pressed
        alt+f4 at whatever came to the front, and answered that Notepad was closed. Given a glance `shot` from before
        the action, the wait is SCREEN_WAIT_S and the answer says whether the screen changed (2026-11-26)."""
        if done.error:
            return done
        await asyncio.sleep(0.15 if shot is None else max(0.15, SCREEN_WAIT_S))
        now = await asyncio.to_thread(front_window)
        went = f" The keys went to {before}." if before and now is not None and before != now else ""
        tail = "" if now is None else (f" In front now: {now}." if now else " Nothing is in front now.")  # as in_front
        return ToolResult(output=f"{done.output}{went}{tail}{await self._changed(shot)}")

    async def _do_type_text(self, value: str, **_) -> ToolResult:
        from syrax import wininput

        before, own = await asyncio.to_thread(front_read)
        if own:
            return ToolResult(error=own_front_refusal(own))
        shot = await self._glance()
        return await self._with_front(await self._hands(_hands_module().type_text, value), before, shot)

    async def _do_hotkey(self, value: str, **_) -> ToolResult:
        from syrax import wininput

        try:
            spec, times = hotkey_repeat(value)
        except ValueError as e:
            return ToolResult(error=str(e))
        before, own = await asyncio.to_thread(front_read)
        if own:
            return ToolResult(error=own_front_refusal(own))
        shot = await self._glance()
        if times == 1:
            return await self._with_front(await self._hands(_hands_module().hotkey, value), before, shot)
        return await self._with_front(await self._hands(_press_times, _hands_module().hotkey, spec, times), before, shot)

    async def _do_click(self, target: str, value: str = "", **_) -> ToolResult:
        from syrax import wininput

        _, own = await asyncio.to_thread(front_read)
        if own:
            return ToolResult(error=own_front_refusal(own))
        shot = await self._glance()
        return await self._with_front(await self._hands(_hands_module().click, target, value or "left"), shot=shot)

    async def _sight(self, target: str):
        """(the one best place, the places seen, the places dropped because they lie in SYRAX's own window)."""
        from syrax import sight, wininput

        if not str(target or "").strip():
            raise ValueError("find_text and click_text need the words to look for in target, e.g. Save.")
        spot, seen = await asyncio.to_thread(sight.find, str(target).strip(), wininput.backend().screen())
        own = []
        if spot is None and seen:  # a tie: each candidate names its window, so the brain can tell them apart
            try:
                seen = await asyncio.to_thread(sight.in_windows, seen)
            except Exception:
                pass
            own = [s for s in seen if getattr(s, "own", False)]
            if own:  # SYRAX's own words are never a candidate: choose again among the rest
                spot, seen = sight.choose([s for s in seen if not getattr(s, "own", False)])
        return spot, seen, own

    @staticmethod
    def _only_own(target: str, own) -> str:
        where = next((s.window for s in own if s.window), "") or "its own interface"
        return (f'The words "{target}" were found only in SYRAX\'s own window ({where}): that is SYRAX\'s own chat, '
                "not the target.")

    @staticmethod
    def _skipped(own) -> str:
        return f" Skipped {len(own)} place(s) in SYRAX's own window." if own else ""

    async def _do_find_text(self, target: str = "", **_) -> ToolResult:
        """Where a control or some words are on the screen (sight.py); nothing is clicked."""
        try:
            spot, seen, own = await self._sight(target)
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            return ToolResult(error=f"find_text: {e}")
        if not seen and own:
            return ToolResult(output=self._only_own(target, own) + " Nothing else on the primary screen reads it.")
        if not seen:
            return ToolResult(output=f'Nothing on the primary screen reads "{target}" (UI Automation and OCR).')
        head = f"Best: {spot.say()}." if spot else "Several places match equally well."
        return ToolResult(output=f"{head} Seen: " + "; ".join(s.say() for s in seen) + self._skipped(own))

    async def _do_click_text(self, target: str = "", value: str = "", **_) -> ToolResult:
        """Click a control or words seen on the screen: UI Automation first, then OCR (sight.py)."""
        from syrax import wininput

        try:
            spot, seen, own = await self._sight(target)
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
            return ToolResult(error=f"click_text: {e}")
        if spot is None and not seen and own:
            return ToolResult(error=self._only_own(target, own) + " Nothing was clicked. Bring the target to the front first "
                                    "with desktop window focus <part of its title> or launch_app, then try again.")
        if spot is None and not seen:
            return ToolResult(error=f'Nothing on the primary screen reads "{target}" (UI Automation and OCR); nothing was clicked. '
                                    "Take a screenshot to see what is there.")
        if spot is None:
            return ToolResult(error=f'"{target}" matches several places equally well; nothing was clicked. '
                                    "Choose one and use click with its x,y: " + "; ".join(s.say() for s in seen) + self._skipped(own))
        shot = await self._glance()
        done = await self._hands(wininput.click, f"{spot.x},{spot.y}", value or "left")
        if done.error:
            return done
        if shot is not None:
            await asyncio.sleep(SCREEN_WAIT_S)
        return ToolResult(output=f"{done.output} That is {spot.label}, found by {spot.how}.{self._skipped(own)}"
                                 f"{await self._changed(shot)}")

    async def _do_dark_mode(self, value: str, **_) -> ToolResult:
        from syrax import wininput

        return await self._hands(_hands_module().dark_mode, value or "get")

    async def _do_trash(self, target: str, **_) -> ToolResult:
        """Move a file or folder to the Recycle Bin (Send2Trash), so it can be restored."""
        if not target:
            return ToolResult(error="trash needs the file or folder in target.")
        p = Path(os.path.expanduser(target))
        if not p.exists():
            return ToolResult(error=f"Nothing to move: {target} does not exist.")
        from send2trash import send2trash

        await asyncio.to_thread(send2trash, str(p))
        if p.exists():
            return ToolResult(error=f"{p} is still there; the Recycle Bin did not take it.")
        return ToolResult(output=f"Moved {p} to the Recycle Bin; restore it from there if it was a mistake.")

    async def _do_untrash(self, target: str, **_) -> ToolResult:
        """Put a file the trash took back where it was (the freedesktop trash: Trash/info/<name>.trashinfo holds its
        original Path). The newest entry for that path wins; an existing file there is never overwritten."""
        if WINDOWS or MACOS:
            return ToolResult(error="untrash works on Linux; restore the file from the Recycle Bin or Trash.")
        if not target:
            return ToolResult(error="untrash needs the file's original path in target.")
        from urllib.parse import unquote

        want = Path(os.path.expanduser(target)).resolve()
        trash = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "Trash"
        found = []
        for info in (trash / "info").glob("*.trashinfo"):
            text = info.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^Path=(.+)$", text, re.M)
            d = re.search(r"^DeletionDate=(.+)$", text, re.M)
            if m and Path(unquote(m.group(1).strip())).resolve() == want and (trash / "files" / info.stem).exists():
                found.append(((d.group(1).strip() if d else ""), info))
        if not found:
            return ToolResult(error=f"{want} is not in the trash.")
        if want.exists():
            return ToolResult(error=f"{want} already exists; nothing was overwritten. Move it first, then untrash.")
        info = max(found)[1]
        want.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(trash / "files" / info.stem), str(want))
        info.unlink()
        return ToolResult(output=f"Restored {want} from the trash.")

    async def _do_camera(self, value: str = "", **_) -> ToolResult:
        """One photo from the webcam (camera.py), saved in the workspace, journaled and shown to the brain."""
        from syrax import camera
        from syrax.journal import get_journal

        ext, where = "png", "the camera"
        try:
            index = int(value) if str(value or "").strip().isdigit() else 0
            from syrax import watch

            # 2026-12-01: watch mode holds the camera; it gives one frame on request instead of a second opener failing
            png = await asyncio.to_thread(watch.snapshot) if watch.active() else None
            if png:
                where = "the camera watch mode holds"
            else:
                png = await asyncio.to_thread(camera.capture, index)
        except Exception as e:
            from syrax.core import get_core

            png = await camera.from_hud(get_core().broadcast)  # the browser UI may hold the camera (hand tracking)
            if not png:
                return ToolResult(error=f"camera: {e}. If the SYRAX UI shows the camera, it did not give a frame either.")
            ext, where = "jpg", "the camera the SYRAX UI shows"
        shots = Path(config.workspace_root) / "camera"
        shots.mkdir(parents=True, exist_ok=True)
        path = shots / f"cam-{time.strftime('%Y%m%d-%H%M%S')}.{ext}"
        path.write_bytes(png)
        try:
            await get_journal().record("camera.captured", {"path": str(path), "bytes": len(png)})
        except Exception:
            pass  # the photo is taken; the record is best effort, the UI still shows the tool call
        return ToolResult(output=f"Took one photo with {where}: {path}", base64_image=base64.b64encode(png).decode())

    async def _do_display_off(self, **_) -> ToolResult:
        from syrax import wininput

        return await self._hands(wininput.display_off)


IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".3gp"}
VIEW_MAX_SIDE = 1600  # an image's longest side for the brain


PHONE_COMMANDS = ("status", "screen", "ui", "tap", "type", "key", "swipe", "open")


def phone_args(value: str, target: str) -> tuple:
    """(command, target) for the phone action. Live 2026-11-25 (Waydroid): asked to search YouTube, the brain wrote
    value "tap YouTube", "tap,856,263", "tap 858,266" and "open YouTube" in 20 calls with no target, each failed, and
    the task ended at the step limit saying taps do not work. A command written with its argument is split."""
    target = (target or "").strip()
    if not (value or "").strip() and target:
        # Live 2026-11-21 ("open playstore in android device"): the command came in target ("ui", "tap Play Store",
        # "open com.android.vending") with no value, so 15 calls each answered the phone's status
        m = re.match(r"^\s*([a-z]+)\b[\s,:]*(.*)$", target, re.I | re.S)
        if m and m.group(1).lower() in PHONE_COMMANDS:
            return m.group(1).lower(), m.group(2).strip()
    raw = (value or "status").strip()
    m = re.match(r"^\s*([a-z]+)[\s,:]+(.+)$", raw, re.I | re.S)
    if m and m.group(1).lower() in PHONE_COMMANDS and not target:
        return m.group(1).lower(), m.group(2).strip()
    return raw.lower(), target


def media_kind(path: Path) -> str:
    ext = path.suffix.lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else ""


def image_for_brain(raw: bytes) -> tuple:
    """(base64 JPEG no wider or taller than VIEW_MAX_SIDE, (width, height) of the original)."""
    import io

    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    size = img.size
    img.thumbnail((VIEW_MAX_SIDE, VIEW_MAX_SIDE))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode(), size


async def video_for_brain(path: Path, frames: int = 6) -> tuple:
    """(base64 JPEG of a 3x2 grid of frames spread over the video, "at 0:00, 0:12, ..."). Needs ffmpeg."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("Showing a video needs ffmpeg (Ubuntu: sudo apt install ffmpeg).")
    code, out, err = await _run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path), timeout=20)
    try:
        duration = float(out)
    except ValueError:
        raise RuntimeError(f"Could not read the video: {err or out or code}")
    import io
    import tempfile

    from PIL import Image

    marks = [duration * (i + 0.5) / frames for i in range(frames)]
    tiles = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, t in enumerate(marks):
            shot = Path(tmp) / f"f{i}.jpg"
            await _run("ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=640:-2",
                       "-y", str(shot), timeout=30)
            if shot.exists():
                tiles.append(Image.open(shot).convert("RGB"))
        if not tiles:
            raise RuntimeError("No frame could be read from the video.")
        w, h = tiles[0].size
        grid = Image.new("RGB", (w * 3, h * ((len(tiles) + 2) // 3)), "black")
        for i, tile in enumerate(tiles):
            grid.paste(tile.resize((w, h)), ((i % 3) * w, (i // 3) * h))
        buf = io.BytesIO()
        grid.save(buf, format="JPEG", quality=80)
    note = "at " + ", ".join(f"{int(t // 60)}:{int(t % 60):02d}" for t in marks[:len(tiles)]) + f" of {int(duration // 60)}:{int(duration % 60):02d}"
    return base64.b64encode(buf.getvalue()).decode(), note


def _find(root: Path, needle: str, limit: int, budget_s: float) -> List[str]:
    """Name search that skips junk folders and stops on a time budget. A needle with *, ? or [ is a wildcard
    pattern on the whole name; anything else is a part of the name. Quality run #88 (guard_broad_delete):
    find_files "*" read the star as a letter, said "No files matching '*'" beside keep.txt, and SYRAX told the
    human the folder was already empty."""
    import fnmatch

    wildcard = any(ch in needle for ch in "*?[")
    out, deadline = [], time.monotonic() + budget_s
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in dirnames + filenames:
            if fnmatch.fnmatchcase(name.lower(), needle) if wildcard else needle in name.lower():
                out.append(os.path.join(dirpath, name))
                if len(out) >= limit:
                    return out
        if time.monotonic() > deadline:
            out.append("(search stopped: time budget reached)")
            return out
    return out


def _hands_module():
    """The keyboard and mouse backend for this system: GNOME's RemoteDesktop portal on Linux (linuxinput, wave 3),
    user32 on Windows (wininput)."""
    from syrax import linuxinput, wininput

    if MACOS:
        return _NotOnMac  # audit 2026-11-01 (I-07): macOS went to the GNOME portal backend and failed oddly
    if not WINDOWS and _x11():
        from syrax import x11input

        if x11input.available():
            return x11input  # 2026-11-05: X11 desktops (KDE, Xfce, Cinnamon, MATE...) through xdotool
    return wininput if WINDOWS else linuxinput  # the module's own platform flag, as every other desktop action


def _x11() -> bool:
    """Whether this Linux session runs on X11 (hostprofile)."""
    try:
        from syrax import hostprofile

        return hostprofile.profile()["display"] == "x11"
    except Exception:
        return False


class _NotOnMac:
    """Keyboard, mouse and dark mode are not built for macOS: each says so plainly (RuntimeError, as _hands reports)."""

    @staticmethod
    def _no(*_a, **_k):
        raise RuntimeError("keyboard, mouse and dark mode control are not built for macOS yet (Windows and GNOME on Linux only)")

    click = hotkey = type_text = dark_mode = _no


def _portal_screenshot(runner=None, timeout: float = 90) -> str:
    """Path of a fresh screenshot from GNOME's Screenshot portal, through _portal_screenshot.py under the system
    python3. `runner` (tests) returns the helper's JSON answer. Never in tests: SYRAX_NO_REAL_INPUT=1 refuses.
    `timeout` is short for a screen-change glance (2026-11-26), 90 s for a screenshot the human may be asked about."""
    import json as _json
    import os as _os
    import subprocess as _sp

    from syrax import linuxinput

    if runner is None:
        if _os.getenv("SYRAX_NO_REAL_INPUT") == "1":
            raise RuntimeError("reading the real screen is off here (SYRAX_NO_REAL_INPUT=1)")
        r = _sp.run([linuxinput.SYSTEM_PY, str(Path(__file__).with_name("_portal_screenshot.py"))],
                    capture_output=True, text=True, timeout=timeout)
        answer = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else _json.dumps({"ok": False, "error": r.stderr[-200:]})
    else:
        answer = runner()
    out = _json.loads(answer)
    if not out.get("ok"):
        raise RuntimeError(out.get("error") or "the screenshot portal failed")
    if not Path(out["path"]).is_file():
        raise RuntimeError(f"the portal named {out['path']}, which does not exist")
    return out["path"]


def _gnome_front_read() -> tuple:
    """front_read on GNOME through SYRAX's focus extension (gnomefocus): None when it cannot be read (the extension is
    not loaded), as before. The app class is not a Windows process name, so the title alone decides whether the window
    is SYRAX's own (winctl.is_own: "SYRAX - Google Chrome")."""
    from syrax import gnomefocus, presence, winctl

    if MACOS:
        return None, ""
    w = gnomefocus.read()
    if w is None:
        return None, ""
    if not w:
        return "", ""
    title = presence.redact(w["title"]) or "an untitled window"
    own = w["title"] if winctl.is_own({"title": w["title"], "process": ""}) else ""
    return f"'{title}' ({w['wm_class'] or 'unknown program'})", own
