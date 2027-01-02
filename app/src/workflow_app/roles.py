"""Role identity — declare_role / register_agent and role enforcement.

Design (§2.4, §4): every agent declares its role at boot (replacing
declare-role.sh); the app records pid, harness, role, task. A running agent
registers itself with register_agent (human-launched agents, agents that
survived an app restart, agents on a node joining late, re-registration after
server recovery).

Rules carried over from v6:
- An unclaimed session is a plane by default; re-declaring a DIFFERENT role
  is blocked.
- Helper is human-declarable only (user ruling 2026-12-16): an agent
  cannot declare or register itself as helper. The human binds a session
  pid as helper from the board or the CLI (bind-helper); the binding is
  an agents row with bound_by='human' and the process start time recorded,
  exempt from heartbeat freshness — liveness is the process itself (pid
  alive, agent cmdline, start time unchanged, so pid reuse does not
  inherit the grant). While a pid is bound, declare_role / register_agent
  for that pid are refused until the human unbinds. The grant is
  human-owned in both directions.
- There is no reviewer role: review is done by the plane's
  review-subagent (a plane subagent, not a declared workflow agent) and
  record_review is plane-called. declare_role / register_agent with
  role='reviewer' are refused by name (REVIEWER_ROLE_REFUSAL).
- The node must be registered via install before its agents register (Phase 1
  note: agents.node_id is a FK to nodes.node_id, so the DB enforces it too).
- A plane claims a project by declaring with project_id; for a running
  orchestration unit (node_id, project_id) is unique — one live plane per
  (node, project). A stale plane (heartbeat older than stale_after) does not
  block, and a plane re-declaring a different project releases the old one.
- A worker claims only the task it declared (enforced in worker.claim).
- The agent identity is pid + harness (+ cmdline when the caller knows it);
  the registered identity is preferred over a comm check, so node launchers
  register correctly (v6.6.10 lock-refresh pid gate, carried over).

Role enforcement: workers call MCP directly, and the restriction is enforced
by the app per role, not by trust. Tools that need a role call require_role()
with the caller's agent_id. An unregistered caller counts as the plane
(unclaimed = plane); a registered caller must hold one of the required roles.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from workflow_app import __version__
from workflow_app.config import HOT, STALE_AFTER
from workflow_app.db import Engine, now_epoch, parse_json, use_actor
from workflow_app.project_notes import fetch_project_notes

ROLES = ("plane", "worker", "helper", "scoper")

# The roles an agent may declare for itself. Helper is not among them:
# only the human grants it, by binding the session pid (bind_helper).
AGENT_DECLARABLE_ROLES = ("plane", "worker", "scoper")

REVIEWER_ROLE_REFUSAL = (
    "reviewer is not a role: review is done by the plane's "
    "review-subagent (a plane subagent — it does not declare_role, "
    "claim, or spawn as a workflow agent) and record_review is "
    "plane-called"
)

HELPER_REFUSAL = (
    "helper is human-declarable only: an agent cannot declare or register "
    "itself as helper. Ask the human to bind your session pid as helper "
    "from the board (Projects -> Helper binding) or the CLI "
    "(`workflow-app bind-helper --pid <pid> --harness <harness> "
    "--project-id <project-id>`)."
)


class RoleError(ValueError):
    """A role declaration or registration is refused."""


def compose_agent_id(pid: int | None, harness: str | None, cmdline: str | None = None) -> str:
    """The registered identity: pid + harness (+ cmdline when known)."""
    if pid is not None and harness:
        base = f"{harness}:{pid}"
        return f"{base}:{cmdline}" if cmdline else base
    return f"anon:{uuid.uuid4().hex}"


# --- live-process identity (helper binding liveness) -----------------------
# The POSIX hook scripts carry the same is_agent_cmd matcher in shell; the
# Windows hooks delegate process discovery to the app CLI, so the logic lives
# here once. The matcher covers native executables, npm .cmd shims, and the
# node/cmd wrappers those shims use.

_CMD_TOKEN_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')
_AGENT_STEMS = ("claude", "codex")
_WRAPPER_STEMS = {
    "sh", "bash", "dash", "zsh", "node", "nodejs", "cmd", "powershell",
    "pwsh", "python", "python3", "py",
}
_WRAPPER_SWITCHES = {
    "-c", "-m", "-file", "-command", "-encodedcommand", "-noprofile",
    "-noninteractive", "-executionpolicy", "-version", "/c", "/k", "/d", "/s",
}
_WRAPPER_WORDS = {"call", "start", "&"}
_EXEC_SUFFIXES = (".exe", ".cmd", ".bat", ".com", ".ps1", ".js", ".mjs", ".cjs")


def _cmd_tokens(cmdline: str) -> list[str]:
    tokens: list[str] = []
    for quoted, single, plain in _CMD_TOKEN_RE.findall(cmdline or ""):
        token = quoted or single or plain
        if token:
            tokens.append(token)
    return tokens


def _basename_any(path: str) -> str:
    return re.split(r"[\\/]", path.strip().strip("\"'"))[-1]


def _stem_any(token: str) -> str:
    base = _basename_any(token).lower()
    for suffix in _EXEC_SUFFIXES:
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def _agent_from_token(token: str) -> str | None:
    stem = _stem_any(token)
    if stem in _AGENT_STEMS:
        return stem
    normalized = token.replace("\\", "/").lower()
    if "/@openai/codex/" in normalized or normalized.endswith("/codex.js"):
        return "codex"
    if "/@anthropic-ai/claude-code/" in normalized or "/claude-code/" in normalized:
        return "claude"
    return None


def agent_from_cmdline(cmdline: str) -> str | None:
    """The harness name carried by a process command line, or None."""
    tokens = _cmd_tokens(cmdline)
    if not tokens:
        return None
    first = _stem_any(tokens[0])
    direct = _agent_from_token(tokens[0])
    if direct:
        return direct
    if first not in _WRAPPER_STEMS:
        return None
    for token in tokens[1:]:
        lowered = token.lower()
        if lowered in _WRAPPER_SWITCHES or lowered in _WRAPPER_WORDS:
            continue
        if lowered.startswith("-"):
            continue
        found = _agent_from_token(token)
        if found:
            return found
        if _stem_any(token) in _WRAPPER_STEMS:
            continue
        return None
    return None


def is_agent_cmd(cmdline: str) -> bool:
    """True for a direct agent executable or a shell/node/cmd wrapper around
    one. Handles both POSIX and Windows path separators and extensions."""
    return agent_from_cmdline(cmdline) is not None


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    _iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)
    _PTR_SIZE = ctypes.sizeof(ctypes.c_void_p)
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _PROCESS_QUERY_INFORMATION = 0x0400
    _PROCESS_VM_READ = 0x0010
    _PROCESS_TERMINATE = 0x0001
    _SYNCHRONIZE = 0x00100000
    _ERROR_INSUFFICIENT_BUFFER = 122
    _ERROR_ACCESS_DENIED = 5
    _CREATE_NO_WINDOW = 0x08000000
    _STILL_ACTIVE = 259
    _WAIT_OBJECT_0 = 0
    _WAIT_TIMEOUT = 0x102

    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
    ]
    _k32.ReadProcessMemory.restype = wintypes.BOOL
    _k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
    ]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.Process32FirstW.restype = wintypes.BOOL
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.Process32NextW.restype = wintypes.BOOL
    _ntdll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
        wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
    ]
    _ntdll.NtQueryInformationProcess.restype = wintypes.ULONG
    _iphlp.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
        wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
    ]
    _iphlp.GetExtendedTcpTable.restype = wintypes.DWORD

    class _PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_void_p),
            ("InheritedFromUniqueProcessId", ctypes.c_void_p),
        ]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    class _MIB_TCP6ROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("ucLocalAddr", ctypes.c_ubyte * 16),
            ("dwLocalScopeId", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("ucRemoteAddr", ctypes.c_ubyte * 16),
            ("dwRemoteScopeId", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwState", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    def _open_process(pid: int, access: int) -> int | None:
        if pid <= 0:
            return None
        handle = _k32.OpenProcess(access, False, int(pid))
        return int(handle) if handle else None

    def _close_handle(handle: int) -> None:
        try:
            _k32.CloseHandle(handle)
        except Exception:
            pass

    def _read_process_memory(handle: int, address: int, size: int) -> bytes | None:
        if not address or size <= 0:
            return None
        buf = ctypes.create_string_buffer(size)
        read = ctypes.c_size_t()
        ok = _k32.ReadProcessMemory(
            handle, ctypes.c_void_p(address), buf, size, ctypes.byref(read)
        )
        if not ok:
            return None
        return buf.raw[: read.value]

    def _read_unicode_string(handle: int, address: int) -> str:
        head_size = _PTR_SIZE * 2
        raw = _read_process_memory(handle, address, head_size)
        if not raw or len(raw) < 4:
            return ""
        length = int.from_bytes(raw[:2], "little")
        if length <= 0 or length > 65535:
            return ""
        buf_ptr = int.from_bytes(raw[_PTR_SIZE : _PTR_SIZE * 2], "little")
        data = _read_process_memory(handle, buf_ptr, length)
        return data.decode("utf-16-le", "replace") if data else ""

    def _query_pbi(handle: int) -> _PROCESS_BASIC_INFORMATION | None:
        pbi = _PROCESS_BASIC_INFORMATION()
        returned = wintypes.ULONG()
        status = _ntdll.NtQueryInformationProcess(
            handle, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(returned)
        )
        return pbi if status == 0 else None

    def _windows_peb_details(pid: int) -> tuple[str, str, int | None]:
        handle = _open_process(pid, _PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ)
        if handle is None:
            return "", "", None
        try:
            pbi = _query_pbi(handle)
            if pbi is None:
                return "", "", None
            ppid = int(pbi.InheritedFromUniqueProcessId or 0) or None
            peb = int(pbi.PebBaseAddress or 0)
            params_off = 0x20 if _PTR_SIZE == 8 else 0x10
            raw_params = _read_process_memory(handle, peb + params_off, _PTR_SIZE)
            if not raw_params:
                return "", "", ppid
            params = int.from_bytes(raw_params, "little")
            cmd_off = 0x70 if _PTR_SIZE == 8 else 0x40
            cwd_off = 0x38 if _PTR_SIZE == 8 else 0x24
            return (
                _read_unicode_string(handle, params + cmd_off),
                _read_unicode_string(handle, params + cwd_off),
                ppid,
            )
        finally:
            _close_handle(handle)

    def _windows_image_path(pid: int) -> str:
        handle = _open_process(
            pid, _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE
        )
        if handle is None:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if _k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            _close_handle(handle)

    def _windows_cim_cmdline(pid: int) -> str:
        ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        if not ps:
            return ""
        script = (
            "$p = Get-CimInstance Win32_Process -Filter "
            f"'ProcessId = {int(pid)}' -ErrorAction SilentlyContinue; "
            "if ($p) { $p.CommandLine }"
        )
        try:
            out = subprocess.run(
                [ps, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, timeout=5,
                creationflags=_CREATE_NO_WINDOW,
            )
            return out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def _windows_parent_map() -> dict[int, int]:
        snapshot = _k32.CreateToolhelp32Snapshot(0x2, 0)
        if not snapshot or int(snapshot) == -1:
            return {}
        result: dict[int, int] = {}
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            if _k32.Process32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                    if not _k32.Process32NextW(snapshot, ctypes.byref(entry)):
                        break
        finally:
            _close_handle(snapshot)
        return result

    def _windows_listening_pids(port: int) -> set[int]:
        owners: set[int] = set()
        for family, row_type in (
            (2, _MIB_TCPROW_OWNER_PID),               # AF_INET
            (23, _MIB_TCP6ROW_OWNER_PID),             # AF_INET6
        ):
            size = wintypes.DWORD(0)
            status = _iphlp.GetExtendedTcpTable(
                None, ctypes.byref(size), False, family, 3, 0
            )
            if status != _ERROR_INSUFFICIENT_BUFFER:
                continue
            buf = ctypes.create_string_buffer(size.value)
            status = _iphlp.GetExtendedTcpTable(
                ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(size),
                False, family, 3, 0,
            )
            if status != 0 or len(buf.raw) < 4:
                continue
            count = int.from_bytes(buf.raw[:4], "little")
            offset = 4
            row_size = ctypes.sizeof(row_type)
            for _ in range(count):
                raw = buf.raw[offset : offset + row_size]
                if len(raw) < row_size:
                    break
                row = row_type.from_buffer_copy(raw)
                if socket.ntohs(int(row.dwLocalPort) & 0xFFFF) == port:
                    owners.add(int(row.dwOwningPid))
                offset += row_size
        return owners

    def _windows_start_time(pid: int) -> int | None:
        handle = _open_process(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
        if handle is None:
            handle = _open_process(pid, _PROCESS_QUERY_INFORMATION)
        if handle is None:
            return None
        try:
            created = wintypes.FILETIME()
            exited = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            if not _k32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user),
            ):
                return None
            return (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
        finally:
            _close_handle(handle)

    def _windows_pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        handle = _open_process(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
        if handle is None:
            # Access denied means the process exists but is protected; any
            # other failure (invalid parameter) means it is gone.
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            wait = _k32.WaitForSingleObject(handle, 0)
            if wait == _WAIT_TIMEOUT:
                return True
            if wait == _WAIT_OBJECT_0:
                return False
            code = wintypes.DWORD()
            if _k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return int(code.value) == _STILL_ACTIVE
            return False
        finally:
            _close_handle(handle)

    def _windows_descendants(pid: int) -> list[int]:
        children: dict[int, list[int]] = {}
        for child, parent in _windows_parent_map().items():
            children.setdefault(parent, []).append(child)
        ordered: list[int] = []
        queue = [pid]
        seen = {pid}
        while queue:
            current = queue.pop(0)
            for child in children.get(current, []):
                if child in seen:
                    continue
                seen.add(child)
                ordered.append(child)
                queue.append(child)
        return ordered

    def _windows_terminate_pid(pid: int) -> bool:
        handle = _open_process(pid, _PROCESS_TERMINATE)
        if handle is None:
            return False
        try:
            return bool(_k32.TerminateProcess(handle, 1))
        finally:
            _close_handle(handle)

    def _windows_terminate_tree(pid: int) -> bool:
        if not _windows_pid_alive(pid):
            return False
        descendants = list(reversed(_windows_descendants(pid)))
        killed = False
        for target in [*descendants, pid]:
            if _windows_terminate_pid(target):
                killed = True
        return killed


def proc_cmdline(pid: int) -> str:
    """The process command line. Linux: /proc; macOS/BSD: ps; Windows:
    PEB first (works under the Codex sandbox), then CIM, then image path."""
    if os.name == "nt":
        cmdline, _, _ = _windows_peb_details(pid)
        if cmdline.strip():
            return cmdline.strip()
        cmdline = _windows_cim_cmdline(pid)
        if cmdline:
            return cmdline
        return _windows_image_path(pid)
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def proc_cwd(pid: int) -> str:
    """The live working directory of a process, or '' when unreadable."""
    if os.name == "nt":
        _, cwd, _ = _windows_peb_details(pid)
        return cwd
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True, text=True, timeout=5,
        )
        for line in out.stdout.splitlines():
            if line.startswith("n"):
                return line[1:]
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def proc_parent_pid(pid: int) -> int | None:
    """The parent process id, or None when it cannot be read."""
    if os.name == "nt":
        parent = _windows_parent_map().get(int(pid))
        if parent:
            return parent
        handle = _open_process(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
        if handle is None:
            return None
        try:
            pbi = _query_pbi(handle)
            if pbi is None or not pbi.InheritedFromUniqueProcessId:
                return None
            return int(pbi.InheritedFromUniqueProcessId)
        finally:
            _close_handle(handle)
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace")
        return int(status.split("PPid:")[1].split()[0])
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
        text = out.stdout.strip()
        return int(text) if text else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def find_agent_pid(start_pid: int | None = None) -> int | None:
    """Walk up from start_pid (default: this process) to the agent CLI
    process. The Windows hooks rely on the CLI doing this walk because WMI is
    unavailable inside the Codex sandbox."""
    pid = int(start_pid or os.getpid())
    seen: set[int] = set()
    while pid and pid not in (0, 1) and pid not in seen:
        seen.add(pid)
        ppid = proc_parent_pid(pid)
        if not ppid or ppid == pid:
            return None
        if is_agent_cmd(proc_cmdline(ppid)):
            return ppid
        pid = ppid
    return None


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        try:
            return _windows_pid_alive(int(pid))
        except (OSError, ValueError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        if Path("/proc").is_dir():
            return True
        try:
            state = subprocess.run(
                ["ps", "-o", "state=", "-p", str(pid)],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return True
        return not state.upper().startswith("Z")
    end = stat.rfind(")")
    fields = stat[end + 1:].split() if end >= 0 else []
    if fields and fields[0] == "Z":
        return False
    return True


def process_start_time(pid: int) -> int | None:
    """A process start stamp, stable for the life of the process and
    different for a later process reusing the pid. Linux uses clock ticks
    since boot, macOS epoch seconds, and Windows the FILETIME creation
    stamp. None when it cannot be read."""
    if os.name == "nt":
        return _windows_start_time(pid)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        # comm (field 2) may contain spaces/parens; fields after the last
        # ')' start at field 3 (state), so starttime (field 22) is index 19.
        fields = stat.rsplit(")", 1)[1].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
        text = " ".join(out.stdout.split())
        if not text:
            return None
        from datetime import datetime

        return int(datetime.strptime(text, "%a %b %d %H:%M:%S %Y").timestamp())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def pid_holds_port(pid: int, port: int) -> bool:
    """True when pid owns a listening TCP socket on the port."""
    if os.name == "nt":
        return int(pid) in _windows_listening_pids(int(port))
    try:
        hexport = f"{port:04X}"
    except (TypeError, ValueError):
        return False
    inodes: set[str] = set()
    for name in ("tcp", "tcp6"):
        try:
            lines = Path(f"/proc/net/{name}").read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[1].split(":")[-1] != hexport or parts[3] != "0A":
                continue
            inode = parts[9]
            if inode != "0":
                inodes.add(inode)
    if not inodes:
        return False
    fd_dir = Path(f"/proc/{pid}/fd")
    try:
        for fd in fd_dir.iterdir():
            try:
                link = os.readlink(fd)
            except OSError:
                continue
            if link.startswith("socket:[") and link[8:-1] in inodes:
                return True
    except OSError:
        return False
    return False


def terminate_process_tree(pid: int) -> bool:
    """Force-terminate a process and its children. Returns False when the
    process was already gone."""
    target_pid = int(pid)
    if not pid_alive(target_pid):
        return False
    if os.name == "nt":
        try:
            _windows_terminate_tree(target_pid)
        except OSError:
            pass
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if not pid_alive(target_pid):
                return True
            time.sleep(0.05)
        taskkill = shutil.which("taskkill.exe") or shutil.which("taskkill")
        if taskkill:
            try:
                result = subprocess.run(
                    [taskkill, "/PID", str(target_pid), "/T", "/F"],
                    capture_output=True, text=True, timeout=15,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if result.returncode == 0:
                    deadline = time.time() + 5.0
                    while time.time() < deadline:
                        if not pid_alive(target_pid):
                            return True
                        time.sleep(0.05)
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            os.kill(target_pid, signal.SIGTERM)
            deadline = time.time() + 2.0
            while time.time() < deadline:
                if not pid_alive(target_pid):
                    return True
                time.sleep(0.05)
            return not pid_alive(target_pid)
        except (ProcessLookupError, PermissionError, OSError):
            return False
    signalled = False
    try:
        os.killpg(pid, signal.SIGTERM)
        signalled = True
    except (ProcessLookupError, PermissionError):
        pass
    try:
        os.kill(pid, signal.SIGTERM)
        signalled = True
    except (ProcessLookupError, PermissionError):
        pass
    if not signalled:
        return False
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    for killer in (
        lambda: os.killpg(pid, signal.SIGKILL),
        lambda: os.kill(pid, signal.SIGKILL),
    ):
        try:
            killer()
        except (ProcessLookupError, PermissionError):
            pass
    return not pid_alive(pid)


def helper_binding_live(row: dict[str, Any]) -> bool:
    """True when a human-bound helper row still names the live process it
    was granted to: pid alive, cmdline is an agent CLI, and the process
    start time matches the recorded value (pid reuse fails the start-time
    check). Exempt from heartbeat freshness by design — a maintenance
    session may never call an MCP tool."""
    pid = row.get("pid")
    recorded = row.get("process_start_time")
    if not pid or recorded is None:
        return False
    pid = int(pid)
    if not pid_alive(pid):
        return False
    if not is_agent_cmd(proc_cmdline(pid)):
        return False
    return process_start_time(pid) == int(recorded)


def agent_process_live(row: dict[str, Any]) -> bool:
    """True when an agent row still names a live harness process.

    A waiting Codex session does not call MCP tools while a long task
    runs, so its heartbeat can age out while the process is still alive.
    Heartbeat freshness is therefore not death evidence: a local row is
    kept/woken while its pid is alive and its readable cmdline still
    matches the recorded harness. Only real harness rows (claude/codex)
    have process evidence; rows without a pid or with another harness
    return False (the heartbeat path decides).
    """
    pid = row.get("pid")
    if pid is None:
        return False
    harness = row.get("harness")
    if harness not in ("claude", "codex"):
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or not pid_alive(pid):
        return False
    cmdline = proc_cmdline(pid)
    if cmdline and agent_from_cmdline(cmdline) != harness:
        return False
    return True


def _signal_fresh(value: Any, now: int, stale_after: int) -> bool:
    """True when an epoch-second liveness signal is within stale_after."""
    if value is None:
        return False
    try:
        return int(now) - int(value) <= int(stale_after) * 60
    except (TypeError, ValueError):
        return False


def agent_live(
    row: dict[str, Any] | None,
    *,
    now: int | None = None,
    stale_after: int = STALE_AFTER,
    worklog_at: Any = None,
    local_node_id: str | None = None,
) -> bool:
    """The shared plane/worker liveness verdict.

    An agent is live while any liveness evidence is fresh: its heartbeat
    or latest worklog is within stale_after, or its local harness process
    is still alive. A row on another node is not pid-probed locally when
    local_node_id is supplied. The reaper, wake, routing, board, pause,
    claim and liveness reporting paths all use this rule so a waiting
    session cannot be called dead by one path while another keeps it.
    """
    if not row:
        return False
    now_value = now_epoch() if now is None else int(now)
    if _signal_fresh(row.get("last_heartbeat"), now_value, stale_after):
        return True
    if _signal_fresh(worklog_at, now_value, stale_after):
        return True
    # Registered ETA wake point: a declared long-running wait is
    # liveness evidence until ETA + backoff horizon, not death.
    eta_at = row.get("wake_eta_at")
    if eta_at and now_value <= int(eta_at) + 3600:
        return True
    if local_node_id is not None:
        row_node = row.get("node_id")
        if row_node is not None and str(row_node) != str(local_node_id):
            return False
    return agent_process_live(row)


def _check_pid(pid: int | None) -> None:
    """Reject pid 0 / negative pids (first-day phantom, 2026-12-17).

    A boot walk that finds no harness ancestor must not declare pid 0:
    it minted a phantom claude:0 agent row beside the real session.
    pid is optional (anon identity), but when given it must name a
    real process: a positive integer.
    """
    if pid is not None and pid <= 0:
        raise RoleError(
            f"pid {pid} is not a real process id — pass the harness "
            "process pid (walk up from $PPID to the claude/codex "
            "ancestor), or omit pid; pid 0 registers a phantom agent"
        )


def _node_is_registered(engine: Engine, node_id: str) -> bool:
    """True when install registered the node (a row in the nodes table)."""
    row = engine.fetchone("SELECT 1 AS ok FROM nodes WHERE node_id = %s", (node_id,))
    return row is not None


def _check_node(engine: Engine, node_id: str | None) -> None:
    if node_id is not None and not _node_is_registered(engine, node_id):
        raise RoleError(f"node {node_id!r} is not registered via install")


def _ladder_value(engine: Engine, key: str, default: int) -> int:
    """A ladder constant from the global config, falling back to the default."""
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' AND config_key = %s",
        (f"ladder.{key}",),
    )
    if row is None:
        return default
    try:
        return int(row["config_value"])
    except (TypeError, ValueError):
        return default


def _check_plane_uniqueness(
    engine: Engine, agent_id: str, node_id: str, project_id: str
) -> None:
    """Refuse when another LIVE plane on this node already holds the project.

    (node_id, project_id) is unique among running orchestration units: two
    planes on the same node cannot claim the same project at the same time.
    A dead plane (no fresh heartbeat/worklog and no live local harness
    process) does not block — it has effectively released the project.
    Re-declaring the same project by the same agent is fine (self is
    excluded).
    """
    stale_after = _ladder_value(engine, "stale_after", STALE_AFTER)
    now = now_epoch()
    rows = engine.fetchall(
        """SELECT a.agent_id, a.pid, a.harness, a.node_id,
                  a.last_heartbeat,
                  (SELECT MAX(w.created_at) FROM worklog w
                   WHERE w.agent_id = a.agent_id) AS last_worklog
           FROM agents a
           WHERE a.role = 'plane' AND a.node_id = %s
             AND a.project_id = %s AND a.agent_id <> %s""",
        (node_id, project_id, agent_id),
    )
    clash = next(
        (
            row for row in rows
            if agent_live(
                row, now=now, stale_after=stale_after,
                worklog_at=row.get("last_worklog"),
                local_node_id=node_id,
            )
        ),
        None,
    )
    if clash is not None:
        raise RoleError(
            f"project {project_id!r} is already claimed by live plane "
            f"{clash['agent_id']!r} on node {node_id!r}"
        )


def _inherited_held_at(engine: Engine, agent_id: str,
                       node_id: str | None) -> int | None:
    """Held stamp a re-registering agent inherits on a paused node.

    Shutdown (heartbeat held+handoff) deletes the agents row, so a
    queued wake delivered afterwards re-registers the same agent_id
    with held_at NULL and the pause nudge fired again — the
    2027-01-02 pause/shutdown wake loop. When this agent's own
    agent_shutdown notice belongs to the current pause (written at or
    after paused_at, or the shutdown itself set the pause, which
    stamps paused_at a beat after the notice and paused_by = the
    agent), the wind-down survives the delete/re-register cycle.
    A genuinely new successor has no such notice and still gets its
    one pause wake; resume clears held_at node-wide as before.
    """
    if not node_id:
        return None
    node = engine.fetchone(
        "SELECT paused, paused_at, paused_by FROM nodes WHERE node_id = %s",
        (node_id,))
    if node is None or not node.get("paused"):
        return None
    paused_at = int(node.get("paused_at") or 0)
    rows = engine.fetchall(
        "SELECT body, created_at FROM notices "
        "WHERE notice_type = 'agent_shutdown' "
        "ORDER BY created_at DESC, notice_id DESC LIMIT 50", ())
    for row in rows:
        try:
            body = parse_json(row.get("body"))
        except Exception:  # noqa: BLE001 - a malformed body is not ours
            continue
        if not isinstance(body, dict) or body.get("agent_id") != agent_id:
            continue
        created_at = int(row.get("created_at") or 0)
        if created_at >= paused_at or node.get("paused_by") == agent_id:
            return created_at or paused_at or None
        return None  # latest own shutdown predates this pause: re-arm
    return None

def _upsert_agent(
    engine: Engine,
    agent_id: str,
    pid: int | None,
    harness: str | None,
    role: str,
    task_id: str | None,
    node_id: str | None,
    project_id: str | None = None,
    bound_by: str | None = None,
    process_start_time_value: int | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Insert or refresh the agents row for this identity. Returns the row."""
    if project_id is not None:
        project = engine.fetchone(
            "SELECT 1 AS ok FROM projects WHERE project_id = %s", (project_id,)
        )
        if project is None:
            raise RoleError(f"unknown project: {project_id!r}")
    if role == "plane" and project_id is not None and node_id is not None:
        _check_plane_uniqueness(engine, agent_id, node_id, project_id)
    now = now_epoch()
    held_at = _inherited_held_at(engine, agent_id, node_id)
    with engine.transaction():
        engine.execute(
            """INSERT INTO agents
               (agent_id, pid, harness, role, task_id, node_id, project_id,
                last_heartbeat, registered_at, bound_by, process_start_time,
                session_id, held_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (agent_id) DO UPDATE
               SET pid = EXCLUDED.pid, harness = EXCLUDED.harness, role = EXCLUDED.role,
                   task_id = EXCLUDED.task_id, node_id = EXCLUDED.node_id,
                   project_id = EXCLUDED.project_id, last_heartbeat = EXCLUDED.last_heartbeat,
                   bound_by = EXCLUDED.bound_by,
                   process_start_time = EXCLUDED.process_start_time,
                   session_id = COALESCE(EXCLUDED.session_id, agents.session_id),
                   held_at = COALESCE(agents.held_at, EXCLUDED.held_at)""",
            (agent_id, pid, harness, role, task_id, node_id, project_id, now, now,
             bound_by, process_start_time_value, session_id, held_at),
        )
    row = engine.fetchone("SELECT * FROM agents WHERE agent_id = %s", (agent_id,))
    assert row is not None  # inserted above, in the same transaction
    return row


