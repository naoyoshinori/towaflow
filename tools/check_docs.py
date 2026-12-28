"""Check local Markdown links, heading anchors, and active documentation terminology."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

ROOT_FILES = (Path("README.md"), Path("CONTRIBUTING.md"), Path("SECURITY.md"))
ACTIVE_DOC_EXCLUDES: set[Path] = set()
LINK_RE = re.compile(r"\[[^]]*\]\(([^)]+)\)")
FORBIDDEN_RE = re.compile(r"\b(?:old API|old CLI|pre-v1)\b", re.IGNORECASE)
JAPANESE_RE = re.compile(r"[\u3001\u3002\u3040-\u30ff\u3400-\u9fff]")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"})


def markdown_files(root: Path = Path(".")) -> list[Path]:
    docs_dir = root / "docs"
    doc_files = sorted(docs_dir.rglob("*.md")) if docs_dir.is_dir() else []
    root_files = [root / path for path in ROOT_FILES if (root / path).exists()]
    return [*root_files, *doc_files]


def _slugify(heading: str) -> str:
    text = re.sub(r"\s+#+$", "", heading.strip())
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"[^\w\s-]", "", text.strip().lower()).replace(" ", "-")


def _headings(text: str) -> set[str]:
    """Return GitHub-style heading anchors for a Markdown document, ignoring fenced code blocks."""
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    fence: str | None = None
    for line in text.splitlines():
        fence_match = FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker[0]
            elif marker[0] == fence:
                fence = None
            continue
        if fence is not None:
            continue
        heading_match = HEADING_RE.match(line)
        if not heading_match:
            continue
        base = _slugify(heading_match.group(1))
        if not base:
            continue
        seen = counts.get(base, 0)
        counts[base] = seen + 1
        anchors.add(base if seen == 0 else f"{base}-{seen}")
    return anchors


def failures(root: Path | None = None) -> list[str]:
    base = (root or Path.cwd()).resolve()
    files = markdown_files(base)
    texts = {path.resolve(): path.read_text(encoding="utf-8") for path in files}
    anchors_by_file = {resolved: _headings(text) for resolved, text in texts.items()}
    problems: list[str] = []
    referenced_targets: set[Path] = set()
    for path in files:
        resolved_path = path.resolve()
        rel = path.relative_to(base)
        text = texts[resolved_path]
        for raw in LINK_RE.findall(text):
            destination = raw.split(maxsplit=1)[0].strip("<>")
            if destination.startswith(("http://", "https://", "mailto:")):
                continue
            target_part, has_fragment, fragment = destination.partition("#")
            target_clean = unquote(target_part.split("?", 1)[0])
            if not target_clean and not has_fragment:
                continue
            resolved_target = (resolved_path.parent / target_clean).resolve() if target_clean else resolved_path
            if target_clean and resolved_target.is_relative_to(base):
                if not resolved_target.exists():
                    problems.append(f"{rel}: missing local link target {destination}")
                    continue
                referenced_targets.add(resolved_target)
            if has_fragment and fragment:
                target_anchors = anchors_by_file.get(resolved_target)
                if target_anchors is None and resolved_target.is_file() and resolved_target.suffix == ".md":
                    target_anchors = _headings(resolved_target.read_text(encoding="utf-8"))
                    anchors_by_file[resolved_target] = target_anchors
                if target_anchors is not None and unquote(fragment).lower() not in target_anchors:
                    problems.append(f"{rel}: missing anchor {destination}")
        if rel not in ACTIVE_DOC_EXCLUDES:
            for match in JAPANESE_RE.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"{rel}:{line}: Japanese text in English documentation")
            for match in FORBIDDEN_RE.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"{rel}:{line}: retired terminology {match.group(0)!r}")
    img_dir = base / "docs" / "img"
    if img_dir.is_dir():
        for img in sorted(img_dir.rglob("*")):
            if img.is_file() and img.suffix.lower() in IMAGE_SUFFIXES and img.resolve() not in referenced_targets:
                problems.append(f"{img.relative_to(base)}: unused image not referenced by any documentation file")
    return problems


def main() -> int:
    problems = failures()
    if problems:
        print("\n".join(problems))
        return 1
    print("Documentation checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
