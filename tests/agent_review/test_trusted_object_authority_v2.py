"""`#200-G1C` (issue #303) -- isolated immutable Git object-store authority.

This is the mandatory falsifier corpus named in #303: every historical
mechanism that refuted PR #302's four correction rounds (lazy-fetch/
partial-clone contamination) and PR #306's withdrawn S4 attempt (silent
false-negative ancestry determination), ported forward as regression tests
against the NEW `trusted_object_authority_v2.py` architecture.

Process discipline for this file (this project's established RED-first
practice, see `test_commit_derived_execution_identity_v2.py`'s own
docstring for the same pattern on the previous round): each test was run
against the `master` preceding the change it defends, to establish whether
it is a real gap or a control pinning behaviour that already held. That RED
run is recorded in this branch's commit history, not repeated here as
executable code -- the corpus that remains is the permanent GREEN regression
suite.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import os
import shutil
import signal
import socket
import stat as stat_module
import subprocess
import sys
import tempfile
import time
import unittest.mock
import zlib
from pathlib import Path, PurePosixPath

import pytest

from app.agent_review.commit_derived_execution_identity_v2 import (
    IDENTITY_AUTHORIZATION_UNDETERMINED_REASON_V2,
    IDENTITY_TREE_UNREADABLE_REASON_V2,
    IDENTITY_UNKNOWN_COMMIT_REASON_V2,
    ExecutedSourceIdentityError,
    authorize_commit_for_execution_v2,
    verify_executed_source_identity_v2,
)
from app.agent_review.git_commit_subject_v2 import (
    SubjectMaterialisationError,
    materialise_commit_subject_v2,
    resolve_commit_v2,
)
import app.agent_review.trusted_object_authority_v2 as trusted_object_authority_module_v2
from app.agent_review.trusted_object_authority_v2 import (
    TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_ALTERNATE_REJECTED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_BUDGET_EXCEEDED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_FORGED_CAPABILITY_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_OBJECT_HASH_MISMATCH_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_PACK_VERIFICATION_FAILED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_RELATIVE_REPO_ROOT_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_REPO_ROOT_NOT_NORMALISED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_REPOSITORY_UNUSABLE_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2,
    TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2,
    AuthorizedGitStorageSetV2,
    TrustedObjectAuthorityError,
    TrustedObjectAuthorityV2,
    _GitDirectoriesV2,
    open_trusted_object_authority_v2,
)

# -- fixtures ------------------------------------------------------------------


def _init_repo(repo: Path, *, branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", "-b", branch, "."], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "gc.auto", "0"], cwd=repo, check=True)
    subprocess.run(["git", "config", "maintenance.auto", "false"], cwd=repo, check=True)


def _commit_all(repo: Path, message: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", message], cwd=repo, check=True)
    return _rev_parse(repo, "HEAD")


def _rev_parse(repo: Path, ref: str) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", ref], cwd=repo, check=True, capture_output=True, text=True
    )
    return completed.stdout.strip()


def _linear_history_fixture(tmp_path: Path, *, seed: str = "") -> tuple[Path, str, str, str]:
    """`c1 -> c2 -> c3` on `main`, a package with one tracked file.

    `seed` is folded into the committed content: two independently-called
    fixtures with identical content, author, and commit message would
    otherwise risk landing on the exact same commit sha if both happen
    within the same one-second timestamp granularity git uses -- content
    identity is what git actually hashes, not call-site identity.
    """
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "a.py").write_text(f"V = 1\nSEED = {seed!r}\n")
    c1 = _commit_all(repo, f"c1 {seed}")
    (repo / "pkg" / "a.py").write_text(f"V = 2\nSEED = {seed!r}\n")
    c2 = _commit_all(repo, f"c2 {seed}")
    (repo / "pkg" / "a.py").write_text(f"V = 3\nSEED = {seed!r}\n")
    c3 = _commit_all(repo, f"c3 {seed}")
    return repo, c1, c2, c3


def _object_store_snapshot_v2(repo: Path) -> dict[str, str]:
    """Path (relative to `.git/objects`) -> content hash, for every file
    physically present. Used to prove a live repository's object store was
    or was not mutated by a call -- byte-for-byte, not just "count changed".
    """
    objects_dir = repo / ".git" / "objects"
    if not objects_dir.is_dir():
        return {}
    snapshot: dict[str, str] = {}
    for path in objects_dir.rglob("*"):
        if path.is_file():
            snapshot[str(path.relative_to(objects_dir))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def _make_promisor_partial_clone_v2(tmp_path: Path, *, remote_name: str = "origin") -> tuple[Path, Path, str, str]:
    """A genuine local partial clone: `source` has real server-side filter
    support enabled, `clone` is missing blob objects on disk and has a
    working promisor remote that WOULD lazily fetch them on demand -- the
    exact live mechanism PR #302's four correction rounds tried and failed
    to make safe by detection. Returns (clone_repo, source_repo, first_sha,
    second_sha).
    """
    source = tmp_path / "source"
    _init_repo(source, branch="main")
    (source / "pkg").mkdir()
    (source / "pkg" / "a.py").write_text("V = 1\n")
    first_sha = _commit_all(source, "first")
    (source / "pkg" / "a.py").write_text("V = 2\n")
    second_sha = _commit_all(source, "second")
    subprocess.run(["git", "config", "uploadpack.allowFilter", "true"], cwd=source, check=True)
    subprocess.run(["git", "config", "uploadpack.allowAnySHA1InWant", "true"], cwd=source, check=True)

    clone = tmp_path / "clone"
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--no-local",
            "--filter=blob:none",
            "--origin",
            remote_name,
            f"file://{source}",
            str(clone),
        ],
        check=True,
        capture_output=True,
    )
    promisor_value = subprocess.run(
        ["git", "config", "--get", f"remote.{remote_name}.promisor"],
        cwd=clone,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert promisor_value == "true", "fixture did not produce a genuine promisor remote -- test is not RED-valid"
    return clone, source, first_sha, second_sha


# -- 1-3: lazy fetch / promisor remote -- structurally dissolved -----------------


def test_actual_lazy_fetch_never_mutates_the_live_repositorys_object_store(tmp_path: Path) -> None:
    """The primary falsifier: a genuine partial clone with a working
    promisor remote, materialised through the new architecture. Historical
    root cause (PR #302, all four rounds): the live repository's object
    store gets silently written to by the very git invocation that was
    supposed to be read-only. `#200-G1C`'s property is structural, not
    detected -- the live repository's `.git/objects` must be BYTE-IDENTICAL
    before and after, because no fetch-capable git command is ever run
    against it."""
    clone, _source, first_sha, second_sha = _make_promisor_partial_clone_v2(tmp_path)
    before = _object_store_snapshot_v2(clone)

    destination = tmp_path / "subject"
    destination.mkdir()
    result = materialise_commit_subject_v2(repo_root=clone, ref=second_sha, destination=destination)

    after = _object_store_snapshot_v2(clone)
    assert after == before, "the live (hostile) repository's object store was mutated by a read"
    assert result.commit_sha == second_sha
    assert (destination / "pkg" / "a.py").read_text() == "V = 2\n"

    # Second, independent top-level call (the retry-contamination witness):
    # a completely fresh call must observe the exact same untouched state,
    # not a state quietly improved by whatever the first call did.
    destination_two = tmp_path / "subject_two"
    destination_two.mkdir()
    materialise_commit_subject_v2(repo_root=clone, ref=second_sha, destination=destination_two)
    assert _object_store_snapshot_v2(clone) == before

    # `first_sha`'s blob was never part of the clone's own initial checkout
    # (only the tip, `second_sha`, was) and a `--filter=blob:none` clone
    # otherwise fetches blobs lazily, on demand, from the promisor remote --
    # the exact live mechanism this architecture removes. That blob is
    # therefore genuinely, structurally absent from the private authority:
    # this must REFUSE, never silently fetch it to make the read succeed.
    destination_three = tmp_path / "subject_three"
    destination_three.mkdir()
    with pytest.raises(SubjectMaterialisationError):
        materialise_commit_subject_v2(repo_root=clone, ref=first_sha, destination=destination_three)
    assert _object_store_snapshot_v2(clone) == before, (
        "even a REFUSED read must not mutate the live repository's object store"
    )


def test_non_origin_promisor_remote_never_mutates_the_live_repositorys_object_store(tmp_path: Path) -> None:
    """PR #302 round 1's own gap: a hardcoded `remote.origin.promisor=false`
    override only ever covered a remote literally named `origin`. Proven
    moot here, not patched: the CAS build never reads *any* remote config,
    of any name, because it never copies `config` at all."""
    clone, _source, _first_sha, second_sha = _make_promisor_partial_clone_v2(tmp_path, remote_name="upstream")
    before = _object_store_snapshot_v2(clone)

    destination = tmp_path / "subject"
    destination.mkdir()
    materialise_commit_subject_v2(repo_root=clone, ref=second_sha, destination=destination)

    assert _object_store_snapshot_v2(clone) == before


@pytest.mark.parametrize("promisor_spelling", ["true", "yes", "on", "1"])
def test_every_promisor_boolean_spelling_is_equally_inert(tmp_path: Path, promisor_spelling: str) -> None:
    """PR #302 round 2's gap: only literal `true`/`false` were normalised,
    so `yes`/`on`/`1` slipped through a naive check. Dissolved here rather
    than enumerated: the CAS build never reads `remote.*.promisor` in any
    spelling, because it never reads `config` at all -- every spelling
    behaves identically (inertly)."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "remote", "add", "decoy", "file:///nonexistent"], cwd=repo, check=True)
    subprocess.run(["git", "config", "remote.decoy.promisor", promisor_spelling], cwd=repo, check=True)
    before = _object_store_snapshot_v2(repo)

    destination = tmp_path / "subject"
    destination.mkdir()
    materialise_commit_subject_v2(repo_root=repo, ref=c3, destination=destination)

    assert _object_store_snapshot_v2(repo) == before


def test_partialclonefilter_without_promisor_is_equally_inert(tmp_path: Path) -> None:
    """PR #302 round 2's specific gap: `remote.origin.partialclonefilter`
    alone, with `promisor` entirely unset, was independently sufficient to
    enable a fetch under the old detection-based design. Moot here: neither
    key is ever read, because `config` is never copied into the CAS."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "remote", "add", "origin", "file:///nonexistent"], cwd=repo, check=True)
    subprocess.run(["git", "config", "remote.origin.partialclonefilter", "blob:none"], cwd=repo, check=True)
    before = _object_store_snapshot_v2(repo)

    destination = tmp_path / "subject"
    destination.mkdir()
    materialise_commit_subject_v2(repo_root=repo, ref=c3, destination=destination)

    assert _object_store_snapshot_v2(repo) == before


# -- 4: retry / session-restart contamination -------------------------------------


def test_a_rejected_acquisition_followed_by_a_fresh_retry_still_refuses(tmp_path: Path) -> None:
    """The temporal-trust-epoch-mismatch witness (PR #302's hardest-refuted
    finding): a first rejected call must not leave anything a second,
    completely independent, top-level call could treat as pre-existing
    trusted input. There is no session object here for the second call to
    inherit -- each call to `authorize_commit_for_execution_v2` builds and
    tears down its own authority from nothing, so this is tested directly:
    two independent, sequential calls against a repository with a genuinely
    undeterminable ancestry closure (a deleted parent object -- see the
    ancestry section below) both refuse, identically."""
    repo, c1, c2, c3 = _linear_history_fixture(tmp_path)
    _delete_loose_object_v2(repo, c2)

    for _ in range(2):
        with pytest.raises(ExecutedSourceIdentityError) as excinfo:
            authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
        assert excinfo.value.reason_code == IDENTITY_AUTHORIZATION_UNDETERMINED_REASON_V2


def test_process_restart_does_not_convert_a_rejected_acquisition_into_a_trusted_baseline(
    tmp_path: Path,
    private_cas_temp_root: Path,
) -> None:
    """A first acquisition that is refused for resource reasons (a budget
    rejection standing in for "any rejected acquisition") must not leave
    behind a half-built authority that a later, independent acquisition
    -- simulating a fresh process -- could inherit or be confused by. Each
    call builds an entirely new private directory and removes it on exit
    regardless of outcome; nothing persists between them to inherit."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)

    stray_before = _count_stray_cas_dirs_v2(private_cas_temp_root)
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo, max_object_count=0):
            pass
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_BUDGET_EXCEEDED_REASON_V2
    assert _count_stray_cas_dirs_v2(private_cas_temp_root) == stray_before, (
        "a rejected acquisition leaked its private directory"
    )

    # A fresh, independent, correctly-budgeted acquisition is entirely
    # unaffected by the rejected one that preceded it.
    with open_trusted_object_authority_v2(repo) as authority:
        resolved = resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=c3)
        assert resolved == c3
    assert _count_stray_cas_dirs_v2(private_cas_temp_root) == stray_before


@pytest.fixture
def private_cas_temp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # The authority uses tempfile.mkdtemp without a dir. Give this test its
    # own root so other xdist workers cannot change its leak census.
    root = tmp_path / "cas-temp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    monkeypatch.setenv("TMPDIR", str(root))
    return root


def _count_stray_cas_dirs_v2(tmp_root: Path) -> int:
    return sum(1 for p in tmp_root.glob("agent_review_g1c_cas_v2_*") if p.is_dir())


# -- 5: linked worktree ------------------------------------------------------------


