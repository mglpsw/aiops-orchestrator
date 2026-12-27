# Release candidate v0.23.0 — AgentReview v1 contract context and standalone v2 hardening

**Status:** candidate release preparation. The last published stable release is
`v0.22.0@2ce1f45768b8779cb48ef8a302d4ed796349f0e5` until a new tag and
publication have been observed. The maintained source and consumer pin are
separate subjects.

## Scope and numbering

A MINOR release follows the existing stable-tag sequence. The accumulated
change includes both v1 corrections and substantial v2 feature and
hardening work; a patch-only label would conceal the latter. The v1 goal is
faithful material planning, truthful coverage, executable contract context and
bounded MethodGuidance, with no implicit consumer migration or authority.

- v1 real hunk planning and budget divergence protection (#225, #227, #231),
  textual coverage evidence (V1-C1, #366), executable contract context Gate A
  (V1-C2, #372), separate MethodGuidance (#373) and invalid/unsafe YAML/source
  handling (#374, #376, #377).
- Required pack identity and rules preserved over optional pack prose under
  budget pressure (#378); the marker overhead is charged only when the builder
  can emit it.
- Standalone distribution and target-pack hardening (#203, #223, #230, #351,
  #368), authenticated subject/trust and acquisition boundaries, canonical
  materialization, receipt-v2 response binding, and physical snapshot work.
- AOCM-MPACK and CI/qualification improvements, with the scope of every source
  obligation kept separate from runtime, release and consumer decisions.
- Offline validation portability: Bash trace and mount-namespace bootstrap
  tests remain discriminating independently of the host Bash version and a
  venv symlink hidden with the checkout. Private CAS cleanup tests use a
  per-test temporary root so unrelated parallel acquisitions cannot change
  their leak census.

## Compatibility and boundaries

The v1 and v2 contract identities remain explicit. AgentEscala currently pins
v1 to `v0.22.0` and its independent v2 shadow lane to `v0.21.0`.
AgentEscala #1090 must align the planner and builder character limits
(`--max-chars-per-block`, currently 8000 in the consumer), pass checks and
validation evidence, and select `semantic_pack` from the consumer contract
context before intake. A SHA substitution alone fails the budget and
contract-selection checks. Gate A qualifies the engine source; Gate B
qualifies the consumer projection and material configuration; Gate C
qualifies the exact engine–target–configuration pair, with evidence for
both members. The CT104 real canary is a distinct operational step that
requires its own authorization and evidence. See the
[execution roadmap](../campaign/agent-review-v1-freeze/04_EXECUTION_ROADMAP.md). The v2 lane remains shadow/informational, with
its existing consumer authority. The Router and its WorkPC availability are
separate operational subjects. This release candidate does not grant merge,
production execution, paid fallback or readiness on a consumer.

The v1 repin rollback restores the immutable `v0.22.0` pin and its compatible
consumer workflow, contract pack and configuration through the consumer's
qualified rollback process. Preserve the independent v2 shadow baseline
at `v0.21.0`, including its compatible pack and configuration. Application
and Router rollback procedures remain separately scoped.

## Release gates

- Freeze the exact release-preparation merge SHA and tree; preserve the full
  source diff and the required gates on that subject. The corrected #378
  source tree is `3810b29cf67ab8405550bfa8b3676ff2b2f9bae2` before release prep.
- Full offline validation (`scripts/local_validate.sh`) with bound report,
  census, explicit skips/limitations; adjudicate failure before publishing.
- Generated schemas, contract and benchmark gates (`scripts/ci_validate.sh`),
  independent review, and a clean isolated `--require-hashes --no-deps`
  install of `requirements-agent-review.lock` against the final candidate.
- Verify that the `v0.22.0` rollback source remains independently installable.
- Publication is a separate, version-specific maintainer decision. Publish
  `v0.23.0-rc.1` on the qualified immutable source, confirm the tag and prerelease
  artifacts. Publish final `v0.23.0` on that same source only if the RC is
  accepted and no code changes intervene. Any change requires a new RC; never
  move or reuse a public tag.
- Record actual tag identities and release receipts after publication. Repin
  #1090 and the CT104 canary are independent consumer qualification tasks.
