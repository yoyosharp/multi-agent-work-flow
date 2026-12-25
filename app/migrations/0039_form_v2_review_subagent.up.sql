-- 0039 form v2 + review-subagent + pending area + WAITING_FOR_REVIEW
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS base_commit varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS head_commit varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS step_id varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS previous_review_id int;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS run_id varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS parent_plane varchar;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS step_id varchar;
CREATE TABLE IF NOT EXISTS pending_items (
  pending_id serial PRIMARY KEY, project_id varchar, source varchar NOT NULL,
  author varchar, body text NOT NULL, state varchar NOT NULL DEFAULT 'pending',
  duplicate_of int, promoted_task_id varchar,
  created_at bigint, created_by varchar, updated_at bigint, updated_by varchar);
-- Seed v2 forms before remapping existing tasks (FK on form_id, form_version).
INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
VALUES ('feature', 2, 2,
        $json$
        [
          {
            "actor": "worker",
            "artifacts": [
              "intake.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "charter-gate",
            "output": "Declared artifacts / decision.",
            "phase": "intake",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "PLANNED",
            "step_id": "feature-v2-01-intake",
            "task": "Execute intake.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "brief-impl.md",
              "brief-impl-scope.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "charter-gate",
            "output": "Declared artifacts / decision.",
            "phase": "charter",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "PLANNED",
            "step_id": "feature-v2-02-charter",
            "task": "Execute charter.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "plan.md",
              "sdd-ledger"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "plan-approval",
            "output": "Declared artifacts / decision.",
            "phase": "plan",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "feature-v2-03-plan",
            "task": "Execute plan.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "plan.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "plan-approval",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "plan-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "feature-v2-04-plan-review",
            "task": "Execute plan-review as review-subagent; diff-based review anchored base_commit..head_commit where review/test. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "plan-approval",
            "output": "Declared artifacts / decision.",
            "phase": "human-approval",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "feature-v2-05-human-approval",
            "task": "Execute human-approval.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "impl-commits"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "code-review",
            "output": "Declared artifacts / decision.",
            "phase": "impl",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "feature-v2-06-impl",
            "task": "Execute impl.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "code-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "code-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "feature-v2-07-code-review",
            "task": "Execute code-review as review-subagent; diff-based review anchored base_commit..head_commit where review/test. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "fix-commits"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "fix-routing",
            "output": "Declared artifacts / decision.",
            "phase": "fix",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "feature-v2-08-fix",
            "task": "Execute fix.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "TEST_-commits"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "unit-test-close",
            "output": "Declared artifacts / decision.",
            "phase": "unit-test",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "feature-v2-09-unit-test",
            "task": "Execute unit-test as worker; diff-based review anchored base_commit..head_commit where review/test.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "test-result-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "test-result-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "feature-v2-10-test-result-review",
            "task": "Execute test-result-review as review-subagent; diff-based review anchored base_commit..head_commit where review/test. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "manual-test-charter.md",
              "manual-test-evidence.md",
              "manual-testing.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "smoke-test-question",
            "output": "Declared artifacts / decision.",
            "phase": "smoke-test",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "feature-v2-11-smoke-test",
            "task": "Execute smoke-test as worker; diff-based review anchored base_commit..head_commit where review/test.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "test-result-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "test-result-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "feature-v2-12-test-result-review",
            "task": "Execute test-result-review as review-subagent; diff-based review anchored base_commit..head_commit where review/test. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "human-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "final-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "feature-v2-13-final-review",
            "task": "Execute final-review as review-subagent; diff-based review anchored base_commit..head_commit where review/test. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "plane+human",
            "artifacts": [],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "re-scope",
            "output": "Declared artifacts / decision.",
            "phase": "re-scope",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "feature-v2-14-re-scope",
            "task": "Execute re-scope.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "plane",
            "artifacts": [
              "manual-testing.md"
            ],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "human-review",
            "output": "Declared artifacts / decision.",
            "phase": "done",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DONE",
            "step_id": "feature-v2-15-done",
            "task": "Execute done.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "delivery-approval",
            "output": "Declared artifacts / decision.",
            "phase": "delivery-approval",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DONE",
            "step_id": "feature-v2-16-delivery-approval",
            "task": "Execute delivery-approval.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Blocked/refusal: surface exact refusal, never work around. Artifacts inline only.",
            "evidence": "base_commit, head_commit, previous review anchor for reviews; commit SHAs for code/test.",
            "free_text": "",
            "gate": "delivery-approval",
            "output": "Declared artifacts / decision.",
            "phase": "delivered",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DELIVERED",
            "step_id": "feature-v2-17-delivered",
            "task": "Execute delivered.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          }
        ]
        $json$,
        $json$
        [
          {
            "condition": "explicit human ask (REPL) or intake section 1; no re-grill at charter",
            "gate": "charter-gate",
            "type": "human decision",
            "verdicts": [
              "proceed"
            ]
          },
          {
            "condition": "plan-review APPROVE; no approval means no impl writes; skipped only for simple tasks",
            "gate": "plan-approval",
            "type": "human decision",
            "verdicts": [
              "APPROVE",
              "REJECT"
            ]
          },
          {
            "condition": "review-subagent diff review base..head PASS",
            "gate": "code-review",
            "type": "plane check",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "adjudicated findings route to the task's live worker; the plane never fixes while the worker is alive",
            "gate": "fix-routing",
            "type": "plane check",
            "verdicts": [
              "routed"
            ]
          },
          {
            "condition": "TEST_ commit; plane re-run verify, claims vs surefire",
            "gate": "unit-test-close",
            "type": "tool check",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "unit-test CLOSE or manual-test CLOSE; verdict is the adjudication, ratifies CLOSE",
            "gate": "test-result-review",
            "type": "plane check",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "scheduled question, never opt-in; WAIVE is human-only",
            "gate": "smoke-test-question",
            "type": "human decision",
            "verdicts": [
              "CAMPAIGN",
              "WAIVE"
            ]
          },
          {
            "condition": "per-commit diff summary; DONE requires the manual-testing verdict (PASS table or signed WAIVER)",
            "gate": "human-review",
            "type": "human decision",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "human REPL order; cherry-pick pre-flight (verdict present, deferred items individually waived or covered)",
            "gate": "delivery-approval",
            "type": "human decision",
            "verdicts": [
              "APPROVE",
              "REJECT"
            ]
          },
          {
            "condition": "scope drift settlement; route to plan or impl as ruled",
            "gate": "re-scope",
            "type": "human decision",
            "verdicts": [
              "plan",
              "impl",
              "proceed"
            ]
          }
        ]
        $json$,
        $json$
        [
          {
            "kind": "document",
            "name": "intake.md",
            "phase": "intake",
            "required": false
          },
          {
            "kind": "document",
            "name": "brief-impl.md",
            "phase": "charter",
            "required": true
          },
          {
            "kind": "document",
            "name": "brief-impl-scope.md",
            "phase": "charter",
            "required": false
          },
          {
            "kind": "document",
            "name": "plan.md",
            "phase": "plan",
            "required": false
          },
          {
            "kind": "document",
            "name": "sdd-ledger",
            "phase": "plan",
            "required": false
          },
          {
            "kind": "row",
            "name": "qa.md",
            "phase": "charter",
            "required": true
          },
          {
            "kind": "row",
            "name": "review.md",
            "phase": "code-review",
            "required": true
          },
          {
            "kind": "document",
            "name": "report-impl.md",
            "phase": "impl",
            "required": false
          },
          {
            "kind": "document",
            "name": "report-test.md",
            "phase": "unit-test",
            "required": false
          },
          {
            "kind": "document",
            "name": "manual-test-charter.md",
            "phase": "smoke-test",
            "required": false
          },
          {
            "kind": "document",
            "name": "manual-test-evidence.md",
            "phase": "smoke-test",
            "required": false
          },
          {
            "kind": "row",
            "name": "manual-testing.md",
            "phase": "smoke-test",
            "required": true
          },
          {
            "kind": "document",
            "name": "impl-commits",
            "phase": "impl",
            "required": true
          },
          {
            "kind": "document",
            "name": "fix-commits",
            "phase": "fix",
            "required": false
          },
          {
            "kind": "document",
            "name": "TEST_-commits",
            "phase": "unit-test",
            "required": true
          }
        ]
        $json$,
        $json$
        [
          "Goal, data class (internal/external), base branch @ commit + agent branch + worktree path",
          "Acceptance criteria (from intake, formalized in plan for non-trivial tasks)",
          "Phase order line (impl -> section-3-1 review -> fix -> unit-test -> manual-test)",
          "Commit split (impl vs TEST_), accented-Vietnamese comments, no ROOT accounts",
          "Migration-ownership map + monotonic version pin, DBML task-local rule, greps-before-edit, manual-test token serialization",
          "Companion-task dependencies, lineage constraints (prior-task semantics as compat baseline)",
          "Repo pointers to related .history dirs / memory files"
        ]
        $json$,
        $json$
        {
          "delivered": "human delivery order + pre-flight (verdict present; deferred items individually waived/covered) + individual cherry-picks of non-TEST_ commits onto delivery branch + worktree removed + branch kept",
          "done": "human review PASS on per-commit diffs + manual-testing.md PASS verdict (or human-signed WAIVER + per-item carve-outs enumerated) + all impl/fix commits verified (SHAs, gates exit 0) + unit-test CLOSE ratified"
        }
        $json$,
        $json$
        [
          "simple task: one-line worklog justification skipping the plan phase (section-2a simple-task carve-out)",
          "pre-verdict delivery only on explicit human standing order (chartered deviation, not part of the shape)",
          "section-3-1 covering impl+TEST_ together: allowed single-PM variant, not the default",
          "common exception arc: post-review human findings relayed -> worker fix -> verify -> re-land"
        ]
        $json$,
        $json$
        {
          "D": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "tied-qn-unsettled",
              "irreversible",
              "high-risk"
            ],
            "rule": "Agent proposes decision + default + rationale. Reversible and low-risk: adopted without prompting, recorded. A plan Dn needs human fill only when tied to a Qn and the Qn fill does not settle it; irreversible/high-risk Dn (schema, public contract, deletion) always surfaces."
          },
          "F": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "contested",
              "criterion-waiving-deferral"
            ],
            "rule": "Worker proposes verdict (fix/defer/waive + reason), plane verifies against evidence. Human sees only contested findings or deferrals that waive a charter criterion."
          },
          "Q": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "human-only-info"
            ],
            "rule": "Worker attempts first (charter, code, docs, prior artifacts); plane attempts second (cross-task context). The A-slot prompts the human only if both fail, or the answer is human-only information (preference, external fact, business intent)."
          }
        }
        $json$,
        extract(epoch FROM now())::bigint, 'system', extract(epoch FROM now())::bigint, 'system')
