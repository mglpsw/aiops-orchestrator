"""Under budget pressure, review-pack prose never displaces a contract rule (#221).

A required pack's floor is its identity and relation. Its description is the cheapest thing in the
contracts section to lose, so it goes before any evidence or rule, and the loss is told apart from a
lost contract by the positive `contracts_prose_only` impact.
"""

from __future__ import annotations

from app.agent_review import payload_cost_model
from app.agent_review.chunk_payload_builder import build_chunk_payloads
from app.agent_review.semantic_chunker import build_semantic_chunk_plan
from tests.agent_review.test_c2_executable_contract_gate_a import _base_intake, _brief

PROSE_ONLY = payload_cost_model.CONTRACTS_PROSE_ONLY_IMPACT
RULE_IDS = [f"rule-{index}" for index in range(6)]


def _intake():
    intake = _base_intake()
    intake.target_profile = {
        "domain_contracts": {
            "rules": [{"id": rule, "description": rule * 40, "paths": ["backend/api/*"]} for rule in RULE_IDS]
        },
        "review_packs": {
            "packs": {
                name: {"paths": ["backend/api/*"], "description": "P" * 700, "recommended_review_preset": "deep"}
                for name in ("calendar", "admin")
            }
        },
    }
    return intake


def _build(overflow: int):
    """Build the single chunk with `overflow` characters less than it needs untruncated."""
    intake = _intake()
    plan = build_semantic_chunk_plan(intake.model_dump(mode="json"), max_blocks=1, max_chars_per_block=60000)
    brief = _brief(intake, plan)

    def build():
        _, payloads = build_chunk_payloads(
            intake=intake, chunk_plan=plan, pr_brief=brief, checks=None, validation_evidence=None
        )
        return next(iter(payloads.values()))

    plan.chunks[0].prompt_budget_chars = build().truncation.original_chars - overflow
    return build()


def _rules(payload):
    return [item["id"] for item in payload.chunk_context["contracts_context"]["domain_contracts"]]


def _packs(payload):
    return payload.chunk_context["contracts_context"]["review_packs"]


def test_pack_prose_is_dropped_before_any_contract_rule():
    payload = _build(overflow=900)

    assert _rules(payload) == RULE_IDS
    assert sorted(pack["id"] for pack in _packs(payload)) == ["admin", "calendar"]
    assert any("description" not in pack for pack in _packs(payload))
    assert "contracts_context_reduced" in payload.truncation.coverage_impact
    assert PROSE_ONLY in payload.truncation.coverage_impact
    assert payload.truncation.emitted_chars <= payload.truncation.original_chars - 900


def test_a_dropped_rule_is_never_reported_as_prose_only():
    payload = _build(overflow=2600)

    assert len(_rules(payload)) < len(RULE_IDS)
    assert "contracts_context" in payload.truncation.omitted_sections
    assert PROSE_ONLY not in payload.truncation.coverage_impact


def test_a_payload_within_budget_is_untouched():
    payload = _build(overflow=0)

    assert _rules(payload) == RULE_IDS
    assert all("description" in pack for pack in _packs(payload))
    assert PROSE_ONLY not in payload.truncation.coverage_impact


def test_no_pack_does_not_charge_unemittable_prose_only_marker_near_budget():
    intake = _base_intake()
    intake.target_profile = {}
    context = intake.artifacts["file-diff-context"]["content"]
    context["files"] = context["files"][:1]
    context["coverage_requirements"]["should_review_files"] = []
    intake.artifacts["full-diff"]["content"] = (
        intake.artifacts["full-diff"]["content"].split("diff --git a/tests/")[0]
        .replace("+token=123", "+value=1 # " + "x" * 3593)
    )
    plan = build_semantic_chunk_plan(intake.model_dump(mode="json"), max_blocks=1, max_chars_per_block=8000)
    assert plan.chunks, plan.limitations
    _, payloads = build_chunk_payloads(intake=intake, chunk_plan=plan, pr_brief=_brief(intake, plan), checks=None, validation_evidence=None)
    assert payloads
    payload = next(iter(payloads.values()))
    assert PROSE_ONLY not in payload.truncation.coverage_impact
    assert "chunk_hunks_reduced" not in payload.truncation.coverage_impact


def test_contract_preserving_plan_splits_files_before_losing_applicable_rules():
    intake = _intake()
    files = ["backend/api/shifts.py", "backend/api/slots.py"]
    intake.artifacts["file-diff-context"]["content"] = {
        "files": [
            {"path": path, "status": "modified", "summary": "api"} for path in files
        ],
        "coverage_requirements": {
            "must_review_files": files,
            "should_review_files": [],
            "may_summarize_files": [],
        },
    }
    intake.artifacts["full-diff"]["content"] = "\n".join(
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,15 @@\n"
        + "\n".join(f"+value_{i} = compute_window(index_{i}, offset_{i})" for i in range(15))
        for path in files
    )

    def build(preserve: bool):
        plan = build_semantic_chunk_plan(
            intake.model_dump(mode="json"), max_blocks=4, max_chars_per_block=7000,
            preserve_contract_rules=preserve,
        )
        _, payloads = build_chunk_payloads(
            intake=intake, chunk_plan=plan, pr_brief=_brief(intake, plan),
            checks=None, validation_evidence=None,
        )
        return plan, list(payloads.values())

    legacy_plan, legacy_payloads = build(False)
    assert legacy_plan.status == "complete"
    assert len(legacy_plan.chunks) == 1
    assert len(_rules(legacy_payloads[0])) < len(RULE_IDS)

    strict_plan, strict_payloads = build(True)
    assert strict_plan.status == "complete"
    assert len(strict_plan.chunks) == 2
    assert {path for chunk in strict_plan.chunks for path in chunk.files} == set(files)
    for payload in strict_payloads:
        assert _rules(payload) == RULE_IDS
        assert sorted(pack["id"] for pack in _packs(payload)) == ["admin", "calendar"]
        assert "chunk_hunks_reduced" not in payload.truncation.coverage_impact
        if "contracts_context_reduced" in payload.truncation.coverage_impact:
            assert PROSE_ONLY in payload.truncation.coverage_impact
        assert payload.truncation.emitted_chars <= 7000


def test_contract_preserving_plan_refuses_a_single_file_if_rules_cannot_fit():
    intake = _intake()
    context = intake.artifacts["file-diff-context"]["content"]
    context["files"] = context["files"][:1]
    context["coverage_requirements"]["should_review_files"] = []
    intake.artifacts["full-diff"]["content"] = (
        intake.artifacts["full-diff"]["content"].split("diff --git a/tests/")[0]
    )
    legacy = build_semantic_chunk_plan(
        intake.model_dump(mode="json"), max_blocks=2, max_chars_per_block=5500
    )
    assert legacy.chunks

    strict = build_semantic_chunk_plan(
        intake.model_dump(mode="json"), max_blocks=2, max_chars_per_block=5500,
        preserve_contract_rules=True,
    )
    assert not strict.chunks
    assert strict.status == "degraded"
    assert "must_review_payload_oversize:backend/api/shifts.py" in strict.limitations
