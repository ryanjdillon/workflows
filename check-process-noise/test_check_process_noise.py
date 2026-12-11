"""Tests for check-process-noise.py. Run: python3 -m unittest discover -s check-process-noise"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "check-process-noise.py"

spec = importlib.util.spec_from_file_location("check_process_noise", SCRIPT)
noise = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = noise
spec.loader.exec_module(noise)

DEFAULTS = noise.compile_patterns(noise.ISSUE_PATTERN, list(noise.REVIEW_PATTERNS))
COMMIT_DEFAULTS = noise.compile_patterns("", list(noise.COMMIT_REVIEW_PATTERNS))

# Real commit messages of skrap that tell how a review went (BUS-41). Each
# one has the commit's subject, and the body lines that hold the words.
NOISY_COMMITS = {
    "5114599": (
        "fix(elec): place J4 pin 1 at the antenna end (round-1 reviews)\n"
        "\n"
        "Both round-1 reviews (PCL-323 Lead, PCL-324 Design Reviewer) found the\n"
        "same blocker: J4 was rotated 180 degrees.\n"
        "\n"
        "Paperclip: PCL-244\n"
    ),
    "0d098e5": (
        "feat(elec): re-route the bench-sensor carrier (round-1 reviews)\n"
        "\n"
        "fastroute 0.1.14 from the main dev shell: 23 unrouted nets to 0.\n"
        "\n"
        "Paperclip: PCL-244\n"
    ),
    "59a43d7": (
        "fix(elec): no-connect spare header pins via c.NC; harden erc_report"
        " (DIL-32 re-review)\n"
        "\n"
        "Addressed the SEL re-review (DIL-34) on PR #5.\n"
    ),
    "874baf0": "fix(mech): dust-shroud owner review findings (DIL-31)\n",
    "1696966": (
        "fix(mech): dust-shroud review fixes\n"
        "\n"
        "- tests measure the model against the parameters (reviewer should-fix 3).\n"
    ),
    "e97ff30": (
        "chore(elec): fold the bench-sensor review notes (PCL-214)\n"
        "\n"
        "- drop the unused Circuit and Part imports in the board test;\n"
        "\n"
        "Paperclip: PCL-214\n"
    ),
    "fbed653": "fix(ci): cap annotation messages in bytes (round-1 fold-in)\n",
}

# Messages that use "review", "round", "fold" or "finding" for the work
# itself.
CLEAN_COMMITS = (
    "feat(skills): add design-review skill",
    "docs: describe how the Lead reviews a PR",
    "feat(agents): add a review checklist to AGENTS.md",
    "fix(github-pr): address the design-review skill by its full name",
    "feat(review): post the review as one comment (DIL-12)",
    "feat(web): add review feedback form",
    "feat(bot): reply to review comments",
    "fix(mech): round the shroud corners to 2 mm",
    "fix(mech): round 4 corners of the lid",
    "fix(fw): round-0 float to the nearest step",
    "feat(ci): round-trip the netlist through kicad-cli",
    "fix(mech): fold the cable guide 90 degrees",
    "fix(mech): fold in the flap",
    "feat(agents): add the handback step",
    "docs: explain the findings format of the scan",
)


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False,
        cwd=cwd,
        capture_output=True,
        text=True,
    )


class CheckFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def words(self, name: str, text: str, patterns=DEFAULTS) -> list[tuple[int, str]]:
        path = write(self.tmp, name, text)
        return [(match.line, match.word) for match in noise.check_file(path, patterns)]

    def test_python_comment_and_docstring_match(self) -> None:
        source = (
            '"""Module text."""\n'
            "\n"
            "class Board:\n"
            '    """Line one.\n'
            "\n"
            '    The Reviewer asked for this."""\n'
            "\n"
            "    def pin(self):  # see DIL-00\n"
            "        return 1\n"
        )
        self.assertEqual(
            self.words("board.py", source), [(6, "Reviewer"), (8, "DIL-00")]
        )

    def test_python_strings_do_not_match(self) -> None:
        source = 'LABEL = "blocker DIL-0"\nx = f"finding {1}"\n'
        self.assertEqual(self.words("labels.py", source), [])

    def test_each_default_word_matches(self) -> None:
        source = "".join(
            f"# {word}\n"
            for word in (
                "blocker",
                "should-fix",
                "finding 2",
                "re-review",
                "hand-back",
                "handback",
                "reviewers",
                "reviewer's",
            )
        )
        self.assertEqual(len(self.words("words.py", source)), 8)

    def test_words_inside_other_words_do_not_match(self) -> None:
        source = "# unblocker, findings, preview, handbook, CANDIL-3\n"
        self.assertEqual(self.words("words.py", source), [])

    def test_shell_reads_only_whole_line_comments(self) -> None:
        source = '# DIL-0\necho "# blocker"\n'
        self.assertEqual(self.words("run.sh", source), [(1, "DIL-0")])

    def test_makefile_is_known(self) -> None:
        self.assertEqual(self.words("Makefile", "# blocker\n"), [(1, "blocker")])

    def test_byte_order_mark_is_accepted(self) -> None:
        path = self.tmp / "bom.py"
        path.write_bytes('\ufeff"""Text."""\n# blocker\n'.encode())
        words = [(match.line, match.word) for match in noise.check_file(path, DEFAULTS)]
        self.assertEqual(words, [(2, "blocker")])

    def test_unknown_file_type_is_an_error(self) -> None:
        path = write(self.tmp, "notes.txt", "blocker\n")
        with self.assertRaises(noise.UnknownSyntax):
            noise.check_file(path, DEFAULTS)

    def test_patterns_replace_the_defaults(self) -> None:
        patterns = noise.compile_patterns("", [r"\btodo\b"])
        source = "# TODO: DIL-0 blocker\n"
        self.assertEqual(self.words("a.py", source, patterns), [(1, "TODO")])

    def test_issue_pattern_is_an_input(self) -> None:
        patterns = noise.compile_patterns(r"\bABC-\d+\b", [])
        source = "# ABC-7 and DIL-0\n"
        self.assertEqual(self.words("a.py", source, patterns), [(1, "ABC-7")])