ON CONFLICT (form_id, form_version) DO NOTHING;

INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
VALUES ('bugfix', 2, 2,
        $json$
        [
          {
            "actor": "worker",
            "artifacts": [
              "intake.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "charter-gate",
            "output": "Declared artifacts/decision.",
            "phase": "intake",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "PLANNED",
            "step_id": "bugfix-v2-01-intake",
            "task": "Execute intake.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "brief-impl.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "charter-gate",
            "output": "Declared artifacts/decision.",
            "phase": "charter",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "PLANNED",
            "step_id": "bugfix-v2-02-charter",
            "task": "Execute charter.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "impl-commits"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "code-review",
            "output": "Declared artifacts/decision.",
            "phase": "impl",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "bugfix-v2-03-impl",
            "task": "Execute impl.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "code-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "code-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "bugfix-v2-04-code-review",
            "task": "Execute code-review as review-subagent; diff-based anchored review where applicable. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "fix-commits"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "fix-routing",
            "output": "Declared artifacts/decision.",
            "phase": "fix",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "bugfix-v2-05-fix",
            "task": "Execute fix.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "TEST_-commits"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "unit-test-close",
            "output": "Declared artifacts/decision.",
            "phase": "unit-test",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "bugfix-v2-06-unit-test",
            "task": "Execute unit-test.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "test-result-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "test-result-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "bugfix-v2-07-test-result-review",
            "task": "Execute test-result-review as review-subagent; diff-based anchored review where applicable. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [
              "manual-testing.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "smoke-test-question",
            "output": "Declared artifacts/decision.",
            "phase": "smoke-test",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "bugfix-v2-08-smoke-test",
            "task": "Execute smoke-test.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "human-review",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "final-review",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "bugfix-v2-09-final-review",
            "task": "Execute final-review as review-subagent; diff-based anchored review where applicable. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "plane+human",
            "artifacts": [],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "re-scope",
            "output": "Declared artifacts/decision.",
            "phase": "re-scope",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "bugfix-v2-10-re-scope",
            "task": "Execute re-scope.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "plane",
            "artifacts": [
              "manual-testing.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "human-review",
            "output": "Declared artifacts/decision.",
            "phase": "done",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DONE",
            "step_id": "bugfix-v2-11-done",
            "task": "Execute done.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "delivery-approval",
            "output": "Declared artifacts/decision.",
            "phase": "delivery-approval",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DONE",
            "step_id": "bugfix-v2-12-delivery-approval",
            "task": "Execute delivery-approval.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "delivery-approval",
            "output": "Declared artifacts/decision.",
            "phase": "delivered",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DELIVERED",
            "step_id": "bugfix-v2-13-delivered",
            "task": "Execute delivered.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          }
        ]
        $json$,
        $json$
        [
          {
            "condition": "parent-task finding as source (adjudicated FIX); no intake, no plan",
            "gate": "charter-gate",
            "type": "human decision",
            "verdicts": [
              "proceed"
            ]
          },
          {
            "condition": "verified impl CLOSE (plane-scheduled, no human order)",
            "gate": "code-review",
            "type": "plane check",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "adjudicated findings; delta re-review pass after human-directed polish",
            "gate": "fix-routing",
            "type": "plane check",
            "verdicts": [
              "routed"
            ]
          },
          {
            "condition": "TEST_ commit; plane re-run verify",
            "gate": "unit-test-close",
            "type": "tool check",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "scheduled question; campaign-or-waive per human",
            "gate": "smoke-test-question",
            "type": "human decision",
            "verdicts": [
              "CAMPAIGN",
              "WAIVE"
            ]
          },
          {
            "condition": "per-commit diff summary",
            "gate": "human-review",
            "type": "human decision",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "cherry-pick-only, TEST_ excluded (human may pick himself; ancestry verified + delivery-side reconciliation recorded)",
            "gate": "delivery-approval",
            "type": "human decision",
            "verdicts": [
              "APPROVE",
              "REJECT"
            ]
          },
          {
            "condition": "test-result-review",
            "gate": "test-result-review",
            "type": "plane check",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "re-scope",
            "gate": "re-scope",
            "type": "human decision",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          }
        ]
        $json$,
        $json$
        [
          {
            "kind": "document",
            "name": "brief-impl.md",
            "phase": "charter",
            "required": true
          },
          {
            "kind": "row",
            "name": "qa.md",
            "phase": "charter",
            "required": false
          },
          {
            "kind": "row",
            "name": "review.md",
            "phase": "code-review",
            "required": true
          },
          {
            "kind": "document",
            "name": "evidence-api.md",
            "phase": "smoke-test",
            "required": false
          },
          {
            "kind": "row",
            "name": "manual-testing.md",
            "phase": "smoke-test",
            "required": false
          },
          {
            "kind": "document",
            "name": "mt-config.env",
            "phase": "smoke-test",
            "required": false
          },
          {
            "kind": "document",
            "name": "reference-*.java",
            "phase": "impl",
            "required": false
          },
          {
            "kind": "document",
            "name": "impl-commits",
            "phase": "impl",
            "required": true
          },
          {
            "kind": "document",
            "name": "fix-commits",
            "phase": "fix",
            "required": false
          },
          {
            "kind": "document",
            "name": "TEST_-commits",
            "phase": "unit-test",
            "required": true
          },
          {
            "kind": "document",
            "name": "intake.md",
            "phase": "intake",
            "required": false
          }
        ]
        $json$,
        $json$
        [
          "\"Task type: fix\" + parent task + F-number lineage (adjudicated FIX)",
          "Goal = the semantic change, call sites enumerated",
          "Base @ commit + agent branch + worktree",
          "Section-3-1 range declared; extension commits -> range re-declared",
          "Phase order line (impl -> section-3-1 -> fix -> unit-test -> manual-test)",
          "Commit split, repo traps, no ROOT, accented comments"
        ]
        $json$,
        $json$
        {
          "delivered": "cherry-picked non-TEST_ commits on delivery branch (human-run picks allowed + reconciled), worktree removed, branch kept",
          "done": "human review PASS + manual-testing.md PASS verdict (or waiver) + TEST_ verified green"
        }
        $json$,
        $json$
        [
          "PROVISIONAL (n=1): extracted from one DELIVERED task; widen n at the next bugfix task before adopting the row",
          "plan gate skipped by design (section-2a simple-task carve-out)",
          "proposed, NOT decided: a second kind, field-reported bug (repro + regression test), alongside this review-finding kind"
        ]
        $json$,
        $json$
        {
          "D": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "tied-qn-unsettled",
              "irreversible",
              "high-risk"
            ],
            "rule": "Agent proposes decision + default + rationale. Reversible and low-risk: adopted without prompting, recorded. A plan Dn needs human fill only when tied to a Qn and the Qn fill does not settle it; irreversible/high-risk Dn (schema, public contract, deletion) always surfaces."
          },
          "F": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "contested",
              "criterion-waiving-deferral"
            ],
            "rule": "Worker proposes verdict (fix/defer/waive + reason), plane verifies against evidence. Human sees only contested findings or deferrals that waive a charter criterion."
          },
          "Q": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "human-only-info"
            ],
            "rule": "Worker attempts first (charter, code, docs, prior artifacts); plane attempts second (cross-task context). The A-slot prompts the human only if both fail, or the answer is human-only information (preference, external fact, business intent)."
          }
        }
        $json$,
        extract(epoch FROM now())::bigint, 'system', extract(epoch FROM now())::bigint, 'system')
