#!/usr/bin/env python3
"""Load and validate the interpreter conformance cases.

Each case is a folder under ``tests/fixtures/conformance/`` named
``NNN-short-name`` that holds a ``case.toml`` and one analysis-root folder per
registered language.  This module only reads and validates those folders and
returns plain frozen dataclasses; it performs no analysis.  The conformance
test owns analysis and fact matching.

TOML is read through :func:`minotaur.config.read_toml_file`.  Every refusal is
a :class:`CaseError` whose message starts with the case folder name.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from minotaur.config import ConfigError, read_toml_file
from minotaur.graph_model.provenance import RelationshipKind, SymbolKind
from minotaur.language_interpreter.contract import DiagnosticCode
from minotaur.language_interpreter.registry import InterpreterRegistration, InterpreterRegistry
from minotaur.query.sql import CURRENT_SQL_DEPENDENCY_KINDS

CASE_FILE = "case.toml"
NAMESPACE_PREFIX = "minotaur-"
STATUSES = ("SUPPORTED", "PARTIAL", "UNSUPPORTED", "KNOWN_GAP", "NOT_APPLICABLE")
RELATIONSHIP_KINDS = frozenset(
    {kind.value for kind in RelationshipKind} | set(CURRENT_SQL_DEPENDENCY_KINDS)
)
# The SQL kinds are the ones the SQL analysis guide documents.
SYMBOL_KINDS = frozenset(
    {kind.value for kind in SymbolKind}
    | {"sql:schema", "sql:table", "sql:view", "sql:procedure", "sql:function"}
)
DIAGNOSTIC_CODES = frozenset(code.value for code in DiagnosticCode)

_FOLDER_NAME = re.compile(r"^(\d{3})-[a-z0-9]+(-[a-z0-9]+)*$")
_LOCATION = re.compile(r"^(?P<path>.+):(?P<line>\d+)$")
_LANGUAGE_KEYS = frozenset({"status", "reason", "expect", "forbid", "gap", "diagnostics"})
_SYMBOL_FACT_KEYS = frozenset({"symbol", "kind", "at", "role"})
_EDGE_FACT_KEYS = frozenset({"edge", "from", "to", "unresolved", "to_at", "at"})
_DIAGNOSTIC_KEYS = frozenset({"code", "at"})
_PYTEST_NAMES = (
    re.compile(r"^test_.*\.py$"),
    re.compile(r"^.*_test\.py$"),
    re.compile(r"^conftest\.py$"),
)


class CaseError(ValueError):
    """A conformance case is malformed; the message starts with its folder."""


@dataclass(frozen=True)
class SymbolFact:
    """A symbol the case expects, forbids or lists as a gap."""

    symbol: str
    kind: str | None = None
    at: str | None = None
    role: str | bool | None = None


@dataclass(frozen=True)
class EdgeFact:
    """A relationship the case expects, forbids or lists as a gap."""

    edge: str
    source: str
    to: str | None = None
    unresolved: str | None = None
    to_at: str | None = None
    at: str | None = None


Fact = SymbolFact | EdgeFact


@dataclass(frozen=True)
class DiagnosticFact:
    """One reported diagnostic: its code and ``path:line`` location."""

    code: str
    at: str


@dataclass(frozen=True)
class LanguageCase:
    """One registered language's status and facts within a case."""

    language: str
    namespace: str
    status: str
    reason: str | None
    root: Path | None
    expect: tuple[Fact, ...]
    forbid: tuple[Fact, ...]
    gap: tuple[Fact, ...]
    diagnostics: tuple[DiagnosticFact, ...]


@dataclass(frozen=True)
class Case:
    """A loaded case, with its languages in registry order."""

    folder: str
    number: int
    title: str
    question: str
    languages: tuple[LanguageCase, ...]


def short_name(namespace: str) -> str:
    """The language's folder and table name: the namespace without its prefix."""
    return namespace.removeprefix(NAMESPACE_PREFIX)


def load_cases(cases_root: Path, registry: InterpreterRegistry) -> tuple[Case, ...]:
    """Load every ``NNN-name`` case folder in number order, or raise."""
    languages = {short_name(item.namespace): item for item in registry.registrations}
    folders = sorted(path for path in cases_root.iterdir() if path.is_dir())
    seen: dict[str, str] = {}
    cases: list[Case] = []
    for folder in folders:
        match = _FOLDER_NAME.fullmatch(folder.name)
        if match is None:
            raise CaseError(f"{folder.name}: folder name must match NNN-short-name")
        number = match.group(1)
        if number in seen:
            raise CaseError(f"{folder.name}: number {number} is also used by {seen[number]}")
        seen[number] = folder.name
        cases.append(_load_case(folder, int(number), languages))
    return tuple(sorted(cases, key=lambda case: case.number))


