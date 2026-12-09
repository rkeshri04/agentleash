from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentleash.config import RULES, Config, ConfigError, load_config, parse_allow
from agentleash.diff_parser import get_diff
from agentleash.git import GitError
from agentleash.manifests import declared_dependencies
from agentleash.rules import Violation, run_rules
from agentleash.snapshot import open_snapshot


def check(repo, mode="staged", base=None, config=Config(), allowed=frozenset()):
    files = get_diff(mode, base=base, cwd=repo.path)
    return run_rules(files, open_snapshot(mode, cwd=repo.path), config, allowed)


def violations(repo, rule, **options) -> list[Violation]:
    return [v for v in check(repo, **options).violations if v.rule == rule]


def lines(*items: str) -> str:
    return "".join(f"{item}\n" for item in items)


def package_json(**sections) -> str:
    return json.dumps({"name": "app", **sections}, indent=2) + "\n"


# budget


@pytest.mark.parametrize(("count", "fails"), [(500, False), (501, True)])
def test_budget_line_limit_is_inclusive(repo, count, fails):
    repo.commit()
    repo.stage("big.txt", "x\n" * count)

    assert bool(violations(repo, "budget")) is fails


def test_budget_counts_added_and_removed_lines(repo):
    repo.commit({"a.txt": "old\n" * 3})
    repo.stage("a.txt", "new\n" * 3)

    [violation] = violations(repo, "budget", config=Config(max_lines=5))

    assert (violation.file, violation.line) == (None, None)
    assert "6 lines changed (+3 -3)" in violation.message
    assert "a.txt (6)" in violation.message


@pytest.mark.parametrize(
    ("pattern", "path", "ignored"),
    [
        ("*.md", "README.md", True),
        ("*.md", "docs/guide/setup.md", True),
        ("docs/*", "docs/guide/setup.md", True),
        ("docs/", "docs/guide/setup.md", True),
        ("*/fixtures/*", "tests/fixtures/data.json", True),
        ("docs/*", "src/docs/a.py", False),
        ("docs", "docs/a.py", False),
        ("*.MD", "README.md", False),
    ],
)
def test_budget_ignore_patterns(repo, pattern, path, ignored):
    repo.commit()
    repo.stage(path, "x\n" * 3)
    config = Config(max_lines=0, max_new_files=0, budget_ignore=(pattern,))

    assert bool(violations(repo, "budget", config=config)) is not ignored


def test_budget_ignore_leaves_other_files_counted(repo):
    repo.commit()
    repo.stage("notes.md", "x\n" * 50)
    repo.stage("app.py", "x = 1\n" * 6)
    config = Config(max_lines=5, budget_ignore=("*.md",))

    [violation] = violations(repo, "budget", config=config)

    assert "6 lines changed" in violation.message
    assert "notes.md" not in violation.message


def test_budget_counts_code_renamed_into_an_ignored_folder(repo):
    repo.commit({"app.py": "".join(f"x{n} = {n}\n" for n in range(40))})
    repo.git("mv", "app.py", "notes.md")
    repo.stage("notes.md", "".join(f"x{n} = {n}\n" for n in range(30)))
    config = Config(max_lines=0, budget_ignore=("*.md",))

    assert violations(repo, "budget", config=config)


def test_budget_ignore_does_not_hide_deletions_from_other_rules(repo):
    repo.commit({"tests/test_a.py": "def test_a():\n    assert add() == 1\n"})
    repo.stage("tests/test_a.py", "def test_a():\n    add()\n")
    config = Config(max_lines=0, budget_ignore=("tests/*",))

    assert violations(repo, "budget", config=config) == []
    assert violations(repo, "deleted", config=config)


def test_budget_new_file_limit(repo):
    repo.commit()
    for index in range(11):
        repo.stage(f"f{index}.py", "x = 1\n")

    [violation] = violations(repo, "budget")

    assert "11 new files" in violation.message
    assert "and 8 more" in violation.message
    assert violations(repo, "budget", config=Config(max_new_files=11)) == []


def test_budget_ignores_lockfiles_binaries_and_renames(repo):
    repo.commit({"big.py": "x = 1\n" * 501})
    repo.git("mv", "big.py", "moved.py")
    repo.stage("package-lock.json", "{}\n" * 501)
    repo.stage("logo.png", b"\x00" * 501)

    assert check(repo, config=Config(max_new_files=0)).violations == ()


