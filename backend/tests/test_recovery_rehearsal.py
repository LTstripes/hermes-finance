from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient

from hermes_finance.database import create_database
from hermes_finance.main import create_app
from hermes_finance.persistence import Base
from hermes_finance.recovery_rehearsal_cli import (
    _failure_payload,
)
from hermes_finance.recovery_rehearsal_cli import (
    main as recovery_rehearsal_main,
)
from hermes_finance.services import protected_backups, recovery_rehearsal
from hermes_finance.services.protected_backups import (
    PLAINTEXT_SYNCED_ALIAS,
    PLAINTEXT_SYNCED_MODE,
    PLAINTEXT_SYNCED_STATE,
    PROTECTION_MODE,
    PROTECTION_STATE,
)
from hermes_finance.services.recovery_rehearsal import (
    RELATIONSHIP_FORWARD_UPGRADE,
    RELATIONSHIP_SAME_REVISION,
    CheckoutProof,
    RecoveryRehearsalError,
    rehearse_recovery,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG = REPOSITORY_ROOT / "backend" / "alembic.ini"


def _git_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def _alembic_head() -> str:
    heads = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG))).get_heads()
    assert len(heads) == 1
    return heads[0]


def _make_snapshot(path: Path, *, revision: str, month_count: int = 1) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys=ON;
            CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL);
            CREATE TABLE reporting_months (
                id INTEGER PRIMARY KEY,
                year INTEGER NOT NULL,
                month INTEGER NOT NULL,
                status VARCHAR(16) NOT NULL
            );
            CREATE INDEX ix_reporting_months_year ON reporting_months(year);
            """
        )
        connection.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        for index in range(month_count):
            connection.execute(
                "INSERT INTO reporting_months VALUES (?, ?, ?, 'open')",
                (index + 1, 2035, index + 1),
            )
        connection.commit()
    finally:
        connection.close()


def _managed_artifact(
    root: Path,
    *,
    revision: str | None = None,
    producer_sha: str | None = None,
    month_count: int = 1,
    protection_state: str = PROTECTION_STATE,
    protection_mode: str = PROTECTION_MODE,
) -> Path:
    destination = root / "mounted-protected-destination"
    destination.mkdir(parents=True)
    snapshot = root / "snapshot.sqlite3"
    source_revision = revision or _alembic_head()
    _make_snapshot(snapshot, revision=source_revision, month_count=month_count)
    snapshot_bytes = snapshot.read_bytes()
    manifest = {
        "artifact_identity_sha256": "0" * 64,
        "artifact_size_bytes": 0,
        "created_at": datetime(2035, 1, 2, 3, 4, 5, tzinfo=UTC).isoformat().replace("+00:00", "Z"),
        "format_version": protected_backups.FORMAT_VERSION,
        "producer_git_sha": producer_sha or _git_head(),
        "protection_state": protection_state,
        "protection_mode": protection_mode,
        "snapshot_sha256": hashlib.sha256(snapshot_bytes).hexdigest(),
        "snapshot_size_bytes": len(snapshot_bytes),
        "source_alembic_revisions": [source_revision],
    }
    artifact_bytes = protected_backups._artifact_bytes(snapshot, manifest)
    digest = hashlib.sha256(artifact_bytes).hexdigest()
    artifact = destination / (
        f"hermes_recovery_20350102T030405000000Z-{digest[:16]}.hermes-recovery"
    )
    artifact.write_bytes(artifact_bytes)
    snapshot.unlink()
    return artifact


def _target_paths(tmp_path: Path, name: str = "isolated-recovery") -> tuple[Path, Path, Path]:
    parent = tmp_path / "target-parent"
    parent.mkdir(exist_ok=True)
    profile = parent / name
    data = profile / "data"
    database = data / "finance.db"
    return profile, data, database


def _proof() -> CheckoutProof:
    checkout = REPOSITORY_ROOT.resolve()
    return CheckoutProof(
        checkout=checkout,
        selected_sha=_git_head(),
        repository_key="github.com/ltstripes/hermes-finance",
        git_directory=checkout / ".git",
        common_directory=checkout / ".git",
    )


def _install_isolated_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    calls: list[str] | None = None,
    *,
    runtime_boundaries: tuple[Path, ...] = (),
    worktree_boundaries: tuple[Path, ...] = (),
) -> CheckoutProof:
    proof = _proof()
    events = calls if calls is not None else []
    monkeypatch.setattr(
        recovery_rehearsal,
        "_validate_recovery_checkout",
        lambda *_args, **_kwargs: proof,
    )
    monkeypatch.setattr(
        recovery_rehearsal,
        "_runtime_inventory",
        lambda _path: runtime_boundaries,
    )
    monkeypatch.setattr(
        recovery_rehearsal,
        "_worktree_inventory",
        lambda _path: worktree_boundaries or (tmp_path / "development-worktree",),
    )
    monkeypatch.setattr(recovery_rehearsal, "_recheck_checkout", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        recovery_rehearsal,
        "_validate_prepare_boundaries",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        recovery_rehearsal,
        "_prepare_and_validate",
        lambda _checkout: events.extend(("prepare", "validate")),
    )
    monkeypatch.setattr(
        recovery_rehearsal,
        "_start_and_probe",
        lambda _checkout, _database, **_kwargs: events.append("start-readiness"),
    )
    return proof


def _run_isolated(
    artifact: Path,
    tmp_path: Path,
    *,
    profile: Path | None = None,
    data: Path | None = None,
    database: Path | None = None,
    protection_state: str = PROTECTION_STATE,
    protection_mode: str = PROTECTION_MODE,
):
    default_profile, default_data, default_database = _target_paths(tmp_path)
    return rehearse_recovery(
        artifact,
        protection_state=protection_state,
        protection_mode=protection_mode,
        selected_recovery_sha=_git_head(),
        recovery_checkout=REPOSITORY_ROOT,
        control_checkout=REPOSITORY_ROOT,
        runtime_config=tmp_path / "runtime-config.json",
        target_profile=profile or default_profile,
        target_data=data or default_data,
        target_database=database or default_database,
    )


def _validated_target_plan(
    artifact: Path,
    tmp_path: Path,
    *,
    database_name: str = "finance.db",
) -> tuple[recovery_rehearsal.VerifiedSource, recovery_rehearsal.TargetPlan]:
    source = recovery_rehearsal._verify_source(
        artifact,
        protection_state=PROTECTION_STATE,
        protection_mode=PROTECTION_MODE,
    )
    profile, data, _database = _target_paths(tmp_path)
    target = recovery_rehearsal._validate_fresh_target(
        target_profile=profile,
        target_data=data,
        target_database=data / database_name,
        source=source,
        checkout=_proof(),
        forbidden=(),
    )
    return source, target


def test_isolated_restore_composes_prepare_validate_and_bounded_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    source_before = artifact.read_bytes()
    calls: list[str] = []
    _install_isolated_harness(monkeypatch, tmp_path, calls)

    result = _run_isolated(artifact, tmp_path)

    profile, data, database = _target_paths(tmp_path)
    assert result.status == "rehearsed"
    assert result.source_verified is True
    assert result.source_unchanged is True
    assert result.schema_relationship == RELATIONSHIP_SAME_REVISION
    assert result.resulting_alembic_revisions == (_alembic_head(),)
    assert result.structural_counts == {
        "user_table_count": 1,
        "user_index_count": 1,
        "user_view_count": 0,
        "populated_user_table_count": 1,
        "reporting_month_count": 1,
    }
    assert calls == ["prepare", "validate", "start-readiness"]
    assert database.is_file()
    sidecar = json.loads((data / ".hermes-data-identity.json").read_text(encoding="utf-8"))
    assert sidecar["kind"] == "recovery_rehearsal"
    assert sidecar["selected_recovery_sha"] == _git_head()
    assert str(profile) not in json.dumps(result.as_dict())
    assert artifact.read_bytes() == source_before


@pytest.mark.parametrize("case", ["missing", "corrupt", "wrong-name", "unreadable"])
def test_wrong_missing_corrupt_or_unreadable_source_fails_before_target_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    artifact = _managed_artifact(tmp_path)
    if case == "missing":
        artifact.unlink()
    elif case == "corrupt":
        artifact.write_bytes(b"not-a-recovery-point")
    elif case == "wrong-name":
        renamed = artifact.with_name("foreign.hermes-recovery")
        artifact.rename(renamed)
        artifact = renamed
    else:
        monkeypatch.setattr(
            recovery_rehearsal,
            "_open_regular_read_only",
            lambda _path: (_ for _ in ()).throw(PermissionError("synthetic")),
        )
    _install_isolated_harness(monkeypatch, tmp_path)
    profile, _, _ = _target_paths(tmp_path)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(artifact, tmp_path)

    assert captured.value.stage == "source-verification"
    assert not profile.exists()


def test_missing_or_wrong_protection_attestation_fails_before_source_or_target_mutation(
    tmp_path: Path,
) -> None:
    artifact = _managed_artifact(tmp_path)
    profile, data, database = _target_paths(tmp_path)
    source_before = artifact.read_bytes()

    with pytest.raises(RecoveryRehearsalError) as captured:
        rehearse_recovery(
            artifact,
            protection_state="unknown",
            protection_mode=PROTECTION_MODE,
            selected_recovery_sha=_git_head(),
            recovery_checkout=REPOSITORY_ROOT,
            control_checkout=REPOSITORY_ROOT,
            runtime_config=tmp_path / "runtime-config.json",
            target_profile=profile,
            target_data=data,
            target_database=database,
        )

    assert captured.value.stage == "protection"
    assert artifact.read_bytes() == source_before
    assert not profile.exists()


def _assert_no_provider_claim(payload: dict) -> None:
    blob = json.dumps(payload, ensure_ascii=True).lower()
    for token in ("google", "oauth", "googleapis", "cloud_delivered", "offsite_delivered"):
        assert token not in blob


def test_plaintext_synced_rehearsal_accepts_only_a_matching_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(
        tmp_path,
        protection_state=PLAINTEXT_SYNCED_STATE,
        protection_mode=PLAINTEXT_SYNCED_MODE,
    )
    source_before = artifact.read_bytes()
    _install_isolated_harness(monkeypatch, tmp_path)

    result = _run_isolated(
        artifact,
        tmp_path,
        protection_state=PLAINTEXT_SYNCED_STATE,
        protection_mode=PLAINTEXT_SYNCED_MODE,
    )

    assert result.readiness == "verified"
    assert result.source_unchanged is True
    assert result.protection_state == PLAINTEXT_SYNCED_STATE
    assert result.protection_mode == PLAINTEXT_SYNCED_MODE
    assert result.destination_alias == PLAINTEXT_SYNCED_ALIAS
    assert "protected" not in result.destination_alias
    assert "encrypted" not in result.protection_mode
    _assert_no_provider_claim(result.as_dict())
    assert artifact.read_bytes() == source_before
    assert str(artifact) not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    ("artifact_state", "artifact_mode", "request_state", "request_mode", "stage"),
    [
        (
            PLAINTEXT_SYNCED_STATE,
            PLAINTEXT_SYNCED_MODE,
            PROTECTION_STATE,
            PROTECTION_MODE,
            "source-verification",
        ),
        (
            PROTECTION_STATE,
            PROTECTION_MODE,
            PLAINTEXT_SYNCED_STATE,
            PLAINTEXT_SYNCED_MODE,
            "source-verification",
        ),
        (
            PROTECTION_STATE,
            PROTECTION_MODE,
            PROTECTION_STATE,
            PLAINTEXT_SYNCED_MODE,
            "protection",
        ),
        (
            PLAINTEXT_SYNCED_STATE,
            PLAINTEXT_SYNCED_MODE,
            PLAINTEXT_SYNCED_STATE,
            PROTECTION_MODE,
            "protection",
        ),
    ],
)
def test_recovery_rejects_protection_mismatch_before_target_mutation(
    tmp_path: Path,
    artifact_state: str,
    artifact_mode: str,
    request_state: str,
    request_mode: str,
    stage: str,
) -> None:
    artifact = _managed_artifact(
        tmp_path,
        protection_state=artifact_state,
        protection_mode=artifact_mode,
    )
    source_before = artifact.read_bytes()
    profile, data, database = _target_paths(tmp_path)

    with pytest.raises(RecoveryRehearsalError) as captured:
        rehearse_recovery(
            artifact,
            protection_state=request_state,
            protection_mode=request_mode,
            selected_recovery_sha=_git_head(),
            recovery_checkout=REPOSITORY_ROOT,
            control_checkout=REPOSITORY_ROOT,
            runtime_config=tmp_path / "runtime-config.json",
            target_profile=profile,
            target_data=data,
            target_database=database,
        )

    assert captured.value.stage == stage
    assert artifact.read_bytes() == source_before
    assert not profile.exists()


def test_rehearsal_cli_plaintext_mismatch_does_not_claim_protected_or_cloud(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    artifact = _managed_artifact(tmp_path)
    profile, data, database = _target_paths(tmp_path)

    exit_code = recovery_rehearsal_main(
        [
            "--recovery-point",
            str(artifact),
            "--recovery-sha",
            _git_head(),
            "--recovery-checkout",
            str(REPOSITORY_ROOT),
            "--control-checkout",
            str(REPOSITORY_ROOT),
            "--runtime-config",
            str(tmp_path / "runtime-config.json"),
            "--target-profile",
            str(profile),
            "--target-data",
            str(data),
            "--target-database",
            str(database),
            "--protection-state",
            PLAINTEXT_SYNCED_STATE,
            "--protection-mode",
            PLAINTEXT_SYNCED_MODE,
        ]
    )

    output = capsys.readouterr().out
    assert exit_code == 2
    assert str(artifact) not in output
    assert str(profile) not in output
    payload = json.loads(output)
    assert payload["failure_stage"] == "source-verification"
    assert payload["restored"] is False
    assert payload["protection_state"] == PLAINTEXT_SYNCED_STATE
    assert payload["protection_mode"] == PLAINTEXT_SYNCED_MODE
    assert payload["destination_alias"] == PLAINTEXT_SYNCED_ALIAS
    _assert_no_provider_claim(payload)
    assert not profile.exists()


@pytest.mark.parametrize(
    ("protection_state", "protection_mode"),
    [
        (PROTECTION_STATE, PLAINTEXT_SYNCED_MODE),
        (PLAINTEXT_SYNCED_STATE, PROTECTION_MODE),
    ],
)
def test_rehearsal_cli_crossed_pair_keeps_requested_identity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    protection_state: str,
    protection_mode: str,
) -> None:
    artifact = _managed_artifact(tmp_path)
    source_before = artifact.read_bytes()
    profile, data, database = _target_paths(tmp_path)

    exit_code = recovery_rehearsal_main(
        [
            "--recovery-point",
            str(artifact),
            "--recovery-sha",
            _git_head(),
            "--recovery-checkout",
            str(REPOSITORY_ROOT),
            "--control-checkout",
            str(REPOSITORY_ROOT),
            "--runtime-config",
            str(tmp_path / "runtime-config.json"),
            "--target-profile",
            str(profile),
            "--target-data",
            str(data),
            "--target-database",
            str(database),
            "--protection-state",
            protection_state,
            "--protection-mode",
            protection_mode,
        ]
    )

    output = capsys.readouterr().out
    assert exit_code == 2
    assert str(artifact) not in output
    assert str(profile) not in output
    assert "protected-destination" not in output
    payload = json.loads(output)
    assert payload["failure_stage"] == "protection"
    assert payload["restored"] is False
    assert payload["source_verified"] is False
    assert payload["protection_state"] == protection_state
    assert payload["protection_mode"] == protection_mode
    assert payload["destination_alias"] is None
    _assert_no_provider_claim(payload)
    assert artifact.read_bytes() == source_before
    assert not profile.exists()


def test_unknown_source_revision_fails_compatibility_before_target_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path, revision="unknown_revision")
    _install_isolated_harness(monkeypatch, tmp_path)
    profile, _, _ = _target_paths(tmp_path)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(artifact, tmp_path)

    assert captured.value.stage == "schema-compatibility"
    assert not profile.exists()


@pytest.mark.parametrize("boundary_kind", ["stable", "preview", "development"])
def test_stable_preview_and_development_workspace_targets_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    boundary_kind: str,
) -> None:
    artifact = _managed_artifact(tmp_path)
    stable = tmp_path / "owner-stable"
    preview = tmp_path / "owner-preview"
    development = tmp_path / "development-worktree"
    runtime = (stable, stable / "data", stable / "data" / "finance.db", preview)
    _install_isolated_harness(
        monkeypatch,
        tmp_path,
        runtime_boundaries=runtime,
        worktree_boundaries=(development,),
    )
    root = {"stable": stable, "preview": preview, "development": development}[boundary_kind]
    root.mkdir(parents=True)
    profile = root / "isolated-recovery"
    data = profile / "data"
    database = data / "finance.db"

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(
            artifact,
            tmp_path,
            profile=profile,
            data=data,
            database=database,
        )

    assert captured.value.stage == "target-boundary"
    assert not profile.exists()


def test_existing_stable_or_development_checkout_cannot_be_selected_for_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    proof = _proof()
    _install_isolated_harness(
        monkeypatch,
        tmp_path,
        runtime_boundaries=(proof.checkout,),
    )
    profile, _, _ = _target_paths(tmp_path)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(artifact, tmp_path)

    assert captured.value.stage == "runtime-inventory"
    assert not profile.exists()


def test_non_empty_or_conflicting_target_is_rejected_without_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    _install_isolated_harness(monkeypatch, tmp_path)
    profile, data, database = _target_paths(tmp_path)
    profile.mkdir()
    marker = profile / "foreign.txt"
    marker.write_text("preserve", encoding="utf-8")

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(
            artifact,
            tmp_path,
            profile=profile,
            data=data,
            database=database,
        )

    assert captured.value.stage == "target-boundary"
    assert marker.read_text(encoding="utf-8") == "preserve"


@pytest.mark.parametrize(
    "database_name",
    [
        "finance#archive.db",
        "finance%archive.db",
        "finance%23encoded-looking.db",
        "finance records.db",
        "финансы.db",
    ],
)
def test_read_only_sqlite_uri_preserves_literal_supported_database_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database_name: str,
) -> None:
    artifact = _managed_artifact(tmp_path)
    _install_isolated_harness(monkeypatch, tmp_path)
    profile, data, _database = _target_paths(tmp_path)
    database = data / database_name

    result = _run_isolated(
        artifact,
        tmp_path,
        profile=profile,
        data=data,
        database=database,
    )

    assert result.status == "rehearsed"
    assert database.is_file()
    identity = recovery_rehearsal._file_identity(database.stat())
    assert identity is not None
    with recovery_rehearsal._open_database_read_only(
        database,
        expected_identity=identity,
        stage="test-read-only",
    ) as connection:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("CREATE TABLE must_not_exist (id INTEGER)")
    assert {path.name for path in data.iterdir()} == {
        database_name,
        ".hermes-data-identity.json",
    }


@pytest.mark.parametrize(
    "database_name",
    [".hermes-data-identity.json", ".finance.db.recovery.incomplete"],
)
def test_reserved_generated_database_name_fails_before_target_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database_name: str,
) -> None:
    artifact = _managed_artifact(tmp_path)
    source_before = artifact.read_bytes()
    _install_isolated_harness(monkeypatch, tmp_path)
    profile, data, _database = _target_paths(tmp_path)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(
            artifact,
            tmp_path,
            profile=profile,
            data=data,
            database=data / database_name,
        )

    assert captured.value.stage == "target-boundary"
    assert not profile.exists()
    assert artifact.read_bytes() == source_before


def _make_directory_link(link: Path, target: Path) -> bool:
    if sys.platform == "win32":
        completed = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
            check=False,
            capture_output=True,
            text=True,
        )
        return completed.returncode == 0
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        return False
    return True


def test_reparse_linked_target_is_rejected_before_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    _install_isolated_harness(monkeypatch, tmp_path)
    real_parent = tmp_path / "real-target-parent"
    real_parent.mkdir()
    linked_parent = tmp_path / "linked-target-parent"
    if not _make_directory_link(linked_parent, real_parent):
        pytest.skip("directory link creation is unavailable")
    profile = linked_parent / "isolated-recovery"
    data = profile / "data"
    database = data / "finance.db"

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(
            artifact,
            tmp_path,
            profile=profile,
            data=data,
            database=database,
        )

    assert captured.value.stage == "target-boundary"
    assert not (real_parent / "isolated-recovery").exists()


def test_bound_parent_prevents_ancestor_replacement_from_redirecting_creation(
    tmp_path: Path,
) -> None:
    artifact = _managed_artifact(tmp_path)
    source, target = _validated_target_plan(artifact, tmp_path)
    moved_parent = target.profile.parent.with_name("validated-parent-moved")
    replacement_created = False
    try:
        try:
            target.profile.parent.rename(moved_parent)
        except OSError:
            assert sys.platform == "win32"
            assert target.profile.parent.is_dir()
        else:
            target.profile.parent.mkdir()
            replacement_created = True
            with pytest.raises(RecoveryRehearsalError) as captured:
                recovery_rehearsal._create_target_directories(target)
            assert captured.value.stage == "restore-write"
            assert not target.profile.exists()
            assert not (moved_parent / target.profile.name).exists()
    finally:
        target.close()
        source.close()
    if not replacement_created:
        assert not target.profile.exists()


def test_database_publication_does_not_overwrite_late_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    source, target = _validated_target_plan(artifact, tmp_path)
    recovery_rehearsal._create_target_directories(target)
    foreign = b"late foreign database"
    original_publish = recovery_rehearsal._DirectoryGuard.publish_no_overwrite

    def publish_with_conflict(
        guard: recovery_rehearsal._DirectoryGuard, staging_name: str, final_name: str
    ) -> None:
        (guard.path / final_name).write_bytes(foreign)
        original_publish(guard, staging_name, final_name)

    monkeypatch.setattr(
        recovery_rehearsal._DirectoryGuard,
        "publish_no_overwrite",
        publish_with_conflict,
    )
    try:
        with pytest.raises(RecoveryRehearsalError) as captured:
            recovery_rehearsal._restore_snapshot(source.snapshot_bytes, target)
        assert captured.value.stage == "restore-write"
        assert target.database.read_bytes() == foreign
    finally:
        target.close()
        source.close()


def test_staging_replacement_after_writer_close_is_not_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    source_before = artifact.read_bytes()
    events: list[str] = []
    _install_isolated_harness(monkeypatch, tmp_path, events)
    alternate = tmp_path / "alternate-valid.sqlite3"
    _make_snapshot(alternate, revision=_git_head(), month_count=2)
    alternate_bytes = alternate.read_bytes()
    original_write = recovery_rehearsal._write_exclusive_leaf

    def replace_after_close(
        guard: recovery_rehearsal._DirectoryGuard, name: str, payload: bytes
    ) -> recovery_rehearsal._RegularFileGuard:
        created = original_write(guard, name, payload)
        if name == recovery_rehearsal._STAGING_NAME:
            created.close()
            created.path.unlink()
            created.path.write_bytes(alternate_bytes)
        return created

    monkeypatch.setattr(recovery_rehearsal, "_write_exclusive_leaf", replace_after_close)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(artifact, tmp_path)

    assert captured.value.stage == "restore-write"
    assert events == []
    assert artifact.read_bytes() == source_before


def test_restored_snapshot_hash_is_rechecked_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    source, target = _validated_target_plan(artifact, tmp_path)
    recovery_rehearsal._create_target_directories(target)
    recovery_rehearsal._restore_snapshot(source.snapshot_bytes, target)
    alternate = tmp_path / "alternate-before-start.sqlite3"
    _make_snapshot(alternate, revision=_git_head(), month_count=2)
    target.database.write_bytes(alternate.read_bytes())
    runtime_calls: list[str] = []
    monkeypatch.setattr(recovery_rehearsal, "_recheck_checkout", lambda *_a, **_k: None)
    monkeypatch.setattr(
        recovery_rehearsal,
        "_run_runtime_script",
        lambda *_a, **_k: runtime_calls.append("start"),
    )
    try:
        with pytest.raises(RecoveryRehearsalError) as captured:
            recovery_rehearsal._start_and_probe(
                _proof(),
                target,
                expected_snapshot_sha256=str(source.manifest["snapshot_sha256"]),
            )
        assert captured.value.stage == "pre-start-restored-snapshot"
        assert runtime_calls == []
    finally:
        target.close()
        source.close()


@pytest.mark.parametrize("alias_kind", ["foreign", "source"])
def test_sidecar_exclusive_creation_does_not_follow_late_alias(
    tmp_path: Path,
    alias_kind: str,
) -> None:
    artifact = _managed_artifact(tmp_path)
    source_before = artifact.read_bytes()
    source, target = _validated_target_plan(artifact, tmp_path)
    compatibility = recovery_rehearsal._compatibility(
        REPOSITORY_ROOT,
        tuple(source.manifest["source_alembic_revisions"]),
        str(source.manifest["producer_git_sha"]),
    )
    recovery_rehearsal._create_target_directories(target)
    recovery_rehearsal._restore_snapshot(source.snapshot_bytes, target)
    alias_target = artifact
    foreign = tmp_path / "foreign-sidecar-target"
    if alias_kind == "foreign":
        foreign.write_bytes(b"preserve foreign bytes")
        alias_target = foreign
    sidecar = target.data / ".hermes-data-identity.json"
    try:
        os.link(alias_target, sidecar)
    except OSError:
        target.close()
        source.close()
        pytest.skip("hard-link creation is unavailable")
    try:
        with pytest.raises(RecoveryRehearsalError) as captured:
            recovery_rehearsal._write_sidecar(
                target,
                source=source,
                checkout=_proof(),
                compatibility=compatibility,
            )
        assert captured.value.stage == "restore-write"
        assert alias_target.read_bytes() == (
            source_before if alias_kind == "source" else b"preserve foreign bytes"
        )
    finally:
        target.close()
        source.close()


def test_hardlinked_source_is_rejected_before_target_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    linked = artifact.with_name(artifact.stem + "-linked" + artifact.suffix)
    os.link(artifact, linked)
    _install_isolated_harness(monkeypatch, tmp_path)
    profile, _, _ = _target_paths(tmp_path)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(artifact, tmp_path)

    assert captured.value.stage == "source-verification"
    assert not profile.exists()


def test_source_change_during_runtime_is_detected_and_never_reported_as_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    _install_isolated_harness(monkeypatch, tmp_path)

    def mutate_source(_checkout: CheckoutProof) -> None:
        artifact.write_bytes(artifact.read_bytes() + b"changed")

    monkeypatch.setattr(recovery_rehearsal, "_prepare_and_validate", mutate_source)

    with pytest.raises(RecoveryRehearsalError) as captured:
        _run_isolated(artifact, tmp_path)

    assert captured.value.stage == "source-immutability"


def test_current_graph_accepts_same_revision_and_one_linear_forward_upgrade() -> None:
    head = _alembic_head()
    script = ScriptDirectory.from_config(Config(str(ALEMBIC_CONFIG)))
    head_revision = script.get_revision(head)
    assert head_revision is not None
    previous = head_revision.down_revision
    assert isinstance(previous, str)
    producer = _git_head()

    same = recovery_rehearsal._compatibility(REPOSITORY_ROOT, (head,), producer)
    forward = recovery_rehearsal._compatibility(REPOSITORY_ROOT, (previous,), producer)

    assert same.relationship == RELATIONSHIP_SAME_REVISION
    assert same.selected_heads == (head,)
    assert forward.relationship == RELATIONSHIP_FORWARD_UPGRADE
    assert forward.selected_heads == (head,)


def test_full_sha_is_required_before_checkout_inspection(tmp_path: Path) -> None:
    with pytest.raises(RecoveryRehearsalError, match="full commit identity"):
        recovery_rehearsal._validate_recovery_checkout(
            tmp_path / "recovery", tmp_path / "control", "main"
        )


def test_runtime_inventory_binds_stable_preview_and_canonical_production(tmp_path: Path) -> None:
    stable = tmp_path / "stable"
    preview = tmp_path / "preview"
    config = tmp_path / "runtime-config.json"
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "canonical_production": {
                    "checkout": str(stable),
                    "data_dir": str(stable / "data"),
                    "database": str(stable / "data" / "finance.db"),
                },
                "profiles": [
                    {
                        "id": "stable",
                        "type": "stable",
                        "checkout": str(stable),
                        "data_dir": str(stable / "data"),
                        "database": str(stable / "data" / "finance.db"),
                    },
                    {
                        "id": "preview",
                        "type": "preview",
                        "checkout": str(preview),
                        "data_dir": str(preview / "data"),
                        "database": str(preview / "data" / "finance.db"),
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    boundaries = recovery_rehearsal._runtime_inventory(config)

    assert stable.resolve() in boundaries
    assert preview.resolve() in boundaries
    assert (stable / "data" / "finance.db").resolve() in boundaries


def test_runtime_inventory_rejects_stable_that_differs_from_canonical_production(
    tmp_path: Path,
) -> None:
    stable = tmp_path / "stable"
    other = tmp_path / "other-stable"
    config = tmp_path / "runtime-config.json"
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "canonical_production": {
                    "checkout": str(stable),
                    "data_dir": str(stable / "data"),
                    "database": str(stable / "data" / "finance.db"),
                },
                "profiles": [
                    {
                        "id": "stable",
                        "type": "stable",
                        "checkout": str(other),
                        "data_dir": str(other / "data"),
                        "database": str(other / "data" / "finance.db"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RecoveryRehearsalError, match="canonical production"):
        recovery_rehearsal._runtime_inventory(config)


def test_cli_argument_failure_is_json_and_uses_neutral_identity(
    capsys: pytest.CaptureFixture[str],
) -> None:
    private_value = "owner-private-recovery-location"

    exit_code = recovery_rehearsal_main(["--recovery-point", private_value])

    assert exit_code == 2
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["status"] == "action_required"
    assert payload["failure_stage"] == "arguments"
    assert payload["protection_state"] is None
    assert payload["protection_mode"] is None
    assert payload["destination_alias"] is None
    assert private_value not in output


def test_cli_invalid_protection_choice_uses_neutral_identity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = recovery_rehearsal_main(
        [
            "--recovery-point",
            str(tmp_path / "synthetic-recovery"),
            "--recovery-sha",
            "a" * 40,
            "--recovery-checkout",
            str(tmp_path / "recovery-checkout"),
            "--control-checkout",
            str(tmp_path / "control-checkout"),
            "--runtime-config",
            str(tmp_path / "runtime-config.json"),
            "--target-profile",
            str(tmp_path / "target-profile"),
            "--target-data",
            str(tmp_path / "target-data"),
            "--target-database",
            str(tmp_path / "target-data" / "finance.db"),
            "--protection-state",
            PROTECTION_STATE,
            "--protection-mode",
            "invalid-private-mode",
        ]
    )

    assert exit_code == 2
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["status"] == "action_required"
    assert payload["failure_stage"] == "arguments"
    assert payload["protection_state"] is None
    assert payload["protection_mode"] is None
    assert payload["destination_alias"] is None
    assert "invalid-private-mode" not in output


def test_bounded_start_reuses_existing_readiness_and_adds_recovery_surfaces() -> None:
    source = (REPOSITORY_ROOT / "scripts" / "start-local.ps1").read_text(encoding="utf-8-sig")
    readiness = (REPOSITORY_ROOT / "scripts" / "recovery-readiness.ps1").read_text(
        encoding="utf-8-sig"
    )

    assert "[switch]$RecoveryReadiness" in source
    assert "$RecoveryReadiness -and -not $ExitAfterReady" in source
    assert "http://127.0.0.1:8000/api/health" in source
    assert "http://127.0.0.1:8000/api/months" in source
    assert "http://127.0.0.1:8000/api/accounts" in source
    assert "Invoke-HermesRecoveryDashboardProbe" in source
    assert "-RequireRecoverySurfaces ([bool]$RecoveryReadiness)" in source
    assert '"http://127.0.0.1:8000/api/months/{0}/dashboard"' in readiness


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell ownership race")
@pytest.mark.parametrize("failed_observation", [2, 3, 4, 5])
def test_windows_start_readiness_classifies_single_ownership_observation(
    tmp_path: Path, failed_observation: int
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")

    probe = tmp_path / "ownership-transition.ps1"
    probe.write_text(
        r"""
