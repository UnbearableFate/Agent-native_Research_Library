"""Unit tests for identifier normalisation. Pure, no network."""

from __future__ import annotations

import pytest

from agent_native_research_library.identifiers import (
    InvalidIdentifier,
    canonical_url,
    identity_key,
    normalize_arxiv,
    normalize_doi,
    parse_identifier,
    parse_openreview,
    safe_filename_component,
    same_paper,
    version_key,
)
from agent_native_research_library.schemas import Namespace, PaperIdentifier

HEX40 = "0123456789abcdef0123456789abcdef01234567"


def pid(ns: Namespace, value: str, version: str | None = None) -> PaperIdentifier:
    return PaperIdentifier(namespace=ns, value=value, version=version)


# ---------------------------------------------------------------------------- DOI


@pytest.mark.parametrize(
    "raw",
    [
        "10.1000/xyz123",
        "  10.1000/xyz123\n",
        "doi:10.1000/xyz123",
        "DOI:10.1000/xyz123",
        "doi: 10.1000/xyz123",
        "https://doi.org/10.1000/xyz123",
        "http://doi.org/10.1000/xyz123",
        "https://dx.doi.org/10.1000/XYZ123",
        "HTTPS://DOI.ORG/10.1000/xyz123",
        "https://doi.org/10.1000%2Fxyz123",
        "10.1000/xyz123.",
        "10.1000/xyz123,",
        "10.1000/xyz123;",
        "10.1000/xyz123).",
    ],
)
def test_normalize_doi_variants(raw: str) -> None:
    assert normalize_doi(raw) == "10.1000/xyz123"


def test_normalize_doi_keeps_balanced_parentheses() -> None:
    sici = "10.1002/(SICI)1097-4571(199901)50:1<1::AID-ASI1>3.0.CO;2-1"
    assert normalize_doi(sici) == sici.lower()
    assert normalize_doi("10.1016/s0021-9258(18)00001-5") == "10.1016/s0021-9258(18)00001-5"