def test_linked_worktree_resolves_the_shared_object_store_not_the_private_worktree_dir(
    tmp_path: Path,
) -> None:
    """PR #302 round 3's own point-fix, carried forward on its insight (not
    its surrounding refuted snapshot mechanism): a linked worktree's
    `.git` is a FILE pointing at a private per-worktree directory holding
    only `HEAD`/`index`/per-worktree refs -- `objects/` lives in the shared
    common directory. Resolving `--git-dir` instead of `--git-common-dir`
    here would silently see an object-less repository."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    worktree = tmp_path / "linked-worktree"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(worktree), c3],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    assert (worktree / ".git").is_file(), "fixture did not produce a linked worktree"

    destination = tmp_path / "subject"
    destination.mkdir()
    result = materialise_commit_subject_v2(
        repo_root=worktree, ref=c1, destination=destination, authorized_storage_roots=[repo, worktree]
    )
    assert result.commit_sha == c1
    assert "V = 1" in (destination / "pkg" / "a.py").read_text()

    authorization = authorize_commit_for_execution_v2(
        repo_root=worktree, commit_sha=c1, trusted_ref_sha=c3, authorized_storage_roots=[repo, worktree]
    )
    assert authorization.authorized is True


def test_linked_worktree_head_resolves_the_linked_worktrees_own_commit_not_mains(
    tmp_path: Path,
) -> None:
    """Correction round 2 (independent human review, Finding 3): the test
    above uses explicit commit shas throughout, which masks this -- a
    linked worktree has a worktree-PRIVATE `HEAD` (in
    `.git/worktrees/<name>/HEAD`), genuinely different from the common
    `.git/HEAD` (the MAIN worktree's `HEAD`). Reading `HEAD` from the
    common dir (round 1's shape) silently resolves `ref="HEAD"` to the
    main worktree's checked-out commit instead of the linked worktree's
    own, with no error -- reproduced here exactly as the reviewer did,
    with a genuinely different `HEAD` on each side and a symbolic `"HEAD"`
    ref rather than an explicit sha."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    # Main worktree's HEAD stays at c3 (the branch tip); the linked
    # worktree is detached at c1 -- genuinely different commits.
    worktree = tmp_path / "linked-worktree"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(worktree), c1],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    assert _rev_parse(repo, "HEAD") == c3
    assert _rev_parse(worktree, "HEAD") == c1

    destination = tmp_path / "subject"
    destination.mkdir()
    result = materialise_commit_subject_v2(
        repo_root=worktree, ref="HEAD", destination=destination, authorized_storage_roots=[repo, worktree]
    )
    assert result.commit_sha == c1, (
        "materialise_commit_subject_v2(repo_root=linked_worktree, ref='HEAD') must resolve "
        "the LINKED worktree's own HEAD, not the main worktree's"
    )


# -- correction round 2 (independent human review of round 1's own fix) ----------
#
# Finding 1 (P1): packed objects were copied byte-verbatim and never had
# their identity re-verified -- a hostile `.pack`/`.idx` pair can serve one
# object's real bytes under a different object's claimed sha, exactly like
# the loose-object finding round 1 already closed, in the pack format
# instead. Finding 2 (P1): the round-1 symlink fix guards entries found
# DURING a walk (`_safe_scandir_no_symlinks_v2`) but not the ROOT path
# handed to it -- `objects`, `objects/pack`, `refs/heads`, `refs/tags` were
# all still checked with a plain `.is_dir()`, which follows a symlink at
# the root itself. Finding 3 (P2): documented above, adjacent to the
# existing linked-worktree test it complements.
#
# STOP/REDESIGN classification for Finding 2 (explicit, not silently
# skipped): this is judged NOT a refutation-diversity STOP signal. The
# violating mechanism is IDENTICAL to round 1's ("a pathlib call that
# follows symlinks by default, used somewhere in the objects/refs copy
# path, without a no-follow guard") -- round 1's own stated obligation was
# the general proposition "no symlink in the objects/refs tree is ever
# followed" (see this module's docstring: "a legitimate git objects/refs
# tree never contains a symlink"), not a narrower "only symlinks
# encountered as scandir entries". Finding 2's witnesses (root-level
# `.is_dir()` calls) lie inside that same demonstrated ground -- they are
# an incomplete application of round 1's own already-correct strategy
# (refuse-before-follow), not a categorically different attack idea
# defeating that strategy (contrast PR #302's actual refutation-diversity
# history: config-key enumeration -> partialclonefilter gap -> object-store
# snapshot/session redesign were three GENUINELY DIFFERENT strategies).
# Closed in this same round by applying the identical no-follow discipline
# to the remaining root-level call sites, not by a new mechanism.


def test_symlinked_objects_directory_root_is_refused(tmp_path: Path) -> None:
    """Finding 2, case B: the top-level `objects` directory itself
    symlinked to an arbitrary host directory. Round 1's fix (`_safe_scandir_
    no_symlinks_v2`) only guards entries found once a walk has already been
    entered with a real root -- `source_objects_dir.is_dir()`, checked
    BEFORE that walk is ever entered, still followed the symlink."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    outside = tmp_path / "outside_objects"
    outside.mkdir()
    (outside / "totally_unrelated_secret.txt").write_text("host bytes\n")

    objects_dir = repo / ".git" / "objects"
    shutil.rmtree(objects_dir)
    objects_dir.symlink_to(outside, target_is_directory=True)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked objects/ root")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    _ = c3


def test_symlinked_refs_heads_root_is_refused(tmp_path: Path) -> None:
    """Finding 2, case A: `refs/heads` ITSELF (not one ref inside it,
    which round 1's `test_symlinked_ref_is_refused` already covers)
    symlinked to an arbitrary host directory."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    outside = tmp_path / "outside_refs"
    outside.mkdir()
    (outside / "evil-branch").write_text(c3 + "\n")

    refs_heads = repo / ".git" / "refs" / "heads"
    shutil.rmtree(refs_heads)
    refs_heads.symlink_to(outside, target_is_directory=True)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked refs/heads root")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2


def test_symlinked_objects_pack_root_is_refused(tmp_path: Path) -> None:
    """Finding 2, `objects/pack` root specifically. The PROPERTY (a
    symlinked `objects/pack` must never be followed) is what this test
    asserts, not which specific line enforces it -- mutation testing found
    that `_copy_objects_dir_v2`'s own dedicated `pack_dir.is_symlink()`
    guard is, in the current control flow, provably redundant with the
    upstream `objects/`-level scan (which blanket-rejects ANY symlinked
    entry under `objects/`, "pack" included, before the pack-specific code
    ever runs) -- see the code comment at that guard for why it is kept
    anyway. This test still correctly verifies the property holds; it does
    not claim which specific guard is responsible for that."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    outside = tmp_path / "outside_pack"
    outside.mkdir()
    (outside / "sneaky_file.txt").write_text("host bytes\n")

    pack_dir = repo / ".git" / "objects" / "pack"
    import shutil; shutil.rmtree(pack_dir)
    pack_dir.symlink_to(outside, target_is_directory=True)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked objects/pack root")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    _ = c3


def test_symlinked_head_sibling_does_not_fool_the_alternate_containment_check(
    tmp_path: Path,
) -> None:
    """The alternates containment check's `HEAD`-sibling heuristic must
    itself be no-follow: a symlinked `HEAD` pointing at any file that
    happens to exist would otherwise let an ordinary, non-repository-shaped
    directory pass for free."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    ordinary_dir = tmp_path / "not_a_repository"
    ordinary_dir.mkdir()
    (ordinary_dir / "objects").mkdir()
    somewhere_else = tmp_path / "somewhere_else.txt"
    somewhere_else.write_text("exists, but is not a real git HEAD\n")
    (ordinary_dir / "HEAD").symlink_to(somewhere_else)

    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_text(str(ordinary_dir / "objects") + "\n")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo, authorized_storage_roots=[repo, ordinary_dir]):
            pytest.fail("should have raised -- symlinked HEAD sibling must not pass containment")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_ALTERNATE_REJECTED_REASON_V2
    _ = c3


def _build_forged_pack_pair_v2(tmp_path: Path) -> tuple[bytes, bytes, str, str]:
    """Build a REAL, legitimate one-object pack (containing blob B's real
    bytes), then hand-edit its `.idx` object-name table entry to claim a
    different blob A's sha instead (recomputing the idx's own trailing
    checksum) -- same fanout bucket as B, so a single-object pack's fanout
    table needs no further edit. Returns (pack_bytes, forged_idx_bytes,
    real_a, real_b)."""
    import hashlib
    import struct

    source = tmp_path / "pack_source"
    _init_repo(source)
    content_b = b"REAL CONTENT OF BLOB B\n"
    proc = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"], cwd=source, input=content_b, check=True, capture_output=True
    )
    real_b = proc.stdout.decode().strip()

    target_prefix = real_b[:2]
    real_a = None
    for i in range(200_000):
        candidate = f"FORGED CONTENT candidate {i}\n".encode()
        sha = hashlib.sha1(b"blob %d\0%b" % (len(candidate), candidate), usedforsecurity=False).hexdigest()  # noqa: S324
        if sha[:2] == target_prefix and sha != real_b:
            real_a = sha
            break
    assert real_a is not None, "did not find a same-fanout-bucket candidate"

    pack_prefix = tmp_path / "forged"
    proc = subprocess.run(
        ["git", "pack-objects", "--no-reuse-delta", str(pack_prefix)],
        cwd=source,
        input=(real_b + "\n").encode(),
        check=True,
        capture_output=True,
    )
    pack_sha = proc.stdout.decode().strip()
    pack_path = tmp_path / f"forged-{pack_sha}.pack"
    idx_path = tmp_path / f"forged-{pack_sha}.idx"
    assert pack_path.is_file() and idx_path.is_file()

    idx_bytes = bytearray(idx_path.read_bytes())
    assert idx_bytes[0:4] == b"\xfftOc"
    assert struct.unpack(">I", idx_bytes[4:8])[0] == 2
    fanout = struct.unpack(">256I", idx_bytes[8:8 + 256 * 4])
    assert fanout[255] == 1, "expected a one-object pack"
    names_offset = 8 + 256 * 4
    assert bytes(idx_bytes[names_offset:names_offset + 20]).hex() == real_b
    idx_bytes[names_offset:names_offset + 20] = bytes.fromhex(real_a)
    new_checksum = hashlib.sha1(idx_bytes[:-20], usedforsecurity=False).digest()  # noqa: S324
    idx_bytes[-20:] = new_checksum

    return pack_path.read_bytes(), bytes(idx_bytes), real_a, real_b


def test_forged_pack_index_object_identity_is_refused(tmp_path: Path) -> None:
    """Finding 1: a real pack containing blob B's bytes, paired with an
    `.idx` whose object-name table has been edited to claim that same byte
    range is a different blob A -- `git cat-file -p <A>` against this pair
    (verified with real git plumbing, independent of this module, before
    asserting against the module) returns B's bytes under A's identity.
    Acquisition must refuse rather than copy this pack in as trustworthy."""
    pack_bytes, forged_idx_bytes, real_a, real_b = _build_forged_pack_pair_v2(tmp_path)

    # Independent, real-git confirmation the forged pair actually fools
    # ordinary git reads (same verification the reviewer's own repro did),
    # BEFORE checking the module's behavior.
    victim_probe = tmp_path / "victim_probe"
    _init_repo(victim_probe)
    probe_pack_dir = victim_probe / ".git" / "objects" / "pack"
    (probe_pack_dir / "forged.pack").write_bytes(pack_bytes)
    (probe_pack_dir / "forged.idx").write_bytes(forged_idx_bytes)
    type_proc = subprocess.run(
        ["git", "cat-file", "-t", real_a], cwd=victim_probe, capture_output=True, text=True
    )
    content_proc = subprocess.run(["git", "cat-file", "-p", real_a], cwd=victim_probe, capture_output=True)
    assert type_proc.returncode == 0 and type_proc.stdout.strip() == "blob", (
        "fixture assumption violated: forged pair did not fool ordinary git reads"
    )
    assert content_proc.stdout == b"REAL CONTENT OF BLOB B\n", (
        "fixture assumption violated: forged identity did not serve B's real bytes"
    )
    fsck = subprocess.run(["git", "fsck", "--strict", "--full"], cwd=victim_probe, capture_output=True)
    assert fsck.returncode != 0, "fixture assumption violated: fsck did not detect the forgery either"

    # Now the actual module.
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    repo_pack_dir = repo / ".git" / "objects" / "pack"
    (repo_pack_dir / "forged.pack").write_bytes(pack_bytes)
    (repo_pack_dir / "forged.idx").write_bytes(forged_idx_bytes)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the forged pack/idx pair")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_PACK_VERIFICATION_FAILED_REASON_V2
    _ = real_b, c3


def test_legitimate_repacked_history_still_works(tmp_path: Path) -> None:
    """Positive counterpart: an ordinary, legitimate `git repack` (moving
    every object into a real pack, exactly the shape most real-world
    repositories converge to) must not be refused."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "repack", "-a", "-d", "--quiet"], cwd=repo, check=True, capture_output=True)
    assert list((repo / ".git" / "objects" / "pack").glob("*.pack")), (
        "fixture did not actually produce a pack"
    )

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True

    destination = tmp_path / "subject"
    destination.mkdir()
    materialised = materialise_commit_subject_v2(repo_root=repo, ref=c3, destination=destination)
    assert materialised.commit_sha == c3


# -- 6: forged / unbound capability -------------------------------------------------


def test_direct_construction_without_the_build_sentinel_is_refused(tmp_path: Path) -> None:
    """No caller outside this module holds the build sentinel
    `open_trusted_object_authority_v2` requires -- a direct construction
    attempt (the forgeable/unbound-proof-carrier shape from PR #302's
    round-3 refutation) is refused immediately, before any operation."""
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        TrustedObjectAuthorityV2(cas_root=tmp_path, expected_marker=b"x" * 32, _sentinel=object())
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_FORGED_CAPABILITY_REASON_V2


def test_a_capability_pointed_at_a_directory_with_no_matching_marker_is_refused(tmp_path: Path) -> None:
    """Even an instance that somehow obtains the real sentinel (an
    "insider" construction, simulating a bug or a hostile internal caller)
    is refused on first use unless the directory it names actually holds
    the exact marker this module wrote at build time -- an arbitrary
    directory (never built by `open_trusted_object_authority_v2`) has no
    such marker."""
    import app.agent_review.trusted_object_authority_v2 as authority_module

    arbitrary_dir = tmp_path / "not-a-real-authority"
    arbitrary_dir.mkdir()
    forged = TrustedObjectAuthorityV2(
        cas_root=arbitrary_dir,
        expected_marker=b"x" * 32,
        _sentinel=authority_module._BUILD_SENTINEL_V2,  # noqa: SLF001 -- simulating an insider forgery
    )
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        _ = forged.trusted_repo_root
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_FORGED_CAPABILITY_REASON_V2


# -- 7: session bound to a repository, not suppliable across repositories ---------


def test_no_operation_accepts_an_external_repository_path(tmp_path: Path) -> None:
    """Structural, not behavioural: there is no parameter on
    `TrustedObjectAuthorityV2` by which a caller could name *which*
    repository an operation targets -- every operation is against the
    exact directory the instance built for itself. This is what makes "a
    session opened for repo A supplied to a call targeting repo B" -- PR
    #302's other round-3 refutation -- inexpressible rather than merely
    guarded against."""
    for name, member in inspect.getmembers(TrustedObjectAuthorityV2):
        if name.startswith("_") or not callable(member):
            continue
        signature = inspect.signature(member)
        for parameter_name in signature.parameters:
            assert parameter_name not in ("repo_root", "cwd", "path", "repo", "repository"), (
                f"{name} accepts {parameter_name!r} -- a capability must not take an external repo path"
            )


def test_an_authority_built_for_one_repository_has_no_knowledge_of_a_different_one(tmp_path: Path) -> None:
    """Even setting the (structurally absent) parameter question aside:
    prove by construction that an authority built from repo A cannot answer
    anything about repo B's commits -- its private copy simply never
    contains B's objects."""
    repo_a, c1_a, _c2_a, c3_a = _linear_history_fixture(tmp_path / "a", seed="repo-a")
    repo_b, c1_b, _c2_b, c3_b = _linear_history_fixture(tmp_path / "b", seed="repo-b")
    assert c1_a != c1_b and c3_a != c3_b

    with open_trusted_object_authority_v2(repo_a) as authority_a:
        assert resolve_commit_v2(repo_root=authority_a.trusted_repo_root, ref=c1_a) == c1_a
        with pytest.raises(SubjectMaterialisationError):
            resolve_commit_v2(repo_root=authority_a.trusted_repo_root, ref=c3_b)


# -- 8-10: ancestry-determination integrity (the withdrawn S4 mechanisms) ---------


def _object_path_for_sha_v2(repo: Path, sha: str) -> Path:
    return repo / ".git" / "objects" / sha[:2] / sha[2:]


def _delete_loose_object_v2(repo: Path, sha: str) -> None:
    object_path = _object_path_for_sha_v2(repo, sha)
    assert object_path.is_file(), "fixture assumption violated: object is not a loose object"
    object_path.unlink()


def _overwrite_loose_object_v2(object_path: Path, data: bytes) -> None:
    """Real git writes loose objects read-only (mode 0444) -- overwriting
    one (simulating a hostile actor with genuine filesystem write access,
    exactly the threat this module defends against) legitimately requires
    `chmod`ing it writable first, same as a real attacker would need to.
    Plain `write_bytes()` alone only worked in this suite's dev sandbox
    because that shell runs as root (DAC-bypassing); CI's unprivileged
    runner user correctly enforces the read-only bit and raises
    `PermissionError` without this."""
    object_path.chmod(0o644)
    object_path.write_bytes(data)


def test_deleted_parent_object_yields_undetermined_not_a_false_negative(tmp_path: Path) -> None:
    """Withdrawn S4 mechanism #2 (object-store corruption): a reachable
    parent object physically removed from the store makes `git
    merge-base --is-ancestor` exit 1 -- indistinguishable, by exit code
    alone, from a genuine non-ancestor. `authorize_commit_for_execution_v2`
    must not report `authorized=False` here: the closure could not be
    completely enumerated, so the honest answer is
    `IDENTITY_AUTHORIZATION_UNDETERMINED_REASON_V2`, not a silent False."""
    repo, c1, c2, c3 = _linear_history_fixture(tmp_path)
    _delete_loose_object_v2(repo, c2)

    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert excinfo.value.reason_code == IDENTITY_AUTHORIZATION_UNDETERMINED_REASON_V2


def test_shallow_history_yields_undetermined_not_a_false_negative(tmp_path: Path) -> None:
    """Withdrawn S4 mechanism #1: a shallow clone's boundary commit reports
    no parent at all (via `.git/shallow`, never copied into the authority),
    so a real ancestor beyond the boundary is indistinguishable from a
    genuine non-ancestor by exit code alone. Reproduced with two
    independent shallow fetches into one local repository, each anchored
    at a different point in the same true linear history, so both `c1` and
    `c3` resolve locally while the connecting `c2` is absent -- exactly
    the shape that made `git merge-base --is-ancestor c1 c3` return exit 1
    silently under the withdrawn design."""
    source = tmp_path / "source"
    _init_repo(source, branch="main")
    (source / "pkg").mkdir()
    (source / "pkg" / "a.py").write_text("V = 1\n")
    c1 = _commit_all(source, "c1")
    (source / "pkg" / "a.py").write_text("V = 2\n")
    _c2 = _commit_all(source, "c2")
    (source / "pkg" / "a.py").write_text("V = 3\n")
    c3 = _commit_all(source, "c3")
    subprocess.run(["git", "config", "uploadpack.allowReachableSHA1InWant", "true"], cwd=source, check=True)

    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "--quiet", "--no-local", "--depth=1", f"file://{source}", str(clone)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "fetch", "--quiet", "--depth=1", "origin", f"{c1}:refs/heads/c1-shallow-tip"],
        cwd=clone,
        check=True,
        capture_output=True,
    )
    assert _rev_parse(clone, "refs/heads/c1-shallow-tip") == c1
    assert _rev_parse(clone, "HEAD") == c3

    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        authorize_commit_for_execution_v2(repo_root=clone, commit_sha=c1, trusted_ref_sha=c3)
    assert excinfo.value.reason_code == IDENTITY_AUTHORIZATION_UNDETERMINED_REASON_V2


