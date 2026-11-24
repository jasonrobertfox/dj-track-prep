#!/usr/bin/env bash
# Install trackprep inside Ubuntu on WSL2. Run it from the cloned repository:
#
#     ./scripts/install_wsl.sh
#
# Safe to run again: every step checks what is already there. It stops at the first error
# and says which step failed. Needs internet this once: it downloads the models so that
# preparing tracks works offline afterwards.
set -euo pipefail
set -o errtrace  # let the ERR trap below see failures inside functions too

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$REPO/.venv/bin/python"
CONFIG="$HOME/.trackprep/config.toml"
BIN_DIR="$HOME/.local/bin"
TORCH_INDEX="https://download.pytorch.org/whl/cpu"
WINDOWS="/mnt/c/Windows/System32"
STRUCTURE_PACKAGE="all-in-one-infer"  # switched to "fallback" below if it cannot be installed

STEP="getting started"
step() {
    STEP="$1"
    echo
    echo "== $1"
}
trap 'echo; echo "Install stopped. This step failed: $STEP."; echo "The lines above say why. Fix that and run this script again; finished steps are skipped."' ERR

LOGIN_PATH_MARKER="# added by the trackprep install"

# True when a login shell started from an empty environment finds command $1. The Windows
# startup task's `wsl.exe -- bash -lc` starts from WSL's default PATH, not from this
# script's, so the check must not inherit PATH (this script puts ~/.local/bin on it).
login_shell_finds() {
    env -i HOME="$HOME" USER="${USER:-$(id -un)}" bash -lc "command -v $1" >/dev/null 2>&1
}

# Make sure a clean login shell finds command $1 in ~/.local/bin. Ubuntu's stock ~/.profile
# already adds ~/.local/bin, but bash reads only the first of ~/.bash_profile, ~/.bash_login
# and ~/.profile that exists, so the PATH line goes into that one. The marker keeps a re-run
# from adding it twice.
ensure_on_login_path() {
    if login_shell_finds "$1"; then
        return 0
    fi
    local login_file="$HOME/.profile" f
    for f in "$HOME/.bash_profile" "$HOME/.bash_login"; do
        if [ -f "$f" ]; then
            login_file="$f"
            break
        fi
    done
    if ! grep -qF "$LOGIN_PATH_MARKER" "$login_file" 2>/dev/null; then
        printf '\n%s\nexport PATH="$HOME/.local/bin:$PATH"\n' "$LOGIN_PATH_MARKER" >> "$login_file"
        echo "Added ~/.local/bin to PATH in $login_file."
    fi
    if ! login_shell_finds "$1"; then
        echo "A login shell still cannot find $1, even with ~/.local/bin added to PATH in"
        echo "$login_file. Something later in your login files must reset PATH; fix that and"
        echo "run this script again."
        return 1
    fi
}

# When this file is sourced (the tests do, to run the functions above), stop here.
[[ "${BASH_SOURCE[0]}" != "$0" ]] && return 0

# -- 1. Check where we are ------------------------------------------------------------------
# The tool reads and writes Windows folders through /mnt/c, so it must run inside WSL.
step "checking this is Ubuntu inside WSL"
if ! grep -qi microsoft /proc/version; then
    echo "This is not WSL. Open the Ubuntu app on Windows and run this script there."
    exit 1
fi
if [ ! -f "$REPO/pyproject.toml" ]; then
    echo "Cannot find the trackprep repository at $REPO."
    exit 1
fi

# -- 2. System packages -----------------------------------------------------------------------
# ffmpeg decodes mp3s for analysis; libchromaprint-tools gives fpcalc, which the optional
# online lookup needs; curl fetches the uv installer. Skipped when all are present, so a
# second run does not ask for the sudo password.
step "installing system packages (ffmpeg, fpcalc, curl)"
PACKAGES=(ffmpeg libchromaprint-tools curl ca-certificates)
MISSING=()
for p in "${PACKAGES[@]}"; do
    dpkg -s "$p" >/dev/null 2>&1 || MISSING+=("$p")
done
if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "Installing ${MISSING[*]} (sudo asks for your Ubuntu password)."
    sudo apt-get update
    sudo apt-get install -y "${MISSING[@]}"
else
    echo "Already installed."
fi

