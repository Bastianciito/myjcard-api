from pathlib import Path

import pytest

from tests.support.comments import (
    UnclassifiedFileError,
    findings_for,
    python_findings,
    repository_files,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_ac12_repository_has_no_comments_or_docstrings() -> None:
    files = repository_files(REPO_ROOT)
    findings = [
        str(finding)
        for path in files
        for finding in findings_for(path.relative_to(REPO_ROOT), path.read_text())
    ]

    assert any(path.name == "pyproject.toml" for path in files)
    assert findings == []


def test_ac12_ruff_era001_is_enabled() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()

    assert '"ERA",' in pyproject


@pytest.mark.parametrize(
    "source",
    [
        "x = 1  # explain\n",
        "# heading\nx = 1\n",
        "# x = 2\n",
        "def f() -> None:\n    '''Doc.'''\n",
        'class C:\n    """Doc."""\n',
        '"""Module doc."""\n',
        "x = 1  # noqa\n",
        "x = 1  # type: ignore\n",
        "x = 1  # noqa: E501 because long\n",
        "x = 1\n# !not a shebang\n",
    ],
)
def test_ac12_python_comments_and_docstrings_are_detected(source: str) -> None:
    assert python_findings("sample.py", source)


@pytest.mark.parametrize(
    "source",
    [
        "#!/usr/bin/env python\nx = 1\n",
        "x = 1  # noqa: S104\n",
        "x = 1  # noqa: S104, E501\n",
        "x = f()  # type: ignore[no-untyped-call]\n",
        "x = '# not a comment'\n",
    ],
)
def test_ac12_python_pragmas_shebang_and_strings_are_allowed(source: str) -> None:
    assert python_findings("sample.py", source) == []


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("pyproject.toml", "# heading\n"),
        ("pyproject.toml", 'key = "v"  # why\n'),
        ("alembic.ini", "; heading\n"),
        ("alembic.ini", "key = value # why\n"),
        ("compose.yaml", "a: 1 # why\n"),
        ("Dockerfile", "# syntax=docker/dockerfile:1\n"),
        ("justfile", "check: # why\n"),
        (".env.example", "MYJCARD_ENV=local # why\n"),
        ("script.py.mako", "## mako comment\n"),
        ("script.py.mako", "<%doc>\nhidden\n</%doc>\n"),
        (".gitignore", "# heading\n"),
        (".editorconfig", "; heading\n"),
    ],
)
def test_ac12_config_comments_are_detected(name: str, source: str) -> None:
    assert findings_for(Path(name), source)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("pyproject.toml", 'key = "a # b"\n'),
        ("alembic.ini", "file_template = %%(year)d_%%(rev)s\n"),
        ("Dockerfile", "RUN echo a#b\n"),
        ("justfile", '    @echo "#1"\n'),
        ("README.md", "# Title\n"),
        ("uv.lock", "# generated\n"),
        ("LICENSE", "# text\n"),
    ],
)
def test_ac12_config_without_comments_is_accepted(name: str, source: str) -> None:
    assert findings_for(Path(name), source) == []


def test_ac12_unknown_file_types_must_be_classified() -> None:
    with pytest.raises(UnclassifiedFileError):
        findings_for(Path("notes.rst"), "text\n")
