import ast
import io
import re
import shutil
import subprocess
import tokenize
from dataclasses import dataclass
from pathlib import Path

PRAGMA = re.compile(
    r"^#\s?(?:noqa: [A-Z]+[0-9]+(?:, ?[A-Z]+[0-9]+)*|type: ignore\[[a-z0-9-]+(?:, ?[a-z0-9-]+)*\])$"
)
INLINE_HASH_SUFFIXES = frozenset({".toml", ".yaml", ".yml", ".ini", ".cfg", ".sh"})
INLINE_HASH_NAMES = frozenset({"justfile", ".env.example", ".editorconfig"})
LINE_HASH_SUFFIXES = frozenset({".mako"})
LINE_HASH_NAMES = frozenset({"Dockerfile", ".gitignore", ".dockerignore"})
SEMICOLON_SUFFIXES = frozenset({".ini", ".cfg"})
SEMICOLON_NAMES = frozenset({".editorconfig"})
WITHOUT_COMMENT_SYNTAX_SUFFIXES = frozenset({".md", ".json"})
WITHOUT_COMMENT_SYNTAX_NAMES = frozenset({"LICENSE", ".python-version"})
GENERATED_NAMES = frozenset({"uv.lock"})


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.reason}"


class UnclassifiedFileError(ValueError):
    pass


def python_findings(path: str, source: str) -> list[Finding]:
    findings = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        row = token.start[0]
        if row == 1 and token.string.startswith("#!"):
            continue
        if not PRAGMA.match(token.string):
            findings.append(Finding(path, row, "comment"))
    findings.extend(
        Finding(path, node.lineno, "docstring or string statement")
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Expr) and _is_string(node.value)
    )
    return findings


def _is_string(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _has_inline_hash(line: str) -> bool:
    quote: str | None = None
    previous = " "
    for character in line:
        if quote is not None:
            if character == quote:
                quote = None
        elif character in {'"', "'"}:
            quote = character
        elif character == "#" and previous in {" ", "\t"}:
            return True
        previous = character
    return False


def _line_findings(path: str, source: str, *, inline: bool, semicolon: bool) -> list[Finding]:
    findings = []
    for row, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        if row == 1 and stripped.startswith("#!"):
            continue
        full_line = stripped.startswith("#") or (semicolon and stripped.startswith(";"))
        if full_line or stripped.startswith("<%doc>") or (inline and _has_inline_hash(line)):
            findings.append(Finding(path, row, "comment"))
    return findings


def findings_for(path: Path, source: str) -> list[Finding]:
    name, suffix = path.name, path.suffix
    label = path.as_posix()
    if suffix == ".py":
        return python_findings(label, source)
    inline = suffix in INLINE_HASH_SUFFIXES or name in INLINE_HASH_NAMES
    if inline or suffix in LINE_HASH_SUFFIXES or name in LINE_HASH_NAMES:
        semicolon = suffix in SEMICOLON_SUFFIXES or name in SEMICOLON_NAMES
        return _line_findings(label, source, inline=inline, semicolon=semicolon)
    no_syntax = suffix in WITHOUT_COMMENT_SYNTAX_SUFFIXES or name in WITHOUT_COMMENT_SYNTAX_NAMES
    if no_syntax or name in GENERATED_NAMES:
        return []
    raise UnclassifiedFileError(f"{label}: no comment rule for this file type")


def repository_files(root: Path) -> list[Path]:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git is required to list the repository files")
    listed = subprocess.run(
        [git, "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(root / name for name in listed.split("\0") if name and (root / name).is_file())
