"""The install scripts, README and laptop checklist: checks that can run without Windows."""
import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
INSTALL_SH = REPO / "scripts" / "install_wsl.sh"
STARTUP_PS1 = REPO / "scripts" / "register_startup.ps1"
README = REPO / "README.md"
CHECKLIST = REPO / "docs" / "laptop-checklist.md"
PIPELINE = REPO / "src" / "trackprep" / "pipeline.py"

# Every file Task 13 created.
CREATED = [
    INSTALL_SH, STARTUP_PS1, README, CHECKLIST,
    REPO / "scripts" / "check" / "write_test_cues.py",
    REPO / "scripts" / "check" / "read_cues.py",
    REPO / "scripts" / "check" / "dump_serato_frames.py",
    REPO / "tests" / "test_check_scripts.py",
    Path(__file__),
]
LAPTOP_ITEMS = 20  # items in the build's list of things only the laptop can verify
EM_DASH = chr(0x2014)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not on PATH")
def test_install_script_parses():
    done = subprocess.run(["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_install_script_is_executable_and_strict():
    assert os.access(INSTALL_SH, os.X_OK)
    text = INSTALL_SH.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text


@pytest.mark.parametrize("path", [INSTALL_SH, STARTUP_PS1], ids=lambda p: p.name)
def test_scripts_are_plain_ascii(path):
    """Windows PowerShell 5.1 reads a file without a byte-order mark as ANSI, so anything
    outside ASCII would be garbled there; the shell script is held to the same rule."""
    path.read_bytes().decode("ascii")


@pytest.mark.parametrize("path", CREATED, ids=lambda p: p.name)
def test_no_em_dash(path):
    assert EM_DASH not in path.read_text(encoding="utf-8")


def _reason_constants() -> dict[str, str]:
    """The module-level strings pipeline.py passes to `_Park(...)` or `self._park(...)`."""
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    strings = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (
                (isinstance(node.func, ast.Name) and node.func.id == "_Park")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "_park")):
            for arg in node.args:
                used |= {n.id for n in ast.walk(arg) if isinstance(n, ast.Name) and n.id in strings}
    return {name: strings[name] for name in sorted(used)}


def _step_names() -> list[str]:
    """The `step = "..."` names that fill FAILED's `{what}`."""
    tree = ast.parse(PIPELINE.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "step"):
            continue
        value = node.value
        if isinstance(value, ast.Call) and value.args:  # step = self._at("audio analysis")
            value = value.args[0]
        if isinstance(value, ast.Constant):
            names.add(value.value)
    return sorted(names)


def test_reason_finder_sees_every_reason():
    assert set(_reason_constants()) == {"NOT_AN_MP3", "NOT_AUDIO", "IN_USE",
                                        "ALREADY_PROCESSED", "FAILED"}
    assert "audio analysis" in _step_names()


@pytest.mark.parametrize("name, reason", list(_reason_constants().items()))
def test_readme_explains_every_needs_attention_reason(name, reason):
    """Each reason appears in README.md as written, a `{placeholder}` standing for any text."""
    parts = re.split(r"\{\w+\}", reason)
    pattern = ".+?".join(re.escape(p) for p in parts)
    assert re.search(pattern, README.read_text(encoding="utf-8")), f"{name}: {reason!r}"


@pytest.mark.parametrize("step", _step_names())
def test_readme_names_every_step_a_failure_can_name(step):
    assert f"`{step}`" in README.read_text(encoding="utf-8")


def test_checklist_covers_every_laptop_item_with_a_tick_box_and_an_observation_line():
    text = CHECKLIST.read_text(encoding="utf-8")
    for n in range(1, LAPTOP_ITEMS + 1):
        match = re.search(rf"^- \[ \] \*\*{n}\.", text, re.MULTILINE)
        assert match, f"item {n} has no tick box"
        rest = text[match.end():]
        following = re.search(r"^- \[ \] \*\*\d+\.", rest, re.MULTILINE)
        body = rest[:following.start()] if following else rest
        assert "Observed:" in body, f"item {n} has no line for what was observed"
    assert not re.search(rf"^- \[ \] \*\*{LAPTOP_ITEMS + 1}\.", text, re.MULTILINE)


def test_readme_is_short():
    # 280 since the overview and its screenshots went in at the top (2026-12-03).
    assert len(README.read_text(encoding="utf-8").splitlines()) <= 280


# -- the login-PATH step of install_wsl.sh, run for real against a temporary HOME -----------

# The part of Ubuntu's stock ~/.profile (/etc/skel/.profile) that puts ~/.local/bin on PATH.
STOCK_PROFILE = """\
if [ -d "$HOME/.local/bin" ] ; then
    PATH="$HOME/.local/bin:$PATH"
fi
"""
MARKER = "# added by the trackprep install"


@pytest.fixture
def login_home(tmp_path):
    """A HOME with ~/.local/bin/trackprep (a stand-in that prints "ok")."""
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    fake = bin_dir / "trackprep"
    fake.write_text("#!/bin/sh\necho ok\n")
    fake.chmod(0o755)
    return home


def _ensure_on_login_path(home: Path) -> subprocess.CompletedProcess:
    """Source the install script and run only its login-PATH function. PATH already holds
    ~/.local/bin, as it does in the install script itself, so a check that inherited it
    would pass whatever the login files say."""
    env = {"HOME": str(home), "USER": "tester",
           "PATH": f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin"}
    return subprocess.run(
        ["bash", "-c", 'source "$1" && ensure_on_login_path trackprep', "_", str(INSTALL_SH)],
        env=env, capture_output=True, text=True)


def _clean_login_shell_finds_trackprep(home: Path) -> bool:
    """What the startup task's `wsl.exe -- bash -lc` sees: a login shell from a bare environment."""
    done = subprocess.run(["env", "-i", f"HOME={home}", "USER=tester", "bash", "-lc", "trackprep"],
                          capture_output=True, text=True)
    return done.returncode == 0 and done.stdout.strip() == "ok"


def _marker_count(home: Path) -> int:
    return sum(p.read_text().count(MARKER) for p in home.iterdir() if p.is_file())


pytestmark_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash not on PATH")


@pytestmark_bash
def test_login_path_with_stock_profile_adds_nothing(login_home):
    (login_home / ".profile").write_text(STOCK_PROFILE)
    done = _ensure_on_login_path(login_home)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _clean_login_shell_finds_trackprep(login_home)
    assert _marker_count(login_home) == 0


@pytestmark_bash
def test_login_path_with_bash_profile_adds_the_line_once_where_bash_reads_it(login_home):
    (login_home / ".profile").write_text(STOCK_PROFILE)
    (login_home / ".bash_profile").write_text("# hides ~/.profile from login shells\n")
    assert not _clean_login_shell_finds_trackprep(login_home)

    for _ in range(2):
        done = _ensure_on_login_path(login_home)
        assert done.returncode == 0, done.stdout + done.stderr
    assert _clean_login_shell_finds_trackprep(login_home)
    assert (login_home / ".bash_profile").read_text().count(MARKER) == 1
    assert _marker_count(login_home) == 1


@pytestmark_bash
def test_login_path_with_no_login_files_writes_profile(login_home):
    done = _ensure_on_login_path(login_home)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _clean_login_shell_finds_trackprep(login_home)
    assert (login_home / ".profile").read_text().count(MARKER) == 1


@pytestmark_bash
def test_login_path_stops_with_a_plain_message_when_it_cannot_fix_it(login_home):
    # A ~/.bash_profile that empties PATH after anything the install adds.
    (login_home / ".bash_profile").write_text("true\n")
    (login_home / ".bash_login").write_text("")
    hostile = login_home / ".bash_profile"
    done = _ensure_on_login_path(login_home)
    assert done.returncode == 0  # the line was added and works
    hostile.write_text(hostile.read_text() + 'PATH=/usr/bin:/bin\n')
    done = _ensure_on_login_path(login_home)
    assert done.returncode != 0
    assert "trackprep" in done.stdout and "PATH" in done.stdout
    assert "Traceback" not in done.stdout


def test_music_folder_is_looked_up_only_when_a_new_settings_file_is_written():
    text = INSTALL_SH.read_text(encoding="utf-8")
    exists_check = text.index('if [ -f "$CONFIG" ]')
    else_branch = text.index("\nelse\n", exists_check)
    end = text.index("\nfi\n", else_branch)
    lookup = text.index("GetFolderPath('MyMusic')")
    assert else_branch < lookup < end
