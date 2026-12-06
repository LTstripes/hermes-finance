#!/usr/bin/env python3
"""Read-only identity and content checks for a release-notes-only PR."""

from __future__ import annotations

import argparse
import ast
import json
import re
import stat
import tomllib
from pathlib import Path

from ci_paths import release_notes_only_path
from docs_only_ci import whitespace_ok

VERSION_PATTERN = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
VERSION = re.compile(VERSION_PATTERN + r"\Z")
NOTES_PATH = re.compile(rf"docs/release-notes-({VERSION_PATTERN})\.md\Z")
RETAINED_JOBS = ("privacy", "visual-audit-paths", "release-notes-verification")
OMITTED_JOBS = (
    "backend-quality",
    "backend-tests",
    "backend-timezone-windows",
    "frontend",
    "g04-browser",
    "visual-audit",
    "release-safety",
    "release-runtime-safety",
    "windows-production-smoke",
)


def _read_plain(path: Path) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Release identity input is not a singly linked regular file")
    return path.read_bytes()


def _runtime_version(content: bytes) -> str:
    tree = ast.parse(content.decode("utf-8"))
    values = [
        node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "__version__"
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    ]
    if len(values) != 1 or VERSION.fullmatch(values[0]) is None:
        raise ValueError("Runtime version is missing or ambiguous")
    return values[0]


def validate_release_notes(root: Path, notes_path: str) -> str:
    """Require consistent released identities and one correctly named next note."""
    match = NOTES_PATH.fullmatch(notes_path)
    if match is None:
        raise ValueError("Release-notes path is outside the accepted versioned form")
    if notes_path != f"docs/release-notes-{match.group(1)}.md":
        raise ValueError("Release-notes path is not canonical")

    project_data = tomllib.loads(_read_plain(root / "backend/pyproject.toml").decode())
    project_version = project_data["project"]["version"]
    if VERSION.fullmatch(project_version) is None:
        raise ValueError("Project version is not a stable X.Y.Z identity")
    runtime = _runtime_version(_read_plain(root / "backend/src/hermes_finance/__init__.py"))
    lock = tomllib.loads(_read_plain(root / "backend/uv.lock").decode())
    packages = [item for item in lock["package"] if item.get("name") == project_data["project"]["name"]]
    frontend = json.loads(_read_plain(root / "frontend/package.json"))
    npm_lock = json.loads(_read_plain(root / "frontend/package-lock.json"))
    identities = (
        project_version,
        runtime,
        packages[0].get("version") if len(packages) == 1 else None,
        frontend.get("version"),
        npm_lock.get("version"),
        npm_lock.get("packages", {}).get("", {}).get("version"),
    )
    if len(set(identities)) != 1 or identities[0] is None:
        raise ValueError("Backend, lockfile and frontend release identities disagree")

    target = match.group(1)
    if tuple(map(int, target.split("."))) <= tuple(map(int, project_version.split("."))):
        raise ValueError("Release notes must target a version newer than the current runtime")
    note_bytes = _read_plain(root / notes_path)
    note = note_bytes.decode("utf-8")
    if "\0" in note or not note.strip():
        raise ValueError("Release notes must be non-empty UTF-8 prose")
    first = next((line.strip() for line in note.splitlines() if line.strip()), "")
    if first != f"# Finance {target}":
        raise ValueError("Release-notes heading disagrees with its versioned path")
    return target


def release_notes_fast_path_ok(
    root: Path,
    base: str,
    head: str,
    notes_path: str,
    jobs: dict[str, str],
) -> bool:
    """Accept only the exact notes-only diff with all retained jobs green."""
    if release_notes_only_path(root, base, head) != notes_path:
        return False
    if not whitespace_ok(root, base, head):
        return False
    if any(jobs.get(name) != "success" for name in RETAINED_JOBS):
        return False
    if any(jobs.get(name) != "skipped" for name in OMITTED_JOBS):
        return False
    return True


def verify_release_notes_candidate(
    root: Path, base: str, head: str, notes_path: str
) -> str:
    """Verify the exact diff and release identities independently of labels."""
    if release_notes_only_path(root, base, head) != notes_path:
        raise ValueError("Candidate is not an exact one-file release-notes diff")
    if not whitespace_ok(root, base, head):
        raise ValueError("Release-notes diff contains whitespace errors")
    return validate_release_notes(root, notes_path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path())
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--notes-path", required=True)
    parser.add_argument("--job", action="append", default=[])
    args = parser.parse_args()
    try:
        if args.verify_only:
            if not args.base or not args.head or args.job:
                raise ValueError("Exact base/head are required for verification-only mode")
            version = verify_release_notes_candidate(
                args.repo, args.base, args.head, args.notes_path
            )
            print(f"release-notes identity passed: {version}")
            return 0
        if not args.base or not args.head:
            raise ValueError("Exact base/head are required for a fast-path verdict")
        jobs: dict[str, str] = {}
        for item in args.job:
            name, separator, result = item.partition("=")
            if not separator or not name or not result or name in jobs:
                raise ValueError("Job result evidence is missing or ambiguous")
            jobs[name] = result
        if not release_notes_fast_path_ok(
            args.repo, args.base, args.head, args.notes_path, jobs
        ):
            raise ValueError("Diff, identity, whitespace or required job evidence did not pass")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        print(f"release-notes fast path failed: {error}")
        return 1
    print(f"release-notes fast-path verdict passed: {args.notes_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