def test_normalize_doi_percent_decodes_once() -> None:
    assert normalize_doi("10.1000/a%2Fb") == "10.1000/a/b"
    # double-encoded stays singly decoded
    assert normalize_doi("10.1000/a%252Fb") == "10.1000/a%2fb"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "10.1/short",
        "10.12/short",
        "10.1234567890/toolongprefix",
        "11.1000/xyz",
        "10.1000/",
        "10.1000",
        "https://example.com/10.1000/xyz",
        "doi:",
        "10.1000/has space",
        "10.1000/x%00y",
        "(10.1000/xyz123)",
    ],
)
def test_normalize_doi_invalid(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        normalize_doi(raw)


# -------------------------------------------------------------------------- arXiv


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2402.12345", ("2402.12345", None)),
        ("2402.12345v2", ("2402.12345", "v2")),
        ("2402.12345V3", ("2402.12345", "v3")),
        ("1501.00001", ("1501.00001", None)),
        ("0704.0001", ("0704.0001", None)),
        ("0704.0001v10", ("0704.0001", "v10")),
        ("arXiv:2402.12345", ("2402.12345", None)),
        ("ARXIV:2402.12345v2", ("2402.12345", "v2")),
        ("arxiv: 2402.12345", ("2402.12345", None)),
        ("hep-th/9901001", ("hep-th/9901001", None)),
        ("HEP-TH/9901001v2", ("hep-th/9901001", "v2")),
        ("math.GT/0309136v3", ("math.GT/0309136", "v3")),
        ("cs/0112017", ("cs/0112017", None)),
        ("arXiv:cond-mat/0001001", ("cond-mat/0001001", None)),
        ("https://arxiv.org/abs/2402.12345", ("2402.12345", None)),
        ("https://arxiv.org/abs/2402.12345v2", ("2402.12345", "v2")),
        ("http://www.arxiv.org/abs/2402.12345v2", ("2402.12345", "v2")),
        ("https://arxiv.org/pdf/2402.12345", ("2402.12345", None)),
        ("https://arxiv.org/pdf/2402.12345.pdf", ("2402.12345", None)),
        ("https://arxiv.org/pdf/2402.12345v2.pdf", ("2402.12345", "v2")),
        ("arxiv.org/pdf/2402.12345v2.pdf", ("2402.12345", "v2")),
        ("https://export.arxiv.org/abs/2402.12345", ("2402.12345", None)),
        ("https://arxiv.org/html/2402.12345v1", ("2402.12345", "v1")),
        ("https://arxiv.org/abs/2402.12345?context=cs#frag", ("2402.12345", None)),
        ("https://arxiv.org/abs/2402.12345/", ("2402.12345", None)),
        ("https://arxiv.org/abs/hep-th/9901001", ("hep-th/9901001", None)),
        ("https://arxiv.org/pdf/math.GT/0309136v3.pdf", ("math.GT/0309136", "v3")),
        ("2402.12345.pdf", ("2402.12345", None)),
    ],
)
def test_normalize_arxiv(raw: str, expected: tuple[str, str | None]) -> None:
    assert normalize_arxiv(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "2413.12345",  # month 13
        "2400.12345",  # month 00
        "0013.0001",
        "2402.123",  # too short
        "2402.123456",  # too long
        "2402.12345v0",
        "2402.12345v",
        "hep-th/9913001",  # month 13
        "hep-th/990100",  # too short
        "notanarchive/9901001",
        "https://arxiv.org/abs/",
        "https://example.com/abs/2402.12345",
        "https://user:pw@arxiv.org/abs/2402.12345",
        "arxiv:",
        "garbage",
        "2402.12345 and more",
    ],
)
def test_normalize_arxiv_invalid(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        normalize_arxiv(raw)


def test_arxiv_doi_maps_to_arxiv() -> None:
    assert parse_identifier("10.48550/arXiv.2402.12345") == pid(Namespace.ARXIV, "2402.12345")
    assert parse_identifier("https://doi.org/10.48550/arxiv.2402.12345v2") == pid(
        Namespace.ARXIV, "2402.12345", "v2"
    )
    assert parse_identifier("doi:10.48550/ARXIV.hep-th/9901001") == pid(
        Namespace.ARXIV, "hep-th/9901001"
    )


def test_arxiv_doi_with_bad_id_is_rejected() -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier("10.48550/arXiv.2413.12345")


# ---------------------------------------------------------------------- OpenReview


def test_parse_openreview_forum_and_pdf() -> None:
    assert parse_openreview("https://openreview.net/forum?id=AbC_dEf-123") == ("AbC_dEf-123", None)
    assert parse_openreview("https://openreview.net/pdf?id=AbC_dEf-123") == ("AbC_dEf-123", None)
    assert parse_openreview("https://www.openreview.net/forum?id=XyZ9") == ("XyZ9", None)


def test_parse_openreview_ignores_note_and_referrer_keeps_case() -> None:
    url = "https://openreview.net/forum?id=aBcD&noteId=QQQ&referrer=%5BHome%5D(%2F)"
    assert parse_openreview(url) == ("aBcD", None)


def test_parse_openreview_revision() -> None:
    assert parse_openreview("https://openreview.net/pdf?id=aBcD&rev=RevX9") == ("aBcD", "RevX9")


@pytest.mark.parametrize(
    "raw",
    [
        "https://openreview.net/forum",
        "https://openreview.net/forum?id=",
        "https://openreview.net/forum?id=a&id=b",
        "https://openreview.net/group?id=ICLR.cc/2024/Conference",
        "https://example.com/forum?id=abc",
        "https://openreview.net/forum?id=bad%20id",
        "https://u:p@openreview.net/forum?id=abc",
        "openreview",
    ],
)
def test_parse_openreview_invalid(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_openreview(raw)


def test_parse_identifier_openreview() -> None:
    assert parse_identifier("https://openreview.net/forum?id=AbC123") == pid(
        Namespace.OPENREVIEW, "AbC123"
    )
    assert parse_identifier("https://openreview.net/pdf?id=AbC123&rev=R1") == pid(
        Namespace.OPENREVIEW, "AbC123", "R1"
    )
    assert parse_identifier("openreview.net/forum?id=AbC123") == pid(Namespace.OPENREVIEW, "AbC123")


def test_openreview_non_paper_page_is_plain_url() -> None:
    ident = parse_identifier("https://openreview.net/group?id=ICLR.cc/2024/Conference")
    assert ident.namespace is Namespace.URL


# --------------------------------------------------------------- S2 and OpenAlex


def test_parse_identifier_s2() -> None:
    assert parse_identifier(f"s2:{HEX40}") == pid(Namespace.S2, HEX40)
    assert parse_identifier(f"S2:{HEX40.upper()}") == pid(Namespace.S2, HEX40)
    url = f"https://www.semanticscholar.org/paper/Attention-is-All-you-Need/{HEX40.upper()}"
    assert parse_identifier(url) == pid(Namespace.S2, HEX40)
    assert parse_identifier(f"https://semanticscholar.org/paper/{HEX40}") == pid(
        Namespace.S2, HEX40
    )


@pytest.mark.parametrize("raw", ["s2:", "s2:abc", f"s2:{HEX40}0", "s2:" + "g" * 40])
def test_parse_identifier_s2_invalid(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


def test_parse_identifier_openalex() -> None:
    assert parse_identifier("W123456") == pid(Namespace.OPENALEX, "W123456")
    assert parse_identifier("w123456") == pid(Namespace.OPENALEX, "W123456")
    assert parse_identifier("https://openalex.org/W123456") == pid(Namespace.OPENALEX, "W123456")
    assert parse_identifier("https://openalex.org/works/w123456") == pid(
        Namespace.OPENALEX, "W123456"
    )
    assert parse_identifier("https://api.openalex.org/works/W123456") == pid(
        Namespace.OPENALEX, "W123456"
    )


def test_openalex_non_work_is_plain_url() -> None:
    assert parse_identifier("https://openalex.org/authors/A123").namespace is Namespace.URL


# --------------------------------------------------------------- parse_identifier


def test_parse_identifier_doi_forms() -> None:
    expected = pid(Namespace.DOI, "10.1145/3292500.3330701")
    for raw in (
        "10.1145/3292500.3330701",
        "doi:10.1145/3292500.3330701",
        "https://doi.org/10.1145/3292500.3330701",
        "https://dx.doi.org/10.1145/3292500.3330701.",
    ):
        assert parse_identifier(raw) == expected


def test_parse_identifier_arxiv_forms() -> None:
    assert parse_identifier("2402.12345v2") == pid(Namespace.ARXIV, "2402.12345", "v2")
    assert parse_identifier("arXiv:2402.12345") == pid(Namespace.ARXIV, "2402.12345")
    assert parse_identifier("https://arxiv.org/pdf/2402.12345v2.pdf") == pid(
        Namespace.ARXIV, "2402.12345", "v2"
    )
    assert parse_identifier("math.GT/0309136v3") == pid(Namespace.ARXIV, "math.GT/0309136", "v3")


def test_parse_identifier_bad_arxiv_month_is_rejected_not_url() -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier("2413.12345")


def test_parse_identifier_generic_url() -> None:
    ident = parse_identifier("HTTPS://Example.COM:443/papers/a%7Eb.pdf?utm_source=x&id=7#top")
    assert ident == pid(Namespace.URL, "https://example.com/papers/a~b.pdf?id=7")
    # arXiv listing pages are not paper identifiers
    assert parse_identifier("https://arxiv.org/list/cs.AI/recent").namespace is Namespace.URL


# ----------------------------------------------------------------- canonical_url


def test_canonical_url_basics() -> None:
    assert canonical_url("HTTP://Example.COM:80/a/b") == "http://example.com/a/b"
    assert canonical_url("https://example.com:443") == "https://example.com/"
    assert canonical_url("https://example.com:8443/x") == "https://example.com:8443/x"
    assert canonical_url("https://example.com/x#frag") == "https://example.com/x"
    assert canonical_url("https://example.com/a b") == "https://example.com/a%20b"
    assert canonical_url("https://example.com/%7euser/%2f") == "https://example.com/~user/%2F"
    assert canonical_url("https://example.com/100%") == "https://example.com/100%25"
    assert canonical_url("https://example.com/\u00e9") == "https://example.com/%C3%A9"


def test_canonical_url_idna_host() -> None:
    assert canonical_url("https://B\u00fccher.example/x") == "https://xn--bcher-kva.example/x"
    assert canonical_url("https://xn--bcher-kva.example/x") == "https://xn--bcher-kva.example/x"


def test_canonical_url_removes_only_tracking_params_and_keeps_order() -> None:
    url = "https://example.com/p?b=2&utm_source=a&a=1&UTM_Medium=m&fbclid=z&gclid=q&c=3"
    assert canonical_url(url) == "https://example.com/p?b=2&a=1&c=3"
    assert canonical_url("https://example.com/p?utm_source=a") == "https://example.com/p"
    # lookalikes are not tracking params
    assert canonical_url("https://example.com/p?utmx=1&gclid2=2") == (
        "https://example.com/p?utmx=1&gclid2=2"
    )


def test_canonical_url_ipv6() -> None:
    assert canonical_url("http://[::1]:80/x") == "http://[::1]/x"


CANONICAL_SAMPLES = [
    "https://example.com",
    "HTTPS://EXAMPLE.COM:443/Path/To/File.PDF?Q=1&utm_campaign=x#f",
    "http://example.com:8080/a%2fb%2Fc/%e4%bd%a0",
    "https://example.com/a b/c d?x=y z&k",
    "https://example.com/%",
    "https://example.com/%zz%4",
    "https://example.com/\u4f60\u597d?q=\u00e9",
    "https://B\u00fccher.example/\u00fc",
    "https://example.com/a?x=1&&y=2&",
    "https://example.com//double//slash",
    "https://example.com/p?utm_a=1&fbclid=2",
    "https://example.com/p?redirect=https://other.example/x?y=1",
    "http://[2001:DB8::1]:8080/x",
    "https://example.com/a\\b",
    "https://example.com/%41%7E%2d%5f",
]


@pytest.mark.parametrize("raw", CANONICAL_SAMPLES)
def test_canonical_url_idempotent(raw: str) -> None:
    once = canonical_url(raw)
    assert canonical_url(once) == once
    assert once.isascii()


# --------------------------------------------------- malformed / hostile inputs


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "\t\n",
        "10.1000/xyz\x00",
        "2402.12345\x00",
        "https://example.com/\x00",
        "https://exa\x00mple.com/",
        "10.1000/xyz\u200f",  # right-to-left mark
        "\u202e10.1000/xyz",  # RTL override
        "https://example.com/\u200fabc",
        "https://example.com/a\nb",
        "https://example.com/\ud800",  # lone surrogate
    ],
)
def test_parse_identifier_rejects_odd_characters(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


def test_overlong_inputs_rejected() -> None:
    long_url = "https://example.com/" + "a" * 2100
    assert len(long_url) > 2048
    for fn in (parse_identifier, canonical_url, normalize_doi, normalize_arxiv, parse_openreview):
        with pytest.raises(InvalidIdentifier):
            fn(long_url)
    with pytest.raises(InvalidIdentifier):
        normalize_doi("10.1000/" + "x" * 2048)


def test_input_at_limit_is_accepted() -> None:
    url = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
    assert len(url) == 2048
    assert parse_identifier(url).namespace is Namespace.URL


def test_non_string_rejected() -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "raw",
    [
        "file:///etc/passwd",
        "FILE:///etc/passwd",
        "data:text/html;base64,PGh0bWw+",
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "ftp://example.com/x.pdf",
        "mailto:a@b.example",
        "C:\\Windows\\win.ini",
        "//example.com/x",
        "example.com/x",
    ],
)
def test_rejects_unsupported_schemes_and_schemeless(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "https://user@example.com/x",
        "https://user:pass@example.com/x",
        "http://:pass@example.com/",
        "https://user:pass@doi.org/10.1000/xyz",
        "https://user@arxiv.org/abs/2402.12345",
        "https://user@openreview.net/forum?id=abc",
        "https://user@www.semanticscholar.org/paper/x/" + HEX40,
        "https://user@openalex.org/W123",
    ],
)
def test_rejects_embedded_credentials(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)
    with pytest.raises(InvalidIdentifier):
        canonical_url(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "https://",
        "https:///path",
        "https://exa mple.com/",
        "https://example.com:notaport/",
        "https://example.com:99999/",
        "https://[::1/",
        "https://[not-ipv6]/",
        "https://a..b/",
        "https://.example.com/",
        "https://" + "a" * 70 + ".example.com/",
    ],
)
def test_rejects_malformed_urls(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "Attention is all you need",
        "Attention Is All You Need: Vaswani et al. 2017",
        "BERT",
        "a title: with colon",
        "Deep Residual Learning for Image Recognition",
        "1706",
        "12345",
        "W",
        "Wx123",
    ],
)
def test_titles_and_free_text_are_rejected(raw: str) -> None:
    with pytest.raises(InvalidIdentifier):
        parse_identifier(raw)


