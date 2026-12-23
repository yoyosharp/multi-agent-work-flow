"""Close-evidence verification — decision #15.

The app never executes project commands. The agent runs the gate command
in the project's worktree and submits the verbatim output, the diff, and
the excerpts as evidence; the app verifies the evidence mechanically and
never runs project code. The truth of the evidence is attested by the
agent and judged by the plane / reviewer — this module is a shape checker,
never a semantic judge.

Evidence shape (the agent submits this to closecheck; ratify reads the
stored copy):
    {
      "gate_command": {"command": str, "exit_code": int, "output": str},
      "diff": {"files": [str, ...], "commit": str | None, "stat": str | None},
      "excerpts": [{"path": str, "sha": str, "excerpt": str, "content": str}, ...],
    }

What is verified, mechanically:
- shape: the three parts are present with the right types; the gate command
  has a command, an integer exit code, and output; the diff has a file list;
  each excerpt has a path, a SHA, an excerpt, and content.
- presence: the gate command's output is non-empty; the diff's file list and
  the excerpts list may be empty (a phase with no code change has an empty
  diff; the gate command must still have run and exited 0).
- internal consistency: the gate command exited 0; each excerpt is a
  substring of its submitted content; the git blob SHA of the submitted
  content equals the claimed SHA (so the content IS the file at that SHA —
  the SHA is a content hash, verified by hashing, not by trusting the agent).
  The excerpt's "sha" is the git blob SHA (from `git hash-object`), not a
  commit SHA.
- write-domain membership: every file in the diff and every excerpt's path
  is within the claimed write domain (the claim's resource tokens).

Resource tokens are path prefixes (decision #15's implementation choice —
the design does not fix the token format; the path-prefix reading is the
one that makes the write-domain check meaningful). A file is in-domain if
it equals a token or starts with the token + "/". Two tokens overlap if
one equals the other or one is a path-prefix of the other.
"""

from __future__ import annotations

import hashlib
from typing import Any


def git_blob_sha(content: str) -> str:
    """The git blob SHA of a file's content (what `git hash-object` reports)."""
    data = content.encode("utf-8")
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


def file_in_domain(path: str, tokens: list[str] | None) -> bool:
    """A path is in-domain if it equals a token or sits under a token."""
    if not tokens:
        return False
    for token in tokens:
        token = token.rstrip("/")
        if not token:
            continue
        if path == token or path.startswith(token + "/"):
            return True
    return False


def tokens_overlap(left: list[str] | None, right: list[str] | None) -> list[str]:
    """The tokens in `left` that overlap (equal or path-prefix) any token in `right`."""
    if not left or not right:
        return []
    overlapping: list[str] = []
    for token in left:
        for other in right:
            if token == other or file_in_domain(token, [other]) or file_in_domain(other, [token]):
                overlapping.append(token)
                break
    return overlapping


def _is_sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 40
        and all(ch in "0123456789abcdef" for ch in value.lower())
    )