param([string]$StartScript, [string]$ReadinessScript, [int]$FailedObservation)
Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"
. $ReadinessScript

# Load only the production wait function; starting the script would launch a runtime.
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($StartScript, [ref]$tokens, [ref]$errors)
$wait = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq "Wait-ForProductionStack" }, $true)
. ([scriptblock]::Create($wait.Extent.Text))

$script:observations = 0
function Test-RecoveryListenerOwned {
    param([System.Diagnostics.Process]$Backend)
    $script:observations++
    return $script:observations -ne $FailedObservation
}
function Test-HermesRecoveryHeaders {
    param($Response, $ExpectedToken, $ExpectedDatabaseIdentity, $ExpectedCheckoutSha)
    return $true
}
function Invoke-WebRequest {
    param([string]$Uri, [switch]$UseBasicParsing, [int]$TimeoutSec)
    $content = if ($Uri -eq "http://127.0.0.1:8000/api/months") { "[]" } else { "<title>Finance</title>" }
    return [pscustomobject]@{ StatusCode = 200; Content = $content }
}
function Assert-ProcessRunning { param($Process, $Name) }

try {
    Wait-ForProductionStack -Backend ([System.Diagnostics.Process]::GetCurrentProcess()) -RequireRecoverySurfaces $true -ExpectedRecoveryToken "token" -ExpectedDatabaseIdentity "database" -ExpectedCheckoutSha "checkout"
    $result = "unexpected_success"
}
catch {
    $result = Get-HermesRecoveryReadinessClassification -ErrorRecord $_
}
[pscustomobject]@{ Classification = $result; Observations = $script:observations } | ConvertTo-Json -Compress
""",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(probe),
            str(REPOSITORY_ROOT / "scripts" / "start-local.ps1"),
            str(REPOSITORY_ROOT / "scripts" / "recovery-readiness.ps1"),
            str(failed_observation),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    result = json.loads(completed.stdout)
    assert result == {"Classification": "listener_not_owned", "Observations": failed_observation}


def test_windows_recovery_readiness_month_handoff_and_dashboard_probe(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")

    safety = str(REPOSITORY_ROOT / "scripts" / "recovery-runtime-safety.ps1")
    readiness = str(REPOSITORY_ROOT / "scripts" / "recovery-readiness.ps1")
    probe = tmp_path / "recovery-readiness-probe.ps1"
    probe.write_text(
        r"""
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SafetyScript,
    [Parameter(Mandatory = $true)][string]$ReadinessScript
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"
. $SafetyScript
. $ReadinessScript

