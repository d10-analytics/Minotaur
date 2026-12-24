"""End-to-end behavior for the language-neutral analysis CLI."""

from __future__ import annotations

import ast
import errno
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from minotaur import cli, git
from minotaur.graph_model import loading
from minotaur.graph_model.loading import load_graph_file, stamp_path
from minotaur.language_interpreter import ANALYZER_SEMANTICS_VERSION, registry
from minotaur.language_interpreter.contract import Diagnostic, DiagnosticCode, DiagnosticSeverity
from minotaur.language_interpreter.sql import interpreter as sql_interpreter

if TYPE_CHECKING:
    from conftest import InterpreterFault


def _write(root: Path, path: str, source: str) -> Path:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return target


def _run(
    root: Path, output: Path, *targets: Path, force: bool = False
) -> subprocess.CompletedProcess[str]:
    command = [
        sys.executable,
        "-m",
        "minotaur",
        "analyze",
        "--root",
        str(root),
        "--output",
        str(output),
    ]
    if force:
        command.append("--force")
    command.extend(str(target) for target in targets)
    return subprocess.run(command, text=True, capture_output=True, check=False)


def _paths(output: Path) -> set[str]:
    graph = json.loads(output.read_text(encoding="utf-8"))
    return {node["path"] for node in graph["nodes"] if node["node_class"] == "file"}


def _declared_distribution_name() -> str:
    """Return ``[project].name`` from the checkout's ``pyproject.toml``."""
    # A text match rather than ``tomllib``: that module is 3.11+, and importing
    # it would drop this whole module from a run on the declared 3.10 floor.
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    table = text.split("[project]", 1)[1].split("\n[", 1)[0]
    match = re.search(r'^name = "([^"]+)"\s*$', table, re.MULTILINE)
    assert match, "pyproject.toml declares no [project].name"
    return match.group(1)


def _distribution_is_installed() -> bool:
    """Report whether this interpreter has the Minotaur distribution installed."""
    try:
        metadata.distribution(_declared_distribution_name())
    except metadata.PackageNotFoundError:
        return False
    return True


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )


def test_selected_mixed_targets_are_deduplicated_and_leave_unselected_imports_unresolved(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    app = _write(root, "selected/app.py", "from other import helper\nhelper()\n")
    _write(root, "selected/readme.txt", "not source\n")
    _write(root, "other.py", "def helper():\n    return 1\n")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root / "selected", app)

    assert completed.returncode == 0, completed.stderr
    assert _paths(output) == {"selected/app.py"}
    graph = json.loads(output.read_text(encoding="utf-8"))
    assert {
        node["reference_text"]
        for node in graph["nodes"]
        if node["node_class"] == "unresolved-reference"
    } == {"helper", "other.helper"}


def test_unsupported_explicit_file_fails_but_recursive_unsupported_files_are_ignored(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    _write(root, "supported.py", "pass\n")
    unsupported = _write(root, "notes.txt", "text\n")
    output = tmp_path / "graph.json"

    clean = _run(root, output, root)
    unsupported_result = _run(root, tmp_path / "rejected.json", unsupported)

    assert clean.returncode == 0, clean.stderr
    assert _paths(output) == {"supported.py"}
    assert unsupported_result.returncode == 2
    assert "unsupported source file" in unsupported_result.stderr
    assert not (tmp_path / "rejected.json").exists()


def test_valid_selection_with_no_registered_files_writes_empty_canonical_graph(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    _write(root, "notes.txt", "not Python\n")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root)

    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    assert json.loads(output.read_text(encoding="utf-8")) == {
        "coordinate_encoding": "utf-8",
        "format": "minotaur-graph",
        "format_version": "0.1.0",
        "generated_by": {"name": "minotaur", "version": ANALYZER_SEMANTICS_VERSION},
        "extensions": {"minotaur": {"selection": ["."]}},
        "nodes": [],
        "relationships": [],
    }


def test_non_empty_python_selection_keeps_python_producer(tmp_path: Path) -> None:
    root = tmp_path / "source"
    _write(root, "app.py", "value = 1\n")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root)

    assert completed.returncode == 0, completed.stderr
    graph = json.loads(output.read_text(encoding="utf-8"))
    assert graph["generated_by"]["name"] == "minotaur-python"


def test_javascript_selection_dispatches_and_mixed_selection_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "source"
    _write(root, "app.js", "export function app() {}\n")
    output = tmp_path / "javascript.json"

    javascript = _run(root, output, root)

    assert javascript.returncode == 0, javascript.stderr
    graph = json.loads(output.read_text(encoding="utf-8"))
    validated = load_graph_file(output).document
    assert graph["generated_by"]["name"] == "minotaur-javascript"
    assert validated.generated_by.name == "minotaur-javascript"
    assert any(node.path == "app.js" for node in validated.nodes)
    assert {node["path"] for node in graph["nodes"] if node["node_class"] == "file"} == {"app.js"}

    _write(root, "helper.py", "def helper():\n    return 1\n")
    mixed_status = cli.main(
        [
            "analyze",
            "--root",
            str(root),
            "--output",
            str(tmp_path / "mixed.json"),
            str(root),
        ]
    )

    assert mixed_status == 2
    assert capsys.readouterr().err.strip() == (
        "minotaur: error: selected files require unsupported multi-interpreter graph composition"
    )


def test_sql_selection_dispatches_and_partial_diagnostics_keep_valid_facts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    valid = _write(
        root,
        "schema.SQL",
        "CREATE TABLE Parent (id int)\nGO\n"
        "CREATE TABLE Child (parent_id int REFERENCES Parent(id))\n",
    )
    output = tmp_path / "sql.json"

    completed = _run(root, output, valid)

    assert completed.returncode == 0, completed.stderr
    graph = load_graph_file(output).document
    assert graph.generated_by is not None
    assert graph.generated_by.name == "minotaur-sql"
    assert {node.path for node in graph.nodes if node.path is not None} == {"schema.SQL"}
    assert graph.extensions is not None
    assert graph.extensions["minotaur"]["selection"] == ("schema.SQL",)
    components = graph.extensions["minotaur-sql"]["fk_components"]
    assert len(components) == 1
    assert components[0]["size"] == 2
    assert {
        node.extensions["minotaur-sql"]["fk_component"]
        for node in graph.nodes
        if node.symbol_kind == "sql:table"
    } == {0}

    _write(root, "broken.sql", "CREATE TABLE Broken (id int\n")
    partial = _run(root, tmp_path / "partial.json", root)

    assert partial.returncode == 1
    assert "parse-error" in partial.stderr
    partial_graph = load_graph_file(tmp_path / "partial.json").document
    assert {node.path for node in partial_graph.nodes if node.path is not None} == {
        "broken.sql",
        "schema.SQL",
    }
    assert any(
        node.label == "Parent" and node.symbol_kind == "sql:table" for node in partial_graph.nodes
    )


@pytest.mark.parametrize("query_refresh", [False, True])
def test_sql_recorded_errors_prevent_clean_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    query_refresh: bool,
) -> None:
    root = tmp_path / "source"
    source = _write(root, "schema.sql", "CREATE TABLE Good (id int)\n")
    output = root / "graph.json"
    monkeypatch.chdir(root)
    arguments = ["analyze", "--root", str(root), "--output", str(output), str(source)]
    if query_refresh:
        assert cli.main(arguments) == 0
        capsys.readouterr()
    source.write_text("CREATE TABLE Good (id int)\nGO\nCREATE TABLE Broken (id int\n")
    if query_refresh:
        assert (
            cli.main(["query", "definitions", "Good", "--root", str(root), "--graph", str(output)])
            == 1
        )
        assert "refreshing graph" in capsys.readouterr().err
    else:
        assert cli.main(arguments) == 1
        assert "parse-error" in capsys.readouterr().err
    facts = json.loads(output.read_text())["extensions"]["minotaur"]
    assert facts["errors"] == 1
    assert "sql_settings" in facts
    assert cli.main(arguments) == 1
    diagnostic = capsys.readouterr().err
    assert "parse-error" in diagnostic
    assert "skipping analysis" not in diagnostic


@pytest.mark.parametrize("language", ["sql", "py"])
def test_sql_settings_edit_refreshes_only_sql_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    language: str,
) -> None:
    root = tmp_path / "source"
    _write(
        root, f"source.{language}", "CREATE TABLE T (id int)\n" if language == "sql" else "x = 1\n"
    )
    text = (
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        f'targets = ["source.{language}"]\n[minotaur.sql]\nview_depth_threshold = 1\n'
    )
    settings_path = _write(root, ".minotaur.toml", text)
    monkeypatch.chdir(root)
    assert cli.main(["analyze"]) == 0
    capsys.readouterr()
    output = root / "graph.json"
    original = output.read_bytes()
    assert cli.main(["analyze"]) == 0
    assert "graph is up to date, skipping analysis" in capsys.readouterr().err
    settings_path.write_text(text.replace("threshold = 1", "threshold = 2"))
    assert cli.main(["analyze"]) == 0
    changed = capsys.readouterr().err
    facts = json.loads(output.read_text())["extensions"]["minotaur"]
    assert "errors" not in facts
    if language == "sql":
        assert "skipping analysis" not in changed
        assert output.read_bytes() != original
        assert facts["sql_settings"]["view_depth_threshold"] == 2
    else:
        assert "graph is up to date, skipping analysis" in changed
        assert output.read_bytes() == original
        assert "sql_settings" not in facts
    assert cli.main(["analyze"]) == 0
    assert "graph is up to date, skipping analysis" in capsys.readouterr().err


@pytest.mark.parametrize(
    "recorded",
    [
        None,
        "invalid",
        {"view_depth_threshold": 1},
        {"view_depth_threshold": 0, "migration_patterns": [], "foreign_key_target_files": []},
        {"view_depth_threshold": 1, "migration_patterns": [], "foreign_key_target_files": [1]},
    ],
)
def test_invalid_recorded_sql_settings_refresh_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    recorded: object,
) -> None:
    source = _write(tmp_path, "schema.sql", "CREATE TABLE T (id int)\n")
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "graph.json"
    arguments = ["analyze", "--root", str(tmp_path), "--output", str(output), str(source)]
    assert cli.main(arguments) == 0
    capsys.readouterr()
    original = output.read_bytes()
    graph = json.loads(original)
    facts = graph["extensions"]["minotaur"]
    if recorded is None:
        del facts["sql_settings"]
    else:
        facts["sql_settings"] = recorded
    output.write_text(json.dumps(graph))
    assert cli.main(arguments) == 0
    assert "skipping analysis" not in capsys.readouterr().err
    assert output.read_bytes() == original
    assert cli.main(arguments) == 0
    assert "graph is up to date, skipping analysis" in capsys.readouterr().err


def test_sql_non_bmp_target_settings_round_trip_as_sorted_pairs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path, "schema.sql", "CREATE TABLE T (id int)\n")
    _write(
        tmp_path,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["schema.sql"]\n[minotaur.sql]\n'
        'foreign_key_target_files = { "😀" = "schema.sql", "A" = "schema.sql" }\n',
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["analyze"]) == 0
    capsys.readouterr()
    facts = json.loads((tmp_path / "graph.json").read_text())["extensions"]["minotaur"]
    assert facts["sql_settings"]["foreign_key_target_files"] == [
        ["a", "schema.sql"],
        ["😀", "schema.sql"],
    ]
    assert cli.main(["analyze"]) == 0
    assert "graph is up to date, skipping analysis" in capsys.readouterr().err


def test_sql_warning_only_analysis_succeeds_and_preserves_shared_metadata(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "source"
    source = _write(
        root,
        "schema.sql",
        "CREATE TABLE parent (id int)\nGO\n"
        "CREATE TABLE child (parent_id int REFERENCES parent(id))\nGO\n"
        "CREATE VIEW middle AS SELECT * FROM child\nGO\n"
        "CREATE VIEW upper AS SELECT * FROM middle\nGO\n"
        "CREATE VIEW top_view AS SELECT * FROM upper\nGO\n"
        "CREATE VIEW highest AS SELECT * FROM top_view\n",
    )
    output = tmp_path / "sql.json"

    status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(source)])

    assert status == 0
    captured = capsys.readouterr()
    assert "severity=warning" in captured.err
    graph = load_graph_file(output).document
    assert graph.extensions["minotaur"]["selection"] == ("schema.sql",)
    components = graph.extensions["minotaur-sql"]["fk_components"]
    assert len(components) == 1
    assert [item["id"] for item in components] == [0]
    assert [item["size"] for item in components] == [2]
    assert all(
        isinstance(node.extensions["minotaur-sql"]["fk_component"], int)
        for node in graph.nodes
        if node.symbol_kind == "sql:table"
    )
    assert sorted(
        node.extensions["minotaur-sql"]["fk_component"]
        for node in graph.nodes
        if node.symbol_kind == "sql:table"
    ) == [0, 0]


def test_configured_sql_duplicate_warnings_write_graph_and_succeed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["migrations"]\n[minotaur.sql]\n'
        'migration_patterns = ["migrations/**/*.sql"]\n',
    )
    _write(root, "migrations/001.sql", "CREATE TABLE Duplicate (id int)\n")
    _write(root, "migrations/nested/002.sql", "CREATE TABLE Duplicate (id int)\n")
    monkeypatch.chdir(root)

    assert cli.main(["analyze"]) == 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("duplicate-declaration") == 2
    assert (
        captured.err.count(
            '[severity=warning metadata={"minotaur-sql":{"category":"multi-migration"}}]'
        )
        == 2
    )
    output = root / "graph.json"
    assert output.is_file()
    assert stamp_path(output).is_file()
    graph = load_graph_file(output).document
    assert graph.generated_by.name == "minotaur-sql"
    assert [node.label for node in graph.nodes if node.symbol_kind == "sql:table"] == [
        "Duplicate",
        "Duplicate",
    ]


def test_configured_sql_orphan_warning_writes_graph_and_preserves_generic_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["child.sql", "mapped.sql"]\n[minotaur.sql]\n'
        'foreign_key_target_files = { "Parent" = "mapped.sql" }\n',
    )
    _write(root, "child.sql", "CREATE TABLE Child (parent_id int REFERENCES Parent(id))\n")
    _write(root, "mapped.sql", "CREATE TABLE Wrong (id int)\n")
    monkeypatch.chdir(root)

    assert cli.main(["analyze"]) == 0
    captured = capsys.readouterr()
    assert (
        "orphaned-foreign-key: orphaned foreign key [severity=warning "
        'metadata={"minotaur-sql":{"source_table":"Child","constraint_name":"unnamed",'
        '"target":"Parent","reason":"extraction-gap"}}]'
    ) in captured.err
    graph = load_graph_file(root / "graph.json").document
    assert any(edge.kind == "references" for edge in graph.relationships)
    assert stamp_path(root / "graph.json").is_file()


def test_sql_warning_and_parse_error_fail_after_writing_partial_graph(tmp_path: Path) -> None:
    root = tmp_path / "source"
    valid = _write(
        root,
        "views.sql",
        "CREATE TABLE base (id int)\nGO\n"
        "CREATE VIEW depth_one AS SELECT * FROM base\nGO\n"
        "CREATE VIEW depth_two AS SELECT * FROM depth_one\nGO\n"
        "CREATE VIEW depth_three AS SELECT * FROM depth_two\nGO\n"
        "CREATE VIEW depth_four AS SELECT * FROM depth_three\n",
    )
    broken = _write(root, "broken.sql", "CREATE TABLE Broken (id int\n")
    output = tmp_path / "partial.json"

    completed = _run(root, output, valid, broken)

    assert completed.returncode == 1
    assert completed.stderr.count("view-depth-warning") == 1
    assert completed.stderr.count("parse-error") == 1
    graph = load_graph_file(output).document
    assert {node.path for node in graph.nodes if node.path is not None} == {
        "broken.sql",
        "views.sql",
    }
    assert {
        node.label for node in graph.nodes if node.symbol_kind in {"sql:table", "sql:view"}
    } == {"base", "depth_one", "depth_two", "depth_three", "depth_four"}


def test_configured_sql_view_threshold_reaches_direct_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["schema.sql"]\n[minotaur.sql]\nview_depth_threshold = 1\n',
    )
    _write(
        root,
        "schema.sql",
        "CREATE TABLE base (id int)\nGO\n"
        "CREATE VIEW v1 AS SELECT * FROM base\nGO\n"
        "CREATE VIEW v2 AS SELECT * FROM v1\n",
    )
    monkeypatch.chdir(root)

    status = cli.main(["analyze"])
    captured = capsys.readouterr()
    assert status == 0
    assert "view-depth-warning" in captured.err
    assert '"depth":2' in captured.err


def test_configured_sql_migration_patterns_reach_analyzer_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["migrations"]\n[minotaur.sql]\n'
        'migration_patterns = ["migrations/**/*.sql"]\n',
    )
    _write(root, "migrations/001.sql", "CREATE TABLE base (id int)\n")
    _write(root, "migrations/nested/002.sql", "CREATE TABLE nested (id int)\n")
    observed = []
    original = sql_interpreter.analyze_view_warnings

    def observe(document, settings):
        observed.append(settings)
        return original(document, settings)

    monkeypatch.setattr(sql_interpreter, "analyze_view_warnings", observe)
    monkeypatch.chdir(root)

    assert cli.main(["analyze"]) == 0
    assert observed
    settings = observed[-1]
    assert settings.migration_patterns == ("migrations/**/*.sql",)
    assert settings.matches_migration("migrations/001.sql")
    assert settings.matches_migration("migrations/nested/002.sql")


def test_invalid_configured_sql_migration_pattern_writes_no_output(tmp_path: Path) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["migrations"]\n[minotaur.sql]\n'
        'migration_patterns = ["/migrations/**/*.sql"]\n',
    )
    _write(root, "migrations/001.sql", "CREATE TABLE base (id int)\n")

    status = cli.main(["analyze", "--root", str(root), "--output", str(root / "graph.json")])

    assert status == 2
    assert not (root / "graph.json").exists()
    assert not stamp_path(root / "graph.json").exists()


def test_invalid_configured_sql_foreign_key_mapping_writes_no_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["schema.sql"]\n[minotaur.sql]\n'
        'foreign_key_target_files = { "Parent" = "schema/*.sql" }\n',
    )
    _write(root, "schema.sql", "CREATE TABLE Child (parent_id int REFERENCES Parent(id))\n")
    analyzed = False

    def fail_if_analyzed(*args: object, **kwargs: object) -> object:
        nonlocal analyzed
        analyzed = True
        raise AssertionError("invalid configuration reached source analysis")

    monkeypatch.setattr(sql_interpreter, "analyze_view_warnings", fail_if_analyzed)
    monkeypatch.chdir(root)

    assert cli.main(["analyze"]) == 2
    assert not analyzed
    assert not (root / "graph.json").exists()
    assert not stamp_path(root / "graph.json").exists()