def resolve_project_from_cwd(
    engine: Engine, cwd: str, node_id: str | None = None
) -> str:
    """Resolve the project for a session cwd (resolve, don't template):
    the project_locations repo that is the cwd or its longest ancestor.
    Refuses when the cwd is under no registered repo, or when different
    projects claim the same repo path and no node disambiguates."""
    cwd_abs = os.path.normpath(os.path.abspath(cwd))
    if node_id is not None:
        rows = engine.fetchall(
            "SELECT project_id, repo FROM project_locations WHERE node_id = %s",
            (node_id,),
        )
    else:
        rows = engine.fetchall(
            "SELECT project_id, repo FROM project_locations", ()
        )
    matches: list[tuple[int, str]] = []
    for row in rows:
        repo = os.path.normpath(os.path.abspath(str(row.get("repo") or "")))
        try:
            contained = os.path.commonpath(
                [os.path.normcase(cwd_abs), os.path.normcase(repo)]
            ) == os.path.normcase(repo)
        except ValueError:
            contained = False
        if contained:
            matches.append((len(repo), str(row["project_id"])))
    if not matches:
        raise RoleError(
            f"cwd {cwd!r} is under no registered project repo"
            + (f" on node {node_id!r}" if node_id else "")
            + " — register the project first (workflow-app init), or "
            "declare with an explicit project_id"
        )
    longest = max(length for length, _ in matches)
    project_ids = sorted({pid for length, pid in matches if length == longest})
    if len(project_ids) > 1:
        raise RoleError(
            f"cwd {cwd!r} matches multiple projects {project_ids} — "
            "declare with an explicit project_id"
        )
    return project_ids[0]


