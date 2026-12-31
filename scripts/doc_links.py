from __future__ import annotations

import html
import posixpath
import re
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import unquote


def prose(markdown: str):
    """Skip fenced examples while keeping source line numbers."""
    fence = None
    for number, line in enumerate(markdown.splitlines(), 1):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            if (
                marker
                and marker[1].startswith(fence)
                and not line[marker.end() :].strip()
            ):
                fence = None
        elif marker:
            fence = marker[1]
        else:
            yield number, line


def anchors(lines):
    seen = Counter()
    for _, line in lines:
        yield from re.findall(
            r"""<(?:a|h[1-6])\s+(?:id|name)=["']([^"']+)""", line, re.IGNORECASE
        )
        if heading := re.match(r"^#{1,6}\s+(.+?)\s*#*$", line):
            label = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", heading[1])
            slug = (
                re.sub(r"[^\w -]", "", html.unescape(label).lower())
                .strip()
                .replace(" ", "-")
            )
            yield slug if not seen[slug] else f"{slug}-{seen[slug]}"
            seen[slug] += 1


def broken_links(files: set[str], documents: dict[str, str]):
    """Check the repository's inline links, references and explicit HTML anchors offline."""
    targets = files | {str(d) for name in files for d in PurePosixPath(name).parents}
    ids = {name: set(anchors(prose(body))) for name, body in documents.items()}
    for name, body in documents.items():
        for number, line in prose(body):
            line = re.sub(r"`[^`]*`", "", line)
            links = re.findall(r"\]\(\s*(<[^>]+>|(?:[^()\s]|\([^()]*\))+)", line)
            links += re.findall(r"^ {0,3}\[[^]]+\]:\s*(\S+)", line)
            links += re.findall(
                r"""<[a-z]+\b[^>]*?\s(?:href|src)=["']([^"']+)""", line, re.IGNORECASE
            )
            for link in links:
                if re.match(r"^(?:[\w+.-]+:|//)", link.strip("<>")):
                    continue
                path, _, fragment = link.strip("<>").partition("#")
                path = unquote(path.split("?")[0])
                target = (
                    posixpath.normpath(
                        posixpath.join(posixpath.dirname(name), path)
                    ).lstrip("/")
                    if path
                    else name
                )
                if target not in targets or (
                    fragment and target in ids and unquote(fragment) not in ids[target]
                ):
                    yield f"{name}:{number}: {link}"


def check_repository(root: Path):
    records = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    files = set()
    documents = {}
    for record in records.decode().split("\0"):
        if not record:
            continue
        mode, name = record.split("\t", 1)
        files.add(name)
        if name.lower().endswith((".md", ".mdx", ".markdown")) and mode.startswith(
            "100"
        ):
            documents[name] = (root / name).read_text(encoding="utf-8-sig")
    return list(broken_links(files, documents))
