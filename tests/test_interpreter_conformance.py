"""Run each committed conformance case through the public analyzer registration.

``scripts/generate_interpreter_catalog.py`` loads and validates the cases;
this module owns analysis and fact matching.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import sys
import types
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from minotaur.graph_model.location import Location
from minotaur.graph_model.node import Node
from minotaur.graph_model.provenance import NodeClass
from minotaur.language_interpreter.contract import AnalysisResult
from minotaur.language_interpreter.registry import InterpreterRegistration, default_registry
from minotaur.language_interpreter.selection import select_sources

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts" / "generate_interpreter_catalog.py"
CASES_ROOT = ROOT / "tests" / "fixtures" / "conformance"


def _load_script() -> types.ModuleType:
    loader = importlib.util.spec_from_file_location("generate_interpreter_catalog", SCRIPT)
    assert loader is not None and loader.loader is not None
    module = importlib.util.module_from_spec(loader)
    # The dataclasses in the script resolve their annotations through the module.
    sys.modules["generate_interpreter_catalog"] = module
    loader.loader.exec_module(module)
    return module


catalog = _load_script()
CaseError = catalog.CaseError
REGISTRY = default_registry()
COMMITTED = catalog.load_cases(CASES_ROOT, REGISTRY)
REGISTRATIONS = {catalog.short_name(item.namespace): item for item in REGISTRY.registrations}
APPLICABLE = [
    pytest.param(case, language, id=f"{case.folder}/{language.language}")
    for case in COMMITTED
    for language in case.languages
    if language.root is not None
]


def _at(location: Location | None) -> str | None:
    """``path:line`` with the graph's 0-based line made 1-based."""
    if location is None:
        return None
    return f"{location.path}:{location.range.start.line + 1}"


def _fact_text(fact: Any) -> str:
    fields = vars(fact)
    return ", ".join(f"{key}={value!r}" for key, value in fields.items() if value is not None)


class _Graph:
    """Index of one analysis result for fact matching."""

    def __init__(self, result: AnalysisResult, namespace: str) -> None:
        self.namespace = namespace
        self.nodes = {node.id: node for node in result.document.nodes}
        self.relationships = result.document.relationships

    def role(self, node: Node) -> str | None:
        payload = (node.extensions or {}).get(self.namespace)
        value = payload.get("declaration_role") if payload else None
        return value if isinstance(value, str) else None

    def symbol_matches(self, fact: Any, node: Node) -> bool:
        if node.node_class is not NodeClass.SYMBOL or node.label != fact.symbol:
            return False
        if fact.kind is not None and node.symbol_kind != fact.kind:
            return False
        if fact.at is not None and _at(node.location) != fact.at:
            return False
        role = fact.role
        if role is False:
            return self.role(node) is None
        return role is None or self.role(node) == role

    def is_owner(self, name: str, node: Node) -> bool:
        if node.node_class is NodeClass.SYMBOL:
            return node.label == name
        return node.node_class is NodeClass.FILE and node.path == name

    def is_target(self, fact: Any, node: Node) -> bool:
        if fact.unresolved is not None:
            return (
                node.node_class is NodeClass.UNRESOLVED_REFERENCE
                and node.reference_text == fact.unresolved
            )
        return node.node_class is NodeClass.SYMBOL and node.label == fact.to

    def edge_matches(self, fact: Any, relationship: Any) -> bool:
        if relationship.kind != fact.edge:
            return False
        source = self.nodes[relationship.source]
        target = self.nodes[relationship.target]
        if not self.is_owner(fact.source, source):
            return False
        if (fact.to or fact.unresolved) and not self.is_target(fact, target):
            return False
        if fact.to_at is not None and _at(target.location) != fact.to_at:
            return False
        if fact.at is None:
            return True
        return any(
            _at(location) == fact.at
            for evidence in relationship.evidence
            for location in evidence.locations
        )

    def count(self, fact: Any) -> int:
        if hasattr(fact, "symbol"):
            return sum(self.symbol_matches(fact, node) for node in self.nodes.values())
        return sum(self.edge_matches(fact, item) for item in self.relationships)

    def has_owner(self, name: str) -> bool:
        return any(self.is_owner(name, node) for node in self.nodes.values())

    def has_target(self, fact: Any) -> bool:
        return any(self.is_target(fact, node) for node in self.nodes.values())