def test_grafts_file_is_never_consulted(tmp_path: Path) -> None:
    """`.git/info/grafts` is legacy history-rewriting -- never copied into
    the authority (only `objects/`, `refs/heads`, `refs/tags`,
    `packed-refs`, `HEAD` are). A hostile grafts entry that would sever
    `c3` from its real parent `c2` if consulted has no effect: the real,
    complete history is what the authority was built from."""
    repo, c1, c2, c3 = _linear_history_fixture(tmp_path)
    grafts_path = repo / ".git" / "info" / "grafts"
    grafts_path.parent.mkdir(parents=True, exist_ok=True)
    grafts_path.write_text(f"{c3}\n")  # rewrites c3 to have NO parents
    subprocess.run(["git", "config", "advice.graftFileDeprecated", "false"], cwd=repo, check=True)

    # Sanity: the live repository's OWN git, asked directly, is fooled --
    # this proves the fixture is a real, live hazard, not a no-op.
    hostile_view = subprocess.run(
        ["git", "merge-base", "--is-ancestor", c1, c3], cwd=repo, capture_output=True
    )
    assert hostile_view.returncode != 0, "fixture's grafts file did not actually fool a direct git invocation"

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True
    _ = c2


def test_git_replace_never_affects_ancestry_determination(tmp_path: Path) -> None:
    """Companion to the existing materialisation-side replace test: `git
    replace` must not affect the ancestry decision either. `refs/replace/*`
    is never copied into the authority, and every bounded git invocation
    additionally carries `--no-replace-objects` as defense in depth."""
    repo, c1, c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "replace", c1, c3], cwd=repo, check=True)
    try:
        result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
        assert result.authorized is True
    finally:
        subprocess.run(["git", "replace", "-d", c1], cwd=repo, check=True)
    _ = c2