ON CONFLICT (form_id, form_version) DO NOTHING;

INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
VALUES ('snippet-review', 2, 2,
        $json$
        [
          {
            "actor": "worker",
            "artifacts": [
              "brief-review.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "adjudication-gate",
            "output": "Declared artifacts/decision.",
            "phase": "charter",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "PLANNED",
            "step_id": "snippet-review-v2-01-charter",
            "task": "Execute charter.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "review-subagent",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "adjudication-gate",
            "output": "Verdict/Fn only (review-subagent); plane transitions.",
            "phase": "review-pass-1",
            "skill_pointers": [
              "skill:anchors",
              "skill:review"
            ],
            "status": "WAITING_FOR_REVIEW",
            "step_id": "snippet-review-v2-02-review-pass-1",
            "task": "Execute review-pass-1 as review-subagent; diff-based anchored review where applicable. Diff ${base_commit}..${head_commit}.",
            "variables": [
              {
                "name": "base_commit",
                "required": true,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": true,
                "type": "string"
              }
            ]
          },
          {
            "actor": "plane+human",
            "artifacts": [
              "review.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "adjudication-gate",
            "output": "Declared artifacts/decision.",
            "phase": "adjudication",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "snippet-review-v2-03-adjudication",
            "task": "Execute adjudication.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "worker",
            "artifacts": [],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "fix-routing",
            "output": "Declared artifacts/decision.",
            "phase": "fix-handling",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "IN_PROGRESS",
            "step_id": "snippet-review-v2-04-fix-handling",
            "task": "Execute fix-handling.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "plane",
            "artifacts": [
              "manual-testing.md"
            ],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "human-review",
            "output": "Declared artifacts/decision.",
            "phase": "done",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DONE",
            "step_id": "snippet-review-v2-05-done",
            "task": "Execute done.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "delivery-approval",
            "output": "Declared artifacts/decision.",
            "phase": "delivery-approval",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DONE",
            "step_id": "snippet-review-v2-06-delivery-approval",
            "task": "Execute delivery-approval.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          },
          {
            "actor": "human",
            "artifacts": [],
            "constraints": "Cancel human-order only overrides all; agents surface not block. Blocked/refusal surface exact, never work around. Artifacts inline only.",
            "evidence": "base/head anchor reviews; commit SHAs code/test.",
            "free_text": "",
            "gate": "delivery-approval",
            "output": "Declared artifacts/decision.",
            "phase": "delivered",
            "skill_pointers": [
              "skill:anchors"
            ],
            "status": "DELIVERED",
            "step_id": "snippet-review-v2-07-delivered",
            "task": "Execute delivered.",
            "variables": [
              {
                "name": "base_commit",
                "required": false,
                "type": "string"
              },
              {
                "name": "head_commit",
                "required": false,
                "type": "string"
              }
            ]
          }
        ]
        $json$,
        $json$
        [
          {
            "condition": "findings curated, then human adjudication (REPL; FIX/DROP/DEFER per Fn); RAISED releases on natural REPL confirm, DROP mirrors straight to DROPPED",
            "gate": "adjudication-gate",
            "type": "human decision",
            "verdicts": [
              "FIX",
              "DROP",
              "DEFER"
            ]
          },
          {
            "condition": "fix routing is human-owned during review (never worker-fix); fix tasks only on later explicit human order",
            "gate": "fix-routing",
            "type": "human decision",
            "verdicts": [
              "self-fix",
              "separate-task",
              "successor-task"
            ]
          },
          {
            "condition": "human declared solved (REPL) + all Fn terminal + carried items enumerated (NOT blanket waiving)",
            "gate": "human-review",
            "type": "human decision",
            "verdicts": [
              "PASS",
              "FAIL"
            ]
          },
          {
            "condition": "human REPL marking; zero task commits, nothing to cherry-pick",
            "gate": "delivery-approval",
            "type": "human decision",
            "verdicts": [
              "APPROVE"
            ]
          }
        ]
        $json$,
        $json$
        [
          {
            "kind": "document",
            "name": "brief-review.md",
            "phase": "charter",
            "required": true
          },
          {
            "kind": "row",
            "name": "review.md",
            "phase": "review-pass-1",
            "required": true
          },
          {
            "kind": "row",
            "name": "qa.md",
            "phase": "charter",
            "required": false
          },
          {
            "kind": "row",
            "name": "manual-testing.md",
            "phase": "charter",
            "required": true
          },
          {
            "kind": "document",
            "name": "process.md",
            "phase": "review-pass-1",
            "required": false
          },
          {
            "kind": "document",
            "name": "business-flow.md",
            "phase": "review-pass-1",
            "required": false
          },
          {
            "kind": "document",
            "name": "report.md",
            "phase": "review-pass-1",
            "required": false
          }
        ]
        $json$,
        $json$
        [
          "Human REPL order quoted (what to review, at what commit)",
          "Review surface exact (files/chains/ranges; base-for-exclusion named)",
          "Audit-style binding: surface issues, never patch; human owns fixes",
          "Verdict-only ruling when applicable (review only is over verdict; fix tasks happen only on later explicit human order)",
          "Data class (local dev DB read-only, no secrets)",
          "Deliverables list (review.md Fn rows; conditional process.md / business-flow.md)",
          "Anchors binding line"
        ]
        $json$,
        $json$
        {
          "delivered": "human REPL marking; nothing to cherry-pick (zero commits); branch kept until dropped; worktree removed",
          "done": "human declared solved (REPL) + adjudication complete (all Fn terminal) + fix-verification addenda where the human self-fixed + carried items enumerated in the manual-testing.md waiver"
        }
        $json$,
        $json$
        [
          "skipped by design: plan, plan-review, human plan approval, impl, section-3-1 (the task IS the review), unit-test, test-result-review, manual-test campaign (= WAIVED at charter with reason; human owns fixes)",
          "verdict-only mode: review.md -> verdict only; no fix phase",
          "zero task commits by construction"
        ]
        $json$,
        $json$
        {
          "D": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "tied-qn-unsettled",
              "irreversible",
              "high-risk"
            ],
            "rule": "Agent proposes decision + default + rationale. Reversible and low-risk: adopted without prompting, recorded. A plan Dn needs human fill only when tied to a Qn and the Qn fill does not settle it; irreversible/high-risk Dn (schema, public contract, deletion) always surfaces."
          },
          "F": {
            "agent_resolvable_first": false,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "contested",
              "criterion-waiving-deferral"
            ],
            "rule": "Human adjudication is this form's DONE criterion: Fn stays human-final. Agents record verdict proposals; the human adjudicates."
          },
          "Q": {
            "agent_resolvable_first": true,
            "attempts_required": [
              "worker",
              "plane"
            ],
            "evidence_required": true,
            "human_triggers": [
              "human-only-info"
            ],
            "rule": "Worker attempts first (charter, code, docs, prior artifacts); plane attempts second (cross-task context). The A-slot prompts the human only if both fail, or the answer is human-only information (preference, external fact, business intent)."
          }
        }
        $json$,
        extract(epoch FROM now())::bigint, 'system', extract(epoch FROM now())::bigint, 'system')