# deleted: assertions and error handlers


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("test_a.py", "    assert total == 3"),
        ("test_a.py", "    with pytest.raises(ValueError):"),
        ("test_a.py", "    self.assertEqual(total, 3)"),
        ("test_a.py", "    mock.assert_called_once()"),
        ("a.test.js", "  expect(total).toBe(3);"),
        ("a.test.ts", "  assert.strictEqual(total, 3);"),
        ("ATest.java", "    assertThrows(IOException.class, this::run);"),
    ],
)
def test_deleted_assertion(repo, name, line):
    repo.commit({name: lines("start", line, "end")})
    repo.stage(name, lines("start", "end"))

    [violation] = violations(repo, "deleted")

    assert (violation.file, violation.line) == (name, 2)
    assert violation.message.startswith("removed 1 test check (")
    assert line.strip() in violation.message


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.py", "except ValueError:"),
        ("a.py", "    except (KeyError, OSError) as error:"),
        ("a.py", "    except* OSError:"),
        ("a.js", "} catch (error) {"),
        ("a.ts", "} catch{"),
        ("a.js", "  request().catch(report);"),
    ],
)
def test_deleted_error_handler(repo, name, line):
    repo.commit({name: lines("start", line, "end")})
    repo.stage(name, lines("start", "end"))

    [violation] = violations(repo, "deleted")

    assert violation.message.startswith("removed 1 error handling block (")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("assert total == 3", "assert total == 4"),
        ("assert total == 3", "    assert total == 3"),
        ("assert total == 3", "with pytest.raises(ValueError):"),
        ("except ValueError:", "except (ValueError, TypeError):"),
    ],
    ids=["edited", "reindented", "converted", "widened"],
)
def test_replaced_lines_are_not_deletions(repo, before, after):
    repo.commit({"a.py": lines(before)})
    repo.stage("a.py", lines(after))

    assert violations(repo, "deleted") == []


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.py", "# assert total == 3"),
        ("a.py", 'message = "assert nothing; expect(x)"'),
        ("a.py", "x = 1  # except for this"),
        ("a.py", "assertion = True"),
        ("a.js", "// expect(total).toBe(3)"),
        ("a.js", " * catch (error) {"),
        ("a.js", 'import assert from "node:assert";'),
        ("README.md", "assert this, except: that"),
    ],
)
def test_comments_strings_and_prose_are_not_flagged(repo, name, line):
    repo.commit({name: lines(line, "keep")})
    repo.stage(name, lines("keep"))

    assert violations(repo, "deleted") == []


def test_commenting_out_an_assertion_is_a_deletion(repo):
    repo.commit({"a.py": lines("assert total == 3")})
    repo.stage("a.py", lines("# assert total == 3"))

    assert len(violations(repo, "deleted")) == 1


def test_net_loss_quotes_only_the_lines_that_are_gone(repo):
    repo.commit({"a.py": lines("assert a", "x = 1", "assert b")})
    repo.stage("a.py", lines("    assert a", "x = 1"))

    [violation] = violations(repo, "deleted")

    assert violation.line == 3
    assert "line 3 `assert b` (2 removed, 1 added)" in violation.message


def test_deleting_a_whole_test_file_reports_each_kind_once(repo):
    source = lines("def test_a():", "    assert 1", "    assert 2")
    repo.commit({"test_a.py": source})
    repo.git("rm", "--quiet", "test_a.py")

    messages = [v.message for v in violations(repo, "deleted")]

    assert len(messages) == 2
    assert messages[0].startswith("removed 2 test checks (assert)")
    assert messages[1].startswith("removed function or class: test_a (line 1)")


# deleted: definitions


@pytest.mark.parametrize(
    ("name", "line", "symbol"),
    [
        ("a.py", "def load():", "load"),
        ("a.py", "async def load():", "load"),
        ("a.py", "class Loader:", "Loader"),
        ("a.js", "export function load() {}", "load"),
        ("a.js", "export default async function load() {}", "load"),
        ("a.ts", "export abstract class Loader {}", "Loader"),
        ("a.ts", "export const load = () => 1;", "load"),
    ],
)
def test_deleted_definition(repo, name, line, symbol):
    repo.commit({name: lines(line, "keep")})
    repo.stage(name, lines("keep"))

    [violation] = violations(repo, "deleted")

    assert f"{symbol} (line 1)" in violation.message


