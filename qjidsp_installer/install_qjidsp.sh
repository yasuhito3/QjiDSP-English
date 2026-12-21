#!/bin/bash
# =============================================================
#  QjiDSP Installer v2 (English)
#  3D spatial audio extension for Qji, powered by CamillaDSP
#  (eight spatial soundfields, v1-v8, plus sound-field presets)
#  This installs the full Qji app + DSP files together into ~/qji/
# =============================================================

# --- If not already running in a terminal, relaunch in one ---
if [ -z "$TERM" ] || [ "$TERM" = "dumb" ]; then
    INSTALLER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    for term in xfce4-terminal lxterminal mate-terminal xterm gnome-terminal konsole qterminal; do
        if command -v "$term" &>/dev/null; then
            case "$term" in
                xfce4-terminal) exec "$term" --disable-server -T "QjiDSP Installer" -e "bash $0" ;;
                lxterminal)     exec "$term" --title "QjiDSP Installer" -e "bash $0" ;;
                mate-terminal)  exec "$term" --title "QjiDSP Installer" -e "bash $0" ;;
                gnome-terminal) exec "$term" --title "QjiDSP Installer" -- bash "$0" ;;
                konsole)        exec "$term" --title "QjiDSP Installer" -e "bash $0" ;;
                qterminal)      exec "$term" -e "bash $0" ;;
                xterm)          exec "$term" -fa "Monospace" -fs 12 -title "QjiDSP Installer" -geometry 90x40 -e bash "$0" ;;
            esac
        fi
    done
fi

set -e
trap 'ec=$?; echo ""; echo "----------------------------------------"; echo "An error occurred (exit code: $ec)."; echo "Please check the log above."; echo "----------------------------------------"; read -rp "Press Enter to close..." _; exit 1' ERR

# ~/qji/ is the standard layout for the GitHub distribution
QJI_DIR="$HOME/qji"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="$HOME/qjidsp_install_debug.log"
exec > >(tee "$LOG_FILE") 2>&1

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
RESET='\033[0m'

banner() {
    clear
    echo -e "${CYAN}${BOLD}"
    echo "  ╔══════════════════════════════════════════╗"
    echo "  ║          🎛️  QjiDSP Installer             ║"
    echo "  ║  3D Spatial Audio for Qji (presets v1-v8) ║"
    echo "  ╚══════════════════════════════════════════╝"
    echo -e "${RESET}"
}

step() { echo -e "\n${CYAN}▶ $1${RESET}"; }
ok()   { echo -e "  ${GREEN}✓ $1${RESET}"; }
warn() { echo -e "  ${YELLOW}⚠  $1${RESET}"; }
err()  { echo -e "  ${RED}✗ $1${RESET}"; }

banner

# -------------------------------------------------------------
# Step 0: Confirm install destination
# -------------------------------------------------------------
step "Checking install destination"
if [ ! -d "$QJI_DIR" ]; then
    warn "$QJI_DIR does not exist yet. It will be created."
    mkdir -p "$QJI_DIR"
elif [ -f "$QJI_DIR/qji.py" ]; then
    ok "Existing Qji installation detected: $QJI_DIR"
else
    ok "Found $QJI_DIR (this will be a fresh install)"
fi

echo ""
echo -e "${BOLD}Install destination: ${QJI_DIR}${RESET}"
echo "This script will:"
echo "  1. Install required system packages"
echo "  2. Install/update Python libraries and yt-dlp[default] (required for YouTube Music playback)"
echo "  3. Install CamillaDSP"
echo "  4. Install deno (used to stabilize YouTube Music playback)"
echo "  5. Set up the virtual sound card (snd-aloop)"
echo "  6. Place the full Qji app + DSP files (soundfields v1-v8, sound-field presets), Sonia Intelligence and the QjiDSP Control GUI into ${QJI_DIR}/"
echo "  7. Update existing files to the DSP-enabled version (old versions are auto-backed up)"
echo "  8. Set up the USB output digital-noise mitigation (USB-Noise-Guard) (optional, needs root)"
echo "  9. Create a \"QjiDSP Control\" icon on the desktop"
echo ""
read -rp "Continue? [Y/n] " answer
case "$answer" in
    [nN]*) echo "Installation cancelled."; exit 0 ;;
esac

# -------------------------------------------------------------
# Step 1: Install required packages
# -------------------------------------------------------------
step "Installing required packages"

if command -v apt >/dev/null 2>&1; then
    sudo apt update
    sudo apt install -y ffmpeg alsa-utils libportaudio2 feh imagemagick sox python3-pip python3-dev python3-tk wget curl unzip git
elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y ffmpeg alsa-utils portaudio feh ImageMagick sox python3-pip python3-devel python3-tkinter wget curl unzip git
else
    warn "Unsupported package manager."
    echo "   Please install ffmpeg, alsa-utils, feh, imagemagick, sox, python3-pip, python3-dev, wget, curl, unzip, and git manually."
fi
ok "Base packages confirmed"

# -------------------------------------------------------------
# Step 2: Install/update Python libraries and yt-dlp
# -------------------------------------------------------------
step "Installing/updating Python libraries and yt-dlp"

# Note: rather than "try with --break-system-packages, and on any
# failure silently retry without the flag", which hides the real
# error behind a generic PEP668 message on the fallback attempt,
# we detect once whether pip supports the flag and then run once,
# with errors left visible.
PIP_FLAGS=""
if pip install --help 2>/dev/null | grep -q -- "--break-system-packages"; then
    PIP_FLAGS="--break-system-packages"
fi

pip install $PIP_FLAGS soundfile scipy mutagen pillow qrcode
pip install $PIP_FLAGS "git+https://github.com/HEnquist/pycamilladsp.git"
ok "soundfile / scipy / mutagen / pillow / qrcode / pycamilladsp installed"

# Note: install yt-dlp as "yt-dlp[default]". The [default] extra also installs
# yt-dlp-ejs, which is needed to solve YouTube's signature challenges. Without
# it, after YouTube's recent changes you get "403" errors or only m4a formats
# and playback fails. (The JavaScript runtime, deno, is installed in Step 4.)
YTDLP_SPEC="yt-dlp[default]"

# Make the yt-dlp that pip put in ~/.local/bin visible inside this script.
# (On a fresh OS ~/.local/bin does not exist yet and is not on PATH, so yt-dlp was
#  wrongly reported as "not found", the script fell through to a system-wide sudo
#  update, and that collided with the apt-installed certifi and aborted.)
export PATH="$HOME/.local/bin:$PATH"
hash -r
if ! grep -qs 'HOME/.local/bin' "$HOME/.bashrc"; then
    printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$HOME/.bashrc"
fi

# First attempt: user-level update (no sudo)
if ! pip install -U $PIP_FLAGS "$YTDLP_SPEC"; then
    warn "User-level yt-dlp update failed. Retrying with sudo."
    sudo pip3 install --upgrade --ignore-installed $PIP_FLAGS "$YTDLP_SPEC"
fi

# Note: on some machines an older yt-dlp that was installed earlier with sudo
# (or via apt) is still sitting in /usr/local/bin or /usr/bin and takes
# priority over the user-level update above (~/.local/bin). Qji calls whichever
# yt-dlp comes first on PATH, so check that the version installed via pip and
# the version actually being called are the same.
PIP_YTDLP_VER="$(python3 -c 'import yt_dlp.version as v; print(v.__version__)' 2>/dev/null || true)"
PATH_YTDLP_VER="$(yt-dlp --version 2>/dev/null || true)"

if [ -n "$PIP_YTDLP_VER" ] && [ "$PIP_YTDLP_VER" != "$PATH_YTDLP_VER" ]; then
    warn "The yt-dlp on your PATH (${PATH_YTDLP_VER:-not found}) differs from the version installed via pip (${PIP_YTDLP_VER})."
    warn "An older copy may be taking priority, so updating system-wide with sudo."
    sudo pip3 install --upgrade --ignore-installed $PIP_FLAGS "$YTDLP_SPEC" || warn "System-wide yt-dlp update failed; continuing."
    hash -r
    PIP_YTDLP_VER="$(python3 -c 'import yt_dlp.version as v; print(v.__version__)' 2>/dev/null || true)"
    PATH_YTDLP_VER="$(yt-dlp --version 2>/dev/null || true)"
    if [ -n "$PIP_YTDLP_VER" ] && [ "$PIP_YTDLP_VER" != "$PATH_YTDLP_VER" ]; then
        warn "The versions still differ. Check which yt-dlp is being called with:"
        warn "  which -a yt-dlp"
        warn "  (an old apt-installed copy can be removed with 'sudo apt remove yt-dlp')"
    fi
fi

if python3 -c 'import yt_dlp' >/dev/null 2>&1 && ! python3 -c 'import yt_dlp_ejs' >/dev/null 2>&1; then
    warn "yt-dlp-ejs was not found. Please run: pip install -U \"yt-dlp[default]\" $PIP_FLAGS"
fi
ok "yt-dlp updated to the latest version: ${PATH_YTDLP_VER:-(will be verified later)}"

# -------------------------------------------------------------
# Step 3: Install CamillaDSP
# -------------------------------------------------------------
step "Installing CamillaDSP"

