"""OS-level confinement for a worker that runs model-written code (python_execute, skill calls).

guard.py is a guard rail inside Python: it wraps open() and friends, and code that uses os.open, a hard link, ctypes
or a subprocess with a clean environment walks past it (audit 2026-10-28). This module asks the kernel instead:

- ``own_group()``: the worker leads a process group of its own, so a timeout or a cancel kills everything it started
  with one ``killpg`` (before, the tree was found through psutil, which this machine did not have: nothing but the
  worker died on Linux).
- ``limits()``: CPU seconds, writable memory (RLIMIT_DATA), file size and core dumps are capped with setrlimit.
- ``landlock(writable)``: Linux Landlock (kernel 5.13+, no package): from here on this process and everything it
  starts can create, change, rename or delete files only beneath the given paths, whatever path, symlink, hard link
  or subprocess it uses; reading is not restricted. With Landlock ABI 6+ it also may not signal processes outside
  its own domain (it cannot kill the server) nor reach abstract unix sockets outside it.

Standard library only (it runs first in a freshly spawned worker). It is a judge file (devloop.JUDGES): only a human
changes what confines SYRAX's own code.
"""

import ctypes
import os
import re
import sys
from typing import Iterable, List, Optional

# x86_64, aarch64 and every other architecture with the generic syscall table use the same numbers
_SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

# fs access rights (include/uapi/linux/landlock.h) and the ABI that brought each
WRITE_FILE, REMOVE_DIR, REMOVE_FILE = 1 << 1, 1 << 4, 1 << 5
MAKE_CHAR, MAKE_DIR, MAKE_REG, MAKE_SOCK, MAKE_FIFO, MAKE_BLOCK, MAKE_SYM = (1 << n for n in range(6, 13))
REFER = 1 << 13  # ABI 2: renames and links across directories
TRUNCATE = 1 << 14  # ABI 3
EXECUTE, READ_FILE, READ_DIR = 1 << 0, 1 << 2, 1 << 3
READ_RIGHTS = EXECUTE | READ_FILE | READ_DIR
_FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE  # the rights a rule on a single file may carry
_SCOPE_ABSTRACT_UNIX_SOCKET, _SCOPE_SIGNAL = 1 << 0, 1 << 1  # ABI 6
_RULE_NET_PORT = 2
NET_BIND_TCP, NET_CONNECT_TCP = 1 << 0, 1 << 1  # ABI 4

MB = 1024 * 1024

# 2026-10-29: environment a confined worker must not hand to the code it runs: credentials by name, the ssh and gpg
# agents (a push to GitHub as the owner), the session bus (the desktop keyring's passwords) and the runtime folder
# that names its socket, and the variables of the Claude Code session that may have started SYRAX.
SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE|AUTH)", re.I)
SECRET_EXACT = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
SECRET_PREFIX = ("CLAUDE_CODE_", "AWS_", "AZURE_", "GOOGLE_APPLICATION")
KEEP = ("SYRAX_GUARD_PATHS",)  # the guard's own list of protected paths, not a secret
# Live 2026-10-28..31: GIT_CONFIG_KEY_n holds a git config key's NAME (core.hooksPath, from devloop.install_git_safety);
# scrubbed for the "KEY" in it while GIT_CONFIG_COUNT stayed, every git in the confined gate failed ("missing config
# key GIT_CONFIG_KEY_0") and the daily ledger publish was blocked four times. Its value was never scrubbed by name.
KEEP_PATTERN = re.compile(r"^GIT_CONFIG_KEY_\d+$")


def is_secret_env(name: str) -> bool:
    if name in KEEP or KEEP_PATTERN.match(name):
        return False
    return name in SECRET_EXACT or name.startswith(SECRET_PREFIX) or bool(SECRET_NAME.search(name))


def scrub_env(environ=None) -> List[str]:
    """Remove secret-looking variables from ``environ`` (os.environ by default); returns their names, never values."""
    env = os.environ if environ is None else environ
    gone = sorted(k for k in list(env) if is_secret_env(k))
    for k in gone:
        env.pop(k, None)
    return gone


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


class _NetPortAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _libc():
    return ctypes.CDLL(None, use_errno=True)


