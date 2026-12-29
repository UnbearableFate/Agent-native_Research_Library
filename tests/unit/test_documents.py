"""Current documents point at files that exist (docs/design/old and reports are archives)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CURRENT = ("*.md", "docs/*.md", "docs/design/doing/*.md", "skills/**/*.md", "integrations/**/*.md")
LINK = re.compile(r"\[[^\]\n]*\]\((?![a-z]+:)([^)#\s]+)(?:#[^)\s]*)?\)")


def test_local_links_of_current_documents_resolve() -> None:
    links = [
        (path, target)
        for pattern in CURRENT
        for path in ROOT.glob(pattern)
        for target in LINK.findall(path.read_text(encoding="utf-8"))
    ]
    assert len(links) > 50
    missing = {f"{p.relative_to(ROOT)}: {t}" for p, t in links if not (p.parent / t).exists()}
    assert not missing
