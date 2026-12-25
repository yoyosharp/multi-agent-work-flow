"""Phase-close proof set — the shared close-semantics module.

Born from a fabricated smoke-test close that passed every check:
three app defects jointly let a phase "close" on a pre-campaign
charter alone — submit_artifact flipped the task on ANY artifact (RC2),
the close-set was vacuous because the human's CAMPAIGN go-decision
satisfied the only required row artifact (RC3), and nothing at the
fill/transition seams demanded the actual close products. This module
 centralises ONE definition of "what proves a phase's close" so every
seam (flip, closecheck, fill, transition) checks the same thing.

Design decisions:
- Gate discrimination: the smoke-test QUESTION gates authorize the run
  (verdict CAMPAIGN) or waive it (verdict WAIVE). A CAMPAIGN decision
  must never satisfy a close artifact — go-decisions authorize entry,
  they never close. Only a WAIVE on the question gate, or a
  test-result-review verdict recorded ON the closing phase, closes.
- Temporal scoping: close-satisfying rows must post-date the current
  entry into the phase (stale PASS rows from an earlier pass — e.g. a
  fabricated pre-rewind verdict — are quarantined mechanically, write-once
  preserved: nothing is voided or rewritten).
- Evidence-set size is charter-driven: the charter's manifest may
  declare N per-instruction evidence documents; the doc set counts as
  complete only when all N are present (one of two submitted != close).
"""

from typing import Any

from workflow_app.db import Engine


# Evidence-doc stem and the manifest line the charter carries when it
# splits manual testing into per-instruction documents.
EVIDENCE_DOC_STEM = "manual-test-evidence"
EVIDENCE_MANIFEST_LINE = "instruction-count:"
SMOKE_PHASES = ("smoke-test", "manual-test")  # v3 / v1 vocabulary


def declared_instruction_count(content: str | None) -> int | None:
    """Parse the charter's per-instruction count declaration.

    The convention: one manifest line `instruction-count: N` (N >= 1) in
    the charter document body. None means the charter is single-doc
    (legacy/default) — callers fall back to 1.
    """
    if not content:
        return None
    for raw in content.splitlines():
        line = raw.strip()
        if line.lower().startswith(EVIDENCE_MANIFEST_LINE):
            tail = line[len(EVIDENCE_MANIFEST_LINE):].strip()
            try:
                n = int(tail)
            except ValueError:
                continue
            if n >= 1:
                return n
    return None


def evidence_doc_names(count: int) -> list[str]:
    """The expected doc names for N instructions.

    N == 1 keeps the legacy name `manual-test-evidence.md`; N >= 2 uses
    `manual-test-evidence-1.md` .. `manual-test-evidence-N.md`.
    """
    if count <= 1:
        return [f"{EVIDENCE_DOC_STEM}.md"]
    return [f"{EVIDENCE_DOC_STEM}-{i}.md" for i in range(1, count + 1)]


def _phase_entry_at(
    engine: Engine, task_id: str, phase: str
) -> int:
    """Epoch seconds of the LAST entry into `phase` for this task.

    Source of truth is the append-only audit trail (action
    `transition:<from>-><phase>`); falling back to the task row's
    created_at when no transition exists yet (task created in the
    phase). Never rewritten, never schemed on — decision #15's evidence
    philosophy applied to phase entry times.
    """
    row = engine.fetchone(
        """SELECT created_at FROM audit_trail
           WHERE entity = 'task' AND entity_id = %s AND action LIKE %s
           ORDER BY created_at DESC LIMIT 1""",
        (task_id, f"transition:%->{phase}"),
    )
    if row is not None:
        return int(row["created_at"])
    task = engine.fetchone(
        "SELECT created_at FROM tasks WHERE task_id = %s", (task_id,)
    )
    return int(task["created_at"]) if task else 0


def run_authorization(engine: Engine, task_id: str) -> str | None:
    """The run's authorization on the question gate: the LATEST released
    decision among {'CAMPAIGN', 'WAIVE'} wins (a charter-time WAIVE
    followed by a later CAMPAIGN means the human revoked the waiver —
    the stale WAIVE must not satisfy anything). None = unanswered.
    """
    row = engine.fetchone(
        """SELECT verdict FROM decisions
           WHERE task_id = %s
             AND gate IN ('manual-test-question','smoke-test-question')
             AND verdict IN ('CAMPAIGN','WAIVE')
             AND status IN ('RELEASED','CONSUMED')
           ORDER BY created_at DESC, decision_id DESC LIMIT 1""",
        (task_id,),
    )
    return row["verdict"] if row else None