def match_graph(case: Any, language: Any, result: AnalysisResult) -> list[str]:
    """Every way ``result`` disagrees with the language's facts."""
    graph = _Graph(result, language.namespace)
    prefix = f"{case.folder}/{language.language}"
    problems: list[str] = []
    for fact in language.expect:
        found = graph.count(fact)
        if found != 1:
            problems.append(
                f"{prefix}: expect fact ({_fact_text(fact)}) matched {found} graph elements, "
                "not exactly one"
            )
    for fact in language.forbid:
        if graph.count(fact):
            problems.append(f"{prefix}: forbid fact ({_fact_text(fact)}) is present")
        if hasattr(fact, "edge"):
            if not graph.has_owner(fact.source):
                problems.append(f"{prefix}: forbid fact ({_fact_text(fact)}) names an absent owner")
            # An unresolved reference is absent by nature, so only a named
            # symbol target must exist.
            if fact.to and not graph.has_target(fact):
                problems.append(
                    f"{prefix}: forbid fact ({_fact_text(fact)}) names an absent target"
                )
    for fact in language.gap:
        if graph.count(fact):
            problems.append(f"{prefix}: gap fact ({_fact_text(fact)}) is present")
        if hasattr(fact, "edge") and not graph.has_owner(fact.source):
            problems.append(f"{prefix}: gap fact ({_fact_text(fact)}) names an absent owner")
    reported = Counter(
        (
            item.code.value,
            f"{item.path}:{item.location.range.start.line + 1 if item.location else 0}",
        )
        for item in result.diagnostics
    )
    listed = Counter((item.code, item.at) for item in language.diagnostics)
    if reported != listed:
        problems.append(
            f"{prefix}: diagnostics differ: reported {sorted(reported.elements())}, "
            f"listed {sorted(listed.elements())}"
        )
    return problems


def analyze(language: Any) -> AnalysisResult:
    """Select and analyze a language folder through the public registration."""
    root = language.root
    registration: InterpreterRegistration = REGISTRATIONS[language.language]
    workspace, selection = select_sources(root, (root,), REGISTRY)
    everything = {path.resolve() for path in root.rglob("*") if path.is_file()}
    assert set(selection.files) == everything
    return registration.analyze(workspace, selection.files)


@pytest.mark.parametrize(("case", "language"), APPLICABLE)
def test_case_matches_graph(case: Any, language: Any) -> None:
    assert match_graph(case, language, analyze(language)) == []


def test_committed_tree_loads_case_001() -> None:
    (case,) = (item for item in COMMITTED if item.folder == "001-repeated-function-declarations")
    assert [(item.language, item.status) for item in case.languages] == [
        ("python", "SUPPORTED"),
        ("javascript", "SUPPORTED"),
        ("sql", "NOT_APPLICABLE"),
    ]
    roots = {item.language: item.root for item in case.languages}
    assert roots == {
        "python": CASES_ROOT / case.folder / "python",
        "javascript": CASES_ROOT / case.folder / "javascript",
        "sql": None,
    }


def test_committed_tree_without_sql_table_is_refused(tmp_path: Path) -> None:
    shutil.copytree(CASES_ROOT, tmp_path / "cases")
    toml = tmp_path / "cases" / COMMITTED[0].folder / "case.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text[: text.index("[sql]")], encoding="utf-8")
    with pytest.raises(CaseError, match=r"^001-repeated-function-declarations: .*'sql'"):
        catalog.load_cases(tmp_path / "cases", REGISTRY)


# --- loader rejections -----------------------------------------------------

HELPER_SOURCE = "def helper():\n    return 1\n"
EXPECT = '[{ symbol = "app.helper", kind = "function", at = "app.py:1" }]'
BASE_TOML = f"""\
title = "Tiny"
question = "Does it work?"

[python]
status = "SUPPORTED"
expect = {EXPECT}

[javascript]
status = "NOT_APPLICABLE"
reason = "None."

[sql]
status = "NOT_APPLICABLE"
reason = "None."
"""
NAME = "007-tiny"


