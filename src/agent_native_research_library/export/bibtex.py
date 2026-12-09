"""BibTeX export from registry metadata only.

Entry types: arXiv preprints -> ``@misc`` (``eprint`` + ``archivePrefix``); a venue that looks
like a proceedings/conference -> ``@inproceedings``; any other venue -> ``@article``; no venue
and no arXiv id -> ``@misc``. The venue->type split is a heuristic over the registry's free-text
venue (the registry stores no item type). Only fields present in the registry are written.

Keys are the passport ``citation_key`` values (same library-wide deterministic assignment).
Papers that cannot get a key (missing title/authors/year) are skipped and reported.
"""

from __future__ import annotations

import re
from typing import Any

from agent_native_research_library.library import Library

from .model import Basis, Candidate, Selection, clean_line, evaluate, normalize_doi, valid_arxiv

_PROCEEDINGS_RE = re.compile(
    r"\b(proceedings|proc\.|conference|workshop|symposium|congress|colloquium|"
    r"neurips|nips|icml|iclr|cvpr|iccv|eccv|acl|emnlp|naacl|eacl|coling|aaai|ijcai|"
    r"kdd|sigir|sigmod|chi|uist|interspeech|icassp|aistats|colt|uai)\b",
    re.IGNORECASE,
)
_ARXIV_VENUE_RE = re.compile(r"\barxiv\b", re.IGNORECASE)

# Plain-text escapes. Braces become macros because BibTeX counts every brace character
# (even backslash-escaped ones) and an unbalanced value would break the whole file.
_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\textbraceleft{}",
    "}": r"\textbraceright{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_ESCAPE_RE = re.compile("[" + re.escape("".join(_ESCAPES)) + "]")


def escape_text(text: str) -> str:
    """Escape LaTeX-special characters. Non-ASCII text is kept as UTF-8 (biber/xelatex/utf8)."""
    return _ESCAPE_RE.sub(lambda m: _ESCAPES[m.group(0)], clean_line(text) or "")


def protect_title(title: str) -> str:
    """Escape, then brace capitalised words (acronyms, camelCase, proper nouns).

    The very first word keeps ordinary sentence capitalisation (only braced when it has an
    internal capital, e.g. ``BERT``). Everything else containing an upper-case letter is braced.
    """
    toks: list[tuple[str, bool]] = []
    for i, raw in enumerate((clean_line(title) or "").split(" ")):
        letters = [c for c in raw if c.isalpha()]
        internal_caps = any(c.isupper() for c in letters[1:])
        capitalised = bool(letters) and letters[0].isupper() and i > 0
        toks.append((escape_text(raw), internal_caps or capitalised))
    out: list[str] = []
    run: list[str] = []
    for tok, protected in [*toks, ("", False)]:
        if protected:
            run.append(tok)
            continue
        if run:
            out.append("{" + " ".join(run) + "}")
            run = []
        if tok:
            out.append(tok)
    return " ".join(out)


def _verbatim(value: str) -> str:
    """For ``doi``/``url`` (read by hyperref/url): keep as is, percent-encode what breaks BibTeX."""
    return "".join(
        {"{": "%7B", "}": "%7D", "\\": "%5C", '"': "%22", " ": "%20"}.get(c, c)
        for c in value
        if c.isprintable()
    )


def format_author(name: dict[str, str]) -> str:
    if "literal" in name:
        return "{" + escape_text(name["literal"]) + "}"
    family = escape_text(name["family"])
    given = escape_text(name.get("given", ""))
    suffix = escape_text(name.get("suffix", ""))
    if suffix:
        return f"{family}, {suffix}, {given}" if given else f"{family}, {suffix}"
    return f"{family}, {given}" if given else family


def entry_type(venue: str | None, has_arxiv: bool) -> str:
    if has_arxiv and (not venue or _ARXIV_VENUE_RE.search(venue)):
        return "misc"
    if venue:
        return "inproceedings" if _PROCEEDINGS_RE.search(venue) else "article"
    return "misc"


def bibtex_entry(paper: dict[str, Any], basis: Basis, key: str) -> str:
    ids: dict[str, list[str]] = paper.get("identifiers") or {}
    arxiv = valid_arxiv(ids["arxiv"][0]) if ids.get("arxiv") else None
    venue = clean_line(paper.get("venue"))
    etype = entry_type(venue, arxiv is not None)
    fields: list[tuple[str, str]] = [
        ("author", " and ".join(format_author(a) for a in basis.authors)),
        ("title", protect_title(basis.title or "")),
        ("year", str(basis.year)),
    ]
    if venue and etype == "article":
        fields.append(("journal", escape_text(venue)))
    elif venue and etype == "inproceedings":
        fields.append(("booktitle", escape_text(venue)))
    elif venue and etype == "misc" and not _ARXIV_VENUE_RE.search(venue):
        fields.append(("howpublished", escape_text(venue)))
    doi = normalize_doi(ids["doi"][0]) if ids.get("doi") else None
    if doi:
        fields.append(("doi", _verbatim(doi)))
    if arxiv:
        fields.append(("eprint", _verbatim(arxiv)))
        fields.append(("archivePrefix", "arXiv"))
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields)
    return f"@{etype}{{{key},\n{body}\n}}\n"


def render_bibtex(
    lib: Library, sel: Selection, keys: dict[str, str]
) -> tuple[str, list[dict[str, Any]]]:
    """Return (``.bib`` text sorted by key, skipped papers with reasons)."""
    del lib  # registry metadata is already on the candidates
    entries: list[tuple[str, str]] = []
    skipped: list[dict[str, Any]] = []
    cand: Candidate
    for cand in sel.candidates:
        paper = cand.paper
        basis = evaluate(paper.get("title"), paper.get("authors") or [], paper.get("year"))
        key = keys.get(cand.paper_id)
        if not basis.eligible or key is None:
            skipped.append(
                {
                    "paper_id": cand.paper_id,
                    "reason": basis.reason or "adapter_error",
                    "missing_fields": basis.missing,
                }
            )
            continue
        entries.append((key, bibtex_entry(paper, basis, key)))
    entries.sort()
    return "\n".join(e for _, e in entries), skipped
