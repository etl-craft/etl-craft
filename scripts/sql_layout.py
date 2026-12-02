"""Keep every SQL file readable: no line over 100 characters, and layout changes only layout.

    python scripts/sql_layout.py check [PATH ...]    refuse long lines (default: tracked .sql)
    python scripts/sql_layout.py same BEFORE AFTER   prove AFTER changes only BEFORE's layout

A line may exceed the limit only when one string literal stands on it alone (with at most a
trailing comma, parenthesis or semicolon): breaking it would change the query. ``same``
compares the token stream with whitespace and comments removed, and the words of the
comments, so a reformat cannot change a query.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

LIMIT = 100


@dataclass(frozen=True)
class Token:
    """One lexical piece: ``kind`` is space, comment, string, quoted, word or punct."""

    kind: str
    text: str


_PATTERN = re.compile(
    r"""
    (?P<space>\s+)
    | (?P<comment>--[^\n]*|/\*.*?\*/)
    | (?P<string>[eE]?'(?:[^']|'')*')
    | (?P<quoted>"(?:[^"]|"")*"|`[^`]*`)
    | (?P<word>[A-Za-z_][A-Za-z0-9_$]*|\d+(?:\.\d+)?)
    | (?P<punct>.)
    """,
    re.VERBOSE | re.DOTALL,
)


def lex(text: str) -> list[Token]:
    """Split SQL into tokens; an unterminated string or comment fails rather than guessing."""
    tokens = []
    for match in _PATTERN.finditer(text):
        kind = match.lastgroup or "punct"
        tokens.append(Token(kind, match.group()))
    if "".join(token.text for token in tokens) != text:
        raise ValueError("the lexer lost text; an unterminated literal or comment?")
    return tokens


def _code(tokens: list[Token]) -> list[str]:
    return [t.text for t in tokens if t.kind not in ("space", "comment")]


def _comment_words(tokens: list[Token]) -> list[str]:
    words = []
    for token in tokens:
        if token.kind == "comment":
            body = token.text[2:-2] if token.text.startswith("/*") else token.text[2:]
            words += body.replace("--", " ").split()
    return words


def same(before: str, after: str) -> bool:
    """Whether ``after`` has ``before``'s code tokens and comment words, in order."""
    first, second = lex(before), lex(after)
    return _code(first) == _code(second) and _comment_words(first) == _comment_words(second)


def _excused(line: str) -> bool:
    """Excuse a line holding one string literal and closing punctuation: it cannot wrap."""
    return bool(re.fullmatch(r"\s*[eE]?'(?:[^']|'')*'\s*[,);]*\s*", line))


def long_lines(path: Path) -> list[str]:
    """Each line of ``path`` over the limit that no literal excuses, as ``path:line: length``."""
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if len(line) > LIMIT and not _excused(line):
            found.append(f"{path}:{number}: {len(line)} characters; expected at most {LIMIT}")
    return found


GENERATED = ("tests/fixtures/golden_sql/",)
"""Expected engine output, compared character for character: its layout is the engine's."""


def _tracked() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "*.sql"], capture_output=True, text=True, check=True
    )
    return [Path(name) for name in listed.stdout.split() if not name.startswith(GENERATED)]


def main(argv: list[str]) -> int:
    if argv[:1] == ["same"] and len(argv) == 3:
        before, after = (Path(name).read_text(encoding="utf-8") for name in argv[1:])
        if same(before, after):
            return 0
        print(f"{argv[2]}: not a layout-only change of {argv[1]}", file=sys.stderr)
        return 1
    if argv[:1] == ["check"]:
        problems = [
            p for path in ([Path(a) for a in argv[1:]] or _tracked()) for p in long_lines(path)
        ]
        for problem in problems:
            print(problem, file=sys.stderr)
        if problems:
            print(
                f"{len(problems)} SQL line(s) over {LIMIT} characters: break at a clause or "
                "a comma; only a string literal may stand alone on a longer line",
                file=sys.stderr,
            )
        return 1 if problems else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