def write_case(tmp_path: Path, toml: str = BASE_TOML, source: str = HELPER_SOURCE) -> Path:
    case = tmp_path / "cases" / NAME
    (case / "python").mkdir(parents=True)
    (case / "python" / "app.py").write_text(source, encoding="utf-8")
    (case / "case.toml").write_text(toml, encoding="utf-8")
    return case


def edit(case: Path, old: str, new: str) -> Path:
    toml = case / "case.toml"
    text = toml.read_text(encoding="utf-8")
    assert old in text
    toml.write_text(text.replace(old, new, 1), encoding="utf-8")
    return case


def with_expect(case: Path, facts: str) -> Path:
    return edit(case, EXPECT, f"[{facts}]")


def with_forbid(case: Path, facts: str) -> Path:
    return edit(case, f"expect = {EXPECT}", f"expect = {EXPECT}\nforbid = [{facts}]")


def known_gap(case: Path, gap: str | None) -> Path:
    edit(case, 'status = "SUPPORTED"', 'status = "KNOWN_GAP"\nreason = "Not yet."')
    if gap is not None:
        edit(case, f"expect = {EXPECT}", f"expect = {EXPECT}\ngap = {gap}")
    return case


def add_file(case: Path, relative: str) -> Path:
    path = case / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x = 1\n", encoding="utf-8")
    return case


def rename(case: Path, name: str) -> Path:
    return case.rename(case.with_name(name))


def duplicate_number(case: Path) -> Path:
    return shutil.copytree(case, case.with_name("007-zzz"))


def drop_javascript_table(case: Path) -> Path:
    toml = case / "case.toml"
    text = toml.read_text(encoding="utf-8")
    start, end = text.index("[javascript]"), text.index("[sql]")
    toml.write_text(text[:start] + text[end:], encoding="utf-8")
    return case


def prepend(case: Path, line: str) -> Path:
    toml = case / "case.toml"
    toml.write_text(line + "\n" + toml.read_text(encoding="utf-8"), encoding="utf-8")
    return case


def append(case: Path, text: str) -> Path:
    toml = case / "case.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + text, encoding="utf-8")
    return case


def remove_python_folder(case: Path) -> Path:
    shutil.rmtree(case / "python")
    return case


def make_javascript_applicable(case: Path) -> Path:
    edit(
        case,
        '[javascript]\nstatus = "NOT_APPLICABLE"\nreason = "None."',
        '[javascript]\nstatus = "SUPPORTED"',
    )
    return case