@pytest.mark.parametrize(
    ("name", "before", "after"),
    [
        ("a.py", "def load(a):", "def load(a, b):"),
        ("a.py", "def load():", "async def load():"),
        ("a.py", "def load():", "load = functools.partial(read)"),
        ("a.py", "def load():", "from .io import read as load"),
        ("a.js", "export function load() {}", "export const load = () => 1;"),
        ("a.js", "export const load = 1;", "export { load, save };"),
        ("a.py", "    def method(self):", "    pass"),
        ("a.js", "function internal() {}", "// gone"),
    ],
    ids=[
        "signature", "async", "assigned", "reimported",
        "arrow", "export-list", "method", "not-exported",
    ],
)
def test_definitions_that_survive_or_do_not_count(repo, name, before, after):
    repo.commit({name: lines(before)})
    repo.stage(name, lines(after))

    assert violations(repo, "deleted") == []


def test_pure_rename_deletes_nothing(repo):
    repo.commit({"a.py": lines("def load():", "    assert True")})
    repo.git("mv", "a.py", "b.py")

    assert violations(repo, "deleted") == []


# deps


@pytest.mark.parametrize(
    ("manifest", "content", "line"),
    [
        ("requirements.txt", "requests>=2\n", 1),
        ("requirements-dev.txt", "requests\n", 1),
        ("pyproject.toml", '[project]\ndependencies = [\n  "requests",\n]\n', 3),
        ("package.json", package_json(dependencies={"left-pad": "^1"}), 4),
    ],
)
def test_unused_new_dependency(repo, manifest, content, line):
    repo.commit()
    repo.stage(manifest, content)

    [violation] = violations(repo, "deps")

    assert (violation.file, violation.line) == (manifest, line)
    assert "but no code uses it" in violation.message


@pytest.mark.parametrize(
    ("package", "source"),
    [
        ("requests", "import requests"),
        ("requests", "import os, requests as r"),
        ("requests", "    from requests.adapters import HTTPAdapter"),
        ("requests", 'importlib.import_module("requests")'),
        ("PyYAML", "import yaml"),
        ("Pillow", "from PIL import Image"),
        ("python-dateutil", "from dateutil import parser"),
        ("typing_extensions", "from typing_extensions import Self"),
        ("google-cloud-storage", "from google.cloud import storage"),
        ("zope.interface", "import zope.interface"),
    ],
)
def test_imported_python_dependency(repo, package, source):
    repo.commit()
    repo.stage("requirements.txt", f"{package}\n")
    repo.stage("src/app.py", f"{source}\n")

    assert violations(repo, "deps") == []


@pytest.mark.parametrize(
    "source",
    ["# import requests", "import requests_mock", "from . import requests", "requests = 1"],
)
def test_lookalikes_are_not_python_imports(repo, source):
    repo.commit()
    repo.stage("requirements.txt", "requests\n")
    repo.stage("app.py", f"{source}\n")

    assert len(violations(repo, "deps")) == 1


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a.js", "import pad from 'left-pad';"),
        ("a.js", 'const pad = require("left-pad");'),
        ("a.ts", '} from "left-pad/esm";'),
        ("a.js", "await import(`left-pad`);"),
        ("a.js", 'import "left-pad";'),
        ("a.css", '@import "~left-pad/style.css";'),
    ],
)
def test_imported_npm_dependency(repo, name, source):
    repo.commit()
    repo.stage("package.json", package_json(dependencies={"left-pad": "^1"}))
    repo.stage(name, f"{source}\n")

    assert violations(repo, "deps") == []


@pytest.mark.parametrize(
    "source", ["// import 'left-pad'", "import x from 'left-pad-extra';"]
)
def test_lookalikes_are_not_npm_imports(repo, source):
    repo.commit()
    repo.stage("package.json", package_json(dependencies={"left-pad": "^1"}))
    repo.stage("a.js", f"{source}\n")

    assert len(violations(repo, "deps")) == 1


def test_npm_command_used_by_a_script(repo):
    repo.commit()
    manifest = package_json(
        scripts={"start": "serve dist"}, devDependencies={"serve": "^1"}
    )
    repo.stage("package.json", manifest)

    assert violations(repo, "deps") == []


def test_tooling_and_configured_ignores_are_not_flagged(repo):
    repo.commit()
    repo.stage("requirements.txt", "pytest-cov\nruff\ntypes-requests\nasyncpg\n")
    repo.stage(
        "package.json",
        package_json(devDependencies={"@types/node": "1", "typescript": "5"}),
    )

    config = Config(ignore_deps=("AsyncPG",))

    assert violations(repo, "deps", config=config) == []


def test_version_bumps_and_moves_are_not_new(repo):
    repo.commit(
        {
            "requirements.txt": "requests==1\nPy_YAML\n",
            "package.json": package_json(dependencies={"left-pad": "1"}),
        }
    )
    repo.stage("requirements.txt", "py-yaml\nrequests==2\n")
    repo.stage("package.json", package_json(devDependencies={"left-pad": "2"}))

    assert violations(repo, "deps") == []


