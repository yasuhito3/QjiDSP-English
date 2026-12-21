# Qji

A hi-fi music playback system for Linux. In addition to local file playback, it integrates streaming from Qobuz, SoundCloud, and YouTube Music, 3D spatial audio extension via CamillaDSP (soundfields v1-v8 and sound-field presets), genre-adaptive EQ (Sonia Intelligence), automatic distortion mitigation (Auto De-Clip), and USB output digital-noise mitigation.

> Developed and refined for daily use in a personal hi-fi setup (Mark Levinson amplifier, Amanero Combo384 USB DAC, etc.).

> 📌 **Please read this first**: This repository's installer alone installs the whole of Qji, base app included. You do not need to install the original Qji first. **If you install the original Qji afterwards, it may put an older `qji.py` back.** If that happens, simply run this repository's installer again (the older files are backed up automatically).

> 💡 **Before you start**: To play local music files, first install the [base Qji app](https://github.com/yasuhito3/Qji-Network-Audio-Player) and build your music library with "Build Music Library" (then run this repository's installer).
>
> This repository's installer alone is enough to start Qji. Without a music library you can use **radio, Qobuz, SoundCloud, YouTube Music, AirPlay and DLNA** as they are (only local-file playback is unavailable).

---

## Features

- **QjiDSP Control (GUI)**: launch it from the desktop icon and operate source selection, sound-field switching, the filter and the volume with buttons (it can be used together with the terminal keys). See [QjiDSP Control (GUI)](#qjidsp-control-gui)
- **Local playback**: browse by album art, folder playback, search by composer / performer / conductor / genre / mood
- **Streaming**: Qobuz (Hi-Res), SoundCloud (fetched directly through the SoundCloud API), YouTube Music (`yt-dlp` + `ytmusicapi`)
- **3D spatial audio extension (QjiDSP)**: a DSP pipeline through a virtual sound card (ALSA Loopback) powered by CamillaDSP, with eight soundfields:
  1. Rich hall (static) — full EQ chain, calm reverb
  2. Rich hall (dynamic) — full EQ chain, gentle airflow modulation
  3. Natural timbre (static) — simple, emphasizes presence and realism
  4. Natural timbre (dynamic) — simple, with subtle panning
  5. Harmonics mode — violin resonance and shakuhachi-style harmonic emphasis
  6. Harmonics mode (for headphones) — crossfeed processing optimized for headphone listening
  7. Harmonic Hall mode — hall based on Harmonics mode (v5). Not muffled and easy to listen to, with wobble and volume-link
  8. Tangible Hall — hall based on Harmonics mode (v5). Denser reverb with a strong sense of physical presence, with wobble and volume-link
- **Sound-field presets (the `e` key during playback)**: adjust "violin beautifully", "vocal forward", "wider / closer", "wobble", "volume-link" and more on the spot, without stopping the music. Per-track / per-album memory is supported (local playback and Qobuz)
- **Sonia Intelligence (SI)**: automatically adjusts EQ based on the genre currently playing. It is also used for hall (acoustic space) selection (the `h` key) and acoustic presets (the `x` key) (the `sonia_intelligence/` folder is bundled)
- **Auto De-Clip**: detects distortion in real time via ffmpeg's astats/ametadata filters and auto-adjusts gain
- **USB output digital-noise mitigation (USB-Noise-Guard)**: disables USB autosuspend and grants real-time priority. It is applied automatically at startup, and during playback the `u` / `k` / `j` / `m` keys let you toggle it for A/B listening (needs `usb_noise_guard.py`)
- **Seamless cover art**: during folder playback and consecutive Qobuz playback, the cover-art screen is not closed between tracks, so the desktop never flashes into view
- **Voice control (optional)**: offline Japanese speech recognition via Vosk
- **AirPlay / UPnP receiver**: via shairport-sync / gmediarender
- **Named presets**: save and recall volume, audio, and gain presets by name

---

## Requirements

- Linux (tested on Ubuntu / Linux Mint)
- Python 3.10+
- ALSA (uses the `snd-aloop` kernel module)
- ffmpeg
- python3-tk and Pillow (for QjiDSP Control; the installer installs them)
- (Recommended) a USB DAC or similar audio interface. A DAC that supports 48kHz is recommended when using QjiDSP.

---

## Installation

### 0. Install the base Qji app (if you want to play local music)

To play local music files, first install the base Qji app and run "Build Music Library". A library (database) is required.
**The order is: base Qji app -> Build Music Library -> this repository's installer.** The base app's installer may replace files in the same place, so run this repository's installer last (if you already did, just run it again to get back to 2.0.0).

```bash
git clone https://github.com/yasuhito3/Qji-Network-Audio-Player.git
cd Qji-Network-Audio-Player
# follow the base Qji app's own install instructions
```

**If you use only this repository's installer** (no base Qji app and no music library):

Qji starts, and you can use the following as they are. I have confirmed radio, YouTube Music, cover-art display and similar features on a fresh Xubuntu 24.04 and 26.04.

| Works | Does not work (needs the base Qji app's music library) |
|---|---|
| Radio, Qobuz, SoundCloud, YouTube Music, AirPlay, DLNA/UPnP, DSP soundfields (V1-V8), sound-field presets, QjiDSP Control | Playing local music files (choosing by condition, cover-art selection, favorites, etc.) |

If Qji says "The music library (database) has not been created yet. Continue using Qji anyway?", press Enter (Y) to continue. When you start from QjiDSP Control, choose "Yes" in the dialog.

### 1. Get this repository (the QjiDSP extension)

```bash
git clone https://github.com/yasuhito3/QjiDSP-English.git
cd QjiDSP-English/qjidsp_installer
```

> 📦 The installer itself, DSP config files, IR file, etc. are all bundled inside the **`qjidsp_installer/` folder**.
> If you used GitHub's "Download ZIP" option, extract it, go into the resulting folder (something like `QjiDSP-English-main/`),
> and then into `qjidsp_installer/` before continuing to the next step.

### 2. Run the installer

From inside the `qjidsp_installer/` folder, run either of the following:

```bash
bash install_qjidsp.sh
```

Or double-click `QjiDSP Installer.desktop` in your desktop environment.

The installer will:

- Install required packages (ffmpeg, alsa-utils, git, etc.)
- Install/update Python libraries (soundfile, scipy, pycamilladsp) and `yt-dlp[default]` (this includes `yt-dlp-ejs`, which YouTube playback needs; if an older `yt-dlp` is taking priority on your PATH, the installer detects it and updates it system-wide with `sudo`)
- Download CamillaDSP
- Install `deno` (used to solve YouTube's signature challenges; **version 2.3 or later is required**)
- Enable the virtual sound card (`snd-aloop`)
- Place the full app + DSP config files (soundfields v1-v8) + sound-field presets + IR (reverb) file into `~/qji/`

If you already have `~/qji/` installed, any file that gets overwritten is automatically backed up with a timestamp first.

### 3. Launch

Double-click the "**QjiDSP Control**" icon on your desktop to start and operate Qji with buttons ([details](#qjidsp-control-gui)).
You can still launch it from the Qji icon on your desktop as before.

To launch manually from a terminal:

```bash
cd ~/qji && python3 qji.py
```

Selecting "Loopback" as the output device lets you choose from eight soundfields (v1-v8). Selecting any other device gives you direct output, bypassing the DSP.

---

## Updating

Once installed, you don't need to re-download the zip or `git clone` again each time. Just like the main Qji launcher icon, the installer creates a **"QjiDSP Update Checker"** icon directly on your Desktop.

- **From the desktop icon**: double-click the "QjiDSP Update Checker" icon
- **From the terminal**: `cd ~/qji && bash update_qjidsp.sh`

This checks this repository's `VERSION` file, and if a newer version is available, downloads it (after confirmation) and re-runs `install_qjidsp.sh` with the latest files. Any existing files that get overwritten are automatically backed up with a timestamp, per the installer's usual behavior. If you're already on the latest version, it just says so and exits.

This is the same approach used by Qji Peak Monitor's update checker.

---

## QjiDSP Control (GUI)

Starting with 2.0.0, a helper app called "**QjiDSP Control**" (`qji_gui.py`) is bundled so you can start and operate Qji with buttons.
The installer creates a "QjiDSP Control" icon on your desktop. Double-click it to launch.

- The sound is still processed by Qji itself. The control app is a remote that watches Qji's state and sends instructions, so **closing it does not stop playback**.
- The usual terminal key operations keep working. You can use both together.

### Layout

| Tab | What you can do |
|---|---|
| Sources | Random play of all tracks, choose by condition (tempo, composer, performer, conductor, genre, mood), keyword search / multiple conditions / favorites, start Qobuz, AirPlay and DLNA/UPnP |
| Cover-art selection | Pick albums from a grid of cover art and play them. Reserve several albums to play in a row. Play the folder of the current track |
| Radio | Choose, play, switch and stop stations; add and delete your own stations |
| Controls | Next track, stop, back to the menu, filter (the `c` key), re-select the output card (the `X` key), show the cover-art screen again, and more |
| DSP sound field | Switch venues V1-V8, DSP bypass, sound-field presets (the `e` key) |
| Save & memory | Save and remember the current settings |

### Starting it

1. Double-click the "QjiDSP Control" icon on the desktop.
2. At the top, choose the DSP mode, the initial venue (default V8) and the output device, then press "▶ Start Qji".
3. Once Qji has started, the operation tabs become available.

If there is no icon, start it with:

```bash
cd ~/qji && python3 qji_gui.py
```

To redo only the application-menu registration, run `python3 qji_gui.py --install-launcher` (remove it with `--uninstall-launcher`).

### What it needs

`python3-tk` and `Pillow` (for showing cover art). The installer installs them; if they are missing, run:

```bash
sudo apt install python3-tk
pip install pillow --break-system-packages
```

### What is covered

SoundCloud and YouTube Music are not operated from the control app (they are still available from Qji in the terminal as before).
For Qobuz, you choose tracks in the usual browser page, and use the control app for playback, the venue and similar operations.

---

## Soundfields v7 / v8 and sound-field presets (the `e` key)

### Soundfields v7 / v8

| Soundfield | Character |
|---|---|
| 7. Harmonic Hall mode | A hall based on Harmonics mode (v5). EQ-centred with modest reverb. Not muffled and easy to listen to |
| 8. Tangible Hall | A hall based on Harmonics mode (v5). Dense reverb with a strong sense of physical presence |

Both run a "wobble" that slowly moves the amount of hall reverb during playback, and a "volume-link" that adds reverb as the playback level rises (`wobble_v7.py` / `wobble_v8.py`). Switch between soundfields without stopping the music with the `1`-`8` keys during playback, or the `D` key on the home screen.

### Sound-field presets (the `e` key during playback)

Press `e`, then press the next key (within a few seconds, or it is cancelled).

| Key | Meaning |
|---|---|
| `w` / `n` | Wider / closer sound field |
| `o` | Vocal forward |
| `f` / `l` | Wobble / volume-link ON/OFF (v7 and v8 only) |
| `v` `u` `b` `c` `t` `h` `d` `p` `q` | Classical: violin / violin (moist) / oboe / clarinet / flute / horn & brass / cello & low strings / piano / string quartet |
| `a` -> `1`-`8` | Vocal: soprano / alto & mezzo / tenor / baritone / bass / choir / female (jazz & pop) / male (jazz & pop) |
| `j` / `s` | Jazz: bass (pizzicato) / sax |
| `z` | Use / don't use the SI EQ |
| `m` | Memory: `1` this track / `2` whole album to store, `3` `4` to clear |
| `?` | Show the current settings |
| `r` | Reset to default |

- Pressing the same instrument key repeatedly cycles weak -> medium -> strong -> off.
- `w` `n` `f` `l` take effect immediately. The instrument EQ takes effect from the next track or an `r` (reload).
- Memories are stored in `~/qji_field_prefs.json`. Priority: track memory > album memory > automatic rules from the title etc. > default.
- Default: with soundfield v7 or v8 and the Musikverein filter, "Violin, beautifully (weak)" is selected automatically. Wobble and volume-link are ON at startup.
- Besides local playback, `e` (sound-field presets), `x` (SI acoustic presets) and `r` (restart the current track) also work during Qobuz playback.
- The sound-field presets need `qji_field_ctl.py`. The installer places it in `~/qji/camilladsp_test/`.

---

## Optional setup

### Last.fm (optional — better mood detection when building the library)

When you build the music library, a Last.fm API key improves mood detection. Library building works without one; detection is just less accurate.

1. Get a key (32 hex characters) at https://www.last.fm/api/account/create
2. Save it on your own computer only:

```bash
mkdir -p ~/.config
echo '{"api_key": "YOUR_KEY_HERE"}' > ~/.config/qji_lastfm.json
chmod 600 ~/.config/qji_lastfm.json
```

A template is provided at `~/qji/config_examples/qji_lastfm.json.example`.

> ⚠️ **Never put your API key in source code or publish it on GitHub.** Keep it only in `~/.config/qji_lastfm.json`. If it was ever exposed, create a new API account at https://www.last.fm/api/account/create, switch to the new key, and stop using the old one (if https://www.last.fm/api/accounts offers a way to delete the old account, use it).

### YouTube Music (library access)

Set up browser authentication only if you want access to your liked songs and library.

```bash
mkdir -p ~/.config
python3 -c "import os, ytmusicapi; ytmusicapi.setup(filepath=os.path.expanduser('~/.config/qji_ytmusic_auth.json'))"
```

You will be asked to paste the request headers copied from your browser (Chrome / Firefox) while logged in to music.youtube.com. Paste them, then press `Ctrl-D` to confirm.

Playback itself works via `yt-dlp` search even without this.

> 🔒 **About security**
> - The auth file contains your logged-in cookies, so when loading it Qji checks its owner and permissions, and automatically tightens them to `600` (readable only by you) if needed.
> - The YouTube Music browser UI (port 8082) accepts connections **only from this PC itself (127.0.0.1)**. It cannot be opened from a smartphone or other device on your network.
> - Only YouTube / YouTube Music URLs can be played. Cover art is likewise fetched only from YouTube / Google image hosts.
> - If a package such as `ytmusicapi` is missing, Qji shows the command it would run and asks for confirmation before installing it (the default is "no").

### SoundCloud

No login or authentication setup is needed. The `client_id` used for search and playback is fetched from the SoundCloud website automatically and refreshed when it expires (it is stored in `~/.config/qji_soundcloud.json`, with file permissions `600`).

Both tracks and playlists (`/sets/…`) are fetched directly through the SoundCloud API. `yt-dlp` is used only as a fallback when the API cannot return the result.

> 🔒 **About security**
> - The SoundCloud browser UI (port 8081) accepts connections **only from this PC itself (127.0.0.1)**. It cannot be opened from a smartphone or other device on your network. It also rejects requests triggered from other websites (CSRF and DNS rebinding).
> - Only SoundCloud (`soundcloud.com`) URLs can be played. Cover art is likewise fetched only from SoundCloud's image hosts.
> - Stream URLs returned by SoundCloud are used only if they are `https` on SoundCloud's delivery hosts. ffmpeg is started with `-protocol_whitelist`, so it cannot be made to read local things such as `file:`.
> - Terminal control sequences are stripped from track titles and other external strings before they are displayed.
> - The play-request hand-off file and the temporary cover-art file are kept not in the shared `/tmp` but in a folder of your own (`$XDG_RUNTIME_DIR/qji`, or `/tmp/qji-<UID>` if that is not set), with permissions `600`.
> - If you point Qji at a cookie file for `yt-dlp`, it checks the file's owner and permissions when loading it, and automatically tightens them to `600` if needed.
> - If `requests` is missing, Qji shows the command it would run and asks for confirmation before installing it (the default is "no").

> ℹ️ **About playback**
> - In DSP mode (when you choose "Loopback" as the output device), ffmpeg converts the audio to 48000Hz before handing it to CamillaDSP. With direct output, the audio stays at SoundCloud's native 44.1kHz.
> - The Peak Monitor display also works with SoundCloud playback.
> - Tracks that SoundCloud protects with **DRM** cannot be played with ffmpeg. Qji skips them automatically (a different upload of the same piece may play fine).

### Voice control (Vosk)

Enabled automatically once a Japanese speech recognition model is placed at:

```
~/vosk-model-ja-0.22
```

(This is currently Japanese-only. If not present, voice control is simply disabled — everything else works normally.)
Get a model from [alphacep/vosk-api](https://alphacephei.com/vosk/models) or similar.

### Qji Peak Monitor (stereo VU meter)

⚠️ **Not included in this installer (`install_qjidsp.sh`).** It is published as a separate, optional repository:
👉 **[Qji Peak Monitor](https://github.com/yasuhito3/Qji-peak-monitor)**

A standalone stereo peak (VU) meter that visualizes Qji's final output stage in real time.
It also has a "display delay" feature that compensates for the downstream buffer offset you get when listening through QjiDSP.
See that repository's README for installation and usage.

---

## Command-line options

```
python3 qji.py --tempo 120 --tempo-tol 10       # play by tempo (BPM)
python3 qji.py --composer "Mozart"              # play by composer
python3 qji.py --genre Classical --mood Calm    # combined search
python3 qji.py --device hw:2,0                  # specify output device
python3 qji.py --no-voice                       # launch with voice recognition disabled
```

---

## Troubleshooting

**If you get no sound in DSP mode**, check the following:

```bash
cat /tmp/camilladsp.log /tmp/wobble.log /tmp/cdsp_watchdog.log
```

If you see an error like `Invalid filter ... No such file or directory`, the IR (reverb) file's path was not expanded correctly. Check that the file exists under `~/qji/camilladsp_test/`.

If switching to soundfield v7 / v8 says that required files were not found, check that `spatial_final.yml` exists in `~/qji/qjidsp_backup_v7/` (or `v8`), and that `wobble_v7.py` (or `wobble_v8.py`) and `qji_field_ctl.py` exist in `~/qji/camilladsp_test/`. Nothing is switched and playback simply continues. Re-running the installer (`install_qjidsp.sh`) places all of them.

To test just the Loopback → DAC path on its own:

```bash
speaker-test -D hw:CARD=Loopback,DEV=0 -c 2 -r 48000 -F S32_LE
```

**If AirPlay connects and shows the cover art, but there is no sound**

The firewall (`ufw`) may be blocking AirPlay audio. The connection and cover art travel over TCP (port 5000), but the audio itself arrives over UDP (ports 6000–6011). iPhones and Macs often send audio over an **IPv6 link-local address (`fe80::`)**, so allowing IPv4 alone is not enough.

When AirPlay starts, Qji checks whether `ufw` is active and, if any rule is missing, prints the commands to run (it does not change your settings). Run the commands it shows. To set it up manually (change `192.168.0.0/16` to match your own network):

```bash
sudo ufw allow from 192.168.0.0/16 to any port 5000 proto tcp
sudo ufw allow from 192.168.0.0/16 to any port 6000:6011 proto udp
sudo ufw allow from fe80::/10 to any port 5000 proto tcp
sudo ufw allow from fe80::/10 to any port 6000:6011 proto udp
```

`fe80::/10` covers only your local network segment (it does not cross a router). If you have disabled IPv6, the last two lines are not needed. If the receiver "Qji" does not appear on your iPhone / Mac, also try `sudo ufw allow 5353/udp`.

To check whether packets are being blocked, try playing over AirPlay and then run the commands below. If lines with `PROTO=UDP` and `DPT=6001`–`6011` appear, that is the cause.

```bash
sudo ufw logging on
sudo journalctl -k --since "10 min ago" | grep "UFW BLOCK" | grep "PROTO=UDP"
```

If you do not want to see the notice, type `s` at its prompt (this creates `~/.config/qji_ufw_airplay_notice_off`; delete that file to see the notice again).

**If YouTube Music won't play** (a `403` error, tracks ending immediately, etc.)

Because of changes on YouTube's side, playback stops working if `yt-dlp` is out of date. First, update `yt-dlp`:

```bash
pip install -U "yt-dlp[default]" --break-system-packages
```

The `[default]` part is important (it also installs `yt-dlp-ejs`, which is needed to solve YouTube's signature challenges).

If it still doesn't work after updating, **an older `yt-dlp` may be taking priority** (for example, a copy installed earlier with `sudo` or via `apt`). Check with:

```bash
which -a yt-dlp      # lists every yt-dlp found (the first one is used)
yt-dlp --version     # the version actually being used
```

If the first one listed is old, update it system-wide:

```bash
sudo pip3 install --upgrade "yt-dlp[default]" --break-system-packages
```

If an old copy installed via `apt` is still there, remove it with `sudo apt remove yt-dlp` and then run the command above.

Also make sure `deno` is **version 2.3 or later**:

```bash
deno --version       # if it's older: deno upgrade
```

Re-running the installer (`install_qjidsp.sh`) performs these updates and checks automatically.

---

**If SoundCloud won't play**

When playback starts, the screen shows clues about what is and isn't playable.

- `📡 Available: …` ── the list of delivery formats that can be played for that track, plus how many were excluded because they are encrypted (DRM). If one format fails (e.g. `HTTP 404`), the next format is tried automatically.
- `🔒 This track is DRM-protected and cannot be played — skipping` ── SoundCloud protects this track with DRM. ffmpeg cannot play it, so it is skipped by design. Updating `yt-dlp` does not change this.
- `Not using this format — the delivery host is not allowed …` ── SoundCloud may have started using a new delivery host. Please open an Issue and include the host name shown.
- `HTTP 401` / `403` keeps appearing ── the saved `client_id` may have expired. It is normally refreshed automatically, but if that doesn't help, delete the saved `client_id` with the following command and try playing again.

```bash
python3 - <<'EOF'
import json, pathlib
p = pathlib.Path.home()/'.config'/'qji_soundcloud.json'
c = json.loads(p.read_text()); c.pop('client_id', None); c.pop('client_id_fetched_at', None)
p.write_text(json.dumps(c, ensure_ascii=False, indent=2))
EOF
```

SoundCloud playback does not depend on `yt-dlp`, so an out-of-date `yt-dlp` normally has no effect on it (`yt-dlp` is used only as a fallback).

---



## Directory layout (after installation)

```
~/qji/
├── qji.py                      # main app
├── qji_gui.py                  # QjiDSP Control (GUI helper app)
├── sonia_intelligence/         # Sonia Intelligence (genre-adaptive EQ, acoustic spaces, presets)
├── usb_noise_guard.py          # USB output digital-noise mitigation
├── install_usb_audio_optimize.sh  # one-time setup for USB-Noise-Guard (run once with sudo)
├── VERSION                     # installed version (read by update_qjidsp.sh)
├── update_qjidsp.sh            # update checker script (target of the Desktop icon)
├── qji_qobuzdsp.py             # Qobuz module
├── qji_qobuz_browser.py        # Qobuz browser UI
├── qji_soundcloud.py           # SoundCloud module
├── qji_soundcloud_browser.py   # SoundCloud browser UI
├── qji_ytmusic.py              # YouTube Music module
├── qji_ytmusic_browser.py      # YouTube Music browser UI
├── config_examples/
│   └── qji_lastfm.json.example # Last.fm API key template (real key goes in ~/.config/)
├── camilladsp_test/
│   ├── spatial_final.yml       # currently active DSP config (generated at startup)
│   ├── wobble_v1-v5.py         # wobble LFO scripts
│   ├── wobble_v5_harmonics_hp.py
│   ├── wobble_v7.py / wobble_v8.py   # wobble / volume-link for v7 and v8
│   ├── qji_field_ctl.py        # control for the sound-field presets (e key); shared by wobble_v7/v8 and the app
│   ├── cdsp_watchdog.py        # CamillaDSP health monitor
│   └── Musikvereinsaal_48k_tail.wav  # reverb IR file
└── qjidsp_backup_v1-v8/
    └── spatial_final.yml       # soundfields v1-v8 (templates)
```

---

## Acknowledgments & libraries used

- [CamillaDSP](https://github.com/HEnquist/camilladsp) / [pycamilladsp](https://github.com/HEnquist/pycamilladsp)
- [ffmpeg](https://ffmpeg.org/)
- [mutagen](https://github.com/quodlibet/mutagen)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) / [ytmusicapi](https://github.com/sigma67/ytmusicapi)
- [Vosk](https://alphacephei.com/vosk/)
- [deno](https://deno.com/)
- [shairport-sync](https://github.com/mikebrady/shairport-sync)

For the provenance/license of the reverb IR file (`Musikvereinsaal_48k_tail.wav`) and the licenses of dependencies
(e.g. `mutagen` is GPLv2+; its source is not bundled here and is installed separately via pip), see [NOTICE.md](./NOTICE.md).

## License

See [LICENSE](./LICENSE).
