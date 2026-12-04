# /// script
# requires-python = ">=3.11.4"
# dependencies = []
# ///
"""Open and close a clean room on this Mac: a shell that looks like a stranger's first run.

Purpose
    The plugin's core promise is that a stranger installs it and gets a ranked list. Nothing has
    run that path from nothing. This tool builds a room to run it in: an empty home folder (which
    holds the empty Claude config, the empty uv cache and a keychain of its own), a system-only PATH,
    and its own tmux server. The plugin's candidate sits behind a git redirect in the room's own git config, so an
    install from the public address lands on the candidate and nothing is pushed anywhere.

Logic
    1. `open` makes a marked folder under the system temp folder, makes the room's keychain (the
       five `security` lines of `keychain_commands`), exports and commits the candidate there
       (tools/export_public.py), writes the room's .gitconfig and tmux.conf, and starts a tmux
       server whose own environment is the named list in `room_env` and nothing else.
    2. It types a canary into the pane and reads the answer back: HOME and PATH as expected, no uv
       and no claude on the PATH, the room's own keychain as the default one, and no stray SSH_,
       ANTHROPIC_, GIT_, UV_ or CLAUDE_ variable. Any problem closes the room again and exits 1.
    3. `close ROOM` stops the room's tmux server and deletes the folder, but only a folder that
       holds this tool's marker file and sits directly under the temp folder.

Guardrails
    - macOS only. Standard library only. The room runs as the same macOS user, so anything not
      redirected reaches the real account; everything below is how it is kept out.
    - The room's shell gets only the variables named in `room_env`. Two of them a new user would
      not set: CLAUDE_CONFIG_DIR, set to the room's own ~/.claude (the folder Claude Code would use
      anyway, so only the Keychain entry's key changes and the room cannot read or remove this
      Mac's login), and CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1 (Claude Code then skips the SSH probe
      that would sign in to GitHub with the real ~/.ssh keys, because ssh ignores HOME).
    - The git redirect lives in the room's own .gitconfig. This tool never writes the real
      ~/.gitconfig, never touches this Mac's own keychain, and never reads the real environment.
    - The room's keychain is one file under the room's home. A home with none has no default
      keychain, and macOS then has nowhere to store a Claude Code login. Every `security` command
      names that file only and runs with the room's environment, so what it sets is written under
      the room's home, and `close` deletes it with the folder.
    - `close` deletes only a non-symlink folder with the room prefix and the marker text, directly
      under the temp folder it chose.

QA checklist
    - Changed a variable in `room_env` or a canary check? Update tests/test_clean_room.py.
    - Ran `open`? The canary must pass, `close` must leave no folder behind, and this Mac's own
      `security default-keychain` must read the same before `open` and after `close`.
    - The test runs on every system and never opens a shell; only `open` needs macOS and tmux.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import export_public

ROOM_PREFIX = "jsp-clean-room-"
MARKER_NAME = ".jsp-clean-room"
MARKER_TEXT = "made by tools/clean_room.py\n"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
SESSION = "room"
ROOM_SETS = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_PLUGIN_PREFER_HTTPS"}
STRAY_PREFIXES = ("SSH_", "ANTHROPIC_", "GIT_", "UV_", "CLAUDE_")
# shortcut: a fixed password guards nothing, which is fine while the keychain is a file in the user's
# own temp folder that `close` deletes; use a random one if a room ever outlives its run.
KEYCHAIN_PASSWORD = "clean-room"
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_CONFIG = 2


def room_env(room: Path) -> dict[str, str]:
    """The room's whole environment, built from the room path alone so no real variable gets in."""
    home = room / "home"
    return {
        "HOME": str(home),
        "PATH": SYSTEM_PATH,
        "SHELL": "/bin/zsh",
        "LANG": "en_US.UTF-8",
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CLAUDE_CODE_PLUGIN_PREFER_HTTPS": "1",
    }


def gitconfig_text(candidate: Path, repository: str) -> str:
    """The room's ~/.gitconfig: every form of the public address clones the candidate instead."""
    parsed = urlparse(repository)
    host = parsed.netloc
    path = re.sub(r"(?:\.git)?/*$", "", parsed.path.strip("/"))
    forms = [
        f"https://{host}/{path}.git",
        f"https://{host}/{path}",
        f"git@{host}:{path}.git",
        f"git@{host}:{path}",
        f"ssh://git@{host}/{path}.git",
        f"ssh://git@{host}/{path}",
    ]
    lines = [f'[url "file://{candidate.as_posix()}"]']
    lines += [f"\tinsteadOf = {form}" for form in forms]
    return "\n".join(lines) + "\n"