# -- 3. uv ------------------------------------------------------------------------------------
# uv creates the Python environment and installs the tool's packages into it.
step "installing uv"
export PATH="$BIN_DIR:$PATH"
if command -v uv >/dev/null 2>&1; then
    echo "Already installed: $(uv --version)"
else
    curl -LsSf https://astral.sh/uv/install.sh | sh
    uv --version
fi

# -- 4. Python environment and the tool -------------------------------------------------------
# Python 3.11 in $REPO/.venv with exactly the versions pinned in uv.lock (--locked). --inexact
# keeps the model packages added below when this script runs a second time.
step "creating the Python 3.11 environment"
cd "$REPO"
uv sync --locked --inexact --python 3.11

# The model packages, at the versions in uv.lock. torch comes from PyTorch's CPU-only index:
# the laptop is assumed to have no usable graphics card, and the CPU build is far smaller.
step "installing torch (CPU only) and transformers"
CONSTRAINTS="$(mktemp)"
uv export --frozen --extra models --no-hashes --no-emit-project --no-header > "$CONSTRAINTS"
TORCH_SPEC="$(grep -E '^torch==' "$CONSTRAINTS" | cut -d' ' -f1)"
uv pip install --python "$PY" --index-url "$TORCH_INDEX" "$TORCH_SPEC"
uv pip install --python "$PY" --constraints "$CONSTRAINTS" transformers

# The section model (intros, drops, breakdowns). The tool works without it, so a failure
# here does not stop the install: the config gets structure_package = "fallback".
step "installing the section model package (all-in-one-infer)"
if uv pip install --python "$PY" --constraints "$CONSTRAINTS" all-in-one-infer \
        && "$PY" -c "import allin1_infer"; then
    echo "Installed."
else
    STRUCTURE_PACKAGE="fallback"
    echo "The section model package could not be installed (see the lines above)."
    echo "Carrying on without it: the tool will find sections from energy changes alone."
fi
rm -f "$CONSTRAINTS"

# -- 5. Download the models once ----------------------------------------------------------------
# The tool loads the mood model with local_files_only=True and never downloads, so it cannot
# start until the model is in the Hugging Face cache (~/.cache/huggingface). The last line
# loads it exactly the way the tool does, to prove that works.
step "downloading the mood model (laion/larger_clap_music)"
# The trackprep command turns Hugging Face offline when it starts. These downloads do not go
# through it, but a leftover HF_HUB_OFFLINE=1 in the shell would block them, so it is turned
# off here for the two download steps only.
HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 "$PY" - <<'EOF'
from transformers import ClapModel, ClapProcessor

from trackprep.moods import CLAP_MODEL, ClapEmbedder

ClapModel.from_pretrained(CLAP_MODEL)
ClapProcessor.from_pretrained(CLAP_MODEL)
ClapEmbedder()
print("Mood model is in the local cache.")
EOF

# all-in-one-infer downloads two sets of weights the first time it analyzes a track: its
# eight "harmonix-all" checkpoints from Hugging Face (allin1_infer.models.load_pretrained_model)
# and the htdemucs stem-separation model (demucs_infer.pretrained.get_model, cached in
# ~/.cache/demucs-infer). Loading both once here caches them, so prep is offline afterwards.
if [ "$STRUCTURE_PACKAGE" = "all-in-one-infer" ]; then
    step "downloading the section model weights"
    if HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0 "$PY" - <<'EOF'
from allin1_infer.models import load_pretrained_model
from demucs_infer.pretrained import get_model

load_pretrained_model("harmonix-all", device="cpu")
get_model("htdemucs")
print("Section model weights are in the local cache.")
EOF
    then
        :
    else
        STRUCTURE_PACKAGE="fallback"
        echo "The section model weights could not be downloaded (see the lines above)."
        echo "Carrying on without the section model. If this was a network problem, run this"
        echo "script again later and follow what it says about structure_package."
    fi
fi

# -- 6. Settings file ---------------------------------------------------------------------------------
# Written once. An existing file is never overwritten, because it may hold changes made
# after the laptop checklist, so the Windows Music folder is only looked up for a new one.
if [ -f "$CONFIG" ]; then
    step "checking the settings file ($CONFIG)"
    echo "Already exists; left as it is."
    CURRENT="$("$PY" -c 'from trackprep.config import load_settings; print(load_settings().structure_package)')"
    if [ "$CURRENT" != "$STRUCTURE_PACKAGE" ]; then
        echo "Note: it says structure_package = \"$CURRENT\", but this run found \"$STRUCTURE_PACKAGE\" works."
        echo "To change it, edit that line in $CONFIG (nano $CONFIG)."
    fi