$script:ExpectedToken = "0" * 64
$script:ExpectedDatabaseIdentity = "1" * 64
$script:ExpectedCheckoutSha = "2" * 40
$script:RootProcessId = 100
$script:Requests = @()
$script:MockOwned = $true
$script:MockStatusCode = 200
$script:HeaderFailure = $null

function Get-NetTCPConnection {
    [CmdletBinding()]
    param([int]$LocalPort, [string]$State)
    $owner = if ($script:MockOwned) { $script:RootProcessId + 1 } else { 900 }
    return [pscustomobject]@{
        State = "Listen"
        LocalPort = $LocalPort
        LocalAddress = "127.0.0.1"
        OwningProcess = $owner
    }
}

function Get-CimInstance {
    [CmdletBinding()]
    param([string]$ClassName)
    return @(
        [pscustomobject]@{ ProcessId = $script:RootProcessId; ParentProcessId = 1 },
        [pscustomobject]@{ ProcessId = $script:RootProcessId + 1; ParentProcessId = $script:RootProcessId },
        [pscustomobject]@{ ProcessId = 900; ParentProcessId = 1 }
    )
}

function Invoke-WebRequest {
    [CmdletBinding()]
    param([string]$Uri, [switch]$UseBasicParsing, [int]$TimeoutSec)
    $script:Requests += $Uri
    $headers = @{
        "X-Hermes-Recovery-Token" = $script:ExpectedToken
        "X-Hermes-Recovery-Database-Identity" = $script:ExpectedDatabaseIdentity
        "X-Hermes-Recovery-Checkout-SHA" = $script:ExpectedCheckoutSha
    }
    if ($script:HeaderFailure -eq "token") { $headers["X-Hermes-Recovery-Token"] = "f" * 64 }
    if ($script:HeaderFailure -eq "database") { $headers["X-Hermes-Recovery-Database-Identity"] = "e" * 64 }
    if ($script:HeaderFailure -eq "checkout") { $headers["X-Hermes-Recovery-Checkout-SHA"] = "d" * 40 }
    return [pscustomobject]@{ StatusCode = $script:MockStatusCode; Headers = $headers }
}