def test_bare_sql_foreign_key_target_mapping_key_exits_two_without_output(tmp_path: Path) -> None:
    """A bare target key is rejected before configured analysis can write output."""
    root = _config_repo(tmp_path)
    _write(root, "schema.sql", "CREATE TABLE Parent (id int)\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG
        + 'root = "."\ngraph = "graph.json"\ntargets = ["schema.sql"]\n[minotaur.sql]\n'
        'foreign_key_target_files = { Parent = "schema.sql" }\n',
    )

    completed = _run_in(root, "analyze")

    assert completed.returncode == 2
    assert "foreign_key_target_files" in completed.stderr
    assert "quoted" in completed.stderr
    assert not (root / "graph.json").exists()
    assert not stamp_path(root / "graph.json").exists()


def test_analyze_reports_a_deeply_nested_config_toml(tmp_path: Path) -> None:
    """A config past the interpreter nesting limit exits 2 with its path, no traceback."""
    root = _config_repo(tmp_path)
    config_path = _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n'
        "nested = " + "[" * 5000 + "]" * 5000 + "\n",
    )

    completed = _run_in(root, "analyze")

    assert completed.returncode == 2
    assert f"TOML nests too deeply: {config_path}" in completed.stderr
    assert "Traceback" not in completed.stderr
    assert not (root / "g.json").exists()
    assert not stamp_path(root / "g.json").exists()


def test_sql_orphan_diagnostic_renderer_preserves_payload_order() -> None:
    diagnostic = Diagnostic(
        DiagnosticCode.ORPHANED_FOREIGN_KEY,
        "schema.sql",
        "orphaned foreign key",
        severity=DiagnosticSeverity.WARNING,
        extensions={
            "minotaur-sql": {
                "source_table": "Child",
                "constraint_name": "fk_child_parent",
                "target": "Parent",
                "reason": "undeclared",
            }
        },
    )

    assert cli._format_diagnostic(diagnostic).endswith(
        '[severity=warning metadata={"minotaur-sql":{"source_table":"Child",'
        '"constraint_name":"fk_child_parent","target":"Parent","reason":"undeclared"}}]'
    )


@pytest.mark.parametrize(
    "pattern",
    ["migrations/../**/*.sql", r"migrations\\**/*.sql"],
)
def test_invalid_sql_migration_pattern_writes_no_output_before_analysis(
    tmp_path: Path, pattern: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        'targets = ["migrations"]\n[minotaur.sql]\n'
        f"migration_patterns = [{pattern!r}]\n",
    )
    _write(root, "migrations/001.sql", "CREATE TABLE base (id int)\n")
    called = False

    def fail_if_analyzed(*args: object, **kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("invalid configuration reached source analysis")

    monkeypatch.setattr(sql_interpreter, "analyze_view_warnings", fail_if_analyzed)

    status = cli.main(["analyze", "--root", str(root), "--output", str(root / "graph.json")])

    assert status == 2
    assert not called
    assert not (root / "graph.json").exists()
    assert not stamp_path(root / "graph.json").exists()


@pytest.mark.parametrize(
    ("source_name", "source", "producer_name"),
    [
        ("app.py", "def app():\n    return 1\n", "minotaur-python"),
        ("app.js", "export const app = () => 1;\n", "minotaur-javascript"),
    ],
)
def test_sql_settings_do_not_change_sibling_registration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_name: str,
    source: str,
    producer_name: str,
) -> None:
    root = tmp_path / "configured"
    _write(
        root,
        ".minotaur.toml",
        '[minotaur]\nschema_version = 1\nroot = "."\ngraph = "graph.json"\n'
        f'targets = ["{source_name}"]\n[minotaur.sql]\n'
        'migration_patterns = ["migrations/**/*.sql"]\n',
    )
    _write(root, source_name, source)
    calls: list[tuple[object, ...]] = []
    original = (
        registry.analyze_python_files
        if source_name.endswith(".py")
        else registry.analyze_javascript_files
    )

    def observe(*args: object) -> object:
        calls.append(args)
        return original(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(
        registry,
        "analyze_python_files" if source_name.endswith(".py") else "analyze_javascript_files",
        observe,
    )
    monkeypatch.chdir(root)

    assert cli.main(["analyze"]) == 0
    assert load_graph_file(root / "graph.json").document.generated_by.name == producer_name
    assert len(calls) == 1
    assert len(calls[0]) == 2


@pytest.mark.parametrize(
    "suffixes",
    [
        ("py", "sql"),
        ("js", "sql"),
        ("py", "js"),
        ("py", "js", "sql"),
    ],
)
def test_every_mixed_language_selection_rejects_before_replacing_outputs(
    tmp_path: Path, suffixes: tuple[str, ...]
) -> None:
    root = tmp_path / "source"
    contents = {
        "py": "value = 1\n",
        "js": "export const value = 1;\n",
        "sql": "CREATE TABLE T (id int)\n",
    }
    targets = tuple(_write(root, f"source.{suffix}", contents[suffix]) for suffix in suffixes)
    output = tmp_path / "mixed.json"
    sidecar = stamp_path(output)
    output.write_bytes(b"previous graph")
    sidecar.write_bytes(b"previous sidecar")

    completed = _run(root, output, *targets, force=True)

    assert completed.returncode == 2
    assert "unsupported multi-interpreter graph composition" in completed.stderr
    assert output.read_bytes() == b"previous graph"
    assert sidecar.read_bytes() == b"previous sidecar"


def test_sql_sidecar_failure_keeps_new_graph_for_unstamped_and_stamped_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_second_write(original_write):
        calls = 0

        def write(path: Path, content: bytes) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated SQL sidecar failure")
            original_write(path, content)

        return write

    unstamped_root = tmp_path / "unstamped-source"
    unstamped = _write(unstamped_root, "schema.sql", "CREATE TABLE T (id int)\n")
    unstamped_output = tmp_path / "unstamped.json"
    original_write = cli._write_atomically
    monkeypatch.setattr(cli, "_write_atomically", fail_second_write(original_write))

    assert (
        cli.main(
            [
                "analyze",
                "--root",
                str(unstamped_root),
                "--output",
                str(unstamped_output),
                str(unstamped),
            ]
        )
        == 2
    )
    assert load_graph_file(unstamped_output).document.generated_by is not None
    assert load_graph_file(unstamped_output).document.generated_by.name == "minotaur-sql"
    assert not stamp_path(unstamped_output).exists()

    stamped_root = tmp_path / "stamped-source"
    stamped = _write(stamped_root, "schema.sql", "CREATE TABLE T (id int)\n")
    stamped_output = tmp_path / "stamped.json"
    monkeypatch.setattr(cli, "_write_atomically", original_write)
    assert (
        cli.main(
            [
                "analyze",
                "--root",
                str(stamped_root),
                "--output",
                str(stamped_output),
                str(stamped),
            ]
        )
        == 0
    )
    old_graph = stamped_output.read_bytes()
    old_sidecar = stamp_path(stamped_output).read_bytes()
    stamped.write_text("CREATE TABLE T (id int, name varchar(10))\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_write_atomically", fail_second_write(original_write))

    assert (
        cli.main(
            [
                "analyze",
                "--root",
                str(stamped_root),
                "--output",
                str(stamped_output),
                "--force",
                str(stamped),
            ]
        )
        == 2
    )
    assert stamped_output.read_bytes() != old_graph
    assert stamp_path(stamped_output).read_bytes() == old_sidecar
    assert load_graph_file(stamped_output).document.generated_by is not None


def test_selection_containment_exclusions_and_direct_overrides(tmp_path: Path) -> None:
    root = tmp_path / "source"
    _write(root, "visible.py", "pass\n")
    _write(root, ".hidden/hidden.py", "pass\n")
    _write(root, ".venv/internal.py", "pass\n")
    outside = _write(tmp_path, "outside.py", "pass\n")
    escaping = root / "escape.py"
    escaping.symlink_to(outside)

    ordinary_output = tmp_path / "ordinary.json"
    hidden_output = tmp_path / "hidden.json"
    venv_output = tmp_path / "venv.json"
    ordinary = _run(root, ordinary_output, root)
    explicit_hidden = _run(root, hidden_output, root / ".hidden")
    explicit_venv = _run(root, venv_output, root / ".venv")
    outside_result = _run(root, tmp_path / "outside.json", outside)
    escape_result = _run(root, tmp_path / "escape.json", escaping)

    assert ordinary.returncode == 0, ordinary.stderr
    assert _paths(ordinary_output) == {"visible.py"}
    assert explicit_hidden.returncode == 0, explicit_hidden.stderr
    assert _paths(hidden_output) == {".hidden/hidden.py"}
    hidden_graph = json.loads(hidden_output.read_text(encoding="utf-8"))
    assert ".hidden.hidden" in {node.get("label") for node in hidden_graph["nodes"]}
    assert explicit_venv.returncode == 0, explicit_venv.stderr
    assert _paths(venv_output) == {".venv/internal.py"}
    assert outside_result.returncode == 2
    assert escape_result.returncode == 2
    assert not (tmp_path / "outside.json").exists()
    assert not (tmp_path / "escape.json").exists()


def test_diagnostics_write_partial_graph_and_report_source_location(tmp_path: Path) -> None:
    root = tmp_path / "source"
    _write(root, "valid.py", "def good():\n    return 1\n")
    _write(root, "broken.py", "def incomplete(:\n")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root)

    assert completed.returncode == 1
    assert "broken.py:0:" in completed.stderr
    assert "parse-error" in completed.stderr
    assert _paths(output) == {"valid.py"}
    assert output.read_bytes() == output.read_bytes().rstrip(b"\n")


def test_output_preflight_and_module_console_entry_points_match(tmp_path: Path) -> None:
    root = tmp_path / "source"
    source = _write(root, "app.py", "pass\n")
    output = tmp_path / "graph.json"
    output.write_text("old", encoding="utf-8")

    refused = _run(root, output, root)
    collision = _run(root, source, source, force=True)
    replaced = _run(root, output, root, force=True)
    console_script = Path(sys.executable).with_name("minotaur")
    if os.name == "nt" and not console_script.is_file():
        console_script = console_script.with_suffix(".exe")
    if not console_script.is_file():
        # When the running interpreter *is* the environment minotaur is
        # installed into, the console script must exist beside it; a skip
        # there would silently retire the only entry-point parity proof.
        if _distribution_is_installed():
            pytest.fail(
                f"minotaur is installed in {sys.executable}'s environment"
                f" but {console_script} is missing"
            )
        pytest.skip("minotaur console script is not installed")
    console = subprocess.run(
        [
            str(console_script),
            "analyze",
            "--root",
            str(root),
            "--output",
            str(tmp_path / "console.json"),
            str(root),
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert refused.returncode == 2
    assert "pass --force" in refused.stderr
    assert collision.returncode == 2
    assert "also a selected source" in collision.stderr
    assert replaced.returncode == 0, replaced.stderr
    assert console.returncode == 0, console.stderr
    assert json.loads(output.read_text(encoding="utf-8")) == json.loads(
        (tmp_path / "console.json").read_text(encoding="utf-8")
    )


def test_distribution_predicate_distinguishes_an_editable_install_from_an_absent_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The console-script parity guard must follow installation metadata, not import paths."""

    declared = _declared_distribution_name()

    def installed_distribution(name: str) -> object:
        if name != declared:
            raise metadata.PackageNotFoundError(name)
        return object()

    monkeypatch.setattr(metadata, "distribution", installed_distribution)
    assert _distribution_is_installed()

    def missing_distribution(name: str) -> metadata.Distribution:
        raise metadata.PackageNotFoundError

    monkeypatch.setattr(metadata, "distribution", missing_distribution)
    assert not _distribution_is_installed()


def test_analyze_skips_clean_graph_and_rewrites_after_content_drift(tmp_path: Path) -> None:
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"

    first = _run(root, output, root)
    before = output.stat().st_mtime_ns
    clean = _run(root, output, root)

    assert first.returncode == 0, first.stderr
    assert clean.returncode == 0
    assert "graph is up to date, skipping analysis" in clean.stderr
    assert output.stat().st_mtime_ns == before

    _write(root, "app.py", "def app():\n    return 2\n")
    changed = _run(root, output, root)

    assert changed.returncode == 0, changed.stderr
    assert output.stat().st_mtime_ns != before


def test_analyze_skips_clean_graph_with_duplicate_targets(tmp_path: Path) -> None:
    root = tmp_path / "source"
    source = _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"

    first = _run(root, output, root, source, source)
    before = output.stat().st_mtime_ns
    repeated = _run(root, output, root, source, source)

    assert first.returncode == 0, first.stderr
    assert repeated.returncode == 0, repeated.stderr
    assert "graph is up to date, skipping analysis" in repeated.stderr
    assert output.stat().st_mtime_ns == before


def test_analyze_records_git_snapshot_and_omits_it_for_non_git_root(tmp_path: Path) -> None:
    git_root = tmp_path / "git-source"
    _write(git_root, "app.py", "def app():\n    return 1\n")
    assert _git(git_root, "init").returncode == 0
    assert _git(git_root, "config", "user.email", "tests@example.invalid").returncode == 0
    assert _git(git_root, "config", "user.name", "Minotaur Tests").returncode == 0
    assert _git(git_root, "add", "app.py").returncode == 0
    assert _git(git_root, "commit", "-m", "initial").returncode == 0
    expected_commit = _git(git_root, "rev-parse", "HEAD").stdout.strip()
    expected_branch = _git(git_root, "branch", "--show-current").stdout.strip()

    git_output = tmp_path / "git-graph.json"
    git_result = _run(git_root, git_output, git_root)

    non_git_root = tmp_path / "plain-source"
    _write(non_git_root, "app.py", "def app():\n    return 1\n")
    non_git_output = tmp_path / "plain-graph.json"
    non_git_result = _run(non_git_root, non_git_output, non_git_root)

    assert git_result.returncode == 0, git_result.stderr
    git_graph = json.loads(git_output.read_text(encoding="utf-8"))
    assert git_graph["source_control"] == {
        "system": "git",
        "commit": expected_commit,
        "branch": expected_branch,
    }
    assert non_git_result.returncode == 0, non_git_result.stderr
    non_git_graph = json.loads(non_git_output.read_text(encoding="utf-8"))
    assert "source_control" not in non_git_graph


def test_analyze_skips_after_unselected_commit_and_keeps_original_git_snapshot(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    selected = _write(root, "selected.py", "value = 1\n")
    unselected = _write(root, "unselected.py", "value = 1\n")
    assert _git(root, "init").returncode == 0
    assert _git(root, "config", "user.email", "tests@example.invalid").returncode == 0
    assert _git(root, "config", "user.name", "Minotaur Tests").returncode == 0
    assert _git(root, "add", "selected.py", "unselected.py").returncode == 0
    assert _git(root, "commit", "-m", "initial").returncode == 0

    output = tmp_path / "graph.json"
    first = _run(root, output, selected)
    first_graph = json.loads(output.read_text(encoding="utf-8"))
    first_commit = first_graph["source_control"]["commit"]
    first_bytes = output.read_bytes()
    first_sidecar = stamp_path(output).read_bytes()
    first_mtime = output.stat().st_mtime_ns

    unselected.write_text("value = 2\n", encoding="utf-8")
    assert _git(root, "add", "unselected.py").returncode == 0
    assert _git(root, "commit", "-m", "unselected change").returncode == 0
    expected_commit = _git(root, "rev-parse", "HEAD").stdout.strip()
    second = _run(root, output, selected)
    second_graph = json.loads(output.read_text(encoding="utf-8"))

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first_commit != expected_commit
    assert second_graph["source_control"]["commit"] == first_commit
    assert output.read_bytes() == first_bytes
    assert stamp_path(output).read_bytes() == first_sidecar
    assert output.stat().st_mtime_ns == first_mtime
    assert "graph is up to date, skipping analysis" in second.stderr


def test_analyze_skips_after_branch_change_and_keeps_original_git_snapshot(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    selected = _write(root, "selected.py", "value = 1\n")
    assert _git(root, "init").returncode == 0
    assert _git(root, "config", "user.email", "tests@example.invalid").returncode == 0
    assert _git(root, "config", "user.name", "Minotaur Tests").returncode == 0
    assert _git(root, "add", "selected.py").returncode == 0
    assert _git(root, "commit", "-m", "initial").returncode == 0

    output = tmp_path / "graph.json"
    first = _run(root, output, selected)
    first_graph = json.loads(output.read_text(encoding="utf-8"))
    first_bytes = output.read_bytes()
    first_sidecar = stamp_path(output).read_bytes()
    first_mtime = output.stat().st_mtime_ns
    original_branch = first_graph["source_control"]["branch"]

    assert _git(root, "switch", "-c", "alternate").returncode == 0
    second = _run(root, output, selected)
    second_graph = json.loads(output.read_text(encoding="utf-8"))

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert original_branch != "alternate"
    assert output.read_bytes() == first_bytes
    assert stamp_path(output).read_bytes() == first_sidecar
    assert output.stat().st_mtime_ns == first_mtime
    assert second_graph["source_control"]["branch"] == original_branch
    assert "graph is up to date, skipping analysis" in second.stderr


def test_analyze_refreshes_git_snapshot_after_selected_content_change(tmp_path: Path) -> None:
    root = _config_repo(tmp_path, "source")
    selected = _write(root, "selected.py", "value = 1\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "graph.json"\ntargets = ["selected.py"]\n',
    )
    assert _git(root, "add", "selected.py", ".minotaur.toml").returncode == 0
    assert _git(root, "commit", "-m", "initial").returncode == 0

    first = _run_in(root, "analyze")
    first_graph = json.loads((root / "graph.json").read_text(encoding="utf-8"))
    first_commit = first_graph["source_control"]["commit"]
    selected.write_text("value = 2\n", encoding="utf-8")
    assert _git(root, "add", "selected.py").returncode == 0
    assert _git(root, "commit", "-m", "selected change").returncode == 0
    expected_commit = _git(root, "rev-parse", "HEAD").stdout.strip()

    changed = _run_in(root, "analyze")
    changed_graph = json.loads((root / "graph.json").read_text(encoding="utf-8"))

    assert first.returncode == 0, first.stderr
    assert changed.returncode == 0, changed.stderr
    assert first_commit != expected_commit
    assert changed_graph["source_control"]["commit"] == expected_commit
    assert "graph is up to date, skipping analysis" not in changed.stderr


def test_analyze_force_refreshes_git_snapshot(tmp_path: Path) -> None:
    root = _config_repo(tmp_path, "source")
    selected = _write(root, "selected.py", "value = 1\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "graph.json"\ntargets = ["selected.py"]\n',
    )
    assert _git(root, "add", "selected.py", ".minotaur.toml").returncode == 0
    assert _git(root, "commit", "-m", "initial").returncode == 0
    first = _run_in(root, "analyze")
    first_bytes = (root / "graph.json").read_bytes()
    first_commit = json.loads(first_bytes)["source_control"]["commit"]

    selected.write_text("value = 2\n", encoding="utf-8")
    assert _git(root, "add", "selected.py").returncode == 0
    assert _git(root, "commit", "-m", "force source change").returncode == 0
    expected_commit = _git(root, "rev-parse", "HEAD").stdout.strip()
    forced = _run_in(root, "analyze", "--force")
    forced_graph = json.loads((root / "graph.json").read_text(encoding="utf-8"))

    assert first.returncode == 0, first.stderr
    assert forced.returncode == 0, forced.stderr
    assert first_commit != expected_commit
    assert forced_graph["source_control"]["commit"] == expected_commit
    assert (root / "graph.json").read_bytes() != first_bytes


def test_analyze_clean_skip_runs_no_git_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "source"
    selected = _write(root, "selected.py", "value = 1\n")
    output = root / "graph.json"
    config = _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "graph.json"\ntargets = ["selected.py"]\n',
    )
    assert _run(root, output, selected).returncode == 0

    calls: list[object] = []

    def fail_probe(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        raise AssertionError("clean analyze skip must not probe Git")

    monkeypatch.setattr(git, "run_git", fail_probe)
    status = cli.main(
        [
            "analyze",
            "--config",
            str(config),
            "--root",
            str(root),
            "--output",
            str(output),
            str(selected),
        ]
    )

    assert status == 0
    assert calls == []


def test_analyze_ignores_git_probe_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "source"
    _write(root, "app.py", "value = 1\n")
    output = tmp_path / "graph.json"

    calls = 0

    def fail_git(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        raise OSError("git unavailable")

    monkeypatch.setattr(git.subprocess, "run", fail_git)
    result = cli._analyze_selection(root, (root,), output, False)

    assert calls == 1
    assert result.document.source_control is None
    assert output.exists()
    assert "warning" not in capsys.readouterr().err


def test_analyze_force_rewrites_clean_graph(tmp_path: Path) -> None:
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"

    first = _run(root, output, root)
    before = output.stat().st_mtime_ns
    time.sleep(0.01)
    forced = _run(root, output, root, force=True)

    assert first.returncode == 0, first.stderr
    assert forced.returncode == 0, forced.stderr
    assert "graph is up to date, skipping analysis" not in forced.stderr
    assert output.stat().st_mtime_ns != before


def test_atomic_output_failure_preserves_old_graph_and_removes_its_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "graph.json"
    output.write_bytes(b"old graph")

    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("simulated replacement failure")

    monkeypatch.setattr(cli.os, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated replacement failure"):
        cli._write_atomically(output, b"new graph")

    assert output.read_bytes() == b"old graph"
    assert list(tmp_path.glob(".graph.json.*")) == []


@pytest.mark.parametrize("writer_name", ["_write_atomically", "_write_no_clobber"])
@pytest.mark.parametrize("trigger", ["invalid_content", "interrupted_fsync"])
def test_atomic_writers_remove_temporary_file_on_any_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer_name: str, trigger: str
) -> None:
    output = tmp_path / "out.json"
    output.write_bytes(b"existing destination")
    writer = getattr(cli, writer_name)

    if trigger == "invalid_content":
        with pytest.raises(TypeError):
            writer(output, "not-bytes")
    else:

        def raise_keyboard_interrupt(descriptor: int) -> None:
            raise KeyboardInterrupt("interrupted fsync")

        monkeypatch.setattr(cli.os, "fsync", raise_keyboard_interrupt)
        with pytest.raises(KeyboardInterrupt, match="interrupted fsync"):
            writer(output, b"x")

    assert list(tmp_path.glob(".out.json.*")) == []
    assert output.read_bytes() == b"existing destination"


def test_atomic_writers_share_one_temporary_body() -> None:
    tree = ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "tempfile"
        and node.func.attr == "mkstemp"
    ]
    assert len(calls) == 1
    owners = [
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and calls[0] in ast.walk(node)
    ]
    assert len(owners) == 1
    assert owners[0] not in {"_write_atomically", "_write_no_clobber"}


def test_written_files_respect_process_umask(tmp_path: Path) -> None:
    """L-1: mkstemp's 0600 mode is widened to the process umask on replace."""
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"

    old_umask = os.umask(0o022)
    try:
        status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)])
    finally:
        os.umask(old_umask)

    assert status == 0
    expected_mode = 0o666 & ~0o022
    assert stat.S_IMODE(output.stat().st_mode) == expected_mode
    assert stat.S_IMODE(stamp_path(output).stat().st_mode) == expected_mode


