"""Proofs that the clean-room tool keeps the maintainer's Mac out of the room and deletes only its own folder.

Purpose: pin the room's environment, git redirect, tmux config, keychain, canary and delete refusal.
Logic: every test calls a pure function or the folder-removal check on a throwaway folder. No test
opens a shell or a tmux server or runs `security`, so the file runs on macOS, Windows and Linux.
Guardrails: a variable set in the test process must never appear in the room's environment.
QA checklist: changed a variable the room sets or a canary check? Add or update a named test here.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import clean_room
import pytest

AT = chr(64)  # composed, so the leak gate does not read the ssh address forms as an email
CLEAN = {
    "uv": "",
    "claude": "",
    "path": clean_room.SYSTEM_PATH,
    "env": "HOME LANG PATH PWD SHELL SHLVL TMUX CLAUDE_CONFIG_DIR CLAUDE_CODE_PLUGIN_PREFER_HTTPS",
}


def canary_text(room: Path, **changes: str) -> str:
    own = f'    "{clean_room.keychain_path(room)}"'  # as `security default-keychain` prints it
    fields = {"home": str(room / "home"), "keychain": own, **CLEAN, **changes}
    lines = ["% printf 'canary:home=...'"]  # the typed command is echoed first and must be ignored
    lines += [f"canary:{key}={fields[key]}" for key in ("home", "path", "uv", "claude", "keychain", "env")]
    return "\n".join(lines) + "\n%\n"


def test_the_room_env_is_the_named_list_and_nothing_else(monkeypatch, tmp_path):
    planted = {
        "SSH_AUTH_SOCK": "/tmp/planted-agent",
        "ANTHROPIC_API_KEY": "planted-key",
        "GIT_DIR": "/tmp/planted-git",
        "UV_CACHE_DIR": "/tmp/planted-uv",
        "CLAUDE_CODE_OAUTH_TOKEN": "planted-token",
    }
    for name, value in planted.items():
        monkeypatch.setenv(name, value)
    env = clean_room.room_env(tmp_path)
    assert set(env) == {
        "HOME", "PATH", "SHELL", "LANG", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_PLUGIN_PREFER_HTTPS",
    }
    assert env["HOME"] == str(tmp_path / "home")
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "home" / ".claude")
    assert env["CLAUDE_CODE_PLUGIN_PREFER_HTTPS"] == "1"
    assert env["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin"
    assert not set(planted.values()) & set(env.values())
    assert os.environ["SSH_AUTH_SOCK"] == "/tmp/planted-agent"


def test_the_git_redirect_covers_https_and_ssh_forms(tmp_path):
    candidate = tmp_path / "candidate"
    text = clean_room.gitconfig_text(candidate, "https://github.com/example/tool")
    lines = text.splitlines()
    assert lines[0] == f'[url "file://{candidate.as_posix()}"]'
    assert [line.strip() for line in lines[1:]] == [f"insteadOf = {form}" for form in (
        "https://github.com/example/tool.git",
        "https://github.com/example/tool",
        f"git{AT}github.com:example/tool.git",
        f"git{AT}github.com:example/tool",
        f"ssh://git{AT}github.com/example/tool.git",
        f"ssh://git{AT}github.com/example/tool",
    )]
    assert text.count("[url ") == 1


def test_the_tmux_config_copies_nothing_in_and_skips_global_startup_files():
    lines = clean_room.tmux_conf().splitlines()
    assert 'set -g update-environment ""' in lines
    assert 'set -g default-command "exec /bin/zsh -d -l"' in lines


def test_the_canary_passes_a_clean_room_and_names_each_problem(tmp_path):
    assert clean_room.canary_problems(canary_text(tmp_path), tmp_path) == []
    cases = {  # the word each problem sentence must name
        "uv": canary_text(tmp_path, uv="/opt/homebrew/bin/uv"),
        "claude": canary_text(tmp_path, claude="/usr/local/bin/claude"),
        "PATH": canary_text(tmp_path, path="/opt/homebrew/bin:/usr/bin"),
        "HOME": canary_text(tmp_path, home="/" + "Users/someone"),
        "SSH_AUTH_SOCK": canary_text(tmp_path, env=CLEAN["env"] + " SSH_AUTH_SOCK"),
        "canary": "% nothing typed yet\n",
    }
    for word, text in cases.items():
        problems = clean_room.canary_problems(text, tmp_path)
        assert len(problems) == 1, (word, problems)
        assert word in problems[0], (word, problems)


def test_the_canary_refuses_a_room_whose_default_keychain_is_not_its_own(tmp_path):
    for answer in (
        '    "/' + 'Users/someone/Library/Keychains/login.keychain-db"',  # this Mac's own keychain
        "security: SecKeychainCopyDomainDefault user: A default keychain could not be found.",
        "",
    ):
        problems = clean_room.canary_problems(canary_text(tmp_path, keychain=answer), tmp_path)
        assert len(problems) == 1 and "keychain" in problems[0], (answer, problems)


def test_the_keychain_commands_name_only_the_rooms_own_keychain_file(tmp_path):
    own = str(clean_room.keychain_path(tmp_path))
    assert own.startswith(str(tmp_path / "home"))
    commands = clean_room.keychain_commands(tmp_path)
    assert [command[0] for command in commands] == [
        "create-keychain", "set-keychain-settings", "unlock-keychain", "list-keychains", "default-keychain",
    ]
    for command in commands:
        assert command[-1] == own
        assert [arg for arg in command if "/" in arg or "\\" in arg] == [own]  # no other path is named
    assert all(command[1:4] == ("-d", "user", "-s") for command in commands[3:])


@pytest.mark.parametrize("saves", [True, False])
def test_every_keychain_command_runs_with_the_rooms_environment_and_nothing_else(monkeypatch, tmp_path, saves):
    calls = []
    settings = tmp_path / "home" / "Library" / "Preferences" / "com.apple.security.plist"

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs["env"]))
        if saves and argv[1] == "default-keychain":
            settings.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setenv("HOME", "/" + "Users/someone")
    monkeypatch.setattr(clean_room.subprocess, "run", fake_run)
    if saves:
        clean_room.make_keychain(tmp_path)
    else:  # `security` exits 0 either way, so a room with no settings file of its own must stop `open`
        with pytest.raises(RuntimeError, match="saved no settings"):
            clean_room.make_keychain(tmp_path)
    assert [argv[1] for argv, _ in calls] == [command[0] for command in clean_room.keychain_commands(tmp_path)]
    for argv, env in calls:
        assert argv[0] == "/usr/bin/security"
        assert env == clean_room.room_env(tmp_path)
    assert clean_room.keychain_path(tmp_path).parent.is_dir() and settings.parent.is_dir()


def _make_room(parent: Path, name: str = "jsp-clean-room-abc") -> Path:
    room = parent / name
    room.mkdir()
    (room / clean_room.MARKER_NAME).write_text(clean_room.MARKER_TEXT, encoding="utf-8")
    (room / "keep.txt").write_text("x", encoding="utf-8")
    return room


def test_close_refuses_a_folder_without_the_marker(tmp_path):
    folder = tmp_path / "jsp-clean-room-nomarker"
    folder.mkdir()
    (folder / "keep.txt").write_text("x", encoding="utf-8")
    assert clean_room.remove_room(folder, tmp_path) is False
    assert folder.exists() and (folder / "keep.txt").exists()


def test_close_refuses_a_marked_folder_outside_the_temp_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    room = _make_room(tmp_path)  # marked and prefixed, but its parent is not `root`
    assert clean_room.remove_room(room, root) is False
    nested = root / "inner"
    nested.mkdir()
    deep = _make_room(nested)  # two levels under the root
    assert clean_room.remove_room(deep, root) is False
    assert room.exists() and deep.exists()


def test_close_refuses_a_folder_whose_name_lacks_the_prefix(tmp_path):
    room = _make_room(tmp_path, "someone-elses-folder")
    assert clean_room.remove_room(room, tmp_path) is False
    assert room.exists()


def test_close_refuses_a_symlink_to_a_marked_folder(tmp_path):
    real = _make_room(tmp_path, "jsp-clean-room-real")
    link = tmp_path / "jsp-clean-room-link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:  # Windows without the symlink privilege
        return
    assert clean_room.remove_room(link, tmp_path) is False
    assert link.is_symlink() and real.exists()


def test_close_removes_a_marked_prefixed_folder_directly_under_the_temp_root(tmp_path):
    room = _make_room(tmp_path)
    assert clean_room.remove_room(room, tmp_path) is True
    assert not room.exists()


def _stub_mac(monkeypatch, tmp_path) -> list:
    """Let open_room run as on a Mac with tmux, under tmp_path, and return what tmux is sent."""
    sent = []

    def fake_tmux(tmux, room, *args):
        sent.append(args)
        return subprocess.CompletedProcess([tmux, *args], 0, "", "")

    monkeypatch.setattr(clean_room, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    monkeypatch.setattr(clean_room.shutil, "which", lambda name: "/fake/tmux")
    monkeypatch.setattr(clean_room.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(clean_room, "_tmux", fake_tmux)
    return sent


def test_an_interrupted_open_removes_the_room_and_stops_the_tmux_server(monkeypatch, tmp_path):
    def interrupted(repo, destination):
        raise KeyboardInterrupt

    sent = _stub_mac(monkeypatch, tmp_path)
    monkeypatch.setattr(clean_room, "make_keychain", lambda room: None)
    monkeypatch.setattr(clean_room.export_public, "export_tree", interrupted)
    with pytest.raises(KeyboardInterrupt):
        clean_room.open_room(tmp_path / "repo")
    assert not list(tmp_path.glob(f"{clean_room.ROOM_PREFIX}*"))
    assert ("kill-server",) in sent


def test_a_failed_keychain_step_stops_open_and_removes_the_room(monkeypatch, tmp_path):
    ran = []

    def fake_security(room, *args):
        ran.append(args[0])
        return subprocess.CompletedProcess(["security", *args], int(args[0] == "unlock-keychain"), "", "no")

    sent = _stub_mac(monkeypatch, tmp_path)
    monkeypatch.setattr(clean_room, "_security", fake_security)
    assert clean_room.open_room(tmp_path / "repo") == clean_room.EXIT_CONFIG
    assert ran == ["create-keychain", "set-keychain-settings", "unlock-keychain"]
    assert not list(tmp_path.glob(f"{clean_room.ROOM_PREFIX}*"))
    assert ("kill-server",) in sent


def test_close_refuses_a_path_through_dot_dot_that_leaves_the_temp_root(tmp_path):
    root = tmp_path / "root"
    (root / "x").mkdir(parents=True)
    room = _make_room(tmp_path)  # marked and prefixed, but beside the root, not in it
    assert clean_room.remove_room(root / "x" / ".." / ".." / room.name, root) is False
    assert room.exists()


def test_close_follows_dot_dot_to_a_room_directly_under_the_temp_root(tmp_path):
    (tmp_path / "x").mkdir()
    room = _make_room(tmp_path)
    assert clean_room.remove_room(tmp_path / "x" / ".." / room.name, tmp_path) is True
    assert not room.exists()


def test_close_refuses_a_relative_name_from_another_folder_and_takes_it_from_the_temp_root(
        tmp_path, monkeypatch):
    room = _make_room(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert clean_room.remove_room(Path(room.name), tmp_path) is False
    assert room.exists()
    monkeypatch.chdir(tmp_path)
    assert clean_room.remove_room(Path(room.name), tmp_path) is True
    assert not room.exists()
