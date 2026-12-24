"""Documentation pages must keep working links, anchors and test names.

This module checks that every same-repository Markdown link and anchor
resolves, and that every test a page cites by name exists under ``tests/``.
Documented behavior itself is proved by behavior tests, not by reading pages.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]


LINK_PATTERN = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_HEADING_PATTERN = re.compile(r"^(#+)\s+(.*)$")
_SKIP_DIRECTORIES = {".git", ".venv", "node_modules", "__pycache__", "dist", "build"}


def _github_slug(heading: str) -> str:
    """The common GitHub-style anchor slugger for the checker's anchor compare."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _markdown_files() -> list[Path]:
    return sorted(path for path in ROOT.rglob("*.md") if not (set(path.parts) & _SKIP_DIRECTORIES))


def _same_repository_md_link_problems(sources: list[Path]) -> list[str]:
    """Every broken same-repository link in ``sources``, with target or anchor slug.

    Same-page ``#anchor`` links are compared against the linking file's own
    ``#`` headings. Relative ``.md`` links each resolve from the linking file's
    directory, must exist, and compare their ``#anchor`` slug against the
    target file's ``#`` headings. Both comparisons use the GitHub-style
    slugger, and an empty anchor is skipped. No network access; external links
    are out of scope.
    """
    problems: list[str] = []
    for source in sources:
        for match in LINK_PATTERN.finditer(source.read_text(encoding="utf-8")):
            target = match.group(1)
            if "://" in target:
                continue
            path_part, _, anchor = target.partition("#")
            if path_part:
                if not path_part.endswith(".md"):
                    continue
                resolved = (source.parent / path_part).resolve()
                if not resolved.is_file():
                    problems.append(f"{source}: broken target {target}")
                    continue
            else:
                resolved = source
            if not anchor:
                continue
            headings = {
                _github_slug(m.group(2))
                for line in resolved.read_text(encoding="utf-8").splitlines()
                if (m := _HEADING_PATTERN.match(line))
            }
            if anchor not in headings:
                problems.append(f"{source}: broken anchor {target}")
    return problems


def test_same_repository_markdown_link_targets_and_anchors_resolve() -> None:
    problems = _same_repository_md_link_problems(_markdown_files())
    assert problems == [], "broken same-repository .md links: " + "; ".join(problems)


def test_markdown_link_checker_compares_in_page_anchors_to_the_linking_file(
    tmp_path: Path,
) -> None:
    """A same-page anchor is checked against its own file; cross-file links still report."""
    a = tmp_path / "a.md"
    b = tmp_path / "b.md"
    a.write_text(
        "## Real heading: v2.0\n\n"
        "[ok](#real-heading-v20)\n"
        "[bad](#missing)\n"
        "[other](#there)\n"
        "[bare](#)\n"
        "[ext](https://example.com/page#frag)\n"
        "[x](b.md#there)\n"
        "[y](b.md#gone)\n"
        "[gone](missing.md)\n"
        "[src](code.py)\n",
        encoding="utf-8",
    )
    b.write_text("## There\n", encoding="utf-8")
    assert _same_repository_md_link_problems([a, b]) == [
        f"{a}: broken anchor #missing",
        f"{a}: broken anchor #there",
        f"{a}: broken anchor b.md#gone",
        f"{a}: broken target missing.md",
    ]


_FENCE_PATTERN = re.compile(r"^\s*(```|~~~)")
_TEST_DEFINITION_PATTERN = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(test_\w*)", re.MULTILINE)
_TEST_CITATION_PATTERN = re.compile(
    r"(?:(?P<file>[\w./-]+\.py)::)?(?P<name>(?<![\w/])test_\w+(?!\w)(?!\.py|\.tmpl))"
)


def _test_name_index(root: Path) -> tuple[dict[str, set[str]], set[str]]:
    """Per-file ``def test_`` names under ``root/tests`` and every name or file stem."""
    per_file: dict[str, set[str]] = {}
    anywhere: set[str] = set()
    for path in sorted((root / "tests").rglob("test_*.py")):
        names = set(_TEST_DEFINITION_PATTERN.findall(path.read_text(encoding="utf-8")))
        per_file[path.relative_to(root).as_posix()] = names
        anywhere |= names | {path.stem}
    return per_file, anywhere


def _missing_test_name_problems(sources: list[Path], root: Path) -> list[str]:
    """Every test name a page cites that no ``tests/**/test_*.py`` under ``root`` defines.

    A citation is a ``test_`` word token outside fenced blocks, backticked or
    bare, that is not part of a path (after ``/`` or followed by ``.py`` or
    ``.tmpl``). It resolves to a ``def test_`` or a test file stem anywhere
    under ``tests/``; a ``tests/...py::name`` node id resolves only in the named
    file, and ``name[...]`` is checked by its base name. File paths are not
    checked.
    """
    per_file, anywhere = _test_name_index(root)
    problems: list[str] = []
    for source in sources:
        fenced = False
        for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
            if _FENCE_PATTERN.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            for match in _TEST_CITATION_PATTERN.finditer(line):
                name = match.group("name")
                file = match.group("file")
                found = name in per_file.get(file, set()) if file else name in anywhere
                if not found:
                    problems.append(f"{source}:{number}: missing test {name}")
    return problems


def test_every_test_name_a_page_cites_exists_under_tests() -> None:
    problems = _missing_test_name_problems(_markdown_files(), ROOT)
    assert problems == [], "pages cite tests that do not exist: " + "; ".join(problems)


def test_test_name_checker_reports_only_unresolved_citations(tmp_path: Path) -> None:
    """Each citation form resolves or reports exactly as the documented rules say."""
    tests = tmp_path / "tests"
    (tests / "sub").mkdir(parents=True)
    (tests / "test_one.py").write_text(
        "def test_present() -> None: ...\n"
        "class TestX:\n"
        "    async def test_nested_async() -> None: ...\n"
        "@pytest.mark.parametrize('v', [1])\n"
        "def test_param(v) -> None: ...\n",
        encoding="utf-8",
    )
    (tests / "sub" / "test_two.py").write_text("def test_other() -> None: ...\n", encoding="utf-8")
    page = tmp_path / "page.md"
    page.write_text(
        "`test_present` and bare test_nested_async resolve.\n"
        "Missing: `test_gone` and bare test_absent.\n"
        "Node id in its file: `tests/test_one.py::test_present`.\n"
        "Node id in another file: `tests/test_one.py::test_other`.\n"
        "Module stem test_two and path `tests/test_nowhere.py` and `docs/test_fake.md/x`.\n"
        "Template test_thing.py.tmpl and tests/sub/test_two.py are paths.\n"
        "```\n"
        "test_fenced_missing\n"
        "```\n"
        "Parametrized `test_param[a-b]` and `test_param_missing[a]`.\n",
        encoding="utf-8",
    )
    assert _missing_test_name_problems([page], tmp_path) == [
        f"{page}:2: missing test test_gone",
        f"{page}:2: missing test test_absent",
        f"{page}:4: missing test test_other",
        f"{page}:10: missing test test_param_missing",
    ]