if command -v camilladsp >/dev/null 2>&1; then
    ok "CamillaDSP is already installed: $(camilladsp --version)"
else
    ARCH=$(uname -m)
    case "$ARCH" in
        x86_64)  CDSP_ASSET="camilladsp-linux-amd64.tar.gz" ;;
        aarch64) CDSP_ASSET="camilladsp-linux-aarch64.tar.gz" ;;
        armv7l)  CDSP_ASSET="camilladsp-linux-armv7.tar.gz" ;;
        *)
            err "Unsupported architecture: $ARCH"
            echo "   Please download manually from https://github.com/HEnquist/camilladsp/releases"
            exit 1
            ;;
    esac
    echo "  Architecture: $ARCH → $CDSP_ASSET"
    TMP_DIR=$(mktemp -d)
    cd "$TMP_DIR"
    wget "https://github.com/HEnquist/camilladsp/releases/latest/download/${CDSP_ASSET}"
    tar xzf "$CDSP_ASSET"
    sudo mv camilladsp /usr/local/bin/
    cd - > /dev/null
    rm -rf "$TMP_DIR"
    ok "CamillaDSP installed: $(camilladsp --version)"
fi

# -------------------------------------------------------------
# Step 4: Install deno (helps yt-dlp with YouTube Music)
# -------------------------------------------------------------
step "Installing deno (stabilizes YouTube Music playback)"

if command -v deno >/dev/null 2>&1; then
    ok "deno is already installed: $(deno --version | head -n1)"
else
    curl -fsSL https://deno.land/install.sh | sh
    ok "deno installed"
fi

# Add to PATH via ~/.bashrc if not already present
DENO_ENV_MARK="# added by QjiDSP installer (deno)"
if ! grep -qs "$DENO_ENV_MARK" "$HOME/.bashrc" 2>/dev/null; then
    {
        echo ""
        echo "$DENO_ENV_MARK"
        echo 'export DENO_INSTALL="$HOME/.deno"'
        echo 'export PATH="$DENO_INSTALL/bin:$PATH"'
    } >> "$HOME/.bashrc"
    ok "Added deno's PATH setting to ~/.bashrc (takes effect in new terminals)"
else
    ok "~/.bashrc already has deno's PATH setting"
fi
# Also make it available for the rest of this install run
export DENO_INSTALL="$HOME/.deno"
export PATH="$DENO_INSTALL/bin:$PATH"

if command -v deno >/dev/null 2>&1; then
    ok "deno check OK: $(deno --version | head -n1)"
    # Note: yt-dlp's YouTube signature solver (yt-dlp-ejs) needs deno 2.3 or later.
    # If an older deno was already installed, the "already installed" branch above
    # skips it, so warn here.
    DENO_VER="$(deno --version | head -n1 | awk '{print $2}')"
    DENO_MAJOR="${DENO_VER%%.*}"
    DENO_REST="${DENO_VER#*.}"
    DENO_MINOR="${DENO_REST%%.*}"
    if [[ "$DENO_MAJOR" =~ ^[0-9]+$ && "$DENO_MINOR" =~ ^[0-9]+$ ]]; then
        if [ "$DENO_MAJOR" -lt 2 ] || { [ "$DENO_MAJOR" -eq 2 ] && [ "$DENO_MINOR" -lt 3 ]; }; then
            warn "deno ${DENO_VER} is too old; YouTube playback needs 2.3 or later."
            warn "  Please update it with: deno upgrade"
        fi
    fi
else
    warn "deno command not found. Please try again after restarting your terminal."
fi

# -------------------------------------------------------------
# Step 5: Set up the virtual sound card (snd-aloop)
# -------------------------------------------------------------
step "Setting up the virtual sound card (snd-aloop)"

echo "snd-aloop" | sudo tee /etc/modules-load.d/snd-aloop.conf > /dev/null
sudo modprobe snd-aloop 2>/dev/null || true

if aplay -L 2>/dev/null | grep -qi loopback; then
    ok "Loopback device confirmed"
else
    warn "Loopback device not found. Please check again after rebooting."
fi

# -------------------------------------------------------------
# Step 6: Place files (all unified under ~/qji/)
# -------------------------------------------------------------
step "Placing the Qji app + QjiDSP files (under ${QJI_DIR}/)"

mkdir -p "$QJI_DIR/camilladsp_test"
for v in 1 2 3 4 5 6 7 8; do
    mkdir -p "$QJI_DIR/qjidsp_backup_v${v}"
done

