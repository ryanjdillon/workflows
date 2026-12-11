#!/usr/bin/env python3
"""Find process noise in source comments, docstrings, and commit messages.

A comment explains why the code is as it is. A reference to an issue, or to
the review that produced the code, does not help the next person who reads
the code, and it becomes wrong when the process moves on.

A commit message tells what changed and why. It names the issue, but it does
not tell how the review went ("round-1 reviews", "review fixes"). With
--range, the check also reads the subject and the body of each commit.

Standalone by design: stdlib only, so the GitHub Action, the prek hook, and
the Nix package in this repo all run this one file. This file is the only
definition of the default patterns. The defaults suit the owner's hardware
and agent repos; other callers give their own patterns.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import io
import re
import subprocess
import sys
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ISSUE_PATTERN = r"\bDIL-\d+\b"
REVIEW_PATTERNS = (
    r"\bblocker\b",
    r"\bshould-fix\b",
    r"\bfinding \d+\b",
    r"\bre-review\b",
    r"\bhand-?back\b",
    r"\breviewer'?s?\b",
)
DEFAULT_GLOBS = ("*.py",)

# Words that tell the story of a review in a commit message: a review round
# ("round-1 reviews"), a second review, the fixes, findings or notes of a
# review, folding in or addressing a review, review suggestions, and the words
# of the agent review process. The subject and the body tell what changed and
# why; the review history goes in the PR. The unit tests hold real messages
# that match, and messages that must not match.
#
# Each pattern needs a review word near the other word. A hardware repo uses
# "round", "fold" and "finding" for its work ("round 4 corners", "fold in the
# flap"), and a repo can add a review feature ("add design-review skill",
# "add review feedback form"). Issue ids are not in the list: a commit message
# names its issue.
COMMIT_REVIEW_PATTERNS = (
    r"\bround[- ]?\d+ (?:re-?)?(?:reviews?|fold-?ins?|fix(?:es)?|findings?)\b",
    r"\b(?:first|second|third|final|\d+(?:st|nd|rd|th))[- ]round (?:of )?(?:re-?)?reviews?\b",
    r"\breviews? round\b",
    r"\bre-?review(?:s|ed|ing)?\b",
    r"\bpost-review\b",
    r"\bper(?: \S+){0,2} review\b",
    r"\breview (?:fix|finding|note)(?:e?s)?\b",
    r"\breviewer(?:'s|s'?)? (?:feedback|comments?|notes?|findings?|suggestions?)\b",
    r"\bsuggestions? from (?:the )?(?:code )?review\b",
    r"\bfold(?:s|ed|ing)?\b(?: \S+){0,3} review\b",
    r"\baddress(?:es|ed|ing)?\b(?: \S+){0,3} (?:review|comments?|feedback|findings?)\b",
    r"\bshould-fix\b",
)

# Files that have only line comments. The check reads only lines that start
# with the marker, because a marker in the middle of a line can be in a string.
LINE_COMMENT_MARKERS = {
    "#": (".sh", ".bash", ".zsh", ".nix", ".yml", ".yaml", ".toml", ".cfg"),
    "//": (".rs", ".go", ".js", ".jsx", ".ts", ".tsx", ".c", ".h", ".cpp", ".hpp"),
}
LINE_COMMENT_NAMES = {"#": ("Makefile", "justfile", "Dockerfile")}


@dataclass(frozen=True)
class Text:
    """A comment or a docstring, with the line where it starts."""

    line: int
    text: str


@dataclass(frozen=True)
class Match:
    path: Path
    line: int
    word: str
    text: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.word!r} in: {self.text.strip()}"


@dataclass(frozen=True)
class CommitMatch:
    commit: str
    line: int
    word: str
    text: str

    def __str__(self) -> str:
        return (
            f"commit {self.commit}:{self.line}: {self.word!r} in: {self.text.strip()}"
        )


class UnknownSyntax(Exception):
    pass


def python_texts(source: str) -> Iterator[Text]:
    """Yield the comments and the docstrings of a Python file."""
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    for token in tokens:
        if token.type == tokenize.COMMENT:
            yield Text(token.start[0], token.string)

    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            continue
        if ast.get_docstring(node, clean=False) is None:
            continue
        first = node.body[0]
        for offset, line in enumerate(first.value.value.splitlines()):
            yield Text(first.lineno + offset, line)


def line_comment_texts(source: str, marker: str) -> Iterator[Text]:
    for number, line in enumerate(source.splitlines(), 1):
        if line.lstrip().startswith(marker):
            yield Text(number, line)


def comment_marker(path: Path) -> str | None:
    for marker, names in LINE_COMMENT_NAMES.items():
        if path.name in names:
            return marker
    for marker, suffixes in LINE_COMMENT_MARKERS.items():
        if path.suffix in suffixes:
            return marker
    return None


def texts(path: Path, source: str) -> Iterator[Text]:
    if path.suffix in (".py", ".pyi"):
        return python_texts(source)
    marker = comment_marker(path)
    if marker is None:
        raise UnknownSyntax(f"{path}: no comment syntax is known for this file type")
    return line_comment_texts(source, marker)


def check_file(path: Path, patterns: list[re.Pattern[str]]) -> list[Match]:
    # utf-8-sig: an editor can write a byte order mark, which ast rejects.
    source = path.read_text(encoding="utf-8-sig")
    matches: list[Match] = []
    for text in texts(path, source):
        for pattern in patterns:
            for found in pattern.finditer(text.text):
                matches.append(Match(path, text.line, found.group(0), text.text))
    return sorted(matches, key=lambda match: match.line)


def check_message(
    commit: str, message: str, patterns: list[re.Pattern[str]]
) -> list[CommitMatch]:
    """Find the patterns in the subject and the body of a commit message."""
    matches: list[CommitMatch] = []
    for number, line in enumerate(message.splitlines(), 1):
        for pattern in patterns:
            for found in pattern.finditer(line):
                matches.append(CommitMatch(commit, number, found.group(0), line))
    return sorted(matches, key=lambda match: match.line)


def range_messages(revision_range: str) -> list[tuple[str, str]]:
    """Read the messages of the non-merge commits in a git revision range."""
    output = subprocess.run(
        [
            "git",
            "log",
            "--no-merges",
            "--format=%H%x00%B%x00",
            "--end-of-options",
            revision_range,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    fields = output.split("\0")
    return [
        (sha.strip()[:12], text)
        for sha, text in zip(fields[0::2], fields[1::2], strict=False)
    ]


def tracked_files(globs: list[str], exclude: list[str]) -> list[Path]:
    """List the files that git tracks and that match a glob."""
    output = subprocess.run(
        ["git", "ls-files", "-z", "--", *globs],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    paths = [name for name in output.split("\0") if name]
    return [
        Path(name)
        for name in paths
        if not any(fnmatch.fnmatch(name, pattern) for pattern in exclude)
    ]


def compile_patterns(
    issue_pattern: str, review_patterns: list[str]
) -> list[re.Pattern[str]]:
    sources = ([issue_pattern] if issue_pattern else []) + review_patterns
    return [re.compile(source, re.IGNORECASE) for source in sources]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "files",
        nargs="*",
        type=Path,
        help="files to check; with none, the files that git tracks and that match --glob",
    )
    parser.add_argument(
        "--glob",
        action="append",
        dest="globs",
        help=f"a git pathspec for the tracked files (default: {' '.join(DEFAULT_GLOBS)})",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="an fnmatch pattern; skip the tracked files that match it",
    )
    parser.add_argument(
        "--issue-pattern",
        default=ISSUE_PATTERN,
        help=f"regex for an issue id; empty turns it off (default: {ISSUE_PATTERN})",
    )
    parser.add_argument(
        "--pattern",
        action="append",
        dest="patterns",
        help="regex for a review-process word; replaces the default words",
    )
    parser.add_argument(
        "--range",
        dest="revision_range",
        help="a git revision range, for example BASE..HEAD; also checks the"
        " message of each commit in it",
    )
    parser.add_argument(
        "--commit-pattern",
        action="append",
        dest="commit_patterns",
        help="regex for a review word in a commit message; replaces the"
        " default commit words",
    )
    args = parser.parse_args(argv)

    patterns = compile_patterns(
        args.issue_pattern,
        list(REVIEW_PATTERNS) if args.patterns is None else args.patterns,
    )
    files = args.files or tracked_files(args.globs or list(DEFAULT_GLOBS), args.exclude)

    errors: list[str] = []
    for path in files:
        try:
            errors.extend(str(match) for match in check_file(path, patterns))
        except (
            OSError,
            UnicodeError,
            SyntaxError,
            tokenize.TokenError,
            UnknownSyntax,
        ) as error:
            errors.append(f"{path}: cannot check: {error}")

    commit_errors: list[str] = []
    commits = 0
    if args.revision_range:
        commit_patterns = compile_patterns(
            "",
            list(COMMIT_REVIEW_PATTERNS)
            if args.commit_patterns is None
            else args.commit_patterns,
        )
        try:
            messages = range_messages(args.revision_range)
        except subprocess.CalledProcessError as error:
            messages = []
            commit_errors.append(
                f"cannot read the commits of {args.revision_range}: {error.stderr.strip()}"
            )
        commits = len(messages)
        for commit, message in messages:
            commit_errors.extend(
                str(match) for match in check_message(commit, message, commit_patterns)
            )

    for message in errors + commit_errors:
        print(f"error: {message}", file=sys.stderr)
    if errors:
        print(
            "Comments and docstrings tell why the code is as it is. Put issue ids"
            " and review history in the commit message or the PR.",
            file=sys.stderr,
        )
    if commit_errors:
        print(
            "A commit message tells what changed and why. Put the review history"
            " in the PR. To change a message, reword the commit.",
            file=sys.stderr,
        )
    if errors or commit_errors:
        return 1
    print(f"checked {len(files)} file(s)")
    if args.revision_range:
        print(f"checked {commits} commit message(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