def test_removing_a_byte_order_mark_does_not_break_the_old_manifest(repo):
    manifest = package_json(dependencies={"left-pad": "1"})
    repo.commit({"package.json": "\ufeff" + manifest})
    repo.stage("package.json", manifest)

    assert violations(repo, "deps") == []


def test_only_the_added_dependency_is_flagged(repo):
    repo.commit({"requirements.txt": "# deps\nflask\n\nclick\n"})
    repo.stage("requirements.txt", "# deps\nflask\nrich\n\n")

    [violation] = violations(repo, "deps")

    assert (violation.line, "`rich`" in violation.message) == (3, True)


def test_untouched_imports_elsewhere_in_the_repo_count(repo):
    repo.commit({"deep/nested/app.py": "import requests\n"})
    repo.stage("requirements.txt", "requests\n")

    assert violations(repo, "deps", mode="staged") == []


def test_staged_mode_ignores_unstaged_imports(repo):
    repo.commit({"app.py": "x = 1\n"})
    repo.stage("requirements.txt", "requests\n")
    repo.write("app.py", "import requests\n")

    assert len(violations(repo, "deps")) == 1


def test_unstaged_mode_sees_untracked_files(repo):
    repo.commit({"requirements.txt": "flask\n"})
    repo.write("requirements.txt", "flask\nrequests\n")
    repo.write("new.py", "import requests\n")

    assert violations(repo, "deps", mode="unstaged") == []


def test_base_mode_reads_committed_content(repo):
    repo.commit()
    repo.git("switch", "--quiet", "-c", "feature")
    repo.commit({"requirements.txt": "requests\nrich\n", "app.py": "import rich\n"})
    repo.write("app.py", "import rich\nimport requests\n")

    [violation] = violations(repo, "deps", mode="base", base="main")

    assert "`requests`" in violation.message


def test_vendored_code_does_not_count_as_usage(repo):
    repo.commit()
    repo.stage("package.json", package_json(dependencies={"left-pad": "1"}))
    repo.stage("node_modules/x/index.js", "require('left-pad')\n")

    assert len(violations(repo, "deps")) == 1


def test_unparseable_package_json_is_reported(repo):
    repo.commit()
    repo.stage("package.json", "{ nope\n")

    [violation] = violations(repo, "deps")

    assert "cannot check dependencies: invalid JSON" in violation.message


@pytest.mark.parametrize(
    "line", ["-" * 10_000, "a" * 10_000, "a." * 5_000, '"a"' * 3_000]
)
def test_a_pyproject_line_without_a_value_is_rejected_quickly(line):
    code = (
        "import sys; from agentleash.manifests import declared_dependencies; "
        "declared_dependencies('pyproject.toml', sys.stdin.read())"
    )
    # A separate process, so that a runaway pattern fails instead of hanging.
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}

    subprocess.run(
        [sys.executable, "-c", code],
        input=line,
        env=env,
        text=True,
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    "key", ['project.dependencies', 'project . dependencies', '"project".\'dependencies\'']
)
def test_pyproject_reads_dotted_and_quoted_keys(key):
    text = f'  {key} = ["requests"]\n'

    assert declared_dependencies("pyproject.toml", text) == {"requests"}


def test_pyproject_dependency_tables():
    text = """
[build-system]
requires = ["setuptools"]

[project]
name = "app"  # dependencies = ["no"]
description = '''
dependencies = ["no"]
'''
dependencies = [
  "requests[socks]>=2; python_version > '3'",  # "no"
  'rich',
]
classifiers = ["Programming Language :: Python"]

[project.optional-dependencies]
dev = ["pytest"]

[dependency-groups]
lint = ["ruff", {include-group = "dev"}]

[tool.poetry.dependencies]
python = "^3.10"
httpx = { version = "1", extras = ["http2"] }
"zope.interface" = "*"

[tool.poetry.group.docs.dependencies.mkdocs]
version = "1"

[tool.ruff]
select = ["E"]
"""

    assert declared_dependencies("pyproject.toml", text) == {
        "requests", "rich", "pytest", "ruff", "httpx", "zope.interface", "mkdocs",
    }


def test_requirements_syntax():
    text = lines(
        "# comment",
        "-r other.txt",
        "-e .",
        "--index-url https://example.invalid",
        "git+https://example.invalid/repo.git",
        "https://example.invalid/pkg.tar.gz",
        "./local",
        "requests==2.0  # pinned",
        "pkg @ https://example.invalid/pkg.whl",
        "rich [jupyter]",
    )

    assert declared_dependencies("requirements.txt", text) == {"requests", "pkg", "rich"}