SYMBOL = 'symbol = "app.helper"'
EDGE = 'edge = "calls", from = "app"'
REJECTIONS: list[tuple[str, Callable[[Path], Path], str]] = [
    ("folder-name-no-number", lambda c: rename(c, "tiny"), r"folder name"),
    ("folder-name-uppercase", lambda c: rename(c, "007-Tiny"), r"folder name"),
    ("folder-name-two-digits", lambda c: rename(c, "07-tiny"), r"folder name"),
    ("duplicate-number", duplicate_number, r"number 007 is also used"),
    ("missing-case-toml", lambda c: (c / "case.toml").unlink() or c, r"missing case\.toml"),
    ("unparseable-case-toml", lambda c: edit(c, "[python]", "[python"), r"cannot read case\.toml"),
    (
        "unknown-top-level-key",
        lambda c: prepend(c, "colour = 1"),
        r"unknown top-level key 'colour'",
    ),
    ("query-output-key", lambda c: prepend(c, 'output = "x"'), r"unknown top-level key 'output'"),
    (
        "unregistered-language-table",
        lambda c: append(c, "\n[ruby]\nstatus = 'SUPPORTED'\n"),
        r"top-level key 'ruby'",
    ),
    ("missing-title", lambda c: edit(c, 'title = "Tiny"\n', ""), r"'title'"),
    ("empty-title", lambda c: edit(c, 'title = "Tiny"', 'title = ""'), r"'title'"),
    ("missing-question", lambda c: edit(c, 'question = "Does it work?"\n', ""), r"'question'"),
    (
        "empty-question",
        lambda c: edit(c, 'question = "Does it work?"', 'question = " "'),
        r"'question'",
    ),
    ("language-without-table", drop_javascript_table, r"language 'javascript' needs a table"),
    (
        "unknown-language-key",
        lambda c: edit(c, "[python]\n", "[python]\ncolour = 1\n"),
        r"unknown key 'colour' in language 'python'",
    ),
    (
        "missing-status",
        lambda c: edit(c, '[python]\nstatus = "SUPPORTED"\n', "[python]\n"),
        r"language 'python'.*status",
    ),
    ("unknown-status", lambda c: edit(c, '"SUPPORTED"', '"MAYBE"'), r"language 'python'.*status"),
    (
        "partial-without-reason",
        lambda c: edit(c, '"SUPPORTED"', '"PARTIAL"'),
        r"language 'python' 'reason'",
    ),
    (
        "not-applicable-empty-reason",
        lambda c: edit(
            c,
            'status = "NOT_APPLICABLE"\nreason = "None."',
            'status = "NOT_APPLICABLE"\nreason = ""',
        ),
        r"language 'javascript' 'reason'",
    ),
    (
        "not-applicable-with-expect",
        lambda c: edit(c, "[javascript]\n", "[javascript]\nexpect = []\n"),
        r"language 'javascript'.*'expect'",
    ),
    (
        "not-applicable-with-forbid",
        lambda c: edit(c, "[javascript]\n", "[javascript]\nforbid = []\n"),
        r"language 'javascript'.*'forbid'",
    ),
    (
        "not-applicable-with-gap",
        lambda c: edit(c, "[javascript]\n", "[javascript]\ngap = []\n"),
        r"language 'javascript'.*'gap'",
    ),
    (
        "not-applicable-with-diagnostics",
        lambda c: edit(c, "[javascript]\n", "[javascript]\ndiagnostics = []\n"),
        r"language 'javascript'.*'diagnostics'",
    ),
    (
        "applicable-without-expect",
        lambda c: edit(c, f"expect = {EXPECT}\n", ""),
        r"language 'python' 'expect'",
    ),
    ("applicable-empty-expect", lambda c: with_expect(c, ""), r"language 'python' 'expect'"),
    ("known-gap-without-gap", lambda c: known_gap(c, None), r"language 'python' 'gap'"),
    ("known-gap-empty-gap", lambda c: known_gap(c, "[]"), r"language 'python' 'gap'"),
    (
        "gap-on-supported",
        lambda c: edit(
            c, f"expect = {EXPECT}", f'expect = {EXPECT}\ngap = [{{ {EDGE}, to = "app.helper" }}]'
        ),
        r"language 'python' has gap",
    ),
    (
        "folder-for-not-applicable",
        lambda c: add_file(c, "javascript/app.js") and c,
        r"language 'javascript'.*has a folder",
    ),
    ("missing-folder-for-applicable", remove_python_folder, r"language 'python'.*no folder"),
    ("javascript-missing-folder", make_javascript_applicable, r"language 'javascript'.*no folder"),
    ("readme-entry", lambda c: add_file(c, "README.md"), r"unexpected entry 'README\.md'"),
    (
        "unregistered-language-folder",
        lambda c: add_file(c, "ruby/app.rb"),
        r"unexpected entry 'ruby'",
    ),
    (
        "wrong-suffix",
        lambda c: add_file(c, "python/notes.txt"),
        r"language 'python' file 'notes\.txt'",
    ),
    ("test-prefix-name", lambda c: add_file(c, "python/test_app.py"), r"'test_app\.py'.*pytest"),
    ("test-suffix-name", lambda c: add_file(c, "python/app_test.py"), r"'app_test\.py'.*pytest"),
    ("conftest-name", lambda c: add_file(c, "python/conftest.py"), r"'conftest\.py'.*pytest"),
    (
        "fact-neither-symbol-nor-edge",
        lambda c: with_expect(c, '{ kind = "function" }'),
        r"expect fact 1.*exactly one",
    ),
    (
        "fact-both-symbol-and-edge",
        lambda c: with_expect(c, f'{{ {SYMBOL}, {EDGE}, to = "app.helper" }}'),
        r"expect fact 1.*exactly one",
    ),
    (
        "fact-unknown-key",
        lambda c: with_expect(c, f'{{ {SYMBOL}, colour = "red" }}'),
        r"expect fact 1 has unknown key 'colour'",
    ),
    (
        "symbol-fact-edge-key",
        lambda c: with_expect(c, f'{{ {SYMBOL}, to = "app.helper" }}'),
        r"unknown key 'to'",
    ),
    (
        "edge-fact-symbol-key",
        lambda c: with_expect(c, f'{{ {EDGE}, to = "app.helper", kind = "function" }}'),
        r"unknown key 'kind'",
    ),
    ("fact-wrong-type", lambda c: with_expect(c, "{ symbol = 1 }"), r"'symbol' must be a string"),
    (
        "role-true",
        lambda c: with_expect(c, f"{{ {SYMBOL}, role = true }}"),
        r"'role' must be a string or false",
    ),
    (
        "role-number",
        lambda c: with_expect(c, f"{{ {SYMBOL}, role = 3 }}"),
        r"'role' must be a string or false",
    ),
    (
        "unknown-symbol-kind",
        lambda c: with_expect(c, f'{{ {SYMBOL}, kind = "fn" }}'),
        r"unknown symbol kind 'fn'",
    ),
    (
        "unknown-relationship-kind",
        lambda c: with_expect(c, f'{{ {EDGE}, to = "app.helper" }}'.replace("calls", "callz")),
        r"unknown relationship 'callz'",
    ),
    (
        "edge-both-to-and-unresolved",
        lambda c: with_expect(c, f'{{ {EDGE}, to = "a", unresolved = "b" }}'),
        r"both 'to' and 'unresolved'",
    ),
    (
        "expect-edge-without-target",
        lambda c: with_expect(c, f"{{ {EDGE} }}"),
        r"expect fact 1 needs 'to' or 'unresolved'",
    ),
    (
        "gap-edge-without-target",
        lambda c: known_gap(c, f"[{{ {EDGE} }}]"),
        r"gap fact 1 needs 'to' or 'unresolved'",
    ),
    (
        "at-on-contains",
        lambda c: with_expect(
            c, '{ edge = "contains", from = "app", to = "app.helper", at = "app.py:1" }'
        ),
        r"'at' on contains",
    ),
    (
        "to-at-with-unresolved",
        lambda c: with_expect(c, f'{{ {EDGE}, unresolved = "x", to_at = "app.py:1" }}'),
        r"'to_at' with 'unresolved'",
    ),
    (
        "forbid-symbol-without-at",
        lambda c: with_forbid(c, f"{{ {SYMBOL} }}"),
        r"forbid symbol without 'at'",
    ),
    (
        "at-malformed",
        lambda c: with_expect(c, f'{{ {SYMBOL}, at = "app.py" }}'),
        r"'at' must be 'path:line'",
    ),
    (
        "at-missing-file",
        lambda c: with_expect(c, f'{{ {SYMBOL}, at = "gone.py:1" }}'),
        r"'at' names a missing file",
    ),
    (
        "at-line-zero",
        lambda c: with_expect(c, f'{{ {SYMBOL}, at = "app.py:0" }}'),
        r"'at' line is out of range",
    ),
    (
        "at-line-beyond-file",
        lambda c: with_expect(c, f'{{ {SYMBOL}, at = "app.py:3" }}'),
        r"'at' line is out of range",
    ),
    (
        "to-at-beyond-file",
        lambda c: with_expect(c, f'{{ {EDGE}, to = "app.helper", to_at = "app.py:9" }}'),
        r"'to_at' line is out of range",
    ),
    (
        "to-at-missing-file",
        lambda c: with_expect(c, f'{{ {EDGE}, to = "app.helper", to_at = "gone.py:1" }}'),
        r"'to_at' names a missing file",
    ),
    (
        "diagnostic-missing-key",
        lambda c: edit(
            c,
            f"expect = {EXPECT}",
            f'expect = {EXPECT}\ndiagnostics = [{{ code = "parse-error" }}]',
        ),
        r"diagnostics entry 1 is missing 'at'",
    ),
    (
        "diagnostic-unknown-key",
        lambda c: edit(
            c,
            f"expect = {EXPECT}",
            "expect = "
            + EXPECT
            + '\ndiagnostics = [{ code = "parse-error", at = "app.py:1", text = "x" }]',
        ),
        r"diagnostics entry 1 has unknown key 'text'",
    ),
    (
        "diagnostic-unknown-code",
        lambda c: edit(
            c,
            f"expect = {EXPECT}",
            f'expect = {EXPECT}\ndiagnostics = [{{ code = "nope", at = "app.py:1" }}]',
        ),
        r"unknown code 'nope'",
    ),
    (
        "diagnostic-malformed-at",
        lambda c: edit(
            c,
            f"expect = {EXPECT}",
            f'expect = {EXPECT}\ndiagnostics = [{{ code = "parse-error", at = "1" }}]',
        ),
        r"diagnostics entry 1 'at' must be 'path:line'",
    ),
]