def _bound_helper_row(engine: Engine, pid: int) -> dict[str, Any] | None:
    """The human-bound helper row for a pid, live or dead, or None."""
    return engine.fetchone(
        """SELECT * FROM agents
           WHERE pid = %s AND role = 'helper' AND bound_by = 'human'
           ORDER BY last_heartbeat DESC LIMIT 1""",
        (pid,),
    )


def _check_not_bound(engine: Engine, pid: int | None) -> None:
    """Refuse declare/register for a human-bound pid. A dead binding
    (process gone or pid reused) is cleared instead — the grant died
    with the process it named, and the new process must not be blocked
    by it or inherit it."""
    if pid is None:
        return
    row = _bound_helper_row(engine, pid)
    if row is None:
        return
    if helper_binding_live(row):
        raise RoleError(
            f"pid {pid} is bound as helper by the human — declare_role / "
            "register_agent are refused for a bound pid until the human "
            "unbinds it (board Projects -> Helper binding, or "
            "`workflow-app unbind-helper --pid "
            f"{pid}`)"
        )
    with engine.transaction():
        engine.execute("DELETE FROM agents WHERE agent_id = %s", (row["agent_id"],))


def bind_helper(
    engine: Engine,
    pid: int,
    harness: str,
    project_id: str,
    node_id: str | None = None,
) -> dict[str, Any]:
    """Bind a live session pid as helper (human action, board/CLI only —
    never an MCP tool). Records pid, harness, project, process start
    time, bound-by human. Refuses a pid that is not a live agent CLI
    process: the grant names a process, not a number."""
    from workflow_app.audit import record_audit

    use_actor("human")
    if harness not in ("claude", "codex"):
        raise RoleError(f"unknown harness {harness!r} (only claude and codex)")
    _check_pid(pid)
    if not pid_alive(pid):
        raise RoleError(f"pid {pid} is not alive — nothing to bind")
    cmdline = proc_cmdline(pid)
    if not is_agent_cmd(cmdline):
        raise RoleError(
            f"pid {pid} is not an agent CLI process (cmdline: {cmdline!r}) "
            "— refusing to bind a non-agent process as helper"
        )
    start_time = process_start_time(pid)
    if start_time is None:
        raise RoleError(
            f"cannot read the process start time for pid {pid} — "
            "refusing to bind without the pid-reuse check"
        )
    _check_node(engine, node_id)
    agent_id = compose_agent_id(pid, harness)
    with engine.transaction():
        row = _upsert_agent(
            engine, agent_id, pid, harness, "helper", None, node_id,
            project_id, bound_by="human", process_start_time_value=start_time,
        )
        record_audit(engine, "agent", agent_id, "bind-helper", "human")
    return row