def test_unreadable_snapshot_file(repo):
    repo.commit()

    with pytest.raises(GitError, match="cannot read missing.txt"):
        open_snapshot(cwd=repo.path).read("missing.txt")


def test_snapshot_outside_a_repository(tmp_path):
    with pytest.raises(GitError, match="not inside a git working tree"):
        open_snapshot(cwd=tmp_path)


def test_snapshot_root_from_a_subdirectory(repo):
    repo.commit({"sub/a.txt": "a\n"})

    snapshot = open_snapshot(cwd=repo.path / "sub")

    assert snapshot.root.samefile(repo.path)


# Bypass


def breaks_every_rule(repo) -> None:
    repo.commit({"test_a.py": "assert True\n"})
    repo.stage("test_a.py", "x = 1\n")
    repo.stage("requirements.txt", "requests\n")


@pytest.mark.parametrize(
    ("value", "bypassed"),
    [
        (None, ()),
        ("budget", ("budget",)),
        (" Deps , deleted,", ("deleted", "deps")),
        ("all", RULES),
    ],
)
def test_bypassed_rules_do_not_run(repo, value, bypassed):
    breaks_every_rule(repo)

    report = check(repo, config=Config(max_lines=0), allowed=parse_allow(value))

    assert report.bypassed == bypassed
    assert [v.rule for v in report.violations] == [r for r in RULES if r not in bypassed]


def test_unknown_bypass_name_is_an_error():
    with pytest.raises(ConfigError, match="unknown rule in AGENTLEASH_ALLOW: budgets"):
        parse_allow("budgets")


# Config


def test_missing_config_uses_defaults(tmp_path):
    assert load_config(tmp_path) == Config(
        max_lines=500, max_new_files=10, budget_ignore=(), ignore_deps=()
    )


def test_partial_config_keeps_other_defaults(tmp_path):
    (tmp_path / ".agentleash.json").write_text('{"max_lines": 9, "ignore_deps": ["a"]}')

    assert load_config(tmp_path) == Config(max_lines=9, ignore_deps=("a",))


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"{", "not valid JSON"),
        (b"[]", "must contain a JSON object"),
        (b"\xff", "cannot read"),
        (b'{"max_line": 1}', "unknown key .*: max_line"),
        (b'{"max_lines": "1"}', "max_lines .* non-negative integer"),
        (b'{"max_new_files": -1}', "max_new_files .* non-negative integer"),
        (b'{"max_lines": true}', "max_lines .* non-negative integer"),
        (b'{"ignore_deps": "a"}', "ignore_deps .* list of strings"),
        (b'{"budget_ignore": "a"}', "budget_ignore .* list of strings"),
        (b'{"budget_ignore": [1]}', "budget_ignore .* list of strings"),
    ],
)
def test_invalid_config(tmp_path, content, message):
    (tmp_path / ".agentleash.json").write_bytes(content)

    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path)


# Rule levels


def damaged(repo):
    """Stage one change that every rule objects to when max_lines is 0."""
    repo.commit({"test_a.py": "def test_a():\n    assert add() == 1\n"})
    repo.stage("test_a.py", "def test_a():\n    add()\n")
    repo.stage("requirements.txt", "requests\n")


def test_every_rule_blocks_by_default():
    assert Config().rules == {"budget": "block", "deleted": "block", "deps": "block"}


def test_partial_rules_keep_the_other_levels(tmp_path):
    (tmp_path / ".agentleash.json").write_text('{"rules": {"deps": "warn"}}')

    assert load_config(tmp_path).rules == {
        "budget": "block",
        "deleted": "block",
        "deps": "warn",
    }


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"rules": ["deps"]}', "rules .* must be an object"),
        ('{"rules": {"dep": "warn"}}', "unknown rule .*: dep .*budget, deleted, deps"),
        ('{"rules": {"deps": "warning"}}', "rules.deps .* block, warn, off"),
        ('{"rules": {"deps": false}}', "rules.deps .* block, warn, off"),
    ],
)
def test_invalid_rule_levels(tmp_path, content, message):
    (tmp_path / ".agentleash.json").write_text(content)

    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path)


def test_levels_decide_what_blocks_warns_or_runs(repo):
    damaged(repo)
    levels = {"budget": "off", "deleted": "block", "deps": "warn"}

    report = check(repo, config=Config(rules=levels, max_lines=0))

    assert [v.rule for v in report.violations] == ["deleted"]
    assert [v.rule for v in report.warnings] == ["deps"]
    assert report.disabled == ("budget",)