def test_unmutated_case_loads(tmp_path: Path) -> None:
    write_case(tmp_path)
    (case,) = catalog.load_cases(tmp_path / "cases", REGISTRY)
    assert case.folder == NAME
    assert case.number == 7
    assert [item.status for item in case.languages] == [
        "SUPPORTED",
        "NOT_APPLICABLE",
        "NOT_APPLICABLE",
    ]


@pytest.mark.parametrize(
    ("mutate", "item"), [pytest.param(m, i, id=name) for name, m, i in REJECTIONS]
)
def test_loader_rejects(tmp_path: Path, mutate: Callable[[Path], Path], item: str) -> None:
    broken = mutate(write_case(tmp_path))
    with pytest.raises(CaseError, match=rf"^{re.escape(broken.name)}: .*{item}"):
        catalog.load_cases(tmp_path / "cases", REGISTRY)


# --- runner failures and matching rules -------------------------------------

CALL_SOURCE = "def helper():\n    return 1\n\n\ndef caller():\n    return helper()\n"
CALL = '{ edge = "calls", from = "app.caller", to = "app.helper", at = "app.py:6" }'
SYMBOLS = '{ symbol = "app.helper", kind = "function", at = "app.py:1" }'


def run(tmp_path: Path, python_table: str, source: str = CALL_SOURCE) -> list[str]:
    toml = (
        'title = "Tiny"\nquestion = "Does it work?"\n\n[python]\n'
        + python_table
        + '\n\n[javascript]\nstatus = "NOT_APPLICABLE"\nreason = "None."\n\n'
        + '[sql]\nstatus = "NOT_APPLICABLE"\nreason = "None."\n'
    )
    write_case(tmp_path, toml, source)
    (case,) = catalog.load_cases(tmp_path / "cases", REGISTRY)
    language = case.languages[0]
    return match_graph(case, language, analyze(language))