def unbind_helper(
    engine: Engine, pid: int, harness: str | None = None
) -> dict[str, Any]:
    """Revoke the helper binding for a pid (human action). Deletes the
    helper row; the session falls back to the plane default. Returns
    {pid, unbound: [agent_id, ...]}."""
    from workflow_app.audit import record_audit

    use_actor("human")
    if harness:
        rows = engine.fetchall(
            "SELECT agent_id FROM agents WHERE pid = %s AND harness = %s "
            "AND role = 'helper'",
            (pid, harness),
        )
    else:
        rows = engine.fetchall(
            "SELECT agent_id FROM agents WHERE pid = %s AND role = 'helper'",
            (pid,),
        )
    unbound = [str(row["agent_id"]) for row in rows]
    with engine.transaction():
        for agent_id in unbound:
            engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
            record_audit(engine, "agent", agent_id, "unbind-helper", "human")
    return {"pid": pid, "unbound": unbound}


def list_helper_bindings(engine: Engine) -> list[dict[str, Any]]:
    """All helper rows with computed liveness, for the board."""
    rows = engine.fetchall(
        "SELECT * FROM agents WHERE role = 'helper' ORDER BY pid", ()
    )
    out = []
    for row in rows:
        entry = dict(row)
        entry["live"] = bool(
            row.get("bound_by") == "human" and helper_binding_live(row)
        )
        out.append(entry)
    return out