def test_sidecar_replace_failure_cleans_up_temp_file_and_preserves_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-2: a failed sidecar os.replace leaves no temp file and keeps the graph."""
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"
    sidecar = stamp_path(output)
    original_replace = cli.os.replace

    def fail_only_for_sidecar(source: Path, destination: Path) -> None:
        if Path(destination) == sidecar:
            raise OSError("simulated sidecar replace failure")
        original_replace(source, destination)

    monkeypatch.setattr(cli.os, "replace", fail_only_for_sidecar)

    status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)])

    assert status == 2
    assert output.exists()
    # The graph is intact and parseable; only the sidecar write failed.
    json.loads(output.read_text(encoding="utf-8"))
    assert not sidecar.exists()
    assert list(tmp_path.glob(f".{sidecar.name}.*")) == []


def test_analyze_writes_sidecar_matching_graph_bytes_and_query_refresh_updates_it(
    tmp_path: Path, capsys: object
) -> None:
    """AC-03: sidecar matches graph after analyze, and again after query refresh."""
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"

    status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)])
    assert status == 0

    # Sidecar exists and matches the graph bytes.
    graph_bytes = output.read_bytes()
    sidecar = stamp_path(output)
    assert sidecar.exists()
    expected_digest = hashlib.sha256(graph_bytes).hexdigest()
    assert sidecar.read_text(encoding="ascii").strip() == expected_digest

    # Drift the source so a query refresh rewrites the graph.
    _write(root, "app.py", "def app():\n    return 2\n")
    capsys.readouterr()  # type: ignore[attr-defined]
    status = cli.main(
        [
            "query",
            "definitions",
            "--graph",
            str(output),
            "--root",
            str(root),
            "app",
        ]
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 0
    assert "refreshing graph" in captured.err

    # After refresh, the sidecar matches the new graph bytes.
    new_graph_bytes = output.read_bytes()
    assert new_graph_bytes != graph_bytes
    new_expected_digest = hashlib.sha256(new_graph_bytes).hexdigest()
    assert sidecar.read_text(encoding="ascii").strip() == new_expected_digest


def _symlinked_graph(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Return (source_root, symlink graph path, real graph path) for a symlink output."""
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    real_directory = tmp_path / "build"
    real_directory.mkdir()
    real = real_directory / "graph.json"
    link = tmp_path / "graph.json"
    link.symlink_to(real)
    return root, link, real


def test_analyze_refuses_dangling_output_link_before_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    resolved = tmp_path / "missingdir" / "out.json"
    link = tmp_path / "link.json"
    link.symlink_to(resolved)

    def unexpected_analysis(*args: object, **kwargs: object) -> None:
        raise AssertionError("analysis must not run for an invalid output parent")

    monkeypatch.setattr(cli, "_produce_selection", unexpected_analysis)
    assert cli.main(["analyze", "--root", str(root), "--output", str(link), str(root)]) == 2
    captured = capsys.readouterr()
    assert "parent directory does not exist" in captured.err
    assert str(resolved.parent) in captured.err
    assert f"{link} resolves to {resolved}" in captured.err
    assert not resolved.parent.exists()
    assert not stamp_path(link).exists()
    assert not list(tmp_path.rglob(".out.json.*"))


def test_analyze_keeps_unresolved_missing_parent_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "missing" / ".." / "out.json"

    assert cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)]) == 2
    captured = capsys.readouterr()
    assert f"output parent directory does not exist: {output.parent}" in captured.err
    assert not (tmp_path / "out.json").exists()


def test_analyze_through_symlink_stamps_beside_the_link_not_the_resolved_file(
    tmp_path: Path,
) -> None:
    """H-1: the sidecar follows the caller path so the next read is a trusted load."""
    root, link, real = _symlinked_graph(tmp_path)

    status = cli.main(["analyze", "--root", str(root), "--output", str(link), str(root)])
    assert status == 0

    # The graph itself went through the symlink to the real file.
    assert link.is_symlink()
    assert real.is_file()
    graph_bytes = real.read_bytes()
    assert graph_bytes.startswith(b"{")

    # The sidecar sits beside the link — the path every reader derives from.
    link_sidecar = stamp_path(link)
    assert link_sidecar.exists()
    assert not stamp_path(real).exists()
    expected = hashlib.sha256(graph_bytes).hexdigest()
    assert link_sidecar.read_text(encoding="ascii").strip() == expected

    # And so the next read through the link skips schema validation.
    assert load_graph_file(link).validated is False


def test_query_refresh_through_symlink_updates_the_sidecar_beside_the_link(
    tmp_path: Path, capsys: object
) -> None:
    """H-1: the refresh write path stamps the caller path too, not the resolved one."""
    root, link, real = _symlinked_graph(tmp_path)
    assert cli.main(["analyze", "--root", str(root), "--output", str(link), str(root)]) == 0
    original_bytes = real.read_bytes()

    # Drift the source so the query refreshes (and rewrites) the graph.
    _write(root, "app.py", "def app():\n    return 2\n")
    capsys.readouterr()  # type: ignore[attr-defined]
    status = cli.main(["query", "definitions", "--graph", str(link), "--root", str(root), "app"])
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 0
    assert "refreshing graph" in captured.err

    assert link.is_symlink()
    new_bytes = real.read_bytes()
    assert new_bytes != original_bytes
    expected = hashlib.sha256(new_bytes).hexdigest()
    assert stamp_path(link).read_text(encoding="ascii").strip() == expected
    assert load_graph_file(link).validated is False


def test_stamp_write_failure_exits_two_and_leaves_mismatched_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: object
) -> None:
    """AC-04 (ii): stamp-write failure leaves graph on disk with stale sidecar."""
    root = tmp_path / "source"
    _write(root, "app.py", "def app():\n    return 1\n")
    output = tmp_path / "graph.json"

    # First analyze: creates graph + sidecar.
    status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)])
    assert status == 0
    old_sidecar_content = stamp_path(output).read_text(encoding="ascii").strip()

    # Drift the source.
    _write(root, "app.py", "def app():\n    return 2\n")

    # Monkeypatch _write_atomically to fail only on the second call (the stamp).
    original_write = cli._write_atomically
    call_count = 0

    def fail_on_stamp(path: Path, content: bytes) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("simulated stamp write failure")
        original_write(path, content)

    monkeypatch.setattr(cli, "_write_atomically", fail_on_stamp)
    capsys.readouterr()  # type: ignore[attr-defined]

    status = cli.main(
        [
            "analyze",
            "--root",
            str(root),
            "--output",
            str(output),
            "--force",
            str(root),
        ]
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]

    # Command exits 2.
    assert status == 2

    # M-3: the diagnostic names the sidecar path and states the graph was
    # already written, instead of leaking the raw mkstemp temporary-file
    # errno on stderr.
    assert f"could not write graph stamp {stamp_path(output)}" in captured.err
    assert "the graph itself was written" in captured.err

    # The new graph bytes are on disk (the first _write_atomically succeeded).
    new_graph_bytes = output.read_bytes()
    new_digest = hashlib.sha256(new_graph_bytes).hexdigest()
    # The sidecar on disk does not match the new graph bytes.
    sidecar_content = stamp_path(output).read_text(encoding="ascii").strip()
    assert sidecar_content == old_sidecar_content
    assert sidecar_content != new_digest

    # A subsequent load_graph_file takes the full-validation path.
    loaded = load_graph_file(output)
    assert loaded.validated is True


def test_analyze_warns_when_imports_only_resolve_under_a_different_root(
    tmp_path: Path, capsys: object
) -> None:
    # A src/ layout analyzed from the repository root: every cross-module
    # import names `pkg.*` while module labels carry the `src.` prefix.
    _write(tmp_path, "src/pkg/__init__.py", "")
    _write(tmp_path, "src/pkg/a.py", "def helper():\n    return 1\n")
    _write(tmp_path, "src/pkg/b.py", "from pkg.a import helper\nimport numpy\nhelper()\n")

    status = cli.main(
        [
            "analyze",
            "--root",
            str(tmp_path),
            "--output",
            str(tmp_path / "g.json"),
            str(tmp_path / "src/pkg"),
        ]
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 0
    # numpy is unresolved but not root-mismatched, so the ratio is 1 of 2.
    assert "warning: 50% of imports (1 of 2) only resolve with a different root" in captured.err
    assert f"pass --root {tmp_path.resolve() / 'src'}" in captured.err
    graph = json.loads((tmp_path / "g.json").read_text(encoding="utf-8"))
    assert graph["extensions"]["minotaur-python"] == {
        "import_root_hint": "src",
        "imports_resolved": 0,
        "imports_root_mismatched": 1,
        "imports_unresolved": 2,
    }

    status = cli.main(
        [
            "analyze",
            "--root",
            str(tmp_path / "src"),
            "--output",
            str(tmp_path / "g2.json"),
            "--force",
            str(tmp_path / "src/pkg"),
        ]
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 0
    assert "warning" not in captured.err
    graph = json.loads((tmp_path / "g2.json").read_text(encoding="utf-8"))
    assert graph["extensions"]["minotaur-python"] == {
        "imports_resolved": 1,
        "imports_root_mismatched": 0,
        "imports_unresolved": 1,
    }


def test_missing_target_error_explains_working_directory_resolution(
    tmp_path: Path, capsys: object
) -> None:
    status = cli.main(
        ["analyze", "--root", str(tmp_path), "--output", str(tmp_path / "g.json"), "nope"]
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 2
    assert captured.err == (
        "minotaur: error: target does not exist: nope "
        f"(targets are resolved from the current directory {Path.cwd()}, "
        f"not from --root {tmp_path})\n"
    )


def test_absolute_missing_target_error_omits_working_directory_hint(
    tmp_path: Path, capsys: object
) -> None:
    target = tmp_path / "nope.py"
    status = cli.main(
        ["analyze", "--root", str(tmp_path), "--output", str(tmp_path / "g.json"), str(target)]
    )
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 2
    assert captured.err == f"minotaur: error: target does not exist: {target}\n"


def test_relative_missing_target_does_not_resolve_against_root(
    tmp_path: Path, capsys: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "nope.py", "value = 1\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    output = tmp_path / "g.json"
    status = cli.main(["analyze", "--root", str(tmp_path), "--output", str(output), "nope.py"])
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert status == 2
    assert captured.err == (
        "minotaur: error: target does not exist: nope.py "
        f"(targets are resolved from the current directory {Path.cwd()}, "
        f"not from --root {tmp_path})\n"
    )
    assert not output.exists()


def _unstamped_graph(tmp_path: Path) -> tuple[Path, Path]:
    """Create a small analyzed graph and then remove its sidecar stamp.

    Returns (graph_path, source_root).
    """
    root = tmp_path / "src"
    _write(root, "a.py", "x = 1\n")
    output = tmp_path / "graph.json"
    assert cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)]) == 0
    sidecar = stamp_path(output)
    assert sidecar.exists()
    sidecar.unlink()
    return output, root


def _stamped_graph(tmp_path: Path) -> Path:
    """Create a small analyzed graph with a matching sidecar stamp."""
    root = tmp_path / "src"
    _write(root, "a.py", "x = 1\n")
    output = tmp_path / "graph.json"
    assert cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)]) == 0
    assert stamp_path(output).exists()
    return output