def _load_case(folder: Path, number: int, languages: Mapping[str, InterpreterRegistration]) -> Case:
    name = folder.name
    data = _read_case_file(folder)
    for key in data:
        if key not in ("title", "question") and key not in languages:
            raise CaseError(f"{name}: unknown top-level key {key!r}")
    title = _required_text(data, "title", name)
    question = _required_text(data, "question", name)
    for entry in sorted(folder.iterdir()):
        if entry.name == CASE_FILE and entry.is_file():
            continue
        if entry.name in languages and entry.is_dir():
            continue
        raise CaseError(f"{name}: unexpected entry {entry.name!r}")
    loaded = []
    for language, registration in languages.items():
        table = data.get(language)
        if not isinstance(table, dict):
            raise CaseError(f"{name}: language {language!r} needs a table")
        loaded.append(
            _load_language(
                folder,
                language,
                registration.namespace,
                registration.extension,
                table,
            )
        )
    return Case(name, number, title, question, tuple(loaded))


def _read_case_file(folder: Path) -> dict[str, object]:
    path = folder / CASE_FILE
    if not path.is_file():
        raise CaseError(f"{folder.name}: missing {CASE_FILE}")
    try:
        return read_toml_file(path)
    except ConfigError as error:
        raise CaseError(f"{folder.name}: cannot read {CASE_FILE}: {error}") from error


def _required_text(table: Mapping[str, object], key: str, where: str, label: str = "") -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CaseError(f"{where}: {label}{key!r} must be a non-empty string")
    return value


def _load_language(
    folder: Path, language: str, namespace: str, extension: str, table: dict[str, object]
) -> LanguageCase:
    name = folder.name
    for key in table:
        if key not in _LANGUAGE_KEYS:
            raise CaseError(f"{name}: unknown key {key!r} in language {language!r}")
    status = table.get("status")
    if status not in STATUSES:
        raise CaseError(f"{name}: language {language!r} has a missing or unknown status")
    assert isinstance(status, str)
    reason: str | None = None
    if status != "SUPPORTED" or "reason" in table:
        reason = _required_text(table, "reason", name, f"language {language!r} ")
    root = folder / language
    if status == "NOT_APPLICABLE":
        for key in ("expect", "forbid", "gap", "diagnostics"):
            if key in table:
                raise CaseError(f"{name}: language {language!r} is NOT_APPLICABLE and has {key!r}")
        if root.exists():
            raise CaseError(f"{name}: language {language!r} is NOT_APPLICABLE but has a folder")
        return LanguageCase(language, namespace, status, reason, None, (), (), (), ())
    if not root.is_dir():
        raise CaseError(f"{name}: language {language!r} has status {status} but no folder")
    lengths = _check_sources(name, language, root, extension)
    expect = _load_facts(name, language, "expect", table, lengths, required=True)
    forbid = _load_facts(name, language, "forbid", table, lengths)
    if status == "KNOWN_GAP":
        gap = _load_facts(name, language, "gap", table, lengths, required=True)
    elif "gap" in table:
        raise CaseError(f"{name}: language {language!r} has gap but is not KNOWN_GAP")
    else:
        gap = ()
    diagnostics = _load_diagnostics(name, language, table, lengths)
    return LanguageCase(language, namespace, status, reason, root, expect, forbid, gap, diagnostics)


def _check_sources(name: str, language: str, root: Path, extension: str) -> dict[str, int]:
    """Check every file in a language folder and return its line counts."""
    lengths: dict[str, int] = {}
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            continue
        relative = path.relative_to(root).as_posix()
        if path.suffix.lower() != extension:
            raise CaseError(
                f"{name}: language {language!r} file {relative!r} does not have extension "
                f"{extension!r}"
            )
        if path.suffix == ".py" and any(rule.match(path.name) for rule in _PYTEST_NAMES):
            raise CaseError(f"{name}: language {language!r} file {relative!r} is a pytest name")
        lengths[relative] = len(path.read_text(encoding="utf-8").splitlines())
    return lengths


def _check_location(
    value: object, name: str, language: str, where: str, lengths: Mapping[str, int]
) -> str:
    match = _LOCATION.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise CaseError(f"{name}: language {language!r} {where} must be 'path:line': {value!r}")
    path, line = match.group("path"), int(match.group("line"))
    if path not in lengths:
        raise CaseError(f"{name}: language {language!r} {where} names a missing file: {value!r}")
    if not 1 <= line <= lengths[path]:
        raise CaseError(f"{name}: language {language!r} {where} line is out of range: {value!r}")
    assert isinstance(value, str)
    return value