function Invoke-Case {
    param(
        [string]$Name,
        [string]$MonthsJson,
        [int]$StatusCode = 200,
        [bool]$ListenerOwned = $true,
        [string]$HeaderFailure = ""
    )
    $script:Requests = @()
    $script:MockStatusCode = $StatusCode
    $script:MockOwned = $ListenerOwned
    $script:HeaderFailure = $HeaderFailure
    $backend = [System.Diagnostics.Process]::GetCurrentProcess()
    $script:RootProcessId = $backend.Id
    try {
        $result = Invoke-HermesRecoveryDashboardProbe __BT__
            -MonthsJson $MonthsJson __BT__
            -Backend $backend __BT__
            -ExpectedRecoveryToken $script:ExpectedToken __BT__
            -ExpectedDatabaseIdentity $script:ExpectedDatabaseIdentity __BT__
            -ExpectedCheckoutSha $script:ExpectedCheckoutSha
        return [pscustomobject]@{
            Name = $Name
            Status = $result.Status
            Classification = $null
            Requests = @($script:Requests)
        }
    }
    catch {
        $diagnostic = Get-HermesRecoveryReadinessDiagnostic -ErrorRecord $_
        return [pscustomobject]@{
            Name = $Name
            Status = "failed"
            Classification = Get-HermesRecoveryReadinessClassification -ErrorRecord $_
            Substage = if ($null -ne $diagnostic) { $diagnostic.Substage } else { $null }
            ExceptionType = if ($null -ne $diagnostic) { $diagnostic.ExceptionType } else { $null }
            Line = if ($null -ne $diagnostic) { $diagnostic.Line } else { $null }
            Requests = @($script:Requests)
        }
    }
}