def supported(*lines: str) -> str:
    return 'status = "SUPPORTED"\n' + "\n".join(lines)


SYMBOLS_CALLER = '{ symbol = "app.caller", at = "app.py:1" }'
VALID = supported(f"expect = [{SYMBOLS}, {CALL}]")
RUNNER_FAILURES = [
    (
        "expect-wrong-target",
        supported(f"expect = [{CALL.replace('app.helper', 'app.nowhere')}]"),
        "matched 0",
    ),
    ("forbid-present", supported(f"expect = [{SYMBOLS}]", f"forbid = [{CALL}]"), "forbid fact"),
    (
        "gap-present",
        'status = "KNOWN_GAP"\nreason = "Not yet."\n' + f"expect = [{SYMBOLS}]\ngap = [{CALL}]",
        "gap fact",
    ),
    (
        "diagnostic-unreported",
        supported(
            f"expect = [{SYMBOLS}]", 'diagnostics = [{ code = "parse-error", at = "app.py:1" }]'
        ),
        "diagnostics differ",
    ),
    (
        "forbid-absent-owner",
        supported(
            f"expect = [{SYMBOLS}]",
            'forbid = [{ edge = "calls", from = "app.nothing", to = "app.helper" }]',
        ),
        "absent owner",
    ),
    (
        "forbid-absent-target",
        supported(
            f"expect = [{SYMBOLS}]",
            'forbid = [{ edge = "calls", from = "app.caller", to = "app.missing" }]',
        ),
        "absent target",
    ),
    (
        "gap-absent-owner",
        'status = "KNOWN_GAP"\nreason = "Not yet."\n'
        + f"expect = [{SYMBOLS}]\n"
        + 'gap = [{ edge = "calls", from = "app.nothing", to = "app.helper" }]',
        "absent owner",
    ),
]


def test_valid_tiny_case_has_no_problems(tmp_path: Path) -> None:
    assert run(tmp_path, VALID) == []