class TestValidateFlag:
    """AC-06: --validate forces schema pass at every user-facing graph read."""

    def test_query_definitions_validate_forces_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        output = _stamped_graph(tmp_path)
        root = tmp_path / "src"
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        assert (
            cli.main(["query", "definitions", "--graph", str(output), "--root", str(root), "a"])
            == 0
        )
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(
                [
                    "query",
                    "definitions",
                    "--graph",
                    str(output),
                    "--root",
                    str(root),
                    "--validate",
                    "--no-refresh",
                    "a",
                ]
            )

    def test_query_context_validate_forces_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        output = _stamped_graph(tmp_path)
        root = tmp_path / "src"
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        assert cli.main(
            ["query", "context", "--graph", str(output), "--root", str(root), "--site", "a.py:1"]
        ) in {0, 1}
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(
                [
                    "query",
                    "context",
                    "--graph",
                    str(output),
                    "--root",
                    str(root),
                    "--validate",
                    "--site",
                    "a.py:1",
                ]
            )

    def test_query_diff_validate_forces_schema_on_old(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        output = _stamped_graph(tmp_path)
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        assert cli.main(["query", "diff", str(output), str(output)]) == 0
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(["query", "diff", "--validate", str(output), str(output)])

    def test_query_diff_validate_forces_schema_on_new(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        output_old = _stamped_graph(tmp_path)
        root2 = tmp_path / "src2"
        _write(root2, "b.py", "def b():\n    pass\n")
        output_new = tmp_path / "graph2.json"
        assert (
            cli.main(["analyze", "--root", str(root2), "--output", str(output_new), str(root2)])
            == 0
        )
        call_count = 0
        mod = __import__("minotaur.graph_model.loading", fromlist=["_validate_wire_shape"])
        original_validate = mod._validate_wire_shape

        def fail_on_second(raw: object) -> None:
            nonlocal call_count
            call_count += 1
            if call_count >= 2:
                raise AssertionError("schema forced on NEW")
            original_validate(raw)

        monkeypatch.setattr("minotaur.graph_model.loading._validate_wire_shape", fail_on_second)
        # L-4: without --validate, both graphs are stamped, so the trusted
        # load path never calls the broken schema seam and the command
        # reports the structural difference despite the monkeypatch.
        assert cli.main(["query", "diff", str(output_old), str(output_new)]) == 1
        with pytest.raises(AssertionError, match="schema forced on NEW"):
            cli.main(["query", "diff", "--validate", str(output_old), str(output_new)])

    def test_query_callers_validate_forces_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """L-4: --validate is threaded for `query callers` too."""
        output = _stamped_graph(tmp_path)
        root = tmp_path / "src"
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        assert cli.main(["query", "callers", "--graph", str(output), "--root", str(root), "a"]) == 0
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(
                [
                    "query",
                    "callers",
                    "--graph",
                    str(output),
                    "--root",
                    str(root),
                    "--validate",
                    "--no-refresh",
                    "a",
                ]
            )

    def test_query_impact_validate_forces_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """L-4: --validate is threaded for `query impact` too."""
        output = _stamped_graph(tmp_path)
        root = tmp_path / "src"
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        assert cli.main(["query", "impact", "--graph", str(output), "--root", str(root), "a"]) == 0
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(
                [
                    "query",
                    "impact",
                    "--graph",
                    str(output),
                    "--root",
                    str(root),
                    "--validate",
                    "--no-refresh",
                    "a",
                ]
            )

    def test_query_unreferenced_validate_forces_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """L-4: --validate is threaded for `query unreferenced` too."""
        output = _stamped_graph(tmp_path)
        root = tmp_path / "src"
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        assert cli.main(["query", "unreferenced", "--graph", str(output), "--root", str(root)]) == 0
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(
                [
                    "query",
                    "unreferenced",
                    "--graph",
                    str(output),
                    "--root",
                    str(root),
                    "--validate",
                    "--no-refresh",
                ]
            )

    def test_visualize_validate_forces_schema(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        output = _stamped_graph(tmp_path)
        html_out = tmp_path / "viz.html"
        monkeypatch.setattr(
            "minotaur.graph_model.loading._validate_wire_shape",
            lambda raw: (_ for _ in ()).throw(AssertionError("schema forced")),
        )
        result = cli.main(["visualize", "--input", str(output), "--output", str(html_out)])
        assert result == 0
        html_out2 = tmp_path / "viz2.html"
        with pytest.raises(AssertionError, match="schema forced"):
            cli.main(
                ["visualize", "--input", str(output), "--output", str(html_out2), "--validate"]
            )


class TestStampAfterValidation:
    """AC-18: user-facing commands that fully validate a graph leave a sidecar."""

    def _assert_sidecar_matches_bytes(self, graph_path: Path) -> None:
        """Verify the sidecar contains the digest of the graph bytes on disk."""
        sidecar = stamp_path(graph_path)
        assert sidecar.exists(), f"sidecar not created for {graph_path}"
        expected = hashlib.sha256(graph_path.read_bytes()).hexdigest()
        assert sidecar.read_text(encoding="ascii").strip() == expected

    def test_query_definitions_stamps_unstamped_graph(self, tmp_path: Path) -> None:
        """AC-18 (a): query definitions exits 0 and leaves correct sidecar."""
        output, root = _unstamped_graph(tmp_path)
        status = cli.main(
            ["query", "definitions", "--graph", str(output), "--root", str(root), "a"]
        )
        assert status == 0
        self._assert_sidecar_matches_bytes(output)

    def test_query_context_stamps_unstamped_graph(self, tmp_path: Path) -> None:
        """AC-18 (a): query context exits 0 and leaves correct sidecar."""
        output, root = _unstamped_graph(tmp_path)
        status = cli.main(
            [
                "query",
                "context",
                "--graph",
                str(output),
                "--root",
                str(root),
                "--site",
                "a.py:1",
            ]
        )
        assert status == 0
        self._assert_sidecar_matches_bytes(output)

    def test_query_diff_stamps_both_graphs(self, tmp_path: Path) -> None:
        """AC-18 (a): query diff exits 1 and stamps OLD and NEW."""
        old_path, _ = _unstamped_graph(tmp_path)
        # Create a second unstamped graph in a subdirectory.
        root2 = tmp_path / "src2"
        _write(root2, "b.py", "def b():\n    pass\n")
        new_path = tmp_path / "graph2.json"
        assert (
            cli.main(["analyze", "--root", str(root2), "--output", str(new_path), str(root2)]) == 0
        )
        stamp_path(new_path).unlink()
        assert not stamp_path(old_path).exists()
        assert not stamp_path(new_path).exists()

        status = cli.main(["query", "diff", str(old_path), str(new_path)])
        assert status == 1
        self._assert_sidecar_matches_bytes(old_path)
        self._assert_sidecar_matches_bytes(new_path)

    def test_visualize_stamps_unstamped_graph(self, tmp_path: Path) -> None:
        """AC-18 (a): visualize exits 0 and leaves correct sidecar."""
        output, _ = _unstamped_graph(tmp_path)
        html_out = tmp_path / "viz.html"
        status = cli.main(["visualize", "--input", str(output), "--output", str(html_out)])
        assert status == 0
        self._assert_sidecar_matches_bytes(output)

    def test_visualize_output_preflight_refusal_creates_no_sidecar(self, tmp_path: Path) -> None:
        """M-4: a refused --output write must not still stamp the input graph."""
        output, _ = _unstamped_graph(tmp_path)
        html_out = tmp_path / "viz.html"
        html_out.write_text("old", encoding="utf-8")

        status = cli.main(["visualize", "--input", str(output), "--output", str(html_out)])

        assert status == 2
        assert not stamp_path(output).exists()

    def test_validate_flag_also_stamps(self, tmp_path: Path) -> None:
        """AC-18 (b): --validate also leaves a matching sidecar."""
        output, root = _unstamped_graph(tmp_path)
        status = cli.main(
            [
                "query",
                "definitions",
                "--graph",
                str(output),
                "--root",
                str(root),
                "--validate",
                "--no-refresh",
                "a",
            ]
        )
        assert status == 0
        self._assert_sidecar_matches_bytes(output)

    def test_stamped_graph_skips_stamp_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-18 (c): a stamped graph triggers no sidecar write.

        With _write_atomically monkeypatched to raise AssertionError, the
        query still exits 0, proving the write path is never entered when
        the stamp already matches (validated is False).
        """
        output = _stamped_graph(tmp_path)
        root = tmp_path / "src"
        monkeypatch.setattr(
            cli,
            "_write_atomically",
            lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("_write_atomically must not be called")
            ),
        )
        status = cli.main(
            [
                "query",
                "definitions",
                "--graph",
                str(output),
                "--root",
                str(root),
                "--no-refresh",
                "a",
            ]
        )
        assert status == 0

    def test_stamp_write_failure_swallowed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: object
    ) -> None:
        """AC-18 (d): OSError during stamp write does not fail the command."""
        output, root = _unstamped_graph(tmp_path)
        query_args = [
            "query",
            "definitions",
            "--graph",
            str(output),
            "--root",
            str(root),
            "--no-refresh",
            "a",
        ]

        # L-5: run the same query without failure injection first, so the
        # normal answer can be compared against the swallowed-failure run.
        baseline_status = cli.main(query_args)
        baseline_out = capsys.readouterr().out  # type: ignore[attr-defined]
        assert baseline_status == 0
        assert baseline_out
        # The baseline run stamped the graph; remove it so the failure-
        # injected run below exercises the same unstamped starting state.
        stamp_path(output).unlink()

        monkeypatch.setattr(
            cli,
            "_write_atomically",
            lambda *a, **kw: (_ for _ in ()).throw(OSError("simulated write failure")),
        )
        status = cli.main(query_args)
        captured = capsys.readouterr()  # type: ignore[attr-defined]
        assert status == 0
        assert not stamp_path(output).exists()
        assert captured.out == baseline_out

    def test_analyze_clean_skip_does_not_stamp(self, tmp_path: Path) -> None:
        """AC-18 (e): analyze's clean-skip probe leaves no sidecar."""
        root = tmp_path / "src"
        _write(root, "a.py", "x = 1\n")
        output = tmp_path / "graph.json"
        assert cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)]) == 0
        # Remove the sidecar that analyze's write path created.
        stamp_path(output).unlink()
        # Re-run analyze: the graph is clean, so it hits the skip path.
        status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)])
        assert status == 0
        assert not stamp_path(output).exists()

    def test_stamp_records_loaded_digest_not_current_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-18 (f): sidecar records digest of originally loaded bytes.

        The graph file is replaced on disk between the load and the stamp
        write. The sidecar must still equal the digest of the original bytes.
        """
        output, root = _unstamped_graph(tmp_path)
        original_bytes = output.read_bytes()
        original_digest = hashlib.sha256(original_bytes).hexdigest()

        original_load = cli.load_graph_file

        def load_then_replace(path: Path, **kwargs: object) -> object:
            result = original_load(path, **kwargs)
            # Replace the file on disk after reading it.
            path.write_bytes(b'{"replaced": true}')
            return result

        monkeypatch.setattr(cli, "load_graph_file", load_then_replace)
        status = cli.main(
            [
                "query",
                "definitions",
                "--graph",
                str(output),
                "--root",
                str(root),
                "--no-refresh",
                "a",
            ]
        )
        assert status == 0
        sidecar = stamp_path(output)
        assert sidecar.exists()
        assert sidecar.read_text(encoding="ascii").strip() == original_digest
        # The sidecar does NOT match the replaced file.
        replaced_digest = hashlib.sha256(output.read_bytes()).hexdigest()
        assert replaced_digest != original_digest


# ---------------------------------------------------------------------------
# Project configuration through the CLI (T02: AC-01..AC-05, AC-07..AC-10,
# AC-13). Discovery-sensitive tests run from cwds inside tmp_path Git
# repositories so the D-07 boundary makes them independent of anything above
# the temporary repo; in-process runs monkeypatch.chdir into the same repos.
# ---------------------------------------------------------------------------

_MINOTAUR_CONFIG = "[minotaur]\nschema_version = 1\n"


def _config_repo(tmp_path: Path, name: str = "repo") -> Path:
    """A Git work tree whose root is the discovery stop point for its tests."""
    root = tmp_path / name
    root.mkdir()
    assert _git(root, "init", "-q").returncode == 0
    assert _git(root, "config", "user.email", "tests@example.invalid").returncode == 0
    assert _git(root, "config", "user.name", "Minotaur Tests").returncode == 0
    return root


def _write_config(root: Path, body: str) -> Path:
    config = root / ".minotaur.toml"
    config.write_text(body, encoding="utf-8")
    return config


def _run_in(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    """Run one CLI invocation from ``cwd`` (subprocess inherits the env)."""
    return subprocess.run(
        [sys.executable, "-m", "minotaur", *argv],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize("outside_project", [False, True])
def test_configured_missing_target_error_omits_working_directory_hint(
    tmp_path: Path, outside_project: bool
) -> None:
    root = _config_repo(tmp_path)
    config = _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src/missing.py"]\n',
    )
    if outside_project:
        cwd = tmp_path / "elsewhere"
        cwd.mkdir()
        completed = _run_in(cwd, "analyze", "--config", str(config))
    else:
        completed = _run_in(root, "analyze")

    assert completed.returncode == 2
    assert completed.stderr == (
        f"minotaur: error: target does not exist: {root / 'src/missing.py'}\n"
    )
    assert not (root / "g.json").exists()
    assert not stamp_path(root / "g.json").exists()


def _file_paths(graph: dict[str, object]) -> set[str]:
    return {node["path"] for node in graph["nodes"] if node["node_class"] == "file"}


@pytest.fixture
def argument_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "value = 1\n\ndef app():\n    return value\n")
    body = _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n'
    _write_config(root, body)
    _write(root, "alt.toml", body.replace('"g.json"', '"alt.json"'))
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def help_resolver_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    original = cli.resolve_config
    calls: list[dict[str, object]] = []

    def recording(start: Path, **kwargs: object) -> object:
        calls.append(kwargs)
        return original(start, **kwargs)

    monkeypatch.setattr(cli, "resolve_config", recording)
    return calls


@pytest.mark.parametrize(
    "command",
    [
        ["analyze"],
        ["visualize"],
        *[
            ["query", name]
            for name in (
                "callers",
                "consumers",
                "context",
                "definitions",
                "impact",
                "surface",
                "system-deps",
                "systems",
                "unreferenced",
                "diff",
            )
        ],
    ],
)
def test_configured_help_locates_without_resolving_invalid_config(
    argument_project: Path,
    help_resolver_calls: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    _write_config(argument_project, "[minotaur]\nschema_version = 99\n")
    with pytest.raises(SystemExit) as result:
        cli.main([*command, "--help"])
    assert result.value.code == 0
    output = capsys.readouterr()
    assert output.err == ""
    text = " ".join(output.out.split())
    assert "--config CONFIG" in text
    if command == ["analyze"]:
        assert "--scope NAME" in text
        assert "[--root ROOT]" in text
        assert "[--output OUTPUT]" in text
    elif command == ["visualize"]:
        assert "[--input INPUT]" in text
    elif command == ["query", "diff"]:
        assert "[OLD] [NEW]" in text
        assert "--scope NAME" in text
    else:
        assert "[--graph GRAPH]" in text
        assert "[--root ROOT]" in text
    assert help_resolver_calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["analyze", "--help", "--config", "nope.toml"],
        ["analyze", "-h", "--config", "nope.toml"],
        ["visualize", "--help", "--config", "nope.toml"],
        ["query", "callers", "--help", "--config", "nope.toml"],
        ["analyze", "--help", "--config="],
    ],
)
def test_help_after_config_locate_error_shows_configured_grammar(
    argument_project: Path,
    help_resolver_calls: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
    args: list[str],
) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(args)
    assert result.value.code == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "--config CONFIG" in output.out
    if args[0] == "analyze":
        assert "--scope NAME" in output.out
    assert help_resolver_calls == []


def test_help_symbol_preserves_original_config_error_and_graph(
    argument_project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["analyze"]) == 0
    # The walk-up config can answer a query if the original error is lost.
    assert cli.main(["query", "definitions", "--", "--help"]) == 0
    capsys.readouterr()
    graph = argument_project / "g.json"
    before = graph.read_bytes(), stamp_path(graph).read_bytes()
    assert cli.main(["query", "definitions", "--config", "nope.toml", "--", "--help"]) == 2
    output = capsys.readouterr()
    assert "config file does not exist: nope.toml" in output.err
    assert output.out == ""
    assert (graph.read_bytes(), stamp_path(graph).read_bytes()) == before


@pytest.mark.parametrize("command", [["analyze"], ["query", "callers"]])
def test_config_free_help_keeps_strict_grammar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    help_resolver_calls: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    monkeypatch.chdir(_config_repo(tmp_path))
    with pytest.raises(SystemExit) as result:
        cli.main([*command, "--help"])
    assert result.value.code == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "--config" not in output.out
    assert "--scope" not in output.out
    if command == ["analyze"]:
        usage = " ".join(output.out.split("\n\n", 1)[0].split())
        assert "--root ROOT" in usage
        assert "[--root ROOT]" not in usage
    assert help_resolver_calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["query", "diff", "a.json", "b.json", "--help"],
        ["query", "diff", "--systems", "--help", "--config", "nope.toml"],
    ],
)
def test_explicit_and_systems_help_bypass_config_discovery(
    argument_project: Path,
    help_resolver_calls: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
    args: list[str],
) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(args)
    assert result.value.code == 0
    output = capsys.readouterr()
    assert output.err == ""
    if "--systems" in args:
        assert "--before-config" in output.out
    else:
        text = " ".join(output.out.split())
        assert "OLD NEW" in text
        assert "[OLD]" not in text
        assert "--config CONFIG" not in text
        assert "--scope NAME" not in text
    assert help_resolver_calls == []


@pytest.mark.parametrize("command", [["analyze"], ["query", "diff"]])
def test_help_survives_git_probe_failure_in_orphaned_worktree(
    tmp_path: Path,
    command: list[str],
) -> None:
    main = _config_repo(tmp_path, "main")
    _write(main, "app.py", "value = 1\n")
    assert _git(main, "add", "app.py").returncode == 0
    assert _git(main, "commit", "-qm", "initial").returncode == 0
    linked = tmp_path / "linked"
    assert _git(main, "worktree", "add", "-q", str(linked)).returncode == 0
    main.rename(tmp_path / "moved")
    failure = _run_in(linked, *command)
    assert failure.returncode == 2
    assert "minotaur: error:" in failure.stderr
    assert "not a git repository (or any" not in failure.stderr
    result = _run_in(linked, *command, "--help")
    assert result.returncode == 0
    assert result.stderr == ""
    assert "--config CONFIG" in result.stdout
    assert "--scope NAME" in result.stdout


@pytest.mark.parametrize("option", [["--conf", "alt.toml"], ["--conf=alt.toml"]])
def test_analyze_rejects_abbreviated_config_without_writes(
    argument_project: Path, capsys: pytest.CaptureFixture[str], option: list[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["analyze", *option])

    captured = capsys.readouterr()
    assert error.value.code == 2
    assert captured.out == ""
    assert "unrecognized arguments: --conf" in captured.err
    for name in ("g.json", "alt.json"):
        graph = argument_project / name
        assert not graph.exists()
        assert not stamp_path(graph).exists()


@pytest.mark.parametrize("option", [["--config", "alt.toml"], ["--config=alt.toml"]])
def test_analyze_exact_config_selects_alternate_graph(
    argument_project: Path, option: list[str]
) -> None:
    assert cli.main(["analyze", *option]) == 0
    graph = argument_project / "alt.json"
    assert _paths(graph) == {"src/app.py"}
    assert stamp_path(graph).read_text().strip() == hashlib.sha256(graph.read_bytes()).hexdigest()
    assert not (argument_project / "g.json").exists()
    assert not stamp_path(argument_project / "g.json").exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ["visualize", "--output", "o.html", "--conf=alt.toml"],
        ["query", "callers", "src.app.app", "--conf=alt.toml"],
    ],
)
def test_graph_consumers_reject_abbreviated_config_without_writes(
    argument_project: Path, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    assert cli.main(["analyze"]) == 0
    graph = argument_project / "g.json"
    original = graph.read_bytes()
    sidecar = stamp_path(graph).read_bytes()
    capsys.readouterr()

    with pytest.raises(SystemExit) as error:
        cli.main(arguments)

    captured = capsys.readouterr()
    assert error.value.code == 2
    assert captured.out == ""
    assert "unrecognized arguments: --conf=alt.toml" in captured.err
    assert graph.read_bytes() == original
    assert stamp_path(graph).read_bytes() == sidecar
    assert not (argument_project / "o.html").exists()
    assert not (argument_project / "alt.json").exists()
    assert not stamp_path(argument_project / "alt.json").exists()


@pytest.mark.parametrize(
    ("arguments", "token"),
    [
        (["g.json", "g.json", "--js"], "--js"),
        (["--sc=foo"], "--sc=foo"),
        (["--systems", "--det"], "--det"),
        (["--systems", "--befor", "x"], "--befor"),
    ],
)
def test_diff_modes_reject_abbreviated_options_without_writes(
    argument_project: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    token: str,
) -> None:
    assert cli.main(["analyze"]) == 0
    before = {path: path.read_bytes() for path in argument_project.rglob("*") if path.is_file()}
    capsys.readouterr()

    with pytest.raises(SystemExit) as error:
        cli.main(["query", "diff", *arguments])

    captured = capsys.readouterr()
    assert error.value.code == 2
    assert captured.out == ""
    assert f"unrecognized arguments: {token}" in captured.err
    assert "unknown system" not in captured.err
    after = {path: path.read_bytes() for path in argument_project.rglob("*") if path.is_file()}
    assert after == before


@pytest.mark.parametrize("command", [[], ["query"], ["analyze"]])
def test_parsers_reject_abbreviated_help(
    argument_project: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main([*command, "--hel"])

    captured = capsys.readouterr()
    assert error.value.code == 2
    assert captured.out == ""
    if command == ["analyze"]:
        assert "unrecognized arguments: --hel" in captured.err
    assert not (argument_project / "g.json").exists()
    assert not stamp_path(argument_project / "g.json").exists()


@pytest.mark.parametrize("option", ["-h", "--help"])
def test_analyze_exact_help_remains_available(
    argument_project: Path, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["analyze", option])

    captured = capsys.readouterr()
    assert error.value.code == 0
    assert "usage: minotaur analyze" in captured.out
    assert captured.err == ""
    assert not (argument_project / "g.json").exists()
    assert not stamp_path(argument_project / "g.json").exists()


def _scope_project(
    tmp_path: Path,
    *,
    files: str = "src/auth/api.py",
    directory: str = "auth",
    declared_name: str = "auth",
) -> Path:
    root = _config_repo(tmp_path, "scope-project")
    _write(root, "src/auth/api.py", "from external import helper\nhelper()\n")
    _write(root, "src/other.py", "def other():\n    return 1\n")
    systems = root / "docs" / "systems" / directory
    systems.mkdir(parents=True)
    (systems / "system.toml").write_text(
        f'schema_version = 1\nname = "{declared_name}"\nfiles = ['
        + ", ".join(f'"{entry}"' for entry in files.split(","))
        + "]\n",
        encoding="utf-8",
    )
    _write_config(
        root,
        _MINOTAUR_CONFIG
        + 'root = "."\ngraph = "graph.json"\ntargets = ["src"]\nsystems_dir = "docs/systems"\n',
    )
    assert _git(root, "add", ".").returncode == 0
    assert _git(root, "commit", "-m", "scope fixtures").returncode == 0
    return root


@pytest.mark.parametrize(
    ("directory", "declared_name"),
    [("actual", "declared"), ("safe", "../escape")],
)
def test_analyze_scope_writes_beside_validated_definition_directory(
    tmp_path: Path, directory: str, declared_name: str
) -> None:
    root = _scope_project(
        tmp_path,
        directory=directory,
        declared_name=declared_name,
    )
    definition_directory = root / "docs" / "systems" / directory
    output = definition_directory / "graph.json"
    name_composed_output = root / "docs" / "systems" / declared_name / "graph.json"

    completed = _run_in(root, "analyze", "--scope", declared_name)

    assert completed.returncode == 0, completed.stderr
    assert output.is_file()
    assert stamp_path(output).is_file()
    assert not name_composed_output.exists()
    graph = json.loads(output.read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"src/auth/api.py"}


def test_analyze_scope_absolute_name_cannot_redirect_output(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside-output"
    outside.mkdir()
    root = _scope_project(
        tmp_path,
        directory="actual",
        declared_name=str(outside),
    )

    completed = _run_in(root, "analyze", "--scope", str(outside))

    assert completed.returncode == 0, completed.stderr
    assert (root / "docs" / "systems" / "actual" / "graph.json").is_file()
    assert not (outside / "graph.json").exists()


def test_analyze_scope_writes_truthful_schema_graph_and_sidecar(tmp_path: Path) -> None:
    root = _scope_project(tmp_path)
    completed = _run_in(root, "analyze", "--scope", "auth")
    output = root / "docs" / "systems" / "auth" / "graph.json"

    assert completed.returncode == 0, completed.stderr
    assert output.exists()
    graph = json.loads(output.read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"src/auth/api.py"}
    unresolved = [node for node in graph["nodes"] if node["node_class"] == "unresolved-reference"]
    assert unresolved
    assert all(node["location"]["path"] == "src/auth/api.py" for node in unresolved)
    assert graph["source_control"]["commit"] == _git(root, "rev-parse", "HEAD").stdout.strip()
    assert (
        stamp_path(output).read_text(encoding="ascii").strip()
        == hashlib.sha256(output.read_bytes()).hexdigest()
    )
    loaded = load_graph_file(output)
    assert loaded.document.to_dict() == graph


def test_committed_scope_diff_missing_target_omits_working_directory_hint(
    tmp_path: Path,
) -> None:
    root = _scope_project(tmp_path)
    analyzed = _run_in(root, "analyze", "--scope", "auth")
    assert analyzed.returncode == 0, analyzed.stderr
    output = root / "docs" / "systems" / "auth" / "graph.json"
    assert _git(root, "add", str(output), str(stamp_path(output))).returncode == 0
    assert _git(root, "commit", "-m", "record scope graph").returncode == 0
    target = root / "src" / "auth" / "api.py"
    target.unlink()

    completed = _run_in(root, "query", "diff", "--scope", "auth")

    assert completed.returncode == 2
    assert completed.stderr == f"minotaur: error: target does not exist: {target}\n"
    assert completed.stdout == ""


def test_analyze_scope_refuses_a_child_folder_link_outside_before_writing(
    tmp_path: Path,
) -> None:
    """A system folder link out of systems_dir never writes beside its target."""
    root = _scope_project(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "system.toml").write_text(
        'schema_version = 1\nname = "evil"\nfiles = ["src/auth/api.py"]\n', encoding="utf-8"
    )
    link = root / "docs" / "systems" / "evil"
    link.symlink_to(victim, target_is_directory=True)

    completed = _run_in(root, "analyze", "--scope", "evil")

    assert completed.returncode == 2
    assert "system folder escapes the systems folder" in completed.stderr
    assert str(victim.resolve()) in completed.stderr
    assert not (victim / "graph.json").exists()
    assert not (victim / "graph.json.sha256").exists()


def test_scope_read_routes_refuse_a_child_folder_link_outside(tmp_path: Path) -> None:
    """Query, committed diff and visualize refuse before the outside TOML is parsed."""
    root = _scope_project(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "system.toml").write_text("not valid [[[\n", encoding="utf-8")
    (root / "docs" / "systems" / "evil").symlink_to(victim, target_is_directory=True)
    assert _run_in(root, "analyze").returncode == 0

    for arguments in (("query", "systems"), ("query", "diff", "--scope", "evil")):
        completed = _run_in(root, *arguments)
        assert completed.returncode == 2, arguments
        assert "system folder escapes the systems folder" in completed.stderr
        assert "invalid TOML" not in completed.stderr

    output = root / "docs" / "systems" / "overview.html"
    completed = _run_in(
        root, "visualize", "--input", str(root / "graph.json"), "--output", str(output)
    )

    assert completed.returncode == 2
    assert "system folder escapes the systems folder" in completed.stderr
    assert "invalid TOML" not in completed.stderr
    assert not output.exists()


def test_query_systems_refuses_a_definition_link_outside_before_parsing(tmp_path: Path) -> None:
    """A linked system.toml out of systems_dir is refused before its TOML is parsed."""
    root = _scope_project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "system.toml").write_text("not valid [[[\n", encoding="utf-8")
    definition = root / "docs" / "systems" / "core"
    definition.mkdir(parents=True)
    (definition / "system.toml").symlink_to(outside / "system.toml")

    completed = _run_in(root, "query", "systems")

    assert completed.returncode == 2
    assert "system definition escapes the systems folder" in completed.stderr
    assert "invalid TOML" not in completed.stderr


def test_analyze_config_below_root_refuses_root_outside_the_config_folder(
    tmp_path: Path,
) -> None:
    """The ordinary route refuses a config-below-root declaration by field."""
    root = _config_repo(tmp_path, "parity-repo")
    _write(root, "app.py", "def app():\n    return 1\n")
    _write(
        root,
        "sub/.minotaur.toml",
        _MINOTAUR_CONFIG + 'root = ".."\ngraph = "g.json"\ntargets = ["app.py"]\n',
    )
    assert _git(root, "add", ".").returncode == 0
    assert _git(root, "commit", "-m", "parity fixture").returncode == 0

    completed = _run_in(root / "sub", "analyze")

    assert completed.returncode == 2
    assert "configured root escapes the config folder" in completed.stderr
    assert "allowed folder is" in completed.stderr


def test_analyze_scope_has_whole_repo_skip_refresh_and_force_lifecycle(tmp_path: Path) -> None:
    root = _scope_project(tmp_path)
    output = root / "docs" / "systems" / "auth" / "graph.json"
    assert _run_in(root, "analyze", "--scope", "auth").returncode == 0
    original = output.read_bytes()
    original_sidecar = stamp_path(output).read_bytes()
    original_mtime = output.stat().st_mtime_ns

    _write(root, "unselected.py", "value = 2\n")
    assert _git(root, "add", "unselected.py").returncode == 0
    assert _git(root, "commit", "-m", "unselected change").returncode == 0
    skipped = _run_in(root, "analyze", "--scope", "auth")
    assert skipped.returncode == 0, skipped.stderr
    assert "graph is up to date, skipping analysis" in skipped.stderr
    assert output.read_bytes() == original
    assert stamp_path(output).read_bytes() == original_sidecar
    assert output.stat().st_mtime_ns == original_mtime

    _write(root, "src/auth/api.py", "from external import helper\nhelper()\nvalue = 3\n")
    assert _git(root, "add", "src/auth/api.py").returncode == 0
    assert _git(root, "commit", "-m", "selected change").returncode == 0
    expected_commit = _git(root, "rev-parse", "HEAD").stdout.strip()
    refreshed = _run_in(root, "analyze", "--scope", "auth")
    assert refreshed.returncode == 0, refreshed.stderr
    assert (
        json.loads(output.read_text(encoding="utf-8"))["source_control"]["commit"]
        == expected_commit
    )

    forced_commit = _git(root, "rev-parse", "HEAD").stdout.strip()
    forced = _run_in(root, "analyze", "--scope", "auth", "--force")
    assert forced.returncode == 0, forced.stderr
    assert (
        json.loads(output.read_text(encoding="utf-8"))["source_control"]["commit"] == forced_commit
    )


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("--scope", "aut"), "unknown system: aut"),
        (("--scope", "auth", "extra.py"), "--scope cannot be combined with positional targets"),
        (("--scope", "auth", "--output", "other.json"), "--scope cannot be combined with --output"),
    ],
)
def test_analyze_scope_rejects_unknown_and_conflicting_invocations(
    tmp_path: Path, args: tuple[str, ...], expected: str
) -> None:
    root = _scope_project(tmp_path)
    completed = _run_in(root, "analyze", *args)
    assert completed.returncode == 2
    assert expected in completed.stderr


def test_analyze_scope_rejects_duplicate_missing_and_unsupported_declarations(
    tmp_path: Path,
) -> None:
    root = _scope_project(tmp_path, files="src/auth/missing.py")
    missing = _run_in(root, "analyze", "--scope", "auth")
    assert missing.returncode == 2
    assert missing.stderr == (
        f"minotaur: error: target does not exist: {root / 'src/auth/missing.py'}\n"
    )

    second = root / "docs" / "systems" / "second"
    second.mkdir()
    (second / "system.toml").write_text(
        'schema_version = 1\nname = "auth"\nfiles = ["src/other.py"]\n', encoding="utf-8"
    )
    duplicate = _run_in(root, "analyze", "--scope", "auth")
    assert duplicate.returncode == 2
    assert "duplicate system name: auth" in duplicate.stderr

    (root / "docs" / "systems" / "second" / "system.toml").unlink()
    (root / "docs" / "systems" / "second").rmdir()
    (root / "docs" / "systems" / "auth" / "system.toml").write_text(
        'schema_version = 1\nname = "auth"\nfiles = ["src/notes.txt"]\n', encoding="utf-8"
    )
    _write(root, "src/notes.txt", "not source\n")
    unsupported = _run_in(root, "analyze", "--scope", "auth")
    assert unsupported.returncode == 2
    assert "unsupported source file" in unsupported.stderr


def test_analyze_from_nested_directory_uses_discovered_config_only(
    tmp_path: Path,
) -> None:
    """AC-01: no flags plus a nested cwd discovers the config and its targets."""
    root = _config_repo(tmp_path)
    _write(root, "app/one.py", "def one():\n    return 1\n")
    _write(root, "app/two.py", "def two():\n    return 2\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "minotaur-graph.json"\ntargets = ["app"]\n',
    )
    nested = root / "work"
    nested.mkdir()

    completed = _run_in(nested, "analyze")

    graph_path = root / "minotaur-graph.json"
    assert completed.returncode == 0, completed.stderr
    assert graph_path.exists()
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"app/one.py", "app/two.py"}


def test_analyze_explicit_output_and_targets_override_only_their_fields(
    tmp_path: Path,
) -> None:
    """AC-02: an explicit --output and positionals override per field."""
    root = _config_repo(tmp_path)
    _write(root, "app/one.py", "def one():\n    return 1\n")
    _write(root, "extra.py", "def extra():\n    return 1\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "configured.json"\ntargets = ["app"]\n',
    )

    completed = _run_in(root, "analyze", "--output", "out.json", "extra.py")

    assert completed.returncode == 0, completed.stderr
    assert not (root / "configured.json").exists()
    graph = json.loads((root / "out.json").read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"extra.py"}
    assert graph["extensions"]["minotaur"]["selection"] == ["extra.py"]


def test_analyze_explicit_root_override_reanchors_only_selection(
    tmp_path: Path,
) -> None:
    """AC-02: an explicit --root changes selection anchoring, not the graph."""
    repo = _config_repo(tmp_path)
    project = repo / "project"
    _write(project, "src/app.py", "def app():\n    return 1\n")
    _write_config(
        project,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n',
    )

    completed = _run_in(project, "analyze", "--root", str(repo))

    assert completed.returncode == 0, completed.stderr
    graph = json.loads((project / "g.json").read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"project/src/app.py"}


def test_no_config_usage_error_writes_no_graph_or_stamp(tmp_path: Path) -> None:
    """AC-03: no config keeps argparse's exact usage error and writes nothing."""
    root = _config_repo(tmp_path)

    completed = _run_in(root, "analyze", "--root", str(root))

    assert completed.returncode == 2
    assert "the following arguments are required" in completed.stderr
    assert list(root.glob("*.json")) == []
    assert list(root.glob("*.sha256")) == []