def test_invalid_identifier_is_value_error() -> None:
    assert issubclass(InvalidIdentifier, ValueError)


# ----------------------------------------------------------- keys and same_paper


def test_identity_and_version_keys() -> None:
    v2 = pid(Namespace.ARXIV, "2402.12345", "v2")
    bare = pid(Namespace.ARXIV, "2402.12345")
    assert identity_key(v2) == "arxiv:2402.12345"
    assert identity_key(bare) == "arxiv:2402.12345"
    assert version_key(v2) == "arxiv:2402.12345@v2"
    assert version_key(bare) == "arxiv:2402.12345@unspecified"
    assert identity_key(pid(Namespace.DOI, "10.1000/x")) == "doi:10.1000/x"
    assert identity_key(pid(Namespace.URL, "https://e.org/x")) == "url:https://e.org/x"


def test_same_paper_semantics() -> None:
    a1 = pid(Namespace.ARXIV, "2402.12345", "v1")
    a2 = pid(Namespace.ARXIV, "2402.12345", "v2")
    a_none = pid(Namespace.ARXIV, "2402.12345")
    assert same_paper(a1, a2)
    assert same_paper(a1, a_none)
    assert not same_paper(a1, pid(Namespace.ARXIV, "2402.12346", "v1"))
    # same value text in another namespace is never the same paper here
    assert not same_paper(pid(Namespace.DOI, "10.1000/x"), pid(Namespace.URL, "10.1000/x"))
    # arXiv preprint and its published DOI are not merged without source metadata
    assert not same_paper(
        pid(Namespace.ARXIV, "1706.03762"), pid(Namespace.DOI, "10.48550/arxiv.1706.03762")
    )