@pytest.mark.parametrize(
    ("table", "message"), [pytest.param(t, m, id=n) for n, t, m in RUNNER_FAILURES]
)
def test_runner_reports_each_failure(tmp_path: Path, table: str, message: str) -> None:
    problems = run(tmp_path, table)
    assert len(problems) == 1
    assert problems[0].startswith(f"{NAME}/python: ")
    assert message in problems[0]


UNRESOLVED_SOURCE = "def caller():\n    return missing()\n"
UNRESOLVED_FORBID = '{{ edge = "references", from = "app.caller", unresolved = "{text}" }}'


def test_forbid_of_an_absent_unresolved_reference_reports_nothing(tmp_path: Path) -> None:
    table = supported(
        f"expect = [{SYMBOLS_CALLER}]", f"forbid = [{UNRESOLVED_FORBID.format(text='other')}]"
    )
    assert run(tmp_path, table, UNRESOLVED_SOURCE) == []


def test_forbid_of_a_present_unresolved_reference_is_reported(tmp_path: Path) -> None:
    table = supported(
        f"expect = [{SYMBOLS_CALLER}]", f"forbid = [{UNRESOLVED_FORBID.format(text='missing')}]"
    )
    problems = run(tmp_path, table, UNRESOLVED_SOURCE)
    assert len(problems) == 1
    assert "is present" in problems[0]


def test_unexpected_parse_error_is_reported(tmp_path: Path) -> None:
    problems = run(
        tmp_path, supported('expect = [{ symbol = "app", at = "app.py:1" }]'), "def (:\n"
    )
    assert any("diagnostics differ" in problem and "parse-error" in problem for problem in problems)


TWIN_SOURCE = (
    "def twin():\n    return 1\n\n\ndef twin():\n    return 2\n\n\n"
    "class Box:\n    @property\n    def value(self):\n        return 1\n"
)
TWIN_CASES = [
    ("label-shared-by-two-symbols", '{ symbol = "app.twin" }', ["matched 2"]),
    ("at-tells-them-apart", '{ symbol = "app.twin", at = "app.py:5" }', []),
    ("kind-compared", '{ symbol = "app.twin", at = "app.py:5", kind = "class" }', ["matched 0"]),
    (
        "shared-contains-target",
        '{ edge = "contains", from = "app", to = "app.twin" }',
        ["matched 2"],
    ),
    (
        "to-at-selects-one",
        '{ edge = "contains", from = "app", to = "app.twin", to_at = "app.py:5" }',
        [],
    ),
    ("from-file-path", '{ edge = "contains", from = "app.py", to = "app" }', []),
    ("from-module-label", '{ edge = "contains", from = "app", to = "app.Box" }', []),
    ("role-compared", '{ symbol = "app.Box.value", role = "property" }', []),
    ("wrong-role", '{ symbol = "app.Box.value", role = "setter" }', ["matched 0"]),
    ("role-false-on-roleless-symbol", '{ symbol = "app.Box", role = false }', []),
    ("role-false-on-symbol-with-role", '{ symbol = "app.Box.value", role = false }', ["matched 0"]),
]


@pytest.mark.parametrize(("fact", "messages"), [pytest.param(f, m, id=n) for n, f, m in TWIN_CASES])
def test_matching_rules(tmp_path: Path, fact: str, messages: list[str]) -> None:
    problems = run(tmp_path, supported(f"expect = [{fact}]"), TWIN_SOURCE)
    assert len(problems) == len(messages)
    for problem, message in zip(problems, messages, strict=True):
        assert message in problem


def test_edge_at_matches_evidence_line_not_declaration(tmp_path: Path) -> None:
    wrong_line = CALL.replace("app.py:6", "app.py:5")
    assert "matched 0" in run(tmp_path, supported(f"expect = [{wrong_line}]"))[0]


BROKEN_SOURCE = "def (:\n"
PARSE_ERROR = '{ code = "parse-error", at = "app.py:1" }'


def diagnostics_problems(tmp_path: Path, listed: list[str]) -> list[str]:
    table = supported(f"expect = [{SYMBOLS}]", f"diagnostics = [{', '.join(listed)}]")
    return [problem for problem in run(tmp_path, table, BROKEN_SOURCE) if "diagnostics" in problem]