def test_resolver_double_observes_each_consumer_once_never_diff_or_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-04(1): one resolver call per config-consuming trigger; none for help/diff."""
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "value = 1\n\ndef app():\n    return value\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n',
    )
    nested = root / "work"
    nested.mkdir()
    monkeypatch.chdir(nested)
    # Prime the configured graph while the double is not yet active.
    assert cli.main(["analyze"]) == 0

    original = cli.resolve_config
    calls: list[dict[str, object]] = []

    def recording(start: Path, **kwargs: object) -> object:
        calls.append(kwargs)
        return original(start, **kwargs)

    monkeypatch.setattr(cli, "resolve_config", recording)

    with pytest.raises(SystemExit) as help_info:
        cli.main(["analyze", "--help"])
    assert help_info.value.code == 0
    assert calls == []
    graph = root / "g.json"
    assert cli.main(["query", "diff", str(graph), str(graph)]) == 0
    assert calls == []

    assert cli.main(["analyze"]) == 0
    assert len(calls) == 1
    calls.clear()
    assert cli.main(["query", "unreferenced"]) == 0
    assert len(calls) == 1
    calls.clear()
    assert cli.main(["query", "context", "--site", "src/app.py:1"]) == 0
    assert len(calls) == 1
    calls.clear()
    assert cli.main(["visualize", "--output", str(root / "view.html")]) == 0
    assert len(calls) == 1
    calls.clear()
    assert cli.main(["analyze", "--output", str(root / "mixed.json"), str(root / "src")]) == 0
    assert len(calls) == 1
    assert calls[0]["explicit_graph"] == Path(root / "mixed.json")
    assert calls[0]["explicit_targets"] == (Path(root / "src"),)


def test_no_module_other_than_config_imports_a_toml_parser() -> None:
    """AC-04(2): consumer-side TOML re-resolution fails this source-text check."""
    package = Path(__file__).parents[1] / "src" / "minotaur"
    offenders = []
    for module in sorted(package.rglob("*.py")):
        relative = module.relative_to(package)
        if relative == Path("config.py"):
            continue
        text = module.read_text(encoding="utf-8")
        if "import tomllib" in text or "import tomli" in text:
            offenders.append(str(module))
    assert offenders == []


def test_every_config_validation_violation_exits_two_and_writes_nothing(
    tmp_path: Path,
) -> None:
    """AC-05: each R-05/R-06 failure exits 2, names the field, writes no graph."""
    cases: list[tuple[str, str, str]] = [
        (
            "unsupported-schema-version",
            '[minotaur]\nschema_version = 2\ntargets = ["src"]\n',
            "schema_version",
        ),
        (
            "unknown-field",
            _MINOTAUR_CONFIG + 'bogus = 1\ntargets = ["src"]\n',
            "bogus",
        ),
        (
            "wrong-targets-type",
            _MINOTAUR_CONFIG + 'targets = "src"\n',
            "list of strings",
        ),
        ("missing-schema-version", '[minotaur]\ntargets = ["src"]\n', "schema_version"),
        ("missing-targets", "[minotaur]\nschema_version = 1\n", "targets"),
        ("empty-targets", "[minotaur]\nschema_version = 1\ntargets = []\n", "not be empty"),
        (
            "escaping-target",
            _MINOTAUR_CONFIG + 'root = "."\ntargets = ["../escape"]\n',
            "escapes root",
        ),
        (
            "expectations-dir-field",
            _MINOTAUR_CONFIG + 'expectations_dir = "expect"\ntargets = ["src"]\n',
            "expectations_dir",
        ),
        (
            "server-settings-field",
            _MINOTAUR_CONFIG + 'server = {host = "x"}\ntargets = ["src"]\n',
            "server",
        ),
    ]
    for label, body, expected in cases:
        root = _config_repo(tmp_path, label)
        _write_config(root, body)
        completed = _run_in(root, "analyze")
        assert completed.returncode == 2, label
        assert expected in completed.stderr, label
        assert list(root.glob("*.json")) == [], label
        assert list(root.glob("*.sha256")) == [], label


def test_config_with_systems_dir_still_analyzes_at_exit_zero(tmp_path: Path) -> None:
    """AC-01: a located config carrying systems_dir is accepted and analyzes."""
    root = _config_repo(tmp_path)
    _write(root, "app/one.py", "def one():\n    return 1\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["app"]\n'
        'systems_dir = "docs/systems"\n',
    )

    completed = _run_in(root, "analyze")

    assert completed.returncode == 0, completed.stderr
    assert (root / "g.json").is_file()


def test_nonexistent_explicit_config_exits_two_names_path_and_writes_nothing(
    tmp_path: Path,
) -> None:
    """AC-05: a --config path that does not exist fails before parsing."""
    root = _config_repo(tmp_path)
    missing = root / "missing.toml"

    completed = _run_in(root, "analyze", "--config", str(missing))

    assert completed.returncode == 2
    assert str(missing) in completed.stderr
    assert list(root.glob("*.json")) == []
    assert list(root.glob("*.sha256")) == []


def test_fully_explicit_analyze_beside_invalid_config_exits_two_and_writes_nothing(
    tmp_path: Path,
) -> None:
    """AC-07: a present config is validated even when every flag is explicit."""
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "def app():\n    return 1\n")
    _write_config(root, '[minotaur]\nschema_version = 99\ntargets = ["src"]\n')
    output = root / "out.json"

    completed = _run_in(root, "analyze", "--root", str(root), "--output", str(output), "src")

    assert completed.returncode == 2
    assert "schema_version" in completed.stderr
    assert not output.exists()
    assert not stamp_path(output).exists()


def test_visualize_input_defaults_and_excerpts_follow_config_root_existence(
    tmp_path: Path,
) -> None:
    """AC-08: config input default; source-root default only when root exists."""
    root = _config_repo(tmp_path)
    # A call keeps the ``def app`` line in a call excerpt; a graph of only
    # references and contains no longer discloses source text.
    _write(
        root,
        "src/app.py",
        "value = 1\n\ndef app():\n    return value\n\ndef run():\n    return app()\n",
    )
    explicit_graph = tmp_path / "explicit.json"
    primed = _run_in(root, "analyze", "--root", str(root), "--output", str(explicit_graph), "src")
    assert primed.returncode == 0, primed.stderr

    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n')
    with_root = _run_in(
        root, "visualize", "--input", str(explicit_graph), "--output", str(root / "with.html")
    )
    assert with_root.returncode == 0, with_root.stderr
    assert "def app" in (root / "with.html").read_text(encoding="utf-8")

    _write_config(root, _MINOTAUR_CONFIG + 'root = "absent"\ngraph = "g.json"\ntargets = ["src"]\n')
    without_root = _run_in(
        root, "visualize", "--input", str(explicit_graph), "--output", str(root / "without.html")
    )
    assert without_root.returncode == 0, without_root.stderr
    assert "def app" not in (root / "without.html").read_text(encoding="utf-8")


def test_visualize_requires_output_even_when_config_is_present(tmp_path: Path) -> None:
    """AC-08: --output stays required beside a config; usage error exits 2."""
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "def app():\n    return 1\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n')
    primed = _run_in(root, "analyze")
    assert primed.returncode == 0, primed.stderr

    completed = _run_in(root, "visualize")

    assert completed.returncode == 2
    assert "--output" in completed.stderr
    assert "the following arguments are required" in completed.stderr


def test_query_context_fills_graph_and_root_from_config_and_diff_stays_free(
    tmp_path: Path,
) -> None:
    """AC-09: config-only context answers; diff beside an invalid config answers."""
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "value = 1\n\ndef app():\n    return value\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n')
    nested = root / "nested"
    nested.mkdir()
    primed = _run_in(nested, "analyze")
    assert primed.returncode == 0, primed.stderr

    context_run = _run_in(nested, "query", "context", "--site", "src/app.py:3")
    assert context_run.returncode == 0, context_run.stderr
    assert "def app()" in context_run.stdout

    _write_config(root, "[minotaur]\nschema_version = 99\n")
    diff = _run_in(nested, "query", "diff", str(root / "g.json"), str(root / "g.json"))
    assert diff.returncode == 0, diff.stderr


def test_config_targets_do_not_leak_into_unreferenced_path_filters(
    tmp_path: Path,
) -> None:
    """AC-10: config targets stay analysis-only; query filters stay root-relative."""
    root = _config_repo(tmp_path)
    _write(root, "app/mod.py", "def mod_symbol():\n    return 1\n")
    _write(root, "extra/other.py", "def other_symbol():\n    return 1\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["app"]\n')
    nested = root / "nested"
    nested.mkdir()
    primed = _run_in(root, "analyze", "--output", "g.json", "--force", "app", "extra")
    assert primed.returncode == 0, primed.stderr

    unfiltered = _run_in(nested, "query", "unreferenced")
    assert unfiltered.returncode == 0, unfiltered.stderr
    assert "mod_symbol" in unfiltered.stdout
    assert "other_symbol" in unfiltered.stdout

    filtered = _run_in(nested, "query", "unreferenced", "extra")
    assert filtered.returncode == 0, filtered.stderr
    assert "other_symbol" in filtered.stdout
    assert "mod_symbol" not in filtered.stdout


def test_config_graph_spelling_keeps_sidecar_trust_until_an_explicit_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-13: one canonical config graph spelling; explicit override revalidates safely."""
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "value = 1\n\ndef app():\n    return value\n")
    (root / "graphs").mkdir()
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "graphs/tracked.json"\ntargets = ["src"]\n',
    )
    nested = root / "nested"
    nested.mkdir()
    monkeypatch.chdir(nested)
    assert cli.main(["analyze"]) == 0
    tracked = (root / "graphs" / "tracked.json").resolve()
    assert tracked.exists()
    assert stamp_path(tracked).exists()

    original = loading._validate_wire_shape
    validated: list[str] = []

    def record(raw: object) -> None:
        validated.append("schema")
        original(raw)

    monkeypatch.setattr(loading, "_validate_wire_shape", record)

    assert cli.main(["query", "unreferenced"]) == 0
    assert validated == []

    alternate = root / "alternate.json"
    alternate.write_bytes(tracked.read_bytes())
    explicit = cli.main(["query", "unreferenced", "--graph", str(alternate), "--root", str(root)])
    assert explicit == 0
    assert validated == ["schema"]
    assert stamp_path(alternate).exists()


