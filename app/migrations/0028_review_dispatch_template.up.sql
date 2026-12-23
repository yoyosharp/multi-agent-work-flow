-- 0028_review_dispatch_template — review-subagent dispatch skeleton
-- (2026-12-21). Plan-review investigation: unbounded brief ran 61 min /
-- 60 calls with no voluntary finish, though depth caught a BLOCKER.
-- Template fixes shape only (budget line required, self-checkout, two
-- passes, claim-scoped depth, extension protocol, wake suppression,
-- task sizing); no hard budget values or tiers — the plane derives and
-- states the numeric budget per brief. Seeds carry same template.

UPDATE agent_roles
SET template = template || E'\n\nReview dispatch: when you dispatch a review subagent, the brief MUST contain, in this order:\n\n1. Budget line — a numeric tool-call budget and a numeric time budget, chosen by you for this review and stated with a one-line rationale (documents to read, anchors to verify, lenses, risk). Scale it to the review: a snippet review and a high-risk plan review do not get the same budget. No budget line = do not dispatch.\n2. Self-checkout clause — "When the budget is hit OR every anchor is verified: stop exploring and emit the final report from what you have. Items not reached are marked NOT-VERIFIED with a confidence label. Do not chase them."\n3. Two passes — Pass 1: read the brief documents, verify the anchors, emit draft per-lens verdicts with holes marked. Pass 2 (remaining budget only): deepen only items you flagged suspicious in Pass 1. Never end a turn on a progress note; keep the running verdict current so you can be harvested at any moment.\n4. Claim-scoped depth — verify assertions the reviewed document itself makes (anchors, "already nullable", "no dual lineage"). Do not audit adjacent code the document makes no claim about. The open-ended lens ("anything missing") is a sweep of notes from the other lenses, never a new search.\n5. Extension protocol — if the budget runs out while a suspected BLOCKER is mid-verification, say so in the report with what remains unverified; the plane decides whether to extend or re-dispatch. The reviewer never extends its own budget silently.\n\nWhile a reviewer is flying, its completion notification is your wake event; do not burn wake ticks re-reading unchanged state for it.\n\nTask sizing: smaller tasks cover less check surface — split so each task''s review fits a light budget; if review budget derivation comes out large, that is a signal to split the task, not raise the budget.',
    updated_by = 'system'
WHERE name = 'plane'
  AND template NOT LIKE '%Review dispatch: when you dispatch a review subagent%';