# IR file, wobble scripts, watchdog
cp "$SCRIPT_DIR/Musikvereinsaal_48k_tail.wav" "$QJI_DIR/camilladsp_test/"
cp "$SCRIPT_DIR/wobble_v1.py" "$QJI_DIR/camilladsp_test/"
cp "$SCRIPT_DIR/wobble_v2.py" "$QJI_DIR/camilladsp_test/"
cp "$SCRIPT_DIR/wobble_v3_static.py" "$QJI_DIR/camilladsp_test/"
cp "$SCRIPT_DIR/wobble_v4.py" "$QJI_DIR/camilladsp_test/"
cp "$SCRIPT_DIR/wobble_v5.py" "$QJI_DIR/camilladsp_test/"
# qji.py looks for "wobble_v5_harmonics_hp.py" (preset v6, headphone
# harmonics mode), so the distributed file is placed under that name too.
cp "$SCRIPT_DIR/wobble_v5_harmonics.py" "$QJI_DIR/camilladsp_test/wobble_v5_harmonics_hp.py"
cp "$SCRIPT_DIR/cdsp_watchdog.py" "$QJI_DIR/camilladsp_test/cdsp_watchdog.py"
ok "IR / wobble / watchdog files placed"

# Soundfield v7 (Harmonic Hall mode) / v8 (Tangible Hall) and the sound-field presets (the [e] key during playback).
#   wobble_v7.py / wobble_v8.py import qji_field_ctl.py from "their own folder" for the
#   wobble and volume-link, so qji_field_ctl.py must always be placed in camilladsp_test/
#   (the Qji app reads it from there too).
#   The distributed file name is qji_field_ctl.py, but qji_field_ctl_en.py is also accepted.
cp "$SCRIPT_DIR/wobble_v7.py" "$QJI_DIR/camilladsp_test/"
cp "$SCRIPT_DIR/wobble_v8.py" "$QJI_DIR/camilladsp_test/"
FIELD_SRC=""
for _cand in qji_field_ctl.py qji_field_ctl_en.py; do
    if [ -f "$SCRIPT_DIR/$_cand" ]; then FIELD_SRC="$SCRIPT_DIR/$_cand"; break; fi
done
if [ -n "$FIELD_SRC" ]; then
    FIELD_DST="$QJI_DIR/camilladsp_test/qji_field_ctl.py"
    if [ -f "$FIELD_DST" ] && ! cmp -s "$FIELD_SRC" "$FIELD_DST"; then
        cp "$FIELD_DST" "${FIELD_DST}.bak_$(date +%Y%m%d_%H%M%S)"
        ok "Backed up the existing qji_field_ctl.py"
    fi
    cp "$FIELD_SRC" "$FIELD_DST"
    ok "Sound-field presets (qji_field_ctl.py) and wobble_v7/v8 placed"
else
    warn "qji_field_ctl.py was not found in the bundled package. The sound-field presets ([e] key) and the v7/v8 wobble will not be available."
fi

# YAML files: convert the IR (wav) file path to the home-directory-independent
# {HOME} placeholder before placing it (qji.py expands {HOME} to the real
# home path at startup).
# Note: the v5/v6 YAML files had CRLF line endings mixed in, so normalize to LF too.
for v in 1 2 3 4 5 6 7 8; do
    sed -E 's#/home/[^/"]+/camilladsp_test#{HOME}/camilladsp_test#g' \
        "$SCRIPT_DIR/spatial_final_v${v}.yml" | tr -d '\r' \
        > "$QJI_DIR/qjidsp_backup_v${v}/spatial_final.yml"
done
ok "DSP config files (v1-v8) placed"

# --- Qji app modules (existing files are backed up with a timestamp before being overwritten) ---
backup_and_install() {
    local fname="$1"
    if [ ! -f "$SCRIPT_DIR/$fname" ]; then
        warn "$fname was not found in the bundled package. Skipping."
        return
    fi
    if [ -f "$QJI_DIR/$fname" ]; then
        local backup_name="${fname}.bak_before_dsp_$(date +%Y%m%d_%H%M%S)"
        cp "$QJI_DIR/$fname" "$QJI_DIR/$backup_name"
        ok "Backed up existing $fname as: $backup_name"
    fi
    cp "$SCRIPT_DIR/$fname" "$QJI_DIR/$fname"
    ok "$fname updated"
}

backup_and_install "qji.py"
backup_and_install "qji_qobuzdsp.py"
backup_and_install "qji_qobuz_browser.py"
backup_and_install "qji_soundcloud.py"
backup_and_install "qji_soundcloud_browser.py"
backup_and_install "qji_ytmusic.py"
backup_and_install "qji_ytmusic_browser.py"
backup_and_install "usb_noise_guard.py"
backup_and_install "install_usb_audio_optimize.sh"
backup_and_install "usb_noise_guard.py"
backup_and_install "qji_gui.py"