# --------------------------------------------------------- safe_filename_component


def test_safe_filename_traversal() -> None:
    out = safe_filename_component("../../etc/passwd")
    assert "/" not in out
    assert not out.startswith(".")
    assert ".." not in out
    assert out.endswith("etc_passwd")


@pytest.mark.parametrize("raw", ["a/b\\c", "a\\b/c", "a/../b"])
def test_safe_filename_separators(raw: str) -> None:
    out = safe_filename_component(raw)
    assert "/" not in out
    assert "\\" not in out
    assert ".." not in out


def test_safe_filename_values() -> None:
    assert safe_filename_component("a/b\\c") == "a_b_c"
    assert safe_filename_component("hep-th/9901001") == "hep-th_9901001"
    assert safe_filename_component("10.1000/xyz:123") == "10.1000_xyz_123"
    assert safe_filename_component("ok-name_1.2.pdf") == "ok-name_1.2.pdf"
    assert safe_filename_component(".hidden") == "hidden"


@pytest.mark.parametrize("raw", ["", "...", "///", "\x00", "\u2028", ".."])
def test_safe_filename_never_empty(raw: str) -> None:
    out = safe_filename_component(raw)
    assert out
    assert not out.startswith(".")


def test_safe_filename_truncates() -> None:
    out = safe_filename_component("a" * 10_000)
    assert out == "a" * 80
    assert len(safe_filename_component("x" * 500, max_len=10)) == 10
    assert len(safe_filename_component("x", max_len=0)) == 1
    # truncation must not reintroduce a leading dot
    assert not safe_filename_component("a" * 5 + "." * 3 + "b" * 10, max_len=5).startswith(".")


def test_safe_filename_unicode_and_charset() -> None:
    out = safe_filename_component("论文 \u00fcber \U0001f600 final")
    assert all(c.isascii() and (c.isalnum() or c in "._-") for c in out)
    assert "__" not in out
    assert out
    assert safe_filename_component("\u4f60\u597d") == "_"
