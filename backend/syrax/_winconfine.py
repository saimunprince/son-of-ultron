"""OS-level confinement for a skill's tests on Windows (audit 2026-11-01, S11).

Linux confines them with Landlock (syrax._confine). Windows has no Landlock; it has Mandatory Integrity Control, and
that is what this module uses. Standard library only (ctypes), nothing to install:

- ``boundary(writable)`` (in the server, before the run): the given folders get a Low integrity label, so a Low process
  may write them; the secrets folder (syrax.paths) gets a Medium label with no-read-up, so a Low process may not
  even read the keys. After the run the folders get their Medium label back.
- ``wrap(cmd)``: the command runs under this file as a launcher. The launcher puts itself in a Job Object that kills
  every process in it when the launcher ends (a timeout that kills the launcher takes pytest and whatever it started
  with it), lowers its own token to Low integrity, empties the environment of credentials (_confine.scrub_env) and
  then runs the command. Everything it starts is Low too.

A Low integrity process cannot write to anything with the default (Medium) label: the repository, the journal, the
user's files, the registry outside its own Low hive. It can still read what the user can read, except the secrets
folder, and it can still reach the network; Landlock on Linux limits both further (the audit's open note).

The launcher fails closed: when its token cannot be lowered, nothing runs (exit 126). It is a judge file
(devloop.JUDGES): only a human changes what confines SYRAX's own code.
"""

import contextlib
import os
import subprocess
import sys
from typing import Iterable, Iterator, List

LOW_WRITABLE = "S:(ML;OICI;NW;;;LW)"  # Low label, inherited by files and folders: Low processes may write here
MEDIUM = "S:(ML;OICI;NW;;;ME)"  # the default label, explicit
SECRETS = "S:(ML;OICI;NWNRNX;;;ME)"  # Medium, and a Low process may not read or run it either
LOW_SID = "S-1-16-4096"

_SE_FILE_OBJECT = 1
_LABEL_SECURITY_INFORMATION = 0x10
_SDDL_REVISION_1 = 1
_TOKEN_QUERY, _TOKEN_ADJUST_DEFAULT = 0x0008, 0x0080
_TOKEN_INTEGRITY_LEVEL = 25
_SE_GROUP_INTEGRITY = 0x20
_JOB_EXTENDED_LIMIT_INFORMATION = 9
_JOB_KILL_ON_JOB_CLOSE = 0x2000


def available() -> bool:
    return sys.platform == "win32"


def _dlls():
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi.GetSecurityDescriptorSacl.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    advapi.GetSecurityDescriptorSacl.restype = wintypes.BOOL
    advapi.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    advapi.SetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertStringSidToSidW.restype = wintypes.BOOL
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.restype = wintypes.DWORD
    advapi.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    advapi.SetTokenInformation.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    return ctypes, wintypes, advapi, kernel


def set_label(path: str, sddl: str) -> None:
    """Give `path` (a file or a folder, and what it holds through inheritance) the mandatory label in `sddl`.
    Raises OSError when Windows refuses."""
    ctypes, wintypes, advapi, kernel = _dlls()
    sd = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, _SDDL_REVISION_1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present, defaulted, sacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
        if not advapi.GetSecurityDescriptorSacl(sd, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        err = advapi.SetNamedSecurityInfoW(str(path), _SE_FILE_OBJECT, _LABEL_SECURITY_INFORMATION, None, None, None, sacl)
        if err:
            raise ctypes.WinError(err, f"labelling {path}")
    finally:
        kernel.LocalFree(sd)


def protect_secrets() -> None:
    """The secrets folder: no-read-up for Low processes (best effort; a missing folder has nothing to protect)."""
    from syrax import paths

    folder = paths.secrets_dir()
    if folder.is_dir():
        set_label(str(folder), SECRETS)


@contextlib.contextmanager
def boundary(writable: Iterable) -> Iterator[None]:
    """Around a confined run, in the server: `writable` may be written by Low processes, the secrets folder may not be
    read by them; afterwards the folders are Medium again. A no-op off Windows. A label that cannot be set leaves the
    folder Medium, so the tests cannot write it and fail: closed, not open."""
    if not available():
        yield
        return
    folders: List[str] = [str(p) for p in writable]
    try:
        protect_secrets()
    except OSError:
        pass
    labelled = []
    for f in folders:
        try:
            set_label(f, LOW_WRITABLE)
            labelled.append(f)
        except OSError:
            pass
    try:
        yield
    finally:
        for f in labelled:
            if os.path.exists(f):
                try:
                    set_label(f, MEDIUM)
                except OSError:
                    pass


def wrap(cmd: list) -> list:
    """`cmd` run by the server's copy of this launcher (never the tree under test's); unchanged off Windows."""
    if not available():
        return list(cmd)
    return [sys.executable, os.path.abspath(__file__), "--", *map(str, cmd)]


def _kill_on_close_job():
    """Put this process in a new job that ends every process in it when its last handle (ours) closes."""
    ctypes, wintypes, advapi, kernel = _dlls()

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = _JOB_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, _JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    return job  # kept open for the launcher's life


def lower_to_low() -> None:
    """Lower this process's own token to Low integrity; its children inherit it. Raises OSError when refused."""
    ctypes, wintypes, advapi, kernel = _dlls()

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), _TOKEN_QUERY | _TOKEN_ADJUST_DEFAULT, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    sid = ctypes.c_void_p()
    try:
        if not advapi.ConvertStringSidToSidW(LOW_SID, ctypes.byref(sid)):
            raise ctypes.WinError(ctypes.get_last_error())
        label = SID_AND_ATTRIBUTES(sid, _SE_GROUP_INTEGRITY)
        size = ctypes.sizeof(label) + advapi.GetLengthSid(sid)
        if not advapi.SetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), size):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if sid:
            kernel.LocalFree(sid)
        kernel.CloseHandle(token)


def _main(argv: List[str]) -> int:
    """python _winconfine.py -- CMD ARGS...: job, Low integrity, clean environment, then CMD (fail closed)."""
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        sys.stderr.write("usage: _winconfine.py -- CMD ...\n")
        return 2
    cmd = argv[argv.index("--") + 1:]
    try:
        _kill_on_close_job()
    except OSError:
        pass  # inside a job that forbids nesting (old Windows): the timeout still kills the launcher
    try:
        lower_to_low()
    except OSError as e:
        sys.stderr.write(f"confinement failed, nothing ran: {e}\n")
        return 126
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(here))
    from syrax._confine import scrub_env

    env = dict(os.environ)
    scrub_env(env)  # tests need no credentials, as on Linux
    try:
        return subprocess.call(cmd, env=env)
    except OSError as e:
        sys.stderr.write(f"could not start {cmd[0]}: {e}\n")
        return 127


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