def verify_close_evidence(
    evidence: Any, resource_tokens: list[str] | None
) -> dict[str, Any]:
    """Verify submitted close evidence mechanically.

    Returns {"ok": bool, "checks": {name: {"ok": bool, "reason": ...}}}.
    Never raises on bad evidence — a malformed submission is a failed
    check, not an exception. The caller decides what a failure means
    (closecheck returns the verdict; ratify DENIEDs the claim).
    """
    checks: dict[str, Any] = {}

    # -- gate command: present, exit 0, verbatim output present. ----------
    gate = evidence.get("gate_command") if isinstance(evidence, dict) else None
    if not isinstance(gate, dict):
        checks["gate_command"] = {"ok": False, "reason": "no gate_command submitted"}
    elif not isinstance(gate.get("command"), str) or not gate["command"].strip():
        checks["gate_command"] = {"ok": False, "reason": "gate_command has no command"}
    elif not isinstance(gate.get("exit_code"), int) or isinstance(gate.get("exit_code"), bool):
        checks["gate_command"] = {"ok": False, "reason": "gate_command exit_code is not an integer"}
    elif gate["exit_code"] != 0:
        checks["gate_command"] = {
            "ok": False,
            "reason": f"gate command exited {gate['exit_code']}, not 0",
        }
    elif not isinstance(gate.get("output"), str) or not gate["output"].strip():
        checks["gate_command"] = {"ok": False, "reason": "gate_command output is empty"}
    else:
        checks["gate_command"] = {"ok": True, "command": gate["command"]}

    # -- diff: present, a file list; every file in the claimed domain. -----
    diff = evidence.get("diff") if isinstance(evidence, dict) else None
    files: list[str] | None = None
    if not isinstance(diff, dict):
        checks["diff"] = {"ok": False, "reason": "no diff submitted"}
    elif not isinstance(diff.get("files"), list) or not all(
        isinstance(f, str) and f.strip() for f in diff["files"]
    ):
        checks["diff"] = {"ok": False, "reason": "diff.files must be a list of paths"}
    else:
        files = diff["files"]
        checks["diff"] = {"ok": True, "files": len(files)}
    if files is None:
        checks["diff_domain"] = {"ok": False, "reason": "no diff to check"}
    elif not resource_tokens:
        checks["diff_domain"] = {
            "ok": False,
            "reason": "no claim to check the diff against (no resource tokens)",
        }
    else:
        outside = [f for f in files if not file_in_domain(f, resource_tokens)]
        checks["diff_domain"] = {
            "ok": not outside,
            "outside": outside,
            "reason": (
                f"files outside the claimed domain: {', '.join(outside)}"
                if outside else ""
            ),
        }

    # -- excerpts: each well-formed, a substring of its content, the SHA
    #    matching the content, and the path in the claimed domain. ---------
    excerpts = evidence.get("excerpts") if isinstance(evidence, dict) else None
    if not isinstance(excerpts, list):
        checks["excerpts"] = {"ok": False, "reason": "no excerpts submitted"}
        checks["excerpt_consistency"] = {"ok": False, "reason": "no excerpts to check"}
    else:
        bad_shape: list[str] = []
        for index, excerpt in enumerate(excerpts):
            if not isinstance(excerpt, dict):
                bad_shape.append(f"excerpt {index} is not an object")
                continue
            for field in ("path", "sha", "excerpt", "content"):
                if not isinstance(excerpt.get(field), str) or not excerpt[field].strip():
                    bad_shape.append(f"excerpt {index} has no {field}")
            if isinstance(excerpt.get("sha"), str) and not _is_sha(excerpt["sha"]):
                bad_shape.append(f"excerpt {index} sha is not a 40-hex blob SHA")
        checks["excerpts"] = {
            "ok": not bad_shape,
            "count": len(excerpts),
            "reason": "; ".join(bad_shape),
        }
        if bad_shape:
            checks["excerpt_consistency"] = {
                "ok": False,
                "reason": "malformed excerpts (see excerpts check)",
            }
        else:
            problems: list[str] = []
            for excerpt in excerpts:
                if excerpt["excerpt"] not in excerpt["content"]:
                    problems.append(
                        f"{excerpt['path']}: excerpt is not a substring of the submitted content"
                    )
                elif git_blob_sha(excerpt["content"]) != excerpt["sha"].lower():
                    problems.append(
                        f"{excerpt['path']}: content hash does not match the claimed SHA"
                    )
                if resource_tokens and not file_in_domain(excerpt["path"], resource_tokens):
                    problems.append(
                        f"{excerpt['path']}: outside the claimed domain"
                    )
            checks["excerpt_consistency"] = {
                "ok": not problems,
                "reason": "; ".join(problems),
            }

    ok = all(check.get("ok") for check in checks.values())
    return {"ok": ok, "checks": checks}