def test_visualize_without_input_renders_content_from_the_config_graph(
    tmp_path: Path,
) -> None:
    """AC-08: with --input omitted the config graph is the input and renders.

    The AC-04 resolver-double proof only asserts exit 0 for a config-input
    visualize; this asserts the rendered HTML actually carries content from the
    config graph (the file ``analyze`` wrote to the configured ``graph``), so a
    default that pointed at a different, existing graph would fail here.
    """
    root = _config_repo(tmp_path)
    # The asserted ``def app`` line reaches the page through the call excerpt.
    _write(
        root,
        "src/app.py",
        "value = 1\n\ndef app():\n    return value\n\ndef run():\n    return app()\n",
    )
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n')
    primed = _run_in(root, "analyze")
    assert primed.returncode == 0, primed.stderr
    assert (root / "g.json").exists()

    completed = _run_in(root, "visualize", "--output", str(root / "config.html"))

    assert completed.returncode == 0, completed.stderr
    assert "def app" in (root / "config.html").read_text(encoding="utf-8")


def test_analyze_refuses_an_escaping_graph_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A config graph outside the config folder exits 2 before any graph write."""
    root = _config_repo(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    _write(root, "app.py", "value = 1\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "../victim/x.json"\ntargets = ["app.py"]\n',
    )
    monkeypatch.chdir(root)

    assert cli.main(["analyze"]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "configured graph escapes the config folder" in captured.err
    assert "../victim/x.json" in captured.err
    assert str((victim / "x.json").resolve()) in captured.err
    assert f"(allowed folder is {root.resolve()})" in captured.err
    assert not (victim / "x.json").exists()
    assert not stamp_path(victim / "x.json").exists()


def test_visualize_refuses_an_escaping_graph_before_loading_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The confinement refusal wins over a graph-load error from the outside file."""
    root = _config_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "g.json").write_text("not json", encoding="utf-8")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "."\ngraph = "../outside/g.json"\ntargets = ["app.py"]\n',
    )
    monkeypatch.chdir(root)

    status = cli.main(["visualize", "--output", str(root / "view.html")])

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert "configured graph escapes the config folder" in captured.err
    assert "not valid JSON" not in captured.err
    assert not (root / "view.html").exists()


def test_committed_diff_refuses_an_escaping_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Committed diff resolves the located config and names the escaping root."""
    root = _config_repo(tmp_path)
    _write(root, "app.py", "value = 1\n")
    _write_config(
        root,
        _MINOTAUR_CONFIG + 'root = "../elsewhere"\ntargets = ["app.py"]\n',
    )
    monkeypatch.chdir(root)

    status = cli.main(["query", "diff"])

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert "configured root escapes the config folder" in captured.err
    assert "../elsewhere" in captured.err


def _linked_config_project(tmp_path: Path) -> tuple[Path, Path]:
    """A project whose config link sits in ``proj`` and targets a file in ``shared``."""
    proj = tmp_path / "proj"
    shared = tmp_path / "shared"
    proj.mkdir()
    shared.mkdir()
    _write(proj, "a.py", "value = 1\n")
    _write(shared, "base.toml", '[minotaur]\nschema_version = 1\ntargets = ["a.py"]\n')
    (proj / ".minotaur.toml").symlink_to(shared / "base.toml")
    return proj, shared


def test_linked_config_analyze_walk_up_anchors_at_the_link_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Walk-up discovery of a linked config anchors at the link's own folder."""
    proj, shared = _linked_config_project(tmp_path)
    monkeypatch.chdir(proj)

    assert cli.main(["analyze"]) == 0

    graph = json.loads((proj / "minotaur-graph.json").read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"a.py"}
    assert sorted(path.name for path in shared.iterdir()) == ["base.toml"]