def test_hostile_config_in_the_live_repository_is_never_read(tmp_path: Path) -> None:
    """The CAS's own `config` is hand-authored from scratch, never copied
    from the live repository -- a hostile or malformed `config` in the
    live repository (here: garbage appended directly to the file, bypassing
    `git config`'s own validation) has no effect on anything read through
    the authority."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    config_path = repo / ".git" / "config"
    with config_path.open("a") as handle:
        handle.write("\n[this is not valid git config syntax at all !!! ===\n")

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True


# -- 11: alternate object directory -- flattened, not chained ----------------------


def test_alternate_object_directory_is_flattened_into_the_authority(tmp_path: Path) -> None:
    """An `objects/info/alternates` entry (e.g. from `git clone --reference`)
    names a second object store a repository legitimately depends on.
    Historical falsifier item: "an alternate object directory". This is
    not refused -- it is recursively copied into the SAME private
    authority, so the result is self-contained and correct, never a
    dangling reference the authority itself would need to chase later."""
    base = tmp_path / "base"
    _init_repo(base, branch="main")
    (base / "pkg").mkdir()
    (base / "pkg" / "a.py").write_text("V = 1\n")
    base_sha = _commit_all(base, "base commit")

    fork = tmp_path / "fork"
    subprocess.run(
        # `--shared` implies `--local`; combining it with `--no-local` would
        # make git fall back to a real, self-contained copy with no
        # alternates link at all, defeating this fixture's purpose.
        ["git", "clone", "--quiet", "--shared", str(base), str(fork)],
        check=True,
        capture_output=True,
    )
    alternates_path = fork / ".git" / "objects" / "info" / "alternates"
    assert alternates_path.is_file(), "fixture did not produce an alternates file"

    # `fork`'s own objects directory does not have `base_sha`'s objects --
    # only the alternate does.
    own_object_path = _object_path_for_sha_v2(fork, base_sha)
    assert not own_object_path.is_file()

    destination = tmp_path / "subject"
    destination.mkdir()
    result = materialise_commit_subject_v2(
        repo_root=fork, ref=base_sha, destination=destination, authorized_storage_roots=[base, fork]
    )
    assert result.commit_sha == base_sha
    assert (destination / "pkg" / "a.py").read_text() == "V = 1\n"


# -- 12: fake `git` earlier in PATH -------------------------------------------------


def test_fake_git_earlier_in_path_is_never_executed_by_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Companion to the existing materialisation-side test: the same
    guarantee for `authorize_commit_for_execution_v2`'s own git
    invocations (`--git-common-dir` resolution, the CAS's internal
    `rev-parse --git-dir` self-check, and `prove_ancestry`'s `rev-list`) --
    all go through the same hardened `bounded_git_v2.run_bounded_git_v2`,
    which resolves `git` against `os.defpath`, never the caller's `PATH`."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)

    marker = tmp_path / "fake-git-ran"
    fake_git_dir = tmp_path / "fake-bin"
    fake_git_dir.mkdir()
    fake_git = fake_git_dir / "git"
    fake_git.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    fake_git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_git_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True
    assert not marker.exists()


# -- concurrent mutation of the live repository during acquisition ---------------


def test_object_deleted_from_the_live_repository_mid_copy_is_a_typed_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    private_cas_temp_root: Path,
) -> None:
    """A concurrent writer to the LIVE (hostile, by threat model) repository
    can remove or replace an object between this module's directory
    enumeration and its subsequent read of that same path -- a TOCTOU
    window inherent to reading any live filesystem. The acquisition must
    fail as a typed `TrustedObjectAuthorityError`, never let a raw
    `OSError` escape this module's otherwise fully-typed error surface,
    and must not leave a partially-built private directory behind."""
    import app.agent_review.trusted_object_authority_v2 as authority_module

    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)

    # G1C2: acquisition is descriptor-anchored -- loose objects are listed
    # via `os.scandir(fanout_fd)` (an fd, not a path) and opened relative
    # to that SAME fd. Simulate the concurrent deletion at the `scandir`
    # level instead of `open`: delete the first object a fanout-shaped
    # listing reports, immediately after listing it but before the module
    # gets to open it -- the listing itself still reports it as having
    # existed, exactly like a real concurrent unlink racing the walk.
    real_scandir = os.scandir

    class _EntriesContextManager:
        """Wraps a pre-listed entries list so it supports BOTH plain
        iteration (`for x in os.scandir(fd):`, the module's own usage) and
        the context-manager protocol (`with os.scandir(fd) as it:`, used
        internally by unrelated stdlib callers such as `shutil.rmtree`'s
        safe-fd cleanup during this authority's own teardown) -- matching
        real `os.scandir`'s dual API."""

        def __init__(self, entries: list) -> None:
            self._entries = entries

        def __iter__(self):
            return iter(self._entries)

        def __enter__(self):
            return iter(self._entries)

        def __exit__(self, *exc_info: object) -> None:
            return None

    def flaky_scandir(path="."):
        # Only fd-based calls (the module's own descriptor-anchored
        # traversal, and `shutil.rmtree`'s own internal fd-based cleanup)
        # are of interest here -- path-based calls (e.g. `Path.glob()`'s
        # own internal usage, used by this test's `_count_stray_cas_dirs_v2`
        # helper) must keep the real, unmodified `os.scandir` behavior.
        if not isinstance(path, int):
            return real_scandir(path)
        entries = list(real_scandir(path))
        looks_like_fanout_contents = bool(entries) and all(
            entry.is_file(follow_symlinks=False)
            and len(entry.name) in (38, 62)
            and all(c in "0123456789abcdef" for c in entry.name)
            for entry in entries
        )
        if looks_like_fanout_contents:
            os.unlink(entries[0].name, dir_fd=path)
        return _EntriesContextManager(entries)

    monkeypatch.setattr(os, "scandir", flaky_scandir)

    stray_before = _count_stray_cas_dirs_v2(private_cas_temp_root)
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised before yielding an authority")
    assert excinfo.value.reason_code == authority_module.TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2
    assert _count_stray_cas_dirs_v2(private_cas_temp_root) == stray_before
    _ = c3


# -- 13: hard budgets precede untrusted parsing -------------------------------------


def test_object_copy_budget_exceeded_is_refused_before_any_git_reading_primitive_runs(
    tmp_path: Path,
) -> None:
    """CAEM ADR 0011's "hard budgets precede untrusted parsing", applied to
    acquisition: a budget refusal happens during the raw filesystem copy,
    strictly before any of the copied bytes are handed to git for
    interpretation."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo, max_total_bytes=1):
            pytest.fail("should have raised before yielding an authority")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_BUDGET_EXCEEDED_REASON_V2
    _ = c3


# -- 14: happy path sanity (the property must not just always-refuse) --------------


def test_ordinary_authorization_and_materialisation_still_work_end_to_end(tmp_path: Path) -> None:
    """A refusal-only corpus cannot detect over-rejection -- this asserts
    the new architecture still produces the correct positive answer for a
    completely ordinary, non-hostile repository."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True
    assert result.commit_sha == c1
    assert result.trusted_ref_sha == c3

    destination = tmp_path / "subject"
    destination.mkdir()
    materialised = materialise_commit_subject_v2(repo_root=repo, ref=c3, destination=destination)
    assert materialised.commit_sha == c3
    assert "V = 3" in (destination / "pkg" / "a.py").read_text()


def test_unresolvable_commit_still_raises_unknown_commit_not_undetermined(tmp_path: Path) -> None:
    """An sha that simply does not exist anywhere is a different fact from
    an sha that exists but whose ancestry cannot be fully proven -- the two
    reason codes must not collapse into each other."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        authorize_commit_for_execution_v2(repo_root=repo, commit_sha="d" * 40, trusted_ref_sha=c3)
    assert excinfo.value.reason_code == IDENTITY_UNKNOWN_COMMIT_REASON_V2


# -- correction round 1 (post-review, both lanes) -----------------------------
#
# Lane A (acquisition/trust-transition) reproduced three P0s with runnable
# repro scripts against the pre-correction head: (1) symlink-following in the
# objects/refs copy walk let a hostile checkout redirect a fanout directory or
# ref to arbitrary host bytes; (2) the budget check ran AFTER a full
# `read_bytes()`, reactive rather than preventive; (3) `_parse_alternates_v2`
# had zero containment check, letting an ordinary host directory (e.g. `/etc`)
# be flattened into the CAS as if it were a real object store. Lane B (graph/
# authorization truth) reproduced, TWICE, through the real production path
# (`authorize_commit_for_execution_v2` -> `prove_ancestry`), that a loose
# object's content was never re-verified against the sha its own storage path
# claims -- overwriting a loose object's bytes at its existing, predictable
# path flipped a genuine ancestor to `authorized=False` and an unrelated,
# never-integrated commit to `authorized=True`, both silently, no exception.
#
# All five are fixed under ONE coherent design change (content re-verification
# at CAS-copy time for loose objects + no-follow reads throughout + pre-stat
# budget checks + alternates structural containment), not four separate
# patches -- see `trusted_object_authority_v2.py`'s `_verify_loose_object_hash_v2`,
# `_read_regular_file_charged_v2`, `_safe_scandir_no_symlinks_v2`, and
# `_looks_like_git_objects_directory_v2`.


def test_loose_object_overwritten_at_its_own_path_no_longer_silently_authorizes_false(
    tmp_path: Path,
) -> None:
    """Lane B finding #1, independently reproduced against the real
    `authorize_commit_for_execution_v2` production path before this
    correction existed (`/tmp/loose_poc/repro.py`). `c1 -> c2 -> c3`; `c1`
    is root (no parent), so overwriting `c2`'s loose object with `c1`'s own
    bytes truncates the real ancestry at `c2`'s path without deleting or
    corrupting anything -- git decompresses it just fine, it simply is not
    `c2`'s real content any more. Before this correction: `authorized`
    silently flipped `True` -> `False`, no exception. After: refused."""
    repo, c1, c2, c3 = _linear_history_fixture(tmp_path)

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True

    c1_obj = _object_path_for_sha_v2(repo, c1)
    c2_obj = _object_path_for_sha_v2(repo, c2)
    _overwrite_loose_object_v2(c2_obj, c1_obj.read_bytes())

    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert excinfo.value.reason_code == IDENTITY_TREE_UNREADABLE_REASON_V2


def test_forged_parent_line_spliced_into_existing_object_path_no_longer_authorizes_true(
    tmp_path: Path,
) -> None:
    """Lane B finding #2, independently reproduced against the real
    `authorize_commit_for_execution_v2` production path before this
    correction existed (`/tmp/loose_poc/repro2.py`). An unrelated, never-
    merged `evil` commit is genuinely NOT an ancestor of `c3`. Overwriting
    `c2`'s loose object with forged content (same tree/author/committer,
    with an added `parent evil` line spliced in -- a different real sha
    than `c2`'s, stored at `c2`'s own path) spliced `evil` into `c3`'s
    apparent ancestry. Before this correction: `authorized` silently
    flipped `False` -> `True`, no exception, for a commit that was never
    actually integrated. After: refused."""
    repo, c1, c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "checkout", "--quiet", "-b", "evil", c1], cwd=repo, check=True)
    (repo / "pkg" / "evil.py").write_text("PWNED=1\n")
    evil = _commit_all(repo, "evil-commit")
    subprocess.run(["git", "checkout", "--quiet", "main"], cwd=repo, check=True)

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=evil, trusted_ref_sha=c3)
    assert result.authorized is False

    raw = subprocess.run(
        ["git", "cat-file", "commit", c2], cwd=repo, capture_output=True, check=True
    ).stdout
    lines = raw.split(b"\n")
    tree_line = next(line for line in lines if line.startswith(b"tree "))
    rest_index = lines.index(tree_line) + 1
    forged_content = tree_line + b"\n" + b"parent " + evil.encode() + b"\n" + b"\n".join(lines[rest_index:])
    header = f"commit {len(forged_content)}\0".encode()
    forged_true_sha = hashlib.sha1(header + forged_content, usedforsecurity=False).hexdigest()  # noqa: S324
    assert forged_true_sha != c2, "forged content must genuinely differ from c2 -- not a no-op fixture"

    c2_obj = _object_path_for_sha_v2(repo, c2)
    _overwrite_loose_object_v2(c2_obj, zlib.compress(header + forged_content))

    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        authorize_commit_for_execution_v2(repo_root=repo, commit_sha=evil, trusted_ref_sha=c3)
    assert excinfo.value.reason_code == IDENTITY_TREE_UNREADABLE_REASON_V2


def test_loose_object_hash_verification_is_reachable_at_the_authority_level(tmp_path: Path) -> None:
    """Same forged-loose-object shape as the two tests above, exercised
    directly against `open_trusted_object_authority_v2` (rather than
    through `authorize_commit_for_execution_v2`'s error-mapping) to assert
    the precise, specific reason code the CAS build itself raises."""
    repo, c1, c2, _c3 = _linear_history_fixture(tmp_path)
    c1_obj = _object_path_for_sha_v2(repo, c1)
    c2_obj = _object_path_for_sha_v2(repo, c2)
    _overwrite_loose_object_v2(c2_obj, c1_obj.read_bytes())

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised while copying the tampered loose object")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_OBJECT_HASH_MISMATCH_REASON_V2


def test_symlinked_loose_object_fanout_directory_is_refused(tmp_path: Path) -> None:
    """Lane A finding #1: `.git/objects/<xx>` symlinked to an arbitrary
    host directory must never have its target's bytes copied into the CAS
    as if they were real loose objects."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    decoy = tmp_path / "decoy_fanout"
    decoy.mkdir()
    (decoy / "0123456789abcdef0123456789abcdef012345").write_bytes(b"not a real git object")

    objects_dir = repo / ".git" / "objects"
    fanout_dirs = [p for p in objects_dir.iterdir() if p.is_dir() and len(p.name) == 2]
    assert fanout_dirs, "fixture must have produced at least one real fanout directory"
    victim = fanout_dirs[0]
    shutil.rmtree(victim)
    victim.symlink_to(decoy, target_is_directory=True)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked fanout directory")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    _ = c3


def test_symlinked_ref_is_refused(tmp_path: Path) -> None:
    """Lane A finding #1, refs side: `.git/refs/heads/<name>` symlinked to
    an arbitrary host path must never be read and copied verbatim."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    decoy = tmp_path / "decoy_ref_target"
    decoy.write_text(c3 + "\n")

    evil_ref = repo / ".git" / "refs" / "heads" / "evil"
    evil_ref.symlink_to(decoy)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked ref")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2


def test_symlinked_packed_refs_is_refused(tmp_path: Path) -> None:
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    decoy = tmp_path / "decoy_packed_refs"
    decoy.write_text(f"{c3} refs/heads/main\n")
    (repo / ".git" / "packed-refs").symlink_to(decoy)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked packed-refs file")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2


def test_symlinked_alternates_file_is_refused(tmp_path: Path) -> None:
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    decoy = tmp_path / "decoy_alternates"
    decoy.write_text("/nonexistent\n")
    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").symlink_to(decoy)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised on the symlinked alternates file")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    _ = c3


def test_budget_is_checked_from_stat_before_any_content_is_read(tmp_path: Path) -> None:
    """Lane A finding #2, exercised directly against the corrected
    low-level primitive: `os.read` must never be called at all once
    `fstat`-derived pre-charge has already exceeded budget -- proving the
    check is genuinely preventive (before any byte enters memory), not
    merely reactive (after a full read)."""
    import unittest.mock

    import app.agent_review.trusted_object_authority_v2 as authority_module

    big_file = tmp_path / "big"
    big_file.write_bytes(b"x" * 4096)

    tracker = authority_module._ObjectCopyBudgetTrackerV2(  # noqa: SLF001
        authority_module._ObjectCopyBudgetV2(  # noqa: SLF001
            max_total_bytes=10, max_object_count=1000, max_alternate_depth=8
        )
    )

    original_os_read = os.read
    read_was_called = False

    def spy_os_read(*args, **kwargs):
        nonlocal read_was_called
        read_was_called = True
        return original_os_read(*args, **kwargs)

    # G1C2: the low-level read primitive now operates on an ALREADY-OPEN
    # descriptor (`_read_and_close_fd_charged_v2`), not a path -- open it
    # here exactly as the module's own acquisition code would.
    fd = os.open(big_file, os.O_RDONLY | os.O_NOFOLLOW)
    with unittest.mock.patch.object(os, "read", spy_os_read):
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            authority_module._read_and_close_fd_charged_v2(fd, tracker)  # noqa: SLF001

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_BUDGET_EXCEEDED_REASON_V2
    assert read_was_called is False, "budget must be checked from fstat before any os.read call"


def test_alternate_pointing_at_an_ordinary_non_repository_directory_is_refused(
    tmp_path: Path,
) -> None:
    """Lane A finding #3: an `objects/info/alternates` entry naming an
    ordinary host directory that was never shaped like a git repository
    (no sibling `HEAD`) must be refused, not flattened into the CAS as if
    it were a real object store."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    ordinary_dir = tmp_path / "not_a_repository_at_all"
    ordinary_dir.mkdir()
    (ordinary_dir / "just_some_file.txt").write_text("nothing to see here\n")

    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_text(str(ordinary_dir) + "\n")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo, authorized_storage_roots=[repo, ordinary_dir]):
            pytest.fail("should have raised on the non-repository-shaped alternate")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_ALTERNATE_REJECTED_REASON_V2
    _ = c3


def test_legitimate_alternate_still_works_after_containment_check(tmp_path: Path) -> None:
    """Positive counterpart to the refusal test above -- the containment
    check must not break the real, already-covered `--shared` clone
    workflow (a genuine alternate always has a `HEAD` sibling)."""
    base = tmp_path / "base"
    _init_repo(base, branch="main")
    (base / "pkg").mkdir()
    (base / "pkg" / "a.py").write_text("V = 1\n")
    base_sha = _commit_all(base, "base commit")

    fork = tmp_path / "fork"
    subprocess.run(
        ["git", "clone", "--quiet", "--shared", str(base), str(fork)], check=True, capture_output=True
    )

    destination = tmp_path / "subject"
    destination.mkdir()
    result = materialise_commit_subject_v2(
        repo_root=fork, ref=base_sha, destination=destination, authorized_storage_roots=[base, fork]
    )
    assert result.commit_sha == base_sha


def test_packed_refs_with_ordinary_content_still_round_trips(tmp_path: Path) -> None:
    """Regression guard for the anchored packed-refs parsing (Lane A P2):
    an ordinary, legitimate `packed-refs` file must still work exactly as
    before -- the fix narrows what an incidental-substring line could
    smuggle in, not what a real ref line means."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "pack-refs", "--all"], cwd=repo, check=True)
    assert (repo / ".git" / "packed-refs").is_file()

    result = authorize_commit_for_execution_v2(repo_root=repo, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True


def test_authority_dataclass_is_frozen(tmp_path: Path) -> None:
    """Lane A P2: `TrustedObjectAuthorityV2` is frozen like every sibling
    dataclass in this package's threat-scoped modules -- its own
    "unforgeable" docstring claim should not be contradicted by ordinary
    post-construction mutability."""
    repo, _c1, _c2, _c3 = _linear_history_fixture(tmp_path)
    with open_trusted_object_authority_v2(repo) as authority:
        with pytest.raises(dataclasses.FrozenInstanceError):
            authority._cas_root = Path("/tmp/evil")  # noqa: SLF001


# -- G1C2 correction round 1 (independent human review of the new architecture) --
#
# Two real P1s (Lane A): an uncaught `ValueError` on an embedded NUL byte in
# attacker-influenced path content escaping this module's typed-error
# contract, and an fd leak / double-close in the segment-resolution loop's
# error handling if closing a superseded fd itself raises. One P2 taken
# (Lane A): removed a redundant `Path.is_dir()` pre-check on `repo_root`,
# inconsistent with this module's own "the open is the check" principle.
#
# Lane B also flagged a documentation/evidence-trail discrepancy: the
# module docstring's TOCTOU-immunity claim ("verified empirically... see
# this issue's (#310) reproduction notes") pointed at session-only
# reproduction scripts, not a checked-in, re-runnable regression test. The
# three tests below ARE that regression test -- the module docstring is
# updated to point here instead of at prose that has no durable artifact.


def test_embedded_nul_byte_in_gitdir_pointer_raises_typed_error_not_valueerror(
    tmp_path: Path,
) -> None:
    """Lane A P1 #1, reproduced end-to-end through the real public entry
    point. `os.open()` raises `ValueError('embedded null byte')` (NOT
    `OSError`) for a path component containing `\\x00`. A `.git` FILE
    (linked-worktree pointer) is exactly the kind of attacker-influenced
    path content this module reads and resolves component-by-component --
    before this fix, the `ValueError` escaped uncaught past every caller's
    `except TrustedObjectAuthorityError` handler, breaking this module's
    own stated typed-error contract."""
    repo, _c1, _c2, _c3 = _linear_history_fixture(tmp_path)
    dotgit = repo / ".git"
    shutil.rmtree(dotgit)
    dotgit.write_bytes(b"gitdir: some\x00where\n")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised a typed error, not an uncaught ValueError")
    # Any typed reason code is acceptable here -- what this test guards is
    # that SOME `TrustedObjectAuthorityError` was raised, never a raw
    # `ValueError` escaping uncaught (a bare `pytest.raises(TrustedObjectAuthorityError)`
    # around the whole block already proves that; this assertion just
    # documents which reason code the current implementation produces).
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_REPOSITORY_UNUSABLE_REASON_V2


def test_embedded_nul_byte_in_alternates_entry_raises_typed_error_not_valueerror(
    tmp_path: Path,
) -> None:
    """Same class of bug as above, at a different attacker-influenced
    content site: an `objects/info/alternates` entry resolved via
    `_open_dir_by_segments_no_follow_v2`."""
    repo, _c1, _c2, _c3 = _linear_history_fixture(tmp_path)
    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_bytes(b"/some\x00where\n")

    with pytest.raises(TrustedObjectAuthorityError):
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have raised a typed error, not an uncaught ValueError")


def test_close_failure_mid_segment_resolution_does_not_leak_or_double_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lane A P1 #2: in `_open_dir_by_segments_no_follow_v2`'s per-segment
    loop, if closing the SUPERSEDED fd (after the NEXT segment's fd has
    already been opened) itself raises, the old implementation left the
    newly-opened fd untracked (leaked) while attempting to close the
    already-failed old fd a second time (double-close -- a real defect in
    the exact bug class this module's design exists to eliminate).

    Unit-tests the private segment-resolution function directly (this test
    file already reaches into private internals elsewhere, e.g.
    `_BUILD_SENTINEL_V2`) with a genuinely multi-segment relative path, so
    the `os.close` monkeypatch can target "the very first close() call
    observed in this isolated call" unambiguously -- going through the
    full `open_trusted_object_authority_v2` flow makes an earlier,
    unrelated close() (e.g. reading a `.git` FILE's content) fire first,
    which would test the wrong thing.

    Asserts: (a) a typed `TrustedObjectAuthorityError` is raised (no
    double-close crash / `OSError: Bad file descriptor` escaping, no
    hang), and (b) `os.close` is never invoked twice on the same fd number
    within this call (the specific double-close the reviewed defect
    exhibited)."""
    import app.agent_review.trusted_object_authority_v2 as authority_module

    root = tmp_path / "segment_root"
    (root / "a" / "b" / "c").mkdir(parents=True)

    real_close = os.close
    close_calls: list[int] = []
    fail_once = {"done": False}

    def flaky_close(fd: int) -> None:
        close_calls.append(fd)
        if not fail_once["done"]:
            fail_once["done"] = True
            raise OSError("simulated close() failure")
        real_close(fd)

    base_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        monkeypatch.setattr(os, "close", flaky_close)
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            authority_module._open_dir_by_segments_no_follow_v2(  # noqa: SLF001
                base_fd=base_fd, path_str="a/b/c"
            )
    finally:
        monkeypatch.undo()
        real_close(base_fd)

    assert excinfo.value.reason_code == authority_module.TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2

    # No fd number was ever passed to close() more than once within this
    # call -- the specific double-close the reviewed defect exhibited.
    duplicate_close_attempts = [fd for fd in set(close_calls) if close_calls.count(fd) > 1]
    assert duplicate_close_attempts == [], (
        f"the same fd(s) were closed more than once: {duplicate_close_attempts}"
    )
    assert fail_once["done"] is True, "fixture assumption violated: the close() hook never fired"


def test_swapping_git_common_dir_at_the_earliest_possible_moment_still_refuses(
    tmp_path: Path,
) -> None:
    """The permanent, checked-in regression test for this module's core
    TOCTOU-immunity claim (module docstring, "temporal check-then-use
    swap") -- the reproduction this module's own docstring refers to.
    Deterministic, not a timing race: a monkeypatch hook fires on the
    FIRST `os.open` call this module makes against the live repository at
    all (the earliest possible moment, maximally generous to an attacker),
    swapping the victim's real `objects/` directory for a symlink to a
    completely unrelated, real attacker repository's own `objects/`
    directory, before that hook's own real `os.open` call even runs.
    Against the OLD (pathname re-resolution) design this reliably achieved
    full identity substitution; against the descriptor-anchored design
    this must still refuse."""
    victim = tmp_path / "victim"
    _init_repo(victim, branch="main")
    (victim / "a.py").write_text("V=1\n")
    _commit_all(victim, "c1")

    attacker = tmp_path / "attacker_unrelated_repo"
    _init_repo(attacker, branch="main")
    (attacker / "secret.py").write_text("ATTACKER_PAYLOAD = 1\n")
    _commit_all(attacker, "attacker commit")

    victim_objects_dir = (victim / ".git" / "objects").resolve()
    attacker_objects_dir = (attacker / ".git" / "objects").resolve()

    real_open = os.open
    swap_done = {"value": False}

    def hooked_open(path, flags, *args, **kwargs):
        if not swap_done["value"] and isinstance(path, str) and path == ".git":
            swap_done["value"] = True
            shutil.rmtree(victim_objects_dir)
            victim_objects_dir.symlink_to(attacker_objects_dir, target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    with unittest.mock.patch.object(os, "open", hooked_open):
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            with open_trusted_object_authority_v2(victim):
                pytest.fail("should have refused the swapped objects/ directory")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    assert swap_done["value"] is True, "fixture assumption violated: the swap hook never fired"


def test_racing_the_dotgit_classification_stat_still_refuses(tmp_path: Path) -> None:
    """The permanent, checked-in regression test for the ONE remaining
    classification-then-open pattern this module has: `.git` can
    legitimately be either a directory or a `gitdir:` pointer FILE, and
    `open(O_DIRECTORY|O_NOFOLLOW)` cannot itself distinguish "symlink" from
    "plain file" (both raise `ENOTDIR`) -- so a non-authoritative
    `os.stat(..., dir_fd=..., follow_symlinks=False)` classification picks
    which atomic, no-follow open to attempt. This test swaps `.git` from a
    real directory to a symlink IMMEDIATELY after that classification stat
    returns "directory" but BEFORE the subsequent atomic open runs --
    proving the classification is genuinely just a hint and the open
    remains the sole authority, regardless of what the classification
    guessed a moment earlier."""
    victim = tmp_path / "victim"
    _init_repo(victim, branch="main")
    (victim / "a.py").write_text("V=1\n")
    _commit_all(victim, "c1")

    attacker_target = tmp_path / "attacker_target_file"
    attacker_target.write_text("gitdir: /nonexistent/attacker/path\n")

    dotgit_dir = victim / ".git"
    real_stat = os.stat
    swap_done = {"value": False}

    def hooked_stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if not swap_done["value"] and path == ".git" and kwargs.get("dir_fd") is not None:
            swap_done["value"] = True
            shutil.rmtree(dotgit_dir)
            dotgit_dir.symlink_to(attacker_target)
        return result

    with unittest.mock.patch.object(os, "stat", hooked_stat):
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            with open_trusted_object_authority_v2(victim):
                pytest.fail("should have refused the swapped .git")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    assert swap_done["value"] is True, "fixture assumption violated: the swap hook never fired"


# -- #312 (#200-G1C2-F1): bounded acquisition against hostile-planted special files ---------
#
# PROPERTY UNDER TEST (availability, not a trust-boundary break): acquisition must never
# block indefinitely on an attacker-planted special file. Every untrusted, attacker-named
# regular-file open in the module goes through ONE choke point,
# `_open_regular_file_no_follow_v2` (see its own docstring), which opens with
# `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`, classifies via `os.fstat` on THE SAME OPENED FD,
# requires `stat.S_ISREG`, and only then clears `O_NONBLOCK` and reads.
#
# The call sites it covers, named semantically rather than by line number (line numbers
# drift; these names are stable and each maps to exactly one call site):
#   metadata probes  -- `.git`-as-file linked-worktree probe, `commondir` probe,
#                       `packed-refs` probe, `HEAD` bare-repository-root probe,
#                       `HEAD` alternate-objects-sibling probe, `HEAD` final-copy probe,
#                       `objects/info/alternates` probe
#   bulk-data sites  -- loose-object, pack-file and loose-ref listed-file sites
# Both former functions are thin wrappers over that single primitive. Unifying them is
# load-bearing, not cosmetic: two separately-maintained copies of the same guard is the
# "four fixed, two stragglers" shape that refuted the `#200-G1C` predecessor, where a fix
# landed in one copy and not the other.
#
# WHAT THE FALSIFIERS BELOW ESTABLISH. Each load-bearing guard has at least one
# non-vacuous discriminating witness -- dropping `O_NONBLOCK`, disabling the `S_ISREG`
# refusal, and replacing the same-fd `os.fstat(fd)` with a fresh pathname-based
# `os.stat(name, dir_fd=...)` each turn at least one test RED, the last of these via the
# dedicated same-fd witness specifically. That per-guard discrimination is the property.
# Exact witness totals are an observation of a particular mutation run, not a semantic
# invariant of this corpus, and are deliberately not asserted here as though they were.
#
# One coverage limit, stated rather than left implicit: the `.git`-as-file linked-worktree
# probe has no special-file witness that reaches the choke point, because a special file at
# that path is intercepted earlier by the pre-existing classifying `os.stat` and refused on
# a different path (`test_fifo_planted_as_dotgit_itself_is_refused_not_hung` exercises that
# earlier path, not this one). The choke point does cover that site -- its regular-file
# positive controls reach it -- but this corpus does not independently witness it there.
#
# CAEM predecessor search (mandatory per this project's standing rule before any new
# mechanism): `mglpsw/caem`'s `tooling/launch_n5_replay_native.c` (`open_regular`,
# `open_directory`) and ADR 0012 ("any symlink, special file, replacement, or metadata/content
# race fails closed") already establish "open -> fstat the SAME fd -> require S_ISREG/S_ISDIR"
# as a design reference for refusing a special file via an fd-anchored, TOCTOU-safe gate --
# cited here as design reference only (this repo's CAEM pin has `authority_effect: none`, and
# ADR 0012 lives past this repo's pin, `maturity: candidate, published: false`; no authority is
# claimed). That predecessor's own C/Python implementations (`open_regular`/`open_directory`,
# `replay_n5_bundle.py`, `launch_n5_replay.py`, `verify_n5_launcher_attestation.py`) do NOT use
# `O_NONBLOCK` anywhere -- a repo-wide search for `O_NONBLOCK` across `mglpsw/caem` returns zero
# hits. That predecessor closes "which type is this fd" (the TOCTOU-safe classification half of
# this fix); it does NOT close "does opening this fd hang" (the availability half) --
# `NO_RELEVANT_CAEM_PREDECESSOR_FOUND` for the non-blocking-acquisition-against-a-hostile-FIFO
# property specifically. This module's fix composes both: `O_NONBLOCK` at open (the part with no
# CAEM predecessor) plus fstat-same-fd-then-require-S_ISREG (the part ADR 0012 already
# establishes as a design reference).
#
# Secondary finding from #312 (`TimeoutError` subclasses `OSError`, so a caller-side signal
# watchdog's exception was swallowed and remapped to a generic `ACQUISITION_FAILED`): this fix
# does not add a distinct timeout reason code. Reasoning, stated explicitly rather than silently
# dropping the finding: `O_NONBLOCK` at `open()` means a FIFO with no writer (or any other
# special file whose open would otherwise block) returns immediately -- there is no longer any
# blocking syscall inside this module's probe path for an external watchdog to ever need to
# interrupt in the first place. The `_open_and_expect_refusal_within_v2` helper below asserts
# this positively (elapsed time near-instant, not merely "eventually raised") rather than taking
# it on faith.


def _bounded_by_signal_alarm_v2(seconds: int):
    """Test-safety-net timeout only -- see this section's own docstring. The fix under test must
    never need this to fire to pass; it exists so a regression turns into a fast, clear failure
    instead of a CI run stuck forever. `TimeoutError` (the same class #312 names as swallowed by
    this module's own `except OSError` handling) is raised from the signal handler; PEP 475 means
    the interrupted syscall does not silently retry once the handler itself raises."""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        def _on_alarm(signum, frame):
            raise TimeoutError(
                f"test exceeded its {seconds}s safety-net bound -- likely an unbounded "
                "blocking open regression (#312)"
            )

        previous = signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(seconds)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    return _cm()


def _open_and_expect_refusal_within_v2(
    repo: Path,
    *,
    bound_seconds: float = 2.0,
    authorized_storage_roots: Sequence[Path | str] | None = None,
) -> TrustedObjectAuthorityError:
    """Opens `repo` through the real public entry point and asserts it raises a typed
    `TrustedObjectAuthorityError` FAST -- not merely "eventually, rescued by the safety-net
    alarm". A safety-net alarm roughly 4x the assertion bound backstops the test itself against
    actually hanging if the fix regresses; the timing assertion is what proves the fix, not the
    alarm."""
    start = time.monotonic()
    with _bounded_by_signal_alarm_v2(int(bound_seconds) + 6):
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            with open_trusted_object_authority_v2(
                repo, authorized_storage_roots=authorized_storage_roots
            ):
                pytest.fail("should have refused, not opened")
    elapsed = time.monotonic() - start
    assert elapsed < bound_seconds, (
        f"acquisition took {elapsed:.2f}s -- a bounded, O_NONBLOCK-anchored open must refuse a "
        "special file near-instantly, never rely on an external watchdog to rescue it (#312)"
    )
    return excinfo.value


# -- site `commondir probe` ------------------------------------------------------------------


def test_fifo_at_commondir_probe_is_refused_not_hung(tmp_path: Path) -> None:
    """`commondir` is an OPTIONAL probe run unconditionally against `git_dir_fd`, even for a
    repository that is not a linked worktree at all (an ordinary repo simply doesn't have this
    file, i.e. the probe already returns `None` here in the non-hostile case)."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    os.mkfifo(repo / ".git" / "commondir")

    value = _open_and_expect_refusal_within_v2(repo)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- site `packed-refs probe` ----------------------------------------------------------------


def test_fifo_at_packed_refs_probe_is_refused_not_hung(tmp_path: Path) -> None:
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    os.mkfifo(repo / ".git" / "packed-refs")

    value = _open_and_expect_refusal_within_v2(repo)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- site `HEAD bare-repository-root probe` -------------------------------------------


def test_fifo_at_bare_repository_root_head_probe_is_refused_not_hung(tmp_path: Path) -> None:
    """Reached only when `repo_root` has no `.git` at all -- `repo_root` is itself the bare git
    directory, and `HEAD` is probed directly against it before `objects` is even checked."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "clone", "--quiet", "--bare", str(repo), str(bare)], check=True, capture_output=True)
    (bare / "HEAD").unlink()
    os.mkfifo(bare / "HEAD")

    value = _open_and_expect_refusal_within_v2(bare)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- site `HEAD alternate-objects-sibling probe` ---------------------------------------


def test_fifo_head_sibling_at_alternate_objects_probe_is_refused_not_hung(tmp_path: Path) -> None:
    """Mirrors `test_symlinked_head_sibling_does_not_fool_the_alternate_containment_check` but
    with a FIFO instead of a symlink. `_looks_like_git_objects_directory_fd_v2` swallows any
    `TrustedObjectAuthorityError` its own `HEAD`-sibling probe raises and reports "not a real
    objects directory" (`ALTERNATE_REJECTED`) -- exactly as it already does for a symlinked
    sibling. A FIFO here must be refused through that SAME typed, non-hanging path, not left to
    block forever underneath it."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    ordinary_dir = tmp_path / "not_a_repository_fifo"
    ordinary_dir.mkdir()
    (ordinary_dir / "objects").mkdir()
    os.mkfifo(ordinary_dir / "HEAD")

    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_text(str(ordinary_dir / "objects") + "\n")

    value = _open_and_expect_refusal_within_v2(repo, authorized_storage_roots=[repo, ordinary_dir])
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_ALTERNATE_REJECTED_REASON_V2
    _ = c3


# -- site `HEAD final-copy probe` in `_copy_refs_fd_v2` ----------------------------------


def test_fifo_at_head_final_copy_probe_is_refused_not_hung(tmp_path: Path) -> None:
    """The final `HEAD` read in `_copy_refs_fd_v2`, from `git_dir_fd` (identical to
    `common_dir_fd` for this ordinary, non-worktree repository) -- reached only after objects,
    `refs/heads`, `refs/tags`, and `packed-refs` have already copied cleanly, isolating this
    exact call site from the other five."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    head_path = repo / ".git" / "HEAD"
    head_path.unlink()
    os.mkfifo(head_path)

    value = _open_and_expect_refusal_within_v2(repo)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- site `objects/info/alternates probe` ------------------------------------------------------


def test_fifo_at_alternates_file_probe_is_refused_not_hung(tmp_path: Path) -> None:
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    os.mkfifo(info_dir / "alternates")

    value = _open_and_expect_refusal_within_v2(repo)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- other special-file shapes -------------------------------------------------------------------


def test_unix_domain_socket_at_commondir_is_refused_not_hung(tmp_path: Path) -> None:
    """Socket special file, where representable on this platform (a real `AF_UNIX` socket bound
    to a filesystem path) -- a different non-regular inode shape than a FIFO, planted at the same
    probe site. `open(2)` on an `AF_UNIX` socket special file fails at the `open()` syscall itself
    (`ENXIO`, confirmed empirically on this platform) rather than succeeding and then failing the
    `S_ISREG` fstat gate -- the generic `except OSError` branch in
    `_open_regular_file_no_follow_v2` (the shared choke point, reached here through the
    `_try_open_file_no_follow_v2` probe wrapper) refuses it there as `ACQUISITION_FAILED`, still
    typed, still non-blocking, without ever reaching the `fstat`/`S_ISREG` step."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    socket_path = repo / ".git" / "commondir"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(socket_path))
        value = _open_and_expect_refusal_within_v2(repo)
        assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2
    finally:
        sock.close()
    _ = c3


def test_char_device_special_file_at_commondir_is_refused_not_hung(tmp_path: Path) -> None:
    """Device special file, constructed only if this sandbox has the privilege to `mknod` one
    (typically requires `CAP_MKNOD`/root) -- skipped with a clear reason otherwise, per #312's
    falsifier-corpus requirement. Mirrors `/dev/null`'s own `(major, minor)` -- a device that
    never blocks on open/read/write by itself, chosen so this test cannot hang even if the fix
    under test were somehow absent."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    device_path = repo / ".git" / "commondir"
    try:
        os.mknod(str(device_path), mode=0o600 | stat_module.S_IFCHR, device=os.makedev(1, 3))
    except OSError as exc:
        pytest.skip(f"cannot mknod a char-special file in this sandbox: {exc}")

    value = _open_and_expect_refusal_within_v2(repo)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- regression: sites already correctly gated before this fix must remain unaffected -----------


def test_fifo_planted_as_dotgit_itself_is_refused_not_hung(tmp_path: Path) -> None:
    """Regression check for the site already gated BEFORE this fix (`.git`-as-file, the pre-existing classifying `os.stat`, NOT the choke point): a
    `.git` FIFO is refused via the pre-existing classifying `os.stat` in
    `_resolve_git_directories_fd_v2` -- neither `S_ISDIR` nor `S_ISREG` matches a FIFO, so control
    never even reaches `_try_open_file_no_follow_v2` for `.git` itself. `os.stat` never blocks
    regardless of the target's type, so this was already non-hanging on `master` before this fix
    -- same as it already refuses a `.git` symlink. Included here to confirm this fix changes
    nothing about that pre-existing behaviour."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    dotgit = repo / ".git"
    shutil.rmtree(dotgit)
    os.mkfifo(dotgit)

    value = _open_and_expect_refusal_within_v2(repo)
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2
    _ = c3


# -- positive controls: a regular file at each site must still work exactly as before -----------


def test_bare_repository_head_and_objects_probe_still_works(tmp_path: Path) -> None:
    """Positive control for the bare-repository-root probe (site `HEAD bare-repository-root probe`) -- not previously
    exercised anywhere in this corpus. Regular-file positive controls for the other five sites
    already exist elsewhere in this file: `commondir` via
    `test_linked_worktree_resolves_the_shared_object_store_not_the_private_worktree_dir`,
    `packed-refs` via `test_packed_refs_with_ordinary_content_still_round_trips`, the
    alternate-objects `HEAD` sibling (site `HEAD alternate-objects-sibling probe`) via
    `test_legitimate_alternate_still_works_after_containment_check`, and the final `HEAD` read
    (site `HEAD final-copy probe`) via every ordinary end-to-end test in this file, including
    `test_ordinary_authorization_and_materialisation_still_work_end_to_end`."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "clone", "--quiet", "--bare", str(repo), str(bare)], check=True, capture_output=True)

    result = authorize_commit_for_execution_v2(repo_root=bare, commit_sha=c1, trusted_ref_sha=c3)
    assert result.authorized is True


# -- bulk-data listed-file sites (formerly `_open_listed_file_no_follow_v2`) ---------------------
#
# These three sites are reached only via a `scandir`-derived `entry.is_file(follow_symlinks=
# False)` classification hint immediately followed by the open -- a STATIC FIFO placed at any of
# these paths is filtered out by that classification before the open is ever attempted (a FIFO
# is not a regular file, so `is_file()` is already `False`), so the falsifier here must be a
# genuine RACE: classify as regular, THEN swap to a FIFO, THEN open -- exactly the "listing-to-
# open replacement" shape the module's own docstring already claims is closed. Each test hooks
# the shared module-level entry point at the exact moment between classification and open (the
# same technique already established in this file by
# `test_racing_the_dotgit_classification_stat_still_refuses`), performs the swap for real, then
# delegates to the genuine implementation -- so what runs afterward is the real production code
# path, not a simulated one.


def test_racing_loose_object_listing_to_open_with_a_fifo_still_refuses(tmp_path: Path) -> None:
    """Loose-object listed-file site -- a loose object file, swapped to a FIFO after `scandir`'s
    `is_file(follow_symlinks=False)` classification but before
    `_open_regular_file_no_follow_v2` (via the `_open_listed_file_no_follow_v2` entry point)
    opens it."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)

    loose_object = None
    objects_dir = repo / ".git" / "objects"
    for fanout in sorted(objects_dir.iterdir()):
        if fanout.is_dir() and len(fanout.name) == 2:
            for candidate in sorted(fanout.iterdir()):
                loose_object = candidate
                break
        if loose_object is not None:
            break
    assert loose_object is not None, "fixture did not produce a loose object -- test is not RED-valid"

    import app.agent_review.trusted_object_authority_v2 as authority_module

    real_open_listed = authority_module._open_listed_file_no_follow_v2  # noqa: SLF001
    swap_done = {"value": False}

    def hooked_open_listed(dir_fd: int, name: str) -> int:
        if not swap_done["value"] and name == loose_object.name:
            swap_done["value"] = True
            loose_object.unlink()
            os.mkfifo(loose_object)
        return real_open_listed(dir_fd, name)

    with unittest.mock.patch.object(authority_module, "_open_listed_file_no_follow_v2", hooked_open_listed):
        value = _open_and_expect_refusal_within_v2(repo)
    assert swap_done["value"] is True, "fixture assumption violated: the swap hook never fired"
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


def test_racing_pack_file_listing_to_open_with_a_fifo_still_refuses(tmp_path: Path) -> None:
    """Pack-file listed-file site -- a pack file, swapped to a FIFO after classification but before
    open, in a real `git repack`-produced pack directory (same fixture shape as
    `test_legitimate_repacked_history_still_works`)."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    subprocess.run(["git", "repack", "-a", "-d", "--quiet"], cwd=repo, check=True, capture_output=True)
    pack_files = sorted((repo / ".git" / "objects" / "pack").glob("*.pack"))
    assert pack_files, "fixture did not actually produce a pack -- test is not RED-valid"
    target = pack_files[0]

    import app.agent_review.trusted_object_authority_v2 as authority_module

    real_open_listed = authority_module._open_listed_file_no_follow_v2  # noqa: SLF001
    swap_done = {"value": False}

    def hooked_open_listed(dir_fd: int, name: str) -> int:
        if not swap_done["value"] and name == target.name:
            swap_done["value"] = True
            target.unlink()
            os.mkfifo(target)
        return real_open_listed(dir_fd, name)

    with unittest.mock.patch.object(authority_module, "_open_listed_file_no_follow_v2", hooked_open_listed):
        value = _open_and_expect_refusal_within_v2(repo)
    assert swap_done["value"] is True, "fixture assumption violated: the swap hook never fired"
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


def test_racing_ref_file_listing_to_open_with_a_fifo_still_refuses(tmp_path: Path) -> None:
    """Loose-ref listed-file site -- a loose ref file (`refs/heads/main`), swapped to a FIFO after
    classification but before open, via `_walk_regular_files_fd_v2`."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    ref_file = repo / ".git" / "refs" / "heads" / "main"
    assert ref_file.is_file(), "fixture did not produce a loose ref file -- test is not RED-valid"

    import app.agent_review.trusted_object_authority_v2 as authority_module

    real_open_listed = authority_module._open_listed_file_no_follow_v2  # noqa: SLF001
    swap_done = {"value": False}

    def hooked_open_listed(dir_fd: int, name: str) -> int:
        if not swap_done["value"] and name == ref_file.name:
            swap_done["value"] = True
            ref_file.unlink()
            os.mkfifo(ref_file)
        return real_open_listed(dir_fd, name)

    with unittest.mock.patch.object(authority_module, "_open_listed_file_no_follow_v2", hooked_open_listed):
        value = _open_and_expect_refusal_within_v2(repo)
    assert swap_done["value"] is True, "fixture assumption violated: the swap hook never fired"
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


def test_racing_listed_file_disappearing_entirely_still_refuses_not_returns_none(tmp_path: Path) -> None:
    """Regression check on the vanished-listed-file behaviour the unification preserves: a
    file observed via `scandir` that has vanished entirely (not swapped to a FIFO, just deleted)
    by the time the shared primitive opens it must still be `ACQUISITION_FAILED`, never silently
    treated as `None`/"was never there".

    Scope of what this witness actually proves, stated narrowly on purpose: it pins the
    OBSERVABLE outcome (a typed `ACQUISITION_FAILED`), not the internal mechanism that
    produces it. It does NOT independently discriminate `missing_is_legitimate=False` from
    `missing_is_legitimate=True` at this call shape, because `_open_listed_file_no_follow_v2`
    carries its own `if fd is None: raise ACQUISITION_FAILED` guard that emits the identical
    reason code -- flipping the parameter alone leaves this test green. The two are mutually
    redundant by design, which is why the guard is worth keeping: with the parameter flipped
    it is what converts an otherwise UNTYPED `TypeError` (from `os.close(None)`) into a typed
    refusal. Do not read this test as a mutation witness for the parameter itself."""
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    ref_file = repo / ".git" / "refs" / "heads" / "main"
    assert ref_file.is_file()

    import app.agent_review.trusted_object_authority_v2 as authority_module

    real_open_listed = authority_module._open_listed_file_no_follow_v2  # noqa: SLF001
    swap_done = {"value": False}

    def hooked_open_listed(dir_fd: int, name: str) -> int:
        if not swap_done["value"] and name == ref_file.name:
            swap_done["value"] = True
            ref_file.unlink()
        return real_open_listed(dir_fd, name)

    with unittest.mock.patch.object(authority_module, "_open_listed_file_no_follow_v2", hooked_open_listed):
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            with open_trusted_object_authority_v2(repo):
                pytest.fail("should have refused the vanished ref file")
    assert swap_done["value"] is True, "fixture assumption violated: the swap hook never fired"
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2
    _ = c3


def test_type_classification_follows_the_open_fd_not_the_pathname(tmp_path: Path) -> None:
    """Pins the same-fd classification invariant itself, which no other witness in this
    corpus discriminates.

    `_open_regular_file_no_follow_v2` classifies with `os.fstat(fd)` -- the fd it just
    opened -- and never with a fresh pathname-based `stat`. That is the whole TOCTOU
    argument: a pathname can be re-pointed between the open and the classification, an
    open fd cannot. Every other test here plants a special file and leaves it there, so
    the path and the fd always agree and a pathname-based `stat` would answer identically.
    Replacing `os.fstat(fd)` with `os.stat(name, dir_fd=dir_fd, follow_symlinks=False)`
    therefore leaves the rest of the corpus fully green -- the invariant was claimed in
    prose and enforced in code, but never witnessed.

    This test makes the path and the fd deliberately DISAGREE. The listed file is swapped
    to a FIFO after `scandir` classified it (the listing-to-open replacement race), the choke point opens that
    FIFO under `O_NONBLOCK` -- and then, before classification runs, the pathname is
    re-pointed at an ordinary regular file. The fd still refers to the FIFO. Classifying
    the FD refuses; classifying the PATHNAME would admit a special file as regular.
    """
    repo, _c1, _c2, c3 = _linear_history_fixture(tmp_path)
    ref_file = repo / ".git" / "refs" / "heads" / "main"
    assert ref_file.is_file(), "fixture did not produce the ref file -- test is not RED-valid"

    import app.agent_review.trusted_object_authority_v2 as authority_module

    real_os_open = os.open
    state = {"swapped_to_fifo": False, "repointed_to_regular": False}

    def hooked_os_open(path, flags, mode=0o777, *, dir_fd=None):  # type: ignore[no-untyped-def]
        fd = real_os_open(path, flags, mode, dir_fd=dir_fd)
        # Only for the one attacker-named target, and only once: re-point the PATHNAME at
        # an ordinary regular file while the returned fd still refers to the FIFO.
        if state["swapped_to_fifo"] and not state["repointed_to_regular"] and path == ref_file.name:
            state["repointed_to_regular"] = True
            ref_file.unlink()
            ref_file.write_text("an ordinary regular file, planted after the open\n")
        return fd

    real_open_listed = authority_module._open_listed_file_no_follow_v2  # noqa: SLF001

    def hooked_open_listed(dir_fd: int, name: str) -> int:
        if not state["swapped_to_fifo"] and name == ref_file.name:
            state["swapped_to_fifo"] = True
            ref_file.unlink()
            os.mkfifo(ref_file)
        return real_open_listed(dir_fd, name)

    with unittest.mock.patch.object(authority_module, "_open_listed_file_no_follow_v2", hooked_open_listed):
        with unittest.mock.patch.object(os, "open", hooked_os_open):
            value = _open_and_expect_refusal_within_v2(repo)

    assert state["swapped_to_fifo"] is True, "fixture assumption violated: the FIFO swap never fired"
    assert state["repointed_to_regular"] is True, (
        "fixture assumption violated: the pathname was never re-pointed after the open -- "
        "this test would pass vacuously, exactly like the corpus it exists to strengthen"
    )
    assert ref_file.is_file() and not ref_file.is_fifo(), (
        "fixture assumption violated: the pathname does not resolve to a regular file at "
        "classification time, so a pathname-based stat would not have been fooled"
    )
    assert value.reason_code == TRUSTED_OBJECT_AUTHORITY_SPECIAL_FILE_REJECTED_REASON_V2
    _ = c3


# -- `#331-A` top-level retained-descriptor ingress -----------------------------
#
# Some of these were RED at `4e334ab4` and some pin behaviour that already
# held; the per-test split is recorded in the PR history, not here. Each test
# names its own target literally -- none is generated from a production
# constant whose deletion would also delete the test.


def _repo_behind_symlinked_ancestor_v2(tmp_path: Path) -> tuple[Path, str]:
    """`alias/intermediate -> real/`, with the repository at `real/repo`.

    The locator handed to the authority is `alias/intermediate/repo`: the
    symlink is an ANCESTOR component, never the final one. `O_NOFOLLOW` on a
    single whole-pathname `open()` does not constrain that component -- which
    is exactly what `#331-A` closes.
    """
    real = tmp_path / "real"
    real.mkdir()
    repo = real / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    commit = _commit_all(repo, "c1")
    (tmp_path / "alias").mkdir()
    os.symlink(real, tmp_path / "alias" / "intermediate")
    return tmp_path / "alias" / "intermediate" / "repo", commit


def test_symlinked_ancestor_component_of_repo_root_is_refused(tmp_path: Path) -> None:
    """THE focal `#331-A` witness. Kills a mutation restoring the one-shot
    multi-segment `os.open(repo_root, O_DIRECTORY | O_NOFOLLOW)`, and a
    mutation dropping `O_NOFOLLOW` from an intermediate segment."""

    locator, _ = _repo_behind_symlinked_ancestor_v2(tmp_path)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(locator):
            pass

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2


def test_symlinked_final_component_of_repo_root_is_still_refused(tmp_path: Path) -> None:
    """Pins the guarantee that already held: `O_NOFOLLOW` binds the final
    component. Present so the ancestor fix cannot be mistaken for the whole
    property, and so a regression here cannot hide behind the new test."""

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    _commit_all(repo, "c1")
    link = tmp_path / "leaf_link"
    os.symlink(repo, link)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(link):
            pass

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2


def test_non_directory_intermediate_component_of_repo_root_is_refused(tmp_path: Path) -> None:
    """A regular file where a directory component must be. The per-component
    walk refuses at that component instead of letting the kernel produce an
    `ENOTDIR` for the whole pathname."""

    (tmp_path / "notdir").write_text("x")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(tmp_path / "notdir" / "repo"):
            pass

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_SYMLINK_REJECTED_REASON_V2


def test_relative_repo_root_is_refused_with_its_own_reason_code(tmp_path: Path) -> None:
    """`#331-A` froze the locator contract as absolute-only.

    A relative locator can only be anchored to the process-wide cwd, which
    would be a new, undeclared authority. It gets its OWN reason code because
    the fix ("pass an absolute path") differs from every on-disk diagnosis.
    """

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    _commit_all(repo, "c1")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(Path("repo")):
            pass

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_RELATIVE_REPO_ROOT_REASON_V2


def test_authorize_commit_for_execution_v2_does_not_pre_resolve_repo_root(tmp_path: Path) -> None:
    """Kills a mutation restoring `repo_root = Path(repo_root).resolve()` in
    `authorize_commit_for_execution_v2`.

    With the `resolve()` restored, the symlinked ancestor is dereferenced in
    userspace before the authority ever sees the locator, the authority is
    handed an already-clean path, and acquisition SUCCEEDS -- so this
    assertion is what makes the caller-side removal load-bearing rather than
    cosmetic.
    """

    locator, commit = _repo_behind_symlinked_ancestor_v2(tmp_path)

    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        authorize_commit_for_execution_v2(
            repo_root=locator, commit_sha=commit, trusted_ref_sha=commit
        )

    assert excinfo.value.reason_code == IDENTITY_TREE_UNREADABLE_REASON_V2


def test_verify_executed_source_identity_v2_does_not_pre_resolve_repo_root(tmp_path: Path) -> None:
    """The same mutation, killed independently at the second caller.

    `subject_root` deliberately still uses `Path(...).resolve()`; that is a
    different surface with its own owner (#304/#333) and is NOT what this
    test constrains.
    """

    locator, commit = _repo_behind_symlinked_ancestor_v2(tmp_path)
    subject = tmp_path / "subject"
    subject.mkdir()

    with pytest.raises(ExecutedSourceIdentityError) as excinfo:
        verify_executed_source_identity_v2(
            repo_root=locator, commit_sha=commit, subject_root=subject
        )

    assert excinfo.value.reason_code == IDENTITY_TREE_UNREADABLE_REASON_V2


def test_repo_root_pathname_is_never_reopened_after_the_first_authoritative_open(
    tmp_path: Path,
) -> None:
    """Kills a mutation that reopens the `repo_root` PATHNAME after the first
    authoritative open has already established the descriptor.

    The witness renames `repo_root` immediately after that open returns. A
    retained descriptor still names the same inode, so acquisition must
    succeed; any later pathname reopen would look up a name that no longer
    exists and fail. This is the difference between "the descriptor is the
    authority" and "the descriptor is a cache of a path we can re-derive".
    """

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    commit = _commit_all(repo, "c1")

    real_open = trusted_object_authority_module_v2._open_repo_root_fd_v2
    renamed = tmp_path / "repo_renamed_after_open"

    def _open_then_replace_the_pathname(repo_root: Path) -> int:
        fd = real_open(repo_root)
        os.rename(repo, renamed)
        return fd

    with unittest.mock.patch.object(
        trusted_object_authority_module_v2,
        "_open_repo_root_fd_v2",
        _open_then_replace_the_pathname,
    ):
        with open_trusted_object_authority_v2(repo) as authority:
            assert resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=commit) == commit

    assert not repo.exists()
    assert renamed.is_dir()


def test_multi_component_ordinary_repo_root_still_acquires(tmp_path: Path) -> None:
    """Positive control: a perfectly ordinary repository several plain
    directory components deep must keep working.

    The per-component walk is a safety mechanism, and ordinary multi-component
    paths are supported up to the walker's configured hard segment budget
    (`_DEFAULT_MAX_PATH_SEGMENTS_V2`). `#331-A` routes the caller locator
    through that shared walker, so that budget now applies to `repo_root` too
    -- a locator exceeding it is refused as `BUDGET_EXCEEDED` rather than
    acquired. This test pins the ordinary case, well inside the budget; it is
    deliberately not a claim that depth is unbounded."""

    deep = tmp_path / "p" / "q" / "r" / "repo"
    _init_repo(deep)
    (deep / "a.py").write_text("V = 1\n")
    commit = _commit_all(deep, "c1")

    with open_trusted_object_authority_v2(deep) as authority:
        assert resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=commit) == commit


class _StrSubclassLocatorV2(str):
    """A `str` SUBCLASS whose `__str__` returns a DIFFERENT path.

    This is the one object that genuinely splits the two consumers of the
    captured locator: `PurePosixPath(...)` calls `str(obj)` and sees
    `decoy`, while `os.open(obj)` reads the raw buffer and sees the real
    bytes. "Validated value != used value" in its purest form.

    `decoy` MUST be a real, acquirable repository. Pointed at a nonexistent
    path the walk fails with `REPOSITORY_UNUSABLE` under both the strict and
    the weakened gate, so the test would kill nothing.
    """

    decoy = ""

    def __str__(self) -> str:  # noqa: D105 - the whole point of the fixture
        return self.decoy


def test_str_subclass_repo_root_locator_is_refused_by_the_exact_type_gate(tmp_path: Path) -> None:
    """Reject a `repo_root` whose type is a `str` subclass.

    Kills the weakening of `_open_repo_root_fd_v2`'s gate from
    `type(...) is str` to `isinstance(...)`: a subclass overriding `__str__`
    splits `PurePosixPath` (which follows it) from `os.open` (which reads the
    raw buffer), so the mutant acquires the decoy repository. No other test in
    this file detects that change.
    """

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    _commit_all(repo, "c1")

    # The decoy is a REAL, acquirable repository: under the weakened gate the
    # authority builds its CAS from THIS one while every other `os.*` observer
    # resolving the same object still sees `repo`.
    victim = tmp_path / "victim"
    _init_repo(victim)
    (victim / "secret.py").write_text("SECRET = 'victim'\n")
    victim_commit = _commit_all(victim, "victim")

    locator = _StrSubclassLocatorV2(str(repo))
    locator.decoy = str(victim)

    # The exploit preconditions, asserted rather than assumed.
    assert isinstance(locator, str) is True, "isinstance is fooled -- this is the trap"
    assert type(locator) is not str, "but the real type is not str -- this is the gate"
    assert os.fspath(locator) is locator, "os.fspath returns a str subclass unchanged"
    assert str(locator) == str(victim), "str() yields the decoy"
    if sys.version_info < (3, 14):
        assert PurePosixPath(locator).name == victim.name, "pathlib follows __str__ to the victim"
    else:
        assert PurePosixPath(locator).name == repo.name, "Python 3.14+ PurePosixPath parses str subclass directly"
    with open_trusted_object_authority_v2(victim) as victim_authority:
        assert resolve_commit_v2(repo_root=victim_authority.trusted_repo_root, ref=victim_commit)

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(locator):
            pass

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_REPOSITORY_UNUSABLE_REASON_V2

    # ... and the same locator IS accepted once it is a genuine built-in
    # `str`, so the refusal is attributable to the type gate and not to some
    # unrelated property of the fixture path.
    with open_trusted_object_authority_v2(Path(str(repo))):
        pass


def _open_fd_count_v2() -> int:
    return len(os.listdir("/proc/self/fd"))


def test_repo_root_ingress_conserves_descriptors_across_refusals_and_successes(
    tmp_path: Path,
) -> None:
    """`#331-A` made descriptor ownership load-bearing: the ingress opens the
    `repo_root` descriptor, `_resolve_git_directories_fd_v2` BORROWS it, and
    only `open_trusted_object_authority_v2`'s own `finally` closes it. Nothing
    in this file previously counted descriptors, so that contract had no
    witness at all -- it was prose.

    Shapes here deliberately avoid the bare-repository `HEAD`/`objects` probe,
    whose descriptor leak is #323: a real, pre-existing, separately-owned
    defect this slice does not fix. Including it would make this assertion
    fail for a reason that is not this contract.
    """

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    _commit_all(repo, "c1")
    sym_root = tmp_path / "sym"
    sym_root.mkdir()
    ancestor_symlinked, _ = _repo_behind_symlinked_ancestor_v2(sym_root)
    (tmp_path / "notdir").write_text("x")

    def _acquire(locator: object) -> None:
        try:
            with open_trusted_object_authority_v2(locator):
                pass
        except TrustedObjectAuthorityError:
            pass

    locators = (
        repo,                                   # success
        ancestor_symlinked,                     # refused: symlinked ancestor
        tmp_path / "notdir" / "repo",           # refused: non-directory component
        Path("relative-locator"),               # refused: relative
        tmp_path / "does-not-exist",            # refused: missing
    )
    for locator in locators:                    # warm up caches/imports first
        _acquire(locator)

    before = _open_fd_count_v2()
    for _ in range(20):
        for locator in locators:
            _acquire(locator)
    after = _open_fd_count_v2()

    assert after == before, f"descriptor leak: {before} -> {after} over 100 acquisitions"


def test_repo_root_descriptor_is_not_stranded_if_the_borrower_never_runs(tmp_path: Path) -> None:
    """The `repo_root` descriptor is not stranded when the borrower never runs.

    Kills a revert of the BORROW contract to transfer-on-call: an async
    exception can fire at the borrower's frame-entry checkpoint, before any
    `try` inside it executes, so under transfer nothing owns the descriptor at
    that instant. Simulated deterministically by making the borrower raise on
    entry, which produces the same observable.
    """

    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    _commit_all(repo, "c1")

    def _raise_before_borrowing(*, repo_root_fd: int, **_extra: object) -> _GitDirectoriesV2:
        raise KeyboardInterrupt("async exception at the borrower's frame-entry checkpoint")

    with unittest.mock.patch.object(
        trusted_object_authority_module_v2,
        "_resolve_git_directories_fd_v2",
        _raise_before_borrowing,
    ):
        for _ in range(3):  # warm up
            with pytest.raises(KeyboardInterrupt):
                with open_trusted_object_authority_v2(repo):
                    pass

        before = _open_fd_count_v2()
        for _ in range(20):
            with pytest.raises(KeyboardInterrupt):
                with open_trusted_object_authority_v2(repo):
                    pass
        after = _open_fd_count_v2()

    assert after == before, f"repo_root descriptor stranded: {before} -> {after} over 20 aborts"


def test_dotdot_component_in_repo_root_is_refused(tmp_path: Path) -> None:
    """Reject a `..` component in the caller-supplied locator, with its own
    reason code.

    Alone among components, `..`'s target is not named by the locator text:
    the walk re-evaluates it at open time against the retained descriptor's
    CURRENT parent link, so a concurrent renamer lands it somewhere the
    locator never named. Refusing is fail-closed; collapsing `..` lexically
    would be wrong, because whether `/a/b/../c` means `/a/c` depends on
    whether `b` is a symlink, which this code has not opened yet.
    """

    repo = tmp_path / "A" / "repo"
    _init_repo(repo)
    (repo / "a.py").write_text("V = 1\n")
    commit = _commit_all(repo, "c1")
    (tmp_path / "A" / "sibling").mkdir()

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(tmp_path / "A" / "sibling" / ".." / "repo"):
            pass

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_REPO_ROOT_NOT_NORMALISED_REASON_V2

    # The same repository, named without `..`, is still acquired -- so the
    # refusal is attributable to the component and not to the fixture.
    with open_trusted_object_authority_v2(repo) as authority:
        assert resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=commit) == commit


# -- #331-B / #331-C: authorized storage roots and standalone object databases --


def test_unauthorized_external_gitdir_is_refused(tmp_path: Path) -> None:
    """NOFOLLOW_SAFE_PATH != AUTHORIZED_STORAGE (#331-B):
    A checkout pointing `gitdir:` to an external directory outside `repo_root`
    must be refused unless caller/host policy authorizes that storage root."""
    decoy = tmp_path / "decoy_repo"
    _init_repo(decoy)
    (decoy / "a.py").write_text("V = 1\n")
    _commit_all(decoy, "decoy commit")

    hostile_worktree = tmp_path / "hostile_worktree"
    hostile_worktree.mkdir()
    (hostile_worktree / ".git").write_text(f"gitdir: {decoy / '.git'}\n")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(hostile_worktree):
            pytest.fail("should have refused unauthorized external gitdir")

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2


def test_unauthorized_external_commondir_escape_is_refused(tmp_path: Path) -> None:
    """NOFOLLOW_SAFE_PATH != AUTHORIZED_STORAGE (#331-B):
    A linked worktree whose `commondir` escapes caller-authorized roots
    must be refused with TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2."""
    repo, c1, _c2, _c3 = _linear_history_fixture(tmp_path)
    worktree = tmp_path / "linked-worktree"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(worktree), c1],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    unauthorized_decoy = tmp_path / "unauthorized_shared_git"
    unauthorized_decoy.mkdir()
    (unauthorized_decoy / "HEAD").write_text("ref: refs/heads/main\n")
    (unauthorized_decoy / "objects").mkdir()

    # Tamper commondir in the worktree's private gitdir to point to unauthorized_decoy
    dotgit_content = (worktree / ".git").read_text()
    gitdir_str = dotgit_content.split("gitdir:")[1].strip()
    gitdir_path = Path(gitdir_str)
    (gitdir_path / "commondir").write_text(str(unauthorized_decoy) + "\n")

    # Authorizing `repo` does NOT authorize `unauthorized_decoy`
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(worktree, authorized_storage_roots=[repo, worktree]):
            pytest.fail("should have refused unauthorized commondir escape")

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2


def test_unauthorized_external_alternates_is_refused(tmp_path: Path) -> None:
    """NOFOLLOW_SAFE_PATH != AUTHORIZED_STORAGE (#331-B):
    An `objects/info/alternates` pointing to an external directory outside
    authorized roots must be refused with STORAGE_UNAUTHORIZED."""
    repo, _c1, _c2, _c3 = _linear_history_fixture(tmp_path)
    unauthorized_store = tmp_path / "unauthorized_store"
    unauthorized_store.mkdir()
    (unauthorized_store / "objects" / "pack").mkdir(parents=True)
    (unauthorized_store / "HEAD").write_text("ref: refs/heads/main\n")

    info_dir = repo / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_text(str(unauthorized_store / "objects") + "\n")

    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo):
            pytest.fail("should have refused unauthorized external alternates")

    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2


def test_authorized_external_gitdir_and_commondir_accepted(tmp_path: Path) -> None:
    """Positive test for #331-B:
    A linked worktree with explicitly authorized parent repository storage
    is acquired successfully and resolves commits."""
    repo, c1, _c2, c3 = _linear_history_fixture(tmp_path)
    worktree = tmp_path / "linked-worktree"
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(worktree), c3],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    with open_trusted_object_authority_v2(worktree, authorized_storage_roots=[repo, worktree]) as authority:
        resolved = resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=c1)
        assert resolved == c1


def test_authorized_standalone_shared_object_pool_accepted(tmp_path: Path) -> None:
    """Positive test for #331-C:
    Git alternate object stores can legitimately be standalone object databases
    without a sibling HEAD. When authorized via `authorized_storage_roots`,
    the standalone object pool is accepted and its objects are flattened into CAS."""
    base, c1, _c2, c3 = _linear_history_fixture(tmp_path)

    # Create a standalone object database without sibling HEAD
    pool_dir = tmp_path / "standalone_shared_pool"
    pool_dir.mkdir()
    # Copy objects from base
    shutil.copytree(base / ".git" / "objects", pool_dir / "objects")
    assert not (pool_dir / "HEAD").exists(), "fixture must not have sibling HEAD"

    # Create a repository that references the pool via alternates
    consumer = tmp_path / "consumer_repo"
    _init_repo(consumer)
    info_dir = consumer / ".git" / "objects" / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "alternates").write_text(str(pool_dir / "objects") + "\n")

    # Acquire consumer with pool_dir authorized
    with open_trusted_object_authority_v2(
        consumer, authorized_storage_roots=[consumer, pool_dir]
    ) as authority:
        # Commit c3 was copied from the pool and is resolvable in the authority
        resolved = resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=c3)
        assert resolved == c3


def test_authorized_storage_roots_validation(tmp_path: Path) -> None:
    """Caller-contract validation for `authorized_storage_roots` (#331-B)."""
    repo, _c1, _c2, _c3 = _linear_history_fixture(tmp_path)

    # Relative root refused
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(repo, authorized_storage_roots=["relative/path"]):
            pass
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_RELATIVE_REPO_ROOT_REASON_V2

    # Un-normalised `..` root refused
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(
            repo, authorized_storage_roots=[tmp_path / "a" / ".." / "b"]
        ):
            pass
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_REPO_ROOT_NOT_NORMALISED_REASON_V2

    # Bad type escapes as TypeError (matching repo_root locator contract)
    with pytest.raises(TypeError):
        with open_trusted_object_authority_v2(repo, authorized_storage_roots=[123]):  # type: ignore[list-item]
            pass


def test_cm_c2_01_caller_repo_root_outside_host_authorized_storage_rejected(tmp_path: Path) -> None:
    """CM-C2-01: Caller-selected repository outside host-authorized storage is rejected.

    INVARIANT: RepoRootLocator != RepoRootAuthorization;
    CallerSelectedRepository != HostAuthorizedStorage.

    Negative witness:
    - Host authorizes storage area H = [tmp_path / "authorized_pool"]
    - Caller supplies repo_root R = tmp_path / "rogue_repo" (outside H)
    - open_trusted_object_authority_v2(R, authorized_storage_roots=H) MUST fail closed
      with TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2.

    Positive control:
    - Repo inside H (e.g. H / "legit_repo") opened with authorized_storage_roots=[H] succeeds.
    """
    host_storage_area = tmp_path / "authorized_pool"
    host_storage_area.mkdir()

    # Rogue repo outside host storage
    rogue_repo = tmp_path / "rogue_repo"
    _init_repo(rogue_repo)
    (rogue_repo / "a.py").write_text("V = 1\n")
    _commit_all(rogue_repo, "c1")

    # Negative witness: repo_root outside host-authorized storage
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        with open_trusted_object_authority_v2(
            rogue_repo, authorized_storage_roots=[host_storage_area]
        ):
            pytest.fail("unauthorized caller repository must be rejected with STORAGE_UNAUTHORIZED")
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2

    # Positive control: repository within host-authorized storage
    legit_repo = host_storage_area / "legit_repo"
    _init_repo(legit_repo)
    (legit_repo / "a.py").write_text("V = 1\n")
    c_legit = _commit_all(legit_repo, "c_legit")

    with open_trusted_object_authority_v2(
        legit_repo, authorized_storage_roots=[host_storage_area]
    ) as authority:
        resolved = resolve_commit_v2(repo_root=authority.trusted_repo_root, ref=c_legit)
        assert resolved == c_legit


def test_f2_pathname_rebind_causal_discriminator(tmp_path: Path) -> None:
    """F2: DescriptorIdentity != ReResolvedPathIdentity.

    Proves that authorization capability retains descriptor/inode identity
    and does NOT re-resolve pathnames on disk to determine authorization.

    Causal sequence:
    - T0: Host authorizes directory R0 (tmp_path / "repo_a").
      Capability AuthorizedGitStorageSetV2.from_roots([r0_path]) retains R0's
      open descriptor and kernel inode identity.
    - T1: Attacker renames R0 to moved_r0, and renames rogue repository R1
      (tmp_path / "repo_b") to R0's original path r0_path.
    - T2: Checking an open descriptor for the rogue directory (now at r0_path)
      against the capability MUST FAIL (contains_fd returns False).
      The rogue directory does NOT acquire authorization merely because its
      current path on disk matches the previously authorized pathname.
    """
    r0_path = tmp_path / "repo_a"
    _init_repo(r0_path)
    (r0_path / "a.py").write_text("V = 1\n")
    _commit_all(r0_path, "c0")

    r1_path = tmp_path / "repo_b"
    _init_repo(r1_path)
    (r1_path / "b.py").write_text("V = 2\n")
    _commit_all(r1_path, "c1")

    # T0: Host establishes capability for R0
    with AuthorizedGitStorageSetV2.from_roots([r0_path]) as storage_cap:
        # T1: Swap paths on disk
        moved_r0 = tmp_path / "moved_r0"
        r0_path.rename(moved_r0)
        r1_path.rename(r0_path)
        assert r0_path.exists()
        assert (r0_path / "b.py").exists(), "r0_path now physically contains R1"

        # T2: Open descriptor for the rogue repo sitting at r0_path
        rogue_fd = os.open(str(r0_path), os.O_RDONLY | os.O_DIRECTORY)
        try:
            # Descriptor of rogue repo must NOT be authorized!
            is_authorized = storage_cap.contains_fd(rogue_fd, logical_path=r0_path)
            assert is_authorized is False, (
                "R1 at swapped path must NOT become authorized: "
                "DescriptorIdentity != ReResolvedPathIdentity"
            )
        finally:
            os.close(rogue_fd)

        # Conversely, descriptor of original R0 (now at moved_r0) retains inode identity
        r0_fd = os.open(str(moved_r0), os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert storage_cap.contains_fd(r0_fd) is True, (
                "Original descriptor/inode retains authorization regardless of path move"
            )
        finally:
            os.close(r0_fd)


def test_authorized_git_storage_set_v2_capability_lifecycle(tmp_path: Path) -> None:
    """Option A capability lifecycle, retained descriptors, and idempotency."""
    root1 = tmp_path / "root1"
    root1.mkdir()
    root2 = tmp_path / "root2"
    root2.mkdir()

    cap = AuthorizedGitStorageSetV2.from_roots([root1, root2])
    try:
        assert len(cap._root_fds) == 2
        assert len(cap._bound_dev_ino) == 2
        assert len(cap._bound_paths) >= 2

        # A child directory under root1
        child1 = root1 / "child"
        child1.mkdir()
        child_fd = os.open(str(child1), os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert cap.contains_fd(child_fd, logical_path=child1) is True
        finally:
            os.close(child_fd)

        # An unrelated directory outside
        outside = tmp_path / "outside"
        outside.mkdir()
        outside_fd = os.open(str(outside), os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert cap.contains_fd(outside_fd, logical_path=outside) is False
        finally:
            os.close(outside_fd)
    finally:
        cap.close()

    # Idempotent close
    cap.close()
    assert cap._closed is True
    # After close, contains_fd always returns False
    dummy_fd = os.open(str(root1), os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert cap.contains_fd(dummy_fd) is False
    finally:
        os.close(dummy_fd)


def test_authorized_git_storage_set_v2_from_repository_fd(tmp_path: Path) -> None:
    """Test AuthorizedGitStorageSetV2.from_repository_fd bounding."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    repo_fd = os.open(str(repo), os.O_RDONLY | os.O_DIRECTORY)
    try:
        cap = AuthorizedGitStorageSetV2.from_repository_fd(repo_fd, logical_path=repo)
        try:
            assert cap.contains_fd(repo_fd) is True
            # Subdirectory under repo
            dotgit = repo / ".git"
            dotgit_fd = os.open(str(dotgit), os.O_RDONLY | os.O_DIRECTORY)
            try:
                assert cap.contains_fd(dotgit_fd, logical_path=dotgit) is True
            finally:
                os.close(dotgit_fd)
            # Outside directory
            outside = tmp_path / "outside"
            outside.mkdir()
            outside_fd = os.open(str(outside), os.O_RDONLY | os.O_DIRECTORY)
            try:
                assert cap.contains_fd(outside_fd, logical_path=outside) is False
            finally:
                os.close(outside_fd)
        finally:
            cap.close()
    finally:
        os.close(repo_fd)
import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from app.agent_review.trusted_object_authority_v2 import (
    AuthorizedGitStorageSetV2,
    TrustedObjectAuthorityError,
    open_trusted_object_authority_v2,
)

def test_cm_c2_proc_deleted_spoofing(tmp_path: Path) -> None:
    """CM-C2-PROC-DELETED:
    Prove that an unrelated real directory whose pathname text aliases the procfs
    '(deleted)' representation of an authorized root does NOT acquire authorization.
    """
    authorized_root = tmp_path / "auth_root"
    authorized_root.mkdir()

    # T0: Host establishes capability for R
    cap = AuthorizedGitStorageSetV2.from_roots([authorized_root])
    try:
        # T1: R is unlinked/renamed so procfs would render "auth_root (deleted)"
        deleted_root_path = tmp_path / "auth_root (deleted)"
        authorized_root.rename(tmp_path / "moved_root")

        # T2: An unrelated directory is created whose pathname aliases the procfs rep
        deleted_root_path.mkdir()

        # T3: A target descriptor underneath the unrelated directory is checked
        target_dir = deleted_root_path / "target"
        target_dir.mkdir()
        target_fd = os.open(str(target_dir), os.O_RDONLY | os.O_DIRECTORY)
        try:
            # Expected: False. Only true descriptor ancestry is authorized.
            assert cap.contains_fd(target_fd) is False
        finally:
            os.close(target_fd)
    finally:
        cap.close()

def test_cm_c2_mount_descendant_traversal(tmp_path: Path) -> None:
    """CM-C2-MOUNT-DESCENDANT:
    Prove that an explicitly authorized descendant remains authorized even when
    a nested mount changes st_dev.
    Since we cannot create privileged mounts in standard CI, we mock os.fstat
    only during the contains_fd check to simulate different st_dev values.
    """
    root_path = tmp_path / "mount_root"
    root_path.mkdir()
    child_path = root_path / "child_mount"
    child_path.mkdir()

    cap = AuthorizedGitStorageSetV2.from_roots([root_path])
    try:
        child_fd = os.open(str(child_path), os.O_RDONLY | os.O_DIRECTORY)
        try:
            original_fstat = os.fstat

            def mock_fstat(fd):
                stat_result = original_fstat(fd)
                if fd == child_fd:
                    # Simulate the child being on a different device mount
                    return os.stat_result(tuple(
                        [stat_result.st_mode, stat_result.st_ino, stat_result.st_dev + 1] +
                        list(stat_result)[3:]
                    ))
                return stat_result

            with mock.patch("os.fstat", side_effect=mock_fstat):
                # Ancestry traversal should succeed and find the root despite mount boundary
                assert cap.contains_fd(child_fd) is True
        finally:
            os.close(child_fd)
    finally:
        cap.close()

def test_owned_capability_closed_on_repo_root_failure(tmp_path: Path) -> None:
    """FD ownership P2:
    Prove all owned root descriptors are closed if repo_root acquisition fails.
    """
    auth_root = tmp_path / "auth_root"
    auth_root.mkdir()

    # We pass a relative path for repo_root, which raises TRUSTED_OBJECT_AUTHORITY_RELATIVE_REPO_ROOT_REASON_V2
    # and fails _open_repo_root_fd_v2. The capability created from `authorized_storage` must be closed.

    original_from_roots = AuthorizedGitStorageSetV2.from_roots
    created_caps = []

    def mock_from_roots(*args, **kwargs):
        cap = original_from_roots(*args, **kwargs)
        created_caps.append(cap)
        return cap

    with mock.patch.object(AuthorizedGitStorageSetV2, "from_roots", side_effect=mock_from_roots):
        with pytest.raises(TrustedObjectAuthorityError):
            with open_trusted_object_authority_v2(
                "relative/repo/root",
                authorized_storage=[auth_root]
            ): pass

    assert len(created_caps) == 1
    cap = created_caps[0]
    # Verify the capability was closed
    assert cap._closed is True
    for fd in cap._root_fds:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_cm_c2_capability_closed_on_resolve_failure(tmp_path: Path) -> None:
    """FD ownership P2-A:
    Prove all owned root descriptors are closed if _resolve_git_directories_fd_v2 fails.
    """
    import app.agent_review.trusted_object_authority_v2
    from app.agent_review.trusted_object_authority_v2 import (
        open_trusted_object_authority_v2,
        AuthorizedGitStorageSetV2,
        _write_minimal_bare_skeleton_v2,
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    _write_minimal_bare_skeleton_v2(repo / ".git")

    original_from_roots = AuthorizedGitStorageSetV2.from_roots
    created_caps = []

    def mock_from_roots(*args: Any, **kwargs: Any) -> AuthorizedGitStorageSetV2:
        cap = original_from_roots(*args, **kwargs)
        created_caps.append(cap)
        return cap

    with mock.patch("app.agent_review.trusted_object_authority_v2._resolve_git_directories_fd_v2", side_effect=Exception("mocked failure")):
        with mock.patch.object(AuthorizedGitStorageSetV2, "from_roots", side_effect=mock_from_roots):
            with pytest.raises(Exception, match="mocked failure"):
                with open_trusted_object_authority_v2(
                    repo,
                    authorized_storage=[repo]
                ) as _:
                    pass

    assert len(created_caps) == 1
    cap = created_caps[0]
    assert cap._closed is True
    for fd in cap._root_fds:
        with pytest.raises(OSError):
            import os
            os.fstat(fd)

    # Now test self-contained mode (from_repository_fd)
    original_from_repo_fd = AuthorizedGitStorageSetV2.from_repository_fd
    created_caps.clear()

    def mock_from_repo_fd(*args: Any, **kwargs: Any) -> AuthorizedGitStorageSetV2:
        cap = original_from_repo_fd(*args, **kwargs)
        created_caps.append(cap)
        return cap

    with mock.patch("app.agent_review.trusted_object_authority_v2._resolve_git_directories_fd_v2", side_effect=Exception("mocked failure 2")):
        with mock.patch.object(AuthorizedGitStorageSetV2, "from_repository_fd", side_effect=mock_from_repo_fd):
            with pytest.raises(Exception, match="mocked failure 2"):
                with open_trusted_object_authority_v2(
                    repo
                ) as _:
                    pass

    assert len(created_caps) == 1
    cap = created_caps[0]
    assert cap._closed is True
    for fd in cap._root_fds:
        with pytest.raises(OSError):
            import os
            os.fstat(fd)

def test_cm_c2_repo_root_fd_closed_exactly_once_on_rejection(tmp_path: Path) -> None:
    """FD ownership P2-B:
    Prove repo_root_fd is closed exactly once when authorization is rejected.
    """
    import app.agent_review.trusted_object_authority_v2
    from app.agent_review.trusted_object_authority_v2 import (
        open_trusted_object_authority_v2,
        TrustedObjectAuthorityError,
        TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2
    )

    repo = tmp_path / "repo"
    repo.mkdir()

    auth_root = tmp_path / "auth_root"
    auth_root.mkdir()

    original_open_repo_root = app.agent_review.trusted_object_authority_v2._open_repo_root_fd_v2
    acquired_repo_fd = None

    def mock_open_repo_root(*args: Any, **kwargs: Any) -> int:
        nonlocal acquired_repo_fd
        fd = original_open_repo_root(*args, **kwargs)
        acquired_repo_fd = fd
        return fd

    original_close = app.agent_review.trusted_object_authority_v2._close_ignoring_errors_v2
    close_calls = []

    def mock_close(fd: int) -> None:
        close_calls.append(fd)
        original_close(fd)

    with mock.patch("app.agent_review.trusted_object_authority_v2._open_repo_root_fd_v2", side_effect=mock_open_repo_root):
        with mock.patch("app.agent_review.trusted_object_authority_v2._close_ignoring_errors_v2", side_effect=mock_close):
            with pytest.raises(TrustedObjectAuthorityError, match=TRUSTED_OBJECT_AUTHORITY_STORAGE_UNAUTHORIZED_REASON_V2):
                with open_trusted_object_authority_v2(
                    repo,
                    authorized_storage=[auth_root]
                ) as _:
                    pass

    assert acquired_repo_fd is not None
    # Must be closed exactly once
    assert close_calls.count(acquired_repo_fd) == 1

def test_cm_c2_contains_fd_concurrent_close_race(tmp_path: Path) -> None:
    """FD ownership P1:
    Prove that concurrent close() does not allow contains_fd() to be tricked by a reused FD.
    """
    import os
    import threading
    import time
    from app.agent_review.trusted_object_authority_v2 import AuthorizedGitStorageSetV2

    root1 = tmp_path / "root1"
    root1.mkdir()
    root2 = tmp_path / "root2"
    root2.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()

    cap = AuthorizedGitStorageSetV2.from_roots([root1, root2])

    # We want to simulate that contains_fd is called, and inside contains_fd, right after it duplicates the FDs
    # or starts traversal, close() is called.
    # But wait, with our lock, `dup` happens atomically. If `close()` is called before `dup`, `contains_fd` returns False.
    # If `close()` is called after `dup`, `close()` invalidates the internal root_fds, but `contains_fd` uses private duplicated FDs.
    # So even if the OS reuses the original FD numbers, `contains_fd` is isolated because it holds duplicates!
    # Let's mock os.dup inside contains_fd to yield so we can close and reuse the FD.
    original_dup = os.dup
    dup_event = threading.Event()
    resume_event = threading.Event()

    dup_count = 0
    def mock_dup(fd: int) -> int:
        nonlocal dup_count
        dup_count += 1
        res = original_dup(fd)
        if dup_count == 1:
            # Tell the main thread we are inside the lock, about to finish duping
            pass
        return res

    # A better way to test isolation:
    # Just verify that if we close() the capability, the original FDs might be reused, but contains_fd()
    # (if it were already running) would use duplicates.
    # Actually, the user asked to "Add a deterministic causal test where close() races after the check begins".
    # Let's mock os.fstat to synchronize, so after the lock is released and traversal begins, we trigger close().
    original_fstat = os.fstat
    fstat_count = 0
    def mock_fstat(fd: int) -> os.stat_result:
        nonlocal fstat_count
        fstat_count += 1
        if fstat_count == 1:
            dup_event.set()
            resume_event.wait()
        return original_fstat(fd)

    # Let's open an FD that we will check
    target_fd = os.open(str(root1), os.O_RDONLY | os.O_DIRECTORY)

    try:
        with mock.patch("os.fstat", side_effect=mock_fstat):
            result = []
            def contains_worker():
                res = cap.contains_fd(target_fd)
                result.append(res)

            t = threading.Thread(target=contains_worker)
            t.start()

            # Wait for contains_fd to start and release the lock
            dup_event.wait()

            # Now contains_fd has the private FDs and released the lock.
            # We call close() to close the original root FDs.
            cap.close()

            # Now we open an unrelated directory. It might reuse the FD number that was just closed.
            reused_fd = os.open(str(unrelated), os.O_RDONLY | os.O_DIRECTORY)

            # Let the traversal continue
            resume_event.set()
            t.join()

            # It should still succeed because it's using the duplicated FD which points to root1, not the unrelated directory!
            # Wait, if we checked root1, it should be True!
            assert result[0] is True
            os.close(reused_fd)
    finally:
        os.close(target_fd)

def test_cm_c2_conflicting_policies_rejected(tmp_path: Path) -> None:
    """FD ownership P2:
    Prove that passing both authorized_storage and authorized_storage_roots fails with TRUSTED_OBJECT_AUTHORITY_CONFLICTING_POLICIES_REASON_V2.
    """
    from app.agent_review.trusted_object_authority_v2 import (
        open_trusted_object_authority_v2,
        TrustedObjectAuthorityError,
        TRUSTED_OBJECT_AUTHORITY_CONFLICTING_POLICIES_REASON_V2,
        AuthorizedGitStorageSetV2,
    )
    repo = tmp_path / "repo"
    repo.mkdir()

    cap = AuthorizedGitStorageSetV2.from_roots([repo])

    with pytest.raises(TrustedObjectAuthorityError, match=TRUSTED_OBJECT_AUTHORITY_CONFLICTING_POLICIES_REASON_V2):
        with open_trusted_object_authority_v2(
            repo,
            authorized_storage=[repo],
            authorized_storage_roots=cap
        ) as _:
            pass
    cap.close()

def test_cm_c2_os_dup_failure_translation(tmp_path: Path) -> None:
    """FD ownership P2:
    Prove that os.dup failure in from_repository_fd translates to TrustedObjectAuthorityError.
    """
    import os
    import errno
    from app.agent_review.trusted_object_authority_v2 import (
        AuthorizedGitStorageSetV2,
        TrustedObjectAuthorityError,
        TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2,
    )
    repo = tmp_path / "repo"
    repo.mkdir()

    repo_fd = os.open(str(repo), os.O_RDONLY | os.O_DIRECTORY)
    try:
        def mock_dup(fd: int) -> int:
            e = OSError(errno.EMFILE, "Too many open files")
            raise e

        with mock.patch("os.dup", side_effect=mock_dup):
            with pytest.raises(TrustedObjectAuthorityError, match=TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2):
                AuthorizedGitStorageSetV2.from_repository_fd(repo_fd)
    finally:
        os.close(repo_fd)


# -- #301-S1-A: additive root-duplication API (C2_A semantics unchanged) --------


def test_s1a_root_count_is_fixed_and_exposes_no_descriptor(tmp_path: Path) -> None:
    """`root_count` is available before any dup and survives `close()`."""
    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
    capability = AuthorizedGitStorageSetV2.from_roots(roots)
    assert capability.root_count == 2
    capability.close()
    assert capability.root_count == 2


def test_s1a_duplicate_authorized_roots_returns_caller_owned_cloexec_duplicates(tmp_path: Path) -> None:
    """Each duplicate is a fresh CLOEXEC fd bound to the construction identity,
    never the internal fd, and closing it leaves the capability intact."""
    from app.agent_review.trusted_object_authority_v2 import AuthorizedStorageRootDuplicateV2
    import fcntl

    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
    capability = AuthorizedGitStorageSetV2.from_roots(roots)
    try:
        duplicates = capability.duplicate_authorized_roots()
        assert [d.index for d in duplicates] == [0, 1]
        for duplicate, root in zip(duplicates, roots):
            assert isinstance(duplicate, AuthorizedStorageRootDuplicateV2)
            assert duplicate.fd not in capability._root_fds
            assert fcntl.fcntl(duplicate.fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC
            info = os.stat(root)
            assert duplicate.dev_ino == (info.st_dev, info.st_ino)
            assert (os.fstat(duplicate.fd).st_dev, os.fstat(duplicate.fd).st_ino) == duplicate.dev_ino
            assert duplicate.locator == PurePosixPath(str(root))
            os.close(duplicate.fd)
        probe = os.open(str(roots[0]), os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert capability.contains_fd(probe) is True
        finally:
            os.close(probe)
    finally:
        capability.close()


def test_s1a_from_repository_fd_has_no_captured_locator(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    repo_fd = os.open(str(repo), os.O_RDONLY | os.O_DIRECTORY)
    try:
        capability = AuthorizedGitStorageSetV2.from_repository_fd(repo_fd, logical_path=repo)
    finally:
        os.close(repo_fd)
    try:
        (duplicate,) = capability.duplicate_authorized_roots()
        assert duplicate.locator is None
        os.close(duplicate.fd)
    finally:
        capability.close()


def test_s1a_duplicate_on_closed_capability_is_typed_refusal(tmp_path: Path) -> None:
    """A8: a closed capability yields STORAGE_CAPABILITY_CLOSED, never a dup."""
    from app.agent_review.trusted_object_authority_v2 import (
        TRUSTED_OBJECT_AUTHORITY_STORAGE_CAPABILITY_CLOSED_REASON_V2,
    )

    root = tmp_path / "a"
    root.mkdir()
    capability = AuthorizedGitStorageSetV2.from_roots([root])
    capability.close()
    with pytest.raises(TrustedObjectAuthorityError) as excinfo:
        capability.duplicate_authorized_roots()
    assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_STORAGE_CAPABILITY_CLOSED_REASON_V2


def test_s1a_partial_duplication_failure_closes_every_duplicate(tmp_path: Path, monkeypatch) -> None:
    """A failing second dup closes the first one before the typed refusal."""
    import errno as errno_module
    import fcntl

    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
    capability = AuthorizedGitStorageSetV2.from_roots(roots)
    made: list[int] = []
    real_fcntl = fcntl.fcntl

    def failing_fcntl(fd, command, *args):
        if command == fcntl.F_DUPFD_CLOEXEC:
            if made:
                raise OSError(errno_module.EMFILE, "Too many open files")
            new_fd = real_fcntl(fd, command, *args)
            made.append(new_fd)
            return new_fd
        return real_fcntl(fd, command, *args)

    monkeypatch.setattr(trusted_object_authority_module_v2.fcntl, "fcntl", failing_fcntl)
    try:
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            capability.duplicate_authorized_roots()
        assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2
        assert len(made) == 1
        with pytest.raises(OSError):
            os.fstat(made[0])
    finally:
        monkeypatch.undo()
        capability.close()


def test_s1a_duplicate_identity_mismatch_is_refused_and_closed(tmp_path: Path) -> None:
    """A capability whose binding does not match its descriptor never hands out a dup."""
    real = tmp_path / "real"
    real.mkdir()
    fd = os.open(str(real), os.O_RDONLY | os.O_DIRECTORY)
    capability = AuthorizedGitStorageSetV2(root_fds=[fd], bound_paths=[real], bound_dev_ino=[(0, 0)])
    before = set(os.listdir("/proc/self/fd"))
    try:
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            capability.duplicate_authorized_roots()
        assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2
        assert set(os.listdir("/proc/self/fd")) == before
    finally:
        capability.close()


def test_s1a_root_locators_must_align_with_root_fds(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    fd = os.open(str(real), os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(TrustedObjectAuthorityError):
            AuthorizedGitStorageSetV2(root_fds=[fd], bound_paths=[real], bound_dev_ino=[(0, 0)], root_locators=[])
        import gc

        gc.collect()
        os.fstat(fd)  # a refused construction never closes the caller's descriptor
    finally:
        os.close(fd)


def test_s1a_captured_locator_is_normalised_to_single_leading_slash(tmp_path: Path) -> None:
    root = tmp_path / "a"
    root.mkdir()
    capability = AuthorizedGitStorageSetV2.from_roots(["/" + str(root)])
    try:
        (duplicate,) = capability.duplicate_authorized_roots()
        assert str(duplicate.locator) == str(root)
        os.close(duplicate.fd)
    finally:
        capability.close()


def test_s1a_misaligned_direct_construction_is_refused_without_leak(tmp_path: Path) -> None:
    """Review F4: a direct construction whose bindings are shorter than its
    fds is refused typed before any duplicate exists."""
    real = tmp_path / "real"
    real.mkdir()
    fd = os.open(str(real), os.O_RDONLY | os.O_DIRECTORY)
    capability = AuthorizedGitStorageSetV2(root_fds=[fd], bound_paths=[real], bound_dev_ino=[])
    before = set(os.listdir("/proc/self/fd"))
    try:
        with pytest.raises(TrustedObjectAuthorityError) as excinfo:
            capability.duplicate_authorized_roots()
        assert excinfo.value.reason_code == TRUSTED_OBJECT_AUTHORITY_ACQUISITION_FAILED_REASON_V2
        assert set(os.listdir("/proc/self/fd")) == before
    finally:
        capability.close()


@pytest.mark.parametrize("locator", [PurePosixPath("x/y"), PurePosixPath("/a/../b"), "/a", PurePosixPath("//a")])
def test_s1a_direct_root_locators_must_be_absolute_normalised_names(tmp_path: Path, locator) -> None:
    """Review F6: a directly supplied locator is a NAME used for lexical
    matching, so it must be absolute and normalised (or None)."""
    real = tmp_path / "real"
    real.mkdir()
    fd = os.open(str(real), os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(TrustedObjectAuthorityError):
            AuthorizedGitStorageSetV2(
                root_fds=[fd], bound_paths=[real], bound_dev_ino=[(0, 0)], owns_fds=False, root_locators=[locator]
            )
    finally:
        os.close(fd)


def test_s1a_failure_building_the_result_closes_every_duplicate(tmp_path: Path, monkeypatch) -> None:
    """Codex 4133784308: even the final tuple construction is inside the
    protected region; a failure there leaks no duplicate."""
    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
    capability = AuthorizedGitStorageSetV2.from_roots(roots)
    before = set(os.listdir("/proc/self/fd"))

    def failing_tuple(*args, **kwargs):
        raise MemoryError("injected")

    monkeypatch.setattr(trusted_object_authority_module_v2, "tuple", failing_tuple, raising=False)
    try:
        with pytest.raises(MemoryError):
            capability.duplicate_authorized_roots()
    finally:
        monkeypatch.undo()
    try:
        assert set(os.listdir("/proc/self/fd")) == before
    finally:
        capability.close()