$results = @(
    (Invoke-Case -Name "single" -MonthsJson '[{"id":41}]')
    (Invoke-Case -Name "zero" -MonthsJson '[]')
    (Invoke-Case -Name "multiple" -MonthsJson '[{"id":23},{"id":7}]')
    (Invoke-Case -Name "malformed_root" -MonthsJson '{"id":41}')
    (Invoke-Case -Name "malformed_month" -MonthsJson '[{"year":2025}]')
    (Invoke-Case -Name "dashboard_failure" -MonthsJson '[{"id":41}]' -StatusCode 503)
    (Invoke-Case -Name "wrong_token" -MonthsJson '[{"id":41}]' -HeaderFailure "token")
    (Invoke-Case -Name "wrong_database" -MonthsJson '[{"id":41}]' -HeaderFailure "database")
    (Invoke-Case -Name "wrong_checkout" -MonthsJson '[{"id":41}]' -HeaderFailure "checkout")
    (Invoke-Case -Name "foreign_listener" -MonthsJson '[{"id":41}]' -ListenerOwned $false)
)
$results | ConvertTo-Json -Compress -Depth 4
""".replace("__BT__", chr(96)),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(probe),
            safety,
            readiness,
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )

    results = {item["Name"]: item for item in json.loads(completed.stdout)}
    assert results["single"]["Status"] == "verified"
    assert results["single"]["Requests"] == ["http://127.0.0.1:8000/api/months/41/dashboard"]
    assert results["zero"]["Status"] == "skipped"
    assert results["zero"]["Requests"] == []
    assert results["multiple"]["Status"] == "verified"
    assert results["multiple"]["Requests"] == ["http://127.0.0.1:8000/api/months/23/dashboard"]
    assert results["malformed_root"]["Classification"] == "months_response_invalid"
    assert results["malformed_month"]["Classification"] == "months_response_invalid"
    assert results["malformed_month"]["Substage"] == "months-response-validation"
    assert results["malformed_month"]["ExceptionType"] == "InvalidOperationException"
    assert isinstance(results["malformed_month"]["Line"], int)
    assert results["malformed_month"]["Requests"] == []
    assert results["dashboard_failure"]["Classification"] == "dashboard_http_status"
    assert results["wrong_token"]["Classification"] == "recovery_identity_mismatch"
    assert results["wrong_database"]["Classification"] == "recovery_identity_mismatch"
    assert results["wrong_checkout"]["Classification"] == "recovery_identity_mismatch"
    assert results["foreign_listener"]["Classification"] == "listener_not_owned"


def test_recovery_readiness_failure_output_is_allowlisted_and_privacy_safe() -> None:
    safe = recovery_rehearsal._privacy_safe_readiness_failure_reason(
        "HERMES_RECOVERY_READINESS_FAILURE=months_response_invalid\n",
        "",
    )
    unsafe = recovery_rehearsal._privacy_safe_readiness_failure_reason(
        "HERMES_RECOVERY_READINESS_FAILURE=C:\\private\\finance.db\n",
        "",
    )

    assert safe == "months_response_invalid"
    assert unsafe is None
    diagnostic = recovery_rehearsal._privacy_safe_readiness_diagnostic(
        "HERMES_RECOVERY_READINESS_SUBSTAGE=months-response-validation\n"
        "HERMES_RECOVERY_READINESS_EXCEPTION=InvalidOperationException\n"
        "HERMES_RECOVERY_READINESS_LINE=123\n",
        "",
    )
    unsafe_diagnostic = recovery_rehearsal._privacy_safe_readiness_diagnostic(
        "HERMES_RECOVERY_READINESS_SUBSTAGE=C:\\private\\finance.db\n"
        "HERMES_RECOVERY_READINESS_EXCEPTION=System.IO.FileNotFoundException: private path\n"
        "HERMES_RECOVERY_READINESS_LINE=999999\n",
        "",
    )
    assert diagnostic == ("months-response-validation", "InvalidOperationException", 123)
    frontend_diagnostic = recovery_rehearsal._privacy_safe_readiness_diagnostic(
        "HERMES_RECOVERY_READINESS_SUBSTAGE=frontend-marker\n"
        "HERMES_RECOVERY_READINESS_EXCEPTION=InvalidOperationException\n"
        "HERMES_RECOVERY_READINESS_LINE=456\n",
        "",
    )
    assert unsafe_diagnostic == (None, None, None)
    assert frontend_diagnostic == ("frontend-marker", "InvalidOperationException", 456)
    runtime_prepare = recovery_rehearsal._privacy_safe_runtime_diagnostic(
        "HERMES_RECOVERY_RUNTIME_SUBSTAGE=runtime-prepare\n"
        "HERMES_RECOVERY_RUNTIME_EXCEPTION=PowerShellError\n"
        "HERMES_RECOVERY_RUNTIME_LINE=51\n",
        "C:\\private\\payload",
        fallback="runtime-validate",
    )
    runtime_validate_fallback = recovery_rehearsal._privacy_safe_runtime_diagnostic(
        "C:\\private\\payload",
        "",
        fallback="runtime-validate",
    )
    assert runtime_prepare == ("runtime-prepare", "PowerShellError", 51)
    assert runtime_validate_fallback == ("runtime-validate", "PowerShellError", None)
    payload = _failure_payload(
        "runtime-start",
        failure_reason=safe,
        failure_substage=diagnostic[0],
        failure_exception_type=diagnostic[1],
        failure_line=diagnostic[2],
    )
    assert payload["failure_reason"] == "months_response_invalid"
    assert payload["failure_substage"] == "months-response-validation"
    assert payload["failure_exception_type"] == "InvalidOperationException"
    assert payload["failure_line"] == 123
    assert "C:\\private\\finance.db" not in json.dumps(payload)


@pytest.mark.skipif(
    sys.platform != "win32", reason="PowerShell readiness diagnostics are Windows-only"
)
def test_unexpected_readiness_exception_has_bounded_fallback_diagnostic(tmp_path: Path) -> None:
    repository = Path(__file__).resolve().parents[2]
    readiness = repository / "scripts" / "recovery-readiness.ps1"
    powershell = shutil.which("powershell.exe")
    assert powershell is not None
    probe = tmp_path / "readiness-fallback.ps1"
    probe.write_text(
        "$ErrorActionPreference='Stop'\n"
        f". '{str(readiness).replace(chr(39), chr(39) * 2)}'\n"
        "try { throw 'C:\\private\\payload' } catch {\n"
        "  $d = Get-HermesRecoveryReadinessDiagnostic -ErrorRecord $_\n"
        "  [pscustomobject]@{Substage=$d.Substage; ExceptionType=$d.ExceptionType; Line=$d.Line} | ConvertTo-Json -Compress\n"
        "}\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    diagnostic = json.loads(completed.stdout)
    assert diagnostic["Substage"] == "readiness-unclassified"
    assert diagnostic["ExceptionType"] == "PowerShellError"
    assert isinstance(diagnostic["Line"], int)
    assert "private" not in completed.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows managed-source staging contract")
def test_windows_managed_recovery_source_staging_contract() -> None:
    repository = Path(__file__).resolve().parents[2]
    script = repository / "scripts" / "tests" / "test-recovery-source-stage.ps1"
    powershell = shutil.which("powershell.exe")
    assert powershell is not None
    environment = dict(os.environ)
    environment["PSModulePath"] = str(Path(powershell).resolve().parent / "Modules")
    completed = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )
    stderr_summary = next(
        (line.strip() for line in completed.stderr.splitlines() if line.strip()), ""
    )
    if any(marker in stderr_summary for marker in ("\\", "/", ":\\")):
        stderr_summary = "PowerShell emitted a path-bearing error; details redacted."
    assert completed.returncode == 0, (
        f"synthetic PowerShell staging fixture failed ({completed.returncode}); "
        f"stdout:\n{completed.stdout}\nstderr: {stderr_summary}"
    )
    assert "Recovery source staging synthetic checks: 14 passed." in completed.stdout
    assert "hardlinked source fails closed" in completed.stdout


def _protect_stage_root(tmp_path: Path, owner_root: Path) -> None:
    owner_root.mkdir(parents=True)
    powershell = shutil.which("powershell.exe")
    assert powershell is not None
    environment = dict(os.environ)
    environment["PSModulePath"] = str(Path(powershell).resolve().parent / "Modules")
    acl_script = tmp_path / "protect-synthetic-owner-root.ps1"
    acl_script.write_text(
        "$p=$args[0]\n"
        "$a=Get-Acl -LiteralPath $p\n"
        "$a.SetAccessRuleProtection($true,$false)\n"
        "$o=[Security.Principal.WindowsIdentity]::GetCurrent().User\n"
        "$a.SetOwner($o)\n"
        "$s=New-Object Security.Principal.SecurityIdentifier('S-1-5-18')\n"
        "$m=New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')\n"
        "$i=[Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit\n"
        "foreach($x in @($o,$s,$m)){ $r=[Security.AccessControl.FileSystemAccessRule]::new($x,[Security.AccessControl.FileSystemRights]::FullControl,$i,[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow); [void]$a.AddAccessRule($r) }\n"
        "Set-Acl -LiteralPath $p -AclObject $a\n",
        encoding="utf-8",
    )
    protect_root = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(acl_script),
            str(owner_root),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )
    assert protect_root.returncode == 0, "synthetic Owner-root ACL fixture setup failed"


@pytest.mark.skipif(
    sys.platform != "win32", reason="production owner-private staging is Windows-only"
)
def test_production_rehearsal_stages_zero_link_source_before_unchanged_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = _managed_artifact(tmp_path)
    original_bytes = artifact.read_bytes()
    owner_root = tmp_path / "local-app-data" / "HermesFinance" / "Owner"
    _protect_stage_root(tmp_path, owner_root)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    monkeypatch.setattr(recovery_rehearsal, "_source_link_count", lambda _fd: 0)
    verifier = recovery_rehearsal._verify_source
    verified_paths: list[Path] = []

    def capture_verified_path(path: Path, **kwargs: str) -> recovery_rehearsal.VerifiedSource:
        verified_paths.append(path)
        return verifier(path, **kwargs)

    monkeypatch.setattr(recovery_rehearsal, "_verify_source", capture_verified_path)
    _install_isolated_harness(monkeypatch, tmp_path)

    result = _run_isolated(artifact, tmp_path)

    assert result.status == "rehearsed"
    assert len(verified_paths) == 1
    staged = verified_paths[0]
    assert staged != artifact
    assert staged.name == artifact.name
    assert staged.parent.parent == owner_root
    assert not staged.parent.exists(), "production finally must remove the fresh stage"
    assert artifact.read_bytes() == original_bytes


@pytest.mark.parametrize("case", ["invalid", "dirty", "wrong-sha"])
def test_recovery_checkout_proof_precedes_any_source_stage_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    artifact = _managed_artifact(tmp_path)
    control = tmp_path / "control-checkout"
    control.mkdir()
    subprocess.run(["git", "init", "-q", str(control)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(control),
            "remote",
            "add",
            "origin",
            "https://github.com/LTstripes/hermes-finance.git",
        ],
        check=True,
    )
    recovery_checkout = REPOSITORY_ROOT if case != "invalid" else tmp_path / "wrong-checkout"
    selected_sha = _git_head() if case != "wrong-sha" else "d" * 40
    if case == "dirty":
        symbolic_head = recovery_rehearsal._symbolic_head_exists
        monkeypatch.setattr(
            recovery_rehearsal,
            "_symbolic_head_exists",
            lambda path: False if path == REPOSITORY_ROOT else symbolic_head(path),
        )
        run_git = recovery_rehearsal._run_git

        def report_dirty(path: Path, arguments: list[str], *, stage: str) -> str:
            if path == REPOSITORY_ROOT and arguments[:2] == ["status", "--porcelain=v1"]:
                return " M synthetic-dirty-marker"
            return run_git(path, arguments, stage=stage)

        monkeypatch.setattr(recovery_rehearsal, "_run_git", report_dirty)
    monkeypatch.setattr(recovery_rehearsal, "_source_link_count", lambda _fd: 0)
    original_run = subprocess.run
    stage_runner_calls: list[list[str]] = []

    def trap_stage_runner(command: object, *args: object, **kwargs: object):
        if isinstance(command, (list, tuple)) and any(
            str(value).endswith("recovery-source-stage-runner.ps1") for value in command
        ):
            stage_runner_calls.append([str(value) for value in command])
            return subprocess.CompletedProcess(command, 99, stdout="", stderr="")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(recovery_rehearsal.subprocess, "run", trap_stage_runner)
    with pytest.raises(RecoveryRehearsalError) as captured:
        rehearse_recovery(
            artifact,
            protection_state=PROTECTION_STATE,
            protection_mode=PROTECTION_MODE,
            selected_recovery_sha=selected_sha,
            recovery_checkout=recovery_checkout,
            control_checkout=control,
            runtime_config=tmp_path / "runtime-config.json",
            target_profile=tmp_path / "target-profile",
            target_data=tmp_path / "target-profile" / "data",
            target_database=tmp_path / "target-profile" / "data" / "finance.db",
        )
    assert captured.value.stage == "checkout-identity"
    assert stage_runner_calls == []


def test_ops02_schema_preflight_is_read_only_exact_and_fail_closed(tmp_path: Path) -> None:
    repository = tmp_path / "schema-history"
    versions = repository / "backend" / "migrations" / "versions"
    versions.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Synthetic"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "synthetic-email-disabled"],
        check=True,
    )
    (versions / "0075_initial.py").write_text(
        "revision = '0075abcd'\ndown_revision = None\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repository), "add", "backend/migrations/versions"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-qm", "schema 0075"], check=True)
    current = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    database = tmp_path / "stable.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE alembic_version (version_num TEXT NOT NULL)")
    connection.execute("INSERT INTO alembic_version VALUES ('0075abcd')")
    connection.commit()
    connection.close()
    helper = REPOSITORY_ROOT / "scripts" / "stable-schema-preflight.py"

    def run(current_commit: str, target_commit: str) -> dict[str, object]:
        completed = subprocess.run(
            [
                sys.executable,
                str(helper),
                "--repository",
                str(repository),
                "--database",
                str(database),
                "--current-commit",
                current_commit,
                "--target-commit",
                target_commit,
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        return json.loads(completed.stdout)

    same_schema = run(current, current)
    assert same_schema == {
        "schema_transition_required": False,
        "schema_proof": "exact",
        "schema_transition_reason": None,
        "migration_metadata_unchanged": True,
        "current_schema_heads": ["0075abcd"],
        "target_schema_heads": ["0075abcd"],
    }

    (versions / "0075_initial.py").write_text(
        "revision = '0075abcd'\ndown_revision = None\nbranch_labels = None\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repository), "add", "backend/migrations/versions"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-qm", "same-head metadata change"], check=True
    )
    metadata_changed_target = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    metadata_changed = run(current, metadata_changed_target)
    assert metadata_changed["schema_transition_required"] is True
    assert metadata_changed["schema_proof"] == "exact"
    assert metadata_changed["schema_transition_reason"] == "migration_metadata_changed"
    assert metadata_changed["migration_metadata_unchanged"] is False
    assert (
        metadata_changed["current_schema_heads"]
        == metadata_changed["target_schema_heads"]
        == ["0075abcd"]
    )

    (versions / "0076_next.py").write_text(
        "revision = '0076abcd'\ndown_revision = '0075abcd'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repository), "add", "backend/migrations/versions"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-qm", "schema 0076"], check=True)
    target = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    transition = run(current, target)
    assert transition == {
        "schema_transition_required": True,
        "schema_proof": "exact",
        "schema_transition_reason": "revision_heads_differ",
        "migration_metadata_unchanged": False,
        "current_schema_heads": ["0075abcd"],
        "target_schema_heads": ["0076abcd"],
    }

    (versions / "0076_branch.py").write_text(
        "revision = 'branchabcd'\ndown_revision = '0075abcd'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repository), "add", "backend/migrations/versions"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-qm", "ambiguous heads"], check=True)
    ambiguous_target = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    ambiguous = run(current, ambiguous_target)
    assert ambiguous["schema_transition_required"] is True
    assert ambiguous["schema_proof"] == "unresolved"
    assert ambiguous["schema_transition_reason"] == "unresolved"
    assert ambiguous["migration_metadata_unchanged"] is False
    assert ambiguous["target_schema_heads"] == []


def test_runtime_script_uses_windows_powershell_inbox_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    powershell = tmp_path / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    captured: dict[str, object] = {}

    def run_stub(
        command: list[str],
        *,
        cwd: Path,
        environment: dict[str, str],
        ownership_token: str,
        timeout: int | float,
    ) -> subprocess.CompletedProcess[str]:
        captured.update(
            command=command,
            cwd=cwd,
            environment=environment,
            ownership_token=ownership_token,
            timeout=timeout,
        )
        return subprocess.CompletedProcess(command, returncode=0, stdout="", stderr="")

    monkeypatch.setenv("PSModulePath", str(tmp_path / "PowerShell" / "Modules"))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(tmp_path / "external-stable-env"))
    monkeypatch.setattr(recovery_rehearsal, "_powershell", lambda: str(powershell))
    monkeypatch.setattr(recovery_rehearsal, "run_owned_process", run_stub)

    recovery_rehearsal._run_runtime_script(
        _proof(),
        script_name="prepare-runtime.ps1",
        arguments=["-Prepare"],
        stage="runtime-prepare",
        timeout=1,
    )

    environment = captured["environment"]
    assert environment["PSModulePath"] == str(powershell.parent.resolve() / "Modules")
    assert environment["PYTHONPATH"] == ""
    assert environment["HERMES_FINANCE_T_INVEST_READ_ONLY_TOKEN"] == ""
    assert environment["UV_PROJECT_ENVIRONMENT"] == str(REPOSITORY_ROOT / "backend" / ".venv")
    assert environment["UV_LINK_MODE"] == "copy"
    assert captured["command"][5] == str(
        REPOSITORY_ROOT / "scripts" / "recovery-runtime-boundary.ps1"
    )


def test_runtime_prepare_validate_failure_uses_bounded_substage_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    powershell = tmp_path / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    powershell.parent.mkdir(parents=True)
    powershell.write_bytes(b"synthetic")

    def run_stub(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            returncode=1,
            stdout=(
                "HERMES_RECOVERY_RUNTIME_SUBSTAGE=runtime-validate\n"
                "HERMES_RECOVERY_RUNTIME_EXCEPTION=PowerShellError\n"
                "HERMES_RECOVERY_RUNTIME_LINE=72\n"
            ),
            stderr="C:\\private\\finance.db: payload",
        )

    monkeypatch.setattr(recovery_rehearsal, "_powershell", lambda: str(powershell))
    monkeypatch.setattr(recovery_rehearsal, "run_owned_process", run_stub)
    with pytest.raises(RecoveryRehearsalError) as captured:
        recovery_rehearsal._run_runtime_script(
            _proof(),
            script_name="prepare-runtime.ps1",
            arguments=["-Validate"],
            stage="runtime-validate",
            timeout=1,
        )
    error = captured.value
    assert error.failure_substage == "runtime-validate"
    assert error.failure_exception_type == "PowerShellError"
    assert error.failure_line == 72
    assert "finance.db" not in str(error)
    assert "finance.db" not in json.dumps(
        _failure_payload(
            error.stage,
            failure_substage=error.failure_substage,
            failure_exception_type=error.failure_exception_type,
            failure_line=error.failure_line,
        )
    )


def test_recovery_identity_headers_bind_every_readiness_response(tmp_path: Path) -> None:
    database = create_database(tmp_path / "readiness.db")
    Base.metadata.create_all(database.engine)
    application = create_app(database)
    expected = {
        "X-Hermes-Recovery-Token": "a" * 64,
        "X-Hermes-Recovery-Database-Identity": "b" * 64,
        "X-Hermes-Recovery-Checkout-SHA": "c" * 40,
    }
    application.state.recovery_readiness = {
        "token": expected["X-Hermes-Recovery-Token"],
        "database_identity": expected["X-Hermes-Recovery-Database-Identity"],
        "checkout_sha": expected["X-Hermes-Recovery-Checkout-SHA"],
    }
    try:
        with TestClient(application) as client:
            month = client.post(
                "/api/months",
                json={"year": 2035, "month": 1, "snapshot_date": "2035-01-31"},
            )
            assert month.status_code == 201
            responses = (
                client.get("/api/health"),
                client.get("/api/months"),
                client.get("/api/accounts"),
                client.get(f"/api/months/{month.json()['id']}/dashboard"),
            )
            for response in responses:
                assert response.status_code == 200, response.text
                for header, value in expected.items():
                    assert response.headers[header] == value
    finally:
        database.engine.dispose()


def _run_git_at(path: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def _synthetic_bootstrap_checkout(
    tmp_path: Path, *, detached: bool = True, simulate_zero_links: bool = False
) -> tuple[Path, Path, Path, str]:
    checkout = tmp_path / "synthetic recovery checkout"
    control = tmp_path / "synthetic control checkout"
    scripts = checkout / "scripts"
    backend = checkout / "backend"
    frontend = checkout / "frontend"
    scripts.mkdir(parents=True)
    backend.mkdir()
    frontend.mkdir()
    for name in (
        "prepare-runtime-dependencies.ps1",
        "recovery-rehearsal.ps1",
        "recovery-bootstrap-boundary.ps1",
        "recovery-bootstrap-safety.ps1",
        "recovery-source-stage.ps1",
    ):
        shutil.copy2(REPOSITORY_ROOT / "scripts" / name, scripts)
    if simulate_zero_links:
        # Only the original synced file reports zero. Check the NTFS copy normally.
        with (scripts / "recovery-bootstrap-safety.ps1").open("a", encoding="utf-8") as script:
            script.write(
                "\nfunction Get-HermesRecoveryLinkCount { param([string]$Path)\n"
                "    if ($Path -eq $env:HERMES_TEST_SYNCED_FILE) { return 0 }\n"
                "    return [HermesRecoveryBootstrapNative]::GetLinkCount($Path)\n"
                "}\n"
            )
    for path in (
        backend / "pyproject.toml",
        backend / "uv.lock",
        frontend / "package.json",
        frontend / "package-lock.json",
    ):
        path.write_text("synthetic\n", encoding="utf-8")
    (checkout / ".gitignore").write_text(
        "backend/.venv/\nfrontend/node_modules/\nfrontend/dist/\n.tmp/\n"
        ".hermes-runtime-prepared.json*\n",
        encoding="utf-8",
    )
    _run_git_at(checkout, "init", "--quiet")
    _run_git_at(checkout, "config", "user.name", "Hermes Recovery Test")
    _run_git_at(checkout, "config", "user.email", "recovery-test.invalid")
    _run_git_at(checkout, "remote", "add", "origin", "https://example.invalid/hermes-finance.git")
    _run_git_at(checkout, "add", ".")
    _run_git_at(checkout, "commit", "--quiet", "-m", "synthetic recovery checkout")
    head = _run_git_at(checkout, "rev-parse", "HEAD")
    if detached:
        _run_git_at(checkout, "checkout", "--quiet", "--detach", head)

    control.mkdir()
    _run_git_at(control, "init", "--quiet")
    _run_git_at(control, "config", "user.name", "Hermes Recovery Test")
    _run_git_at(control, "config", "user.email", "recovery-test.invalid")
    _run_git_at(control, "remote", "add", "origin", "https://example.invalid/hermes-finance.git")
    (control / "README.md").write_text("synthetic control\n", encoding="utf-8")
    _run_git_at(control, "add", ".")
    _run_git_at(control, "commit", "--quiet", "-m", "synthetic control checkout")

    stable = tmp_path / "synthetic stable runtime"
    runtime_config = tmp_path / "runtime.json"
    runtime_config.write_text(
        json.dumps(
            {
                "version": 1,
                "canonical_production": {
                    "checkout": str(stable),
                    "data_dir": str(stable / "data"),
                    "database": str(stable / "data" / "finance.db"),
                },
                "profiles": [
                    {
                        "id": "stable",
                        "type": "stable",
                        "checkout": str(stable),
                        "data_dir": str(stable / "data"),
                        "database": str(stable / "data" / "finance.db"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return checkout, control, runtime_config, head


def _bootstrap_command(
    powershell: str,
    checkout: Path,
    control: Path,
    runtime_config: Path,
    head: str,
    tmp_path: Path,
    *extra: str,
    point: Path | None = None,
) -> list[str]:
    return [
        powershell,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(checkout / "scripts" / "recovery-rehearsal.ps1"),
        "-RecoveryCheckout",
        str(checkout),
        "-RecoveryPoint",
        str(point or tmp_path / "point.hermes-recovery"),
        "-RecoverySha",
        head,
        "-ControlCheckout",
        str(control),
        "-RuntimeConfig",
        str(runtime_config),
        "-TargetProfile",
        str(tmp_path / "target"),
        "-TargetData",
        str(tmp_path / "target" / "data"),
        "-TargetDatabase",
        str(tmp_path / "target" / "data" / "finance.db"),
        "-ProtectionState",
        PROTECTION_STATE,
        "-ProtectionMode",
        PROTECTION_MODE,
        *extra,
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows recovery wrapper")
@pytest.mark.parametrize("shell", ["powershell.exe", "pwsh.exe"])
def test_rehearsal_wrapper_pins_staged_file_and_checkout_independently(
    tmp_path: Path, shell: str
) -> None:
    powershell = shutil.which(shell)
    if powershell is None:
        pytest.skip(f"{shell} unavailable")
    checkout, control, config, head = _synthetic_bootstrap_checkout(
        tmp_path, simulate_zero_links=True
    )
    point = _managed_artifact(tmp_path, producer_sha=head)
    original = point.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    root = tmp_path / "stage"
    _protect_stage_root(tmp_path, root)
    stage = ("-RecoveryStageRoot", str(root))
    expected = ("-RecoveryPointSha256", digest)
    environment = os.environ.copy()
    environment["PSModulePath"] = str(Path(powershell).resolve().parent / "Modules")
    environment["HERMES_TEST_SYNCED_FILE"] = str(point)
    # Run the real staging and Git checks, stopping at the first uv invocation.
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    (fake_bin / "uv.cmd").write_text(
        "@echo off\n"
        'if not "%~6"=="--recovery-point" exit /b 3\n'
        'if not "%~8"=="--recovery-sha" exit /b 3\n'
        'if not "%~9"=="%HERMES_TEST_HEAD%" exit /b 3\n'
        'if not exist "%~7" exit /b 3\n'
        'if defined HERMES_TEST_SYNCED_FILE if /i "%~7"=="%HERMES_TEST_SYNCED_FILE%" exit /b 3\n'
        'echo {"status":"verified"}\n',
        encoding="utf-8",
    )
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_HEAD"] = head

    def bootstrap(commit: str, *args: str) -> str:
        completed = subprocess.run(
            _bootstrap_command(
                powershell, checkout, control, config, commit, tmp_path, *args, point=point
            ),
            capture_output=True,
            text=True,
            env=environment,
            timeout=45,
        )
        assert not (tmp_path / "target").exists()
        assert not list(root.iterdir())
        assert point.read_bytes() == original
        payload = json.loads(completed.stdout)
        if completed.returncode == 0:
            assert payload["status"] == "verified"
            return "verified"
        assert completed.returncode == 2
        return payload["failure_substage"]

    assert bootstrap(head, *stage, *expected) == "verified"
    assert bootstrap(head) == "source-stage"
    assert bootstrap(head, *stage) == "source-stage"
    assert bootstrap(head, *stage, "-RecoveryPointSha256", head) == "source-stage"
    assert bootstrap(head, *stage, "-RecoveryPointSha256", "0" * 64) == "source-stage"
    assert bootstrap("0" * 40, *stage, *expected) == "bootstrap-wrapper"
    del environment["HERMES_TEST_SYNCED_FILE"]
    assert bootstrap(head, *expected) == "source-stage"
    assert bootstrap(head) == "verified"


_BOOTSTRAP_LISTENER_CHILD = """
import os
import socket
import sys
import time
from pathlib import Path

listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen(1)
Path(sys.argv[1]).write_text(
    f"{os.getpid()}:{listener.getsockname()[1]}", encoding="utf-8"
)
time.sleep(120)
"""


def _write_hanging_fake_uv(tmp_path: Path) -> tuple[Path, Path, Path]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    child_script = tmp_path / "bootstrap-listener-child.py"
    child_script.write_text(_BOOTSTRAP_LISTENER_CHILD, encoding="utf-8")
    marker = tmp_path / "owned-bootstrap-child.txt"
    (fake_bin / "uv.cmd").write_text(
        "@echo off\n"
        'start "" /b "%HERMES_TEST_PYTHON%" '
        '"%HERMES_TEST_CHILD_SCRIPT%" "%HERMES_TEST_CHILD_MARKER%"\n'
        ":wait\n"
        "ping -n 2 127.0.0.1 >nul\n"
        "goto wait\n",
        encoding="utf-8",
    )
    return fake_bin, child_script, marker


def _process_is_alive(process_id: int) -> bool:
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, process_id)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            return bool(
                kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                and int(exit_code.value) == 259
            )
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def _read_listener_marker(marker: Path) -> tuple[int, int]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            process_id, port = marker.read_text(encoding="utf-8").split(":", 1)
            return int(process_id), int(port)
        except (FileNotFoundError, ValueError):
            pass
        time.sleep(0.05)
    pytest.fail("listener marker was not written completely")


def _wait_process_gone(process_id: int) -> None:
    deadline = time.monotonic() + 10
    while _process_is_alive(process_id) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _process_is_alive(process_id)


def _assert_listener_unavailable(port: int) -> None:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        assert probe.connect_ex(("127.0.0.1", port)) != 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap contract")
def test_bootstrap_neutralizes_external_uv_project_environment_before_first_uv_run(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    external_environment = tmp_path / "stable-external-env"
    external_environment.mkdir()
    marker = external_environment / "unchanged.txt"
    marker.write_text("preserve", encoding="utf-8")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    capture = tmp_path / "captured-environment.txt"
    (fake_bin / "uv.cmd").write_text(
        "@echo off\n"
        '> "%HERMES_TEST_CAPTURE%" echo %UV_PROJECT_ENVIRONMENT%\n'
        '>> "%HERMES_TEST_CAPTURE%" echo %UV_LINK_MODE%\n'
        ">&2 echo synthetic uv bootstrap diagnostic\n"
        'echo {"status":"synthetic"}\n'
        "exit /b 0\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_CAPTURE"] = str(capture)
    environment["UV_PROJECT_ENVIRONMENT"] = str(external_environment)
    environment["HERMES_RECOVERY_BOOTSTRAP_OWNERSHIP_TOKEN"] = "f" * 64
    completed = subprocess.run(
        _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    captured = capture.read_text(encoding="utf-8").splitlines()
    assert Path(captured[0]) == checkout / "backend" / ".venv"
    assert captured[1] == "copy"
    assert marker.read_text(encoding="utf-8") == "preserve"
    assert "synthetic uv bootstrap diagnostic" not in completed.stdout
    assert "synthetic uv bootstrap diagnostic" not in completed.stderr

    (fake_bin / "uv.cmd").write_text(
        "@echo off\n>&2 echo owner-private-bootstrap-path\nexit /b 7\n",
        encoding="utf-8",
    )
    failed = subprocess.run(
        completed.args,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )
    assert failed.returncode == 2
    assert json.loads(failed.stdout)["failure_stage"] == "bootstrap"
    assert "owner-private-bootstrap-path" not in failed.stdout
    assert "owner-private-bootstrap-path" not in failed.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap contract")
def test_forbidden_development_checkout_is_rejected_before_uv(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(
        tmp_path, detached=False
    )
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    invoked = tmp_path / "uv-invoked.txt"
    (fake_bin / "uv.cmd").write_text(
        '@echo off\n> "%HERMES_TEST_UV_INVOKED%" echo invoked\n'
        'echo {"status":"unexpected"}\nexit /b 0\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_UV_INVOKED"] = str(invoked)

    completed = subprocess.run(
        _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout)["failure_stage"] == "bootstrap"
    assert not invoked.exists()
    assert not (checkout / "backend" / ".venv").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap contract")
def test_forbidden_stable_checkout_is_rejected_before_uv(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    document = json.loads(runtime_config.read_text(encoding="utf-8"))
    stable_paths = {
        "checkout": str(checkout),
        "data_dir": str(checkout / "stable-data"),
        "database": str(checkout / "stable-data" / "finance.db"),
    }
    document["canonical_production"].update(stable_paths)
    document["profiles"][0].update(stable_paths)
    runtime_config.write_text(json.dumps(document), encoding="utf-8")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    invoked = tmp_path / "uv-invoked.txt"
    (fake_bin / "uv.cmd").write_text(
        '@echo off\n> "%HERMES_TEST_UV_INVOKED%" echo invoked\n'
        'echo {"status":"unexpected"}\nexit /b 0\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_UV_INVOKED"] = str(invoked)

    completed = subprocess.run(
        _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout)["failure_stage"] == "bootstrap"
    assert not invoked.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap ownership contract")
def test_direct_owned_bootstrap_with_forged_token_never_invokes_uv(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    invoked = tmp_path / "uv-invoked.txt"
    (fake_bin / "uv.cmd").write_text(
        '@echo off\n> "%HERMES_TEST_UV_INVOKED%" echo invoked\n'
        'echo {"status":"unexpected"}\nexit /b 0\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_UV_INVOKED"] = str(invoked)
    environment["HERMES_RECOVERY_BOOTSTRAP_OWNERSHIP_TOKEN"] = "a" * 64
    command = _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path)
    command.append("-OwnedBootstrap")

    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout)["failure_stage"] == "bootstrap"
    assert not invoked.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap contract")
def test_bootstrap_rejects_hardlinked_output_before_uv(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    boundary = checkout / "backend" / ".venv"
    boundary.mkdir()
    external = tmp_path / "external-generated-output"
    external.write_text("preserve", encoding="utf-8")
    try:
        os.link(external, boundary / "generated.py")
    except OSError:
        pytest.skip("hard-link creation is unavailable")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    invoked = tmp_path / "uv-invoked.txt"
    (fake_bin / "uv.cmd").write_text(
        '@echo off\n> "%HERMES_TEST_UV_INVOKED%" echo invoked\n'
        'echo {"status":"unexpected"}\nexit /b 0\n',
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_UV_INVOKED"] = str(invoked)

    completed = subprocess.run(
        _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout)["failure_stage"] == "bootstrap"
    assert not invoked.exists()
    assert external.read_text(encoding="utf-8") == "preserve"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap contract")
def test_bootstrap_guard_blocks_junction_inserted_after_validation(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    external = tmp_path / "external-prepare-output"
    external.mkdir()
    marker = external / "unchanged.txt"
    marker.write_text("preserve", encoding="utf-8")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    moved = tmp_path / "moved-venv"
    (fake_bin / "uv.cmd").write_text(
        "@echo off\n"
        'move "%UV_PROJECT_ENVIRONMENT%" "%HERMES_TEST_MOVED_VENV%" >nul 2>&1\n'
        "if errorlevel 1 goto safe\n"
        'mklink /J "%UV_PROJECT_ENVIRONMENT%" "%HERMES_TEST_EXTERNAL%" >nul 2>&1\n'
        '> "%UV_PROJECT_ENVIRONMENT%\\unexpected.txt" echo redirected\n'
        ":safe\n"
        'echo {"status":"synthetic"}\n'
        "exit /b 0\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_MOVED_VENV"] = str(moved)
    environment["HERMES_TEST_EXTERNAL"] = str(external)

    completed = subprocess.run(
        _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert marker.read_text(encoding="utf-8") == "preserve"
    assert not (external / "unexpected.txt").exists()
    assert (checkout / "backend" / ".venv").is_dir()
    assert not moved.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap ownership contract")
def test_outer_bootstrap_timeout_cleans_owned_tree_but_not_unrelated_listener(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    fake_bin, child_script, owned_marker = _write_hanging_fake_uv(tmp_path)
    unrelated_marker = tmp_path / "unrelated-listener.txt"
    unrelated = subprocess.Popen(
        [sys.executable, "-c", _BOOTSTRAP_LISTENER_CHILD, str(unrelated_marker)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    unrelated_id, unrelated_port = _read_listener_marker(unrelated_marker)
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_PYTHON"] = sys.executable
    environment["HERMES_TEST_CHILD_SCRIPT"] = str(child_script)
    environment["HERMES_TEST_CHILD_MARKER"] = str(owned_marker)
    try:
        completed = subprocess.run(
            _bootstrap_command(
                powershell,
                checkout,
                control,
                runtime_config,
                head,
                tmp_path,
                "-BootstrapTimeoutSeconds",
                "12",
            ),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=environment,
            timeout=45,
        )

        assert completed.returncode == 2
        assert json.loads(completed.stdout)["failure_stage"] == "bootstrap-timeout"
        owned_id, owned_port = _read_listener_marker(owned_marker)
        _wait_process_gone(owned_id)
        _assert_listener_unavailable(owned_port)
        assert unrelated.poll() is None
        assert _process_is_alive(unrelated_id)
        with socket.socket() as probe:
            probe.settimeout(0.5)
            assert probe.connect_ex(("127.0.0.1", unrelated_port)) == 0
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap ownership contract")
def test_outer_bootstrap_wrapper_death_closes_owned_job(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    fake_bin, child_script, owned_marker = _write_hanging_fake_uv(tmp_path)
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]
    environment["HERMES_TEST_PYTHON"] = sys.executable
    environment["HERMES_TEST_CHILD_SCRIPT"] = str(child_script)
    environment["HERMES_TEST_CHILD_MARKER"] = str(owned_marker)
    wrapper = subprocess.Popen(
        _bootstrap_command(powershell, checkout, control, runtime_config, head, tmp_path),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=environment,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        owned_id, owned_port = _read_listener_marker(owned_marker)
        wrapper.kill()
        wrapper.communicate(timeout=15)
        _wait_process_gone(owned_id)
        _assert_listener_unavailable(owned_port)
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.communicate(timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bootstrap ownership contract")
def test_outer_bootstrap_cleanup_failure_is_explicit(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    (fake_bin / "uv.cmd").write_text(
        '@echo off\necho {"status":"synthetic"}\nexit /b 0\n', encoding="utf-8"
    )
    environment = os.environ.copy()
    environment["PATH"] = str(fake_bin) + os.pathsep + environment["PATH"]

    completed = subprocess.run(
        _bootstrap_command(
            powershell,
            checkout,
            control,
            runtime_config,
            head,
            tmp_path,
            "-TestForceBootstrapCleanupFailure",
        ),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=30,
    )

    assert completed.returncode == 2
    assert json.loads(completed.stdout)["failure_stage"] == "bootstrap-cleanup"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junction contract")
@pytest.mark.parametrize(
    "relative_boundary",
    [Path("backend/.venv"), Path("frontend/node_modules"), Path("frontend/dist")],
)
def test_bootstrap_rejects_mutable_output_junction_without_touching_external_tree(
    tmp_path: Path,
    relative_boundary: Path,
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    checkout, control, runtime_config, head = _synthetic_bootstrap_checkout(tmp_path)
    external = tmp_path / (relative_boundary.name + "-external")
    external.mkdir()
    marker = external / "unchanged.txt"
    marker.write_text("preserve", encoding="utf-8")
    linked = checkout / relative_boundary
    if not _make_directory_link(linked, external):
        pytest.skip("directory junction creation is unavailable")

    completed = subprocess.run(
        _bootstrap_command(
            powershell,
            checkout,
            control,
            runtime_config,
            head,
            tmp_path,
            "-BootstrapOnly",
        ),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )

    assert completed.returncode == 2
    payload = json.loads(completed.stdout.strip())
    assert payload["status"] == "action_required"
    assert payload["failure_stage"] == "bootstrap"
    assert marker.read_text(encoding="utf-8") == "preserve"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX venv link contract")
def test_prepare_boundary_accepts_only_safe_posix_venv_links(tmp_path: Path) -> None:
    boundary = tmp_path / ".venv"
    library = boundary / "lib"
    binaries = boundary / "bin"
    library.mkdir(parents=True)
    binaries.mkdir()
    (library / "module.py").write_text("synthetic\n", encoding="utf-8")
    (boundary / "lib64").symlink_to(library, target_is_directory=True)
    interpreter = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    (binaries / "python3").symlink_to(interpreter)

    recovery_rehearsal._assert_prepare_output_boundary(boundary, directory=True)

    external = tmp_path / "external-package-tree"
    external.mkdir()
    (external / "unchanged.txt").write_text("preserve", encoding="utf-8")
    (library / "external-alias").symlink_to(external, target_is_directory=True)

    with pytest.raises(RecoveryRehearsalError, match="linked directory"):
        recovery_rehearsal._assert_prepare_output_boundary(boundary, directory=True)
    assert (external / "unchanged.txt").read_text(encoding="utf-8") == "preserve"


def test_prepare_boundary_rejects_hardlinked_generated_output(tmp_path: Path) -> None:
    boundary = tmp_path / "node_modules"
    boundary.mkdir()
    external = tmp_path / "external-generated-file"
    external.write_text("preserve", encoding="utf-8")
    linked = boundary / "generated.js"
    try:
        os.link(external, linked)
    except OSError:
        pytest.skip("hard-link creation is unavailable")

    with pytest.raises(RecoveryRehearsalError, match="linked file"):
        recovery_rehearsal._assert_prepare_output_boundary(boundary, directory=True)

    assert external.read_text(encoding="utf-8") == "preserve"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment contract")
def test_prepare_containment_blocks_late_output_junction_redirection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "recovery-checkout"
    (checkout / "backend").mkdir(parents=True)
    (checkout / "frontend").mkdir()
    proof = CheckoutProof(
        checkout=checkout,
        selected_sha="a" * 40,
        repository_key="synthetic",
        git_directory=checkout / ".git",
        common_directory=checkout / ".git",
    )
    external = tmp_path / "external-prepare-tree"
    external.mkdir()
    marker = external / "unchanged.txt"
    marker.write_text("preserve", encoding="utf-8")
    moved = checkout / "backend" / ".venv-moved"

    def attempt_redirect(*_args: object, **_kwargs: object) -> None:
        boundary = checkout / "backend" / ".venv"
        boundary.rename(moved)
        if _make_directory_link(boundary, external):
            (boundary / "unexpected.txt").write_text("redirected", encoding="utf-8")

    monkeypatch.setattr(recovery_rehearsal, "_run_runtime_script", attempt_redirect)
    monkeypatch.setattr(recovery_rehearsal, "_recheck_checkout", lambda *_a, **_k: None)

    with pytest.raises(RecoveryRehearsalError) as captured:
        recovery_rehearsal._prepare_and_validate(proof)

    assert captured.value.stage == "runtime-prepare-boundary"
    assert marker.read_text(encoding="utf-8") == "preserve"
    assert not (external / "unexpected.txt").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment contract")
def test_nested_prepare_containment_guards_do_not_share_lock_stream(tmp_path: Path) -> None:
    boundary = tmp_path / "prepared-output"
    boundary.mkdir()

    outer = recovery_rehearsal._open_directory_guard(boundary)
    inner = recovery_rehearsal._open_directory_guard(boundary)
    try:
        assert outer.containment_path != inner.containment_path
        inner.close()
        outer.assert_path_identity()
        moved = tmp_path / "moved-output"
        with pytest.raises(PermissionError):
            boundary.rename(moved)
        assert boundary.is_dir()
        assert not moved.exists()
    finally:
        inner.close()
        outer.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment contract")
def test_prepare_containment_blocks_nested_build_info_junction_redirection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "recovery-checkout"
    (checkout / "backend").mkdir(parents=True)
    frontend = checkout / "frontend"
    nested_output = frontend / "node_modules" / ".tmp"
    nested_output.mkdir(parents=True)
    shutil.copy2(REPOSITORY_ROOT / "frontend" / "tsconfig.app.json", frontend)
    configured = json.loads((frontend / "tsconfig.app.json").read_text(encoding="utf-8"))
    configured_output = Path(configured["compilerOptions"]["tsBuildInfoFile"])
    assert configured_output.as_posix() == "node_modules/.tmp/tsconfig.app.tsbuildinfo"
    build_info = frontend / configured_output

    proof = CheckoutProof(
        checkout=checkout,
        selected_sha="a" * 40,
        repository_key="synthetic",
        git_directory=checkout / ".git",
        common_directory=checkout / ".git",
    )
    foreign = tmp_path / "foreign-build-output"
    (foreign / "nested").mkdir(parents=True)
    (foreign / "sentinel.bin").write_bytes(b"preserve-sentinel-bytes")
    (foreign / "nested" / "unchanged.bin").write_bytes(b"preserve-tree-bytes")

    probe_target = tmp_path / "junction-probe-target"
    probe_target.mkdir()
    probe_link = tmp_path / "junction-probe"
    if not _make_directory_link(probe_link, probe_target):
        pytest.skip("directory junction creation is unavailable")
    probe_link.rmdir()

    def tree_snapshot(root: Path) -> dict[str, bytes | None]:
        return {
            str(path.relative_to(root)): None if path.is_dir() else path.read_bytes()
            for path in sorted(root.rglob("*"))
        }

    foreign_before = tree_snapshot(foreign)
    moved = frontend / "node_modules" / ".tmp-moved"
    calls: list[tuple[str, tuple[str, ...]]] = []

    def run_prepare_phase(
        _checkout: CheckoutProof,
        *,
        script_name: str,
        arguments: list[str],
        **_kwargs: object,
    ) -> None:
        calls.append((script_name, tuple(arguments)))
        if script_name == "prepare-runtime-dependencies.ps1":
            shutil.rmtree(nested_output)
            nested_output.mkdir()
            return
        if arguments[-1] == "-Validate":
            return

        try:
            nested_output.rename(moved)
        except PermissionError:
            pass
        else:
            assert _make_directory_link(nested_output, foreign)
        build_info.write_bytes(b"configured-typescript-build-info")

    monkeypatch.setattr(recovery_rehearsal, "_run_runtime_script", run_prepare_phase)
    monkeypatch.setattr(recovery_rehearsal, "_recheck_checkout", lambda *_a, **_k: None)

    recovery_rehearsal._prepare_and_validate(proof)

    assert calls == [
        (
            "prepare-runtime-dependencies.ps1",
            ("-Checkout", str(checkout), "-Prepare"),
        ),
        ("prepare-runtime.ps1", ("-Checkout", str(checkout), "-Prepare")),
        ("prepare-runtime.ps1", ("-Checkout", str(checkout), "-Validate")),
    ]
    assert tree_snapshot(foreign) == foreign_before
    assert build_info.read_bytes() == b"configured-typescript-build-info"
    assert not moved.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows listener ownership contract")
def test_port_race_rejects_unrelated_listener_and_accepts_owned_descendant(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Windows PowerShell is unavailable")
    helper = str(REPOSITORY_ROOT / "scripts" / "recovery-runtime-safety.ps1").replace("'", "''")
    probe = tmp_path / "listener-ownership-probe.ps1"
    probe.write_text(
        f". '{helper}'\n"
        "$rows = @(\n"
        "  [pscustomobject]@{ ProcessId = 100; ParentProcessId = 1 },\n"
        "  [pscustomobject]@{ ProcessId = 101; ParentProcessId = 100 },\n"
        "  [pscustomobject]@{ ProcessId = 900; ParentProcessId = 1 }\n"
        ")\n"
        "$foreign = @([pscustomobject]@{ State = 'Listen'; LocalPort = 8000; "
        "LocalAddress = '127.0.0.1'; OwningProcess = 900 })\n"
        "$owned = @([pscustomobject]@{ State = 'Listen'; LocalPort = 8000; "
        "LocalAddress = '127.0.0.1'; OwningProcess = 101 })\n"
        "$result = [ordered]@{\n"
        "  foreign = Test-HermesLoopbackListenerOwnership -RootProcessId 100 "
        "-Listeners $foreign -ProcessRows $rows\n"
        "  owned = Test-HermesLoopbackListenerOwnership -RootProcessId 100 "
        "-Listeners $owned -ProcessRows $rows\n"
        "}\n"
        "$result | ConvertTo-Json -Compress\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(probe),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )

    result = json.loads(completed.stdout)
    assert result == {"foreign": False, "owned": True}
    start_source = (REPOSITORY_ROOT / "scripts" / "start-local.ps1").read_text(encoding="utf-8-sig")
    assert '"/PID", $Process.Id' in start_source
    assert '"/PID", $listeners' not in start_source