def test_linked_config_analyze_explicit_path_matches_walk_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit link path anchors at the link's folder just like walk-up."""
    proj, shared = _linked_config_project(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    assert cli.main(["analyze", "--config", str(proj / ".minotaur.toml")]) == 0

    graph = json.loads((proj / "minotaur-graph.json").read_text(encoding="utf-8"))
    assert _file_paths(graph) == {"a.py"}
    assert sorted(path.name for path in shared.iterdir()) == ["base.toml"]


def test_equals_form_missing_config_exits_two_beside_a_valid_walk_up_config(
    tmp_path: Path,
) -> None:
    """D-05/R-02: ``--config=PATH`` names the missing path and never falls back.

    The D-05 raw-argv scanner reads ``--config=VALUE`` with its own equals
    branch; if that branch broke, an invocation with a valid walk-up config
    present would silently analyze under the walk-up config instead of failing
    on the explicitly named missing file.  Asserting exit 2, the named path on
    stderr, and no graph or stamp written discriminates the two envelopes.
    """
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "def app():\n    return 1\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "walkup.json"\ntargets = ["src"]\n')
    missing = root / "missing.toml"

    completed = _run_in(root, "analyze", f"--config={missing}")

    assert completed.returncode == 2
    assert str(missing) in completed.stderr
    assert not (root / "walkup.json").exists()
    assert list(root.glob("*.json")) == []
    assert list(root.glob("*.sha256")) == []


def test_equals_form_empty_config_value_exits_two_naming_the_option_and_writes_nothing(
    tmp_path: Path,
) -> None:
    """An empty ``--config=`` value is a config error, not a nonexistent path.

    The D-05 raw-argv scanner turns ``--config=`` into an empty raw value;
    before the empty-value guard ``Path("")`` collapsed to the working
    directory and the locate phase reported ``config file does not exist: .``
    — naming a real directory instead of the empty value.  Asserting exit 2,
    stderr naming ``--config`` and the empty value (and never ``does not
    exist``), plus no graph or stamp written, pins the corrected diagnostic.
    """
    root = _config_repo(tmp_path)

    completed = _run_in(root, "analyze", "--config=")

    assert completed.returncode == 2
    assert "--config" in completed.stderr
    assert "''" in completed.stderr
    assert "does not exist" not in completed.stderr
    assert list(root.glob("*.json")) == []
    assert list(root.glob("*.sha256")) == []


def test_empty_config_value_never_falls_back_to_a_walk_up_config(tmp_path: Path) -> None:
    """An empty ``--config=`` stays an error even beside a valid walk-up config.

    An explicit ``--config`` with an empty value must never silently walk up
    to a discoverable ``.minotaur.toml`` and analyze under it: the walk-up
    config's graph must not be created and no fallback analysis may run.  If
    the scanner ever treated the empty value as "no explicit config", this
    invocation would succeed under the walk-up config and create
    ``walkup.json`` instead of exiting 2.
    """
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "def app():\n    return 1\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "walkup.json"\ntargets = ["src"]\n')

    completed = _run_in(root, "analyze", "--config=")

    assert completed.returncode == 2
    assert "--config" in completed.stderr
    assert "''" in completed.stderr
    assert "does not exist" not in completed.stderr
    assert not (root / "walkup.json").exists()
    assert list(root.glob("*.json")) == []
    assert list(root.glob("*.sha256")) == []


def test_space_separated_empty_config_value_is_rejected_like_the_equals_form(
    tmp_path: Path,
) -> None:
    """``--config ""`` reaches the empty-value rejection via the space branch.

    The D-05 scanner consumes a following token for ``--config VALUE``; an
    empty token exercises that branch (not the ``--config=VALUE`` equals
    branch) and must land on the same exit-2 rejection naming the option and
    the empty value, with no fallback analysis under a walk-up config.
    """
    root = _config_repo(tmp_path)
    _write(root, "src/app.py", "def app():\n    return 1\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "walkup.json"\ntargets = ["src"]\n')

    completed = _run_in(root, "analyze", "--config", "")

    assert completed.returncode == 2
    assert "--config" in completed.stderr
    assert "''" in completed.stderr
    assert "does not exist" not in completed.stderr
    assert not (root / "walkup.json").exists()
    assert list(root.glob("*.json")) == []
    assert list(root.glob("*.sha256")) == []


def test_systems_diff_parser_registers_zero_or_two_revisions_and_options() -> None:
    """The systems route owns a grammar separate from explicit graph files."""
    parser = cli._parser(systems_mode=True)

    arguments = parser.parse_args(
        [
            "query",
            "diff",
            "--systems",
            "--html",
            "report.html",
            "--force",
            "--before-config",
            "before.toml",
            "--after-config",
            "after.toml",
            "--config",
            "shared.toml",
            "--system",
            "App",
            "--details",
            "--validate",
        ]
    )
    assert arguments.name == "diff"
    assert arguments.systems is True
    assert arguments.html == "report.html"
    assert arguments.force is True
    assert arguments.before_config == "before.toml"
    assert arguments.after_config == "after.toml"
    assert arguments.old is None
    assert arguments.new is None

    pinned = parser.parse_args(["query", "diff", "--systems", "HEAD", "main"])
    assert pinned.old == "HEAD"
    assert pinned.new == "main"
    assert pinned.html is None
    assert pinned.force is False


@pytest.mark.parametrize("configured", [False, True])
def test_systems_diff_help_lists_publication_options(
    configured: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _config_repo(tmp_path)
    if configured:
        _write(root, "src/app.py", "value = 1\n\ndef app():\n    return value\n")
        _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "g.json"\ntargets = ["src"]\n')
    monkeypatch.chdir(root)

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["query", "diff", "--systems", "--help"])

    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    out = " ".join(captured.out.split())
    assert "usage: minotaur query diff" in out
    assert "[BEFORE] [AFTER]" in out
    assert "revision" in out
    for excluded in ("[OLD]", "--scope", "explicit files", "graph snapshots"):
        assert excluded not in out
    assert (
        "Exit status: 0 means structures are identical, 1 means structures differ, "
        "and 2 means the command could not complete; the caller decides the consequence."
    ) in out
    for option in ("--systems", "--html", "--force", "--before-config", "--after-config"):
        assert option in out


def test_ordinary_diff_help_does_not_advertise_systems_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _config_repo(tmp_path)
    monkeypatch.chdir(root)

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["query", "diff", "--help"])

    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    out = " ".join(captured.out.split())
    assert "Compare two explicit analyzed graph snapshots." in out
    assert (
        "Exit status: 0 means structures are identical, 1 means structures differ, "
        "and 2 means the command could not complete; the caller decides the consequence."
    ) in out
    for option in ("--systems", "--html", "--before-config", "--after-config"):
        assert option not in out


def test_unreferenced_help_describes_inbound_use(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["query", "unreferenced", "--help"])

    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "Find symbols without inbound use." in out
    assert "inbound calls or references" not in out


def test_systems_diff_output_preflight_failure_reports_without_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    blocker = root / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    assert cli.main(["query", "diff", "--systems", "--html", str(blocker / "report.html")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "parent directory does not exist" in captured.err
    assert not (blocker / "report.html").exists()


@pytest.mark.parametrize("whole_root", [False, True])
def test_explicit_output_refuses_other_project_and_force_replaces(
    tmp_path: Path, capsys, whole_root: bool
) -> None:
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    source_a = _write(root_a, "a.py", "a = 1\n")
    source_b = _write(root_b, "b.py", "b = 2\n")
    output = tmp_path / "important.json"
    target_a = root_a if whole_root else source_a
    target_b = root_b if whole_root else source_b
    assert cli.main(["analyze", "--root", str(root_a), "--output", str(output), str(target_a)]) == 0
    before = hashlib.sha256(output.read_bytes()).hexdigest()
    if whole_root:
        assert json.loads(output.read_text())["extensions"]["minotaur"]["selection"] == ["."]
    args = ["analyze", "--root", str(root_b), "--output", str(output), str(target_b)]
    capsys.readouterr()
    assert cli.main(args) == 2
    refusal = capsys.readouterr().err
    assert "different selection or tree" in refusal
    assert "pass --force to replace it" in refusal
    assert hashlib.sha256(output.read_bytes()).hexdigest() == before
    assert cli.main([*args, "--force"]) == 0
    assert _paths(output) == {"b.py"}


def test_explicit_output_without_recorded_selection_requires_force(tmp_path: Path, capsys) -> None:
    root = tmp_path / "src"
    _write(root, "a.py", "a = 1\n")
    output = tmp_path / "graph.json"
    args = ["analyze", "--root", str(root), "--output", str(output), str(root)]
    assert cli.main(args) == 0
    graph = json.loads(output.read_text())
    del graph["extensions"]["minotaur"]["selection"]
    output.write_text(json.dumps(graph), encoding="utf-8")
    assert load_graph_file(output).document.extensions["minotaur"] == {}
    before = output.read_bytes()
    assert cli.main(args) == 2
    assert "pass --force to replace it" in capsys.readouterr().err
    assert output.read_bytes() == before
    assert cli.main([*args, "--force"]) == 0
    assert json.loads(output.read_text())["extensions"]["minotaur"]["selection"] == ["."]


def test_explicit_config_graph_refuses_but_derived_output_reconciles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    root = _config_repo(tmp_path)
    _write(root, "a.py", "a = 1\n")
    _write(root, "b.py", "b = 2\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "graph.json"\ntargets = ["a.py"]\n')
    monkeypatch.chdir(root)
    assert cli.main(["analyze"]) == 0
    output = root / "graph.json"
    before = output.read_bytes()
    assert cli.main(["analyze", "--output", "graph.json", "b.py"]) == 2
    assert "pass --force to replace it" in capsys.readouterr().err
    assert output.read_bytes() == before
    assert cli.main(["analyze", "b.py"]) == 0
    assert _paths(output) == {"b.py"}
    assert json.loads(output.read_text())["extensions"]["minotaur"]["selection"] == ["b.py"]


def test_scope_changed_file_list_reconciles_derived_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _scope_project(tmp_path)
    monkeypatch.chdir(root)
    assert cli.main(["analyze", "--scope", "auth"]) == 0
    definition = root / "docs/systems/auth/system.toml"
    definition.write_text(definition.read_text().replace("src/auth/api.py", "src/other.py"))
    assert cli.main(["analyze", "--scope", "auth"]) == 0
    output = definition.parent / "graph.json"
    assert _paths(output) == {"src/other.py"}
    assert json.loads(output.read_text())["extensions"]["minotaur"]["selection"] == ["src/other.py"]


def test_explicit_output_same_selection_partial_drift_refreshes(tmp_path: Path, capsys) -> None:
    root = tmp_path / "src"
    removed = _write(root, "a.py", "a = 1\n")
    retained = _write(root, "b.py", "b = 2\n")
    output = tmp_path / "graph.json"
    args = ["analyze", "--root", str(root), "--output", str(output), str(root)]
    assert cli.main(args) == 0
    before = output.read_bytes()
    removed.unlink()
    retained.write_text("b = 3\n")
    assert cli.main(args) == 0
    assert "skipping analysis" not in capsys.readouterr().err
    assert output.read_bytes() != before
    assert _paths(output) == {"b.py"}
    assert cli.main(args) == 0
    assert "skipping analysis" in capsys.readouterr().err


@pytest.mark.parametrize("configured_recovery", [False, True])
def test_full_deletion_refuses_query_and_explicit_analyze_then_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, configured_recovery: bool
) -> None:
    root = _config_repo(tmp_path)
    first = _write(root, "a.py", "def foo(): return 1\n")
    second = _write(root, "b.py", "b = 2\n")
    _write_config(root, _MINOTAUR_CONFIG + 'root = "."\ngraph = "graph.json"\ntargets = ["."]\n')
    monkeypatch.chdir(root)
    args = ["analyze", "--output", "graph.json"]
    assert cli.main(args) == 0
    output = root / "graph.json"
    before = output.read_bytes()
    sidecar = stamp_path(output).read_bytes()
    first.unlink()
    second.unlink()
    capsys.readouterr()
    assert cli.main(["query", "definitions", "foo"]) == 2
    assert "2 recorded files" in capsys.readouterr().err
    assert output.read_bytes() == before
    assert stamp_path(output).read_bytes() == sidecar
    assert cli.main(args) == 2
    assert "pass --force to replace it" in capsys.readouterr().err
    assert output.read_bytes() == before
    assert stamp_path(output).read_bytes() == sidecar
    recovery_args = ["analyze"] if configured_recovery else [*args, "--force"]
    assert cli.main(recovery_args) == 0
    assert _paths(output) == set()
    assert output.read_bytes() != before
    assert cli.main(["query", "definitions", "foo"]) == 0
    assert capsys.readouterr().out == "no definitions\n"


def test_analyze_ignores_foreign_git_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _config_repo(tmp_path, "project")
    foreign = _config_repo(tmp_path, "foreign")
    for repo in (root, foreign):
        _write(repo, "app.py", f'value = "{repo.name}"\n')
        _write_config(repo, _MINOTAUR_CONFIG + 'targets = ["app.py"]\ngraph = "graph.json"\n')
        assert _git(repo, "add", ".").returncode == 0
        assert _git(repo, "commit", "-qm", repo.name).returncode == 0
    expected = _git(root, "rev-parse", "HEAD").stdout.strip()
    other = _git(foreign, "rev-parse", "HEAD").stdout.strip()
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    result = _run_in(root, "analyze", "--force")
    assert result.returncode == 0, result.stderr
    provenance = json.loads((root / "graph.json").read_text())["source_control"]
    assert provenance["commit"] == expected
    assert provenance["commit"] != other


@pytest.mark.parametrize("mode", ["configured", "paths", "config", "outside"])
def test_analyze_dubious_ownership_discovery_and_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    root = _config_repo(tmp_path)
    _write(root, "app.py", "def app():\n    pass\n")
    cfg = _write_config(root, _MINOTAUR_CONFIG + 'targets = ["app.py"]\ngraph = "graph.json"\n')
    output = root / "graph.json"
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    args = ["analyze"]
    cwd = root
    if mode == "paths":
        args += ["--root", ".", "--output", str(output), "app.py"]
    elif mode == "config":
        args += ["--config", str(cfg)]
    elif mode == "outside":
        cwd = tmp_path
        args += ["--root", str(root), "--output", str(output), str(root / "app.py")]
    result = _run_in(cwd, *args)
    assert "dubious ownership" in result.stderr
    if mode in {"configured", "paths"}:
        assert result.returncode == 2
        assert not output.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert "source_control omitted" in result.stderr
        assert "source_control" not in json.loads(output.read_text())


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux byte filenames")
def test_analyze_non_utf8_directory_keeps_commit_and_config_boundary(tmp_path: Path) -> None:
    _write_config(tmp_path, _MINOTAUR_CONFIG + 'targets = ["missing.py"]\n')
    root = _config_repo(tmp_path, os.fsdecode(b"t8-\xe9"))
    _write(root, "app.py", "value = 1\n")
    assert _git(root, "add", "app.py").returncode == 0
    assert _git(root, "commit", "-qm", "initial").returncode == 0
    expected = _git(root, "rev-parse", "HEAD").stdout.strip()

    result = _run_in(root, "analyze", "--root", ".", "--output", "graph.json", "app.py")

    assert result.returncode == 0, result.stderr
    graph = json.loads((root / "graph.json").read_text(encoding="utf-8"))
    assert graph["source_control"]["commit"] == expected
    assert _paths(root / "graph.json") == {"app.py"}


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux byte ref names")
@pytest.mark.parametrize("committed", [False, True])
def test_analyze_omits_non_utf8_branch(tmp_path: Path, committed: bool) -> None:
    root = _config_repo(tmp_path)
    _write(root, "app.py", "value = 1\n")
    expected = None
    if committed:
        assert _git(root, "add", "app.py").returncode == 0
        assert _git(root, "commit", "-qm", "initial").returncode == 0
        expected = _git(root, "rev-parse", "HEAD").stdout.strip()
    branch = os.fsdecode(b"feat-\xe9")
    if committed:
        assert _git(root, "branch", branch).returncode == 0
    assert _git(root, "symbolic-ref", "HEAD", f"refs/heads/{branch}").returncode == 0
    observed = subprocess.run(
        ["git", "branch", "--show-current"], cwd=root, capture_output=True, check=True
    )
    assert observed.stdout.strip() == b"feat-\xe9"

    result = _run_in(root, "analyze", "--root", ".", "--output", "graph.json", "app.py")

    assert result.returncode == 0, result.stderr
    graph = json.loads((root / "graph.json").read_text(encoding="utf-8"))
    if committed:
        assert graph["source_control"] == {"system": "git", "commit": expected}
    else:
        assert "source_control" not in graph


def test_analyze_in_orphaned_linked_worktree_stops_before_writing(tmp_path: Path) -> None:
    parent_graph = tmp_path / "parent-graph.json"
    _write_config(
        tmp_path, _MINOTAUR_CONFIG + 'targets = ["linked/app.py"]\ngraph = "parent-graph.json"\n'
    )
    main = _config_repo(tmp_path, "main")
    _write(main, "app.py", "value = 1\n")
    assert _git(main, "add", "app.py").returncode == 0
    assert _git(main, "commit", "-qm", "initial").returncode == 0
    linked = tmp_path / "linked"
    assert _git(main, "worktree", "add", "-q", str(linked)).returncode == 0
    main.rename(tmp_path / "moved")
    output = linked / "graph.json"

    result = _run_in(linked, "analyze", "--root", ".", "--output", str(output), "app.py")

    assert result.returncode == 2, result.stderr
    assert "minotaur: error:" in result.stderr
    assert "not a git repository (or any" not in result.stderr
    assert not output.exists()
    assert not stamp_path(output).exists()
    assert not parent_graph.exists()
    assert not stamp_path(parent_graph).exists()


def _run_with_closed_stdout(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    reader, writer = os.pipe()
    os.close(reader)
    try:
        return subprocess.run(
            [sys.executable, "-m", "minotaur", *argv],
            cwd=cwd,
            stdout=writer,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    finally:
        os.close(writer)


def test_closed_stdout_pipe_keeps_buffered_diff_status_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    source = _write(tmp_path, "app.py", "def example():\n    return 1\n")
    graph = tmp_path / "graph.json"
    assert cli.main(["analyze", "--root", str(tmp_path), "--output", str(graph), str(source)]) == 0

    result = _run_with_closed_stdout(tmp_path, "query", "diff", str(graph), str(graph))

    assert result.returncode == 0
    assert result.stderr == ""


def test_closed_stdout_pipe_keeps_large_output_status_quietly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    graphs = []
    for name, count in (("big", 400), ("small", 1)):
        root = tmp_path / name
        source = _write(
            root,
            "app.py",
            "".join(
                f"def unreferenced_function_{index:03d}():\n    return {index}\n\n"
                for index in range(count)
            ),
        )
        graph = tmp_path / f"{name}.json"
        assert cli.main(["analyze", "--root", str(root), "--output", str(graph), str(source)]) == 0
        graphs.append(graph)

    for arguments, status in (
        (["query", "diff", str(graphs[0]), str(graphs[1])], 1),
        (["query", "unreferenced", "--graph", str(graphs[0]), "--root", str(tmp_path / "big")], 0),
    ):
        captured = _run_in(tmp_path, *arguments)
        assert captured.returncode == status
        assert len(captured.stdout.encode("utf-8")) > 8192
        result = _run_with_closed_stdout(tmp_path, *arguments)
        assert result.returncode == status
        assert result.stderr == ""


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="requires the /dev/full device")
def test_full_stdout_device_reports_one_error_and_keeps_failure_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    source = _write(tmp_path, "app.py", "def example():\n    return 1\n")
    graph = tmp_path / "graph.json"
    assert cli.main(["analyze", "--root", str(tmp_path), "--output", str(graph), str(source)]) == 0

    with open("/dev/full", "w") as full:
        result = subprocess.run(
            [sys.executable, "-m", "minotaur", "query", "diff", str(graph), str(graph)],
            cwd=tmp_path,
            stdout=full,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    assert result.returncode == 2, result.stderr
    lines = [line for line in result.stderr.splitlines() if line]
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith("minotaur: error:")
    assert "Exception ignored" not in result.stderr


def test_command_stdout_writes_use_the_shared_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    module = ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))
    for statement in module.body:
        if isinstance(statement, ast.FunctionDef) and statement.name == "_write_stdout":
            continue
        for node in ast.walk(statement):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "print"
            ):
                assert any(
                    keyword.arg == "file"
                    and isinstance(keyword.value, ast.Attribute)
                    and isinstance(keyword.value.value, ast.Name)
                    and keyword.value.value.id == "sys"
                    and keyword.value.attr == "stderr"
                    for keyword in node.keywords
                ), f"stdout print bypasses shared writer at line {node.lineno}"
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                assert (node.value.id, node.attr) != ("sys", "stdout"), (
                    f"stdout access bypasses shared writer at line {node.lineno}"
                )


def test_stdout_writer_propagates_non_pipe_errors_and_tolerates_missing_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    source = _write(tmp_path, "app.py", "def example():\n    return 1\n")
    graph = tmp_path / "graph.json"
    assert cli.main(["analyze", "--root", str(tmp_path), "--output", str(graph), str(source)]) == 0
    capsys.readouterr()

    class FullStream:
        def write(self, text: str) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", FullStream())
        assert cli.main(["query", "diff", str(graph), str(graph)]) == 2
    assert "minotaur: error:" in capsys.readouterr().err

    class DescriptorlessStream:
        def write(self, text: str) -> int:
            raise BrokenPipeError

        def fileno(self) -> int:
            raise io.UnsupportedOperation("no descriptor")

    redirects = []

    def record_redirect(source: int, destination: int) -> None:
        redirects.append((source, destination))

    with monkeypatch.context() as patch:
        patch.setattr(cli.os, "dup2", record_redirect)
        patch.setattr(sys, "stdout", DescriptorlessStream())
        assert cli._write_stdout("x") is None
        patch.setattr(sys, "stdout", None)
        assert cli._write_stdout("x") is None
    assert redirects == []


@pytest.mark.parametrize("redirect_fails", [False, True])
def test_stdout_writer_closes_redirect_descriptor_even_when_duplication_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, redirect_fails: bool
) -> None:
    monkeypatch.chdir(tmp_path)

    class BufferedBrokenStream(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError

        def fileno(self) -> int:
            return 12345

    stream = BufferedBrokenStream()
    redirects = []
    failure = OSError(errno.EBADF, "redirect failed")

    def duplicate(source: int, destination: int) -> None:
        assert destination == stream.fileno()
        assert os.write(source, b"discarded") == len(b"discarded")
        redirects.append(source)
        if redirect_fails:
            raise failure

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", stream)
        patch.setattr(cli.os, "dup2", duplicate)
        if redirect_fails:
            with pytest.raises(OSError) as caught:
                cli._write_stdout("buffered output")
            assert caught.value is failure
        else:
            cli._write_stdout("buffered output")
    assert stream.getvalue() == "buffered output"
    assert len(redirects) == 1
    with pytest.raises(OSError) as closed:
        os.fstat(redirects[0])
    assert closed.value.errno == errno.EBADF


# ---------------------------------------------------------------------------
# CLI exit codes and stderr for unloadable graph files
# ---------------------------------------------------------------------------

_SMALL_WORKFLOW = Path(__file__).parents[1] / "examples/synthetic-graphs/small-workflow.json"


def _mutated_graph(mutate: object) -> dict[str, object]:
    document = json.loads(_SMALL_WORKFLOW.read_text(encoding="utf-8"))
    mutate(document)  # type: ignore[operator]
    return document


def _write_graph(graph_path: Path, document: dict[str, object]) -> bytes:
    data = json.dumps(document).encode()
    graph_path.write_bytes(data)
    return data


def test_visualize_reports_a_bounded_schema_error_for_a_missing_field(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unstamped malformed graph gives exit 2 and small stderr."""
    document = json.loads(_SMALL_WORKFLOW.read_text(encoding="utf-8"))
    base_nodes = document["nodes"]
    assert isinstance(base_nodes, list) and base_nodes
    document["nodes"] = [base_nodes[index % len(base_nodes)] for index in range(2000)]
    document.pop("coordinate_encoding")
    graph_path = tmp_path / "graph.json"
    _write_graph(graph_path, document)
    assert not stamp_path(graph_path).exists()

    status = cli.main(
        ["visualize", "--input", str(graph_path), "--output", str(tmp_path / "out.html")]
    )

    captured = capsys.readouterr()
    assert status == 2
    # A full schema-and-instance dump for this input would exceed 1 KiB; the
    # bounded message keeps stderr inside the budget.
    assert len(captured.err.encode("utf-8")) < 1024
    assert "coordinate_encoding" in captured.err
    assert "$:" in captured.err


def test_visualize_rejects_a_stamped_non_object_node(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The trusted path exits 2 naming the array and index."""
    graph_path = tmp_path / "graph.json"
    data = _write_graph(graph_path, _mutated_graph(_set_nodes_item_int))
    stamp_path(graph_path).write_text(f"{hashlib.sha256(data).hexdigest()}\n", encoding="utf-8")

    status = cli.main(
        ["visualize", "--input", str(graph_path), "--output", str(tmp_path / "out.html")]
    )

    captured = capsys.readouterr()
    assert status == 2
    assert "'nodes' item 0 must be an object, got int" in captured.err


def test_visualize_validate_rejects_a_stamped_non_object_node_by_json_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--validate`` reports the schema's JSON path, not the model text."""
    graph_path = tmp_path / "graph.json"
    data = _write_graph(graph_path, _mutated_graph(_set_nodes_item_int))
    stamp_path(graph_path).write_text(f"{hashlib.sha256(data).hexdigest()}\n", encoding="utf-8")

    status = cli.main(
        [
            "visualize",
            "--input",
            str(graph_path),
            "--output",
            str(tmp_path / "out.html"),
            "--validate",
        ]
    )

    captured = capsys.readouterr()
    assert status == 2
    assert "$.nodes[0]" in captured.err
    assert "'nodes' item 0" not in captured.err


def test_analyze_refuses_an_existing_output_that_is_an_unloadable_stamped_graph(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unloadable existing output is not a clean-skip; it is refused."""
    root = tmp_path / "source"
    _write(root, "app.py", "x = 1\n")
    output = tmp_path / "graph.json"
    data = _write_graph(output, _mutated_graph(_set_nodes_item_int))
    stamp_path(output).write_text(f"{hashlib.sha256(data).hexdigest()}\n", encoding="utf-8")

    status = cli.main(["analyze", "--root", str(root), "--output", str(output), str(root)])

    captured = capsys.readouterr()
    assert status == 2
    assert "output already exists (pass --force to replace it)" in captured.err


def _set_nodes_item_int(document: dict[str, object]) -> None:
    document["nodes"] = [1]


_INJECTED_FAULT = "injected fault"
_UNATTRIBUTED = (
    "minotaur: error: analysis failed in a way no single selected file explains: "
    "RuntimeError: cross-file fault"
)


def _interpreter_error_line(path: str, message: str = f"RuntimeError: {_INJECTED_FAULT}") -> str:
    return f"{path}: interpreter-error: {message} [severity=error]"


def _isolation_root(tmp_path: Path) -> Path:
    """Three modules whose only cross-file facts link ``a.py`` and ``c.py``."""
    root = tmp_path / "source"
    _write(root, "a.py", "def f_a():\n    return 1\n")
    _write(root, "b.py", "def f_b():\n    return 2\n")
    _write(root, "c.py", "from a import f_a\n\n\ndef f_c():\n    return f_a()\n")
    return root


def _analyze_in_process(root: Path, output: Path, *targets: Path, force: bool = False) -> int:
    return cli.main(
        [
            "analyze",
            "--root",
            str(root),
            "--output",
            str(output),
            *(str(target) for target in targets),
            *(["--force"] if force else []),
        ]
    )


def _diagnostic_lines(stderr: str) -> list[str]:
    """Source diagnostic lines, excluding the CLI's own ``minotaur:`` messages."""
    return [line for line in stderr.splitlines() if not line.startswith("minotaur: ")]


def _command_errors(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("minotaur: error:")]


def _file_node_paths(output: Path) -> list[str]:
    graph = json.loads(output.read_text(encoding="utf-8"))
    return sorted(node["path"] for node in graph["nodes"] if node["node_class"] == "file")


def _calls_between(output: Path, caller: str, callee: str) -> int:
    graph = json.loads(output.read_text(encoding="utf-8"))
    ids = {node["label"]: node["id"] for node in graph["nodes"]}
    return sum(
        1
        for relationship in graph["relationships"]
        if relationship["kind"] == "calls"
        and relationship["source"] == ids.get(caller)
        and relationship["target"] == ids.get(callee)
    )


def test_interpreter_failure_isolates_the_file_and_keeps_joint_facts_of_siblings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
) -> None:
    root = _isolation_root(tmp_path)
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    interpreter_fault.install("python", "b.py", RuntimeError(_INJECTED_FAULT))

    assert _analyze_in_process(root, output, root) == 1

    stderr = capsys.readouterr().err
    assert _diagnostic_lines(stderr) == [_interpreter_error_line("b.py")]
    assert "Traceback" not in stderr
    graph = json.loads(output.read_text(encoding="utf-8"))
    assert _file_node_paths(output) == ["a.py", "c.py"]
    assert {node["label"] for node in graph["nodes"]} == {
        "a.py",
        "a",
        "a.f_a",
        "c.py",
        "c",
        "c.f_c",
    }
    assert not any(node.get("path") == "b.py" for node in graph["nodes"])
    # Only a joint analysis of a.py and c.py resolves the import and the call.
    assert _calls_between(output, "c.f_c", "a.f_a") == 1
    python_facts = graph["extensions"]["minotaur-python"]
    assert python_facts["imports_resolved"] == 1
    assert python_facts["imports_unresolved"] == 0


def test_every_failing_file_is_reported_in_path_order_and_an_empty_survivor_set_is_analyzed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
) -> None:
    root = _isolation_root(tmp_path)
    _write(root, "d.py", "def f_d():\n    return 4\n")
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    interpreter_fault.install("python", "b.py", RuntimeError(_INJECTED_FAULT))
    interpreter_fault.install("python", "d.py", RuntimeError())

    assert _analyze_in_process(root, output, root) == 1

    stderr = capsys.readouterr().err
    assert _diagnostic_lines(stderr) == [
        _interpreter_error_line("b.py"),
        _interpreter_error_line("d.py", "RuntimeError"),
    ]
    assert _file_node_paths(output) == ["a.py", "c.py"]
    assert _calls_between(output, "c.f_c", "a.f_a") == 1

    alone = tmp_path / "alone.json"
    assert _analyze_in_process(root, alone, root / "b.py") == 1

    stderr = capsys.readouterr().err
    assert _diagnostic_lines(stderr) == [_interpreter_error_line("b.py")]
    assert _file_node_paths(alone) == []


def test_isolated_failures_follow_the_interpreters_own_diagnostics_in_posix_path_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
) -> None:
    root = tmp_path / "source"
    _write(root, "a.py", "def f_a():\n    return 1\n")
    _write(root, "pkg-a.py", "def f_dash():\n    return 2\n")
    _write(root, "pkg/z.py", "def f_z():\n    return 3\n")
    _write(root, "y.py", "def broken(:\n")
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    interpreter_fault.install("python", "pkg/z.py", RuntimeError("fault in z"))
    interpreter_fault.install("python", "pkg-a.py", RuntimeError("fault in dash"))

    assert _analyze_in_process(root, output, root) == 1

    lines = _diagnostic_lines(capsys.readouterr().err)
    # The parse error comes from the final joint analysis and keeps its place
    # ahead of the isolated files, which follow in root-relative POSIX order:
    # "pkg-a.py" sorts before "pkg/z.py" because "-" sorts before "/".
    assert len(lines) == 3
    assert lines[0].startswith("y.py:")
    assert ": parse-error: " in lines[0]
    assert lines[1:] == [
        _interpreter_error_line("pkg-a.py", "RuntimeError: fault in dash"),
        _interpreter_error_line("pkg/z.py", "RuntimeError: fault in z"),
    ]
    graph = json.loads(output.read_text(encoding="utf-8"))
    assert graph["extensions"]["minotaur"]["errors"] == 3
    assert _file_node_paths(output) == ["a.py"]


@pytest.mark.parametrize(
    ("language", "extension", "sources"),
    [
        (
            "javascript",
            "js",
            (
                "export function fa() {\n  return 1;\n}\n",
                "export function fb() {\n  return 2;\n}\n",
                "export function fc() {\n  return 3;\n}\n",
            ),
        ),
        (
            "sql",
            "sql",
            (
                "CREATE TABLE A (id int)\n",
                "CREATE TABLE B (id int)\n",
                "CREATE TABLE C (id int)\n",
            ),
        ),
    ],
)
def test_interpreter_failure_isolation_is_shared_by_every_interpreter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
    language: str,
    extension: str,
    sources: tuple[str, str, str],
) -> None:
    root = tmp_path / "source"
    for stem, source in zip(("a", "b", "c"), sources, strict=True):
        _write(root, f"{stem}.{extension}", source)
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    interpreter_fault.install(language, f"b.{extension}", RuntimeError(_INJECTED_FAULT))

    assert _analyze_in_process(root, output, root) == 1

    stderr = capsys.readouterr().err
    assert _diagnostic_lines(stderr) == [_interpreter_error_line(f"b.{extension}")]
    assert "Traceback" not in stderr
    assert _file_node_paths(output) == [f"a.{extension}", f"c.{extension}"]