def abi() -> int:
    """The kernel's Landlock ABI version, 0 where there is none (not Linux, too old, or turned off)."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        v = _libc().syscall(_SYS_CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(_CREATE_RULESET_VERSION))
    except Exception:
        return 0
    return v if v > 0 else 0


def write_rights(version: int) -> int:
    rights = WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_CHAR | MAKE_DIR | MAKE_REG | MAKE_SOCK | MAKE_FIFO | MAKE_BLOCK | MAKE_SYM
    if version >= 2:
        rights |= REFER
    if version >= 3:
        rights |= TRUNCATE
    return rights


def landlock(writable: Iterable[str], readable: Optional[Iterable[str]] = None, listable: Iterable[str] = (),
             tcp_connect: Optional[Iterable[int]] = None, allow_bind: bool = False) -> List[str]:
    """Allow file changes only beneath ``writable`` for this process and all it starts. With ``readable``, reading,
    listing and executing are limited too, to ``readable`` and ``writable`` (2026-10-29: own code could still read
    the brain keys); ``listable`` folders may be listed (names only: Python's import finder lists every sys.path
    folder) without their files being readable. With ``tcp_connect`` (Landlock ABI 4+), TCP connections go only to
    those ports and nothing may bind a TCP port (2026-10-29). Returns the paths that were granted (a path that does
    not exist is skipped). Raises OSError when the kernel refuses: callers that require the boundary must not run the
    code then."""
    version = abi()
    if version < 1:
        raise OSError("Landlock is not available on this system")
    libc = _libc()
    handled = write_rights(version) | (READ_RIGHTS if readable is not None else 0)
    # allow_bind (audit 2026-11-01, the release gate): only connecting is limited; binding stays open, because the
    # suite's own tests serve on an ephemeral 127.0.0.1 port and connect to it there
    net = ((NET_CONNECT_TCP if allow_bind else NET_BIND_TCP | NET_CONNECT_TCP)
           if (tcp_connect is not None and version >= 4) else 0)
    attr = _RulesetAttr(handled, net, (_SCOPE_SIGNAL | _SCOPE_ABSTRACT_UNIX_SOCKET) if version >= 6 else 0)
    size = 24 if version >= 6 else 16 if version >= 4 else 8  # older kernels know only the first fields
    ruleset = libc.syscall(_SYS_CREATE_RULESET, ctypes.byref(attr), ctypes.c_size_t(size), ctypes.c_uint32(0))
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), f"landlock_create_ruleset: {os.strerror(ctypes.get_errno())}")
    granted = []
    rules = ([(p, handled) for p in writable] + [(p, READ_RIGHTS) for p in (readable or [])]
             + [(p, READ_DIR) for p in (listable if readable is not None else ())])
    try:
        for path, rights in rules:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                is_dir = os.path.isdir(f"/proc/self/fd/{fd}")
                rule = _PathBeneathAttr(rights if is_dir else (rights & _FILE_RIGHTS), fd)
                if libc.syscall(_SYS_ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_RULE_PATH_BENEATH),
                                ctypes.byref(rule), ctypes.c_uint32(0)) < 0:
                    raise OSError(ctypes.get_errno(), f"landlock_add_rule {path}: {os.strerror(ctypes.get_errno())}")
                granted.append(path)
            finally:
                os.close(fd)
        for port in (tcp_connect or ()) if net else ():
            rule = _NetPortAttr(NET_CONNECT_TCP, int(port))
            if libc.syscall(_SYS_ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_RULE_NET_PORT), ctypes.byref(rule),
                            ctypes.c_uint32(0)) < 0:
                raise OSError(ctypes.get_errno(), f"landlock_add_rule port {port}: {os.strerror(ctypes.get_errno())}")
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
        if libc.syscall(_SYS_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0)) < 0:
            raise OSError(ctypes.get_errno(), f"landlock_restrict_self: {os.strerror(ctypes.get_errno())}")
    finally:
        os.close(ruleset)
    return granted


def own_group() -> None:
    """Lead a new session and process group (POSIX), so the parent can kill the whole tree with killpg(pid)."""
    if hasattr(os, "setsid"):
        try:
            os.setsid()
        except OSError:
            pass  # already a group leader


def limits(cpu_s: Optional[int] = None, memory_mb: Optional[int] = None, file_mb: Optional[int] = None) -> dict:
    """setrlimit caps for this process and its children (POSIX; a no-op elsewhere). Only lowers limits."""
    try:
        import resource
    except ImportError:
        return {}
    applied = {}
    # memory is capped with RLIMIT_DATA, not RLIMIT_AS (live 2026-10-29): Chrome, Node and other JITs reserve hundreds
    # of GB of address space they never touch, so an 8 GB AS cap killed headless Chrome at launch (SIGTRAP; the
    # flight_search skill in own work). DATA counts the writable memory a process really takes.
    for name, value in (("RLIMIT_CPU", cpu_s), ("RLIMIT_DATA", memory_mb and memory_mb * MB),
                        ("RLIMIT_FSIZE", file_mb and file_mb * MB), ("RLIMIT_CORE", 0)):
        if value is None or not hasattr(resource, name):
            continue
        which = getattr(resource, name)
        soft, hard = resource.getrlimit(which)
        new = value if hard == resource.RLIM_INFINITY else min(value, hard)
        try:
            resource.setrlimit(which, (new, new))
            applied[name] = new
        except (ValueError, OSError):
            pass
    return applied


# ——— no connections to this machine's unix sockets (audit 2026-12-15) ———
# Landlock limits files, TCP ports and abstract unix sockets; a socket with a path is none of those. From inside the
# boundary, own code could connect to /run/user/<uid>/bus (the session bus: systemd's StartTransientUnit runs a
# process outside every boundary; the keyring answers there too), whatever the environment says. A seccomp filter
# refuses socket(AF_UNIX, ...) for the process and all it starts. socketpair() stays (asyncio, multiprocessing and
# browsers talk to their own children with it; it reaches nobody else).
_AUDIT_ARCH = {"x86_64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198)}  # machine: (audit arch, __NR_socket)
_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2
_RET_ALLOW, _RET_EACCES = 0x7FFF0000, 0x00050000 | 13


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(_SockFilter))]


_MS_NOSUID, _MS_NODEV, _MS_REC, _MS_PRIVATE = 2, 4, 0x4000, 0x40000


SOCKETS_HIDDEN_BY = None  # how apply() hid the session's sockets in this process: "namespace", "filter" or None


def private_run_dir() -> bool:
    """Hide /run/user/<uid> (the session bus, systemd's user manager, the keyring, the ssh and gpg agents: every one
    a socket there) behind an empty private folder, for this process and all it starts: a user and mount namespace
    of its own, the user mapped to itself, a tmpfs mounted over the folder. True when hidden or when there is no such
    folder; raises OSError when the kernel refuses (namespaces turned off, or the process already has threads).
    A browser keeps working (it needs unix sockets of its own, which the seccomp filter below would refuse)."""
    if not sys.platform.startswith("linux") or not hasattr(os, "unshare"):
        raise OSError("no namespaces here")
    uid, gid = os.getuid(), os.getgid()
    run = f"/run/user/{uid}"
    if not os.path.isdir(run):
        return True
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
    with open("/proc/self/setgroups", "w") as f:
        f.write("deny")
    with open("/proc/self/uid_map", "w") as f:
        f.write(f"{uid} {uid} 1")
    with open("/proc/self/gid_map", "w") as f:
        f.write(f"{gid} {gid} 1")
    libc = _libc()
    if libc.mount(b"none", b"/", None, ctypes.c_ulong(_MS_REC | _MS_PRIVATE), None) != 0:
        raise OSError(ctypes.get_errno(), f"mount private: {os.strerror(ctypes.get_errno())}")
    if libc.mount(b"tmpfs", run.encode(), b"tmpfs", ctypes.c_ulong(_MS_NOSUID | _MS_NODEV), b"mode=700,size=16m") != 0:
        raise OSError(ctypes.get_errno(), f"mount over {run}: {os.strerror(ctypes.get_errno())}")
    return True


def no_unix_sockets() -> bool:
    """Refuse socket(AF_UNIX) from here on, for this process and its children. True when the filter is installed;
    False where it cannot be (not Linux, another machine type). Raises OSError when the kernel refuses it."""
    import platform

    if not sys.platform.startswith("linux") or platform.machine() not in _AUDIT_ARCH:
        return False
    arch, nr_socket = _AUDIT_ARCH[platform.machine()]
    ld, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    prog = [
        (ld, 0, 0, 4),                    # the call's architecture
        (jeq, 1, 0, arch),
        (ret, 0, 0, _RET_EACCES),         # another ABI on this machine (32-bit calls): refused, not guessed at
        (ld, 0, 0, 0),                    # the system call number
        (jge, 0, 1, 0x40000000),          # x32 numbers would slip past the comparison below
        (ret, 0, 0, _RET_EACCES),
        (jeq, 1, 0, nr_socket),
        (ret, 0, 0, _RET_ALLOW),
        (ld, 0, 0, 16),                   # socket()'s first argument: the family
        (jeq, 0, 1, 1),                   # AF_UNIX
        (ret, 0, 0, _RET_EACCES),
        (ret, 0, 0, _RET_ALLOW),
    ]
    filt = (_SockFilter * len(prog))(*[_SockFilter(*p) for p in prog])
    fprog = _SockFprog(len(prog), filt)
    libc = _libc()
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), f"prctl(PR_SET_SECCOMP): {os.strerror(ctypes.get_errno())}")
    return True


def apply(spec: Optional[dict]) -> Optional[str]:
    """Apply a confinement spec in a worker, before it runs anything else. Returns None when the code may run, or the
    reason it must not (a required boundary could not be set: fail closed).

    spec keys: cpu_s, memory_mb, file_mb (limits), writable (paths), require_landlock (bool), tmpdir (TMPDIR),
    hide_session_sockets (bool: private_run_dir, else the seccomp filter)."""
    own_group()
    if not spec:
        return None
    limits(spec.get("cpu_s"), spec.get("memory_mb"), spec.get("file_mb"))
    if spec.get("scrub_env"):
        scrub_env()  # what this code and everything it starts may see in the environment
    if spec.get("tmpdir"):
        os.environ["TMPDIR"] = spec["tmpdir"]
        import tempfile

        tempfile.tempdir = None  # recomputed from TMPDIR on next use
    if spec.get("hide_session_sockets"):
        # first choice: the session's sockets are simply not there (private_run_dir); where the kernel refuses a
        # namespace, the stricter filter (no unix socket at all; a browser then fails to start) rather than nothing
        global SOCKETS_HIDDEN_BY
        try:
            private_run_dir()
            SOCKETS_HIDDEN_BY = "namespace"
        except OSError as first:
            try:
                no_unix_sockets()
                SOCKETS_HIDDEN_BY = "filter"
            except OSError as e:
                if spec.get("require_landlock"):
                    return f"the socket boundary for this task could not be set ({first}; {e}); nothing ran"
    writable = spec.get("writable")
    if writable is None:
        return None
    try:
        readable = spec.get("readable")
        if readable is None and spec.get("tcp_connect") is None:
            landlock(writable)
        else:
            landlock(writable, readable, spec.get("listable") or (), spec.get("tcp_connect"))
    except OSError as e:
        if spec.get("require_landlock"):
            return f"the write boundary for this task could not be set ({e}); nothing ran"
    return None


def ephemeral_ports() -> range:
    """The kernel's ephemeral port range (where a socket bound to port 0 lands), Linux's default when unreadable."""
    try:
        lo, hi = (int(x) for x in open("/proc/sys/net/ipv4/ip_local_port_range").read().split()[:2])
        return range(lo, hi + 1)
    except (OSError, ValueError):
        return range(32768, 61000)


def wrap(cmd: list, writable: Iterable[str], readable: Optional[Iterable[str]] = None, listable: Iterable[str] = (),
         tcp_connect: Optional[Iterable[int]] = None, allow_bind: bool = False) -> list:
    """`cmd` run under a Landlock write boundary: the live server's copy of this file (never the tree under test, which
    could carry a changed one) applies it and then execs `cmd`. Unchanged where Landlock is absent. With `readable`
    (and `listable`), reading is limited too; with `tcp_connect`, TCP goes only to those ports (as landlock())."""
    if abi() < 1:
        return list(cmd)
    args = [sys.executable, os.path.abspath(__file__)]
    for path in writable:
        args += ["--write", str(path)]
    if readable is not None:
        args.append("--read-limited")
        for path in readable:
            args += ["--read", str(path)]
        for path in listable:
            args += ["--list", str(path)]
    if tcp_connect is not None:
        args.append("--tcp-limited")
        ports = sorted({int(p) for p in tcp_connect})
        eph = ephemeral_ports()
        if len(ports) > 64 and set(eph) <= set(ports):  # the ephemeral range travels as one argument
            args += ["--tcp-range", f"{eph.start}-{eph.stop - 1}"]
            ports = [p for p in ports if p not in eph]
        for port in ports:
            args += ["--tcp", str(port)]
        if allow_bind:
            args.append("--tcp-bind-ok")
    return [*args, "--", *map(str, cmd)]


def _main(argv: List[str]) -> int:
    """python _confine.py --write PATH [--write PATH ...] -- CMD ARGS...: confine, then exec CMD (fail closed)."""
    if "--" not in argv:
        sys.stderr.write("usage: _confine.py --write PATH ... -- CMD ...\n")
        return 2
    split = argv.index("--")
    opts, cmd = argv[:split], argv[split + 1:]
    def values(flag: str) -> List[str]:
        return [opts[i + 1] for i, a in enumerate(opts) if a == flag and i + 1 < len(opts)]

    writable = values("--write")
    readable = values("--read") if "--read-limited" in opts else None
    tcp = [int(p) for p in values("--tcp")] if "--tcp-limited" in opts else None
    for r in values("--tcp-range"):
        lo, hi = (int(x) for x in r.split("-", 1))
        tcp = (tcp or []) + list(range(lo, hi + 1))
    if not cmd:
        return 2
    try:
        landlock(writable + ["/dev/null", "/dev/shm"], readable, values("--list"), tcp, allow_bind="--tcp-bind-ok" in opts)
    except OSError as e:
        sys.stderr.write(f"confinement failed, nothing ran: {e}\n")
        return 126
    env = dict(os.environ)
    scrub_env(env)  # tests need no credentials (2026-10-29)
    os.execvpe(cmd[0], cmd, env)
    return 127  # not reached


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