ON CONFLICT (form_id, form_version) DO NOTHING;

-- transition rows WAITING_FOR_REVIEW
INSERT INTO transitions (form_id, form_version, from_status, to_status, gate, created_at, created_by, updated_at, updated_by)
SELECT NULL,NULL,a,b,'form-v2',extract(epoch FROM now())::bigint,'system',extract(epoch FROM now())::bigint,'system'
FROM (VALUES ('IN_PROGRESS','WAITING_FOR_REVIEW'),('WAITING_FOR_REVIEW','IN_PROGRESS'),('WAITING_FOR_REVIEW','IN_REVIEW'),('WAITING_FOR_REVIEW','DONE'),('WAITING_FOR_REVIEW','CANCEL'),('WAITING_FOR_REVIEW','ON_STALE'),('ON_STALE','WAITING_FOR_REVIEW'),('IN_REVIEW','IN_PROGRESS'),('IN_REVIEW','WAITING_FOR_REVIEW'),('PLANNED','WAITING_FOR_REVIEW'),('DONE','WAITING_FOR_REVIEW'),('IN_PROGRESS','DONE'),('WAITING_FOR_REVIEW','PLANNED')) v(a,b)
WHERE NOT EXISTS (SELECT 1 FROM transitions t WHERE t.form_id IS NULL AND t.from_status=v.a AND t.to_status=v.b);
-- reviewer role removed (history preserved in reviews/decisions strings)
DELETE FROM agent_roles WHERE name='reviewer';
UPDATE agents SET role='plane' WHERE role='reviewer';
-- pending review slots -> review-subagent assignments (notice to plane)
INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at, created_by, updated_at, updated_by)
SELECT r.task_id,'plane','review_subagent_assignment',
 '{"task_id":"'||r.task_id||'","phase":"'||COALESCE(r.phase,'')||'","review_id":'||r.review_id||',"actor":"review-subagent","migrated":true}',
 extract(epoch FROM now())::bigint,'system',extract(epoch FROM now())::bigint,'system'
