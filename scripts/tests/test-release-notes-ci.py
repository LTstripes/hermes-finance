"""Synthetic tests for release-note and prepared-package CI boundaries."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci_paths import AREAS, classify_repo, main_push_mode, release_notes_only_path
from prepare_release_version import prepare as prepare_release_version
from release_notes_ci import (
    release_notes_fast_path_ok,
    validate_release_notes,
    verify_release_notes_candidate,
)


CURRENT = "1.29.4"
TARGET = "1.30.0"
NOTES = f"docs/release-notes-{TARGET}.md"
RETAINED = {
    "privacy": "success",
    "visual-audit-paths": "success",
    "release-notes-verification": "success",
}
OMITTED = {
    "backend-quality": "skipped",
    "backend-tests": "skipped",
    "backend-timezone-windows": "skipped",
    "frontend": "skipped",
    "g04-browser": "skipped",
    "visual-audit": "skipped",
    "release-safety": "skipped",
    "release-runtime-safety": "skipped",
    "windows-production-smoke": "skipped",
}


class ReleaseNotesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self._write("backend/pyproject.toml", f'[project]\nname = "hermes-finance"\nversion = "{CURRENT}"\n')
        self._write("backend/uv.lock", f'[[package]]\nname = "hermes-finance"\nversion = "{CURRENT}"\n')
        self._write("backend/src/hermes_finance/__init__.py", f'__version__ = "{CURRENT}"\n')
        self._write("frontend/package.json", json.dumps({"version": CURRENT}))
        self._write(
            "frontend/package-lock.json",
            json.dumps({"version": CURRENT, "packages": {"": {"version": CURRENT}}}),
        )
        self._write(NOTES, f"# Finance {TARGET}\n\n## Changes\n\nSynthetic release notes.\n")
        self._git("init", "-b", "main")
        self._git("config", "user.email", "release-notes@example.com")
        self._git("config", "user.name", "release-notes-synthetic")
        self._git("add", ".")
        self._git("commit", "-m", "synthetic base")
        self.base = self._git("rev-parse", "HEAD")
        self._write(NOTES, f"# Finance {TARGET}\n\n## Changes\n\nRevised synthetic notes.\n")
        self._git("add", NOTES)
        self._git("commit", "-m", "synthetic notes edit")
        self.head = self._git("rev-parse", "HEAD")

    def _write(self, relative: str, content: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(self.root), *args], stderr=subprocess.PIPE, text=True
        ).strip()

    def test_current_identity_and_matching_future_note_are_verified(self) -> None:
        self.assertEqual(validate_release_notes(self.root, NOTES), TARGET)
        self.assertEqual(verify_release_notes_candidate(self.root, self.base, self.head, NOTES), TARGET)
        jobs = {**RETAINED, **OMITTED}
        self.assertTrue(
            release_notes_fast_path_ok(self.root, self.base, self.head, NOTES, jobs)
        )

    def test_identity_mismatch_or_wrong_heading_refuses_fast_path(self) -> None:
        self._write("frontend/package.json", json.dumps({"version": "1.29.3"}))
        with self.assertRaisesRegex(ValueError, "identit"):
            verify_release_notes_candidate(self.root, self.base, self.head, NOTES)
        self.assertFalse(release_notes_fast_path_ok(self.root, self.base, self.head, NOTES, {
            **RETAINED, **OMITTED, "release-notes-verification": "failure"
        }))
        self._write("frontend/package.json", json.dumps({"version": CURRENT}))
        self._write(NOTES, "# Finance 1.30.1\n\nSynthetic mismatch.\n")
        with self.assertRaisesRegex(ValueError, "heading"):
            validate_release_notes(self.root, NOTES)

    def test_versioned_path_accepts_only_canonical_ascii_stable_versions(self) -> None:
        from ci_paths import release_notes_only_path

        for index, path in enumerate((
            "docs/release-notes-01.30.0.md",
            "docs/release-notes-1.030.0.md",
            "docs/release-notes-١.30.0.md",
        )):
            self._git("checkout", "-B", f"noncanonical-{index}", self.base)
            self._write(path, "Synthetic note.\n")
            self._git("add", path)
            self._git("commit", "-m", "synthetic noncanonical note name")
            head = self._git("rev-parse", "HEAD")
            self.assertIsNone(release_notes_only_path(self.root, self.base, head))
            with self.assertRaisesRegex(ValueError, "outside the accepted"):
                validate_release_notes(self.root, path)

    def test_prepare_release_diff_is_exact_and_keeps_full_pr_coverage(self) -> None:
        target = "1.31.1"
        expected = [
            "backend/pyproject.toml",
            "backend/uv.lock",
            "backend/src/hermes_finance/__init__.py",
            "frontend/package.json",
            "frontend/package-lock.json",
            f"docs/release-notes-{target}.md",
        ]
        prep_base = self._git("rev-parse", "HEAD")

        self.assertEqual(prepare_release_version(self.root, target), expected)
        raw_status = subprocess.check_output(
            ["git", "-C", str(self.root), "status", "--porcelain=v1", "--untracked-files=all"],
            stderr=subprocess.PIPE,
            text=True,
        )
        status_paths = {line[3:] for line in raw_status.splitlines()}
        self.assertEqual(status_paths, set(expected))
        self.assertEqual(
            (self.root / expected[-1]).read_text(encoding="utf-8").splitlines()[0],
            f"# Finance {target}",
        )

        self._git("add", *expected)
        self._git("commit", "-m", "synthetic prepared release package")
        prep_head = self._git("rev-parse", "HEAD")
        self.assertEqual(
            set(self._git("diff", "--name-only", f"{prep_base}..{prep_head}").splitlines()),
            set(expected),
        )
        self.assertIsNone(release_notes_only_path(self.root, prep_base, prep_head))
        self.assertEqual(classify_repo(self.root, prep_base, prep_head), frozenset(AREAS))
        self.assertEqual(main_push_mode(self.root, prep_base, prep_head), "full")

        self._write("CHANGELOG.md", "Unexpected extra package file.\n")
        self._git("add", "CHANGELOG.md")
        self._git("commit", "-m", "synthetic unexpected release file")
        extra_head = self._git("rev-parse", "HEAD")
        self.assertIsNone(release_notes_only_path(self.root, prep_base, extra_head))
        self.assertEqual(classify_repo(self.root, prep_base, extra_head), frozenset(AREAS))

    def test_missing_failed_or_unexpectedly_skipped_evidence_refuses(self) -> None:
        jobs = {**RETAINED, **OMITTED}
        self.assertFalse(
            release_notes_fast_path_ok(
                self.root, self.base, self.head, NOTES, {k: v for k, v in jobs.items() if k != "privacy"}
            )
        )
        self.assertFalse(
            release_notes_fast_path_ok(
                self.root,
                self.base,
                self.head,
                NOTES,
                {**RETAINED, **OMITTED, "release-notes-verification": "skipped"},
            )
        )
        self.assertFalse(
            release_notes_fast_path_ok(
                self.root,
                self.base,
                self.head,
                NOTES,
                {**jobs, "release-runtime-safety": "success"},
            )
        )
        self.assertFalse(
            release_notes_fast_path_ok(
                self.root, self.base, self.head, NOTES, {**jobs, "privacy": "failure"}
            )
        )

    def test_mixed_or_renamed_diff_is_not_a_release_notes_fast_path(self) -> None:
        self._write("CHANGELOG.md", "Other package prose.\n")
        self._git("add", "CHANGELOG.md")
        self._git("commit", "-m", "synthetic mixed diff")
        mixed = self._git("rev-parse", "HEAD")
        self.assertFalse(
            release_notes_fast_path_ok(
                self.root, self.base, mixed, NOTES, {**RETAINED, **OMITTED}
            )
        )


if __name__ == "__main__":
    unittest.main()
