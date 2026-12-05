"""Read-only Stable-to-target Alembic transition proof for OPS02."""

from __future__ import annotations

import argparse
import ast
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any


def _git_bytes(repository: Path, *arguments: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        timeout=30,
    )
    return completed.stdout


def _migration_tree(repository: Path, commit: str) -> tuple[dict[str, bytes], set[str]]:
    listing = _git_bytes(
        repository,
        "ls-tree",
        "-rz",
        "--name-only",
        commit,
        "--",
        "backend/migrations/versions",
    )
    files: dict[str, bytes] = {}
    for raw_path in listing.split(b"\0"):
        if not raw_path or not raw_path.endswith(b".py") or raw_path.endswith(b"/__init__.py"):
            continue
        relative = raw_path.decode("utf-8", errors="strict")
        files[relative] = _git_bytes(repository, "show", f"{commit}:{relative}")
    if not files:
        raise ValueError("migration tree is empty")

    revisions: dict[str, tuple[str, ...]] = {}
    for relative, source in files.items():
        module = ast.parse(source.decode("utf-8", errors="strict"), filename=relative)
        values: dict[str, Any] = {}
        for node in module.body:
            if isinstance(node, ast.Assign):
                if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    name = node.targets[0].id
                    if name in {"revision", "down_revision", "depends_on"}:
                        values[name] = ast.literal_eval(node.value)
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id in {"revision", "down_revision", "depends_on"}
                and node.value is not None
            ):
                values[node.target.id] = ast.literal_eval(node.value)
        revision = values.get("revision")
        down_revision = values.get("down_revision")
        depends_on = values.get("depends_on")
        if depends_on is not None:
            raise ValueError("migration dependency is unsupported")
        if not isinstance(revision, str) or not revision:
            raise ValueError("migration revision is unresolved")
        if down_revision is None:
            parents: tuple[str, ...] = ()
        elif isinstance(down_revision, str) and down_revision:
            parents = (down_revision,)
        elif isinstance(down_revision, (tuple, list)) and all(
            isinstance(value, str) and value for value in down_revision
        ):
            parents = tuple(down_revision)
        else:
            raise ValueError("migration parent is unresolved")
        if revision in revisions:
            raise ValueError("duplicate migration revision")
        revisions[revision] = parents

    known = set(revisions)
    if any(parent not in known for parents in revisions.values() for parent in parents):
        raise ValueError("migration parent is unresolved")
    referenced = {parent for parents in revisions.values() for parent in parents}
    heads = known - referenced
    if len(heads) != 1:
        raise ValueError("target migration graph is ambiguous")
    return files, heads


def _database_revisions(database: Path) -> set[str]:
    uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        connection.execute("PRAGMA query_only=ON")
        rows = connection.execute(
            "SELECT version_num FROM alembic_version ORDER BY version_num"
        ).fetchall()
    finally:
        connection.close()
    revisions = {row[0] for row in rows}
    if not revisions or any(not isinstance(value, str) or not value for value in revisions):
        raise ValueError("current database revision is unresolved")
    return revisions


def _proof(repository: Path, database: Path, current: str, target: str) -> dict[str, Any]:
    try:
        current_files, current_heads = _migration_tree(repository, current)
        target_files, target_heads = _migration_tree(repository, target)
        database_heads = _database_revisions(database)
        if len(database_heads) != 1 or not database_heads.issubset(current_heads):
            raise ValueError("current database revision is not a single current-code head")
        metadata_unchanged = current_files == target_files
        heads_differ = database_heads != target_heads
        transition_required = heads_differ or not metadata_unchanged
        reason = (
            "revision_heads_differ"
            if heads_differ
            else "migration_metadata_changed"
            if not metadata_unchanged
            else None
        )
        return {
            "schema_transition_required": transition_required,
            "schema_proof": "exact",
            "schema_transition_reason": reason,
            "migration_metadata_unchanged": metadata_unchanged,
            "current_schema_heads": sorted(database_heads),
            "target_schema_heads": sorted(target_heads),
        }
    except Exception:  # noqa: BLE001 - unknown schema proof must require O4.
        return {
            "schema_transition_required": True,
            "schema_proof": "unresolved",
            "schema_transition_reason": "unresolved",
            "migration_metadata_unchanged": False,
            "current_schema_heads": [],
            "target_schema_heads": [],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--current-commit", required=True)
    parser.add_argument("--target-commit", required=True)
    args = parser.parse_args(argv)
    if any(
        len(value) != 40 or any(character not in "0123456789abcdef" for character in value)
        for value in (args.current_commit, args.target_commit)
    ):
        result = {
            "schema_transition_required": True,
            "schema_proof": "unresolved",
            "schema_transition_reason": "unresolved",
            "migration_metadata_unchanged": False,
            "current_schema_heads": [],
            "target_schema_heads": [],
        }
    else:
        result = _proof(
            args.repository.resolve(),
            args.database.resolve(),
            args.current_commit,
            args.target_commit,
        )
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