FROM reviews r JOIN tasks t ON t.task_id=r.task_id
WHERE r.verdict IS NULL AND t.status NOT IN ('DELIVERED','CANCEL')
AND NOT EXISTS (SELECT 1 FROM notices n WHERE n.task_id=r.task_id AND n.notice_type='review_subagent_assignment' AND n.body LIKE '%"review_id":'||r.review_id||'%');
-- not-delivered feature v0/v1 -> v2 phase remap (delivered/cancel frozen)
UPDATE tasks SET phase=CASE phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE phase END,
 step_id='feature-v2-'||CASE phase WHEN 'intake' THEN '01-intake' WHEN 'charter' THEN '02-charter' WHEN 'plan' THEN '03-plan' WHEN 'plan-review' THEN '04-plan-review' WHEN 'human-approval' THEN '05-human-approval' WHEN 'impl' THEN '06-impl' WHEN 'section-3-1' THEN '07-code-review' WHEN 'fix' THEN '08-fix' WHEN 'unit-test' THEN '09-unit-test' WHEN 'smoke-test' THEN '11-smoke-test' WHEN 'manual-test' THEN '11-smoke-test' WHEN 'final-review' THEN '13-final-review' WHEN 'done' THEN '15-done' WHEN 'delivery-approval' THEN '16-delivery-approval'
   WHEN 'test-result-review' THEN CASE WHEN EXISTS (SELECT 1 FROM artifacts a WHERE a.task_id=tasks.task_id AND a.name LIKE 'manual-test%') THEN '12-test-result-review' ELSE '10-test-result-review' END
   ELSE phase END,
 status=CASE WHEN status='IN_REVIEW' THEN 'WAITING_FOR_REVIEW' ELSE status END,
 form_version=2, updated_by='system'
WHERE form_id='feature' AND form_version IN (0,1) AND status NOT IN ('DELIVERED','CANCEL');
