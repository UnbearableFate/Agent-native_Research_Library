import os
from pathlib import Path

import pytest

from agent_native_research_library.security import UnsafePath, contain_path, redact


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "base"
    (b / "sub").mkdir(parents=True)
    (b / "sub" / "f.txt").write_text("x")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("s")
    return b


def test_contain_relative_and_absolute(base: Path) -> None:
    assert contain_path(base, "sub/f.txt") == (base / "sub" / "f.txt").resolve()
    assert contain_path(base, base / "sub" / "f.txt") == (base / "sub" / "f.txt").resolve()


def test_contain_base_itself(base: Path) -> None:
    assert contain_path(base, base) == base.resolve()
    assert contain_path(base, ".") == base.resolve()
    assert contain_path(base, "sub/..") == base.resolve()


def test_contain_dotdot_escape(base: Path) -> None:
    with pytest.raises(UnsafePath):
        contain_path(base, "../outside/secret.txt")
    with pytest.raises(UnsafePath):
        contain_path(base, "sub/../../outside/secret.txt")


def test_contain_absolute_escape(base: Path) -> None:
    with pytest.raises(UnsafePath):
        contain_path(base, "/etc/passwd")
    with pytest.raises(UnsafePath):
        contain_path(base, base.parent / "outside" / "secret.txt")


def test_contain_sibling_prefix_not_confused(base: Path) -> None:
    sibling = base.parent / "base-evil"
    sibling.mkdir()
    with pytest.raises(UnsafePath):
        contain_path(base, sibling)


def test_contain_symlink_escape_file(base: Path) -> None:
    os.symlink(base.parent / "outside" / "secret.txt", base / "link.txt")
    with pytest.raises(UnsafePath):
        contain_path(base, "link.txt")


def test_contain_symlink_escape_dir(base: Path) -> None:
    os.symlink(base.parent / "outside", base / "dirlink")
    with pytest.raises(UnsafePath):
        contain_path(base, "dirlink/secret.txt")
    with pytest.raises(UnsafePath):
        contain_path(base, "dirlink/new.txt", must_exist=False)


def test_contain_symlink_escape_and_back_in(base: Path) -> None:
    # dirlink -> outside, and outside/back -> base/sub : resolves inside but goes via outside
    os.symlink(base.parent / "outside", base / "dirlink")
    os.symlink(base / "sub", base.parent / "outside" / "back")
    with pytest.raises(UnsafePath):
        contain_path(base, "dirlink/back/f.txt")


def test_contain_internal_symlink_ok(base: Path) -> None:
    os.symlink(base / "sub", base / "alias")
    assert contain_path(base, "alias/f.txt") == (base / "sub" / "f.txt").resolve()


def test_contain_nul_rejected(base: Path) -> None:
    with pytest.raises(UnsafePath):
        contain_path(base, "sub/f.txt\x00.png")


def test_contain_must_exist(base: Path) -> None:
    with pytest.raises(FileNotFoundError):
        contain_path(base, "sub/missing.txt")
    assert (
        contain_path(base, "sub/missing.txt", must_exist=False)
        == (base / "sub" / "missing.txt").resolve()
    )
    with pytest.raises(UnsafePath):
        contain_path(base, "../nope", must_exist=False)


def test_contain_symlink_loop(base: Path) -> None:
    os.symlink(base / "loop2", base / "loop1")
    os.symlink(base / "loop1", base / "loop2")
    with pytest.raises((UnsafePath, FileNotFoundError)):
        contain_path(base, "loop1")
    with pytest.raises(UnsafePath):
        contain_path(base, "loop1", must_exist=False)


# ------------------------------------------------------------------ filenames


# ------------------------------------------------------------------ redact


def test_redact_bearer() -> None:
    out = redact("failed with Bearer abc.DEF-123_xyz== here")
    assert "abc.DEF" not in out
    assert "Bearer" in out


def test_redact_authorization_header() -> None:
    out = redact("Authorization: Basic dXNlcjpwYXNz\nnext line")
    assert "dXNlcjpwYXNz" not in out
    assert "next line" in out
    out2 = redact("{'Authorization': 'Bearer sk-123456'}")
    assert "sk-123456" not in out2


@pytest.mark.parametrize(
    "text",
    ["https://x/y?api_key=SECRET1&q=1", "?apikey=SECRET1", "token=SECRET1", "password=SECRET1"],
)
def test_redact_params(text: str) -> None:
    out = redact(text)
    assert "SECRET1" not in out


def test_redact_keeps_other_params() -> None:
    out = redact("https://x/y?q=hello&api_key=SECRET1&page=2")
    assert "q=hello" in out
    assert "page=2" in out
    assert "SECRET1" not in out


def test_redact_json_style() -> None:
    out = redact('{"password": "hunter2", "name": "bob"}')
    assert "hunter2" not in out
    assert "bob" in out


def test_redact_ragflow_key() -> None:
    key = "ragflow-AbCdEf0123456789_-XyZ"
    out = redact(f"using key {key} for request")
    assert key not in out
    assert "ragflow-" in out
    # Too short to be a key: untouched.
    assert redact("ragflow-short") == "ragflow-short"


def test_redact_url_userinfo() -> None:
    out = redact("https://user:pw123@example.com/x")
    assert "pw123" not in out
    assert "example.com" in out


def test_redact_plain_text_unchanged() -> None:
    s = "nothing secret here: 42 tokens used"
    assert redact(s) == s