def tmux_conf() -> str:
    """The room's tmux config: copy nothing in from a client, and start login shells with no global files."""
    return (
        'set -g update-environment ""\n'
        'set -g default-command "exec /bin/zsh -d -l"\n'
        "set -g history-limit 100000\n"
    )


def keychain_path(room: Path) -> Path:
    return room / "home" / "Library" / "Keychains" / "room.keychain-db"


def keychain_commands(room: Path) -> list[tuple[str, ...]]:
    """The `security` lines that give the room a keychain of its own and make it the default one."""
    path = str(keychain_path(room))
    return [
        ("create-keychain", "-p", KEYCHAIN_PASSWORD, path),
        ("set-keychain-settings", path),  # no lock timer, so it stays unlocked for the whole run
        ("unlock-keychain", "-p", KEYCHAIN_PASSWORD, path),
        ("list-keychains", "-d", "user", "-s", path),
        ("default-keychain", "-d", "user", "-s", path),
    ]


def _security(room: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # The room's environment is what keeps this off the Mac's own keychain settings: `security`
    # writes the user's settings under HOME, and HOME here is the room's home.
    return subprocess.run(
        ["/usr/bin/security", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=room_env(room),
        check=False,
    )


def make_keychain(room: Path) -> None:
    keychain_path(room).parent.mkdir(parents=True)
    # Without this folder `security` saves neither setting below and still exits 0.
    settings = room / "home" / "Library" / "Preferences" / "com.apple.security.plist"
    settings.parent.mkdir()
    for args in keychain_commands(room):
        done = _security(room, *args)
        if done.returncode != 0:
            raise RuntimeError(f"security {args[0]} failed: {done.stderr.strip()}")
    if not settings.is_file():  # written only when `security` took its settings folder from the room's HOME
        raise RuntimeError(
            "security saved no settings under the room's home. Check that this Mac's own "
            "`security default-keychain` still names its usual keychain."
        )


def canary_command() -> str:
    """The one line typed into the pane to report what the room's shell can see."""
    return (
        "printf 'canary:home=%s\\ncanary:path=%s\\ncanary:uv=%s\\ncanary:claude=%s\\ncanary:keychain=%s\\n"
        "canary:env=%s\\n'"
        ' "$HOME" "$PATH" "$(command -v uv)" "$(command -v claude)" "$(security default-keychain -d user 2>&1)"'
        " \"$(env | cut -d= -f1 | sort | tr '\\n' ' ')\""
    )


def canary_problems(text: str, room: Path) -> list[str]:
    """One plain sentence per way the pane's canary answer shows the room is not clean."""
    found = dict(re.findall(r"^canary:(home|path|uv|claude|keychain|env)=(.*)$", text, flags=re.MULTILINE))
    if "env" not in found:
        return ["The canary gave no answer, so the room was not checked."]
    problems = []
    home = str(room / "home")
    if found.get("home") != home:
        problems.append(f"HOME is {found.get('home')!r}, not the room's home {home!r}.")
    if found.get("path") != SYSTEM_PATH:
        problems.append(f"PATH is {found.get('path')!r}, not {SYSTEM_PATH!r}.")
    for tool in ("uv", "claude"):
        if found.get(tool):
            problems.append(f"{tool} is already installed in the room, at {found[tool]}.")
    default = found.get("keychain", "").strip().strip('"')  # `security` prints it indented and quoted
    if not default or Path(default).resolve() != keychain_path(room).resolve():
        problems.append(f"The room's default keychain is {default!r}, not its own file.")
    for name in found["env"].split():
        if name.startswith(STRAY_PREFIXES) and name not in ROOM_SETS:
            problems.append(f"The variable {name} reached the room.")
    return problems


def is_own_room(path: Path, temp_root: Path) -> bool:
    """True only for a real folder this tool made: marked, prefixed, directly under the temp root."""
    if path.is_symlink() or not path.is_dir():
        return False
    if path.parent.resolve() != temp_root.resolve() or not path.name.startswith(ROOM_PREFIX):
        return False
    try:
        return (path / MARKER_NAME).read_text(encoding="utf-8") == MARKER_TEXT
    except OSError:
        return False


def remove_room(path: Path, temp_root: Path) -> bool:
    """Delete the room, or touch nothing when `is_own_room` says it is not ours."""
    if not is_own_room(path, temp_root):
        return False
    shutil.rmtree(path)
    return True


def _tmux(tmux: str, room: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [tmux, "-S", str(room / "tmux.sock"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=room_env(room),
        check=False,
    )


def _wait_for_canary(tmux: str, room: Path) -> str:
    """Read the pane until the canary's last line shows or 15 seconds pass."""
    text = ""
    for _ in range(30):
        time.sleep(0.5)
        text = _tmux(tmux, room, "capture-pane", "-p", "-J", "-t", SESSION).stdout
        if re.search(r"^canary:env=", text, flags=re.MULTILINE):
            break
    return text


def _kill_and_remove(tmux: str, room: Path) -> None:
    _tmux(tmux, room, "kill-server")
    remove_room(room, Path(tempfile.gettempdir()))


def open_room(repo: Path) -> int:
    if sys.platform != "darwin":
        print("The clean room runs on macOS only.", file=sys.stderr)
        return EXIT_CONFIG
    tmux = shutil.which("tmux")
    if tmux is None:
        print("tmux is not installed. Install it, then run this again.", file=sys.stderr)
        return EXIT_CONFIG
    room = Path(tempfile.mkdtemp(prefix=ROOM_PREFIX, dir=tempfile.gettempdir()))
    try:
        (room / MARKER_NAME).write_text(MARKER_TEXT, encoding="utf-8")
        home = room / "home"
        home.mkdir()
        make_keychain(room)
        candidate = room / "candidate"
        files = export_public.export_tree(repo, candidate)
        export_public.commit_fresh(
            candidate, files, "Clean Room", "clean-room@example.com", "Candidate for the clean room"
        )
        meta = json.loads((candidate / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        (home / ".gitconfig").write_text(gitconfig_text(candidate, meta["repository"]), encoding="utf-8")
        (room / "tmux.conf").write_text(tmux_conf(), encoding="utf-8")
        started = _tmux(
            tmux, room, "-f", str(room / "tmux.conf"), "new-session", "-d", "-s", SESSION,
            "-x", "200", "-y", "50", "-c", str(home),
        )
        if started.returncode != 0:
            raise RuntimeError(f"tmux did not start: {started.stderr.strip()}")
        _tmux(tmux, room, "send-keys", "-t", SESSION, "-l", canary_command())
        _tmux(tmux, room, "send-keys", "-t", SESSION, "Enter")
        problems = canary_problems(_wait_for_canary(tmux, room), room)
        copied = _tmux(tmux, room, "show-options", "-g", "update-environment").stdout.strip()
        if copied not in ("", "update-environment", 'update-environment ""'):
            problems.append(f"tmux would copy variables into the room: {copied}")
    except (export_public.ExportError, RuntimeError, OSError, KeyError, ValueError) as exc:
        _kill_and_remove(tmux, room)
        print(f"clean_room: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        _kill_and_remove(tmux, room)
        raise
    if problems:
        _kill_and_remove(tmux, room)
        for problem in problems:
            print(problem, file=sys.stderr)
        return EXIT_REFUSED
    print(f"room: {room}")
    print(f"candidate version: {meta['version']}")
    print(f"attach: TMUX= tmux -S {room / 'tmux.sock'} attach -t {SESSION}")  # TMUX= lets it run inside tmux
    print(f"close: uv run --script tools/clean_room.py close {room}")
    return EXIT_OK


def close_room(room: Path) -> int:
    temp_root = Path(tempfile.gettempdir())
    if not is_own_room(room, temp_root):
        print("That folder was not made by this tool, so it was left alone.")
        return EXIT_REFUSED
    tmux = shutil.which("tmux")
    if tmux is not None:
        _tmux(tmux, room, "kill-server")  # fine when no server is running
    remove_room(room, temp_root)
    print(f"removed: {room}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="clean_room.py", description="Open or close a clean room on this Mac.")
    sub = parser.add_subparsers(dest="command", required=True)
    opened = sub.add_parser("open", help="build a room and check it")
    opened.add_argument("--repo", default=".", help="development checkout (default: current directory)")
    closed = sub.add_parser("close", help="delete a room this tool made")
    closed.add_argument("room", help="the room folder that open printed")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if args.command == "open":
        return open_room(Path(args.repo).resolve())
    return close_room(Path(args.room))


if __name__ == "__main__":
    raise SystemExit(main())