def test_listed_diagnostic_matching_the_report_is_accepted(tmp_path: Path) -> None:
    assert diagnostics_problems(tmp_path, [PARSE_ERROR]) == []


def test_diagnostics_are_counted_with_multiplicity(tmp_path: Path) -> None:
    (problem,) = diagnostics_problems(tmp_path, [PARSE_ERROR, PARSE_ERROR])
    assert "diagnostics differ" in problem


def test_gap_edge_target_need_not_exist(tmp_path: Path) -> None:
    gap = '{ edge = "calls", from = "app.caller", to = "app.not_yet" }'
    table = 'status = "KNOWN_GAP"\nreason = "Not yet."\n' + f"expect = [{SYMBOLS}]\ngap = [{gap}]"
    assert run(tmp_path, table) == []


# --- generated page --------------------------------------------------------

RENDER_SOURCE = 'FENCE = "```"\n\n\ndef helper():\n    return 1\n'
RENDER_TOML = """\
title = "Tiny | goal"
question = "Does the page show it?"

[python]
status = "KNOWN_GAP"
reason = "Not recorded yet."
expect = [{ symbol = "app.helper", kind = "function", at = "app.py:4" }]
forbid = [{ edge = "calls", from = "app.helper", unresolved = "other", at = "app.py:5" }]
gap = [{ edge = "calls", from = "app.helper", to = "app.later", at = "app.py:5" }]

[javascript]
status = "NOT_APPLICABLE"
reason = "No such operation."

[sql]
status = "NOT_APPLICABLE"
reason = "No such operation."
"""
COMMAND = "python3 scripts/generate_interpreter_catalog.py"


def test_render_shows_vocabulary_table_sources_and_fact_groups(tmp_path: Path) -> None:
    write_case(tmp_path, RENDER_TOML, RENDER_SOURCE)
    page = catalog.render(catalog.load_cases(tmp_path / "cases", REGISTRY))
    ordered = [
        "# Interpreter edge-case catalog",
        COMMAND,
        "`SUPPORTED`",
        "`PARTIAL`",
        "`UNSUPPORTED`",
        "`KNOWN_GAP`",
        "`NOT_APPLICABLE`",
        "| [007](#007--tiny--goal) | Tiny \\| goal | KNOWN_GAP | NOT_APPLICABLE | NOT_APPLICABLE |",
        "### 007 \u2014 Tiny | goal",
        "#### python \u2014 KNOWN_GAP",
        "`app.py`",
        '````python\nFENCE = "```"',
        "**Recorded today**",
        "**Must not be recorded**",
        "**Missing today (known gap)**",
        "#### javascript \u2014 NOT_APPLICABLE\n\nNo such operation.\n",
    ]
    position = -1
    for part in ordered:
        found = page.find(part, position + 1)
        assert found > position, part
        position = found
    gap_sentence = "`app.later`"
    assert page.count(gap_sentence) == 1
    assert page.index("**Missing today (known gap)**") < page.index(gap_sentence)
    assert page.index(gap_sentence) < page.index("#### javascript")
    assert "Reported diagnostics" not in page
    assert page.endswith("\n") and not page.endswith("\n\n")


def assert_page_current(page: Path, cases: Any) -> None:
    assert page.read_text(encoding="utf-8") == catalog.render(cases), (
        f"{page.name} is out of date; regenerate it with: {catalog.REGENERATE_COMMAND}"
    )


def test_catalog_page_is_current() -> None:
    assert_page_current(catalog.PAGE, COMMITTED)


def test_page_comparison_passes_when_unchanged_and_fails_with_the_command(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text(catalog.render(COMMITTED), encoding="utf-8")
    assert_page_current(page, COMMITTED)
    page.write_text(page.read_text(encoding="utf-8").replace("Case", "Cass", 1), encoding="utf-8")
    with pytest.raises(AssertionError, match=re.escape(COMMAND)):
        assert_page_current(page, COMMITTED)


def test_main_writes_the_rendered_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page = tmp_path / "page.md"
    monkeypatch.setattr(catalog, "PAGE", page)
    catalog.main()
    assert page.read_text(encoding="utf-8") == catalog.render(COMMITTED)
