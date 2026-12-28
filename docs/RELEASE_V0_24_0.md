# Release candidate v0.24.0 — AgentReview v1 contract-preserving packing

Status: release preparation. The previous published stable source is
`v0.23.0@21a74291c7ce795a1ed657ca9dd2fcb136e40517`.

## Scope and compatibility

This incremental minor release adds an opt-in semantic chunk planning mode,
`--preserve-contract-rules`. The default v1 hunk-preserving planner remains
compatible. The new projection costs the real textual hunks, all applicable
domain contracts, each applicable pack's protected identity, and required
MethodGuidance. Required pack prose can be reduced in the same stage as the
builder. An individual file whose protected floor cannot fit is named
oversize and coverage remains degraded. The builder and quality gate retain
their existing coverage and fail-closed rules.

The AgentEscala #1090 candidate must acquire the exact published release SHA
and use the opt-in flag along with the same planner and builder character cap
and bound checks/evidence. The consumer must still verify the actual
manifest and review outcome. v2 stays shadow.

## Release and consumer gates

- Independent review, repository and release CI, full offline validation
  with a bound receipt, and clean Python 3.11 hashed lock install at the
  exact release source; verify schema/checksum artifacts.
- Freeze the qualified merge SHA/tree, publish `v0.24.0-rc.1`, verify its
  tag/assets and publish final `v0.24.0` on the same exact commit after
  successful read-back. A source change requires a new candidate.
- Verify that the prior v0.23.0 source remains independently installable.
  AgentEscala's current operational v1 pin remains v0.22.0 until a
  separately qualified adoption; restore that pin and its compatible
  workflow, pack and configuration if adopting this candidate is rolled
  back. Preserve the independent v0.21.0 v2 shadow baseline.
- Gate A engine source, Gate B consumer projection, Gate C exact pair
  combination, operational CT104 canary and deployment each have
  independent subjects and evidence. Release publication does not
  qualify the consumer pair or authorize its merge.