class CheckMessageTest(unittest.TestCase):
    def words(self, message: str, patterns=COMMIT_DEFAULTS) -> list[str]:
        return [match.word for match in noise.check_message("c", message, patterns)]

    def test_real_review_messages_match(self) -> None:
        for commit, message in NOISY_COMMITS.items():
            with self.subTest(commit=commit):
                self.assertTrue(self.words(message), message)

    def test_the_subject_and_the_body_match(self) -> None:
        matches = noise.check_message(
            "5114599", NOISY_COMMITS["5114599"], COMMIT_DEFAULTS
        )
        self.assertEqual(
            [(match.line, match.word) for match in matches],
            [(1, "round-1 reviews"), (3, "round-1 reviews")],
        )

    def test_each_word_matches(self) -> None:
        for phrase in (
            "round-1 reviews",
            "round 2 review",
            "round-1 fold-in",
            "second-round review",
            "review round 2",
            "re-review",
            "rereviewed",
            "post-review",
            "per review",
            "per the Lead's review",
            "review fixes",
            "review findings",
            "review notes",
            "reviewer feedback",
            "reviewers' comments",
            "Apply suggestions from code review",
            "fold the review",
            "folded the bench-sensor review notes",
            "address review",
            "addressed the Lead's review",
            "address Copilot comments",
            "should-fix",
        ):
            with self.subTest(phrase=phrase):
                self.assertTrue(self.words(f"fix: {phrase}\n"), phrase)

    def test_review_as_a_noun_does_not_match(self) -> None:
        for message in CLEAN_COMMITS:
            with self.subTest(message=message):
                self.assertEqual(self.words(message), [])

    def test_issue_ids_do_not_match(self) -> None:
        self.assertEqual(self.words("fix: pin J4 (DIL-32)\n\nPaperclip: PCL-244\n"), [])

    def test_commit_patterns_replace_the_defaults(self) -> None:
        patterns = noise.compile_patterns("", [r"\bwip\b"])
        self.assertEqual(self.words("WIP: review fixes", patterns), ["WIP"])


class MainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        subprocess.run(["git", "init", "-q"], cwd=self.tmp, check=True)

    def test_testdata(self) -> None:
        self.assertEqual(run(HERE, "testdata/pass/clean.py").returncode, 0)
        result = run(HERE, "testdata/fail/noisy.py")
        self.assertEqual(result.returncode, 1)
        self.assertIn("noisy.py:5: 'reviewer'", result.stderr)
        self.assertIn("noisy.py:6: 'DIL-0'", result.stderr)

    def test_no_files_checks_tracked_python(self) -> None:
        write(self.tmp, "src/a.py", "# blocker\n")
        write(self.tmp, "untracked.py", "# blocker\n")
        write(self.tmp, "run.sh", "# blocker\n")
        subprocess.run(["git", "add", "src/a.py", "run.sh"], cwd=self.tmp, check=True)
        result = run(self.tmp)
        self.assertEqual(result.returncode, 1)
        self.assertIn("src/a.py:1", result.stderr)
        self.assertNotIn("untracked.py", result.stderr)
        self.assertNotIn("run.sh", result.stderr)

    def test_glob_and_exclude(self) -> None:
        write(self.tmp, "run.sh", "# blocker\n")
        write(self.tmp, "testdata/bad.sh", "# blocker\n")
        subprocess.run(
            ["git", "add", "run.sh", "testdata/bad.sh"], cwd=self.tmp, check=True
        )
        result = run(self.tmp, "--glob", "*.sh", "--exclude", "testdata/*")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run.sh:1", result.stderr)
        self.assertNotIn("testdata", result.stderr)

    def commit(self, message: str) -> str:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.com",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                message,
            ],
            cwd=self.tmp,
            check=True,
        )
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.tmp,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def test_range_checks_each_commit_message(self) -> None:
        base = self.commit("chore: start (round-1 reviews)")
        self.commit(CLEAN_COMMITS[0])
        noisy = self.commit(NOISY_COMMITS["1696966"])
        result = run(self.tmp, "--range", f"{base}..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"commit {noisy[:12]}:1: 'review fixes'", result.stderr)
        self.assertIn("should-fix", result.stderr)
        self.assertNotIn("round-1", result.stderr)
        self.assertIn("A commit message tells what changed", result.stderr)

    def test_range_with_clean_commits_passes(self) -> None:
        base = self.commit("chore: start")
        for message in CLEAN_COMMITS:
            self.commit(message)
        result = run(self.tmp, "--range", f"{base}..HEAD")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"checked {len(CLEAN_COMMITS)} commit message(s)", result.stdout)

    def test_without_range_commits_are_not_read(self) -> None:
        self.commit(NOISY_COMMITS["874baf0"])
        self.assertEqual(run(self.tmp).returncode, 0)

    def test_bad_range_fails(self) -> None:
        self.commit("chore: start")
        result = run(self.tmp, "--range", "nothing..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot read the commits", result.stderr)

    def test_syntax_error_fails(self) -> None:
        path = write(self.tmp, "broken.py", "def (:\n")
        result = run(self.tmp, str(path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot check", result.stderr)


if __name__ == "__main__":
    unittest.main()