def declare_role(
    engine: Engine,
    role: str,
    task_id: str | None = None,
    pid: int | None = None,
    harness: str | None = None,
    node_id: str | None = None,
    cmdline: str | None = None,
    project_id: str | None = None,
    cwd: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Declare this session's role. Re-declaring a DIFFERENT role is blocked.

    Returns the agents row (with last_heartbeat = now). An agent that never
    declares is a plane by default (see require_role).

    Helper cannot be declared here — it is human-declarable only (the
    human binds the session pid; see bind_helper). A pid the human has
    bound as helper cannot declare any role until unbound.

    A plane declares with project_id to claim the project it manages; a
    plane without a project_id has claimed nothing and its management tools
    refuse to act until it does. A worker declares with task_id — the task
    it will claim; a worker with no declared task_id claims nothing.

    When project_id is absent and cwd is given, the project is resolved
    from the cwd via project_locations (the declare-set commands pass
    their cwd; command bodies carry no baked-in project_id). An
    unregistered cwd is refused.
    """
    if role == "helper":
        raise RoleError(HELPER_REFUSAL)
    if role == "reviewer":
        raise RoleError(REVIEWER_ROLE_REFUSAL)
    if role not in ROLES:
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    _check_pid(pid)
    _check_node(engine, node_id)
    _check_not_bound(engine, pid)
    if project_id is None and cwd:
        project_id = resolve_project_from_cwd(engine, cwd, node_id)
    agent_id = compose_agent_id(pid, harness, cmdline)
    use_actor(agent_id)
    existing = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
    if existing is not None and existing["role"] != role:
        raise RoleError(
            f"agent {agent_id} already declared as {existing['role']!r}; "
            f"re-declaring a different role ({role!r}) is blocked"
        )
    return _upsert_agent(engine, agent_id, pid, harness, role, task_id, node_id, project_id,
                         session_id=session_id)


def register_agent(
    engine: Engine,
    agent_id: str | None = None,
    pid: int | None = None,
    harness: str | None = None,
    role: str | None = None,
    task_id: str | None = None,
    node_id: str | None = None,
    cmdline: str | None = None,
    project_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Register a running agent (spawn, rejoin, or after app restart).

    Idempotent: re-registering the same identity refreshes last_heartbeat and
    keeps the existing role unless a new one is given. A fresh registration
    without a role defaults to plane (unclaimed = plane).

    Helper cannot be registered here — it is human-declarable only (see
    bind_helper). A pid the human has bound as helper cannot register
    until unbound; a registration that would keep a helper role (refresh
    of a helper row) is refused the same way.
    """
    if role == "helper":
        raise RoleError(HELPER_REFUSAL)
    if role == "reviewer":
        raise RoleError(REVIEWER_ROLE_REFUSAL)
    _check_pid(pid)
    _check_node(engine, node_id)
    _check_not_bound(engine, pid)
    agent_id = agent_id or compose_agent_id(pid, harness, cmdline)
    use_actor(agent_id)
    existing = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
    if role is not None and role not in ROLES:
        raise RoleError(f"unknown role: {role!r} (expected one of {', '.join(ROLES)})")
    if existing is not None and existing["role"] == "helper":
        raise RoleError(HELPER_REFUSAL)
    if existing is not None and existing["role"] == "reviewer" and role is None:
        # A legacy reviewer row cannot be refreshed back to life.
        raise RoleError(REVIEWER_ROLE_REFUSAL)
    effective_role = role or (existing["role"] if existing is not None else "plane")
    return _upsert_agent(engine, agent_id, pid, harness, effective_role, task_id, node_id, project_id,
                         session_id=session_id)



def boot_state(engine: Engine, row: dict[str, Any]) -> dict[str, Any]:
    """The declare_role boot state block (2026-12-23, fix-plan C11).

    One authoritative read at boot: app version, migration ceiling,
    node, project, pending counts for this seat, and the ladder rung
    to register. Agents must not infer version/migration/pending state
    from the events feed or template text (the confabulated-version
    class). Pending counts are scoped like the read tools: plane =
    declared project (+ global rows), worker = declared task
    (+ global rows), helper/scoper = recipient role only.

    ``project_notes`` carries the standing project guidance for the
    agent's project (plane/scoper: declared project; worker: declared
    task's project; helper: only an explicitly bound project — helper
    is unscoped and must not receive a project's notes by default).
    """
    role = str(row.get("role") or "plane")
    task_id = row.get("task_id")
    project_id = row.get("project_id")
    if role in TASK_SCOPED_ROLES:
        scope_sql = "(task_id = %s OR task_id IS NULL)"
        scope_params: list[Any] = [task_id]
        decision_sql = "task_id = %s"
        decision_params: list[Any] = [task_id]
    elif role == "plane" and project_id:
        scope_sql = ("(task_id IN (SELECT task_id FROM tasks "
                     "WHERE project_id = %s) OR task_id IS NULL)")
        scope_params = [project_id]
        decision_sql = ("task_id IN (SELECT task_id FROM tasks "
                        "WHERE project_id = %s)")
        decision_params = [project_id]
    else:
        scope_sql = "1 = 1"
        scope_params = []
        decision_sql = "1 = 1"
        decision_params = []

    def _count(sql: str, params: list[Any]) -> int:
        found = engine.fetchone(sql, params)
        return int(found["n"]) if found is not None else 0

    pending_notices = _count(
        f"SELECT COUNT(*) AS n FROM notices WHERE is_pending "
        f"AND recipient_role = %s AND {scope_sql}",
        [role, *scope_params],
    )
    pending_inbox = _count(
        f"SELECT COUNT(*) AS n FROM inbox "
        f"WHERE status IN ('HELD', 'RELEASED') "
        f"AND recipient_role = %s AND {scope_sql}",
        [role, *scope_params],
    )
    held_decisions = _count(
        f"SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD' "
        f"AND {decision_sql}",
        decision_params,
    )
    ceiling: str | None = None
    try:
        migrations = engine.fetchall(
            "SELECT migration FROM schema_migrations ORDER BY migration"
        )
        if migrations:
            ceiling = str(migrations[-1]["migration"])
    except Exception:  # noqa: BLE001 — pre-migration DB: ceiling unknown
        ceiling = None
    db_version = None
    try:
        meta = engine.fetchone(
            "SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'"
        )
        db_version = meta["meta_value"] if meta is not None else None
    except Exception:  # noqa: BLE001 — app_meta may not exist yet
        db_version = None
    hot_minutes = _ladder_value(engine, "hot", HOT)
    notes_project_id = project_id
    if role == "worker" and task_id:
        task = engine.fetchone(
            "SELECT project_id FROM tasks WHERE task_id = %s", (task_id,)
        )
        if task is not None and task.get("project_id"):
            notes_project_id = task["project_id"]
    return {
        "version": __version__,
        "db_version": db_version,
        "migration_ceiling": ceiling,
        "node_id": row.get("node_id"),
        "project_id": project_id,
        "task_id": task_id,
        "role": role,
        "project_notes": fetch_project_notes(engine, notes_project_id),
        "project_notes_project_id": notes_project_id,
        "pending": {
            "notices": pending_notices,
            "inbox": pending_inbox,
            "held_decisions": held_decisions,
        },
        # Boot is a state change: ascent is mechanical, register HOT.
        "ladder": {
            "rung": "HOT",
            "minutes": hot_minutes,
            "cron": f"*/{hot_minutes} * * * *",
        },
    }

def require_role(engine: Engine, agent_id: str | None, *roles: str) -> str:
    """Return the caller's role, or raise if it is not one of the required roles.

    An unregistered caller (no agent_id, or no agents row) counts as the plane
    — an unclaimed session is a plane by default.
    """
    if agent_id is None:
        caller_role = "plane"
    else:
        row = engine.fetchone("SELECT role FROM agents WHERE agent_id = %s", (agent_id,))
        caller_role = row["role"] if row is not None else "plane"
    if caller_role not in roles:
        if caller_role == "reviewer":
            raise RoleError(REVIEWER_ROLE_REFUSAL)
        raise RoleError(
            f"role {caller_role!r} may not call this tool (requires one of {', '.join(roles)})"
        )
    return caller_role


def caller_project_id(engine: Engine, agent_id: str | None) -> str | None:
    """The caller's declared project, or None when reads stay unscoped.

    Read-tool project scoping (2026-12-22): a declared plane/worker reads
    its declared project only. Unscoped (None) when: no agent_id, no
    agents row (unregistered = plane-default bootstrap), the row carries
    no project_id, or the caller is the human-bound helper (helper
    binding is unchanged — the grant is human-owned and unrestricted
    except project files, so reads are not narrowed here).
    """
    if agent_id is None:
        return None
    row = engine.fetchone(
        "SELECT role, project_id FROM agents WHERE agent_id = %s", (agent_id,)
    )
    if row is None or row.get("role") == "helper":
        return None
    project_id = row.get("project_id")
    return str(project_id) if project_id else None


# Roles whose reads are task-scoped (own declared task + NULL-task
# global rows only). Plane keeps project scope; helper is exempt.
TASK_SCOPED_ROLES = ("worker",)


def caller_scope(engine: Engine, agent_id: str | None) -> dict[str, Any]:
    """The caller's read scope: {role, task_id, project_id}.

    Unregistered / no agent_id counts as plane with no declared project
    (bootstrap, unchanged). Helper: role helper, project None (exempt —
    reads are not narrowed). Worker: task_id is the declared
    task (None when undeclared — then only NULL-task global rows are
    visible to task-scoped reads, never another task's).
    """
    if agent_id is None:
        return {"role": "plane", "task_id": None, "project_id": None}
    row = engine.fetchone(
        "SELECT role, task_id, project_id FROM agents WHERE agent_id = %s",
        (agent_id,),
    )
    if row is None:
        return {"role": "plane", "task_id": None, "project_id": None}
    role = str(row.get("role") or "plane")
    return {
        "role": role,
        "task_id": str(row["task_id"]) if row.get("task_id") else None,
        "project_id": (
            None if role == "helper"
            else (str(row["project_id"]) if row.get("project_id") else None)
        ),
    }


def force_deregister(engine, agent_id, actor="human"):
    """Human force-remove dead agent (e.g. plane blocking successor 30m).
    Audited; holding claims released to RELEASED; registry row deleted."""
    if actor != "human":
        raise RoleError("force deregister is human-only (CLI/board)")
    row = engine.fetchone("SELECT agent_id, role FROM agents WHERE agent_id=%s",(agent_id,))
    if row is None: raise ValueError(f"no such agent: {agent_id!r}")
    with engine.transaction():
        engine.execute("UPDATE claims SET status='RELEASED' WHERE worker_id=%s AND status IN ('DECLARED','EXECUTING')",(agent_id,))
        engine.execute("DELETE FROM agents WHERE agent_id=%s",(agent_id,))
        from workflow_app.audit import record_audit
        record_audit(engine,"agent",agent_id,"force_deregister","human")
    return {"agent_id":agent_id,"role":row["role"],"deregistered":True}