else
    # The Windows Music folder, asked from Windows itself, so a Music folder moved elsewhere
    # (OneDrive, another drive) is found. Falls back to %USERPROFILE%\Music. wslpath turns
    # C:\... into /mnt/c/...
    step "finding your Windows Music folder"
    WIN_MUSIC="$(cd /mnt/c && "$WINDOWS/WindowsPowerShell/v1.0/powershell.exe" -NoProfile -NonInteractive \
        -Command "[Environment]::GetFolderPath('MyMusic')" 2>/dev/null | tr -d '\r')" || WIN_MUSIC=""
    if [ -z "$WIN_MUSIC" ]; then
        WIN_PROFILE="$(cd /mnt/c && "$WINDOWS/cmd.exe" /c 'echo %USERPROFILE%' 2>/dev/null | tr -d '\r')"
        WIN_MUSIC="$WIN_PROFILE\\Music"
    fi
    MUSIC="$(wslpath -u "$WIN_MUSIC")"
    if [ ! -d "$MUSIC" ]; then
        echo "Windows says the Music folder is $WIN_MUSIC, but $MUSIC does not exist."
        false
    fi
    echo "Music folder: $MUSIC"
    step "writing the settings file ($CONFIG)"
    "$PY" - "$CONFIG" "$MUSIC/TrackPrep" "$STRUCTURE_PACKAGE" <<'EOF'
import json
import sys
from pathlib import Path

path, root, structure = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(f"""\
# trackprep settings, written by scripts/install_wsl.sh. Edit with: nano ~/.trackprep/config.toml
# The tool reads this when it starts: restart it (or the laptop) after a change.

# The folder holding Inbox, Set Bucket, Originals and Needs attention.
root = {json.dumps(root)}

# How Serato finds new tracks: "folder" (Serato watches the Set Bucket folder) or "crate"
# (the tool adds each track to a Serato crate named Set Bucket). Laptop checklist items 7 and 8.
setbucket_mode = "folder"

# What finds intros, drops and breakdowns: "all-in-one-infer", "allin1", or "fallback"
# (energy changes only, no model). Laptop checklist item 9.
structure_package = {json.dumps(structure)}

# Optional online title lookup. Off until you add a free AcoustID key (see README.md):
# acoustid_key = "your key here"
""", encoding="utf-8")
print("Written.")
EOF
fi

# Create the four folders through the tool's own settings code, which also proves the file reads.
step "creating the four folders"
"$PY" - <<'EOF'
from trackprep.config import load_settings

settings = load_settings()
settings.ensure_folders()
for folder in (settings.inbox, settings.set_bucket, settings.originals, settings.needs_attention):
    print(folder)
EOF

# -- 7. The trackprep command -----------------------------------------------------------------------
# The Windows startup task runs `bash -lc "trackprep run"`, a login shell, so the command
# must be on the PATH a login shell sets up (see ensure_on_login_path at the top).
step "putting the trackprep command on the PATH"
mkdir -p "$BIN_DIR"
ln -sfn "$REPO/.venv/bin/trackprep" "$BIN_DIR/trackprep"
ensure_on_login_path trackprep
env -i HOME="$HOME" USER="${USER:-$(id -un)}" bash -lc 'trackprep --help' >/dev/null
echo "trackprep is at $(env -i HOME="$HOME" USER="${USER:-$(id -un)}" bash -lc 'command -v trackprep')"

# -- Done -------------------------------------------------------------------------------------------
STEP="printing the next steps"
PS1_WIN="$(wslpath -w "$REPO/scripts/register_startup.ps1")"
DISTRO="${WSL_DISTRO_NAME:-Ubuntu-24.04}"
echo
echo "Install finished. Section model: $STRUCTURE_PACKAGE."
echo
echo "Next:"
echo "  1. On Windows, open PowerShell as administrator (right-click Start, Terminal (Admin)) and run:"
echo "       powershell -ExecutionPolicy Bypass -File \"$PS1_WIN\" -Distro $DISTRO"
echo "  2. Open the laptop checklist and work through it:"
echo "       $(wslpath -w "$REPO/docs/laptop-checklist.md")"