def close_row_satisfied(
    engine: Engine,
    task_id: str,
    phase: str,
    row_name: str,
    table: str,
) -> bool:
    """Does a decisions-table row artifact count as satisfied NOW?

    Satisfied means: a released/consumed decision that EITHER is a WAIVE
    on the phase's question gate (the human-signed waiver of the done
    criteria) OR is a test-result-review PASS recorded ON the RUN phase
    it certifies (phase = smoke-test / manual-test — the row may be
    re-checked from a later carrier phase like `done`, but the verdict
    is always filled while the task IS the run phase) — and, in the
    verdict case, recorded AFTER the entry into that run phase
    (temporal quarantine of stale verdicts).
    """
    del table  # kept for signature parity with ROW_ARTIFACT_TABLES rows; `phase` is used below
    # A WAIVE on the question gate is a STANDING authorization (v1
    # snippet-review design: waived once at charter, covers the whole
    # task) — it is not temporally scoped; latest-wins, so a WAIVE
    # revoked by a later CAMPAIGN no longer satisfies (a revoked waiver
    # must close on real products like everyone else). A CAMPAIGN
    # decision never closes: go-decisions authorize one entry.
    if run_authorization(engine, task_id) == "WAIVE":
        return True
    # The verdict is stamped with the phase it certifies: a run phase
    # (smoke-test/manual-test — the v3 shape, re-checked later from
    # `done` which re-carries the row) or the checking phase itself
    # (snippet-review / v2: no run phase exists, the row is closed at
    # `done`). Verdicts stamped on OTHER phases (an earlier unit-test
    # test-result-review PASS) never satisfy — that leak was RC3's
    # cousin. Latest matching verdict wins.
    verb = engine.fetchone(
        """SELECT phase, created_at FROM decisions
           WHERE task_id = %s AND gate = 'test-result-review'
             AND verdict IN ('PASS','WAIVE')
             AND status IN ('RELEASED','CONSUMED')
             AND phase IN (%s, 'smoke-test', 'manual-test')
           ORDER BY decision_id DESC LIMIT 1""",
        (task_id, phase),
    )
    if verb is None:
        return False
    # Temporal anchor: entry into the VERDICT's own phase — the stale
    # pre-rewind verdict (244 shape) fails its own phase's entry check.
    entered_at = _phase_entry_at(engine, task_id, verb["phase"])
    return int(verb["created_at"]) >= entered_at


def close_doc_set(
    engine: Engine,
    task_id: str,
    form: dict[str, Any],
    phase: str,
) -> dict[str, Any]:
    """The document side of a phase's close proof.

    Returns {"names": [...], "missing": [...]} where names is the FULL
    expected set (charter-count aware) and missing the subset not yet in
    the artifacts table. The set is complete iff missing is empty.
    """
    names: list[str] = []
    if phase in SMOKE_PHASES:
        # Evidence docs are a close product IFF the campaign actually ran
        # — the question gate's latest CAMPAIGN is the marker (mirrors
        # the forms row's required_when). No decision yet or a WAIVE:
        # nothing was supposed to run, no evidence by definition — the
        # gate itself still blocks closing without a verdict.
        if run_authorization(engine, task_id) == "CAMPAIGN":
            charter_row = engine.fetchone(
                """SELECT content_ref FROM artifacts
                   WHERE task_id = %s AND name = 'manual-test-charter.md'
                   ORDER BY artifact_id DESC LIMIT 1""",
                (task_id,),
            )
            count = declared_instruction_count(
                charter_row["content_ref"] if charter_row else None
            )
            names = evidence_doc_names(count or 1)
    for entry_name in _phase_doc_names(form, phase):
        if entry_name not in names:
            names.append(entry_name)
    missing: list[str] = []
    for name in names:
        row = engine.fetchone(
            "SELECT 1 AS ok FROM artifacts WHERE task_id = %s AND name = %s",
            (task_id, name),
        )
        if row is None:
            missing.append(name)
    return {"names": names, "missing": missing}






def close_documents_ready(
    engine: Engine,
    task_id: str,
    form: dict[str, Any],
    phase: str,
) -> dict[str, Any]:
    """Documents-only readiness of a phase's close proof.

    The flip signal (worker submit_artifact, RC2) and closecheck's
    artifact check use THIS: the row half of the close (the verdict
    decision) is the plane's own subsequent act — it cannot exist
    before the close it certifies. Returns {"ok": bool, "missing": [...]}.

    Three-way probe on the run's question gate (smoke-test only):
    - WAIVE released: standing authorization — no evidence products
      exist by definition, the phase docs alone decide readiness.
    - CAMPAIGN released: the full evidence doc set (charter-count
      aware) plus phase docs must be present.
    - NEITHER: the run's authorization is unanswered — the close set
      is undetermined, so the phase is NEVER docs-ready. This is the
      RC2 made mechanical: without it, any artifact (e.g. a
      charter-only submit) flips the phase sight-unseen.
    """
    if phase in SMOKE_PHASES and run_authorization(engine, task_id) is None:
        return {
            "ok": False,
            "missing": [f"{phase}-question decision (CAMPAIGN or WAIVE)"],
        }
    # WAIVE → close_doc_set adds no evidence names (only phase docs);
    # CAMPAIGN → the full charter-count evidence set is demanded.
    docs = close_doc_set(engine, task_id, form, phase)
    return {"ok": not docs["missing"], "missing": docs["missing"]}


def _phase_doc_names(form: dict[str, Any], phase: str) -> list[str]:
    from workflow_app.plane import _phase_entry  # local import: avoid cycle

    entry = _phase_entry(form, phase)
    if entry is None:
        return []
    by_name = {a.get("name"): a for a in form.get("artifacts") or []}
    out: list[str] = []
    for n in entry.get("artifacts") or []:
        art = by_name.get(n)
        # Only REQUIRED documents close a phase; optional ones (the
        # charter itself) are inputs, never close products.
        if art is not None and art.get("required") and art.get("kind") != "row":
            out.append(n)
    return out
