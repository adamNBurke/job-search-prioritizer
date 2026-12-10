"""The plugin manifest, marketplace entry and dependency pins.

Purpose: a stranger's install must resolve the same name, the same version and the same three
runtime packages every time, on every OS. These facts are settled, so tests hold them.
Logic: tests read the real files: the plugin, the marketplace and its entry carry the one settled
name, version lives only in plugin.json, no email anywhere in it, the PEP 723 block in
scripts/jobsearch.py names exactly requests, pypdf and python-docx with == pins that equal the dev
group in pyproject.toml, and git tracks no bin/ directory, *.sh file or package.json.
Guardrails: the name is a fixed literal, so a malformed or reserved name cannot pass the equality
test; the CI validate job also runs the vendor's own name rules on the real files.
QA checklist: bumped a dependency? Change the PEP 723 block, pyproject.toml and both locks
together. Renamed the plugin? That is a settled decision; stop and ask.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_JSON = ROOT / ".claude-plugin" / "plugin.json"
MARKETPLACE_JSON = ROOT / ".claude-plugin" / "marketplace.json"
SHIM = ROOT / "scripts" / "jobsearch.py"
PYPROJECT = ROOT / "pyproject.toml"

PLUGIN_NAME = "job-search-prioritizer"
RUNTIME_PACKAGES = {"requests", "pypdf", "python-docx"}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _has_key(node: object, key: str) -> bool:
    if isinstance(node, dict):
        return key in node or any(_has_key(value, key) for value in node.values())
    if isinstance(node, list):
        return any(_has_key(item, key) for item in node)
    return False


def _pep723_block(source: str) -> dict:
    match = re.search(r"^# /// script\n((?:#.*\n)+?)# ///$", source, re.MULTILINE)
    assert match, "scripts/jobsearch.py has no PEP 723 script block"
    body = "\n".join(line[2:] if line.startswith("# ") else line[1:] for line in match.group(1).splitlines())
    return tomllib.loads(body)


def _pins(requirements: list[str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    for requirement in requirements:
        found = re.fullmatch(r"([A-Za-z0-9_.-]+)==(\S+)", requirement.strip())
        assert found, f"not an exact == pin: {requirement}"
        pins[re.sub(r"[-_.]+", "-", found.group(1)).lower()] = found.group(2)
    return pins


# --- name and version ------------------------------------------------------------


def test_the_plugin_marketplace_and_entry_names_are_the_settled_name() -> None:
    assert _load(PLUGIN_JSON)["name"] == PLUGIN_NAME
    marketplace = _load(MARKETPLACE_JSON)
    assert marketplace["name"] == marketplace["plugins"][0]["name"] == PLUGIN_NAME


def test_version_lives_only_in_plugin_json() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", _load(PLUGIN_JSON)["version"])
    assert not _has_key(_load(MARKETPLACE_JSON), "version")


def test_plugin_json_carries_no_email_at_any_depth() -> None:
    assert not _has_key(_load(PLUGIN_JSON), "email")
    assert "@" not in PLUGIN_JSON.read_text(encoding="utf-8")


# --- dependencies --------------------------------------------------------


def test_the_script_block_names_exactly_the_three_runtime_packages() -> None:
    block = _pep723_block(SHIM.read_text(encoding="utf-8"))
    assert block["requires-python"] == ">=3.11,<3.16"
    assert set(_pins(block["dependencies"])) == RUNTIME_PACKAGES


def test_the_script_pins_equal_the_dev_group_pins() -> None:
    block = _pep723_block(SHIM.read_text(encoding="utf-8"))
    script_pins = _pins(block["dependencies"])
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    dev_pins = _pins(project["dependency-groups"]["dev"])
    assert {name: dev_pins[name] for name in RUNTIME_PACKAGES} == script_pins


def test_the_script_lock_is_committed() -> None:
    lock = ROOT / "scripts" / "jobsearch.py.lock"
    assert lock.is_file() and lock.stat().st_size > 0


def test_the_pin_parser_rejects_a_range() -> None:
    with pytest.raises(AssertionError):
        _pins(["requests>=2"])


# --- files that must not exist ----------------------------------------------------


def _tracked_files() -> list[str]:
    try:
        done = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False
        )
    except FileNotFoundError:
        pytest.skip("git is not installed")
    if done.returncode != 0:
        pytest.skip("not inside a git checkout")
    return done.stdout.splitlines()


def test_git_tracks_no_bin_directory_no_shell_script_and_no_package_json() -> None:
    tracked = _tracked_files()
    assert tracked, "git ls-files returned nothing"
    in_bin = [p for p in tracked if "bin" in Path(p).parts[:-1]]
    scripts = [p for p in tracked if p.endswith(".sh")]
    node = [p for p in tracked if Path(p).name == "package.json"]
    assert (in_bin, scripts, node) == ([], [], [])


def test_gitignore_lists_ds_store() -> None:
    # A stray macOS .DS_Store in an allowlisted folder fails the leak gate as a binary file.
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".DS_Store" in [line.strip() for line in lines]