def _load_facts(
    name: str,
    language: str,
    list_name: str,
    table: Mapping[str, object],
    lengths: Mapping[str, int],
    *,
    required: bool = False,
) -> tuple[Fact, ...]:
    entries = table.get(list_name, [])
    if not isinstance(entries, list) or (required and not entries):
        raise CaseError(f"{name}: language {language!r} {list_name!r} must be a non-empty list")
    facts: list[Fact] = []
    for index, entry in enumerate(entries, start=1):
        where = f"{list_name} fact {index}"
        if not isinstance(entry, dict):
            raise CaseError(f"{name}: language {language!r} {where} must be a table")
        facts.append(_load_fact(name, language, list_name, where, entry, lengths))
    return tuple(facts)


def _text(entry: Mapping[str, object], key: str, name: str, language: str, where: str) -> str:
    value = entry[key]
    if not isinstance(value, str) or not value:
        raise CaseError(f"{name}: language {language!r} {where} {key!r} must be a string")
    return value


def _load_fact(
    name: str,
    language: str,
    list_name: str,
    where: str,
    entry: dict[str, object],
    lengths: Mapping[str, int],
) -> Fact:
    has_symbol, has_edge = "symbol" in entry, "edge" in entry
    if has_symbol == has_edge:
        raise CaseError(
            f"{name}: language {language!r} {where} needs exactly one of 'symbol' and 'edge'"
        )
    allowed = _SYMBOL_FACT_KEYS if has_symbol else _EDGE_FACT_KEYS | {"from"}
    for key in entry:
        if key not in allowed:
            raise CaseError(f"{name}: language {language!r} {where} has unknown key {key!r}")

    def bad(message: str) -> CaseError:
        return CaseError(f"{name}: language {language!r} {where} {message}")

    def text(key: str) -> str | None:
        return _text(entry, key, name, language, where) if key in entry else None

    def location(key: str) -> str | None:
        if key not in entry:
            return None
        return _check_location(entry[key], name, language, f"{where} {key!r}", lengths)

    if has_symbol:
        symbol = text("symbol")
        kind = text("kind")
        if kind is not None and kind not in SYMBOL_KINDS:
            raise bad(f"has unknown symbol kind {kind!r}")
        role = entry.get("role")
        if "role" in entry and role is not False and (not isinstance(role, str) or not role):
            raise bad("'role' must be a string or false")
        at = location("at")
        if list_name == "forbid" and at is None:
            raise bad("is a forbid symbol without 'at'")
        assert symbol is not None
        return SymbolFact(symbol, kind, at, role if "role" in entry else None)

    edge = text("edge")
    source = text("from")
    if edge not in RELATIONSHIP_KINDS:
        raise CaseError(f"{name}: language {language!r} {where} has unknown relationship {edge!r}")
    if source is None:
        raise CaseError(f"{name}: language {language!r} {where} needs 'from'")
    to, unresolved = text("to"), text("unresolved")
    if to is not None and unresolved is not None:
        raise CaseError(f"{name}: language {language!r} {where} has both 'to' and 'unresolved'")
    if to is None and unresolved is None and list_name != "forbid":
        raise CaseError(f"{name}: language {language!r} {where} needs 'to' or 'unresolved'")
    if edge == "contains" and "at" in entry:
        raise CaseError(f"{name}: language {language!r} {where} has 'at' on contains")
    if unresolved is not None and "to_at" in entry:
        raise CaseError(f"{name}: language {language!r} {where} has 'to_at' with 'unresolved'")
    assert edge is not None
    return EdgeFact(edge, source, to, unresolved, location("to_at"), location("at"))


def _load_diagnostics(
    name: str, language: str, table: Mapping[str, object], lengths: Mapping[str, int]
) -> tuple[DiagnosticFact, ...]:
    entries = table.get("diagnostics", [])
    if not isinstance(entries, list):
        raise CaseError(f"{name}: language {language!r} 'diagnostics' must be a list")
    loaded: list[DiagnosticFact] = []
    for index, entry in enumerate(entries, start=1):
        where = f"diagnostics entry {index}"
        if not isinstance(entry, dict):
            raise CaseError(f"{name}: language {language!r} {where} must be a table")
        for key in entry:
            if key not in _DIAGNOSTIC_KEYS:
                raise CaseError(f"{name}: language {language!r} {where} has unknown key {key!r}")
        for key in _DIAGNOSTIC_KEYS:
            if key not in entry:
                raise CaseError(f"{name}: language {language!r} {where} is missing {key!r}")
        code = entry["code"]
        if code not in DIAGNOSTIC_CODES:
            raise CaseError(f"{name}: language {language!r} {where} has unknown code {code!r}")
        at = _check_location(entry["at"], name, language, f"{where} 'at'", lengths)
        assert isinstance(code, str)
        loaded.append(DiagnosticFact(code, at))
    return tuple(loaded)