# --- Sonia Intelligence (genre-adaptive EQ, acoustic spaces, presets) ---
# qji.py loads sonia_intelligence/ from the same folder as itself.
# Personal learning data (under ~/.config/sonia/) is not touched here.
if [ -d "$SCRIPT_DIR/sonia_intelligence" ]; then
    if [ -d "$QJI_DIR/sonia_intelligence" ]; then
        SI_BACKUP="$QJI_DIR/sonia_intelligence.bak_$(date +%Y%m%d_%H%M%S)"
        cp -a "$QJI_DIR/sonia_intelligence" "$SI_BACKUP"
        ok "Backed up the existing sonia_intelligence: $SI_BACKUP"
    fi
    mkdir -p "$QJI_DIR/sonia_intelligence"
    cp "$SCRIPT_DIR"/sonia_intelligence/*.py "$QJI_DIR/sonia_intelligence/"
    ok "Installed Sonia Intelligence: $QJI_DIR/sonia_intelligence"
else
    warn "The sonia_intelligence folder was not found in the package. Genre-adaptive EQ (SI) will be disabled."
fi

# Stale bytecode cache can prevent changes from taking effect
if [ -d "$QJI_DIR/__pycache__" ]; then
    rm -rf "$QJI_DIR/__pycache__"
    ok "Removed stale Python cache (__pycache__)"
fi

# Safety net: fix up old-style import names if they're still present
if grep -q "^import qji_qobuz$" "$QJI_DIR/qji.py"; then
    sed -i "s/^import qji_qobuz\$/import qji_qobuzdsp as qji_qobuz/" "$QJI_DIR/qji.py"
    ok "Updated qji.py's import statement for qji_qobuzdsp"
fi
if grep -q "modules.get('qji_qobuz')" "$QJI_DIR/qji.py"; then
    sed -i "s/modules.get('qji_qobuz')/modules.get('qji_qobuzdsp')/g" "$QJI_DIR/qji.py"
    ok "Updated qji.py's sys.modules reference for qji_qobuzdsp"
fi

# qji.py builds its DSP-related paths (under camilladsp_test/ and
# qjidsp_backup_vN/) straight from os.path.expanduser("~"), so when
# everything is unified under ~/qji/ we need to insert "qji/" into
# those paths. This covers soundfields v1-v8, wobble scripts, and the watchdog.
python3 - "$QJI_DIR" << 'PYEOF'
import sys
qji_dir = sys.argv[1]
path = f"{qji_dir}/qji.py"
with open(path, "r") as f:
    content = f.read()

before_camilladsp = content.count("{_HOME}/camilladsp_test/")
before_backup = content.count("{_HOME}/qjidsp_backup_v")

content = content.replace("{_HOME}/camilladsp_test/", "{_HOME}/qji/camilladsp_test/")
content = content.replace("{_HOME}/qjidsp_backup_v", "{_HOME}/qji/qjidsp_backup_v")

# The {HOME} placeholder inside the YAML content itself (used for the IR/wav
# path) is expanded through a separate mechanism (.replace('{HOME}', _HOME)),
# so it needs "qji/" added separately. Missing this causes the Conv filter's
# wav file to fail with "No such file or directory".
old_yml_replace = "_yml_content.replace('{HOME}', _HOME)"
new_yml_replace = "_yml_content.replace('{HOME}', _HOME + '/qji')"
yml_replace_count = content.count(old_yml_replace)
content = content.replace(old_yml_replace, new_yml_replace)

with open(path, "w") as f:
    f.write(content)

print(f"  Unified qji.py's DSP paths under ~/qji/ "
      f"(camilladsp_test-style: {before_camilladsp} / qjidsp_backup_v-style: {before_backup} / "
      f"yml {{HOME}} expansion: {yml_replace_count})")
if yml_replace_count == 0:
    print("  ⚠ Could not find the yml {HOME} expansion line. qji.py's implementation may have changed.")
PYEOF

# cdsp_watchdog.py independently builds its own path from
# os.path.expanduser("~") too, and needs the same "qji/" fix, or it
# will lose track of the spatial_final.yml it's supposed to watch.
python3 - "$QJI_DIR" << 'PYEOF'
import sys
qji_dir = sys.argv[1]
path = f"{qji_dir}/camilladsp_test/cdsp_watchdog.py"
with open(path, "r") as f:
    content = f.read()
old = 'CDSP_YML = f"{HOME}/camilladsp_test/spatial_final.yml"'
new = 'CDSP_YML = f"{HOME}/qji/camilladsp_test/spatial_final.yml"'
if old in content:
    content = content.replace(old, new)
    with open(path, "w") as f:
        f.write(content)
    print("  Unified cdsp_watchdog.py's path under ~/qji/")
else:
    print("  cdsp_watchdog.py already uses the expected path; no change needed")
PYEOF

ok "File placement and path adjustments complete"

# --- Place VERSION / the update script ---
# update_qjidsp.sh uses this to check the currently installed
# version. Placing it inside ~/qji/ means the update check works
# even if the qjidsp_installer/ folder isn't kept around — just
# "cd ~/qji && bash update_qjidsp.sh".
if [ -f "$SCRIPT_DIR/VERSION" ]; then
    cp "$SCRIPT_DIR/VERSION" "$QJI_DIR/VERSION"
else
    echo "unknown" > "$QJI_DIR/VERSION"
fi
if [ -f "$SCRIPT_DIR/update_qjidsp.sh" ]; then
    cp "$SCRIPT_DIR/update_qjidsp.sh" "$QJI_DIR/update_qjidsp.sh"
    chmod +x "$QJI_DIR/update_qjidsp.sh"
fi

# --- Place the Last.fm API key template ---
# Create your real key file yourself at ~/.config/qji_lastfm.json (the installer never creates or edits it)
if [ -f "$SCRIPT_DIR/config_examples/qji_lastfm.json.example" ]; then
    mkdir -p "$QJI_DIR/config_examples"
    cp "$SCRIPT_DIR/config_examples/qji_lastfm.json.example" "$QJI_DIR/config_examples/"
fi

# --- Create a "QjiDSP Update Checker" desktop icon ---
# Just like the main Qji launcher icon, generate a .desktop file with
# the absolute path baked in, directly on the user's Desktop. Shipping
# a static file with a relative Exec (and copying it as-is) depends on
# the file manager setting its working directory to the file's own
# folder, which isn't consistent across distros/file managers — baking
# in the absolute path we already know at install time avoids that.
UPDATE_DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null)"
[ -z "$UPDATE_DESKTOP_DIR" ] && UPDATE_DESKTOP_DIR="$HOME/Desktop"
mkdir -p "$UPDATE_DESKTOP_DIR"

UPDATE_DESKTOP_FILE="$UPDATE_DESKTOP_DIR/QjiDSP Update Checker.desktop"
cat > "$UPDATE_DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=QjiDSP Update Checker
Name[en]=QjiDSP Update Checker
GenericName=QjiDSP Update Checker
Comment=Checks GitHub for a newer version and updates QjiDSP if available
Exec=bash "${QJI_DIR}/update_qjidsp.sh"
Icon=system-software-update
Terminal=true
StartupNotify=false
Categories=System;Utility;
Keywords=Qji;QjiDSP;CamillaDSP;update;
EOF
chmod +x "$UPDATE_DESKTOP_FILE"
if command -v gio >/dev/null 2>&1; then
    gio set "$UPDATE_DESKTOP_FILE" "metadata::trusted" true >/dev/null 2>&1 || true
fi

ok "Placed VERSION / the update script, and created the \"QjiDSP Update Checker\" desktop icon"

# -------------------------------------------------------------
# Step 7: Set up USB output digital-noise mitigation (USB-Noise-Guard)
# -------------------------------------------------------------
# Disabling USB autosuspend and granting realtime priority both require
# an OS-level, one-time setup (creating a udev rule, granting
# permissions to the `audio` group), which needs root. It auto-detects
# the connected USB DAC, so it needs to run with the DAC plugged in.
# A failure here shouldn't abort the whole install, so the `sudo bash
# ...` result is captured in an `if` so `set -e` doesn't trip on it.
step "Setting up USB output digital-noise mitigation (USB-Noise-Guard)"

if [ -f "$QJI_DIR/install_usb_audio_optimize.sh" ]; then
    chmod +x "$QJI_DIR/install_usb_audio_optimize.sh"
    echo ""
    echo "Mitigating USB output digital noise (disabling USB autosuspend + granting"
    echo "realtime priority) needs a one-time OS-level setup with root privileges"
    echo "(it auto-detects your connected USB DAC and creates a udev rule for it)."
    read -rp "Set this up now? (make sure your USB DAC is connected) [Y/n] " usb_answer
    case "$usb_answer" in
        [nN]*)
            warn "Skipped. You can run it manually later: sudo bash ${QJI_DIR}/install_usb_audio_optimize.sh"
            ;;
        *)
            if sudo bash "$QJI_DIR/install_usb_audio_optimize.sh"; then
                ok "USB-Noise-Guard setup complete (log out and back in once for it to fully take effect)"
            else
                warn "USB-Noise-Guard setup did not complete. Please run it manually later:"
                warn "  sudo bash ${QJI_DIR}/install_usb_audio_optimize.sh"
            fi
            ;;
    esac
else
    warn "install_usb_audio_optimize.sh was not found in the bundled package. Skipping USB-Noise-Guard setup."
fi

# -------------------------------------------------------------
# Step 8b: "QjiDSP Control" (GUI) desktop icon
# -------------------------------------------------------------
step "Creating the \"QjiDSP Control\" (GUI) desktop icon"

if [ -f "$QJI_DIR/qji_gui.py" ]; then
    GUI_DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null)"
    [ -z "$GUI_DESKTOP_DIR" ] && GUI_DESKTOP_DIR="$HOME/Desktop"
    mkdir -p "$GUI_DESKTOP_DIR"

    # Generated with absolute paths, the same way as the main Qji icon and the update-checker icon
    GUI_DESKTOP_FILE="$GUI_DESKTOP_DIR/QjiDSP Control.desktop"
    cat > "$GUI_DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=QjiDSP Control
Name[ja]=QjiDSP コントロール
Name[en]=QjiDSP Control
GenericName=QjiDSP Controller
Comment=Start and operate Qji with buttons (source selection, sound-field switching, filter, volume)
Exec=python3 "${QJI_DIR}/qji_gui.py"
Path=${QJI_DIR}
Icon=multimedia-player
Terminal=false
StartupNotify=false
Categories=AudioVideo;Audio;Player;
Keywords=Qji;QjiDSP;CamillaDSP;control;remote;
EOF
    chmod +x "$GUI_DESKTOP_FILE"
    if command -v gio >/dev/null 2>&1; then
        gio set "$GUI_DESKTOP_FILE" "metadata::trusted" true >/dev/null 2>&1 || true
    fi
    # Also register it in the application menu (continue even if this fails)
    python3 "$QJI_DIR/qji_gui.py" --install-launcher >/dev/null 2>&1 || true
    ok "Created the \"QjiDSP Control\" desktop icon"

    python3 -c "import tkinter" >/dev/null 2>&1 \
        || warn "tkinter was not found. Run: sudo apt install python3-tk (Fedora family: sudo dnf install python3-tkinter)"
    python3 -c "import PIL" >/dev/null 2>&1 \
        || warn "Pillow was not found (needed to show cover art). Run: pip install pillow $PIP_FLAGS"
else
    warn "qji_gui.py was not found, so the QjiDSP Control icon was not created."
fi

# -------------------------------------------------------------
# Step 8: Check the desktop icon
# -------------------------------------------------------------
step "Checking the desktop icon"

DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null)"
[ -z "$DESKTOP_DIR" ] && DESKTOP_DIR="$HOME/Desktop"

if [ -d "$DESKTOP_DIR" ] && ls "$DESKTOP_DIR"/*.desktop >/dev/null 2>&1; then
    ok "Desktop icon found (Qji itself launches: ${QJI_DIR}/qji.py)"
else
    warn "No desktop icon found. Please use the icon created by the main Qji installer."
fi

# -------------------------------------------------------------
# Step 8: Verification
# -------------------------------------------------------------
step "Verification"

for pyfile in camilladsp_test/qji_field_ctl.py camilladsp_test/wobble_v7.py camilladsp_test/wobble_v8.py qji.py qji_qobuzdsp.py qji_qobuz_browser.py qji_soundcloud.py qji_soundcloud_browser.py qji_ytmusic.py qji_ytmusic_browser.py usb_noise_guard.py qji_gui.py sonia_intelligence/profile_db.py sonia_intelligence/filter_builder.py sonia_intelligence/acoustic_spaces.py sonia_intelligence/genre_presets.py sonia_intelligence/feedback_interpreter.py; do
    if [ -f "$QJI_DIR/$pyfile" ]; then
        python3 -c "import ast; ast.parse(open('$QJI_DIR/$pyfile').read())" \
            && ok "$pyfile syntax OK" \
            || warn "$pyfile failed the syntax check"
    fi
done

for v in 1 2 3 4 5 6 7 8; do
    if camilladsp "$QJI_DIR/qjidsp_backup_v${v}/spatial_final.yml" --check >/dev/null 2>&1; then
        ok "spatial_final_v${v}.yml syntax OK"
    else
        warn "spatial_final_v${v}.yml failed the syntax check (this may just be a DAC name mismatch, which is fixed automatically the first time you select your DAC)"
    fi
done

python3 -c "import camilladsp; print('  pycamilladsp check OK')" 2>/dev/null || \
    warn "Failed to import pycamilladsp"

# Check that Sonia Intelligence can be loaded (the same way qji.py loads it)
if python3 - "$QJI_DIR" << 'PYEOF2' 2>/dev/null
import sys, os
sys.path.insert(0, os.path.join(sys.argv[1], "sonia_intelligence"))
from profile_db import SoniaIntelligence
from filter_builder import build_filter_chain
from acoustic_spaces import get_space
PYEOF2
then
    ok "Sonia Intelligence loads correctly"
else
    warn "Could not load Sonia Intelligence (Qji works without SI. Check $QJI_DIR/sonia_intelligence)"
fi

# Soundfields v7/v8 move the Aux faders (Volume filters) during playback.
# With an old CamillaDSP / pycamilladsp, the v7/v8 configs may not load, or the wobble may not move.
# On the CamillaDSP side, passing the syntax check of spatial_final_v7/v8.yml above is enough.
# For pycamilladsp, check that set_volume accepts a fader number (two arguments).
# (If this cannot be determined, nothing is said.)
PYCDSP_RC=0
python3 - << 'PYEOF' 2>/dev/null || PYCDSP_RC=$?
import inspect, sys
try:
    from camilladsp import CamillaClient
    c = CamillaClient("127.0.0.1", 1)
    n = len(inspect.signature(c.volume.set_volume).parameters)
    sys.exit(0 if n >= 2 else 2)
except Exception:
    sys.exit(0)
PYEOF
if [ "$PYCDSP_RC" -eq 2 ]; then
    warn "pycamilladsp may be out of date (it does not support the fader argument needed for the v7/v8 wobble and volume-link)."
    warn "  Update it with: pip install -U \"git+https://github.com/HEnquist/pycamilladsp.git\" $PIP_FLAGS"
fi

command -v yt-dlp >/dev/null 2>&1 && ok "yt-dlp check OK: $(yt-dlp --version)" || warn "yt-dlp not found"
command -v deno >/dev/null 2>&1 && ok "deno check OK: $(deno --version | head -n1)" || warn "deno not found (please restart your terminal and check again)"

# -------------------------------------------------------------
# Done
# -------------------------------------------------------------
echo ""
echo -e "${GREEN}${BOLD}============================================================${RESET}"
echo -e "${GREEN}${BOLD}  🎉 QjiDSP installation complete!${RESET}"
echo -e "${GREEN}${BOLD}============================================================${RESET}"
echo ""
if [ ! -f "$HOME/music_mood_db.json" ]; then
    warn "The music library (database) has not been created yet. Radio, Qobuz, AirPlay and DLNA work as they are."
    warn "To play local music files, run \"Build Music Library\" from the main Qji installation."
fi
echo "  How to launch:"
echo "    Double-click the \"QjiDSP Control\" icon on the desktop to start and operate Qji with buttons."
echo "    (You can still use the Qji icon, or the terminal: cd ${QJI_DIR} && python3 qji.py)"
echo ""
echo "  After launching, select \"Loopback\" as the output device to"
echo "  choose from eight 3D spatial audio modes (v1-v8):"
echo "    1) Rich hall (static)         2) Rich hall (dynamic)"
echo "    3) Natural timbre (static)    4) Natural timbre (dynamic, gentle panning)"
echo "    5) Harmonics mode             6) Harmonics mode (for headphones)"
echo "    7) Harmonic Hall mode         8) Tangible Hall"
echo ""
echo "  During playback, the [e] key opens the sound-field presets (violin beautifully, vocal forward,"
echo "  wobble, volume-link, and more). With soundfields v7 / v8 the wobble and volume-link are active too."
echo ""
echo "  Your DAC (audio interface) can be auto-detected and selected"
echo "  right after choosing a DSP mode."
echo ""
echo "  USB output digital-noise mitigation (USB-Noise-Guard):"
echo "    During playback, use u (toggle both) / k (autosuspend mitigation only) /"
echo "    j (RT-priority mitigation only) / m (show status) for live A/B comparison."
echo "    If you skipped the setup, run it later: sudo bash ${QJI_DIR}/install_usb_audio_optimize.sh"
echo ""
echo "  deno's PATH has been added to ~/.bashrc."
echo "  Open a new terminal, or run 'source ~/.bashrc', for it to take effect."
echo ""
echo "  Checking for updates:"
echo "    double-click the \"QjiDSP Update Checker\" icon on your Desktop"
echo "    (or from the terminal: cd ${QJI_DIR} && bash update_qjidsp.sh)"
echo -e "${GREEN}${BOLD}============================================================${RESET}"
read -rp "Press Enter to close..." _