def test_failure_no_single_file_explains_is_a_command_error_that_keeps_the_graph(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
) -> None:
    root = _isolation_root(tmp_path)
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    assert _analyze_in_process(root, output, root) == 0
    capsys.readouterr()
    graph_before = output.read_bytes()
    sidecar_before = stamp_path(output).read_bytes()
    # b.py fails only when a.py shares the attempt, so every file analyzes alone.
    interpreter_fault.install("python", "b.py", RuntimeError("cross-file fault"), alongside="a.py")

    assert _analyze_in_process(root, output, root, force=True) == 2

    stderr = capsys.readouterr().err
    assert _command_errors(stderr) == [_UNATTRIBUTED]
    assert "Traceback" not in stderr
    assert "interpreter-error" not in stderr
    assert output.read_bytes() == graph_before
    assert stamp_path(output).read_bytes() == sidecar_before


def test_failing_final_attempt_is_a_command_error_instead_of_more_blame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
) -> None:
    root = _isolation_root(tmp_path)
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    assert _analyze_in_process(root, output, root) == 0
    capsys.readouterr()
    graph_before = output.read_bytes()
    sidecar_before = stamp_path(output).read_bytes()
    interpreter_fault.install("python", "c.py", RuntimeError(_INJECTED_FAULT))
    interpreter_fault.install("python", "b.py", RuntimeError("cross-file fault"), alongside="a.py")

    assert _analyze_in_process(root, output, root, force=True) == 2

    stderr = capsys.readouterr().err
    assert _command_errors(stderr) == [_UNATTRIBUTED]
    assert "Traceback" not in stderr
    assert "interpreter-error" not in stderr
    assert output.read_bytes() == graph_before
    assert stamp_path(output).read_bytes() == sidecar_before


def test_isolated_failure_is_counted_in_the_graph_and_reanalyzed_on_the_next_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interpreter_fault: InterpreterFault,
) -> None:
    root = _isolation_root(tmp_path)
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    interpreter_fault.install("python", "b.py", RuntimeError(_INJECTED_FAULT))

    assert _analyze_in_process(root, output, root) == 1
    assert _diagnostic_lines(capsys.readouterr().err) == [_interpreter_error_line("b.py")]
    facts = json.loads(output.read_text(encoding="utf-8"))["extensions"]["minotaur"]
    assert facts["errors"] == 1

    assert _analyze_in_process(root, output, root) == 1
    stderr = capsys.readouterr().err
    assert "graph is up to date" not in stderr
    assert _diagnostic_lines(stderr) == [_interpreter_error_line("b.py")]


def test_long_python_method_chain_analyzes_at_the_default_recursion_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    steps = 1_000
    root = tmp_path / "root"
    _write(root, "mod.py", "x = a" + ".b()" * steps + "\n")
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)

    assert _analyze_in_process(root, output, root) == 0

    assert "interpreter-error" not in capsys.readouterr().err
    graph = json.loads(output.read_text(encoding="utf-8"))
    labels = [
        node["label"] for node in graph["nodes"] if node["node_class"] == "unresolved-reference"
    ]
    assert len(labels) == steps
    assert set(labels) == {"a" + ".b()" * (steps - 1 - k) + ".b" for k in range(steps)}


def test_interpreter_interrupt_is_not_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interpreter_fault: InterpreterFault,
) -> None:
    root = _isolation_root(tmp_path)
    output = tmp_path / "graph.json"
    monkeypatch.chdir(tmp_path)
    interpreter_fault.install("python", "b.py", KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        _analyze_in_process(root, output, root)

    assert not output.exists()
    assert not stamp_path(output).exists()


_SHADOW_MODULES = (
    "json.py",
    "random.py",
    "orjson.py",
    "sqlglot.py",
    "fnmatch.py",
    "email/__init__.py",
)


def _module_entry_env() -> dict[str, str]:
    """Child environment for module-entry probes: no ``PYTHONSAFEPATH``."""
    env = dict(os.environ)
    env.pop("PYTHONSAFEPATH", None)
    return env


def _shadow_project(root: Path) -> Path:
    """A project whose top-level modules shadow imports Minotaur makes."""
    _write(root, "app.py", "def greet():\n    return 'hi'\n")
    for relative in _SHADOW_MODULES:
        marker = "marker-" + relative.replace("/", "-").removesuffix(".py")
        _write(
            root,
            relative,
            f"open({marker!r}, 'w').close()\nraise SystemExit('hijacked {relative}')\n",
        )
    return root


def _markers(root: Path) -> list[str]:
    return sorted(path.name for path in root.glob("marker-*"))


def _assert_shadow_free_analysis(root: Path, completed: subprocess.CompletedProcess[str]) -> None:
    assert completed.returncode == 0, completed.stderr
    assert _markers(root) == []
    graph = load_graph_file(root / "out.json").document
    assert any(node.label == "app.greet" and node.symbol_kind == "function" for node in graph.nodes)


_ANALYZE_ARGV = ("analyze", "--root", ".", "--output", "out.json", "app.py")


def test_module_entry_ignores_project_shadow_modules(tmp_path: Path) -> None:
    root = _shadow_project(tmp_path / "project")

    completed = subprocess.run(
        [sys.executable, "-m", "minotaur", *_ANALYZE_ARGV],
        cwd=root,
        env=_module_entry_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    _assert_shadow_free_analysis(root, completed)


def test_shadow_fixture_hijacks_when_working_directory_is_importable(tmp_path: Path) -> None:
    root = _shadow_project(tmp_path / "project")

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from minotaur.cli import main; raise SystemExit(main())",
            *_ANALYZE_ARGV,
        ],
        cwd=root,
        env=_module_entry_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode != 0
    assert _markers(root) != []


def test_module_entry_strips_symlinked_pythonpath_entry(tmp_path: Path) -> None:
    root = _shadow_project(tmp_path / "project")
    link = tmp_path / "project-link"
    link.symlink_to(root, target_is_directory=True)
    env = _module_entry_env()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(link), env.get("PYTHONPATH")]))

    completed = subprocess.run(
        [sys.executable, "-m", "minotaur", *_ANALYZE_ARGV],
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    _assert_shadow_free_analysis(root, completed)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux deleted working directory")
def test_module_entry_survives_deleted_working_directory(tmp_path: Path) -> None:
    doomed = tmp_path / "doomed"
    doomed.mkdir()

    completed = subprocess.run(
        [
            "sh",
            "-c",
            'cd "$1" && rmdir "$1" && exec "$2" -m minotaur --help',
            "sh",
            str(doomed),
            sys.executable,
        ],
        cwd=tmp_path,
        env=_module_entry_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "usage:" in completed.stdout


def test_module_entry_runs_from_repository_src_directory() -> None:
    src = Path(cli.__file__).resolve().parent.parent

    completed = subprocess.run(
        [sys.executable, "-m", "minotaur", "--help"],
        cwd=src,
        env=_module_entry_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "usage:" in completed.stdout


def test_importing_module_entry_leaves_sys_path_and_cli_unloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved = str(tmp_path.resolve())
    monkeypatch.setattr(sys, "path", ["", resolved, *sys.path])
    monkeypatch.chdir(tmp_path)
    monkeypatch.delitem(sys.modules, "minotaur.__main__", raising=False)
    before = list(sys.path)

    import minotaur.__main__  # noqa: F401

    assert sys.path == before
    sys.modules.pop("minotaur.__main__", None)

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, minotaur.__main__; print('minotaur.cli' in sys.modules)",
        ],
        cwd=tmp_path,
        env=_module_entry_env(),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"


_PATH_OUTPUT_SOURCES = {
    ".py": "value = 1\n",
    ".js": "function ok() {}\n",
    ".sql": "CREATE TABLE t (id int);\n",
}


def _write_raw(root: Path, name: str, extension: str) -> None:
    (root / f"{name}{extension}").write_bytes(_PATH_OUTPUT_SOURCES[extension].encode("utf-8"))


@pytest.mark.skipif(os.name != "posix", reason="raw-byte names are a POSIX filename feature")
@pytest.mark.parametrize("extension", [".py", ".js", ".sql"])
def test_analyze_reports_non_utf8_name_as_one_source_read_error(
    tmp_path: Path, extension: str
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _write_raw(root, "ok", extension)
    try:
        _write_raw(root, "bad\udcff", extension)
    except OSError:
        pytest.skip("filesystem refuses non-UTF-8 file names")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root)

    assert completed.returncode == 1
    assert load_graph_file(output) is not None
    assert _paths(output) == {f"ok{extension}"}
    lines = completed.stderr.splitlines()
    assert completed.stderr.count("source-read-error") == 1
    (read_error,) = [line for line in lines if "source-read-error" in line]
    assert read_error.startswith(f"bad\\udcff{extension}: source-read-error:")
    assert not any("interpreter-error" in line for line in lines)


@pytest.mark.skipif(os.name != "posix", reason="backslash is a valid POSIX filename character")
@pytest.mark.parametrize("extension", [".py", ".js", ".sql"])
def test_analyze_reports_backslash_name_as_one_source_read_error(
    tmp_path: Path, extension: str
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _write_raw(root, "ok", extension)
    _write_raw(root, "we\\ird", extension)
    output = tmp_path / "graph.json"

    completed = _run(root, output, root)

    assert completed.returncode == 1
    assert load_graph_file(output) is not None
    assert _paths(output) == {f"ok{extension}"}
    assert completed.stderr.count("source-read-error") == 1
    assert "interpreter-error" not in completed.stderr


@pytest.mark.skipif(os.name != "posix", reason="raw-byte names are a POSIX filename feature")
def test_analyze_rejects_explicit_non_utf8_target_naming_it(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    try:
        _write_raw(root, "bad\udcff", ".py")
    except OSError:
        pytest.skip("filesystem refuses non-UTF-8 file names")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root / "bad\udcff.py")

    assert completed.returncode == 2
    assert not output.exists()
    assert completed.stderr.startswith("minotaur: error:")
    assert "bad\\udcff.py" in completed.stderr


@pytest.mark.skipif(os.name != "posix", reason="backslash is a valid POSIX filename character")
def test_analyze_rejects_explicit_backslash_target(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _write_raw(root, "we\\ird", ".py")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root / "we\\ird.py")

    assert completed.returncode == 2
    assert not output.exists()
    assert completed.stderr.startswith("minotaur: error:")
    assert "we\\ird.py" in completed.stderr


@pytest.mark.skipif(os.name != "posix", reason="control characters in names are POSIX only")
def test_analyze_accepts_control_character_file_names(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _write_raw(root, "nl\nname", ".py")
    _write_raw(root, "ctl\x1b[31mred", ".py")
    output = tmp_path / "graph.json"

    completed = _run(root, output, root)

    assert completed.returncode == 0
    assert _paths(output) == {"nl\nname.py", "ctl\x1b[31mred.py"}


def test_analyze_warns_about_a_file_without_a_module_name_and_exits_zero(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    _write(root, "ok.py", "pass\n")
    _write(root, "a.b.py", "pass\n")
    output = tmp_path / "graph.json"

    result = _run(root, output, root)

    assert result.returncode == 0, result.stderr
    assert _paths(output) == {"ok.py", "a.b.py"}
    assert "a.b.py: module-name-unavailable:" in result.stderr
    assert "[severity=warning]" in result.stderr
