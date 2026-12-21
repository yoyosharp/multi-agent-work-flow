"""Windows adaptation tests: native process identity, hook installs, and
platform-neutral path/line-ending behavior."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from workflow_app import bootstrap
from workflow_app.backup import _dsn_parts
from workflow_app.roles import (
    find_agent_pid,
    is_agent_cmd,
    pid_alive,
    proc_cmdline,
    process_start_time,
)
from workflow_app.static_manifest import (
    BOOTSTRAP_DIR,
    app_binary_path,
    build_shipped_manifest,
    load_shipped_manifest,
)

requires_windows = pytest.mark.skipif(os.name != "nt", reason="Windows-only behavior")


def test_agent_cmd_matcher_handles_windows_and_wrapper_forms() -> None:
    cases = [
        ("claude.exe --print", True),
        (r'"C:\Program Files\Claude\claude.exe" --print', True),
        (r"C:\Users\x\AppData\Roaming\npm\codex.cmd exec", True),
        (r"cmd.exe /c C:\Users\x\codex.cmd exec", True),
        (r"node.exe C:\Users\x\AppData\Roaming\npm\node_modules\@openai\codex\bin\codex.js exec", True),
        (r"node.exe C:\Users\x\node_modules\@anthropic-ai\claude-code\cli.js", True),
        ("bash /usr/bin/claude", True),
        ("sh codex", True),
        ("node /usr/lib/node_modules/claude", True),
        ("python3 -m pytest", False),
        ("claude-code", False),
        ("mycodex", False),
        (r"powershell.exe -File C:\project\.claude\hooks\domain-guard.ps1", False),
        ("", False),
    ]
    for command, expected in cases:
        assert is_agent_cmd(command) is expected, command


def test_shipped_manifest_includes_powershell_hooks() -> None:
    expected = {
        "hooks/domain-guard.ps1",
        "hooks/wake-gate.ps1",
        "hooks/domain-guard-codex.ps1",
    }
    for rel in expected:
        assert (BOOTSTRAP_DIR / rel).is_file(), rel
    manifest = load_shipped_manifest()
    assert manifest == build_shipped_manifest()
    dests = {entry["dest"] for entry in manifest["files"]}
    assert {
        ".claude/hooks/domain-guard.ps1",
        ".claude/hooks/wake-gate.ps1",
        ".codex/hooks/domain-guard.ps1",
    } <= dests


def test_app_binary_path_prefers_unresolved_interpreter_sibling(
    tmp_path: Path, monkeypatch
) -> None:
    interpreter_dir = tmp_path / "venv-bin"
    interpreter_dir.mkdir()
    interpreter = interpreter_dir / "python"
    try:
        interpreter.symlink_to(sys.executable)
    except OSError as exc:
        pytest.skip(f"cannot create interpreter symlink: {exc}")
    name = "workflow-app.exe" if os.name == "nt" else "workflow-app"
    sibling = interpreter_dir / name
    sibling.write_text("", encoding="utf-8")
    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    monkeypatch.setenv("PATH", str(empty_path))
    monkeypatch.setattr(sys, "executable", str(interpreter))

    assert app_binary_path() == str(sibling.resolve())


@pytest.mark.skipif(
    not Path("/proc").is_dir(),
    reason="zombie process state inspection requires /proc",
)
def test_posix_pid_alive_treats_zombie_as_dead() -> None:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.time() + 5
        state = ""
        while time.time() < deadline:
            try:
                stat = Path(f"/proc/{child.pid}/stat").read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                time.sleep(0.01)
                continue
            end = stat.rfind(")")
            fields = stat[end + 1:].split() if end >= 0 else []
            state = fields[0] if fields else ""
            if state == "Z":
                break
            time.sleep(0.01)
        assert state == "Z"
        assert not pid_alive(child.pid)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


@requires_windows
def test_windows_install_configures_powershell_hooks(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    bootstrap.install_static_resources("claude", str(project))
    bootstrap.install_static_resources("codex", str(project))

    settings = json.loads(
        (project / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    commands = [
        hook["command"]
        for event in settings["hooks"].values()
        for entry in event
        for hook in entry.get("hooks", [])
    ]
    assert any("powershell.exe" in command and "domain-guard.ps1" in command
               for command in commands), commands
    assert any("powershell.exe" in command and "wake-gate.ps1" in command
               for command in commands), commands

    codex_hooks = json.loads(
        (project / ".codex" / "hooks.json").read_text(encoding="utf-8")
    )
    codex_commands = [
        hook
        for entry in codex_hooks["hooks"]["PreToolUse"]
        for hook in entry.get("hooks", [])
    ]
    assert any(
        "domain-guard.ps1" in str(hook.get("command", ""))
        or "domain-guard.ps1" in str(hook.get("commandWindows", ""))
        for hook in codex_commands
    ), codex_commands

    assert (project / ".claude" / "hooks" / "domain-guard.ps1").is_file()
    assert (project / ".claude" / "hooks" / "wake-gate.ps1").is_file()
    assert (project / ".codex" / "hooks" / "domain-guard.ps1").is_file()
    for harness in ("claude", "codex"):
        result = bootstrap.drift_check(harness, str(project))
        assert not result["drifted"] and not result["missing"], result


@requires_windows
def test_windows_process_identity_and_parent_walk(tmp_path: Path) -> None:
    fake_agent = tmp_path / "claude.exe"
    base_prefix = Path(sys.base_prefix)
    shutil.copy2(base_prefix / "python.exe", fake_agent)
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(30)\n"
    )
    env = dict(os.environ, PYTHONHOME=str(base_prefix), PYTHONPATH="")
    env["PATH"] = str(base_prefix) + os.pathsep + env.get("PATH", "")
    env.pop("__PYVENV_LAUNCHER__", None)
    parent = subprocess.Popen(
        [str(fake_agent), "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    child_pid: int | None = None
    try:
        assert parent.stdout is not None
        child_pid = int(parent.stdout.readline().strip())
        deadline = time.time() + 10
        while time.time() < deadline and not proc_cmdline(parent.pid):
            time.sleep(0.1)
        assert "claude.exe" in proc_cmdline(parent.pid).lower()
        assert is_agent_cmd(proc_cmdline(parent.pid))
        assert pid_alive(parent.pid)
        started = process_start_time(parent.pid)
        assert started is not None
        assert process_start_time(parent.pid) == started
        assert find_agent_pid(child_pid) == parent.pid
    finally:
        if child_pid is not None and pid_alive(child_pid):
            os.kill(child_pid, 9)
        parent.terminate()
        try:
            parent.wait(timeout=10)
        except subprocess.TimeoutExpired:
            parent.kill()
            parent.wait(timeout=10)


def test_backup_dsn_parts_keep_decoded_password() -> None:
    password = "p@ss:word/with?chars"
    dsn = (
        f"postgresql://workflow:{quote(password, safe='')}@localhost:5432/workflow"
    )
    parts = _dsn_parts(dsn)
    assert parts["password"] == password
    assert parts["host"] == "localhost"
    assert parts["port"] == "5432"
    assert parts["dbname"] == "workflow"


@requires_windows
def test_powershell_hooks_forward_payload_and_keep_contracts(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not powershell:
        pytest.skip("PowerShell is not available")

    record = tmp_path / "record.py"
    record.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "here = Path(__file__).with_name\n"
        "here('args.json').write_text(\n"
        "    json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        "here('stdin.txt').write_text(sys.stdin.read(), encoding='utf-8')\n"
        "response = here('response.json')\n"
        "if response.exists():\n"
        "    cfg = json.loads(response.read_text(encoding='utf-8'))\n"
        "    if cfg.get('stdout'):\n"
        "        print(cfg['stdout'])\n"
        "    if cfg.get('stderr'):\n"
        "        print(cfg['stderr'], file=sys.stderr)\n"
        "    raise SystemExit(cfg.get('rc', 1))\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    fake_app = tmp_path / "workflow-app.cmd"
    fake_app.write_text(
        f'@echo off\r\n"{sys.executable}" "%~dp0record.py" %*\r\n'
        'exit /b %ERRORLEVEL%\r\n',
        encoding="utf-8",
    )

    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    quoted = "'" + str(fake_app).replace("'", "''") + "'"
    for name in ("domain-guard.ps1", "domain-guard-codex.ps1", "wake-gate.ps1"):
        text = (BOOTSTRAP_DIR / "hooks" / name).read_text(encoding="utf-8")
        (hooks_dir / name).write_text(
            text.replace("{{PS_APP_COMMAND}}", quoted), encoding="utf-8"
        )

    def run_hook(name: str, payload: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(hooks_dir / name)],
            input=payload, capture_output=True, text=True,
            encoding="utf-8", timeout=30,
        )

    def set_response(**cfg) -> None:
        (tmp_path / "response.json").write_text(
            json.dumps(cfg), encoding="utf-8"
        )

    quoted_command = 'python -c "entity=\'guard\'; print(entity)"'
    bash_payload = json.dumps({
        "tool_name": "Bash",
        "tool_input": {"command": quoted_command},
        "cwd": str(tmp_path),
    })
    set_response(
        rc=2,
        stdout=json.dumps({
            "allowed": False,
            "reason": "destructive command blocked: rm -rf",
            "rule": "rule-2",
        }),
        stderr="guard-check: destructive command blocked: rm -rf",
    )
    result = run_hook("domain-guard.ps1", bash_payload)
    assert result.returncode == 2
    assert result.stderr.strip() == "guard-check: destructive command blocked: rm -rf"
    assert "NativeCommandError" not in result.stderr
    assert "CategoryInfo" not in result.stderr
    args = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert "--stdin" in args, args
    assert "--path" not in args, args
    assert "--command" not in args, args
    stdin_text = (tmp_path / "stdin.txt").read_text(encoding="utf-8")
    assert json.loads(stdin_text) == json.loads(bash_payload)

    (tmp_path / "response.json").unlink()
    read_payload = json.dumps({
        "tool_name": "Read",
        "tool_input": {"file_path": str(tmp_path / "README.md")},
        "cwd": str(tmp_path),
    })
    result = run_hook("domain-guard-codex.ps1", read_payload)
    assert result.returncode == 0
    decision = json.loads(result.stdout)
    specific = decision["hookSpecificOutput"]
    assert specific["hookEventName"] == "PreToolUse"
    assert specific["permissionDecision"] == "deny"
    assert specific["permissionDecisionReason"].startswith("guard evaluation failed")
    assert "decision" not in decision
    args = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert "--stdin" in args, args
    assert "--command" not in args, args
    assert "--path" not in args, args
    stdin_text = (tmp_path / "stdin.txt").read_text(encoding="utf-8")
    assert json.loads(stdin_text)["tool_input"]["file_path"] == str(
        tmp_path / "README.md"
    )

    set_response(
        rc=0,
        stdout=json.dumps({"allowed": True, "reason": "allowed", "rule": None}),
    )
    result = run_hook("domain-guard-codex.ps1", bash_payload)
    assert result.returncode == 0
    assert result.stdout == ""
    args = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert "--stdin" in args, args
    assert "--command" not in args, args
    stdin_text = (tmp_path / "stdin.txt").read_text(encoding="utf-8")
    assert json.loads(stdin_text)["tool_input"]["command"] == quoted_command

    set_response(
        rc=2,
        stdout=json.dumps({
            "allowed": False,
            "reason": "destructive command blocked: rm -rf",
            "rule": "rule-2",
        }),
        stderr="guard-check: destructive command blocked: rm -rf",
    )
    result = run_hook("domain-guard-codex.ps1", bash_payload)
    assert result.returncode == 0
    specific = json.loads(result.stdout)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert specific["permissionDecisionReason"] == (
        "destructive command blocked: rm -rf"
    )
    assert result.stderr.strip() == "guard-check: destructive command blocked: rm -rf"
    assert "NativeCommandError" not in result.stderr
    assert "CategoryInfo" not in result.stderr
    args = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert "--stdin" in args, args
    assert "--command" not in args, args
    stdin_text = (tmp_path / "stdin.txt").read_text(encoding="utf-8")
    assert json.loads(stdin_text)["tool_input"]["command"] == quoted_command

    result = run_hook("domain-guard-codex.ps1", "not json")
    assert result.returncode == 0
    invalid = json.loads(result.stdout)
    assert invalid["hookSpecificOutput"]["permissionDecision"] == "deny"

    result = run_hook("wake-gate.ps1", json.dumps({
        "source": "user", "cwd": str(tmp_path),
    }))
    assert result.returncode == 0 and not result.stdout.strip()
