# -*- coding: utf-8 -*-
"""
Qji.py - Hi-fi music player for Linux (encoding-robust build) + preset system
Cover-art browser / music playback system

[New features] Preset management
- Save current settings (volume, audio preset, gain preset, etc.) by name
- Load saved presets at any time
- List and delete presets
- Config file: ~/.music_player_presets.json

[Added] DSP venue switching and bypass
- [D] on the home screen switches the DSP venue (v1-v8)
- During radio / AirPlay / DLNA playback: [1]-[8] switch the venue, [0] toggles DSP bypass (pass-through)
- During local-file playback: [0] also toggles DSP bypass (pass-through)
- The radio reset key moved from [0] to [r]
- During playback, [u]/[k]/[j]/[y] toggle / show the USB output noise guard (needs usb_noise_guard.py; everything still works without it)

[Added] v7 Harmonic Hall mode / v8 Tangible Hall, and sound-field presets
- v7 Harmonic Hall mode (v5-based): not muffled, easy to listen to. Needs wobble_v7.py and ~/qjidsp_backup_v7/spatial_final.yml
- v8 Tangible Hall (v5-based): denser reverberance with a strong sense of physical presence. Needs wobble_v8.py and ~/qjidsp_backup_v8/spatial_final.yml
- During playback, [e] opens the sound-field presets (instrument / vocal / wobble / volume-linked / memory). Needs qji_field_ctl.py; everything still works without it

[QjiDSP 2.0.0]
- Supports the GUI helper app "QjiDSP Control" (qji_gui.py): start Qji, choose a source, switch the sound field, change the filter and the volume with buttons
- Bundles Sonia Intelligence (the sonia_intelligence/ folder): genre-adaptive EQ, and the [x] acoustic presets / [h] hall selection
"""

import os
import json
import random
import subprocess
import signal
import threading
import sys
import tty
import termios
import select
import atexit
from mutagen import File
import time
import re
import curses
import tempfile
import shutil
import locale
import unicodedata

# ★★★ Software gain relay for local playback (adjusts volume instantly right before aplay) ★★★
try:
    import numpy as np
    GAIN_RELAY_AVAILABLE = True
except ImportError:
    GAIN_RELAY_AVAILABLE = False
    print("⚠️  numpy not found. Real-time volume adjustment during gapless playback ([ / ] keys) will be disabled.")
    print("    To enable it: pip install numpy")

# 音声認識のインポート
try:
    from vosk import Model, KaldiRecognizer, SetLogLevel
    import sounddevice as sd
    import queue
    SetLogLevel(-1)  # ★ Voskの内部起動ログ(C++/Kaldi層)を抑制。
                      #   これを呼ばないと、モデル読み込み時に
                      #   "LOG (VoskAPI:ReadDataFiles()...)" のような行が
                      #   直接stderrへ出力され、再生中のステータス表示
                      #   （カーソル位置制御による上書き更新）と競合して
                      #   画面が乱れる・文字化けする原因になっていた。
    VOICE_RECOGNITION_AVAILABLE = True
except (ImportError, OSError):  # OSError: sounddevice present but PortAudio missing
    VOICE_RECOGNITION_AVAILABLE = False

# 音声認識の有効/無効フラグ（--no-voice オプションで False に設定可能）
VOICE_RECOGNITION_ENABLED = True


# ===== ★★★ Sonia Intelligence System ★★★ =====
import sys as _sys_si
_SI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sonia_intelligence")
if _SI_DIR not in _sys_si.path:
    _sys_si.path.insert(0, _SI_DIR)

try:
    from profile_db import SoniaIntelligence as _SoniaIntelligence
    from filter_builder import build_filter_chain as _si_build_chain
    from acoustic_spaces import get_space as _si_get_space
    _si_instance = _SoniaIntelligence()
    SI_AVAILABLE = True
    print("✅ Sonia Intelligence System: loaded successfully")
except Exception as _si_e:
    SI_AVAILABLE = False
    _si_instance = None
    print(f"⚠️  Sonia Intelligence System: disabled ({_si_e})")
# ===== ★★★ Sonia Intelligence System ここまで ★★★ =====

# ===== ★★★ USB output digital-noise guard ★★★ =====
try:
    from usb_noise_guard import (
        optimize_usb_audio_output, card_num_from_alsa_device, toggle_usb_audio_output,
        toggle_autosuspend_guard, toggle_rtprio_guard,
    )
    USB_NOISE_GUARD_AVAILABLE = True
except Exception as _ung_e:
    USB_NOISE_GUARD_AVAILABLE = False
    def optimize_usb_audio_output(*_a, **_kw):  # fallback (playback is never interrupted when the module is not installed)
        return None
    def card_num_from_alsa_device(_s):
        return None
    def toggle_usb_audio_output(*_a, **_kw):
        return None
    def toggle_autosuspend_guard(*_a, **_kw):
        return None
    def toggle_rtprio_guard(*_a, **_kw):
        return None
    print(f"ℹ️  USB output noise guard: not installed, so disabled (put usb_noise_guard.py in the same folder as qji.py to enable it)")
# ===== ★★★ end of USB output digital-noise guard ★★★ =====

# Webサーバー用インポート
try:
    from http.server import HTTPServer, SimpleHTTPRequestHandler
    import socketserver
    WEB_SERVER_AVAILABLE = True
except ImportError:
    WEB_SERVER_AVAILABLE = False

# ===== 日本語対応ユーティリティ =====
def get_display_width(text):
    """文字列の表示幅を正確に計算（全角=2、半角=1）"""
    width = 0
    for char in text:
        ea_width = unicodedata.east_asian_width(char)
        if ea_width in ('F', 'W'):
            width += 2
        elif ea_width in ('H', 'Na', 'N'):
            width += 1
        else:
            width += 2
    return width

def truncate_string_by_width(text, max_width):
    """表示幅を考慮して文字列を切り詰める"""
    if get_display_width(text) <= max_width:
        return text
    result = ""
    current_width = 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in ('F', 'W') else 1
        if current_width + char_width > max_width - 2:
            result += ".."
            break
        result += char
        current_width += char_width
    return result

def pad_string_by_width(text, target_width):
    """表示幅を考慮して文字列をパディング"""
    current_width = get_display_width(text)
    if current_width >= target_width:
        return text
    padding = target_width - current_width
    return text + (' ' * padding)

def check_locale_support():
    """Check locale settings and warn if not UTF-8"""
    try:
        encoding = locale.getpreferredencoding()
        if encoding.upper() != 'UTF-8':
            print("\n" + "="*60)
            print("⚠️  Warning: locale configuration issue")
            print("="*60)
            print(f"Current encoding: {encoding}")
            print("Non-UTF-8 encoding detected; some characters may not display correctly.")
            print("\nFix with:")
            print("  export LANG=ja_JP.UTF-8")
            print("  export LC_ALL=ja_JP.UTF-8")
            print("="*60 + "\n")
            time.sleep(2)
            return False
        return True
    except Exception as e:
        print(f"⚠️ Error checking locale: {e}")
        return True

def safe_print(text):
    """Print text safely, falling back to ASCII on encode error"""
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode('utf-8', errors='replace').decode('utf-8'))

# ===== エンコーディング対応強化 =====
def safe_decode_tag(tag_value):
    """タグの値を安全にデコードする"""
    if tag_value is None:
        return ''
    
    if isinstance(tag_value, (list, tuple)):
        if len(tag_value) == 0:
            return ''
        tag_value = tag_value[0]
    
    if isinstance(tag_value, str):
        try:
            if all(ord(c) < 256 for c in tag_value):
                try:
                    bytes_data = tag_value.encode('latin-1')
                    decoded = bytes_data.decode('utf-8')
                    if len(decoded) > 0:
                        return decoded
                except (UnicodeDecodeError, UnicodeEncodeError):
                    pass
        except:
            pass
        return tag_value
    
    if isinstance(tag_value, bytes):
        for encoding in ['utf-8', 'utf-16', 'shift_jis', 'euc-jp', 'iso-2022-jp', 'latin-1']:
            try:
                decoded = tag_value.decode(encoding)
                control_chars = sum(1 for c in decoded if ord(c) < 32 and c not in '\n\r\t')
                if control_chars < len(decoded) * 0.1:
                    return decoded
            except:
                continue
        return tag_value.decode('utf-8', errors='replace')
    
    return str(tag_value)

def get_tag_safe(audio, *keys):
    """複数のキー候補から安全にタグを取得"""
    if not audio or not audio.tags:
        return ''
    
    for key in keys:
        if key in audio.tags:
            value = audio.tags[key]
            decoded = safe_decode_tag(value)
            if decoded:
                return decoded
    
    return ''

# ===== 設定 =====
MUSIC_DIRS = [
    '/var/lib/mpd/music',
    os.path.expanduser('~/Music'),
    os.path.expanduser('~/AudioFiles'),                      # ★ 追加: 新着音源用フォルダ
    '/mnt/b6311abc-2b4c-4560-91d0-609272f0af0c',  # メイン音源ドライブ
    '/media/yasuhito/DATA',                         # DATAドライブ（/media経由）
    '/mnt/sonia',                                   # soniaドライブ
    '/media',                                       # USBマウント共通ルート
    '/mnt',                                         # マウントポイント共通ルート
    os.path.expanduser('~/Desktop'),                # デスクトップにマウントされたUSB等
]
SUPPORTED_EXTENSIONS = ('.wav', '.flac', '.wma', '.aiff', '.aif', '.mp3', '.m4a', '.aac', '.ogg')  # ★ .aac を追加
IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.bmp', '.gif')
DATABASE_FILE = os.path.expanduser('~/music_mood_db.json')
PRESETS_FILE = os.path.expanduser('~/.music_player_presets.json')  # ★★★ 追加: プリセットファイル ★★★
FAVORITES_FILE = os.path.expanduser('~/.music_player_favorites.json')  # ★★★ Favorites file ★★★
CURRENT_VOLUME = 12  # dB
VOSK_MODEL_PATH = os.path.expanduser("~/vosk-model-ja-0.22")

# ★★★ Gapless-playback only: software gain relay just before aplay ★★★
# Independent of CURRENT_VOLUME (the existing output gain, which requires
# restarting ffmpeg to change). This is a "stopgap" attenuation (dB, 0 or below)
# that applies instantly without stopping the track.
# The value carries over even when a new batch starts (track skip/back included) —
# it stays in effect until manually reset.
_LIVE_GAIN_MIN_DB = -30.0
_LIVE_GAIN_MAX_DB = 0.0
_live_gain_db = 0.0
_live_gain_lock = threading.Lock()

# ★★★ On/off switch for the volume-adjustment feature itself (for strict A/B listening) ★★★
# While OFF, ffmpeg's output is piped directly to aplay at the kernel level without
# passing through Python — exactly the same path as the original qji.py.
# While ON, output always passes through the Python relay thread (even at 0dB),
# so the adjustment can take effect instantly at any time.
# ★ Default is OFF. Enable it explicitly with [v] only when you want to use it.
_live_gain_enabled = False
_live_gain_enabled_lock = threading.Lock()


def is_live_gain_enabled():
    with _live_gain_enabled_lock:
        return _live_gain_enabled


def toggle_live_gain_enabled():
    global _live_gain_enabled
    with _live_gain_enabled_lock:
        _live_gain_enabled = not _live_gain_enabled
        return _live_gain_enabled


def adjust_live_gain_db(delta_db):
    """Increase/decrease the real-time attenuation during gapless playback and return the resulting value (dB)."""
    global _live_gain_db
    with _live_gain_lock:
        _live_gain_db = max(_LIVE_GAIN_MIN_DB,
                                min(_LIVE_GAIN_MAX_DB, _live_gain_db + delta_db))
        return _live_gain_db


def get_live_gain_db():
    with _live_gain_lock:
        return _live_gain_db


def set_live_gain_db(db):
    """Set the attenuation to an absolute value (e.g. from a slider) and return the resulting value (dB)."""
    global _live_gain_db
    with _live_gain_lock:
        _live_gain_db = max(_LIVE_GAIN_MIN_DB, min(_LIVE_GAIN_MAX_DB, float(db)))
        return _live_gain_db


def _get_live_gain_linear():
    with _live_gain_lock:
        db = _live_gain_db
    return 10.0 ** (db / 20.0)

# グローバル状態
current_playback_mode = 'tempo'
stop_playback = False
current_processes = {'ffmpeg': None, 'aplay': None, 'feh': None}
output_device = 'hw:2,0'
# ★★★ Sound-field presets ([e] -> ...). Put qji_field_ctl.py in the camilladsp_test folder (shared with wobble) ★★★
try:
    # Found in either ~/qji/camilladsp_test/ (QjiDSP installer layout) or ~/camilladsp_test/ (manual placement)
    for _fp_dir in (os.path.expanduser('~/qji/camilladsp_test'), os.path.expanduser('~/camilladsp_test')):
        if os.path.isdir(_fp_dir) and _fp_dir not in sys.path:
            sys.path.append(_fp_dir)
    import qji_field_ctl as _qjifield
    _qjifield.init()   # Don't carry state over from the previous run (wobble and volume-link default to ON)
except Exception:
    _qjifield = None
dsp_mode_active = False  # DSPモード時はTrue（48000Hz固定）
current_dsp_venue = None  # ★ Live [1]-[8] key switching: currently active DSP venue (V1-V8). Set at startup selection / by switch_dsp_venue()
DSP_VENUE_LABELS = {
    '1': '🏛️ Rich hall (still)',
    '2': '🏛️ Rich hall (moving)',
    '3': '🎙️ Natural tone (still)',
    '4': '🎙️ Natural tone (moving)',
    '5': '🎻 Harmonics mode',
    '6': '🎧 Harmonics mode (HP)',
    '7': '🎚️ Harmonic Hall mode',
    '8': '🎭 Tangible Hall',
    '0': '⚪ DSP bypass (pass-through)',
}  # ★ ジャケット画面バッジ表示用ラベル
_dsp_venue_before_bypass = None  # ★ [0]バイパスON直前の音場(V1〜V8)。解除時にここへ戻す
# ★ 音場切替(CamillaDSP再起動・約4秒)の排他ロック。キー操作とGUI/API操作が同時に切替を起こさないようにする。
#   RLock なので、ロックを持ったまま switch_dsp_venue()/toggle_dsp_bypass() を呼んでも自己デッドロックしない。
_DSP_SWITCH_LOCK = threading.RLock()
current_playing_track = None
current_image_path = None

# ★★★ Keep the cover-art window (feh) open between tracks in folder playback ★★★
# True : During folder playback feh stays open and the composited image file (with track info)
#        is simply swapped for the next track (feh's --reload refreshes it automatically).
#        The desktop / terminal no longer flashes into view between tracks.
# False: As before, close and relaunch feh for every track.
COVER_SEAMLESS_FOLDER = True
COVER_WITH_INFO_PATH = "/tmp/musicaplayer_covers/current_cover_with_info.jpg"
next_track_requested = False
prev_track_requested = False
mode_change_requested = False
replay_requested = False  # ★★★ 追加: 曲を頭から再生し直すリクエスト ★★★
current_folder_tracks = []
current_playlist = []
search_keyword = ""
current_audio_preset = 'none'
current_gain_preset = 'classical'  # ★★★ 追加: ゲインプリセット（classical/jazz_pop） ★★★
_gain_preset_auto_linked_jazz = False  # ★★★ 追加: jazz自動連動でjazz_popに昇格させたかどうか（曲が変わった際の引き継ぎ防止用） ★★★

# ★★★ 自動歪み軽減装置（Auto De-Clip）★★★ 通常/ランダム再生専用（フォルダー再生では作動しない）
auto_declip_enabled = True       # 有効/無効フラグ
_DECLIP_GAIN_ORDER = ['classical', 'general', 'jazz_pop', 'loud']
_declip_baseline_preset = None   # 自動調整前（曲頭時点）のゲインプリセット。Noneなら未調整
_declip_auto_step = 0            # 現在の曲で自動的に何段階ゲインを下げたか
_declip_last_track_path = None   # 直前に play_one_track に渡された曲のパス（リプレイと新曲の判別用）
loudness_normalization = False  # ★★★ 追加: 音量一定化オプション ★★★
tinnitus_reduction_mode = False  # ★★★ 追加: 耳鳴り低減モード（高音域抑制） ★★★
air_particle_layer = True        # ★★★ 追加: 音場調整（Air Particle Layer / ピンクノイズ空気層）★★★
musikverein_room_effects = True  # ★★★ 追加: 楽友協会ルームエフェクト（黄金反射以下）ON/OFF ★★★
musikverein_echo_mode = 'classical'  # ★★★ 追加: エコーモード（classical/jazz_vocal） ★★★
current_filter_preset = 'musikverein'  # ★★★ 追加: フィルタープリセット（musikverein/piano/chamber/vocal/jazz/calm/deep） ★★★

# ★★★ 追加: 「ユーザーが選んだ音場を維持する」プリセット群 ★★★
# bypass・calm・deep・spatial(3D)・radio(ラジオ用ffmpeg音場) は、SI/ジャンル/タイトル
# 自動判定やトラック別保存プロファイルによって自動的に上書きされず、
# 明示的に[F]（起動時）/[C]（再生中）で変更するまで維持される。
_STICKY_FILTER_PRESETS = ('bypass', 'calm', 'deep', 'spatial', 'vinyl_emotion', 'radio')

# ★★★ AirPlay レシーバー設定 ★★★
_SHAIRPORT_CONF_PATH = os.path.expanduser('~/.config/qji_shairport.conf')
_AIRPLAY_DEVICE_NAME = 'Qji'
_GMRENDER_DEVICE_NAME = 'Qji'          # ★★★ UPnP/DLNA デバイス名 ★★★
# グローバル状態
# ... 既存のグローバル変数 ...
web_selection_result = None
web_server_running = False
web_server_instance = None
next_album_selection = []  # ★★★ 追加: 次に再生するアルバムのキュー（複数予約対応） ★★★
# ★★★ ギャップレス再生用の変数 ★★★
gapless_mode_enabled = False  # ギャップレス再生モードのON/OFF
gapless_current_index = 0  # ギャップレス再生中の現在の曲インデックス
_TERM_BASELINE = None        # ふつうの(行入力)状態のターミナル設定。キー入力スレッドが重なっても、raw のまま取り残されないための保険
_kb_thread_ref = None        # 直近の再生のキー入力スレッド(次の再生を始める前に、終了を確認する)
_gapless_restart_index = None  # ギャップレス再生中のスキップ/戻る/再読込 → 続きをこの曲(インデックス)から再開する

# ★★★ Sonia Intelligence グローバル変数 ★★★
si_feedback_requested = False   # [z]キーでフィードバック入力を要求
si_hall_requested = False       # [h]キーでホール選択を要求
si_input_active = False         # SI入力中はkeyboard_listenerを一時停止
# threading.Eventで情報表示スレッドを確実に一時停止
import threading as _threading_si
_si_display_event = _threading_si.Event()
_si_display_event.set()  # 初期値: 描画許可（set=許可, clear=停止）


# ★★★ アップサンプリング設定 ★★★
upsampling_target_rate = 0  # 0=OFF, 192000=192kHz, 384000=384kHz

# ★★★ ラジオステーション一覧 ★★★
RADIO_STATIONS = [
    {
        'name': 'Classic FM',
        'url': 'https://media-ssl.musicradio.com/ClassicFM',
        'description': "UK's classical music station",
        'country': '🇬🇧'
    },
    {
        'name': 'Classic FM Calm',
        'url': 'https://media-ssl.musicradio.com/ClassicFMCalm',
        'description': 'Classic FM - relaxing classical',
        'country': '🇬🇧'
    },
    {
        'name': 'Classic FM Movies',
        'url': 'https://media-ssl.musicradio.com/ClassicFM-M-Movies',
        'description': 'Classic FM - film music channel',
        'country': '🇬🇧'
    },
    {
        'name': 'Radio X Classic Rock',
        'url': 'https://media-ssl.musicradio.com/RadioXClassicRock',
        'description': 'Classic rock station',
        'country': '🇬🇧'
    },
    {
        'name': 'Capital FM',
        'url': 'https://media-ssl.musicradio.com/CapitalUK',
        'description': 'Pop / Top 40 chart station',
        'country': '🇬🇧'
    },
    {
        'name': 'Heart',
        'url': 'https://media-ssl.musicradio.com/HeartUK',
        'description': 'Adult contemporary pop',
        'country': '🇬🇧'
    },
    {
        'name': 'Capital Xtra',
        'url': 'https://media-ssl.musicradio.com/CapitalXTRANational',
        'description': 'Hip-hop / R&B station',
        'country': '🇬🇧'
    },
    {
        'name': 'Smooth Radio',
        'url': 'https://media-ssl.musicradio.com/SmoothUK',
        'description': 'Smooth R&B, soul, and adult contemporary',
        'country': '🇬🇧'
    },
    {
        'name': 'Jazz24',
        'url': 'https://knkx-live-a.edge.audiocdn.com/6285_256k',
        'description': 'NPR-affiliated jazz station, AAC 256kbps (Seattle, USA)',
        'country': '🇺🇸'
    },
    {
        'name': 'KJazz 88.1 FM',
        'url': 'https://streaming.live365.com/a49833',
        'description': "From California State University, Long Beach — one of the USA's leading jazz & blues stations (since 1981)",
        'country': '🇺🇸'
    },
    {
        'name': 'France Musique',
        'url': 'https://icecast.radiofrance.fr/francemusique-hifi.aac',
        'description': "France's national classical music broadcaster, AAC HiFi",
        'country': '🇫🇷'
    },
    {
        'name': 'France Musique: Classical Easy',
        'url': 'https://icecast.radiofrance.fr/francemusiqueeasyclassique-hifi.aac',
        'description': 'France Musique - easy-listening classical, AAC HiFi',
        'country': '🇫🇷'
    },
    {
        'name': 'France Musique: Concert',
        'url': 'https://icecast.radiofrance.fr/francemusiqueconcertsradiofrance-hifi.aac',
        'description': 'France Musique - live concert channel, AAC HiFi',
        'country': '🇫🇷'
    },
    {
        'name': 'France Musique: Films',
        'url': 'https://icecast.radiofrance.fr/francemusiquelabo-hifi.aac',
        'description': 'France Musique - film scores & experimental music, AAC HiFi',
        'country': '🇫🇷'
    },
    {
        'name': 'France Musique: Baroque',
        'url': 'https://icecast.radiofrance.fr/francemusiquebaroque-hifi.aac',
        'description': 'France Musique - baroque music channel, AAC HiFi',
        'country': '🇫🇷'
    },
    {
        'name': 'France Musique: Jazz',
        'url': 'https://icecast.radiofrance.fr/francemusiquelajazz-hifi.aac',
        'description': 'France Musique - jazz channel, AAC HiFi',
        'country': '🇫🇷'
    },
    {
        'name': 'France Musique: La Contemporaine',
        'url': 'https://icecast.radiofrance.fr/francemusiquelacontemporaine-hifi.aac',
        'description': 'France Musique - contemporary music channel, AAC HiFi',
        'country': '🇫🇷'
    },
    # Add other stations here
    # {
    #     'name': 'NHK-FM',
    #     'url': 'https://nhkradiostreaming.nhk.or.jp/nhkworld/nhkfm_320k.mp3',
    #     'description': 'NHK FM broadcast',
    #     'country': '🇯🇵'
    # },
]

# ★★★ 曲情報表示用のグローバル変数 ★★★
current_track_info = {
    'title': '',
    'artist': '',
    'album': '',
    'composer': '',
    'conductor': '',
    'performer': '',
    'genre': '',
    'tempo': '',
    'mode': '',
    'track_num': 0,
    'total_tracks': 0,
    'file_path': '',
    'duration': '',
    'elapsed': 0
}
info_display_active = False
info_display_lock = threading.Lock()
info_display_thread = None
# 曲情報オーバーレイ（ANSI カーソル保存/復元）と他スレッドの print が競合すると表示が斜めに崩れるため stdout を直列化する
terminal_io_lock = threading.Lock()


def terminal_print(*args, **kwargs):
    """再生中オーバーレイ表示中は stdout をロックして ANSI と通常出力の混線を防ぐ。"""
    flush = kwargs.pop('flush', True)
    if info_display_active:
        with terminal_io_lock:
            print(*args, **kwargs, flush=flush)
    else:
        print(*args, **kwargs, flush=flush)

# ===== ★★★ Now Playing ミラーサーバー ★★★ =====
NOW_PLAYING_PORT = 8766
now_playing_server_running = False
now_playing_server_instance = None
now_playing_server_thread = None

# ★★★ 楽曲情報キャッシュ（Wikipedia APIで取得した情報を再利用） ★★★
_music_info_cache = {}
_music_info_lock = threading.Lock()

def get_local_ip():
    """LAN内のIPアドレスを取得"""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return '127.0.0.1'

def get_now_playing_html():
    """Now Playing HTMLを生成（楽曲情報パネル付き・Wikipedia無料版）"""
    return """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0">
<title>Now Playing</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: #0a0a0a; color: #f0f0f0;
    font-family: 'Helvetica Neue', Arial, sans-serif;
    display: flex; flex-direction: column;
    align-items: center; justify-content: flex-start;
    min-height: 100vh; padding: 20px 16px 40px;
  }
  #jacket {
    width: 100%; max-width: 360px; aspect-ratio: 1/1;
    border-radius: 12px; overflow: hidden;
    box-shadow: 0 8px 32px rgba(0,0,0,0.7);
    background: #1a1a1a; margin-bottom: 24px; transition: opacity 0.4s;
  }
  #jacket img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .no-image {
    width: 100%; height: 100%; display: flex;
    align-items: center; justify-content: center;
    font-size: 80px; color: #333;
  }
  #info { width: 100%; max-width: 360px; text-align: center; }
  #title {
    font-size: 1.25rem; font-weight: 700; color: #fff;
    margin-bottom: 10px; line-height: 1.4; word-break: break-word;
  }
  .meta-row { font-size: 0.88rem; color: #aaa; margin-bottom: 6px;
    line-height: 1.5; word-break: break-word; }
  .meta-label { color: #666; font-size: 0.75rem; margin-right: 4px; }
  #track-num { font-size: 0.78rem; color: #555; margin-top: 14px; }
  #status-dot {
    display: inline-block; width: 8px; height: 8px;
    background: #1db954; border-radius: 50%; margin-right: 6px;
    animation: pulse 1.8s ease-in-out infinite;
  }
  @keyframes pulse {
    0%,100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.4; transform: scale(0.7); }
  }
  #waiting { margin-top: 60px; color: #444; font-size: 1rem;
    text-align: center; display: none; }
  #waiting .icon { font-size: 3rem; margin-bottom: 12px; }

  /* ★ 楽曲情報ボタン */
  #info-btn {
    display: none; margin-top: 22px;
    background: transparent; color: #7b8cde;
    border: 1px solid #2a2a5a; border-radius: 20px;
    padding: 9px 26px; font-size: 0.88rem; cursor: pointer;
    letter-spacing: 0.04em; transition: background 0.2s, border-color 0.2s;
  }
  #info-btn:active { background: #1a1a3a; border-color: #7b8cde; }

  /* ★ モーダル */
  #modal-overlay {
    display: none; position: fixed; inset: 0;
    background: rgba(0,0,0,0.88); z-index: 200;
    overflow-y: auto; padding: 24px 16px 48px;
    -webkit-overflow-scrolling: touch;
  }
  .modal-inner { max-width: 420px; margin: 0 auto; }
  .modal-header {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 16px;
  }
  .modal-title-text { font-size: 0.8rem; color: #666; letter-spacing: 0.06em; }
  .modal-close-btn {
    background: none; border: 1px solid #333; border-radius: 16px;
    color: #888; font-size: 0.8rem; padding: 5px 14px; cursor: pointer;
  }
  .modal-close-btn:active { color: #fff; border-color: #888; }
  .modal-track-label {
    font-size: 0.78rem; color: #444; text-align: center;
    margin-bottom: 18px; word-break: break-word; line-height: 1.5;
  }

  /* ★ 情報カード */
  .info-card {
    background: #111; border-radius: 12px;
    padding: 18px 16px; margin-bottom: 14px;
    border-left: 3px solid #7b8cde;
  }
  .info-card-header {
    font-size: 0.72rem; color: #7b8cde;
    letter-spacing: 0.08em; margin-bottom: 10px;
  }
  .info-card-body {
    font-size: 0.93rem; color: #ccc; line-height: 1.8;
    word-break: break-word;
  }
  .info-source {
    font-size: 0.7rem; color: #333; text-align: right;
    margin-top: 10px;
  }
  .info-loading {
    text-align: center; color: #555; padding: 50px 0;
    font-size: 0.9rem; line-height: 2.2;
  }
  .spinner {
    display: inline-block; width: 24px; height: 24px;
    border: 2px solid #333; border-top-color: #7b8cde;
    border-radius: 50%; animation: spin 0.9s linear infinite;
    margin-bottom: 14px;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .info-error {
    color: #e07070; font-size: 0.88rem;
    text-align: center; padding: 30px 10px; line-height: 1.8;
  }
</style>
</head>
<body>
<div id="waiting"><div class="icon">🎵</div><div>再生待機中...</div></div>
<div id="jacket"><div class="no-image">🎵</div></div>
<div id="info">
  <div id="title">—</div>
  <div class="meta-row"><span class="meta-label">作曲家</span><span id="composer">—</span></div>
  <div class="meta-row"><span class="meta-label">演奏者</span><span id="performer">—</span></div>
  <div class="meta-row"><span class="meta-label">指揮者</span><span id="conductor">—</span></div>
  <div id="track-num"><span id="status-dot"></span><span id="track-pos"></span></div>
  <button id="info-btn" onclick="showMusicInfo()">📖 楽曲情報</button>
</div>

<!-- ★ 楽曲情報モーダル -->
<div id="modal-overlay">
  <div class="modal-inner">
    <div class="modal-header">
      <span class="modal-title-text">📖 楽曲情報</span>
      <button class="modal-close-btn" onclick="closeModal()">✕ 閉じる</button>
    </div>
    <div id="modal-track-label" class="modal-track-label"></div>
    <div id="modal-content">
      <div class="info-loading"><div class="spinner"></div><br>情報を検索中...</div>
    </div>
  </div>
</div>

<script>
  let lastImageUrl = '';
  let currentData = {};
  let infoCache = {};

  function update(data) {
    const hasTrack = data.title && data.title !== '';
    document.getElementById('waiting').style.display = hasTrack ? 'none' : 'block';
    document.getElementById('jacket').style.display = hasTrack ? 'block' : 'none';
    document.getElementById('info').style.display = hasTrack ? 'block' : 'none';
    if (!hasTrack) return;
    currentData = data;
    document.getElementById('title').textContent = data.title || '—';
    document.getElementById('composer').textContent = data.composer || '—';
    document.getElementById('performer').textContent = data.performer || '—';
    document.getElementById('conductor').textContent = data.conductor || '—';
    const pos = (data.track_num && data.total_tracks)
      ? data.track_num + ' / ' + data.total_tracks : '';
    document.getElementById('track-pos').textContent = pos;
    // ラジオ中はボタン非表示
    document.getElementById('info-btn').style.display =
      data.is_radio ? 'none' : 'inline-block';
    const newUrl = '/jacket?' + data.image_ts;
    if (newUrl !== lastImageUrl && data.has_image) {
      lastImageUrl = newUrl;
      const img = new Image();
      img.onload = function() {
        document.getElementById('jacket').innerHTML =
          '<img src="' + newUrl + '" alt="jacket">';
      };
      img.onerror = function() {
        document.getElementById('jacket').innerHTML =
          '<div class="no-image">🎵</div>';
      };
      img.src = newUrl;
    } else if (!data.has_image) {
      document.getElementById('jacket').innerHTML = '<div class="no-image">🎵</div>';
      lastImageUrl = '';
    }
  }

  function showMusicInfo() {
    const key = (currentData.title||'')+'|'+(currentData.composer||'')+'|'+(currentData.performer||'');
    const overlay = document.getElementById('modal-overlay');
    overlay.style.display = 'block';
    overlay.scrollTop = 0;
    const lbl = [];
    if (currentData.title)     lbl.push(currentData.title);
    if (currentData.composer)  lbl.push('Composer: ' + currentData.composer);
    if (currentData.performer) lbl.push('Performer: ' + currentData.performer);
    document.getElementById('modal-track-label').textContent = lbl.join('  /  ');
    if (infoCache[key]) { renderInfo(infoCache[key]); return; }
    document.getElementById('modal-content').innerHTML =
      '<div class="info-loading"><div class="spinner"></div><br>' +
      'Wikipedia で情報を検索中...<br><small style="color:#333">数秒かかります</small></div>';
    const params = new URLSearchParams({
      title:     currentData.title     || '',
      composer:  currentData.composer  || '',
      performer: currentData.performer || '',
      album:     currentData.album     || ''
    });
    fetch('/info?' + params.toString())
      .then(function(r){ return r.json(); })
      .then(function(d){ infoCache[key]=d; renderInfo(d); })
      .catch(function(err){
        document.getElementById('modal-content').innerHTML =
          '<div class="info-error">⚠️ 通信エラー: ' + err + '</div>';
      });
  }

  function renderInfo(d) {
    if (d.error) {
      document.getElementById('modal-content').innerHTML =
        '<div class="info-error">⚠️ ' + esc(d.error) + '</div>';
      return;
    }
    const src = d.source ? '<div class="info-source">出典: ' + esc(d.source) + '</div>' : '';
    document.getElementById('modal-content').innerHTML =
      card('🎼 作曲家について', d.composer_info) +
      card('📖 楽曲の背景', d.piece_background) +
      card('🎹 演奏者について', d.performer_info) + src;
  }

  function card(heading, text) {
    return '<div class="info-card">' +
      '<div class="info-card-header">' + heading + '</div>' +
      '<div class="info-card-body">' + esc(text || '—') + '</div>' +
      '</div>';
  }

  function esc(s) {
    return String(s)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;')
      .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }

  function closeModal() {
    document.getElementById('modal-overlay').style.display = 'none';
  }
  document.getElementById('modal-overlay').addEventListener('click', function(e){
    if (e.target === this) closeModal();
  });

  function connectSSE() {
    const es = new EventSource('/events');
    es.onmessage = function(e){ try{ update(JSON.parse(e.data)); }catch(err){} };
    es.onerror = function(){ es.close(); setTimeout(connectSSE, 3000); };
  }
  connectSSE();
  document.addEventListener('touchmove', function(e){
    if (!document.getElementById('modal-overlay').contains(e.target))
      e.preventDefault();
  }, {passive: false});
</script>
</body>
</html>"""

# ── 音楽関連キーワード（関連性チェック用） ──
_MUSIC_KEYWORDS_JA = [
    'ミュージシャン','音楽家','歌手','作曲家','演奏家','ジャズ','クラシック',
    'ピアニスト','ギタリスト','指揮者','楽曲','アルバム','バンド','歌曲',
    'ヴォーカル','サックス','トランペット','ベーシスト','ドラマー','ソングライター',
    '音楽','シンガー','奏者','楽器','作詞','作曲','演奏','録音','レコード',
    '管弦楽団','フィルハーモニー','交響楽団','室内楽','弦楽四重奏','オーケストラ',
    'アンサンブル','オペラ','合唱','ソリスト','コンサート','音楽監督',
]
_MUSIC_KEYWORDS_EN = [
    'musician','singer','composer','jazz','classical','pianist','guitarist',
    'conductor','song','album','band','vocalist','saxophonist','trumpeter',
    'bassist','drummer','music','artist','performer','songwriter','recording',
    'discography','jazz musician','blues','rhythm','harmony','melody',
    'orchestra','philharmonic','symphony','ensemble','chamber','quartet',
    'opera','choir','soloist','concerto','recital','music director',
    'string quartet','wind','brass','woodwind',
]

def _is_music_related(text, description='', lang='ja'):
    """テキスト・説明が音楽関連かどうか判定する"""
    combined = (text + ' ' + description).lower()
    kws = _MUSIC_KEYWORDS_JA if lang == 'ja' else _MUSIC_KEYWORDS_EN
    return any(kw.lower() in combined for kw in kws)


def _normalize_piece_title(title):
    """楽曲タイトルを検索向けに正規化する（#1 → No. 1 等）"""
    title = re.sub(r'#\s*(\d+)', r'No. \1', title)
    title = re.sub(r'\bop\.?\s*(\d+)', r'Op.\1', title, flags=re.IGNORECASE)
    # 動作・楽章番号の前置き除去（"I. Allegro" → "Allegro"）
    title = re.sub(r'^[IVXivx]+\.\s+', '', title)
    return title.strip()


def _words_overlap(query, target, min_len=3):
    """queryの単語がtargetに含まれる割合（0.0〜1.0）を返す"""
    words = [w.lower() for w in re.split(r'[\s\-\.,\(\)\[\]#/・]', query)
             if len(w) >= min_len]
    if not words:
        return 0.0
    target_l = target.lower()
    matched = sum(1 for w in words if w in target_l)
    return matched / len(words)


def _wiki_page_summary(page_title, lang='ja'):
    """Wikipedia REST APIで指定ページの要約テキストを取得。"""
    import urllib.request, urllib.parse
    encoded = urllib.parse.quote(page_title.replace(' ', '_'))
    url = f'https://{lang}.wikipedia.org/api/rest_v1/page/summary/{encoded}'
    try:
        req = urllib.request.Request(
            url, headers={'User-Agent': 'Qji-MusicPlayer/1.0 (music info display)'}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            extract     = data.get('extract', '').strip()
            description = data.get('description', '').strip()
            if extract and len(extract) > 30:
                return extract[:500], description
    except Exception:
        pass
    return None, ''


def _wiki_search_best(query, lang='ja', limit=6, relevance_fn=None):
    """Wikipedia検索で全候補をスコアリングし、最も関連性の高い記事を返す。
    戻り値: (extract, description, article_title)"""
    import urllib.request, urllib.parse
    encoded = urllib.parse.quote(query)
    url = (f'https://{lang}.wikipedia.org/w/api.php'
           f'?action=query&list=search&srsearch={encoded}'
           f'&format=json&srlimit={limit}&srprop=snippet')
    try:
        req = urllib.request.Request(
            url, headers={'User-Agent': 'Qji-MusicPlayer/1.0'}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            results = data.get('query', {}).get('search', [])

        candidates = []
        for r in results:
            art_title = r['title']
            extract, description = _wiki_page_summary(art_title, lang)
            if not extract:
                continue
            music_ok  = _is_music_related(extract, description, lang)
            rel_score = relevance_fn(art_title) if relevance_fn else 0.5
            # 音楽関連でなければスコアを大幅ペナルティ
            final = rel_score * (1.0 if music_ok else 0.15)
            candidates.append((final, extract, description, art_title))

        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            best = candidates[0]
            if best[0] > 0:
                return best[1], best[2], best[3]
    except Exception:
        pass
    return None, '', ''


# 後方互換ラッパー（他の箇所から呼ばれている場合のため）
def _wiki_search_summary(query, lang='ja', limit=3):
    extract, description, _ = _wiki_search_best(query, lang, limit)
    return extract, description


def _get_person_info(name):
    """人名・楽団名で音楽関連のWikipedia情報を取得する。
    記事タイトルと名前の単語一致度でスコアリングし、
    最も確からしい記事を返す。"""
    if not name:
        return None

    def name_score(article_title):
        return _words_overlap(name, article_title, min_len=2)

    # 名前の有効単語（2文字以上）と有効語数を求める
    name_words = [w.lower() for w in name.split() if len(w) >= 2]
    # 3語以上の複合名（オーケストラ等）は高い閾値を要求する
    is_compound = len(name_words) >= 3

    def _name_in_extract(extract, title=''):
        """名前の主要語がextract冒頭またはarticle_titleに含まれるか確認。
        複合名（NY Phil等）はより多くの語の一致を要求する。"""
        extract_head = extract[:160].lower()
        target = (title + ' ' + extract_head).lower()
        matched = sum(1 for w in name_words if w in target)
        if is_compound:
            # 複合名は全単語の60%以上が一致している必要あり
            return matched / len(name_words) >= 0.6 if name_words else False
        else:
            return matched >= 1

    # ① ページ直接参照（タイトル完全一致 → 最も信頼性が高い）
    for lang in ['en', 'ja']:
        extract, description = _wiki_page_summary(name, lang)
        if extract and _is_music_related(extract, description, lang):
            if _name_in_extract(extract, name):
                return extract

    # ② 「名前 + 種別コンテキスト」でスコアリング検索
    for lang in ['en', 'ja']:
        context = 'conductor composer pianist performer orchestra philharmonic' \
                  if lang == 'en' else '指揮者 作曲家 演奏家 管弦楽団 フィルハーモニー'
        extract, desc, art_title = _wiki_search_best(
            f'{name} {context}', lang, relevance_fn=name_score
        )
        threshold = 0.55 if is_compound else 0.4
        if extract and _is_music_related(extract, desc, lang) \
                and name_score(art_title) >= threshold:
            if _name_in_extract(extract, art_title):
                return extract

    # ③ 名前単体でスコアリング検索（閾値を下げて最終手段）
    for lang in ['en', 'ja']:
        extract, desc, art_title = _wiki_search_best(
            name, lang, relevance_fn=name_score
        )
        threshold = 0.5 if is_compound else 0.3
        if extract and _is_music_related(extract, desc, lang) \
                and name_score(art_title) >= threshold:
            if _name_in_extract(extract, art_title):
                return extract

    return None


def _get_piece_info(title, composer=''):
    """楽曲情報をWikipediaで取得する。
    タイトル正規化 + 記事タイトルとの単語一致スコアリングで
    正しい楽曲記事を優先的に選ぶ。"""
    if not title:
        return None

    title_norm    = _normalize_piece_title(title)
    # 作曲家の姓だけ抽出（"Johannes Brahms" → "Brahms"）
    composer_last = composer.split()[-1] if composer else ''

    def piece_score(article_title):
        t = _words_overlap(title_norm, article_title, min_len=2)
        c = _words_overlap(composer_last, article_title, min_len=2) \
            if composer_last else 0.0
        return t * 0.65 + c * 0.35

    # ① 英語Wikipedia の正規形タイトル直接参照
    #    例: "Symphony No. 1 (Brahms)"
    if composer_last:
        canonical = f'{title_norm} ({composer_last})'
        extract, description = _wiki_page_summary(canonical, 'en')
        if extract and _is_music_related(extract, description, 'en'):
            return extract

    # ② 作曲家+曲名でスコアリング検索（英語優先）
    if composer:
        for lang in ['en', 'ja']:
            extract, desc, art_title = _wiki_search_best(
                f'{composer} {title_norm}', lang,
                limit=6, relevance_fn=piece_score
            )
            if extract and _is_music_related(extract, desc, lang) \
                    and piece_score(art_title) >= 0.2:
                return extract

    # ③ 曲名のみで検索（閾値なし・最終手段）
    for lang in ['en', 'ja']:
        # まず直接参照
        extract, description = _wiki_page_summary(title_norm, lang)
        if extract and _is_music_related(extract, description, lang):
            return extract
        # 次に検索
        extract, desc, art_title = _wiki_search_best(
            title_norm, lang, relevance_fn=piece_score
        )
        if extract and _is_music_related(extract, desc, lang):
            return extract

    return None


def _fetch_music_info(title, composer, performer, album=''):
    """Wikipedia APIを使って楽曲情報（作曲家・楽曲背景・演奏者）を取得。"""
    cache_key = f"{title}|{composer}|{performer}"
    with _music_info_lock:
        if cache_key in _music_info_cache:
            return _music_info_cache[cache_key]

    # ① 作曲家情報
    composer_info = _get_person_info(composer) or '作曲家情報が見つかりませんでした。'

    # ② 楽曲背景
    piece_background = _get_piece_info(title, composer) or '楽曲情報が見つかりませんでした。'

    # ③ 演奏者情報
    performer_info = _get_person_info(performer) or '演奏者情報が見つかりませんでした。'

    result = {
        'composer_info':    composer_info,
        'piece_background': piece_background,
        'performer_info':   performer_info,
        'source': 'Wikipedia',
    }
    with _music_info_lock:
        _music_info_cache[cache_key] = result
    return result


def get_now_playing_control_html():
    """コントロール付き Now Playing HTML（次の曲・停止ボタン付き）"""
    return """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0">
<title>Qji Control</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: #0a0a0a; color: #f0f0f0;
    font-family: 'Helvetica Neue', Arial, sans-serif;
    display: flex; flex-direction: column;
    align-items: center; justify-content: flex-start;
    min-height: 100vh; padding: 20px 16px 40px;
  }
  #jacket {
    width: 100%; max-width: 360px; aspect-ratio: 1/1;
    border-radius: 12px; overflow: hidden;
    box-shadow: 0 8px 32px rgba(0,0,0,0.7);
    background: #1a1a1a; margin-bottom: 24px; transition: opacity 0.4s;
  }
  #jacket img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .no-image {
    width: 100%; height: 100%; display: flex;
    align-items: center; justify-content: center;
    font-size: 80px; color: #333;
  }
  #info { width: 100%; max-width: 360px; text-align: center; }
  #title {
    font-size: 1.25rem; font-weight: 700; color: #fff;
    margin-bottom: 10px; line-height: 1.4; word-break: break-word;
  }
  .meta-row { font-size: 0.88rem; color: #aaa; margin-bottom: 6px;
    line-height: 1.5; word-break: break-word; }
  .meta-label { color: #666; font-size: 0.75rem; margin-right: 4px; }
  #track-num { font-size: 0.78rem; color: #555; margin-top: 14px; }
  #status-dot {
    display: inline-block; width: 8px; height: 8px;
    background: #1db954; border-radius: 50%; margin-right: 6px;
    animation: pulse 1.8s ease-in-out infinite;
  }
  @keyframes pulse {
    0%,100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.4; transform: scale(0.7); }
  }
  #waiting { margin-top: 60px; color: #444; font-size: 1rem;
    text-align: center; display: none; }
  #waiting .icon { font-size: 3rem; margin-bottom: 12px; }

  /* ── コントロールバー ── */
  #controls {
    display: none; width: 100%; max-width: 360px;
    margin-top: 32px;
    display: flex; flex-direction: column; gap: 14px;
  }
  .ctrl-btn {
    width: 100%; padding: 18px 0; border: none; border-radius: 14px;
    font-size: 1.1rem; font-weight: 600; letter-spacing: 0.04em;
    cursor: pointer; transition: opacity 0.15s, transform 0.1s;
    display: flex; align-items: center; justify-content: center; gap: 10px;
  }
  .ctrl-btn:active { opacity: 0.7; transform: scale(0.97); }
  .ctrl-btn:disabled { opacity: 0.35; transform: none; }
  #btn-next {
    background: #1a2a4a; color: #7eb8f7;
    border: 1px solid #2a4a7a;
  }
  #btn-stop {
    background: #2a1010; color: #f07070;
    border: 1px solid #6a2020;
  }
  /* フィードバックトースト */
  #toast {
    position: fixed; bottom: 36px; left: 50%; transform: translateX(-50%);
    background: #222; color: #ccc; border-radius: 20px;
    padding: 10px 24px; font-size: 0.88rem;
    opacity: 0; transition: opacity 0.3s; pointer-events: none;
    white-space: nowrap;
  }
  #toast.show { opacity: 1; }
  #volume-box {
    background: #14181f; border: 1px solid #2a3040; border-radius: 14px;
    padding: 14px 16px;
  }
  #volume-row {
    display: flex; align-items: center; gap: 12px;
  }
  #volume-icon { font-size: 1.3rem; flex-shrink: 0; }
  #volume-value {
    font-size: 0.85rem; color: #9ab; min-width: 52px; text-align: right;
    flex-shrink: 0; font-variant-numeric: tabular-nums;
  }
  #volume-slider {
    flex: 1; -webkit-appearance: none; appearance: none;
    height: 8px; border-radius: 4px; background: #2a3040; outline: none;
  }
  #volume-slider::-webkit-slider-thumb {
    -webkit-appearance: none; appearance: none;
    width: 26px; height: 26px; border-radius: 50%;
    background: #7eb8f7; cursor: pointer; border: 2px solid #0a0a0a;
  }
  #volume-slider::-moz-range-thumb {
    width: 26px; height: 26px; border-radius: 50%;
    background: #7eb8f7; cursor: pointer; border: 2px solid #0a0a0a;
  }
</style>
</head>
<body>
<div id="waiting"><div class="icon">🎵</div><div>再生待機中...</div></div>
<div id="jacket" style="display:none"><div class="no-image">🎵</div></div>
<div id="info" style="display:none">
  <div id="title">—</div>
  <div class="meta-row"><span class="meta-label">作曲家</span><span id="composer">—</span></div>
  <div class="meta-row"><span class="meta-label">演奏者</span><span id="performer">—</span></div>
  <div class="meta-row"><span class="meta-label">指揮者</span><span id="conductor">—</span></div>
  <div id="track-num"><span id="status-dot"></span><span id="track-pos"></span></div>
</div>

<div id="controls">
  <div id="volume-box">
    <div id="volume-row">
      <span id="volume-icon">🔊</span>
      <input type="range" id="volume-slider" min="-30" max="0" step="1" value="0">
      <span id="volume-value">0 dB</span>
    </div>
  </div>
  <button class="ctrl-btn" id="btn-next" onclick="sendCmd('next')">
    <span style="font-size:1.4rem">⏭</span> 次の曲へ
  </button>
  <button class="ctrl-btn" id="btn-stop" onclick="sendCmd('stop')">
    <span style="font-size:1.4rem">⏹</span> 再生を終了
  </button>
  <div id="recv-note" style="display:none; font-size:0.8rem; line-height:1.5; opacity:0.75; text-align:center; padding:2px 8px;">
    While receiving AirPlay / DLNA, control the tracks (next / stop) from the sending device (iPhone, Mac, BubbleUPnP, etc.).
  </div>
</div>

<div id="toast"></div>

<script>
  let lastImageUrl = '';
  let hasTrack = false;
  let recvMode = false;      // While receiving AirPlay / DLNA ('Next track' / 'Stop' are done on the sending device)

  function update(data) {
    hasTrack = !!(data.title && data.title !== '');
    document.getElementById('waiting').style.display = hasTrack ? 'none' : 'block';
    document.getElementById('jacket').style.display = hasTrack ? 'block' : 'none';
    document.getElementById('info').style.display = hasTrack ? 'block' : 'none';
    document.getElementById('controls').style.display = 'flex';  /* 常時表示 */
    recvMode = !!data.receiver;
    document.getElementById('btn-next').disabled = recvMode;
    document.getElementById('btn-stop').disabled = recvMode;
    document.getElementById('recv-note').style.display = recvMode ? 'block' : 'none';
    const badge = document.getElementById('preset-badge');
    if (data.preset_label) {
      badge.style.display = 'flex';
      document.getElementById('preset-label').textContent = data.preset_label;
    } else {
      badge.style.display = 'none';
    }
    if (!hasTrack) return;

    document.getElementById('title').textContent = data.title || '—';
    document.getElementById('composer').textContent = data.composer || '—';
    document.getElementById('performer').textContent = data.performer || '—';
    document.getElementById('conductor').textContent = data.conductor || '—';
    const pos = (data.track_num && data.total_tracks)
      ? data.track_num + ' / ' + data.total_tracks : '';
    document.getElementById('track-pos').textContent = pos;

    const newUrl = '/jacket?' + data.image_ts;
    if (newUrl !== lastImageUrl && data.has_image) {
      lastImageUrl = newUrl;
      const img = new Image();
      img.onload = function() {
        document.getElementById('jacket').innerHTML =
          '<img src="' + newUrl + '" alt="jacket">';
      };
      img.onerror = function() {
        document.getElementById('jacket').innerHTML =
          '<div class="no-image">🎵</div>';
      };
      img.src = newUrl;
    } else if (!data.has_image) {
      document.getElementById('jacket').innerHTML = '<div class="no-image">🎵</div>';
      lastImageUrl = '';
    }
    if (!draggingVolume && typeof data.gain_db === 'number') {
      renderVolume(data.gain_db);
    }
  }

  function showToast(msg) {
    const t = document.getElementById('toast');
    t.textContent = msg;
    t.classList.add('show');
    setTimeout(() => t.classList.remove('show'), 2000);
  }

  // ── 音量スライダー ──
  let draggingVolume = false;
  let volumeSendTimer = null;
  const volSlider = document.getElementById('volume-slider');
  const volValue = document.getElementById('volume-value');
  const volIcon = document.getElementById('volume-icon');

  function renderVolume(db) {
    volSlider.value = db;
    volValue.textContent = (db > 0 ? '+' : '') + db + ' dB';
    volIcon.textContent = db <= -20 ? '🔈' : (db < 0 ? '🔉' : '🔊');
  }

  function sendVolume(db) {
    fetch('/cmd', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: 'set_volume', value: db})
    }).catch(() => showToast('⚠️  送信できませんでした'));
  }

  volSlider.addEventListener('input', function() {
    draggingVolume = true;
    const db = parseInt(volSlider.value, 10);
    renderVolume(db);
    clearTimeout(volumeSendTimer);
    volumeSendTimer = setTimeout(() => sendVolume(db), 120);  // ドラッグ中は間引いて送信
  });
  volSlider.addEventListener('change', function() {
    sendVolume(parseInt(volSlider.value, 10));
    setTimeout(() => { draggingVolume = false; }, 300);
  });

  function sendCmd(action) {
    if (recvMode) { showToast('📡  While receiving AirPlay / DLNA, please use the sending device'); return; }
    const btn = document.getElementById(action === 'next' ? 'btn-next' : 'btn-stop');
    btn.disabled = true;
    fetch('/cmd', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action: action})
    })
    .then(r => r.json())
    .then(d => {
      if (d && d.result === 'noop' && d.reason === 'receiver') showToast('📡  While receiving AirPlay / DLNA, please use the sending device');
      else if (action === 'next') showToast('⏭  Skipped to the next track');
      else                        showToast('⏹  Playback stopped');
    })
    .catch(() => showToast('⚠️  送信できませんでした'))
    .finally(() => { setTimeout(() => { btn.disabled = recvMode; }, 1500); });
  }

  const evtSrc = new EventSource('/events');
  evtSrc.onmessage = function(e) {
    try { update(JSON.parse(e.data)); } catch(ex) {}
  };
  evtSrc.onerror = function() {
    document.getElementById('waiting').style.display = 'block';
    document.getElementById('jacket').style.display  = 'none';
    document.getElementById('info').style.display    = 'none';
  };
</script>
</body>
</html>"""


# ===== ★★★ Simple access control (Now Playing mirror / cover-selection server) ★★★ =====
import secrets as _secrets
import hmac as _hmac
import ipaddress as _ipaddress
import html as _htmlmod
import urllib.parse as _urlp

NOW_PLAYING_REQUIRE_TOKEN = True      # False: no passcode (the old behaviour)
NOW_PLAYING_ALLOW_PUBLIC_IP = False   # True: also accept connections from outside the home network
_NP_SEC = {'token': _secrets.token_urlsafe(9)}
_GALLERY_SEC = {'token': None, 'count': 0, 'folders': set()}
_NP_SSE = {'n': 0, 'max': 16, 'lock': threading.Lock()}


def _peer_is_local_network(addr):
    """True if the peer is loopback / private / link-local / CGNAT(Tailscale etc.)"""
    try:
        ip = _ipaddress.ip_address(str(addr).split('%')[0])
        if getattr(ip, 'ipv4_mapped', None):
            ip = ip.ipv4_mapped
        if ip.is_loopback or ip.is_private or ip.is_link_local:
            return True
        return ip.version == 4 and ip in _ipaddress.ip_network('100.64.0.0/10')
    except Exception:
        return False


def _token_ok(given, expected):
    try:
        return bool(given) and bool(expected) and _hmac.compare_digest(str(given), str(expected))
    except Exception:
        return False


def _np_sse_acquire():
    with _NP_SSE['lock']:
        if _NP_SSE['n'] >= _NP_SSE['max']:
            return False
        _NP_SSE['n'] += 1
        return True


def _np_sse_release():
    with _NP_SSE['lock']:
        _NP_SSE['n'] = max(0, _NP_SSE['n'] - 1)
# put 6 digits such as '123456' to always use the same PIN (default: random at every start)
NOW_PLAYING_FIXED_PIN = None
NP_LOGIN_MAX_FAILS_PER_IP = 5      # max failed attempts per device (then it is locked for a while)
NP_LOGIN_MAX_FAILS_GLOBAL = 30     # max failed attempts across all devices
NP_LOGIN_WINDOW_SEC = 600          # period (seconds) in which failures are counted; also the lock length
_NP_LOGIN = {'lock': threading.Lock(), 'ip': {}, 'all': []}
_NP_LOGIN_PAGES = ('/', '/index.html', '/control', '/control.html')


def _np_new_pin():
    """a 6-digit numeric PIN that is easy to type on a phone (a long random string is hard to type)"""
    if NOW_PLAYING_FIXED_PIN and str(NOW_PLAYING_FIXED_PIN).isdigit():
        return str(NOW_PLAYING_FIXED_PIN)
    return f"{_secrets.randbelow(10 ** 6):06d}"


def _np_login_locked(addr):
    now = time.time()
    with _NP_LOGIN['lock']:
        _NP_LOGIN['all'] = [t for t in _NP_LOGIN['all'] if now - t < NP_LOGIN_WINDOW_SEC]
        if len(_NP_LOGIN['all']) >= NP_LOGIN_MAX_FAILS_GLOBAL:
            return True
        fails = [t for t in _NP_LOGIN['ip'].get(addr, []) if now - t < NP_LOGIN_WINDOW_SEC]
        _NP_LOGIN['ip'][addr] = fails
        return len(fails) >= NP_LOGIN_MAX_FAILS_PER_IP


def _np_login_record(addr, success):
    with _NP_LOGIN['lock']:
        if success:
            _NP_LOGIN['ip'].pop(addr, None)
        else:
            now = time.time()
            _NP_LOGIN['ip'].setdefault(addr, []).append(now)
            _NP_LOGIN['all'].append(now)


def _np_login_html(next_path, message=''):
    nxt = _htmlmod.escape(next_path if next_path in _NP_LOGIN_PAGES else '/', quote=True)
    msg = ('<p class="err">' + _htmlmod.escape(message) + '</p>') if message else ''
    return ('<!DOCTYPE html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>QjiDSP Remote</title><style>'
            'body{background:#111;color:#eee;font-family:sans-serif;text-align:center;padding:12vh 16px}'
            'input[name=pin]{font-size:2.2em;width:7em;text-align:center;letter-spacing:.25em;padding:.2em;'
            'border-radius:10px;border:1px solid #666;background:#222;color:#fff}'
            'button{font-size:1.3em;margin-top:1em;padding:.6em 2.4em;border-radius:10px;border:0;background:#2a6;color:#fff}'
            '.err{color:#f88}p{color:#bbb}</style></head><body><h2>QjiDSP Remote</h2>'
            '<p>Enter the 6-digit PIN shown in the Qji terminal.</p>' + msg +
            '<form method="POST" action="/login">'
            '<input name="pin" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="6" autocomplete="off" autofocus>'
            '<input type="hidden" name="next" value="' + nxt + '"><br>'
            '<button type="submit">Open</button></form></body></html>')


def _np_print_qr(url):
    """show a QR code a phone can scan if the qrcode library is installed (does nothing otherwise)"""
    try:
        import qrcode
    except ImportError:
        return
    try:
        print('   📷 QR code (scan it with your phone to open the remote directly, no PIN needed):')
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception:
        pass
# ===== ★★★ end of simple access control ★★★ =====


# ===== ★★★ GUI補助アプリ用 API（Now Playing サーバーに追加） ★★★ =====
# ・GET  /api/state            … 現在の状態をJSONで返す
# ・POST /cmd {"action":"dsp_venue","value":"0".."8"}  … 音場切替(0=バイパス)
# ・POST /cmd {"action":"dsp_bypass"[,"value":true|false]} … バイパス切替/指定
# ・POST /cmd {"action":"dac_list"} … DSPの出力先(出力カード)の候補一覧 options:[{key,device,name,type,current}] と、いまの出力先 output(読み取りだけ)
# ・POST /cmd {"action":"dac_set","key":"2"} … 端末の [X]「DSP出力デバイスの再認識」相当。選んだカードでCamillaDSPを再起動する(約5秒。
#       同じカードでも掴み直す。起動できなければ元に戻す)。result: ok / failed(error: write_failed|restored|dsp_down) / busy / error
# ・POST /cmd {"action":"field_set","scene":"v"|null,"level":1..3,"flutter":bool,"loud":bool,"si_off":bool}
#       … 音場プリセット([e])を「状態として」指定(省略した項目は今のまま。キー連打の循環ではない)
# ・POST /cmd {"action":"field_reset"} … 音場プリセットを既定に戻す([e]→[r]相当)
# ・POST /cmd {"action":"filter_preset","preset":"jazz"[,"remember":true]} … フィルター([c]相当)。ローカル再生中のみ。
#       曲を頭から再生し直す。remember=true で「このアルバムに記憶」(固定プリセット以外は、記憶しないと元に戻る)
#       AirPlay受信中も可(接続を保ったまま再起動。記憶は対象外)
# ・POST /cmd {"action":"field_memory","op":"save_track"|"save_album"|"forget_track"|"forget_album"}
#       … 音場プリセット([e])の曲/アルバムへの記憶と消去([e]→[m]の1〜4相当。qji_field_ctl.py の memory_op を使う)
# ・POST /cmd {"action":"airplay_preset","op":"save"|"recall"|"delete","name":"jazz"[,"overwrite":true]}
#       … AirPlay音場メモリー([m])の名前付き保存/呼び出し/削除。AirPlay受信中のみ。呼び出すと接続を保ったまま再起動する
# ・POST /cmd {"action":"profile_preview"} … [s]保存の内容(フィルター・ゲイン等)と推奨の保存単位を返す(何も保存しない)
# ・POST /cmd {"action":"profile_save","unit":"track"|"album"} … [s]キー相当: 音源プロファイルを曲/アルバムに保存
# ・POST /cmd {"action":"source","kind":"random_all"} … メイン画面の「0. すべての曲をランダム再生」を実行。
#       メイン画面で待っていれば即実行。ローカル再生中なら、止めてメニューに戻ってから実行(result:ok, was_playing:true)。
#       それ以外の画面(設定メニュー等)では result:busy / error:not_at_menu(AirPlay/DLNAの受信画面は、下の source 参照)
# ・POST /cmd {"action":"source","kind":"airplay"|"dlna"} … メイン画面の [AP](AirPlayレシーバー)/[DL](UPnP/DLNAレシーバー)を実行。
#       受信名は既定のまま(名前の入力・確認は自動で進む)。受信中は state.menu.receiver が 'airplay'/'dlna'(名前は receiver_name)。
#       始められなかったとき(shairport-sync/gmediarender 未導入・ループバック無し等)は、メニューに戻り、
#       理由が state.menu.receiver_error に60秒だけ出る。受信中に to_menu / 別の source を送ると、受信を止めてから実行する(最大15秒待つ)
# ・POST /cmd {"action":"source","kind":"tempo"|"composer"|"performer"|"conductor"|"genre"|"mood"|"mood_group","value":...}
#       … メイン画面の 1〜6(テンポ/作曲家/演奏者/指揮者/ジャンル/ムード)を、条件を指定して実行(第2段階)。
#       tempo の value は 50〜200(BPM。±10の曲を探す)、mood_group の value は positive|negative|neutral、他は候補の名前。
#       選曲はメイン画面と同じ get_tracks_by_*(上限200曲)。0曲なら result:error / error:no_tracks で、**いまの再生は止めない**。
#       value が不正なら error:invalid_value。それ以外の挙動(止めてから実行・busy 等)は random_all と同じ
# ・POST /cmd {"action":"source_options","kind":"tempo"|"composer"|"performer"|"conductor"|"genre"|"mood"[,"value":BPM]}
#       … 「条件の候補」をDBから返す(読み取り専用。ターミナルには何も出さない。DBの更新時刻でキャッシュ)。
#       composer/performer/conductor/genre/mood → options:[{value,count}](曲数の多い順。mood は groups:[{value,label,count}] も付く)
#       tempo → min/max/tolerance/histogram:[{from,to,count}]。value(BPM)を付けると matches(±tolerance の曲数)も返す
# ・POST /cmd {"action":"source","kind":"keyword","value":"文字"} … メイン画面の [7] キーワード検索(タイトル・アーティスト・作曲者・演奏者・指揮者・ジャンル・ムード・ファイル名・パスを検索、上限200曲)
# ・POST /cmd {"action":"source","kind":"multi","value":{"tempo":{"value":120,"tolerance":10},"composer":"…","performer":"…","conductor":"…","genre":"…","mood":"…","keyword":"…"}}
#       … メイン画面の [8] 複数条件(指定した条件すべてに合う曲。上限500曲)。条件が1つも無い/未知のキーは invalid_value
# ・POST /cmd {"action":"source","kind":"favorites"[,"value":"タグ名"]} / {"kind":"favorite_track","value":"曲のパス"} … [K] お気に入り(ファイルが存在する曲だけ。value が空なら全曲)
#       keyword/multi/favorites/favorite_track も 0曲なら error:no_tracks で、いまの再生は止めない。multi/favorites は current_playback_mode を変えない([8]・[K]と同じ)
# ・POST /cmd {"action":"source_preview","kind":"keyword"|"multi","value":…} … 該当する曲数(count)・実際に再生される曲数(playable)・見本(samples)を返す(再生しない。keyword は reasons=マッチ箇所の内訳も)
# ・POST /cmd {"action":"favorites_list"} … お気に入りの一覧 {count, playable, tags:[{value,count,playable}], items:[{path,title,artist,tags,note,exists}]}(読み取り専用)
# ・POST /cmd {"action":"jacket_albums","scope":"all"|"recent"|"filter"[,"n":10][,"filters":{…}][,"refresh":true]} … ジャケット選曲([J]/[N])のアルバム一覧(読み取り専用)。
#       scope=all: DB全体 / recent: 最近追加した n セット(1〜100) / filter: [8]と同じ条件(composer/performer/conductor/genre/mood/keyword/tempo)。
#       時間がかかるので裏で集め、集計中は result:pending(elapsed つき)を返す → 同じ依頼をくり返すと result:ok と albums:[{id,folder,cover,name,sub,count,added}] が返る
#       (cover=ジャケット画像のパス。GUIは同じPCにあるので直接読む。count=その条件でのアルバム内の曲数。上限1000アルバム。10分間・DB更新まで使い回す)
# ・POST /cmd {"action":"jacket_tracks","folder":"…"} … アルバム(フォルダー)の曲一覧 {count, tracks:[{n,title,artist}]}(開始曲の選択用。読み取り専用)
# ・POST /cmd {"action":"source","kind":"album","value":"フォルダー"[,"start":N]} … アルバムをフォルダーモードで再生([J]で選んだときと同じ。start=開始曲番号(1始まり))。
#       value は DB にある/jacket_albums で返したフォルダーだけ(それ以外は invalid_value)。ターミナルの [J]/[N] のジャケット待ち画面でも受け付ける(待ち画面を抜けてから再生)
# ・POST /cmd {"action":"folder_mode"} … 再生中の曲のフォルダーを再生する。フォルダーが終わったら、元のプレイリストの「中断した曲の頭」から続ける(ターミナルの [f] と同じ)。
#       再生中でなければ busy(not_playing)、すでにフォルダー再生中なら noop(already_folder)
# ・POST /cmd {"action":"queue_add","items":[{"folder":"…"[,"start":N][,"name":"表示名"]},…]} … アルバムの予約。メニュー待ちなら再生せず予約に入れるだけ(waiting:true。queue_play_now で先頭から始める)、
#       GUIから始めたアルバム再生中なら末尾に追加(自然に終わったら順に再生)。それ以外の再生中は追加だけして manual:true(queue_play_now で始める)。
#       端末の [J]/[N] 画面では queue_unavailable。queue_remove{index} / queue_move{index,to} / queue_clear / queue_play_now。予約は state.menu.queue、自動で進むかは queue_run
#       q・GUIの停止・メニューに戻る・別の音源を始める、のどれでも予約は消える(自然に終わったときだけ次へ進む)
# ・POST /cmd {"action":"to_menu"} … 再生を止めてメイン画面に戻る(ローカル再生のみ。メニュー待ちなら noop。戻れなければ timeout)
#       ターミナルの [J]/[N] のジャケット待ち画面(アルバム再生が終わって次の選択を待つ・ブラウザの選択を待つ)にいるときも、その画面を抜けてメインに戻る
# ・GET /api/state の menu: {at_menu, local_session, pending, pending_value, sources[{kind,label,param}]} … メイン画面で待っているか/ローカル再生中か
# ・ラジオ(第3段階): POST /cmd {"action":"radio_stations"} … 局の一覧(読み取り専用)。stations[{url,name,description,country,user,has_preset}]・radio(いま再生中の局)・user_max
#       {"action":"source","kind":"radio","value":"<局のURL>"} … 局を再生(メニュー待ち/ローカル再生中なら止めてから。ラジオ再生中なら局を切替。同じ局なら noop)
#       {"action":"radio_add","name","url"[,"description","country"]} … 自分の局を追加(~/.qji/radio_stations.json に保存。http/httpsのみ。ok/exists/error invalid_value・limit)
#       {"action":"radio_remove","url"} … 自分で追加した局を削除(標準の局は error:builtin)
#       ラジオ再生中は filter_preset も使える(state.filter.mode='radio'。ストリームを接続し直して反映。remember は対象外)
#       ラジオ再生中は stop / to_menu / 別の source で止まる(従来は端末の [q] だけだった)。next は noop(ラジオに次の曲は無い)
#       GET /api/state の radio: {active, name, url, country, description}、menu.radio_active
# 既存の next / stop / set_volume もそのまま使える。認証は既存の合言葉(Cookie: qji_np=...)。
# GUI アプリは ~/.qji/gui.json（権限600）からポートと合言葉を読む。
QJIDSP_VERSION = '2.0.0'   # QjiDSP の製品バージョン(リポジトリの VERSION ファイルと同じ値)
GUI_API_VERSION = 2
_GUI_INFO_DIR = os.path.expanduser('~/.qji')
_GUI_INFO_PATH = os.path.join(_GUI_INFO_DIR, 'gui.json')
_gui_info_atexit_registered = False


def _dsp_switch_busy():
    """音場切替の最中なら True（状態取得用。ロックを一瞬だけ試す）"""
    if _DSP_SWITCH_LOCK.acquire(blocking=False):
        _DSP_SWITCH_LOCK.release()
        return False
    return True


def _gui_jacket_version():
    """いま表示中のジャケット画像の「版」。ファイルの更新時刻とサイズを含むので、
    Changes are detected even when the file is overwritten under the same name (e.g. between tracks in folder playback)."""
    with info_display_lock:
        _p = current_image_path
    if not _p:
        return None
    try:
        _st = os.stat(_p)
        return f'{_p}|{_st.st_mtime_ns}|{_st.st_size}'
    except OSError:
        return None


def _gui_api_state():
    with info_display_lock:
        info = current_track_info.copy()
    venue = current_dsp_venue
    return {
        'api_version': GUI_API_VERSION,
        'version': QJIDSP_VERSION,
        'pid': os.getpid(),
        'dsp_active': bool(dsp_mode_active),
        'venue': venue,
        'venue_label': DSP_VENUE_LABELS.get(venue, '') if venue else '',
        'bypass': venue == '0',
        'switching': _dsp_switch_busy(),
        'output': _gui_output_state(),   # DSPの出力先(出力カード)。GUIの「出力カードの再設定」で表示
        'venues': dict(DSP_VENUE_LABELS),
        'gain_db': get_live_gain_db(),
        'live_gain_enabled': bool(is_live_gain_enabled()),
        'output_volume_db': CURRENT_VOLUME,
        'field': _gui_field_state(),
        'gapless': bool((_gui_qobuz_info() if _gui_qobuz_mod() else {}).get('gapless', gapless_mode_enabled)),   # ギャップレス再生(Qobuz中は Qobuz 側の設定)
        'jacket_ver': _gui_jacket_version(),
        'filter': _gui_filter_state(),
        'airplay': _gui_airplay_state(),
        'radio': _gui_radio_state(),
        'qobuz': _gui_qobuz_info(),
        'menu': _gui_menu_state(),
        'preset': current_filter_preset,
        'preset_label': FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset),
        'track': {
            'title': info.get('title', ''),
            'composer': info.get('composer', ''),
            'performer': info.get('performer', ''),
            'conductor': info.get('conductor', ''),
            'album': info.get('album', ''),
            'mode': info.get('mode', ''),
            'track_num': info.get('track_num', 0),
            'total_tracks': info.get('total_tracks', 0),
        },
    }


def _gui_redraw_cover_badge():
    """音場切替後に、ジャケット画面(feh)のバッジだけを再描画する（曲の頭出しはしない）。
    Same processing as the key operation ([1]-[8]). A failure does not affect playback."""
    try:
        _qm = _gui_qobuz_mod()
        if _qm is not None:         # Qobuz中: Qobuzのジャケット画面を描き直す(ローカル曲の画像を出さない)
            _qm.gui_redraw_cover()
            return
        _trk = current_playing_track.get('path') if current_playing_track else None
        if not _trk:
            return
        _img = find_cover_image_safe(_trk)
        if not _img:
            return
        with info_display_lock:
            _info_copy = current_track_info.copy()
        _feh = current_processes.get('feh')
        if _feh and _feh.poll() is None:
            try:
                _feh.terminate()
                _feh.wait(timeout=1)
            except Exception:
                pass
        current_processes['feh'] = show_cover_image_with_info(_img, _info_copy)
    except Exception as _e:
        terminal_print(f"⚠️ Failed to update the cover-art badge: {_e}")


def _gui_api_dsp_command(data):
    """POST /cmd の dsp_venue / dsp_bypass を処理する。戻り値は応答JSON用のdict。
    result: ok / noop (already in that state) / failed / busy (switching) / error"""
    def _cur():
        return {'venue': current_dsp_venue,
                'venue_label': DSP_VENUE_LABELS.get(current_dsp_venue, '') if current_dsp_venue else '',
                'bypass': current_dsp_venue == '0'}
    action = data.get('action', '')
    if not dsp_mode_active:
        return dict(_cur(), result='error', error='dsp_not_active')
    if action == 'dsp_venue':
        _v = str(data.get('value', '')).strip()
        if _v not in DSP_VENUE_LABELS:
            return dict(_cur(), result='error', error='invalid_value')
    else:
        _want = data.get('value', None)
        if _want is not None and not isinstance(_want, bool):
            return dict(_cur(), result='error', error='invalid_value')
    if not _DSP_SWITCH_LOCK.acquire(blocking=False):
        return dict(_cur(), result='busy')
    try:
        if action == 'dsp_venue':
            if current_dsp_venue == _v:
                return dict(_cur(), result='noop')
            _ok = toggle_dsp_bypass() if _v == '0' else switch_dsp_venue(_v)
        else:
            if _want is not None and _want == (current_dsp_venue == '0'):
                return dict(_cur(), result='noop')
            _ok = toggle_dsp_bypass()
        if _ok:
            _gui_redraw_cover_badge()
        return dict(_cur(), result='ok' if _ok else 'failed')
    except Exception as _e:
        terminal_print(f"⚠️ Error while switching the sound field from the GUI: {_e}")
        return dict(_cur(), result='failed')
    finally:
        _DSP_SWITCH_LOCK.release()


_FIELD_API_LOCK = threading.Lock()   # GUI(API)側の「読む→変える→書く」を1つずつにする


def _gui_field_available():
    return (_qjifield is not None and hasattr(_qjifield, 'snapshot')
            and hasattr(_qjifield, 'apply_snapshot'))


def _gui_field_state():
    """音場プリセット([e])の現在の状態。qji_field_ctl.py が無い場合は {'available': False}"""
    if not _gui_field_available():
        return {'available': False}
    try:
        snap = _qjifield.snapshot()
        src = getattr(_qjifield, '_state', {}).get('source')
        return {
            'available': True,
            'wobble_link': bool(_qjifield.WOBBLE_LINK),
            'wobble_effective': bool(dsp_mode_active and str(current_dsp_venue) in ('7', '8')),
            'scene': snap.get('scene'),
            'level': snap.get('level'),
            'flutter': bool(snap.get('flutter')),
            'loud': bool(snap.get('loud')),
            'si_off': bool(snap.get('si_off')),
            'label': _qjifield.current_label(),
            'memory': (_qjifield.memory_status() if hasattr(_qjifield, 'memory_status') else None),
            'source': src,
            'source_label': getattr(_qjifield, 'SOURCE_LABELS', {}).get(src, ''),
            'level_names': list(_qjifield.LEVEL_NAMES),
            'scenes': [{'key': k, 'label': v.get('label', k),
                        'levels': len(v.get('levels', _qjifield.LEVELS))}
                       for k, v in _qjifield.SCENES.items()],
        }
    except Exception:
        return {'available': False}


def _gui_api_field_command(data):
    """POST /cmd の field_set / field_reset を処理する。
    result: ok / noop (already in that state) / error.
    When eq_pending=True, the instrument / vocal EQ part takes effect from the next track or a reload (wet, wobble and volume-linking take effect immediately)."""
    action = data.get('action', '')
    if not _gui_field_available():
        return {'result': 'error', 'error': 'field_unavailable'}

    def _err(code):
        return {'result': 'error', 'error': code, 'field': _gui_field_state()}

    scenes = _qjifield.SCENES
    link = bool(_qjifield.WOBBLE_LINK)

    def _eq_sig(r):
        sc = scenes.get(r.get('scene'))
        return (r.get('scene'), r.get('level')) if sc and sc.get('eq') else None

    with _FIELD_API_LOCK:
        try:
            before = _qjifield.snapshot()
            if action == 'field_reset':
                new = {'scene': None, 'level': 1, 'flutter': _qjifield.DEFAULT_FLUTTER,
                       'loud': _qjifield.DEFAULT_LOUD, 'si_off': False}
            else:
                new = dict(before)
                if 'scene' in data:
                    sc = data['scene']
                    if sc in (None, ''):
                        new['scene'], new['level'] = None, 1
                    elif isinstance(sc, str) and sc in scenes:
                        if not link and sc in ('w', 'n'):
                            return _err('not_supported')
                        new['scene'], new['level'] = sc, 1
                    else:
                        return _err('invalid_scene')
                if 'level' in data:
                    lv = data['level']
                    if isinstance(lv, bool) or not isinstance(lv, int) or new['scene'] is None:
                        return _err('invalid_level')
                    if not 1 <= lv <= len(scenes[new['scene']].get('levels', _qjifield.LEVELS)):
                        return _err('invalid_level')
                    new['level'] = lv
                for k in ('flutter', 'loud', 'si_off'):
                    if k in data:
                        if not isinstance(data[k], bool):
                            return _err('invalid_value')
                        if k in ('flutter', 'loud') and not link:
                            return _err('not_supported')
                        new[k] = data[k]
            if all(new.get(k) == before.get(k) for k in ('scene', 'level', 'flutter', 'loud', 'si_off')):
                return {'result': 'noop', 'eq_pending': False, 'field': _gui_field_state()}
            _qjifield.apply_snapshot(new, source='manual')
            after = _qjifield.snapshot()
            eq_pending = (_eq_sig(before) != _eq_sig(after)
                          or bool(before.get('si_off')) != bool(after.get('si_off')))
            terminal_print(f"\n   🎛 [GUI] Sound-field preset: {_qjifield.current_label()}")
            return {'result': 'ok', 'eq_pending': eq_pending, 'field': _gui_field_state()}
        except Exception as _e:
            terminal_print(f"⚠️ Error while changing the sound-field preset from the GUI: {_e}")
            return _err('failed')


# ---- フィルター([c]キー相当) ----
# [c]のメニュー(_do_filter_select)と同じ10種。ラジオ/AirPlay/DLNAは別のキー処理なので、今回はローカル再生のみ対応。
_GUI_FILTER_KEYS = ['musikverein', 'piano', 'chamber', 'vocal', 'jazz', 'calm', 'deep',
                    'spatial', 'vinyl_emotion', 'radio']
_GUI_LOCAL_MODES = ('tempo', 'composer', 'performer', 'conductor', 'genre', 'mood', 'folder', 'keyword')
_FILTER_API_LOCK = threading.Lock()


def _gui_local_playing():
    """ローカル再生中(曲情報があり、再生モードがローカル系)かどうか。再生が止まると曲情報は空になる。"""
    with info_display_lock:
        _fp = current_track_info.get('file_path')
        _md = current_track_info.get('mode')
    return bool(_fp) and _md in _GUI_LOCAL_MODES and not stop_playback


def _gui_filter_mode():
    """フィルター変更の方式: 'airplay'(接続を保って再起動) / 'radio'(ストリームを接続し直す) / 'local'(曲を頭から再生し直す) / None(変更不可)"""
    if _gui_qobuz_mod() is not None:
        return 'qobuz'      # Qobuz([c]と同じ): Qobuz側のフィルター設定を書き換え、再生中なら曲を頭から再生し直す
    if _airplay_active:
        return 'airplay'
    if _gui_radio_active:
        return 'radio'      # ラジオ([c]と同じ): フィルターを書き換え、ストリームを接続し直して反映する
    return 'local' if _gui_local_playing() else None


def _gui_filter_can_change():
    _m = _gui_filter_mode()
    if _m == 'qobuz':       # 曲を再生している間だけ(止まっている間は、アルバムごとの自動判定が選び直すため)
        return bool(_gui_qobuz_info().get('playing'))
    return _m is not None


def _gui_filter_state():
    _cur = current_filter_preset
    if _gui_filter_mode() == 'qobuz':       # Qobuz中の実際のフィルターは、Qobuz側の設定(アルバムの自動判定で変わる)
        _cur = _gui_qobuz_info().get('filter_preset') or current_filter_preset
    return {
        'preset': _cur,
        'label': FILTER_PRESET_LABELS.get(_cur, _cur),
        'presets': [{'key': k, 'label': FILTER_PRESET_LABELS.get(k, k)} for k in _GUI_FILTER_KEYS],
        'sticky': list(_STICKY_FILTER_PRESETS),   # 自動判定(SI/ジャンル)に上書きされない固定プリセット
        'can_change': _gui_filter_can_change(),
        'mode': _gui_filter_mode(),
    }


def _gui_remember_filter_for_album(new_preset):
    """[c]の「このアルバムに記憶させますか？(y)」と同じ処理(GUI用)。
    Writes filter_preset to the tracks of the same album / folder in music_mood_db.json, and updates the in-memory track list too.
    Note: same logic as inside _do_filter_select (kept separately for the GUI, without touching the existing code).
    Returns: (number of tracks recorded, error code or None)"""
    with info_display_lock:
        _ti = current_track_info.copy()
    album = _ti.get('album', '')
    folder = os.path.dirname(_ti.get('file_path', ''))
    if not (album or folder):
        return 0, 'no_album'
    if not os.path.exists(DATABASE_FILE):
        return 0, 'no_db'
    try:
        with open(DATABASE_FILE, 'r', encoding='utf-8') as f:
            db = json.load(f)
        if not isinstance(db, list):
            return 0, 'bad_db'
        folder_norm = os.path.normpath(folder) if folder else ''

        def _match(t):
            return ((album and t.get('album', '') == album)
                    or (folder_norm and os.path.normpath(os.path.dirname(t.get('path', ''))) == folder_norm))

        def _apply(t):
            t['filter_preset'] = new_preset
            ap = t.get('audio_profile')
            if isinstance(ap, dict) and 'filter_preset' in ap:   # [s]保存済みの個別プロファイルも揃える
                ap['filter_preset'] = new_preset

        updated = 0
        for t in db:
            if _match(t):
                _apply(t)
                updated += 1
        if updated == 0:
            return 0, 'not_found'
        _tmp = DATABASE_FILE + '.tmp'
        with open(_tmp, 'w', encoding='utf-8') as f:
            json.dump(db, f, ensure_ascii=False, indent=2)
        os.replace(_tmp, DATABASE_FILE)   # 書き込み途中の状態を残さない
        for lst in (current_playlist, current_folder_tracks):   # 再生し直し時に SI が上書きしないよう、メモリ側も揃える
            for t in lst:
                if _match(t):
                    _apply(t)
        return updated, None
    except Exception as _e:
        return 0, f'db_error: {_e}'


def _gui_api_filter_command(data):
    """POST /cmd の filter_preset を処理する。[c]と同じく、変更後に曲を頭から再生し直して反映する。
    "remember": true also does "remember for this album". Except for the fixed presets (calm/deep/spatial/vinyl_emotion/radio),
    a choice that is not remembered reverts to the automatic SI / genre detection when playback restarts (Qji's design).
    result: ok / noop / error(invalid_preset, not_local_playback)"""
    global current_filter_preset, replay_requested, _gui_airplay_restart, _gui_radio_restart
    key = data.get('preset')
    remember = data.get('remember', False)
    if not isinstance(key, str) or key not in _GUI_FILTER_KEYS or not isinstance(remember, bool):
        return {'result': 'error', 'error': 'invalid_preset', 'filter': _gui_filter_state()}
    if not _gui_filter_can_change():
        return {'result': 'error', 'error': 'not_local_playback', 'filter': _gui_filter_state()}
    if _gui_filter_mode() == 'qobuz':
        # Qobuz([c]と同じ): 手動選択にして(自動検出をロック)、再生中なら今の曲を頭から再生し直す。
        # Qobuzの曲は実ファイルを持たないので、アルバムへの記憶(remember)は対象外(保存は端末の [s]・[e]→[m])。
        _qm = _gui_qobuz_mod()
        with _FILTER_API_LOCK:
            _r = _qm.gui_set_filter(key) if _qm is not None else 'inactive'
        if _r == 'noop':
            return {'result': 'noop', 'mode': 'qobuz', 'filter': _gui_filter_state()}
        if _r != 'ok':
            return {'result': 'error', 'error': 'not_local_playback', 'filter': _gui_filter_state()}
        terminal_print(f"\n   🎛 [GUI] Filter changed: {FILTER_PRESET_LABELS.get(key, key)}"
                       "(Qobuz: restarting the track from the beginning)")
        return {'result': 'ok', 'mode': 'qobuz', 'replayed': True, 'filter': _gui_filter_state()}
    if _gui_filter_mode() == 'airplay':
        # AirPlay([c]と同じ): フィルターを書き換え、AirPlay接続を保ったままストリームを再起動する。
        # AirPlayは曲を持たないので、アルバムへの記憶(remember)は対象外。
        with _FILTER_API_LOCK:
            if key == current_filter_preset:
                return {'result': 'noop', 'mode': 'airplay', 'filter': _gui_filter_state()}
            current_filter_preset = key
            _gui_airplay_restart = True   # AirPlayループが再起動する([m]の呼び出し・[c]と同じ経路)
        terminal_print(f"\n   🎛 [GUI] Filter changed: {FILTER_PRESET_LABELS.get(key, key)}"
                       "(restarting while keeping the AirPlay connection)")
        return {'result': 'ok', 'mode': 'airplay', 'replayed': False, 'restarted': True,
                'filter': _gui_filter_state()}
    if _gui_filter_mode() == 'radio':
        # ラジオ([c]と同じ): フィルターを書き換え、ストリームを接続し直して反映する(事前バッファ等で十数秒かかる)。
        # ラジオは曲(アルバム)を持たないので、アルバムへの記憶(remember)は対象外。局ごとの保存は端末の [s]。
        with _FILTER_API_LOCK:
            if key == current_filter_preset:
                return {'result': 'noop', 'mode': 'radio', 'filter': _gui_filter_state()}
            current_filter_preset = key
            _gui_radio_restart = True   # ラジオ本体のループが、接続し直す
        terminal_print(f"\n   🎛 [GUI] Filter changed: {FILTER_PRESET_LABELS.get(key, key)}"
                       "(reconnecting the radio)")
        return {'result': 'ok', 'mode': 'radio', 'replayed': False, 'restarted': True,
                'filter': _gui_filter_state()}
    with _FILTER_API_LOCK:
        if key == current_filter_preset and not remember:
            return {'result': 'noop', 'filter': _gui_filter_state()}
        r = {'result': 'ok', 'mode': 'local'}
        if remember:   # 先に記憶(メモリ上の曲リストも更新)してから再生し直す
            n, err = _gui_remember_filter_for_album(key)
            r['remembered'] = n
            if err:
                r['remember_error'] = err
        changed = key != current_filter_preset
        if changed:
            current_filter_preset = key
            replay_requested = True   # [c]と同じ: 現在の曲を頭から再生し直してフィルターを反映
        r['replayed'] = changed
    if changed:
        terminal_print(f"\n   🎛 [GUI] Filter changed: {FILTER_PRESET_LABELS.get(key, key)}"
                       + (f"(remembered for this album: {r.get('remembered', 0)} tracks)" if remember and not r.get('remember_error') else '')
                       + "(restarting the track from the beginning)")
    elif remember:
        terminal_print(f"\n   🎛 [GUI] Filter remembered for this album: {FILTER_PRESET_LABELS.get(key, key)} ({r.get('remembered', 0)} tracks)")
    r['filter'] = _gui_filter_state()
    return r


def _gui_api_field_memory_command(data):
    """POST /cmd の field_memory を処理する。[e]→[m]の1〜4と同じ処理(qji_field_ctl.memory_op)を呼ぶ。
    result: ok (saved / cleared) / noop (nothing to clear) / error"""
    op = data.get('op')
    if not _gui_field_available() or not hasattr(_qjifield, 'memory_op'):
        return {'result': 'error', 'error': 'field_memory_unavailable'}   # qji_field_ctl.py が古い/無い
    if op not in ('save_track', 'save_album', 'forget_track', 'forget_album'):
        return {'result': 'error', 'error': 'invalid_op', 'field': _gui_field_state()}
    msgs = []
    with _FIELD_API_LOCK:
        try:
            res = _qjifield.memory_op(op, say=msgs.append, mark_saved=False)
        except Exception as _e:
            terminal_print(f"⚠️ Error while remembering the sound-field preset from the GUI: {_e}")
            return {'result': 'error', 'error': 'failed', 'field': _gui_field_state()}
    for m in msgs:
        terminal_print(f"\n   [GUI] {m.strip()}")
    out = {'saved': 'ok', 'forgotten': 'ok', 'none': 'noop'}.get(res, 'error')
    r = {'result': out, 'detail': res, 'message': ' '.join(m.strip() for m in msgs), 'field': _gui_field_state()}
    if out == 'error':
        r['error'] = {'no_track': 'not_local_playback', 'failed': 'failed', 'invalid': 'invalid_op'}.get(res, 'failed')
    return r


_PROFILE_API_LOCK = threading.Lock()


def _gui_api_profile_command(data):
    """POST /cmd の profile_preview / profile_save を処理する。[s]キー(_do_save_profile)と同じ関数を使い、
    The terminal dialogue (entering the save unit, screen output) replaced by API arguments.
    result: ok / error(not_local_playback, no_file_path, invalid_unit, not_found, failed)"""
    global current_gain_preset, _gain_preset_auto_linked_jazz
    action = data.get('action')
    if not _gui_local_playing():
        return {'result': 'error', 'error': 'not_local_playback'}
    with info_display_lock:
        _ti = current_track_info.copy()
    title, album, genre = _ti.get('title', '---'), _ti.get('album', ''), _ti.get('genre', '')
    file_path = _ti.get('file_path', '')
    folder = os.path.dirname(file_path)
    if not file_path:
        return {'result': 'error', 'error': 'no_file_path'}
    # [s]と同じ前処理: jazz自動昇格ゲインの取り残しを、保存の直前に解消する
    _stale_jazz = (_gain_preset_auto_linked_jazz and current_filter_preset != 'jazz'
                   and current_gain_preset == 'jazz_pop')
    if action == 'profile_preview':
        prof = _collect_audio_profile()
        if _stale_jazz:
            prof['gain_preset'] = 'classical'   # 表示だけ補正(保存するときに実際に直る)
        gp = {'classical': 'Classical (0 dB)', 'general': 'General (-1.5 dB)', 'jazz_pop': 'Pop (-3.5 dB)',
              'loud': 'Loud (-5 dB)'}.get(prof['gain_preset'], prof['gain_preset'])
        lines = [f"Filter: {FILTER_PRESET_LABELS.get(prof['filter_preset'], prof['filter_preset'])}",
                 f"Input gain: {gp}",
                 f"Output gain: {CURRENT_VOLUME:+d} dB",
                 f"Musikverein effect: {'ON' if prof['musikverein_room_effects'] else 'OFF'}",
                 f"Air Layer: {'ON' if prof['air_particle_layer'] else 'OFF'}",
                 f"Echo mode: {prof['echo_mode']}",
                 f"Tinnitus reduction: {'ON' if prof['tinnitus_reduction_mode'] else 'OFF'}"]
        sp = prof.get('si_params') or {}
        if sp.get('acoustic_space'):
            lines.append(f"Acoustic space: {sp['acoustic_space']}")
        if sp.get('eq'):
            lines.append('EQ delta: ' + ', '.join(f'{k} {v:+.1f}' for k, v in sp['eq'].items() if abs(v) >= 0.1))
        return {'result': 'ok', 'title': title, 'album': album, 'lines': lines,
                'suggested': _suggest_save_granularity(title, genre, album)}
    unit = data.get('unit')
    if unit not in ('track', 'album'):
        return {'result': 'error', 'error': 'invalid_unit'}
    with _PROFILE_API_LOCK:
        try:
            if _stale_jazz:
                current_gain_preset = 'classical'
                _gain_preset_auto_linked_jazz = False
            profile = _collect_audio_profile()
            if unit == 'track':
                ok = _save_audio_profile_to_track(file_path, profile)
                if ok:
                    _sync_profile_to_memory(profile, file_path=file_path)
                n = 1 if ok else 0
                tgt = title
            else:
                n = _save_audio_profile_to_db(album, folder, profile)
                if n > 0:
                    _sync_profile_to_memory(profile, album=album, folder=folder)
                tgt = album or os.path.basename(folder) or 'Unknown'
        except Exception as _e:
            terminal_print(f"⚠️ Error while saving the track profile from the GUI: {_e}")
            return {'result': 'error', 'error': 'failed'}
    if n <= 0:
        return {'result': 'error', 'error': 'not_found' if unit == 'album' else 'failed'}
    terminal_print(f"\n   💾 [GUI] Saved the profile for \"{tgt[:40]}\"{' (' + str(n) + ' tracks)' if unit == 'album' else ''}"
                   "(it will be applied automatically from the next playback)")
    return {'result': 'ok', 'saved': n, 'unit': unit, 'target': tgt}


_APF_API_LOCK = threading.Lock()
_gui_apf_cache = (None, {})   # (ファイルの更新時刻, 内容): 状態取得のたびにファイルを読み直さないため


def _gui_apf_load_cached():
    global _gui_apf_cache
    try:
        mt = os.stat(_AIRPLAY_FIELDS_PATH).st_mtime_ns
    except OSError:
        mt = None
    if mt is not None and _gui_apf_cache[0] == mt:
        return _gui_apf_cache[1]
    data = _apf_load()
    _gui_apf_cache = (mt, data)
    return data


def _gui_airplay_state():
    """AirPlay音場メモリー([m])の状態。presets は保存順。current はいまの設定の要約(AirPlay受信中のみ)。"""
    try:
        presets = _gui_apf_load_cached()
        cur = ''
        if _airplay_active:
            cur = _apf_summary(_apf_capture(_si_instance if SI_AVAILABLE else None))
        return {'active': bool(_airplay_active), 'current': cur, 'name_max': _APF_NAME_MAX,
                'presets': [{'name': n, 'summary': _apf_summary(r), 'saved': r.get('saved', '')}
                            for n, r in presets.items()]}
    except Exception:
        return {'active': bool(_airplay_active), 'current': '', 'name_max': _APF_NAME_MAX, 'presets': []}


def _gui_api_airplay_command(data):
    """POST /cmd の airplay_preset を処理する。[m]の保存/呼び出し/削除と同じ関数(_apf_*)を使う。
    result: ok / exists (same name exists and overwrite not given) / busy / error (not_airplay, invalid_op, invalid_name, not_found, save_failed)"""
    global _gui_airplay_restart
    op = data.get('op')
    if op not in ('save', 'recall', 'delete'):
        return {'result': 'error', 'error': 'invalid_op'}
    if not _airplay_active:
        return {'result': 'error', 'error': 'not_airplay'}
    raw = data.get('name')
    name = ''.join(ch for ch in raw if ch.isprintable()).strip()[:_APF_NAME_MAX] if isinstance(raw, str) else ''
    if not name:
        return {'result': 'error', 'error': 'invalid_name'}
    si = _si_instance if SI_AVAILABLE else None
    with _APF_API_LOCK:
        presets = _apf_load()
        if op == 'save':
            if name in presets and data.get('overwrite') is not True:
                return {'result': 'exists', 'name': name, 'airplay': _gui_airplay_state()}
            presets[name] = _apf_capture(si)
            if not _apf_save(presets):
                return {'result': 'error', 'error': 'save_failed'}
            terminal_print(f"\n   💾 [GUI] Saved to AirPlay sound-field memory \"{name}\": {_apf_summary(presets[name])}")
            return {'result': 'ok', 'op': op, 'name': name, 'summary': _apf_summary(presets[name]),
                    'airplay': _gui_airplay_state()}
        if name not in presets:
            return {'result': 'error', 'error': 'not_found', 'airplay': _gui_airplay_state()}
        if op == 'delete':
            presets.pop(name, None)
            if not _apf_save(presets):
                return {'result': 'error', 'error': 'save_failed'}
            terminal_print(f"\n   🗑 [GUI] Deleted AirPlay sound-field memory \"{name}\"")
            return {'result': 'ok', 'op': op, 'name': name, 'airplay': _gui_airplay_state()}
        # recall: DSP音場の切替(約4秒)を含むことがあるため、他の切替と排他にする
        if not _DSP_SWITCH_LOCK.acquire(blocking=False):
            return {'result': 'busy'}
        try:
            _apf_apply(presets[name], si)
        finally:
            _DSP_SWITCH_LOCK.release()
        _gui_airplay_restart = True   # AirPlayループが[m]の呼び出し後と同じ再起動を行う
        terminal_print(f"\n   ✅ [GUI] Recalled AirPlay sound-field memory \"{name}\": {_apf_summary(presets[name])}")
        return {'result': 'ok', 'op': op, 'name': name, 'summary': _apf_summary(presets[name]),
                'airplay': _gui_airplay_state()}


def _gui_api_write_info():
    """~/.qji/gui.json（権限600）にポートと合言葉を書き出す。GUI補助アプリはこれを読んで接続する。"""
    global _gui_info_atexit_registered
    try:
        os.makedirs(_GUI_INFO_DIR, mode=0o700, exist_ok=True)
        try:
            os.chmod(_GUI_INFO_DIR, 0o700)
        except Exception:
            pass
        _data = {
            'api_version': GUI_API_VERSION,
        'version': QJIDSP_VERSION,
            'pid': os.getpid(),
            'host': '127.0.0.1',
            'port': NOW_PLAYING_PORT,
            'token': _NP_SEC.get('token'),
            'pin': _NP_SEC.get('pin'),
            'cookie_name': 'qji_np',
            'require_token': bool(NOW_PLAYING_REQUIRE_TOKEN),
            'started': int(time.time()),
        }
        _tmp = _GUI_INFO_PATH + '.tmp'
        _fd = os.open(_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(_fd, 0o600)
        except Exception:
            pass
        with os.fdopen(_fd, 'w', encoding='utf-8') as _f:
            json.dump(_data, _f, ensure_ascii=False)
        os.replace(_tmp, _GUI_INFO_PATH)
        if not _gui_info_atexit_registered:
            atexit.register(_gui_api_remove_info)
            _gui_info_atexit_registered = True
    except Exception as _e:
        print(f"⚠️ Could not write the connection info for the GUI ({_GUI_INFO_PATH}): {_e}")


def _gui_api_remove_info():
    """自分(このプロセス)が書いた接続情報だけを削除する"""
    try:
        with open(_GUI_INFO_PATH, 'r', encoding='utf-8') as _f:
            _d = json.load(_f)
        if _d.get('pid') == os.getpid():
            os.remove(_GUI_INFO_PATH)
    except Exception:
        pass
def _gui_stop_all_playback():
    """/cmd の stop と同じ処理(再生プロセス・Qobuz/SoundCloud/YouTube Music への停止指示)。"""
    global stop_playback, _gui_radio_stop, _gui_radio_leave, _gui_radio_next
    import sys as _sys
    stop_playback = True
    if _gui_radio_active:       # ラジオ: ループへ「止めてメニューへ戻る」を伝える(プロセスだけ止めると「切断」扱いになる)
        with _GUI_MENU_LOCK:
            _gui_radio_leave, _gui_radio_next, _gui_radio_stop = True, None, True
    for proc in list(current_processes.values()):
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
    # Qobuz: _stop_flag + 全プリバッファ中断
    _qobuz = _sys.modules.get('qji_qobuzdsp')
    if _qobuz:
        _qobuz._stop_flag = True
        _qobuz._gui_abort = True      # 複数アルバム/プレイリストも続けて再生しない(新しい再生の依頼で解除される)
        try: _qobuz._pb_abort_all()
        except Exception: pass
    # SoundCloud: remote フラグ + terminate
    _sc = _sys.modules.get('qji_soundcloud')
    if _sc:
        _sc._remote_stop_flag = True
        for proc in list(_sc._procs.values()):
            if proc and proc.poll() is None:
                try: proc.terminate()
                except Exception: pass
    # YouTube Music: remote フラグ + terminate
    _yt = _sys.modules.get('qji_ytmusic')
    if _yt:
        _yt._remote_stop_flag = True
        for proc in list(_yt._procs.values()):
            if proc and proc.poll() is None:
                try: proc.terminate()
                except Exception: pass

# ===== ★ 音源選択の土台: メイン画面をキーボードとGUIの両方から操作する =====
# メイン画面の input() を _gui_menu_input() に置き換え、キー入力とGUIからの依頼を同時に待つ。
# GUIからの依頼(pending)は「メイン画面で待っている最中」か「ローカル再生を止めた直後」にだけ受け付け、
# 20秒以内にメニューへ戻らなければ捨てる(後から突然始まらないように)。
_GUI_MENU_LOCK = threading.RLock()
_gui_menu_waiting = False       # メイン画面の入力待ちの最中なら True
_gui_menu_pending = None        # GUIからの依頼 {'kind':..., 'ts':...}
# ── AirPlay / DLNA レシーバー(GUIから開始・停止) ──
_gui_receiver_kind = None       # 'airplay' / 'dlna': 受信画面にいる間(キーボードから入った場合も)。GUIが「受信中」と表示し、止められる
_gui_receiver_auto = False      # GUIから始めたとき True: 名前の入力などの入力待ちを、既定値で自動的に進める(端末を触らなくてよい)
_gui_receiver_stop = False      # GUIからの「受信を止めてメニューへ」の依頼(AirPlay/DLNA のキー待ちループが見る)
_gui_receiver_name = ''         # 受信中の名前(iPhone/Mac や BubbleUPnP の一覧に出る名前)
_gui_receiver_error = None      # (理由, 時刻): 受信を始められなかった理由。GUIが一定時間だけ表示する
_GUI_RECEIVER_ERROR_TTL = 60.0
_gui_play_session = False       # ローカル再生(play_music_with_mode_switching)の最中なら True
_GUI_MENU_PENDING_TTL = 20.0
_gui_menu_stdin_buf = b''
# kind → メイン画面の選択肢に相当する入力。
# param を持つもの(第2段階)は「条件(value)つき」: メイン画面の 1〜6 の入力+cursesの選択を省き、
# 同じ検索関数(get_tracks_by_*)で作った曲リストを、_gui_play_conditional_source() が再生する。
_GUI_SRC_SENTINEL = '\x00gui-source'   # キーボードからは入力できない値(メニューの選択肢と衝突しない)
_GUI_SRC_LIMIT = 200                   # メイン画面の選曲と同じ上限
_GUI_SOURCES = {
    'random_all': {'label': 'Random playback (all tracks)', 'choice': '0'},
    'tempo':      {'label': 'By tempo',   'name': 'Tempo',   'choice': _GUI_SRC_SENTINEL, 'param': 'tempo', 'mode': 'tempo'},
    'composer':   {'label': 'By composer',   'name': 'composer',   'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'composer'},
    'performer':  {'label': 'By performer',   'name': 'performer',   'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'performer'},
    'conductor':  {'label': 'By conductor',   'name': 'conductor',   'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'conductor'},
    'genre':      {'label': 'By genre', 'name': 'genre', 'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'genre'},
    'mood':       {'label': 'By mood',   'name': 'mood',   'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'mood'},
    'mood_group': {'label': 'By mood group', 'name': 'Mood group', 'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'mood'},
    # --- 第2段階の後半: キーワード検索[7] / 複数条件[8] / お気に入り[K] ---
    # mode が None のものは、メイン画面の [8]・[K] と同じく current_playback_mode を変えない
    'keyword':        {'label': 'Keyword search', 'name': 'Keyword', 'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': 'keyword'},
    'multi':          {'label': 'Multiple conditions', 'name': 'Multiple conditions', 'choice': _GUI_SRC_SENTINEL, 'param': 'filters', 'mode': None},
    'favorites':      {'label': 'Play favorites', 'name': 'Favorites', 'choice': _GUI_SRC_SENTINEL, 'param': 'tag', 'mode': None},
    'favorite_track': {'label': 'Play one favorite track', 'name': 'Favorites', 'choice': _GUI_SRC_SENTINEL, 'param': 'text', 'mode': None},
    # --- ジャケット選曲: アルバム(フォルダー)を、[J]で選んだときと同じフォルダーモードで再生 ---
    'album':          {'label': 'Play an album', 'name': 'album', 'choice': _GUI_SRC_SENTINEL, 'param': 'album', 'mode': 'folder'},
    # --- ラジオ(第3段階): value=局のURL(RADIO_STATIONS にあるものだけ)。曲リストの代わりに [局] を1件持つ ---
    'radio':          {'label': 'Radio', 'name': 'Radio', 'choice': _GUI_SRC_SENTINEL, 'param': 'radio', 'mode': None},
    # --- Qobuz: メイン画面の [QB] と同じ。曲の選択は従来どおりブラウザーUI(ジャケット表示)で行い、GUIは再生・音場の操作を受け持つ ---
    'qobuz':          {'label': 'Qobuz (choose in the browser)', 'choice': 'qb'},
    # --- DLNA/UPnP・AirPlay レシーバー: メイン画面の [DL] / [AP] と同じ。再生は iPhone/Mac/BubbleUPnP 等の側で行う ---
    'dlna':           {'label': 'DLNA/UPnP receiver (from BubbleUPnP etc.)', 'choice': 'dl'},
    'airplay':        {'label': 'AirPlay receiver (from iPhone / Mac)', 'choice': 'ap'},
    # --- Qjiの終了: メイン画面の [q] と同じ(GUIの音源一覧には出さない。GUIの「Qjiを終了」ボタンが action:'quit' で使う) ---
    'quit':           {'label': 'Quit Qji', 'choice': 'q', 'hidden': True},
}


# ===== ★ Qobuz(GUI): qji_qobuzdsp.py の run() の最中かどうか・状態・操作 =====
# qji_qobuzdsp.py が持つ印(_gui_active ほか)と gui_*() 関数を、sys.modules 経由で読む。
# モジュール未読み込み(=まだ Qobuz に入っていない)なら、すべて「Qobuzではない」として扱う。
def _gui_qobuz_mod():
    """Qobuz画面にいる(qji_qobuzdsp.run() の最中)なら、そのモジュール。いなければ None"""
    _m = sys.modules.get('qji_qobuzdsp')
    return _m if (_m is not None and getattr(_m, '_gui_active', False) and hasattr(_m, 'gui_info')) else None


def _gui_qobuz_info():
    """GET /api/state の qobuz: Qobuz画面なら {active, playing, title, artist, album, fmt, filter_preset, ...}、そうでなければ {'active': False}"""
    _m = _gui_qobuz_mod()
    if _m is None:
        return {'active': False}
    try:
        return _m.gui_info() or {'active': False}
    except Exception:
        return {'active': False}


def _gui_show_receiver_cover(kind):
    """AirPlay / DLNA 受信中の jacket_show。端末の [i] と同じく、受信側が最後に保存したカバー画像を feh で出し直す。
    While receiving, current_track_info is empty and there is no local playback image, so the dedicated cache location is used directly."""
    global _feh_proc
    path = '/tmp/qji_airplay_covers/current_cover.jpg' if kind == 'airplay' else '/tmp/gmediarender_covers/current_cover.jpg'
    if not os.path.exists(path):
        return {'result': 'error', 'error': 'no_cover'}       # まだカバーアートが届いていない(曲が始まると届く)
    try:
        subprocess.run(['pkill', '-f', 'feh.*current_cover'], capture_output=True)    # 表示中でも一度閉じて出し直す(二重表示を防ぐ)
        time.sleep(0.1)
        env = dict(os.environ); env.setdefault('DISPLAY', ':0')
        if kind == 'airplay':
            # 曲が変わるたびに画像ファイルが書き換わるので、受信側と同じ --auto-reload で追従させる
            _feh_proc = subprocess.Popen(['feh', '--fullscreen', '--auto-zoom', '--borderless', '--no-menus',
                                          '--auto-reload', '2', '--title', 'Now Playing', path],
                                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(['feh', '--fullscreen', '--auto-zoom', '--borderless', '--no-menus', '--title', 'Now Playing', path],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        return {'result': 'error', 'error': 'no_feh'}
    except Exception as _e:
        return {'result': 'error', 'error': f'show_failed: {_e}'}
    terminal_print(f"\n   🖼️ [GUI] Showing cover art again: {os.path.basename(path)}")
    return {'result': 'ok', 'file': os.path.basename(path), 'mode': kind}


def _gui_api_cover_command():
    """POST /cmd の jacket_show: Esc/q で消したジャケット画像(デスクトップ表示)を再表示する(端末の [i] キーと同じ)。
    The Qobuz image on the Qobuz screen, the cover art while receiving AirPlay / DLNA, otherwise the image of the playing track.
    result: ok (file) / error (no_cover: no image to show)"""
    global current_image_path
    _recv = _gui_receiver_active()
    if _recv in ('airplay', 'dlna'):
        return _gui_show_receiver_cover(_recv)
    _m = _gui_qobuz_mod()
    if _m is not None:
        _r = _m.gui_show_cover()
        if _r == 'ok':
            return {'result': 'ok', 'mode': 'qobuz'}
        return {'result': 'error', 'error': 'no_cover'}
    if _gui_radio_active:
        return {'result': 'error', 'error': 'no_cover'}     # ラジオにジャケットは無い(前の曲の画像を出さない)
    _img = current_image_path
    if not _img or not os.path.exists(_img):
        if current_playing_track and current_playing_track.get('path'):
            _img = find_cover_image_safe(current_playing_track['path'])
    _ap_cover = '/tmp/qji_airplay_covers/current_cover.jpg'      # AirPlay: shairport-sync のカバーアート
    if (not _img or not os.path.exists(_img)) and _airplay_active and os.path.exists(_ap_cover):
        _img = _ap_cover
    if not _img or not os.path.exists(_img):
        return {'result': 'error', 'error': 'no_cover'}
    try:
        _feh = current_processes.get('feh')
        if _feh and _feh.poll() is None:
            try:
                _feh.terminate()
                _feh.wait(timeout=1)
            except Exception:
                pass
        current_processes['feh'] = show_cover_image(_img)
    except Exception as _e:
        return {'result': 'error', 'error': f'show_failed: {_e}'}
    if not current_processes.get('feh'):
        return {'result': 'error', 'error': 'no_feh'}
    terminal_print(f"\n   🖼️ [GUI] Showing cover art again: {os.path.basename(_img)}")
    return {'result': 'ok', 'file': os.path.basename(_img)}


def _gui_api_qobuz_command(data):
    """POST /cmd の prev / qobuz_browser を処理する(Qobuz画面のときだけ)。
    result: ok / noop (previous track: not playing) / error (not_qobuz, no_browser)"""
    action = data.get('action')
    _m = _gui_qobuz_mod()
    if _m is None:
        return {'result': 'error', 'error': 'not_qobuz'}
    if action == 'prev':
        return {'result': 'ok' if _m.gui_prev() else 'noop'}
    if action == 'qobuz_browser':
        if not getattr(_m, '_gui_browser_ok', False):
            return {'result': 'error', 'error': 'no_browser'}
        terminal_print("\n   🌐 [GUI] Reopening the Qobuz browser page")
        return {'result': 'ok' if _m.gui_open_browser() else 'error', 'url': 'http://localhost:8080'}
    return {'result': 'error', 'error': 'invalid_action'}

# ===== ★ ラジオ(GUI): 局の一覧・自分の局の追加/削除・再生/停止 =====
# 標準の局は RADIO_STATIONS。GUIから追加した局は ~/.qji/radio_stations.json に保存し、起動時に RADIO_STATIONS の末尾へ足す
# (端末の [R] のラジオメニューにも同じ局が出る)。URLは http / https のみ。
RADIO_USER_FILE = os.path.join(_GUI_INFO_DIR, 'radio_stations.json')
_RADIO_USER_MAX = 50
_RADIO_LOCK = threading.RLock()
_gui_radio_active = False       # ラジオ再生中(play_radio_stream の最中)なら True。端末の [R] から始めた場合も立つ
_gui_radio_now = None           # いま再生中の局(辞書)
_gui_radio_stop = False         # GUIからの「止める/局を切り替える」依頼。play_radio_stream のループが見つけて抜ける
_gui_radio_next = None          # 局の切替依頼(次に再生する局)
_gui_radio_restart = False      # GUIからのフィルター変更の反映依頼。本体のループが見て、設定を反映して接続し直す([c]と同じ再起動)
_gui_radio_leave = False        # 止めてメニューへ戻る依頼(止める/メニューに戻る/別の音源)。_gui_radio_run が見て、局メニューにも留まらない


def _radio_clean_text(v, maxlen, required=False):
    """名前・説明などの検査。制御文字なし・長さ上限。戻り値: 整えた文字列 / 不正なら None"""
    if v is None:
        v = ''
    if not isinstance(v, str):
        return None
    v = v.strip()
    if len(v) > maxlen or any(ord(c) < 32 or ord(c) == 127 for c in v):
        return None
    if required and not v:
        return None
    return v


def _radio_clean_url(v):
    """局のURLの検査(http/https・ホスト名あり・空白や制御文字なし・500文字まで)。不正なら None"""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or len(v) > 500 or any(ord(c) <= 32 or ord(c) == 127 for c in v):
        return None
    try:
        u = _urlp.urlsplit(v)
        host = u.hostname
        u.port   # 不正なポートはここで ValueError
    except ValueError:
        return None
    if u.scheme.lower() not in ('http', 'https') or not host:
        return None
    return v


def _radio_find(url):
    with _RADIO_LOCK:
        for s in RADIO_STATIONS:
            if s.get('url') == url:
                return s
    return None


def _radio_load_user_stations():
    """起動時に呼ぶ。保存済みの自分の局を RADIO_STATIONS の末尾へ足す(不正な行・重複は読み飛ばす)"""
    try:
        with open(RADIO_USER_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        print(f"⚠️ Could not load your radio station list ({RADIO_USER_FILE}): {e}")
        return
    if not isinstance(data, list):
        return
    with _RADIO_LOCK:
        urls = {s.get('url') for s in RADIO_STATIONS}
        names = {str(s.get('name', '')).casefold() for s in RADIO_STATIONS}
        added = 0
        for d in data:
            if not isinstance(d, dict) or added >= _RADIO_USER_MAX:
                continue
            name = _radio_clean_text(d.get('name'), 60, required=True)
            url = _radio_clean_url(d.get('url'))
            desc = _radio_clean_text(d.get('description'), 120)
            country = _radio_clean_text(d.get('country'), 8)
            if name is None or url is None or desc is None or country is None:
                continue
            if url in urls or name.casefold() in names:
                continue
            RADIO_STATIONS.append({'name': name, 'url': url, 'description': desc or '(station you added)',
                                   'country': country or '🌐', 'user': True})
            urls.add(url)
            names.add(name.casefold())
            added += 1


def _radio_save_user_stations():
    """自分の局だけを保存する(一時ファイルに書いてから置き換え)。戻り値: 成功したか"""
    with _RADIO_LOCK:
        rows = [{'name': s['name'], 'url': s['url'], 'description': s.get('description', ''), 'country': s.get('country', '')}
                for s in RADIO_STATIONS if s.get('user')]
    try:
        os.makedirs(_GUI_INFO_DIR, mode=0o700, exist_ok=True)
        tmp = RADIO_USER_FILE + f'.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
        os.replace(tmp, RADIO_USER_FILE)
        return True
    except Exception as e:
        print(f"⚠️ Could not save your radio station list: {e}")
        return False


def _radio_station_rows():
    """GUI用の局の一覧(保存済みの音場設定があるかも付ける)"""
    try:
        saved = set((load_presets().get('radio_stations') or {}).keys())
    except Exception:
        saved = set()
    with _RADIO_LOCK:
        return [{'url': s['url'], 'name': s['name'], 'description': s.get('description', ''),
                 'country': s.get('country', ''), 'user': bool(s.get('user')), 'has_preset': s['url'] in saved}
                for s in RADIO_STATIONS]


def _gui_radio_state():
    with _GUI_MENU_LOCK:
        s = _gui_radio_now if _gui_radio_active else None
    if not s:
        return {'active': False}
    return {'active': True, 'name': s.get('name', ''), 'url': s.get('url', ''),
            'country': s.get('country', ''), 'description': s.get('description', '')}


def _gui_api_radio(data):
    """POST /cmd の radio_stations / radio_add / radio_remove を処理する"""
    action = data.get('action')
    if action == 'radio_stations':
        return {'result': 'ok', 'stations': _radio_station_rows(), 'radio': _gui_radio_state(), 'user_max': _RADIO_USER_MAX}
    if action == 'radio_add':
        name = _radio_clean_text(data.get('name'), 60, required=True)
        if name is None:
            return {'result': 'error', 'error': 'invalid_value', 'field': 'name'}
        url = _radio_clean_url(data.get('url'))
        if url is None:
            return {'result': 'error', 'error': 'invalid_value', 'field': 'url'}
        desc = _radio_clean_text(data.get('description'), 120)
        if desc is None:
            return {'result': 'error', 'error': 'invalid_value', 'field': 'description'}
        country = _radio_clean_text(data.get('country'), 8)
        if country is None:
            return {'result': 'error', 'error': 'invalid_value', 'field': 'country'}
        with _RADIO_LOCK:
            if sum(1 for s in RADIO_STATIONS if s.get('user')) >= _RADIO_USER_MAX:
                return {'result': 'error', 'error': 'limit', 'user_max': _RADIO_USER_MAX}
            for s in RADIO_STATIONS:
                if s.get('url') == url:
                    return {'result': 'exists', 'field': 'url', 'name': s.get('name', '')}
                if str(s.get('name', '')).casefold() == name.casefold():
                    return {'result': 'exists', 'field': 'name', 'name': s.get('name', '')}
            RADIO_STATIONS.append({'name': name, 'url': url, 'description': desc or '(station you added)',
                                   'country': country or '🌐', 'user': True})
            ok = _radio_save_user_stations()
        out = {'result': 'ok', 'name': name, 'url': url, 'stations': _radio_station_rows()}
        if not ok:
            out['saved'] = False      # 追加はこの起動中だけ有効(ファイルに保存できなかった)
        return out
    if action == 'radio_remove':
        url = data.get('url')
        if not isinstance(url, str):
            return {'result': 'error', 'error': 'invalid_value'}
        with _RADIO_LOCK:
            s = _radio_find(url)
            if s is None:
                return {'result': 'error', 'error': 'not_found'}
            if not s.get('user'):
                return {'result': 'error', 'error': 'builtin'}
            RADIO_STATIONS.remove(s)
            ok = _radio_save_user_stations()
        out = {'result': 'ok', 'name': s.get('name', ''), 'stations': _radio_station_rows()}
        if not ok:
            out['saved'] = False
        return out
    return {'result': 'error', 'error': 'invalid_action'}


def _gui_radio_restart_clear():
    global _gui_radio_restart
    _gui_radio_restart = False


def _gui_radio_run(station):
    """ラジオを再生する入口(GUIからの開始・端末の [R] のメニュー共通)。GUIから局の切替が来たら続けて再生する。
    Returns: True = left through the GUI's "Stop / Back to menu / another source" (the caller also returns to the main screen instead of staying in the station menu)"""
    global _gui_radio_next, _gui_radio_leave
    with _GUI_MENU_LOCK:
        _gui_radio_next, _gui_radio_leave = None, False
    st = station
    while st:
        play_radio_stream(st)
        with _GUI_MENU_LOCK:
            st, _gui_radio_next = _gui_radio_next, None
            if _gui_radio_leave:
                st = None
    with _GUI_MENU_LOCK:
        left, _gui_radio_leave = _gui_radio_leave, False
    return left


_radio_load_user_stations()

_GUI_MOOD_GROUP_LABELS = {   # メイン画面の「6. ムード → 2. ムードグループ」と同じ説明
    'positive': 'Positive (bright, energetic)',
    'negative': 'Negative (melancholy, intense)',
    'neutral':  'Neutral (calm, ambient, moderate)',
}
_gui_menu_taken = None          # 受け付けたGUIの依頼(条件つき音源)。interactive_mode が _gui_play_conditional_source() で取り出す
# ターミナルのジャケット選曲([J]/[N])は、メイン画面とは別の「ループ」で次のアルバムを待つ(q+Enterか、ブラウザのクリック)。
# GUIの to_menu / source をそこでも受けるため、ループの最中は _gui_jacket_loop を立て、GUIの依頼があれば
# _gui_jacket_abort を立てて、ループ側が見つけて抜ける(メイン画面に戻ると、受け付けた依頼が実行される)。
_gui_jacket_loop = False        # [J]/[N] のジャケット選曲ループの最中なら True
# 予約(アルバムを順に再生する)と、「いまの曲のフォルダー再生」(GUI)
_gui_play_natural_end = False   # 直前の再生が「リストの最後まで再生して終わった」なら True(エンジンが立てる。q・GUIの停止では False)
_gui_queue = []                 # 予約: [{'folder','name','count','start'}]。GUIから始めたアルバム再生が自然に終わったら、先頭から順に再生
_GUI_QUEUE_MAX = 100
_GUI_Q_LOCK = threading.Lock()
_gui_album_run_active = False   # 予約を処理できる再生(GUIから始めたアルバム再生)の最中なら True
_gui_jacket_abort = False       # GUIから「メニューに戻る/別の音源」の依頼があった


def _gui_jacket_loop_begin():
    global _gui_jacket_loop, _gui_jacket_abort
    with _GUI_MENU_LOCK:
        _gui_jacket_loop, _gui_jacket_abort = True, False


def _gui_jacket_loop_end():
    global _gui_jacket_loop, _gui_jacket_abort
    with _GUI_MENU_LOCK:
        _gui_jacket_loop, _gui_jacket_abort = False, False


def _gui_menu_pending_kind():
    with _GUI_MENU_LOCK:
        p = _gui_menu_pending
        if p and time.time() - p['ts'] <= _GUI_MENU_PENDING_TTL:
            return p['kind']
    return None


def _gui_menu_pending_value():
    """実行待ちの依頼が条件つきなら、その表示用ラベル(例: 作曲家「ベートーヴェン」)。なければ None"""
    with _GUI_MENU_LOCK:
        p = _gui_menu_pending
        if p and time.time() - p['ts'] <= _GUI_MENU_PENDING_TTL:
            return p.get('value_label')
    return None


def _gui_receiver_active():
    """AirPlay / DLNA の受信画面にいるなら 'airplay' / 'dlna'。いなければ None"""
    return _gui_receiver_kind


def _gui_receiver_fail(msg):
    """受信を始められなかった理由を、GUIに見せるために覚える(端末にも出す)"""
    global _gui_receiver_error
    _gui_receiver_error = (str(msg), time.time())
    print(f'   ⚠️ {msg}')


def _recv_input(prompt, default=''):
    """AirPlay / DLNA の起動中の input()。GUIから始めたときは、待たずに既定値で進む(端末を触らなくてよい)"""
    if _gui_receiver_auto:
        print(f'{prompt}{default or "(default)"}  <- started from the GUI, so continuing automatically')
        return default
    return input(prompt)


def _gui_receiver_error_now():
    e = _gui_receiver_error
    if e and time.time() - e[1] <= _GUI_RECEIVER_ERROR_TTL:
        return e[0]
    return None


def _gui_menu_state():
    with _GUI_MENU_LOCK:
        return {
            'at_menu': bool(_gui_menu_waiting),
            'local_session': bool(_gui_play_session),
            'jacket_loop': bool(_gui_jacket_loop),   # ターミナルのジャケット選曲([J]/[N])の画面にいる
            'folder_mode': bool(_gui_play_session and current_playback_mode == 'folder'),   # フォルダー再生中(「いまの曲のフォルダー再生」は不要)
            'queue': _gui_queue_view(),               # アルバムの予約
            'queue_run': bool(_gui_album_run_active), # True=予約は、いまのアルバムが終わったら自動で進む
            'radio_active': bool(_gui_radio_active),  # ラジオ再生中(GUIから止める/局を切り替えられる)
            'qobuz_active': _gui_qobuz_mod() is not None,   # Qobuz画面(ブラウザーで選曲)。GUIから止める/メインメニューへ戻れる
            'receiver': _gui_receiver_active(),       # 'airplay' / 'dlna'(受信画面)。GUIから止められる
            'receiver_name': _gui_receiver_name if _gui_receiver_active() else '',
            'receiver_error': _gui_receiver_error_now(),   # 直前に始められなかった理由(一定時間だけ)
            'pending': _gui_menu_pending_kind(),
            'pending_value': _gui_menu_pending_value(),
            'sources': [{'kind': k, 'label': v['label'], 'param': v.get('param')} for k, v in _GUI_SOURCES.items() if not v.get('hidden')],
        }


def _gui_menu_input(prompt):
    """メイン画面の input() の代わり。キーボード(Enterで確定)とGUIからの依頼の両方を待つ。
    If the GUI has requested something, returns the matching menu-number string. If stdin is missing / closed, raises EOFError just like input()."""
    global _gui_menu_waiting, _gui_menu_pending, _gui_menu_stdin_buf, _gui_menu_taken
    global _gui_receiver_auto, _gui_receiver_stop, _gui_receiver_error
    _gui_receiver_auto = False       # 前回の取り残しを消す(キーボードで AP/DL を選んだときは、これまでどおり端末で入力する)
    try:
        fd = sys.stdin.fileno()
    except Exception:
        raise EOFError
    print(prompt, end='', flush=True)
    _gui_jacket_loop_end()   # メイン画面で待っているなら、ジャケット選曲のループはもう終わっている(印の取り残し防止)
    with _GUI_MENU_LOCK:
        _gui_menu_waiting = True
    try:
        while True:
            kind = None
            with _GUI_MENU_LOCK:
                p, _gui_menu_pending = _gui_menu_pending, None
                if p and time.time() - p['ts'] <= _GUI_MENU_PENDING_TTL and p['kind'] in _GUI_SOURCES:
                    kind = p['kind']
                    _gui_menu_waiting = False
                    _gui_menu_taken = p if _GUI_SOURCES[kind].get('param') else None
            if kind:
                _desc = _GUI_SOURCES[kind]['label']
                if p.get('value_label'):
                    _desc = f"{_GUI_SOURCES[kind].get('name', _desc)} \"{p['value_label']}\""
                print(f"\n🖥️ [GUI] Starting: {_desc}" if kind != 'quit' else "\n🖥️ [GUI] Quitting Qji")
                if kind in ('airplay', 'dlna'):
                    _gui_receiver_auto, _gui_receiver_stop, _gui_receiver_error = True, False, None
                return _GUI_SOURCES[kind]['choice']
            nl = _gui_menu_stdin_buf.find(b'\n')
            if nl >= 0:
                line, _gui_menu_stdin_buf = _gui_menu_stdin_buf[:nl], _gui_menu_stdin_buf[nl + 1:]
                with _GUI_MENU_LOCK:
                    _gui_menu_waiting = False
                return line.decode('utf-8', 'replace')
            try:
                ready = select.select([fd], [], [], 0.2)[0]
            except (OSError, ValueError):
                raise EOFError
            if ready:
                data = os.read(fd, 4096)
                if not data:
                    if _gui_menu_stdin_buf:
                        line, _gui_menu_stdin_buf = _gui_menu_stdin_buf, b''
                        return line.decode('utf-8', 'replace')
                    raise EOFError
                _gui_menu_stdin_buf += data
    finally:
        with _GUI_MENU_LOCK:
            _gui_menu_waiting = False


_GUI_MULTI_TEXT_KEYS = ('composer', 'performer', 'conductor', 'genre', 'mood', 'keyword')
_GUI_MULTI_LIMIT = 500       # メイン画面の [8] と同じ上限
_GUI_KEYWORD_LIMIT = 200     # メイン画面の [7] と同じ上限


def _gui_text_ok(v):
    return isinstance(v, str) and 0 < len(v.strip()) <= 200 and not any(ord(c) < 32 for c in v)


def _gui_multi_value(raw):
    """複数条件の value を検証して正規化する。
    Format: {'tempo': {'value': 50-200, 'tolerance': 1-60}, 'composer': '…', 'performer': '…', 'conductor': '…',
           'genre': '…', 'mood': '…', 'keyword': '…'} (only the ones given; empty strings are ignored). No condition at all or an unknown key is invalid"""
    if not isinstance(raw, dict):
        return None
    out = {}
    for k, v in raw.items():
        if k == 'tempo':
            if not isinstance(v, dict):
                return None
            try:
                if isinstance(v.get('value'), bool) or isinstance(v.get('tolerance', 10), bool):
                    raise ValueError
                tv = int(round(float(v.get('value'))))
                tol = int(round(float(v.get('tolerance', 10))))
            except (TypeError, ValueError, OverflowError):
                return None
            if not (50 <= tv <= 200 and 1 <= tol <= 60):
                return None
            out['tempo'] = {'value': tv, 'tolerance': tol}
        elif k in _GUI_MULTI_TEXT_KEYS:
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            if not _gui_text_ok(v):
                return None
            out[k] = v.strip()
        else:
            return None
    return out or None


def _gui_multi_filters(value):
    """正規化済みの複数条件 → get_tracks_by_filters に渡す filters"""
    f = {k: v for k, v in value.items() if k != 'tempo'}
    if 'tempo' in value:
        f['tempo'] = (value['tempo']['value'], value['tempo']['tolerance'])
    return f


def _gui_source_value(kind, raw):
    """source の value を検証して正規化する。戻り値: (value, エラー名)。テンポは 50〜200 の整数、ムードのグループは positive/negative/neutral。
    multi is a dict (_gui_multi_value), favorites is empty (all tracks) or a tag name, favorite_track is the path of a favorite track"""
    spec = _GUI_SOURCES[kind]
    if kind == 'album':
        f = _gui_jk_folder_ok(raw)
        return (f, None) if f else (None, 'invalid_value')
    if kind == 'radio':     # 局のURL(RADIO_STATIONS にあるものだけ。任意のURLは再生させない)
        return (raw, None) if isinstance(raw, str) and _radio_find(raw) else (None, 'invalid_value')
    if kind == 'multi':
        v = _gui_multi_value(raw)
        return (v, None) if v else (None, 'invalid_value')
    if kind == 'favorites':
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return '', None
        return (raw.strip(), None) if _gui_text_ok(raw) else (None, 'invalid_value')
    if spec.get('param') == 'tempo':
        try:
            if isinstance(raw, bool):
                raise ValueError
            v = int(round(float(str(raw).strip())))
        except (TypeError, ValueError, OverflowError):
            return None, 'invalid_value'
        return (v, None) if 50 <= v <= 200 else (None, 'invalid_value')
    if not isinstance(raw, str):
        return None, 'invalid_value'
    v = raw.strip()
    if not v or len(v) > 200 or any(ord(c) < 32 for c in v):
        return None, 'invalid_value'
    if kind == 'mood_group' and v not in MOOD_GROUPS:
        return None, 'invalid_value'
    return v, None


def _gui_source_value_label(kind, value):
    if kind == 'tempo':
        return f'{value}±10 BPM'
    if kind == 'multi':
        names = {'composer': 'composer', 'performer': 'performer', 'conductor': 'conductor', 'genre': 'genre',
                 'mood': 'mood', 'keyword': 'Keyword'}
        parts = []
        if 'tempo' in value:
            parts.append(f"Tempo {value['tempo']['value']}±{value['tempo']['tolerance']} BPM")
        parts += [f'{names[k]} {value[k]}' for k in _GUI_MULTI_TEXT_KEYS if k in value]
        return ' / '.join(parts)
    if kind == 'album':
        return os.path.basename(str(value).rstrip('/')) or str(value)
    if kind == 'radio':
        s = _radio_find(value)
        return str(s.get('name', '')) if s else str(value)
    if kind == 'favorites':
        return f'tag "{value}"' if value else 'all tracks'
    if kind == 'favorite_track':
        for f in load_favorites():
            if f.get('path') == value:
                return str(f.get('title') or os.path.basename(value))
        return os.path.basename(value)
    if kind == 'mood_group':
        return _GUI_MOOD_GROUP_LABELS.get(value, value)
    return str(value)


def _gui_source_playlist(kind, value):
    """メイン画面の 1〜6 と同じ検索関数で曲リストを作る(上限200曲・シャッフル済み)。"""
    if kind == 'tempo':
        return get_tracks_by_tempo(value, tolerance=10, limit=_GUI_SRC_LIMIT)
    if kind == 'radio':     # 曲リストの代わりに、局を1件(辞書のコピー)
        s = _radio_find(value)
        if s is None:
            raise ValueError('radio')
        return [dict(s)]
    if kind == 'keyword':
        return get_tracks_by_keyword(value, limit=_GUI_KEYWORD_LIMIT)
    if kind == 'multi':
        return get_tracks_by_filters(_gui_multi_filters(value), limit=_GUI_MULTI_LIMIT)
    if kind in ('favorites', 'favorite_track'):
        return _gui_favorites_playlist(value, by_path=(kind == 'favorite_track'))
    fn = {'composer': get_tracks_by_composer, 'performer': get_tracks_by_performer,
          'conductor': get_tracks_by_conductor, 'genre': get_tracks_by_genre,
          'mood': get_tracks_by_mood, 'mood_group': get_tracks_by_mood_group}[kind]
    return fn(value, limit=_GUI_SRC_LIMIT)


def _gui_play_conditional_source():
    """interactive_mode から呼ぶ。GUIで条件を選んだ音源(テンポ/作曲家/…)を再生する。
    As with branches 1-6 of the main screen, sets current_playback_mode and then hands over to play_music_with_mode_switching."""
    global current_playback_mode, _gui_menu_taken, current_folder_tracks, current_playlist
    with _GUI_MENU_LOCK:
        p, _gui_menu_taken = _gui_menu_taken, None
    if not p or not p.get('playlist') or p['kind'] not in _GUI_SOURCES:
        print("⚠️ No selection info received from the GUI")
        return
    if p['kind'] == 'album':   # ジャケット選曲: メイン画面の [J] と同じ入口(状態を初期化してフォルダーモードで再生)
        cleanup_processes()
        current_folder_tracks = []
        current_playlist = []
        _gui_album_run(p)
        return
    if p['kind'] == 'radio':   # ラジオ: 曲リストではなく局を再生する
        st = p['playlist'][0]
        print(f"\n📻 Starting radio \"{st.get('name', '')}\"")
        _gui_radio_run(st)
        return
    spec = _GUI_SOURCES[p['kind']]
    if spec.get('mode'):
        current_playback_mode = spec['mode']
    print(f"\n🔍 {spec.get('name', '')} '{p.get('value_label', '')}' -> found {len(p['playlist'])} tracks")
    play_music_with_mode_switching(p['playlist'])


def _gui_favorites_playlist(value, by_path=False):
    """お気に入りの [K] と同じ曲リスト(ファイルが存在するものだけ)。by_path: 1曲(パスで指定。お気に入りに無ければ空)。
    An empty value means all tracks; a tag name filters case-insensitively."""
    favs = load_favorites()
    if by_path:
        sel = [f for f in favs if f.get('path') == value]
    elif value:
        sel = _favorites_matching_tag(favs, value)
    else:
        sel = favs
    return [dict(f) for f in sel if os.path.exists(f.get('path', ''))]


# --- 検索・複数条件のプレビュー / お気に入り一覧(読み取り専用。ターミナルには何も出さない) ---
_GUI_DBC_TTL = 300.0                       # 検索のプレビュー用にDBを覚えておく時間(秒)。使われなければ次の問い合わせで捨てる
_GUI_DBC_LOCK = threading.Lock()
_GUI_PREVIEW_LOCK = threading.Lock()       # get_tracks_by_* は曲の辞書に印(_match_reason)を書くため、プレビューは1つずつ
_gui_dbc = {'key': None, 'db': None, 'ts': 0.0}


def _gui_db_cached():
    """表示なしで読んだDB。ファイルの(更新時刻, サイズ)が同じで、直近に使われていれば使い回す。"""
    try:
        st = os.stat(DATABASE_FILE)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    now = time.time()
    with _GUI_DBC_LOCK:
        if _gui_dbc['key'] == key and _gui_dbc['db'] is not None and now - _gui_dbc['ts'] <= _GUI_DBC_TTL:
            _gui_dbc['ts'] = now
            return _gui_dbc['db']
    db = _gui_db_quiet()
    with _GUI_DBC_LOCK:
        if db is None:
            _gui_dbc.update(key=None, db=None, ts=0.0)
            return None
        _gui_dbc.update(key=key, db=db, ts=time.time())
    return db


def _gui_track_sample(t, with_reasons=False):
    d = {'title': str(t.get('title') or os.path.basename(t.get('path', '')) or '?'),
         'artist': str(t.get('artist') or t.get('performer') or t.get('composer') or '')}
    if with_reasons:
        d['reasons'] = list(t.get('_match_reason') or [])
    return d


def _gui_api_source_preview(data):
    """POST /cmd {"action":"source_preview","kind":"keyword"|"multi","value":…} — 条件に合う曲数と見本(再生はしない)。
    count = total matching tracks / playable = tracks that will actually play (capped). keyword also returns reasons (breakdown of where it matched)."""
    kind = data.get('kind')
    if kind not in ('keyword', 'multi'):
        return {'result': 'error', 'error': 'invalid_kind'}
    value, err = _gui_source_value(kind, data.get('value'))
    if err:
        return {'result': 'error', 'error': err}
    try:
        db = _gui_db_cached()
        if db is None:
            return {'result': 'error', 'error': 'no_database'}
        with _GUI_PREVIEW_LOCK:
            if kind == 'keyword':
                allm = get_tracks_by_keyword(value, limit=10 ** 9, db=db)
                reasons = {}
                for t in allm:
                    for r in (t.get('_match_reason') or []):
                        reasons[r] = reasons.get(r, 0) + 1
                lim = _GUI_KEYWORD_LIMIT
            else:
                allm = get_tracks_by_filters(_gui_multi_filters(value), limit=10 ** 9, db=db)
                reasons, lim = None, _GUI_MULTI_LIMIT
            samples = [_gui_track_sample(t, kind == 'keyword') for t in sorted(allm, key=lambda t: str(t.get('title') or ''))[:8]]
        out = {'result': 'ok', 'kind': kind, 'value': value, 'count': len(allm), 'playable': min(len(allm), lim), 'samples': samples}
        if reasons is not None:
            out['reasons'] = reasons
        return out
    except Exception as e:
        return {'result': 'error', 'error': 'failed', 'detail': str(e)[:200]}


def _gui_api_favorites_list():
    """POST /cmd {"action":"favorites_list"} — お気に入りの一覧(タグごとの曲数つき)。tags の count/playable は、再生で実際に使う絞り込みと同じ数え方"""
    try:
        favs = load_favorites()
        items = [{'path': f.get('path', ''), 'title': str(f.get('title') or '?'),
                  'artist': str(f.get('artist') or f.get('performer') or f.get('composer') or ''),
                  'tags': [str(t) for t in (f.get('tags') or [])], 'note': str(f.get('note') or ''),
                  'exists': os.path.exists(f.get('path', ''))} for f in favs]
        tags = []
        for t, _n in sorted(_all_favorite_tags(favs).items(), key=lambda x: (-x[1], x[0])):
            m = _favorites_matching_tag(favs, t)
            tags.append({'value': t, 'count': len(m), 'playable': sum(1 for f in m if os.path.exists(f.get('path', '')))})
        return {'result': 'ok', 'count': len(items), 'playable': sum(1 for i in items if i['exists']), 'tags': tags, 'items': items}
    except Exception as e:
        return {'result': 'error', 'error': 'failed', 'detail': str(e)[:200]}


# --- 条件の候補(読み取り専用。ターミナルには何も出さない) ---
_GUI_OPTION_KINDS = ('tempo', 'composer', 'performer', 'conductor', 'genre', 'mood')
_GUI_OPTS_LOCK = threading.Lock()
_gui_opts_cache = {'key': None, 'data': {}}     # DBファイルの(更新時刻, サイズ)が変わったら作り直す
_GUI_TEMPO_RANGE = (50, 200)                     # メイン画面のテンポ入力と同じ範囲
_GUI_TEMPO_TOL = 10


def _gui_db_quiet():
    """safe_load_database と同じ検証でDBを読む(表示は出さない)。読めなければ None。"""
    try:
        with open(DATABASE_FILE, 'r', encoding='utf-8') as f:
            db = json.load(f)
    except Exception:
        return None
    if not isinstance(db, list):
        return None
    return [t for t in db if isinstance(t, dict) and 'features' in t and 'path' in t]


def _gui_compute_options(kind, db):
    if kind == 'tempo':
        import bisect
        seen, tempos = set(), []
        for t in db:
            path = t.get('path')
            v = (t.get('features') or {}).get('tempo', 0)
            if path and path not in seen and isinstance(v, (int, float)) and not isinstance(v, bool):
                seen.add(path)
                tempos.append(float(v))
        tempos.sort()
        lo_all, hi_all = _GUI_TEMPO_RANGE
        hist = []
        for lo in range(lo_all, hi_all, 10):
            hi = lo + 10
            n = (bisect.bisect_right(tempos, hi) if hi == hi_all else bisect.bisect_left(tempos, hi)) - bisect.bisect_left(tempos, lo)
            hist.append({'from': lo, 'to': hi, 'count': n})
        return {'name': 'Tempo', 'min': lo_all, 'max': hi_all, 'tolerance': _GUI_TEMPO_TOL,
                'histogram': hist, 'in_range': sum(h['count'] for h in hist), 'total_tracks': len(db), '_tempos': tempos}
    out = {'name': _GUI_SOURCES[kind]['name'], 'total_tracks': len(db),
           'options': [{'value': v, 'count': c} for v, c in get_available_options(mode=kind, db=db)]}
    if kind == 'mood':
        groups = []
        for g, moods in MOOD_GROUPS.items():
            ms = {m.lower() for m in moods}
            groups.append({'value': g, 'label': _GUI_MOOD_GROUP_LABELS.get(g, g),
                           'count': sum(1 for t in db if str(t.get('mood') or '').lower() in ms)})
        out['groups'] = groups
    return out


def _gui_source_options(kind, value=None):
    try:
        st = os.stat(DATABASE_FILE)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {'result': 'error', 'error': 'no_database'}
    with _GUI_OPTS_LOCK:
        if _gui_opts_cache['key'] != key:
            _gui_opts_cache['key'], _gui_opts_cache['data'] = key, {}
        cached = _gui_opts_cache['data'].get(kind)
    if cached is None:
        db = _gui_db_quiet()
        if db is None:
            return {'result': 'error', 'error': 'no_database'}
        cached = _gui_compute_options(kind, db)
        del db
        with _GUI_OPTS_LOCK:
            if _gui_opts_cache['key'] == key:
                _gui_opts_cache['data'][kind] = cached
    out = {'result': 'ok', 'kind': kind}
    out.update({k: v for k, v in cached.items() if not k.startswith('_')})
    if kind == 'tempo' and value is not None:
        import bisect
        v, err = _gui_source_value('tempo', value)
        if err:
            return {'result': 'error', 'error': err}
        t = cached['_tempos']
        out['value'] = v
        out['matches'] = bisect.bisect_right(t, v + _GUI_TEMPO_TOL) - bisect.bisect_left(t, v - _GUI_TEMPO_TOL)
    return out


def _gui_api_source_options(data):
    kind = data.get('kind')
    if kind not in _GUI_OPTION_KINDS:
        return {'result': 'error', 'error': 'invalid_kind'}
    try:
        return _gui_source_options(kind, data.get('value'))
    except Exception as e:
        return {'result': 'error', 'error': 'failed', 'detail': str(e)[:200]}


def _gui_api_source_command(data):
    """POST /cmd の source / source_options / to_menu を処理する。
    result: ok / noop (already at the menu) / busy (error: not_at_menu) / timeout (stopped but did not return to the menu)
            / error (invalid_kind, invalid_value, no_tracks, search_failed)"""
    global _gui_menu_pending, _gui_jacket_abort, _gui_radio_next, _gui_radio_stop, _gui_receiver_stop
    action = data.get('action')
    if action in ('folder_mode', 'queue_add', 'queue_remove', 'queue_move', 'queue_clear', 'queue_play_now'):
        return _gui_api_queue(data)
    if action == 'jacket_albums':
        return _gui_api_jacket_albums(data)
    if action == 'jacket_tracks':
        return _gui_api_jacket_tracks(data)
    if action == 'source_options':
        return _gui_api_source_options(data)
    if action == 'source_preview':
        return _gui_api_source_preview(data)
    if action == 'favorites_list':
        return _gui_api_favorites_list()
    if action in ('radio_stations', 'radio_add', 'radio_remove'):
        return _gui_api_radio(data)
    if action == 'quit':
        # Qjiの終了: 再生/Qobuz/ラジオ中なら止めてメイン画面に戻り、[q] と同じ後始末をして終了する(接続情報も消える)
        data = dict(data, action='source', kind='quit')
        action = 'source'
    kind = data.get('kind')
    spec = _GUI_SOURCES.get(kind) if action == 'source' else None
    if action == 'source' and spec is None:
        return {'result': 'error', 'error': 'invalid_kind'}
    value = playlist = None
    if spec and spec.get('param'):
        # 条件つき音源: 先に検証し、曲リストを作ってから(0曲ならいまの再生を止めずに)依頼を出す
        value, err = _gui_source_value(kind, data.get('value'))
        if err:
            return {'result': 'error', 'error': err}
        start = None
        if kind == 'album':        # 開始曲番号(1始まり。省略なら先頭から)
            start = data.get('start')
            if start is not None and (isinstance(start, bool) or not isinstance(start, int) or start < 1):
                return {'result': 'error', 'error': 'invalid_value'}
        with _GUI_MENU_LOCK:
            if not (_gui_menu_waiting or _gui_play_session or _gui_jacket_loop or _gui_radio_active or _gui_qobuz_mod() is not None
                    or _gui_receiver_active()):
                return {'result': 'busy', 'error': 'not_at_menu', 'menu': _gui_menu_state()}
        try:
            playlist = _gui_album_playlist(value, start) if kind == 'album' else _gui_source_playlist(kind, value)
        except ValueError:
            return {'result': 'error', 'error': 'invalid_value'}
        except Exception as e:
            return {'result': 'error', 'error': 'search_failed', 'detail': str(e)[:200]}
        if not playlist:
            return {'result': 'error', 'error': 'no_tracks', 'kind': kind, 'value': value, 'menu': _gui_menu_state()}
    if action == 'source' and kind == 'qobuz' and _gui_qobuz_mod() is not None:
        return {'result': 'noop', 'already': True, 'menu': _gui_menu_state()}   # すでにQobuz画面(ブラウザーは「ブラウザー画面を開く」で開き直す)
    if action == 'source' and kind in ('airplay', 'dlna') and _gui_receiver_active() == kind:
        return {'result': 'noop', 'already': True, 'menu': _gui_menu_state()}   # すでにその受信画面(止めるときは「メニューに戻る」)
    if action == 'source' and kind == 'radio':
        # ラジオ再生中に局を選んだ → 止めてメニューには戻らず、その場で局を切り替える(同じ局なら何もしない)
        with _GUI_MENU_LOCK:
            if _gui_radio_active and not _gui_menu_waiting:
                _cur = (_gui_radio_now or {}).get('url')
                if _cur == value:
                    return {'result': 'noop', 'already': True, 'value': value, 'value_label': _gui_source_value_label(kind, value),
                            'count': len(playlist), 'was_playing': True, 'menu': _gui_menu_state()}
                _gui_queue_clear()
                _gui_radio_next = playlist[0]
                _gui_radio_stop = True
                return {'result': 'ok', 'was_playing': True, 'switched': True, 'value': value,
                        'value_label': _gui_source_value_label(kind, value), 'count': len(playlist), 'menu': _gui_menu_state()}
    with _GUI_MENU_LOCK:
        _qm = _gui_qobuz_mod()
        _recv = _gui_receiver_active()
        at_menu, session, jloop = _gui_menu_waiting, (_gui_play_session or _gui_radio_active or _qm is not None or _recv is not None), _gui_jacket_loop
        if action == 'source' and (at_menu or session or jloop):
            _gui_queue_clear()          # 別の音源を始める → 予約は消す
            _gui_menu_pending = {'kind': kind, 'ts': time.time()}
            if playlist is not None:
                _gui_menu_pending.update(value=value, value_label=_gui_source_value_label(kind, value), playlist=playlist)
    extra = {}
    if playlist is not None:
        extra = {'value': value, 'value_label': _gui_source_value_label(kind, value), 'count': len(playlist)}
    if at_menu:
        return dict({'result': 'noop' if action == 'to_menu' else 'ok', 'was_playing': False, 'menu': _gui_menu_state()}, **extra)
    if not (session or jloop):
        return {'result': 'busy', 'error': 'not_at_menu', 'menu': _gui_menu_state()}
    # ローカル再生中: 止めてメニューに戻る(source の場合は戻った時点で pending が実行される)
    # ターミナルのジャケット選曲([J]/[N])のループにいるときは、先に「抜けてほしい」印を立てる
    # (再生が終わったあと q+Enter を待つ画面・ブラウザの選択を待つ画面でも、ここで抜けてメインに戻る)
    if action == 'to_menu':
        _gui_queue_clear()              # メニューに戻る(止める) → 予約は消す
    if jloop:
        with _GUI_MENU_LOCK:
            _gui_jacket_abort = True
    if _qm is not None:
        _qm._gui_leave = True       # Qobuz画面から抜ける(ブラウザーも閉じる)。run() が戻るとメイン画面の入力待ちに戻る
    if _recv:
        # AirPlay / DLNA: プロセスを直接止めると「接続が切れた」扱いで再起動してしまうので、受信ループへ「止めて戻る」を伝える
        _gui_receiver_stop = True
    elif session:
        _gui_stop_all_playback()
    if action == 'source':
        return dict({'result': 'ok', 'was_playing': bool(session), 'menu': _gui_menu_state()}, **extra)
    for _ in range(150 if _recv else 80):          # 最大8秒(AirPlay/DLNAは後始末があるので15秒)、メニューへ戻るのを待つ
        if _gui_menu_state()['at_menu']:
            return {'result': 'ok', 'was_playing': bool(session), 'menu': _gui_menu_state()}
        time.sleep(0.1)
    return {'result': 'timeout', 'was_playing': bool(session), 'menu': _gui_menu_state()}

# ===== ★ ジャケット選曲(GUI): アルバム一覧・曲一覧・アルバム再生 =====
# ターミナルの [J](ジャケット画像から選曲) / [N](最近追加) と同じアルバム一覧を返し(読み取り専用)、
# 選んだアルバムは source kind:album でフォルダーモード再生する。ターミナル側の「ブラウザのギャラリー」とは独立。
# 集計(DB全体のジャケット探し)は時間がかかるため、裏のスレッドで行い、集計中は pending を返す。
_GUI_JK_LIMIT = 1000          # ターミナルの [J] と同じ上限(アルバム数)
_GUI_JK_RECENT_MAX = 100
_GUI_JK_TTL = 600.0           # 一覧を使い回す時間(秒)。DBが更新されたら作り直す
_GUI_JK_TTL_RECENT = 120.0    # 「最近追加」は新しいファイルが増えるので短め
_GUI_JK_KEEP = 8              # 覚えておく一覧の数
_GUI_JK_LOCK = threading.Lock()
_gui_jk = {}                  # key -> {'state': running|done|error, 'ts', 'dbkey', 'res', 'err', 'detail'}
_gui_jk_known = set()         # GUIに見せた(または DB にある)フォルダー。再生を許すのはこれだけ(正規化したパス)


def _gui_jk_dbkey():
    try:
        st = os.stat(DATABASE_FILE)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _gui_jk_folder_ok(raw):
    """GUIから渡されたフォルダーが、再生してよいもの(DBにある曲のフォルダー / 一覧で見せたフォルダー)なら
    Returns the normalized path; otherwise None (a check so that arbitrary paths cannot be played)."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096 or any(ord(c) < 32 for c in raw):
        return None
    norm = os.path.normpath(raw.strip())
    if not os.path.isdir(norm):
        return None
    with _GUI_JK_LOCK:
        if norm in _gui_jk_known:
            return norm
    db = _gui_db_cached()
    if db:
        for t in db:
            p = t.get('path')
            if p and os.path.normpath(os.path.dirname(p)) == norm:
                with _GUI_JK_LOCK:
                    _gui_jk_known.add(norm)
                return norm
    return None


def _gui_jk_top(tracks, *keys):
    """曲の辞書のうち、最も多い値(空・Unknown は除く)。keys は優先順"""
    from collections import Counter
    for key in keys:
        c = Counter()
        for t in tracks:
            v = str(t.get(key) or '').strip()
            if v and v.lower() not in ('unknown', 'none', '-'):
                c[v] += 1
        if c:
            return c.most_common(1)[0][0]
    return ''


def _gui_jk_collect(tracks, limit, added=None):
    """collect_album_covers と同じ手順(フォルダーごとにジャケット画像を探し、曲数の多い順に並べる)を、表示なしで行い、
    Also returns name, sub and added date. Returns: (albums, total number of albums found)"""
    added = added or {}
    folders, nocover = {}, set()
    for t in tracks:
        p = t.get('path')
        if not p or not os.path.exists(p):
            continue
        folder = os.path.dirname(p)
        if folder in nocover:
            continue
        ent = folders.get(folder)
        if ent is None:
            cover = find_cover_image_safe(p)
            if not cover:
                nocover.add(folder)
                continue
            ent = folders[folder] = {'cover': cover, 'tracks': []}
        ent['tracks'].append(t)
    rows = []
    for folder, ent in folders.items():
        tl = ent['tracks']
        name = _gui_jk_top(tl, 'album') or os.path.basename(folder.rstrip('/')) or folder
        sub = _gui_jk_top(tl, 'artist', 'performer', 'composer')
        ts = added.get(folder)
        if ts is None:
            try:
                ts = os.stat(folder).st_mtime
            except OSError:
                ts = 0
        rows.append({'folder': folder, 'cover': ent['cover'], 'name': name, 'sub': sub, 'count': len(tl), 'added': ts})
    rows.sort(key=lambda r: (-r['count'], r['name']))
    total = len(rows)
    rows = rows[:limit]
    for i, r in enumerate(rows, 1):
        r['id'] = i
    return rows, total


def _gui_jk_worker(key, ent, scope, n, value):
    t0 = time.time()
    try:
        added = {}
        if scope == 'recent':
            tracks = []
            for folder, ctime in get_recently_added_folders(n=n, quiet=True):
                added[folder] = ctime
                tracks.extend(get_folder_tracks(folder))
            limit = n
        else:
            db = _gui_db_cached()
            if db is None:
                raise LookupError('no_database')
            if scope == 'all':
                tracks, limit = db, _GUI_JK_LIMIT
            else:
                with _GUI_PREVIEW_LOCK:
                    tracks = get_tracks_by_filters(_gui_multi_filters(value), limit=10 ** 9, db=db)
                limit = _GUI_JK_LIMIT
        albums, total = _gui_jk_collect(tracks, limit, added)
        with _GUI_JK_LOCK:
            for a in albums:
                _gui_jk_known.add(os.path.normpath(a['folder']))
            res = {'result': 'ok', 'scope': scope, 'count': len(albums), 'total_albums': total,
                   'truncated': total > len(albums), 'tracks_considered': len(tracks),
                   'elapsed': round(time.time() - t0, 1), 'albums': albums}
            ent.update(state='done', res=res, ts=time.time())
            if len(_gui_jk) > _GUI_JK_KEEP:       # 古い一覧から捨てる
                for k in sorted((k for k, v in _gui_jk.items() if v['state'] != 'running' and k != key),
                                key=lambda k: _gui_jk[k]['ts'])[:len(_gui_jk) - _GUI_JK_KEEP]:
                    _gui_jk.pop(k, None)
    except LookupError as e:
        with _GUI_JK_LOCK:
            ent.update(state='error', err=str(e), detail='', ts=time.time())
    except Exception as e:
        with _GUI_JK_LOCK:
            ent.update(state='error', err='failed', detail=str(e)[:200], ts=time.time())


def _gui_api_jacket_albums(data):
    """POST /cmd {"action":"jacket_albums","scope":"all"|"recent"|"filter",...} — アルバム一覧(読み取り専用)。
    While counting, result is pending. Repeating the same request returns result:ok (with albums) once counting has finished."""
    scope = data.get('scope')
    n, value, dbkey = 0, None, None
    if scope == 'recent':
        raw = data.get('n', 10)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or int(raw) != raw or not 1 <= int(raw) <= _GUI_JK_RECENT_MAX:
            return {'result': 'error', 'error': 'invalid_value'}
        n = int(raw)
        key, ttl = ('recent', n), _GUI_JK_TTL_RECENT
    elif scope in ('all', 'filter'):
        dbkey = _gui_jk_dbkey()
        if dbkey is None:
            return {'result': 'error', 'error': 'no_database'}
        if scope == 'filter':
            value = _gui_multi_value(data.get('filters'))
            if not value:
                return {'result': 'error', 'error': 'invalid_value'}
            key = ('filter', json.dumps(value, sort_keys=True, ensure_ascii=False))
        else:
            key = ('all',)
        ttl = _GUI_JK_TTL
    else:
        return {'result': 'error', 'error': 'invalid_kind'}
    now = time.time()
    with _GUI_JK_LOCK:
        ent = _gui_jk.get(key)
        if ent and ent['state'] == 'running':
            return {'result': 'pending', 'scope': scope, 'elapsed': round(now - ent['ts'], 1)}
        if ent and ent['state'] == 'error':
            _gui_jk.pop(key, None)
            return {'result': 'error', 'error': ent['err'], 'detail': ent.get('detail', '')}
        if (ent and ent['state'] == 'done' and not data.get('refresh')
                and now - ent['ts'] <= ttl and ent.get('dbkey') == dbkey):
            return dict(ent['res'], cached=True)
        ent = {'state': 'running', 'ts': now, 'dbkey': dbkey}
        _gui_jk[key] = ent
    threading.Thread(target=_gui_jk_worker, args=(key, ent, scope, n, value), daemon=True).start()
    return {'result': 'pending', 'scope': scope, 'elapsed': 0.0}


def _gui_api_jacket_tracks(data):
    """POST /cmd {"action":"jacket_tracks","folder":"…"} — アルバム(フォルダー)の曲一覧(開始曲の選択用。読み取り専用)"""
    folder = _gui_jk_folder_ok(data.get('folder'))
    if not folder:
        return {'result': 'error', 'error': 'invalid_value'}
    try:
        tracks = get_folder_tracks(folder)
    except Exception as e:
        return {'result': 'error', 'error': 'failed', 'detail': str(e)[:200]}
    if not tracks:
        return {'result': 'error', 'error': 'no_tracks'}
    return {'result': 'ok', 'folder': folder, 'count': len(tracks),
            'tracks': [{'n': i, 'title': str(t.get('title') or t.get('filename') or '?'), 'artist': str(t.get('artist') or '')}
                       for i, t in enumerate(tracks, 1)]}


def _gui_album_playlist(folder, start=None):
    """アルバムの曲リスト。start(1始まり)があれば、その曲から(メイン画面の [J] の「開始曲番号」と同じ)。範囲外は ValueError"""
    tracks = get_folder_tracks(folder)
    if start is None or not tracks:
        return tracks
    if start > len(tracks):
        raise ValueError('start')
    return tracks[start - 1:]


# ===== ★ 予約(アルバムを順に再生)と、いまの曲のフォルダー再生 =====
# ・予約は Qji 本体が持つ(GUIを閉じても続く)。GUIから始めたアルバム再生が「最後まで再生して終わった」ときだけ次のアルバムへ進む。
#   q・GUIの停止/メニューに戻る・別の音源は、予約を消して止まる。ターミナルの [J] のギャラリーで始めた再生は、予約を処理できない。
# ・「いまの曲のフォルダー再生」は、再生中のキー [f] と同じ(終わったら元のプレイリストの、中断した曲の頭から続ける)。


def _gui_queue_view():
    with _GUI_Q_LOCK:
        return [{'folder': x['folder'], 'name': x['name'], 'count': x['count'], 'start': x.get('start')} for x in _gui_queue]


def _gui_queue_clear():
    with _GUI_Q_LOCK:
        _gui_queue.clear()


def _gui_album_run(p):
    """アルバム(フォルダーモード)を再生し、自然に終わったら予約の次のアルバムへ進む"""
    global _gui_album_run_active, _gui_play_natural_end, current_folder_tracks, current_playlist, current_playback_mode
    with _GUI_MENU_LOCK:
        _gui_album_run_active = True
    try:
        cur = p
        while True:
            cleanup_processes()
            current_folder_tracks = []
            current_playlist = []
            print(f"\\n📂 Folder: {cur.get('value_label', '')}")
            print(f"🎵 Playing {len(cur['playlist'])} tracks in folder mode")
            _gui_play_natural_end = False
            play_music_with_mode_switching({'mode': 'folder', 'tracks': cur['playlist']})
            if not _gui_play_natural_end:      # q・GUIの停止・エラーなどで終わった → 予約は進めない
                return
            nxt = None
            while nxt is None:
                with _GUI_Q_LOCK:
                    it = _gui_queue.pop(0) if _gui_queue else None
                if it is None:
                    return
                try:
                    tracks = _gui_album_playlist(it['folder'], it.get('start'))
                except Exception:
                    tracks = []
                if tracks:
                    nxt = {'value_label': it['name'], 'playlist': tracks}
                else:
                    print(f"⚠️ Could not load the reserved album: {it['name']}")
            print("➡️ Playing the next reserved album")
            cur = nxt
    finally:
        if current_playback_mode == 'folder':      # 通常再生のフォルダーモードは、終わってもモードが残る → 戻す(「フォルダー再生中」の誤判定を防ぐ)
            current_playback_mode = 'tempo'
        with _GUI_MENU_LOCK:
            _gui_album_run_active = False


def _gui_api_gapless(data):
    """POST /cmd {"action":"gapless","value":true|false} — ギャップレス再生のON/OFF(メイン画面の [Z] と同じ設定)。
    Omitting value toggles it. It applies from the next album (folder) playback you start (the playback in progress is unchanged)."""
    global gapless_mode_enabled
    v = data.get('value', None)
    _qm = _gui_qobuz_mod()
    if _qm is not None:
        # Qobuz画面: Qobuz側の設定([G]と同じ。次の曲間から反映)
        cur = bool(_gui_qobuz_info().get('gapless'))
        if v is None:
            new = not cur
        elif isinstance(v, bool):
            new = v
        else:
            return {'result': 'error', 'error': 'invalid_value'}
        if new != cur:
            _qm.gui_set_gapless(new)
            print(f"\n🖥️ [GUI] 🔗 Gapless playback (Qobuz): {'ON' if new else 'OFF'} (from the next track change)")
        return {'result': 'ok' if new != cur else 'noop', 'gapless': new, 'next_album_only': False, 'qobuz': True}
    if v is None:
        new = not gapless_mode_enabled
    elif isinstance(v, bool):
        new = v
    else:
        return {'result': 'error', 'error': 'invalid_value'}
    changed = new != gapless_mode_enabled
    gapless_mode_enabled = new
    if changed:
        print(f"\n🖥️ [GUI] 🔗 Gapless playback: {'ON' if new else 'OFF'} (from the next album you start)")
    return {'result': 'ok' if changed else 'noop', 'gapless': bool(gapless_mode_enabled),
            'next_album_only': bool(_gui_play_session)}


def _gui_api_folder_mode():
    """POST /cmd {"action":"folder_mode"} — 再生中の曲のフォルダーを再生する。終わったら、元のプレイリストの中断した曲の頭から続ける([f]と同じ)"""
    global current_playback_mode, current_folder_tracks, mode_change_requested
    with _GUI_MENU_LOCK:
        session = _gui_play_session
    if not session:
        return {'result': 'busy', 'error': 'not_playing'}
    if current_playback_mode == 'folder':
        return {'result': 'noop', 'error': 'already_folder'}
    tr = current_playing_track
    path = tr.get('path') if isinstance(tr, dict) else None
    if not path:
        return {'result': 'error', 'error': 'no_track'}
    folder = os.path.dirname(path)
    tracks = get_folder_tracks(folder)
    if not tracks:
        return {'result': 'error', 'error': 'no_tracks'}
    current_folder_tracks = tracks
    current_playback_mode = 'folder'
    mode_change_requested = True
    print(f"\\n🖥️ [GUI] 📁 Switched to folder mode: {len(tracks)} tracks")
    return {'result': 'ok', 'folder': os.path.basename(folder.rstrip('/')) or folder, 'count': len(tracks)}


def _gui_api_queue(data):
    """予約: queue_add / queue_remove / queue_move / queue_clear / queue_play_now (と folder_mode)"""
    action = data.get('action')
    if action == 'folder_mode':
        return _gui_api_folder_mode()
    if action == 'queue_clear':
        _gui_queue_clear()
        return {'result': 'ok', 'queue': _gui_queue_view()}
    if action in ('queue_remove', 'queue_move'):
        def _int(v):
            return v if isinstance(v, int) and not isinstance(v, bool) else None
        i = _int(data.get('index'))
        with _GUI_Q_LOCK:
            if i is None or not 0 <= i < len(_gui_queue):
                return {'result': 'error', 'error': 'invalid_value'}
            if action == 'queue_remove':
                _gui_queue.pop(i)
            else:
                j = _int(data.get('to'))
                if j is None or not 0 <= j < len(_gui_queue):
                    return {'result': 'error', 'error': 'invalid_value'}
                _gui_queue.insert(j, _gui_queue.pop(i))
        return {'result': 'ok', 'queue': _gui_queue_view()}
    if action == 'queue_play_now':
        with _GUI_Q_LOCK:
            first = _gui_queue.pop(0) if _gui_queue else None
            rest = list(_gui_queue)
        if first is None:
            return {'result': 'error', 'error': 'empty_queue'}
        r = _gui_api_source_command({'action': 'source', 'kind': 'album', 'value': first['folder'], 'start': first.get('start')})
        with _GUI_Q_LOCK:      # 別の音源として始めるとき予約は消える → 残りを戻す
            _gui_queue[:] = rest if r.get('result') == 'ok' else [first] + rest
        r['queue'] = _gui_queue_view()
        return r
    # ---- queue_add ----
    items = data.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= 50:
        return {'result': 'error', 'error': 'invalid_value'}
    entries = []
    for it in items:
        if not isinstance(it, dict):
            return {'result': 'error', 'error': 'invalid_value'}
        folder = _gui_jk_folder_ok(it.get('folder'))
        start = it.get('start')
        if not folder or (start is not None and (isinstance(start, bool) or not isinstance(start, int) or start < 1)):
            return {'result': 'error', 'error': 'invalid_value'}
        try:
            n = len(get_folder_tracks(folder))
        except Exception:
            n = 0
        if n == 0 or (start and start > n):
            return {'result': 'error', 'error': 'no_tracks' if n == 0 else 'invalid_value'}
        nm = it.get('name')
        entries.append({'folder': folder, 'start': start or None, 'count': n - ((start or 1) - 1),
                        'name': (str(nm)[:200] if isinstance(nm, str) and nm.strip() else (os.path.basename(folder.rstrip('/')) or folder))})
    with _GUI_MENU_LOCK:
        at_menu, session, jloop, runact = _gui_menu_waiting, _gui_play_session, _gui_jacket_loop, _gui_album_run_active
    if jloop:
        return {'result': 'error', 'error': 'queue_unavailable', 'menu': _gui_menu_state()}
    if not (at_menu or session):
        return {'result': 'busy', 'error': 'not_at_menu', 'menu': _gui_menu_state()}
    with _GUI_Q_LOCK:
        if len(_gui_queue) + len(entries) > _GUI_QUEUE_MAX:
            return {'result': 'error', 'error': 'queue_full'}
    # メニュー待ちでも再生は始めない(予約に入れるだけ。始めるのは queue_play_now =「予約を再生」。先頭から順に進む)
    with _GUI_Q_LOCK:
        _gui_queue.extend(entries)
    return {'result': 'ok', 'added': len(entries), 'started': False, 'waiting': bool(at_menu),
            'manual': bool(session and not runact), 'queue': _gui_queue_view()}


# ===== ★★★ end of GUI API ★★★ =====


def start_now_playing_server():
    """Now Playingミラーサーバーをバックグラウンドで起動"""
    global now_playing_server_running, now_playing_server_instance, now_playing_server_thread
    if now_playing_server_running:
        return
    import socketserver as _ss

    class NowPlayingHandler(SimpleHTTPRequestHandler):
        timeout = 30  # drop connections that stall while being read, after a while

        def setup(self):
            super().setup()
            try:  # detect clients that vanished (phone left the Wi-Fi, tab closed, etc.)
                import socket as _sk
                self.connection.setsockopt(_sk.SOL_SOCKET, _sk.SO_KEEPALIVE, 1)
                for _o, _v in (('TCP_KEEPIDLE', 30), ('TCP_KEEPINTVL', 10), ('TCP_KEEPCNT', 3)):
                    if hasattr(_sk, _o):
                        self.connection.setsockopt(_sk.IPPROTO_TCP, getattr(_sk, _o), _v)
            except Exception:
                pass

        def end_headers(self):
            if getattr(self, '_set_np_cookie', False):
                self.send_header('Set-Cookie', f"qji_np={_NP_SEC['token']}; Path=/; HttpOnly; SameSite=Strict")
                self._set_np_cookie = False
            self.send_header('X-Content-Type-Options', 'nosniff')
            super().end_headers()

        def _guard(self, login_ok=False):
            # ★ Pre-check: verify the peer, Origin and passcode; if not allowed, answer and return False
            def _deny(code, msg, ctype='text/plain; charset=utf-8'):
                body = msg.encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return False
            if not NOW_PLAYING_ALLOW_PUBLIC_IP and not _peer_is_local_network(self.client_address[0]):
                return _deny(403, 'Forbidden')
            origin = self.headers.get('Origin')
            if origin and _urlp.urlparse(origin).netloc != (self.headers.get('Host') or ''):
                return _deny(403, 'Forbidden (origin)')
            if not NOW_PLAYING_REQUIRE_TOKEN:
                return True
            tok = _NP_SEC['token']
            qs = _urlp.parse_qs(_urlp.urlparse(self.path).query)
            if _token_ok((qs.get('k') or [''])[0], tok):
                self._set_np_cookie = True
                return True
            for part in (self.headers.get('Cookie') or '').split(';'):
                k, _, v = part.strip().partition('=')
                if k == 'qji_np' and _token_ok(v, tok):
                    return True
            if login_ok:
                return True
            _p = _urlp.urlparse(self.path).path
            if self.command in ('GET', 'HEAD') and _p in _NP_LOGIN_PAGES:
                return _deny(401, _np_login_html(_p), 'text/html; charset=utf-8')
            return _deny(403, 'To open this page, open the top page on your phone (the URL without anything after it) and enter the PIN shown in the Qji terminal.')

        def _handle_login(self):
            """POST /login: check the PIN (with lockout after repeated failures) and hand out the session cookie."""
            addr = self.client_address[0]
            nxt = '/'
            def _page(code, message=''):
                body = _np_login_html(nxt, message).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            try:
                length = int(self.headers.get('Content-Length', 0))
            except ValueError:
                length = -1
            if length < 0 or length > 512:
                self.send_response(413)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            form = _urlp.parse_qs(self.rfile.read(length).decode('utf-8', 'replace'))
            cand = (form.get('next') or ['/'])[0]
            nxt = cand if cand in _NP_LOGIN_PAGES else '/'
            if _np_login_locked(addr):
                return _page(429, 'Too many failed attempts. Please wait a while and try again.')
            pin = ''.join(ch for ch in (form.get('pin') or [''])[0] if ch.isdigit())
            if _token_ok(pin, _NP_SEC.get('pin')):
                _np_login_record(addr, True)
                self._set_np_cookie = True
                self.send_response(303)
                self.send_header('Location', nxt)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            _np_login_record(addr, False)
            return _page(401, 'Wrong PIN.')

        def do_GET(self):
            if not self._guard():
                return
            _p = _urlp.urlparse(self.path).path
            if _p == '/' or _p == '/index.html':
                html = get_now_playing_html().encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif _p == '/control' or _p == '/control.html':
                html = get_now_playing_control_html().encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif self.path.startswith('/jacket'):
                with info_display_lock:
                    img_path = current_image_path
                if img_path and os.path.exists(img_path):
                    try:
                        with open(img_path, 'rb') as f:
                            data = f.read()
                        ext = os.path.splitext(img_path)[1].lower().lstrip('.')
                        mime = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                                'png': 'image/png', 'gif': 'image/gif',
                                'bmp': 'image/bmp'}.get(ext, 'image/jpeg')
                        self.send_response(200)
                        self.send_header('Content-Type', mime)
                        self.send_header('Content-Length', str(len(data)))
                        self.send_header('Cache-Control', 'no-cache')
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    except:
                        pass
                self.send_response(404)
                self.end_headers()
            elif self.path.startswith('/info'):
                # ★ 楽曲情報エンドポイント（Wikipedia無料版）
                from urllib.parse import urlparse, parse_qs, unquote as _unq
                _parsed = urlparse(self.path)
                _params = parse_qs(_parsed.query)
                _title     = _unq(_params.get('title', [''])[0])[:200]
                _composer  = _unq(_params.get('composer', [''])[0])[:200]
                _performer = _unq(_params.get('performer', [''])[0])[:200]
                _album     = _unq(_params.get('album', [''])[0])[:200]
                _result    = _fetch_music_info(_title, _composer, _performer, _album)
                _body = json.dumps(_result, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(_body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(_body)
            elif _p == '/api/state':
                try:
                    _body = json.dumps(_gui_api_state(), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                except Exception:
                    _body = b'{"result":"error"}'
                    self.send_response(500)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(_body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(_body)
            elif _p == '/events':
                if not _np_sse_acquire():
                    self.send_response(503)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-cache')
                self.send_header('Connection', 'keep-alive')
                self.end_headers()
                last_sent = {}
                _last_write = time.time()
                try:
                    while now_playing_server_running:
                        with info_display_lock:
                            info = current_track_info.copy()
                            img_path = current_image_path
                        has_image = bool(img_path and os.path.exists(img_path))
                        payload = {
                            'title':        info.get('title', ''),
                            'composer':     info.get('composer', ''),
                            'performer':    info.get('performer', ''),
                            'conductor':    info.get('conductor', ''),
                            'album':        info.get('album', ''),
                            'is_radio':     info.get('mode', '') == 'radio',
                            'track_num':    info.get('track_num', 0),
                            'total_tracks': info.get('total_tracks', 0),
                            'has_image':    has_image,
                            'image_ts':     str(int(os.path.getmtime(img_path) * 1000))
                                             if has_image else '0',
                            'gain_db':      get_live_gain_db(),
                            'receiver':     _gui_receiver_active() or '',      # 'airplay' / 'dlna'(受信中): 画面の「次の曲へ」「再生を終了」を無効にする
                        }
                        if payload != last_sent:
                            line = 'data: ' + json.dumps(payload, ensure_ascii=False) + '\n\n'
                            self.wfile.write(line.encode('utf-8'))
                            self.wfile.flush()
                            last_sent = payload
                            _last_write = time.time()
                        elif time.time() - _last_write >= 5.0:
                            # heartbeat: lets the server notice a closed connection (EventSource ignores lines starting with ':')
                            self.wfile.write(b': keepalive\n\n')
                            self.wfile.flush()
                            _last_write = time.time()
                        time.sleep(1.0)
                except:
                    pass
                finally:
                    _np_sse_release()
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            if _urlp.urlparse(self.path).path == '/login':
                if self._guard(login_ok=True):
                    self._handle_login()
                return
            if not self._guard():
                return
            if self.path == '/cmd':
                import json as _json
                try:
                    length = int(self.headers.get('Content-Length', 0))
                except ValueError:
                    length = -1
                if length < 0 or length > 4096:
                    self.send_response(413)
                    self.end_headers()
                    return
                body = self.rfile.read(length)
                try:
                    data = _json.loads(body)
                    action = data.get('action', '')
                except Exception:
                    action = ''

                global next_track_requested, stop_playback
                msg = 'unknown'
                _noop_reason = None
                if action in ('next', 'stop') and _gui_receiver_active():
                    # AirPlay/DLNA の受信中: 再生プロセスを止めると、AirPlay は接続が切れた扱いで再起動し、DLNA は受信自体が終わってしまう。
                    # 曲の操作は送る側の機器で行う。受信を止めるのは GUI の「再生を止めてメニューに戻る」(to_menu)
                    msg = 'noop'; _noop_reason = 'receiver'
                elif action == 'next' and _gui_radio_active:
                    msg = 'noop'     # ラジオに「次の曲」は無い(プロセスを止めるとラジオが終わってしまう)
                elif action == 'next':
                    next_track_requested = True
                    # ローカル再生プロセスをスキップ
                    for proc in list(current_processes.values()):
                        if proc and proc.poll() is None:
                            try:
                                proc.terminate()
                            except Exception:
                                pass
                    # Qobuz が実行中なら _next_flag + プリバッファ中断
                    import sys as _sys
                    _qobuz = _sys.modules.get('qji_qobuzdsp')
                    if _qobuz:
                        _qobuz._next_flag = True
                        try: _qobuz._pb_abort_next()
                        except Exception: pass
                    # SoundCloud が実行中なら remote フラグ
                    _sc = _sys.modules.get('qji_soundcloud')
                    if _sc:
                        _sc._remote_next_flag = True
                        for proc in list(_sc._procs.values()):
                            if proc and proc.poll() is None:
                                try: proc.terminate()
                                except Exception: pass
                    # YouTube Music が実行中なら remote フラグ
                    _yt = _sys.modules.get('qji_ytmusic')
                    if _yt:
                        _yt._remote_next_flag = True
                        for proc in list(_yt._procs.values()):
                            if proc and proc.poll() is None:
                                try: proc.terminate()
                                except Exception: pass
                    msg = 'ok'
                elif action == 'stop':
                    _gui_stop_all_playback()
                    msg = 'ok'

                elif action in ('prev', 'qobuz_browser', 'jacket_show'):
                    # ★ GUI補助アプリ用: Qobuz画面の「前の曲へ」・ブラウザー画面を開き直す
                    resp = _json.dumps(_gui_api_cover_command() if action == 'jacket_show' else _gui_api_qobuz_command(data),
                                       ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action == 'set_volume':
                    _val = data.get('value', 0)
                    try:
                        import math as _math
                        _f = float(_val)
                        if not _math.isfinite(_f):
                            raise ValueError('non-finite')
                        _new_db = set_live_gain_db(_f)
                        msg = 'ok'
                    except Exception:
                        msg = 'error'
                    resp = _json.dumps({'result': msg, 'gain_db': get_live_gain_db()}).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action in ('dsp_venue', 'dsp_bypass'):
                    # ★ GUI補助アプリ用: 音場切替/バイパス（切替に約4秒かかるため、この応答は完了後に返る）
                    resp = _json.dumps(_gui_api_dsp_command(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action in ('dac_list', 'dac_set'):
                    # ★ GUI補助アプリ用: 出力カードの再設定(端末の [X] 相当)。dac_set は再起動に約5秒かかり、応答は完了後に返る
                    resp = _json.dumps(_gui_api_dac_command(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action in ('field_set', 'field_reset'):
                    # ★ GUI補助アプリ用: 音場プリセット([e])
                    resp = _json.dumps(_gui_api_field_command(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action == 'gapless':
                    # ★ GUI補助アプリ用: ギャップレス再生のON/OFF
                    resp = _json.dumps(_gui_api_gapless(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action == 'airplay_preset':
                    # ★ GUI補助アプリ用: AirPlay音場メモリー([m])
                    resp = _json.dumps(_gui_api_airplay_command(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action in ('field_memory', 'profile_preview', 'profile_save'):
                    # ★ GUI補助アプリ用: 音場プリセットの記憶([m]相当)と、音源プロファイルの保存([s]相当)
                    _fn = _gui_api_field_memory_command if action == 'field_memory' else _gui_api_profile_command
                    resp = _json.dumps(_fn(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action == 'filter_preset':
                    # ★ GUI補助アプリ用: フィルター([c]相当・ローカル再生のみ)
                    resp = _json.dumps(_gui_api_filter_command(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                elif action in ('source', 'quit', 'to_menu', 'source_options', 'source_preview', 'favorites_list', 'jacket_albums', 'jacket_tracks',
                    'radio_stations', 'radio_add', 'radio_remove', 'folder_mode', 'queue_add', 'queue_remove', 'queue_move', 'queue_clear', 'queue_play_now'):
                    # ★ GUI補助アプリ用: 音源の選択(メイン画面の操作)・再生を止めてメニューに戻る
                    resp = _json.dumps(_gui_api_source_command(data), ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                resp = _json.dumps({'result': msg, **({'reason': _noop_reason} if _noop_reason else {})}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            pass

    def run_server():
        global now_playing_server_instance
        _ss.ThreadingTCPServer.allow_reuse_address = True
        _ss.ThreadingTCPServer.daemon_threads = True
        try:
            with _ss.ThreadingTCPServer(('', NOW_PLAYING_PORT), NowPlayingHandler) as httpd:
                now_playing_server_instance = httpd
                httpd.timeout = 1
                while now_playing_server_running:
                    httpd.handle_request()
        except OSError as e:
            print(f"⚠️ Now Playing server failed to start: {e}")

    now_playing_server_running = True
    now_playing_server_thread = threading.Thread(target=run_server, daemon=True)
    now_playing_server_thread.start()
    ip = get_local_ip()
    _NP_SEC['token'] = _secrets.token_urlsafe(9)  # this session's passcode
    _NP_SEC['pin'] = _np_new_pin()  # 6-digit PIN for phones
    _gui_api_write_info()  # ★ GUI補助アプリ用の接続情報(~/.qji/gui.json)
    _np_q = ''  # the URLs stay short and plain: phones sign in with the PIN (or the QR code)
    print(f"\n📱 Now Playing mirror started!")
    print(f"   🖼  Cover display   → http://{ip}:{NOW_PLAYING_PORT}/{_np_q}")
    print(f"   🎛  Playback control → http://{ip}:{NOW_PLAYING_PORT}/control{_np_q}")
    if NOW_PLAYING_REQUIRE_TOKEN:
        print(f"   🔐 PIN: {_NP_SEC['pin']}   <- open the URL above on your phone and enter this")
        _np_print_qr(f"http://{ip}:{NOW_PLAYING_PORT}/control?k={_NP_SEC['token']}")
    print(f"   (accessible from any device on the same Wi-Fi)\n")

def stop_now_playing_server():
    """Now Playingサーバーを停止"""
    global now_playing_server_running, now_playing_server_instance
    now_playing_server_running = False
    _gui_api_remove_info()
    if now_playing_server_instance:
        try:
            now_playing_server_instance.server_close()
        except:
            pass
        now_playing_server_instance = None


# ===== ★★★ プリセット管理機能 ★★★ =====

def save_current_preset(preset_name):
    """現在の設定をプリセットとして保存"""
    global CURRENT_VOLUME, output_device, current_audio_preset, current_gain_preset
    global loudness_normalization, tinnitus_reduction_mode, gapless_mode_enabled, musikverein_echo_mode
    global upsampling_target_rate, musikverein_room_effects, air_particle_layer
    
    preset_data = {
        'volume': CURRENT_VOLUME,
        'output_device': output_device,
        'audio_preset': current_audio_preset,
        'gain_preset': current_gain_preset,
        'loudness_normalization': loudness_normalization,
        'tinnitus_reduction_mode': tinnitus_reduction_mode,
        'air_particle_layer': air_particle_layer,
        'gapless_mode': gapless_mode_enabled,
        'echo_mode': musikverein_echo_mode,
        'upsampling_rate': upsampling_target_rate,
        'musikverein_room_effects': musikverein_room_effects,  # ★★★ 追加 ★★★
        'filter_preset': current_filter_preset,               # ★★★ 追加: ジャンル別フィルタープリセット ★★★
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S')
    }
    
    # 既存のプリセットを読み込み
    presets = load_presets()
    
    # 新しいプリセットを追加
    presets[preset_name] = preset_data
    
    # ファイルに保存
    try:
        with open(PRESETS_FILE, 'w', encoding='utf-8') as f:
            json.dump(presets, f, ensure_ascii=False, indent=2)
        print(f"✅ Preset '{preset_name}' saved")
        return True
    except Exception as e:
        print(f"⚠️ Failed to save preset: {e}")
        return False

def load_presets():
    """保存されているプリセットを全て読み込み"""
    if not os.path.exists(PRESETS_FILE):
        return {}
    
    try:
        with open(PRESETS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"⚠️ Failed to load preset file: {e}")
        return {}

def apply_preset(preset_name):
    """指定したプリセットを適用"""
    global CURRENT_VOLUME, output_device, current_audio_preset, current_gain_preset
    global loudness_normalization, tinnitus_reduction_mode, gapless_mode_enabled
    global upsampling_target_rate, musikverein_room_effects, current_filter_preset
    
    presets = load_presets()
    
    if preset_name not in presets:
        print(f"⚠️ Preset '{preset_name}' not found")
        return False
    
    preset = presets[preset_name]
    
    try:
        CURRENT_VOLUME = preset.get('volume', -3)
        output_device = preset.get('output_device', 'hw:2,0')
        current_audio_preset = preset.get('audio_preset', 'none')
        current_gain_preset = preset.get('gain_preset', 'classical')
        loudness_normalization = preset.get('loudness_normalization', False)
        tinnitus_reduction_mode = preset.get('tinnitus_reduction_mode', False)
        air_particle_layer = preset.get('air_particle_layer', True)
        gapless_mode_enabled = preset.get('gapless_mode', False)
        musikverein_echo_mode = preset.get('echo_mode', 'classical')
        upsampling_target_rate = preset.get('upsampling_rate', 0)
        musikverein_room_effects = preset.get('musikverein_room_effects', True)  # ★★★ 追加 ★★★
        current_filter_preset = preset.get('filter_preset', 'musikverein')       # ★★★ 追加 ★★★
        
        print(f"✅ Preset '{preset_name}' applied")
        show_current_settings()
        return True
    except Exception as e:
        print(f"⚠️ Failed to apply preset: {e}")
        return False

def delete_preset(preset_name):
    """プリセットを削除"""
    presets = load_presets()
    
    if preset_name not in presets:
        print(f"⚠️ Preset '{preset_name}' not found")
        return False
    
    del presets[preset_name]
    
    try:
        with open(PRESETS_FILE, 'w', encoding='utf-8') as f:
            json.dump(presets, f, ensure_ascii=False, indent=2)
        print(f"✅ Preset '{preset_name}' deleted")
        return True
    except Exception as e:
        print(f"⚠️ Failed to delete preset: {e}")
        return False

def list_presets():
    """保存されているプリセット一覧を表示"""
    presets = load_presets()
    
    if not presets:
        print("\n📋 No saved presets")
        return []
    
    print("\n📋 Saved presets:")
    print("=" * 80)
    
    preset_names = list(presets.keys())
    for i, name in enumerate(preset_names, 1):
        preset = presets[name]
        print(f"{i}. {name}")
        print(f"   Volume: {preset.get('volume', 'N/A')} dB")
        print(f"   Output device: {preset.get('output_device', 'N/A')}")
        print(f"   Audio preset: {preset.get('audio_preset', 'N/A')}")
        print(f"   Gain preset: {preset.get('gain_preset', 'N/A')}")
        print(f"   Loudness norm.: {'ON' if preset.get('loudness_normalization') else 'OFF'}")
        print(f"   Tinnitus red.: {'ON' if preset.get('tinnitus_reduction_mode') else 'OFF'}")
        print(f"   Musikverein: {'ON' if preset.get('musikverein_room_effects', True) else 'OFF'}")  # ★★★ 追加 ★★★
        print(f"   Gapless: {'ON' if preset.get('gapless_mode') else 'OFF'}")
        upsample = preset.get('upsampling_rate', 0)
        upsample_str = f"{upsample//1000} kHz" if upsample > 0 else "OFF"
        print(f"   Upsampling: {upsample_str}")
        print(f"   Saved at: {preset.get('timestamp', 'N/A')}")
        print()
    
    return preset_names

def show_current_settings():
    """現在の設定を表示"""
    print("\n⚙️  Current settings:")
    print("=" * 60)
    print(f"  Volume: {CURRENT_VOLUME} dB")
    print(f"  Output device: {output_device}")
    print(f"  Audio preset: {current_audio_preset}")
    print(f"  Gain preset: {current_gain_preset}")
    print(f"  Loudness norm.: {'ON' if loudness_normalization else 'OFF'}")
    print(f"  Tinnitus red.: {'ON' if tinnitus_reduction_mode else 'OFF'}")
    print(f"  Air Particle Layer: {'ON' if air_particle_layer else 'OFF'}")
    print(f"  Musikverein room effects: {'ON' if musikverein_room_effects else 'OFF'}")  # ★★★ 追加 ★★★
    print(f"  Gapless playback: {'ON' if gapless_mode_enabled else 'OFF'}")
    upsample_str = f"{upsampling_target_rate//1000} kHz" if upsampling_target_rate > 0 else "OFF"
    print(f"  Upsampling: {upsample_str}")
    print("=" * 60)

def preset_management_menu():
    """プリセット管理メニュー"""
    while True:
        print("\n" + "=" * 60)
        print("💾 Preset management")
        print("=" * 60)
        print("1. Save current settings as a preset")
        print("2. Load and apply a preset")
        print("3. List presets")
        print("4. Delete a preset")
        print("5. Show current settings")
        print("0. Back to main menu")
        print("=" * 60)
        
        choice = input("\nSelect: ").strip()
        
        if choice == '1':
            # プリセット保存
            show_current_settings()
            preset_name = input("\nEnter preset name: ").strip()
            if not preset_name:
                print("⚠️ No preset name entered")
                continue
            
            # 既存のプリセットを確認
            presets = load_presets()
            if preset_name in presets:
                confirm = input(f"⚠️ Preset '{preset_name}' already exists. Overwrite? (y/n): ").strip().lower()
                if confirm != 'y':
                    print("Cancelled")
                    continue
            
            save_current_preset(preset_name)
        
        elif choice == '2':
            # プリセット読み込み
            preset_names = list_presets()
            if not preset_names:
                input("\nPress Enter to continue...")
                continue
            
            selection = input("\nEnter preset number to load (or name): ").strip()
            
            # 番号で選択
            if selection.isdigit():
                idx = int(selection) - 1
                if 0 <= idx < len(preset_names):
                    apply_preset(preset_names[idx])
                else:
                    print("⚠️ Invalid number")
            # 名前で選択
            else:
                apply_preset(selection)
            
            input("\nPress Enter to continue...")
        
        elif choice == '3':
            # プリセット一覧表示
            list_presets()
            input("\nPress Enter to continue...")
        
        elif choice == '4':
            # プリセット削除
            preset_names = list_presets()
            if not preset_names:
                input("\nPress Enter to continue...")
                continue
            
            selection = input("\nEnter preset number to delete (or name): ").strip()
            
            # 番号で選択
            if selection.isdigit():
                idx = int(selection) - 1
                if 0 <= idx < len(preset_names):
                    confirm = input(f"⚠️ Delete preset '{preset_names[idx]}'? (y/n): ").strip().lower()
                    if confirm == 'y':
                        delete_preset(preset_names[idx])
                else:
                    print("⚠️ Invalid number")
            # 名前で選択
            else:
                confirm = input(f"⚠️ Delete preset '{selection}'? (y/n): ").strip().lower()
                if confirm == 'y':
                    delete_preset(selection)
            
            input("\nPress Enter to continue...")
        
        elif choice == '5':
            # 現在の設定表示
            show_current_settings()
            input("\nPress Enter to continue...")
        
        elif choice == '0':
            break
        
        else:
            print("⚠️ Invalid selection")

# ===== Favorites feature =====
def load_favorites():
    """Load the favorites list (returns an empty list if the file doesn't exist)"""
    if not os.path.exists(FAVORITES_FILE):
        return []
    try:
        with open(FAVORITES_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
        return []
    except Exception as e:
        print(f"⚠️ Failed to read the favorites file: {e}")
        return []


def _save_favorites(favorites):
    """Save the favorites list to disk"""
    try:
        with open(FAVORITES_FILE, 'w', encoding='utf-8') as f:
            json.dump(favorites, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        print(f"⚠️ Failed to save favorites: {e}")
        return False


def _derive_auto_tags(track):
    """Derive automatic organizing tags for a favorite from the track's metadata"""
    tags = []
    for key in ('genre', 'mood'):
        val = (track.get(key) or '').strip()
        if val and val not in tags:
            tags.append(val)
    return tags


def add_favorite(track, extra_tags=None, note=''):
    """Add a track to favorites (same path updates nothing — avoids duplicates)"""
    if not track or not track.get('path'):
        return False, "No track information available to register"

    favorites = load_favorites()
    path = track['path']

    tags = _derive_auto_tags(track)
    if extra_tags:
        for t in extra_tags:
            t = t.strip()
            if t and t not in tags:
                tags.append(t)

    entry = {
        'path': path,
        'title': track.get('title', os.path.basename(path)),
        'artist': track.get('artist', ''),
        'composer': track.get('composer', ''),
        'performer': track.get('performer', ''),
        'conductor': track.get('conductor', ''),
        'album': track.get('album', ''),
        'genre': track.get('genre', ''),
        'mood': track.get('mood', ''),
        'tags': tags,
        'note': note,
        'added': time.strftime('%Y-%m-%d %H:%M:%S'),
    }

    for i, existing in enumerate(favorites):
        if existing.get('path') == path:
            # Already registered — keep existing tags/notes, just report it
            return False, f"'{entry['title']}' is already in your favorites"

    favorites.append(entry)
    if _save_favorites(favorites):
        return True, f"⭐ Added '{entry['title']}' to favorites" + (f" (tags: {', '.join(tags)})" if tags else "")
    return False, "Failed to save"


def remove_favorite(path):
    """Remove a track from favorites"""
    favorites = load_favorites()
    new_favorites = [f for f in favorites if f.get('path') != path]
    if len(new_favorites) == len(favorites):
        return False, "That track wasn't found in favorites"
    if _save_favorites(new_favorites):
        return True, "🗑️ Removed from favorites"
    return False, "Failed to save the removal"


def _all_favorite_tags(favorites):
    """Tally every tag currently used across favorites, with counts"""
    counts = {}
    for f in favorites:
        for t in f.get('tags', []):
            counts[t] = counts.get(t, 0) + 1
    return counts


def print_favorites(favorites, header="⭐ Favorites"):
    """Print the favorites list with numbering"""
    print(f"\n{header} ({len(favorites)} tracks)")
    print("=" * 70)
    if not favorites:
        print("  (none registered)")
        return
    for i, f in enumerate(favorites, 1):
        exists = "" if os.path.exists(f.get('path', '')) else "  ⚠️ file not found"
        tag_str = f" [{', '.join(f.get('tags', []))}]" if f.get('tags') else ""
        artist_line = f.get('artist') or f.get('performer') or f.get('composer') or ''
        print(f"{i:>3}. {f.get('title', '?')}  — {artist_line}{tag_str}{exists}")
        if f.get('note'):
            print(f"      💬 {f['note']}")
    print("=" * 70)


def cleanup_missing_favorites():
    """Detect favorites whose file can no longer be found, and remove them after confirmation"""
    favorites = load_favorites()
    missing = [f for f in favorites if not os.path.exists(f.get('path', ''))]
    if not missing:
        print("\n✅ No favorites are missing their file")
        return
    print(f"\n⚠️ {len(missing)} favorite(s) are missing their file:")
    for f in missing:
        print(f"  - {f.get('title', '?')} ({f.get('path', '')})")
    confirm = input("\nRemove these from favorites? (y/n): ").strip().lower()
    if confirm == 'y':
        remaining = [f for f in favorites if os.path.exists(f.get('path', ''))]
        if _save_favorites(remaining):
            print(f"🗑️ Cleaned up {len(missing)} entr{'y' if len(missing) == 1 else 'ies'}")
    else:
        print("Cancelled")


def _list_favorite_tags_numbered(favorites):
    """Print tags sorted by frequency with numbers, and return the tag list"""
    tag_counts = _all_favorite_tags(favorites)
    tags_sorted = [t for t, _ in sorted(tag_counts.items(), key=lambda x: -x[1])]
    if not tags_sorted:
        return []
    print("\n📌 Tags currently in use:")
    for i, t in enumerate(tags_sorted, 1):
        print(f"  {i:>2}. {t} ({tag_counts[t]} tracks)")
    return tags_sorted


def _prompt_tag_choice(tags_sorted, prompt_text):
    """Let the user choose a tag by number, or by name (case-insensitive)"""
    sel = input(f"\n{prompt_text}").strip()
    if not sel:
        return None
    if sel.isdigit():
        idx = int(sel) - 1
        if 0 <= idx < len(tags_sorted):
            return tags_sorted[idx]
        print("⚠️ Invalid number")
        return None
    # Match against existing tags case-insensitively
    for t in tags_sorted:
        if t.lower() == sel.lower():
            return t
    # No exact match — return as-is (downstream filtering is also case-insensitive)
    return sel


def _favorites_matching_tag(favorites, tag_query):
    """Filter favorites by tag name, matched case-insensitively"""
    q = tag_query.lower()
    return [f for f in favorites if any((t or '').lower() == q for t in f.get('tags', []))]


def favorites_menu():
    """Favorites management menu (list / filter by tag / play / edit / delete / cleanup)"""
    while True:
        favorites = load_favorites()
        print("\n" + "=" * 70)
        print("⭐ Favorites")
        print("=" * 70)
        print(f"1. Show the list (all {len(favorites)} tracks)")
        print("2. Filter and show by tag")
        print("3. Shuffle-play all favorites")
        print("4. Play tracks matching a tag")
        print("5. Pick and play a single track")
        print("6. Edit tags / notes")
        print("7. Remove from favorites")
        print("8. Clean up missing files (broken-path check)")
        print("0. Back to the main menu")
        print("=" * 70)

        choice = input("\nSelect: ").strip()

        if choice == '1':
            print_favorites(favorites)
            input("\nPress Enter to continue...")

        elif choice == '2':
            tags_sorted = _list_favorite_tags_numbered(favorites)
            if not tags_sorted:
                print("\n(No favorites have tags yet)")
                input("\nPress Enter to continue...")
                continue
            tag = _prompt_tag_choice(tags_sorted, "Enter a tag to show, by number or name: ")
            if not tag:
                continue
            filtered = _favorites_matching_tag(favorites, tag)
            print_favorites(filtered, header=f"⭐ Favorites tagged \"{tag}\"")
            input("\nPress Enter to continue...")

        elif choice == '3':
            if not favorites:
                print("\n(No favorites registered)")
                input("\nPress Enter to continue...")
                continue
            playable = [f for f in favorites if os.path.exists(f.get('path', ''))]
            if not playable:
                print("\n⚠️ None of your favorites are playable (no files found)")
                input("\nPress Enter to continue...")
                continue
            print(f"\n🎧 Shuffle-playing {len(playable)} favorite track(s)")
            play_music_with_mode_switching(playable.copy())
            continue

        elif choice == '4':
            tags_sorted = _list_favorite_tags_numbered(favorites)
            if not tags_sorted:
                print("\n(No favorites have tags yet)")
                input("\nPress Enter to continue...")
                continue
            tag = _prompt_tag_choice(tags_sorted, "Enter a tag to play, by number or name: ")
            if not tag:
                continue
            filtered = [f for f in _favorites_matching_tag(favorites, tag) if os.path.exists(f.get('path', ''))]
            if not filtered:
                print(f"\n⚠️ No playable tracks tagged \"{tag}\"")
                input("\nPress Enter to continue...")
                continue
            print(f"\n🎧 Playing {len(filtered)} track(s) tagged \"{tag}\"")
            play_music_with_mode_switching(filtered.copy())
            continue

        elif choice == '5':
            if not favorites:
                print("\n(No favorites registered)")
                input("\nPress Enter to continue...")
                continue
            print_favorites(favorites)
            sel = input("\nEnter the number of the track to play: ").strip()
            if sel.isdigit() and 1 <= int(sel) <= len(favorites):
                target = favorites[int(sel) - 1]
                if not os.path.exists(target.get('path', '')):
                    print("⚠️ File not found")
                    input("\nPress Enter to continue...")
                    continue
                print(f"\n🎧 Playing '{target.get('title')}'")
                play_music_with_mode_switching([dict(target)])
                continue
            else:
                print("⚠️ Invalid number")
                input("\nPress Enter to continue...")

        elif choice == '6':
            if not favorites:
                print("\n(No favorites registered)")
                input("\nPress Enter to continue...")
                continue
            print_favorites(favorites)
            sel = input("\nEnter the number of the track to edit: ").strip()
            if sel.isdigit() and 1 <= int(sel) <= len(favorites):
                idx = int(sel) - 1
                target = favorites[idx]
                print(f"\nCurrent tags: {', '.join(target.get('tags', [])) or '(none)'}")
                new_tags = input("New tags, comma-separated (Enter to keep, '-' to clear all): ").strip()
                if new_tags == '-':
                    target['tags'] = []
                elif new_tags:
                    target['tags'] = [t.strip() for t in new_tags.split(',') if t.strip()]
                print(f"Current note: {target.get('note') or '(none)'}")
                new_note = input("New note (Enter to keep, '-' to clear): ").strip()
                if new_note == '-':
                    target['note'] = ''
                elif new_note:
                    target['note'] = new_note
                if _save_favorites(favorites):
                    print("✅ Updated")
                input("\nPress Enter to continue...")
            else:
                print("⚠️ Invalid number")
                input("\nPress Enter to continue...")

        elif choice == '7':
            if not favorites:
                print("\n(No favorites registered)")
                input("\nPress Enter to continue...")
                continue
            print_favorites(favorites)
            sel = input("\nEnter the number of the track to remove: ").strip()
            if sel.isdigit() and 1 <= int(sel) <= len(favorites):
                target = favorites[int(sel) - 1]
                confirm = input(f"⚠️ Remove '{target.get('title')}' from favorites? (y/n): ").strip().lower()
                if confirm == 'y':
                    ok, msg = remove_favorite(target.get('path'))
                    print(msg)
            else:
                print("⚠️ Invalid number")
            input("\nPress Enter to continue...")

        elif choice == '8':
            cleanup_missing_favorites()
            input("\nPress Enter to continue...")

        elif choice == '0':
            break

        else:
            print("⚠️ Invalid selection")


# ===== イコライザー統合 =====
EQUALIZER_SCRIPT = os.path.expanduser('~/audio_equalizer.py')

def get_equalizer_sox_filters():
    """イコライザーのSoXフィルターを取得"""
    try:
        result = subprocess.run(
            ['python3', EQUALIZER_SCRIPT, '--sox-filters'],
            capture_output=True, text=True, timeout=1
        )
        filters_str = result.stdout.strip()
        return filters_str.split() if filters_str else []
    except:
        return []

def get_equalizer_ffmpeg_filter():
    """イコライザーのFFmpegフィルターを取得"""
    try:
        result = subprocess.run(
            ['python3', EQUALIZER_SCRIPT, '--ffmpeg-filter'],
            capture_output=True, text=True, timeout=1
        )
        return result.stdout.strip()
    except:
        return ""
# ===== イコライザー統合ここまで =====


# ★★★ サンプリングレート取得関数 ★★★
def get_sample_rate(file_path):
    """
    音声ファイルのサンプリングレートを取得する
    取得できない場合は44100を返す（デフォルト）
    """
    try:
        # mutagenを使用してサンプリングレートを取得
        audio = File(file_path)
        if audio and hasattr(audio.info, 'sample_rate'):
            return int(audio.info.sample_rate)
    except:
        pass
    
    # mutagenで取得できなかった場合はffprobeを使用
    try:
        cmd = [
            'ffprobe',
            '-v', 'error',
            '-select_streams', 'a:0',
            '-show_entries', 'stream=sample_rate',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            file_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip())
    except:
        pass
    
    # デフォルト値を返す
    return 44100


def get_channel_count(file_path):
    """
    Return the channel count of an audio file.
    Returns None if it cannot be determined (treated as undecidable, i.e. no warning).
    """
    try:
        audio = File(file_path)
        if audio and hasattr(audio.info, 'channels'):
            return int(audio.info.channels)
    except Exception:
        pass

    try:
        cmd = [
            'ffprobe',
            '-v', 'error',
            '-select_streams', 'a:0',
            '-show_entries', 'stream=channels',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            file_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip())
    except Exception:
        pass

    return None


def _check_gapless_batch_format_mismatch(batch_tracks, expected_rate):
    """
    For every track in a gapless batch, check beforehand that the sample rate / channel count
    matches the first track.

    ffmpeg's concat demuxer (-f concat) does not re-align the stream format
    between segments. So if a track with a different format is mixed into
    the middle of a batch, ffmpeg may terminate abnormally the moment it switches
    to that track (a typical cause when playback suddenly dies on one particular
    track of a LAN source).

    Here every track is probed lightly before playback starts, and any track that
    differs from the first one is named in a warning. This is a warning only;
    playback itself is not stopped (the probe could occasionally be wrong).
    """
    mismatches = []
    for track in batch_tracks:
        path = track.get('path', '')
        if not path or not os.path.exists(path):
            continue
        rate = get_sample_rate(path)
        channels = get_channel_count(path)
        if rate and rate != expected_rate:
            name = track.get('title', os.path.basename(path))
            mismatches.append(f"  - {name} ... {rate}Hz (other tracks: {expected_rate}Hz)")
        elif channels is not None and channels not in (1, 2):
            # Anything other than mono/stereo (e.g. a single surround track mixed in) also deserves a warning
            name = track.get('title', os.path.basename(path))
            mismatches.append(f"  - {name} ... {channels}ch")

    if mismatches:
        print("\n⚠️  Gapless playback: tracks with different formats are mixed in")
        print("   (Playback may stop at the moment it switches to such a track)")
        for line in mismatches[:10]:
            print(line)
        if len(mismatches) > 10:
            print(f"  ... and {len(mismatches) - 10} more")
        print()


# ★★★ 音量一定化(loudnorm)用: 実測値キャッシュ ★★★
LOUDNESS_CACHE_FILE = os.path.expanduser('~/.qji_loudness_cache.json')
_loudness_cache_lock = threading.Lock()
_loudness_cache_mem = None  # メモリ上キャッシュ（プロセス内で使い回す）


def _load_loudness_cache():
    global _loudness_cache_mem
    if _loudness_cache_mem is not None:
        return _loudness_cache_mem
    try:
        with open(LOUDNESS_CACHE_FILE, 'r', encoding='utf-8') as f:
            _loudness_cache_mem = json.load(f)
    except Exception:
        _loudness_cache_mem = {}
    return _loudness_cache_mem


def _save_loudness_cache():
    if _loudness_cache_mem is None:
        return
    try:
        with open(LOUDNESS_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(_loudness_cache_mem, f, ensure_ascii=False)
    except Exception:
        pass


def measure_track_loudness(file_path, target_i='-16', target_tp='-2.0', target_lra='11'):
    """
    ffmpeg loudnorm の1パス目（解析のみ・出力なし）を実行し、
    そのファイル固有の実測ラウドネス値(measured_I/TP/LRA/thresh, offset)を取得する。
    同一ファイル(パス+更新日時+サイズ)は ~/.qji_loudness_cache.json にキャッシュして再解析を省略する。

    戻り値: dict（measured_I, measured_TP, measured_LRA, measured_thresh, offset） または None（失敗時）
    """
    try:
        st = os.stat(file_path)
        cache_key = f"{file_path}|{st.st_mtime}|{st.st_size}|{target_i}|{target_tp}|{target_lra}"
    except OSError:
        return None

    with _loudness_cache_lock:
        cache = _load_loudness_cache()
        if cache_key in cache:
            return cache[cache_key]

    cmd = [
        'ffmpeg', '-hide_banner', '-nostats',
        '-i', file_path,
        '-af', f'loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json',
        '-f', 'null', '-'
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        stderr = result.stderr or ''
        start = stderr.rfind('{')
        end = stderr.rfind('}')
        if start == -1 or end == -1 or end < start:
            return None
        stats = json.loads(stderr[start:end + 1])
        measured = {
            'measured_I':      stats.get('input_i'),
            'measured_TP':     stats.get('input_tp'),
            'measured_LRA':    stats.get('input_lra'),
            'measured_thresh': stats.get('input_thresh'),
            'offset':          stats.get('target_offset'),
        }
        # 実測値が異常(nan/inf等)な場合は使わない
        for v in measured.values():
            fv = float(v)
            if fv != fv or fv in (float('inf'), float('-inf')):
                return None
    except Exception:
        return None

    with _loudness_cache_lock:
        cache = _load_loudness_cache()
        cache[cache_key] = measured
        _save_loudness_cache()

    return measured


def _format_linear_loudnorm(measured, target_i='-16', target_tp='-2.0', target_lra='11'):
    """実測値(measure_track_loudness の戻り値)から2パス(linear=true)の
    loudnormフィルター文字列を組み立てる。末尾にカンマを含む。"""
    return (
        f'loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:'
        f"measured_I={measured['measured_I']}:"
        f"measured_TP={measured['measured_TP']}:"
        f"measured_LRA={measured['measured_LRA']}:"
        f"measured_thresh={measured['measured_thresh']}:"
        f"offset={measured['offset']}:linear=true,"
    )


def _peek_cached_loudness(file_path, target_i='-16', target_tp='-2.0', target_lra='11'):
    """ffmpegを一切呼ばず、キャッシュに実測値が既にあるかどうかだけを確認する。
    os.stat()＋辞書参照のみなので実質コスト0。再生開始を絶対にブロックしない
    ためにこれを使い、無ければ従来の1パス方式にフォールバックする。"""
    if not file_path:
        return None
    try:
        st = os.stat(file_path)
        cache_key = f"{file_path}|{st.st_mtime}|{st.st_size}|{target_i}|{target_tp}|{target_lra}"
    except OSError:
        return None
    with _loudness_cache_lock:
        cache = _load_loudness_cache()
        return cache.get(cache_key)


def _prefetch_loudness_async(file_path, target_i='-16', target_tp='-2.0', target_lra='11'):
    """バックグラウンドスレッドで実測してキャッシュへ書き込む（再生は一切ブロックしない）。
    次に再生される曲の"先読み"や、未実測だった曲の"次回のための実測"に使う。"""
    if not file_path:
        return
    def _worker():
        try:
            measure_track_loudness(file_path, target_i, target_tp, target_lra)
        except Exception:
            pass
    threading.Thread(target=_worker, daemon=True, name='loudness-prefetch').start()


def build_loudnorm_filter(file_path=None, target_i='-16', target_tp='-2.0', target_lra='11'):
    """
    音量一定化フィルター文字列を構築する。
    file_path が指定され、かつ実測に成功した場合は2パス(linear=true)の
    正確なラウドネス正規化を行う（曲ごとの音量差を実際に揃える）。
    file_path が無い(ラジオ/AirPlay等のライブストリーム)、または実測失敗時は
    従来通りのリアルタイム1パス(dynamic)方式にフォールバックする。
    ★ 注意: 実測がキャッシュに無い場合ここでffmpegの解析パスを同期実行するため、
    再生開始をブロックしたくない箇所（通常/ランダム再生）では使わないこと。
    そちらは _peek_cached_loudness + _prefetch_loudness_async を使う。
    末尾にカンマを含む形式で返す（空文字なら未使用）。
    """
    if file_path:
        measured = measure_track_loudness(file_path, target_i, target_tp, target_lra)
        if measured:
            return _format_linear_loudnorm(measured, target_i, target_tp, target_lra)
    # フォールバック：ライブストリーム、または実測失敗時
    return f'loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra},'


# ★★★ ゲインプリセット設定 ★★★
GAIN_PRESETS = {
    'classical': 0.0,      # クラシック用：0dB（歪みを防ぐ）
    'general': -1.5,       # 汎用：-1.5dB（バランス型）
    'jazz_pop': -3.5,      # ジャズ・ポップス用：-3.5dB（大きい音に対応）
    'loud': -5.0           # ラウド素材用：-5dB（大音量録音・ライブ等）
}


# ★★★ 曲情報表示機能 ★★★

def display_track_info_thread():
    """曲情報を画面上部に表示するスレッド（日本語幅対応）"""
    global info_display_active, current_track_info, musikverein_room_effects
    
    try:
        with terminal_io_lock:
            sys.stdout.write("\033[?25l")
            sys.stdout.flush()
        
        while info_display_active:
            # ★★★ SI入力中は画面描画を完全停止（Eventで同期） ★★★
            if not _si_display_event.wait(timeout=0.1):
                # EventがclearされているときはSI入力中 → 待機
                continue
            with info_display_lock:
                info = current_track_info.copy()
            
            if info['title']:
                try:
                    with terminal_io_lock:
                        sys.stdout.write("\033[s")
                        sys.stdout.write("\033[H")

                        bar = "=" * 78
                        # ★★★ モード表示: Musikverein / 奏在 / 両方 の3条件 ★★★
                        if musikverein_room_effects and air_particle_layer:
                            label = " Musikverein + Kanzai Mode "   # 両方ON
                            color = "\033[1;43;30m"   # 黄色地・黒文字
                        elif musikverein_room_effects:
                            label = " Musikverein Mode "                          # Musikvereinのみ
                            color = "\033[1;42;30m"   # 緑地・黒文字
                        elif air_particle_layer:
                            label = " Kanzai Mode "             # Air Particle Layerのみ
                            color = "\033[1;45;97m"   # マゼンタ地・白文字
                        else:
                            label = None

                        if label:
                            label_w = get_display_width(label)
                            remain = max(0, 78 - label_w)
                            lpad = remain // 2
                            rpad = remain - lpad
                            header_bar = pad_string_by_width("=" * lpad + label + "=" * rpad, 78)
                            sys.stdout.write(f"{color}{header_bar}\033[0m\n")
                        else:
                            sys.stdout.write(f"\033[1;44;97m{bar}\033[0m\n")

                        title_display = truncate_string_by_width(info['title'], 74)
                        title_line = pad_string_by_width(f"♪ {title_display}", 78)
                        sys.stdout.write(f"\033[1;44;97m{title_line}\033[0m\n")

                        artist_info = []
                        if info['performer']:
                            artist_info.append(f"Performer: {info['performer']}")
                        if info['composer']:
                            artist_info.append(f"Composer: {info['composer']}")
                        if info['conductor']:
                            artist_info.append(f"指揮: {info['conductor']}")

                        if artist_info:
                            artist_text = " | ".join(artist_info)
                            artist_display = truncate_string_by_width(artist_text, 74)
                            artist_line = pad_string_by_width(f"  {artist_display}", 78)
                            sys.stdout.write(f"\033[44;97m{artist_line}\033[0m\n")

                        album_info = []
                        if info['album']:
                            album_info.append(f"💿 {info['album']}")
                        if info['tempo']:
                            album_info.append(f"{info['tempo']} BPM")
                        if info['genre']:
                            album_info.append(f"[{info['genre']}]")

                        if album_info:
                            album_text = " | ".join(album_info)
                            album_display = truncate_string_by_width(album_text, 74)
                            album_line = pad_string_by_width(f"  {album_display}", 78)
                            sys.stdout.write(f"\033[44;97m{album_line}\033[0m\n")

                        status_info = []
                        if info['total_tracks'] > 0:
                            status_info.append(f"Track {info['track_num']}/{info['total_tracks']}")
                        if info['mode']:
                            status_info.append(f"Mode: {info['mode']}")

                        if status_info:
                            status_text = " | ".join(status_info)
                            status_display = truncate_string_by_width(status_text, 74)
                            status_line = pad_string_by_width(f"  {status_display}", 78)
                            sys.stdout.write(f"\033[44;97m{status_line}\033[0m\n")

                        # ★★★ Sonia Intelligence ステータス行 ★★★
                        if SI_AVAILABLE:
                            _si_line = _si_status_line()
                            if _si_line:
                                _si_disp = truncate_string_by_width(_si_line, 74)
                                _si_padded = pad_string_by_width(f"  {_si_disp}", 78)
                                sys.stdout.write(f"\033[44;97m{_si_padded}\033[0m\n")

                        # ★★★ フィルタープリセット表示行（常時更新） ★★★
                        _fp_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
                        if SI_AVAILABLE and _si_instance and _si_instance._last_was_default:
                            _fp_text = f"  🎛️  Filter: {_fp_label}  ✦auto-genre"
                        else:
                            _fp_text = f"  🎛️  Filter: {_fp_label}"
                        _fp_disp = truncate_string_by_width(_fp_text, 76)
                        _fp_padded = pad_string_by_width(_fp_disp, 78)
                        sys.stdout.write(f"\033[44;97m{_fp_padded}\033[0m\n")

                        sys.stdout.write(f"\033[44;97m{bar}\033[0m\n")
                        sys.stdout.write("\033[u")
                        sys.stdout.flush()
                except:
                    pass
            time.sleep(0.5)
    except:
        pass
    finally:
        with terminal_io_lock:
            sys.stdout.write("\033[?25h")
            sys.stdout.flush()

def update_track_info(track_path, mode='', track_num=0, total_tracks=0):
    """曲情報を更新（エンコーディング対応強化版）"""
    global current_track_info
    
    try:
        audio = File(track_path)
        
        with info_display_lock:
            current_track_info['file_path'] = track_path
            current_track_info['mode'] = mode
            current_track_info['track_num'] = track_num
            current_track_info['total_tracks'] = total_tracks
            
            # タイトル
            title = get_tag_safe(audio, 'TIT2', 'title', 'TITLE', '\xa9nam', '©nam', 'Title')
            if not title:
                title = os.path.basename(track_path)
            current_track_info['title'] = title
            
            # アーティスト
            current_track_info['artist'] = get_tag_safe(audio, 'TPE1', 'artist', 'ARTIST', '\xa9ART', '©ART')
            
            # アルバム
            current_track_info['album'] = get_tag_safe(audio, 'TALB', 'album', 'ALBUM', '\xa9alb', '©alb')
            
            # 作曲家
            current_track_info['composer'] = get_tag_safe(audio, 'TCOM', 'composer', 'COMPOSER', '\xa9wrt', '©wrt')
            
            # 指揮者
            current_track_info['conductor'] = get_tag_safe(audio, 'TPE3', 'conductor', 'CONDUCTOR')
            
            # 演奏者
            current_track_info['performer'] = get_tag_safe(audio, 'TPE2', 'performer', 'PERFORMER', 'albumartist', 'ALBUMARTIST')
            
            # ジャンル
            current_track_info['genre'] = get_tag_safe(audio, 'TCON', 'genre', 'GENRE', '\xa9gen', '©gen')
            
            # テンポ
            current_track_info['tempo'] = get_tag_safe(audio, 'TBPM', 'bpm', 'BPM', 'tmpo')
            
            # 長さ
            if audio and hasattr(audio.info, 'length'):
                duration_sec = int(audio.info.length)
                minutes = duration_sec // 60
                seconds = duration_sec % 60
                current_track_info['duration'] = f"{minutes}:{seconds:02d}"
            else:
                current_track_info['duration'] = ''
                
    except Exception as e:
        safe_print(f"⚠️ Track info error: {e}")
        current_track_info['title'] = os.path.basename(track_path)

def clear_track_info():
    """曲情報をクリア"""
    global current_track_info
    
    with info_display_lock:
        current_track_info = {
            'title': '',
            'artist': '',
            'album': '',
            'composer': '',
            'conductor': '',
            'performer': '',
            'genre': '',
            'tempo': '',
            'mode': '',
            'track_num': 0,
            'total_tracks': 0,
            'file_path': '',
            'duration': '',
            'elapsed': 0
        }

def start_info_display():
    """曲情報表示スレッドを開始"""
    global info_display_active, info_display_thread
    
    if not info_display_active:
        info_display_active = True
        info_display_thread = threading.Thread(target=display_track_info_thread, daemon=True)
        info_display_thread.start()

def stop_info_display():
    """曲情報表示スレッドを停止"""
    global info_display_active, info_display_thread
    
    if info_display_active:
        info_display_active = False
        if info_display_thread:
            time.sleep(0.6)  # スレッドの終了を待つ
        clear_track_info()
        # 画面をクリア
        with terminal_io_lock:
            sys.stdout.write("\033[H\033[J")
            sys.stdout.flush()
# ★★★ 曲情報表示機能ここまで ★★★


# 音声認識用のグローバル変数
voice_input_result = None
voice_input_waiting = False
voice_recognition_active = False
input_received = False
USB_MIC_DEVICE_ID = None

# ジャケット選択用グローバル変数
web_selection_result = None
web_server_running = False
web_server_instance = None  # ★★★ 追加 ★★★

# 音響プリセット設定
AUDIO_PRESETS = {
    'none': None,
    'vocal': [
        'equalizer', '40', '1q', '+2.5',
        'equalizer', '60', '1q', '+3.8',
        'equalizer', '80', '1q', '+3.5',
        'equalizer', '120', '1q', '+2.0',
        'equalizer', '250', '1q', '+0',
        'equalizer', '400', '1q', '-1.2',
        'equalizer', '600', '1q', '-1.8',
        'equalizer', '1000', '1q', '+3',
        'equalizer', '2200', '2q', '+2.5',
        'equalizer', '3000', '1q', '+2.5',
        'equalizer', '5000', '2q', '+1.5',
        'equalizer', '8000', '2q', '+0.5',
        'equalizer', '10000', '1q', '+1',
        'equalizer', '12000', '1q', '+0.5',
        'bass', '6.5', '45',
        'treble', '0.5'
    ],
    'soloist': [
        'equalizer', '40', '1q', '+2.5',
        'equalizer', '60', '1q', '+3.8',
        'equalizer', '80', '1q', '+3.5',
        'equalizer', '120', '1q', '+2.0',
        'equalizer', '250', '1q', '+0',
        'equalizer', '400', '1q', '-1.2',
        'equalizer', '500', '1q', '+3.5',
        'equalizer', '600', '1q', '-1.8',
        'equalizer', '1000', '1q', '+2',
        'equalizer', '2000', '2q', '+5.5',
        'equalizer', '2200', '2q', '+2',
        'equalizer', '3000', '1q', '+1.2',
        'equalizer', '5000', '2q', '+1.5',
        'equalizer', '8000', '2q', '+0.5',
        'equalizer', '10000', '1q', '+1',
        'equalizer', '12000', '1q', '+0.5',
        'bass', '6.5', '45',
        'treble', '0.5',
        'compand', '0.3,1', '6:-70,-60,-20', '-5'
    ],
    'hall': [
        'equalizer', '40', '1q', '+2.5',
        'equalizer', '60', '1q', '+3.8',
        'equalizer', '80', '1q', '+3.5',
        'equalizer', '120', '1q', '+2.0',
        'equalizer', '250', '1q', '+0',
        'equalizer', '400', '1q', '-1.2',
        'equalizer', '600', '1q', '-1.8',
        'equalizer', '1000', '1q', '+2',
        'equalizer', '2200', '2q', '+2',
        'equalizer', '3000', '1q', '+1.2',
        'equalizer', '5000', '2q', '+1.5',
        'equalizer', '8000', '2q', '+0.5',
        'equalizer', '10000', '1q', '+1',
        'equalizer', '12000', '1q', '+0.5',
        'bass', '6.5', '45',
        'treble', '0.5',
        'reverb', '30', '50', '100', '100', '0', '5'  # 控えめなホールリバーブ
    ],
    'chamber': [
        'equalizer', '40', '1q', '+2.5',
        'equalizer', '60', '1q', '+3.8',
        'equalizer', '80', '1q', '+3.5',
        'equalizer', '120', '1q', '+2.0',
        'equalizer', '200', '1q', '-2',
        'equalizer', '250', '1q', '+0',
        'equalizer', '400', '1q', '-1.2',
        'equalizer', '600', '1q', '-1.8',
        'equalizer', '1000', '1q', '+2',
        'equalizer', '2200', '2q', '+2',
        'equalizer', '3000', '1q', '+1.2',
        'equalizer', '5000', '2q', '+1.5',
        'equalizer', '8000', '2q', '+0.5',
        'equalizer', '10000', '1q', '+1',
        'equalizer', '12000', '1q', '+0.5',
        'bass', '6.5', '45',
        'treble', '0.5',
        'reverb', '20', '50', '100', '100', '0', '5'
    ],
    'stage': [
    'equalizer', '40', '1q', '+2.5',
    'equalizer', '60', '1q', '+3.8',
    'equalizer', '80', '1q', '+3.5',
    'equalizer', '100', '1q', '+3.5',     # 超低域をさらに強調
    'equalizer', '120', '1q', '+2.0',
    'equalizer', '250', '1q', '+0',
    'equalizer', '400', '1q', '-1.2',
    'equalizer', '600', '1q', '-1.8',
    'equalizer', '1000', '1q', '+2',
    'equalizer', '2200', '2q', '+2',
    'equalizer', '3000', '1q', '+1.2',
    'equalizer', '5000', '2q', '+1.5',
    'equalizer', '8000', '2q', '+0.5',
    'equalizer', '10000', '1q', '+1',
    'equalizer', '12000', '1q', '+0.5',
    'bass', '7.5', '45',     # ベースを強化
    'treble', '0.5',
    'reverb', '15', '20', '40', '40', '2', '0'  # エコーを大幅に削減
],
    'strings': [
        'equalizer', '40', '1q', '+2.5',
        'equalizer', '60', '1q', '+3.8',
        'equalizer', '80', '1q', '+3.5',
        'equalizer', '120', '1q', '+2.0',
        'equalizer', '250', '1q', '+0',
        'equalizer', '400', '1q', '-1.2',
        'equalizer', '600', '1q', '-1.8',
        'equalizer', '1000', '1q', '+2',
        'equalizer', '2200', '2q', '+2',
        'equalizer', '3000', '2q', '+5',
        'equalizer', '5000', '2q', '+1.5',
        'equalizer', '8000', '1q', '+4',
        'equalizer', '10000', '1q', '+1.5',
        'equalizer', '12000', '1q', '+1',
        'bass', '6.5', '45',
        'treble', '1.5',
        'reverb', '15'
    ]
}

# ムードグループ
MOOD_GROUPS = {
    'positive': ['happy', 'energetic'],
    'negative': ['melancholy', 'intense'],
    'neutral': ['calm', 'ambient', 'moderate']
}

# ===== ユーティリティ関数 =====

def detect_usb_microphone():
    """USBマイクを自動検出する（改良版）"""
    global USB_MIC_DEVICE_ID
    if not VOICE_RECOGNITION_AVAILABLE:
        return None
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        print("🎤 Available recording devices:")
        candidates = []
        for i, device in enumerate(devices):
            if device.get('max_input_channels', 0) > 0:
                name = device.get('name', '')
                hostapi = device.get('hostapi', '')
                print(f"   {i}: {name} (input: {device['max_input_channels']}ch, default_samplerate: {device.get('default_samplerate')})")
                # 優先候補: 名前に usb や audio 等が含まれるもの、あるいは hostapi に "ALSA"/"Windows WASAPI" 等
                lname = name.lower()
                if any(k in lname for k in ['usb', 'audio', 'microphone', 'mic', 'alsa', 'wasapi', 'asio']):
                    candidates.append(i)
        # 優先候補があれば先頭を採用、無ければ sd.default.device の input を使う
        chosen = None
        if candidates:
            chosen = candidates[0]
            print(f"   ✅ Selected: {devices[chosen]['name']}")
        else:
            # sd.default.device は (input_idx, output_idx) のタプルを返す場合がある
            try:
                default_dev = sd.default.device
                if isinstance(default_dev, (list, tuple)):
                    chosen = int(default_dev[0]) if default_dev[0] is not None else None
                else:
                    chosen = int(default_dev)
            except Exception:
                chosen = None
            if chosen is not None:
                print(f"   ℹ Using default input device: {devices[chosen]['name']}")
            else:
                print("⚠️ Microphone auto-selection failed. Use --mic-device to specify manually.")
                return None

        USB_MIC_DEVICE_ID = chosen
        print(f"🎤 Microphone device ID: {USB_MIC_DEVICE_ID}")
        return USB_MIC_DEVICE_ID
    except Exception as e:
        print(f"⚠️ Microphone detection error: {e}")
        return None


def safe_load_database():
    """データベースを安全に読み込む"""
    if not os.path.exists(DATABASE_FILE):
        print("⚠ Database file not found")
        print(f"Run 'python3 music_mood_analyzer.py' first to create the database")
        return None
    try:
        with open(DATABASE_FILE, 'r', encoding='utf-8') as f:
            db = json.load(f)
        if not isinstance(db, list):
            print("⚠ Invalid database format")
            return None
        valid_tracks = []
        for track in db:
            if isinstance(track, dict) and 'features' in track and 'path' in track:
                valid_tracks.append(track)
        print(f"✅ Database loaded: {len(valid_tracks)} tracks")
        return valid_tracks
    except Exception as e:
        print(f"⚠ Database load error: {e}")
        return None


def get_metadata(filepath):
    """メタデータを取得"""
    try:
        audio = File(filepath, easy=True)
        if audio is None:
            return {'title': os.path.basename(filepath), 'artist': 'Unknown'}
        return {
            'title': audio.get('title', ['Unknown'])[0],
            'artist': audio.get('artist', ['Unknown'])[0]
        }
    except:
        return {'title': os.path.basename(filepath), 'artist': 'Unknown'}


def _load_db_path_index():
    """
    Load music_mood_db.json once and return a dict of normalized path -> record.
    It is used to merge DB-derived genre / album / audio_profile / filter_preset /
    si_preset into track info built by folder scans, after the fact.
    If the file is missing or broken, an empty dict is returned (callers then behave
    as before, without the DB, so folder playback itself never fails).
    """
    index = {}
    try:
        if not os.path.exists(DATABASE_FILE):
            return index
        with open(DATABASE_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
        if not isinstance(db, list):
            return index
        for rec in db:
            if isinstance(rec, dict) and rec.get("path"):
                index[os.path.normpath(rec["path"])] = rec
    except Exception:
        pass
    return index


def get_folder_tracks(folder_path):
    """
    Get the list of music files in a folder.
    Fix: this used to build "bare" track dicts holding only ID3 tags (title/artist),
    so the audio_profile / filter_preset (sound-field choice) saved to
    music_mood_db.json with the [s] key was never consulted at the entry point of
    album (folder) playback, and every time the same album was opened again it fell
    back to the pre-save state (automatic genre detection or the default).
    Here the DB record is looked up by path and, if it exists, genre / album /
    audio_profile / filter_preset / si_preset are merged in, so a saved sound-field
    choice is restored correctly in folder playback as well.
    """
    try:
        if not os.path.exists(folder_path) or not os.path.isdir(folder_path):
            return []
        db_index = _load_db_path_index()
        tracks = []
        for item in sorted(os.listdir(folder_path)):
            item_path = os.path.join(folder_path, item)
            if os.path.isfile(item_path) and item.lower().endswith(SUPPORTED_EXTENSIONS):
                metadata = get_metadata(item_path)
                track_info = {
                    'path': item_path,
                    'title': metadata['title'],
                    'artist': metadata['artist'],
                    'filename': item
                }
                # Merge the sound-field related fields if a DB record exists
                db_rec = db_index.get(os.path.normpath(item_path))
                if db_rec:
                    for key in ('genre', 'album', 'audio_profile',
                                'filter_preset', 'si_preset'):
                        if key in db_rec and db_rec[key] not in (None, ''):
                            track_info[key] = db_rec[key]
                tracks.append(track_info)
        return tracks
    except Exception as e:
        print(f"Error getting folder tracks: {e}")
        return []


def ask_start_track(folder_tracks, auto_play_seconds=7):
    """
    フォルダー内の曲一覧を番号付きで表示し、
    ユーザーが選んだ開始曲番号（1始まり）以降のトラックリストを返す。
    Enterのみ（未入力）または '1' → 先頭から再生。
    auto_play_seconds 秒以内に入力がなければ自動的に先頭から再生開始。
    """
    if not folder_tracks:
        return folder_tracks
    print("\n📋 Track list:")
    print("─" * 60)
    for i, t in enumerate(folder_tracks, 1):
        title    = t.get('title', '') or t.get('filename', '')
        artist   = t.get('artist', '')
        title_disp  = truncate_string_by_width(title,  38)
        artist_disp = truncate_string_by_width(artist, 18)
        if artist_disp:
            print(f"  {i:3d}. {title_disp}  [{artist_disp}]")
        else:
            print(f"  {i:3d}. {title_disp}")
    print("─" * 60)
    total = len(folder_tracks)

    # ★ 1文字ずつ読み取るため、ターミナルをcbreakモード（raw風・非canonical）に設定する。
    #   これまで stty sane（canonicalモードに戻す）を呼んだ後に sys.stdin.read(1) で
    #   1文字ずつ読もうとしていたため、Enterを押すまで入力がバッファリングされてしまい、
    #   番号入力が正しく機能しない不具合があった。
    _old_term_settings = None
    try:
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception:
        pass
    try:
        _old_term_settings = termios.tcgetattr(sys.stdin)
        tty.setcbreak(sys.stdin.fileno())
    except Exception:
        _old_term_settings = None

    deadline = time.time() + auto_play_seconds
    typed = ''

    sys.stdout.write(f"▶ Enter start track (1–{total}) — auto-play in {auto_play_seconds}s: ")
    sys.stdout.flush()

    try:
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                print(f"\n⏱️  {auto_play_seconds}s elapsed → auto-playing from the start")
                return folder_tracks

            if select.select([sys.stdin], [], [], 0.1)[0]:
                ch = sys.stdin.read(1)
                if ch in ('\n', '\r'):
                    raw = typed.strip()
                    print()
                    if raw == '' or raw == '0':
                        return folder_tracks
                    if raw.isdigit():
                        n = int(raw)
                        if 1 <= n <= total:
                            if n == 1:
                                return folder_tracks
                            print(f"✅ Starting from track {n}: '{folder_tracks[n-1].get('title', folder_tracks[n-1].get('filename',''))}'")
                            return folder_tracks[n - 1:]
                        else:
                            print(f"⚠️  Enter a number between 1 and {total}")
                            typed = ''
                            deadline = time.time() + auto_play_seconds
                            sys.stdout.write(f"▶ Enter start track (1–{total}) — auto-play in {auto_play_seconds}s: ")
                            sys.stdout.flush()
                    else:
                        print("⚠️  Please enter a number (Enter for track 1)")
                        typed = ''
                        deadline = time.time() + auto_play_seconds
                        sys.stdout.write(f"▶ Enter start track (1–{total}) — auto-play in {auto_play_seconds}s: ")
                        sys.stdout.flush()
                elif ch in ('\x7f', '\x08'):
                    if typed:
                        typed = typed[:-1]
                        sys.stdout.write('\b \b')
                        sys.stdout.flush()
                elif ch.isprintable():
                    typed += ch
                    sys.stdout.write(ch)
                    sys.stdout.flush()
            else:
                # 入力途中でなければ残り秒数を上書き表示
                if not typed:
                    secs_left = max(0, int(remaining) + 1)
                    sys.stdout.write(f"\r▶ Enter start track (1–{total}) — auto-play in {secs_left}s: ")
                    sys.stdout.flush()
    finally:
        # ★ 必ず元のターミナル設定（canonicalモード）に戻す
        if _old_term_settings is not None:
            try:
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, _old_term_settings)
            except Exception:
                pass
        try:
            import subprocess as _sp
            _sp.run(['stty', 'sane'], check=False, timeout=1)
        except Exception:
            pass


def find_cover_image_safe(track_path):
    """ジャケット画像を安全に検索
    ①フォルダー内の画像ファイル → ②タグ埋め込みカバーアート の順で探す"""
    try:
        # ── ① フォルダー内の独立した画像ファイルを探す（従来動作）──
        folder = os.path.dirname(track_path)
        if os.path.exists(folder) and os.path.isdir(folder):
            largest_image = None
            largest_size = 0
            for item in os.listdir(folder):
                item_path = os.path.join(folder, item)
                if not os.path.isfile(item_path):
                    continue
                if not item.lower().endswith(IMAGE_EXTENSIONS):
                    continue
                try:
                    size = os.path.getsize(item_path)
                    if size > largest_size:
                        largest_size = size
                        largest_image = item_path
                except OSError:
                    continue
            if largest_image:
                return largest_image

        # ── ② タグ埋め込みカバーアートを抽出 ──
        return _extract_embedded_cover(track_path)

    except Exception as e:
        print(f"Error searching for cover art: {e}")
        return None


def _extract_embedded_cover(track_path):
    """オーディオタグに埋め込まれたカバーアートを /tmp に書き出して返す。
    対応: MP3 (APIC), M4A/AAC (covr), FLAC (PICTURE), OGG (metadata_block_picture)"""
    try:
        from mutagen import File as MutagenFile
        from mutagen.id3 import ID3NoHeaderError

        audio = MutagenFile(track_path)
        if audio is None:
            return None

        image_data = None
        mime_type  = 'image/jpeg'

        tags = audio.tags
        if tags is None:
            return None

        # ── MP3: ID3 APIC フレーム ──
        # iTunes は通常 APIC:Cover Art (Front) または APIC: に保存する
        for key in list(tags.keys()):
            if key.startswith('APIC'):
                apic = tags[key]
                if hasattr(apic, 'data') and apic.data:
                    image_data = apic.data
                    mime_type  = getattr(apic, 'mime', 'image/jpeg')
                    break

        # ── M4A / AAC: covr アトム ──
        if image_data is None and 'covr' in tags:
            covr = tags['covr']
            if covr and len(covr) > 0:
                image_data = bytes(covr[0])
                # MP4Cover.FORMAT_JPEG=13, FORMAT_PNG=14
                try:
                    from mutagen.mp4 import MP4Cover
                    if covr[0].imageformat == MP4Cover.FORMAT_PNG:
                        mime_type = 'image/png'
                except Exception:
                    pass

        # ── FLAC: mutagen.flac.Picture ──
        if image_data is None and hasattr(audio, 'pictures'):
            pics = audio.pictures
            if pics:
                # type=3 が Front Cover（ITunes準拠）、なければ先頭
                front = next((p for p in pics if p.type == 3), pics[0])
                image_data = front.data
                mime_type  = getattr(front, 'mime', 'image/jpeg')

        # ── OGG Vorbis: METADATA_BLOCK_PICTURE ──
        if image_data is None:
            mbp_list = tags.get('metadata_block_picture', [])
            if mbp_list:
                import base64
                from mutagen.flac import Picture
                try:
                    pic = Picture(base64.b64decode(mbp_list[0]))
                    image_data = pic.data
                    mime_type  = getattr(pic, 'mime', 'image/jpeg')
                except Exception:
                    pass

        if not image_data:
            return None

        # 拡張子を決定
        ext = '.jpg' if 'jpeg' in mime_type or 'jpg' in mime_type else \
              '.png' if 'png'  in mime_type else '.jpg'

        # ファイル名はパスのハッシュで一意にする（毎回上書きしない）
        import hashlib
        h = hashlib.md5(track_path.encode()).hexdigest()[:12]
        out_dir = '/tmp/qji_embedded_covers'
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f'cover_{h}{ext}')

        # 既にキャッシュ済みならそのまま返す
        if os.path.exists(out_path):
            return out_path

        with open(out_path, 'wb') as f:
            f.write(image_data)
        return out_path

    except Exception as e:
        # デバッグ時は下行のコメントを外してください
        # print(f"埋め込みカバーアート抽出エラー: {e}")
        return None


def show_cover_image(image_path):
    """ジャケット画像を表示"""
    global current_image_path
    if image_path is None:
        return None
    current_image_path = image_path
    try:
        subprocess.run(['which', 'feh'], check=True, capture_output=True)
    except subprocess.CalledProcessError:
        print("⚠️ 'feh' command not found — skipping cover art display.")
        return None
    cmd = [
        "feh",
        "--fullscreen",
        "--auto-zoom",
        "--hide-pointer",
        "--borderless",
        "--no-menus",
        "--reload", "1",
        image_path
    ]
    try:
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"⚠️ Cover art display error: {e}")
        return None


def create_cover_with_info(image_path, track_info):
    """ジャケット画像に曲情報を重ねた画像を作成"""
    global air_particle_layer, musikverein_room_effects, current_filter_preset, current_gain_preset
    global current_dsp_venue  # ★ For the cover-art badge
    try:
        # ImageMagickの確認
        subprocess.run(['which', 'convert'], check=True, capture_output=True)
    except subprocess.CalledProcessError:
        # ImageMagickがない場合は元の画像をそのまま返す
        return image_path
    
    try:
        # 一時ファイルを作成
        temp_dir = "/tmp/musicaplayer_covers"
        os.makedirs(temp_dir, exist_ok=True)
        final_output_path = os.path.join(temp_dir, "current_cover_with_info.jpg")
        # ★ Composite into a work file, then swap it in instantly with os.replace once finished.
        #   Prevents feh (--reload) from reading a half-composited image and garbling the screen.
        output_path = os.path.join(temp_dir, "current_cover_with_info_work.jpg")
        
        # ★★★ 画像を一定サイズにリサイズ ★★★
        # 標準サイズを設定（例：1200x1200）
        standard_size = 1200
        
        # まず画像を標準サイズにリサイズ
        resized_path = os.path.join(temp_dir, "resized_cover.jpg")
        resize_cmd = [
            'convert', image_path,
            '-resize', f'{standard_size}x{standard_size}',
            '-background', 'black',
            '-gravity', 'center',
            '-extent', f'{standard_size}x{standard_size}',
            resized_path
        ]
        subprocess.run(resize_cmd, capture_output=True, check=True, timeout=5)
        
        # リサイズした画像のサイズを使用
        width = standard_size
        height = standard_size
        
        # テキストエリアの高さを固定
        text_area_height = 200  # 固定値
        
        # フォントサイズを固定
        title_size = 22
        info_size = 16
        small_size = 14
        
        # 曲情報を整形
        title = track_info.get('title', 'Unknown Title')[:60]
        composer = track_info.get('composer', '')
        performer = track_info.get('performer', '')
        conductor = track_info.get('conductor', '')
        album = track_info.get('album', '')[:50]
        tempo = track_info.get('tempo', '')
        genre = track_info.get('genre', '')
        
        # アーティスト情報を組み立て
        artist_line = ""
        if performer:
            artist_line = f"🎻 {performer[:40]}"
        if composer:
            if artist_line:
                artist_line += f" | 🎼 {composer[:30]}"
            else:
                artist_line = f"🎼 {composer[:40]}"
        if conductor:
            if artist_line:
                artist_line += f" | 🎭 {conductor[:25]}"
            else:
                artist_line = f"🎭 {conductor[:40]}"
        
        # アルバム/テンポ/ジャンル情報
        album_line = ""
        if album:
            album_line = f"💿 {album}"
        if tempo:
            if album_line:
                album_line += f" | 🎵 {tempo} BPM"
            else:
                album_line = f"🎵 {tempo} BPM"
        if genre:
            if album_line:
                album_line += f" | 🎸 {genre[:20]}"
            else:
                album_line = f"🎸 {genre}"
        
        # ★★★ リサイズした画像に黒い帯を追加 ★★★
        convert_cmd = [
            'convert', resized_path,
            '-gravity', 'South',
            '-background', 'black',
            '-splice', f'0x{text_area_height}',
        ]
        
        # ★★★ 日本語対応フォントを検出 ★★★
        # 日本語対応フォントの候補
        font_candidates = [
            'Noto-Sans-CJK-JP-Bold',
            'Noto-Sans-CJK-JP',
            'VL-Gothic',
            'TakaoPGothic',
            'IPAGothic',
            'DejaVu-Sans'  # フォールバック
        ]
        
        # 利用可能なフォントを検出
        jp_font = 'DejaVu-Sans'
        try:
            result = subprocess.run(['convert', '-list', 'font'], 
                                   capture_output=True, text=True, timeout=2)
            available_fonts = result.stdout
            for font in font_candidates:
                if font in available_fonts:
                    jp_font = font
                    break
        except:
            pass
        
        # 黒い背景の上に白文字を配置
        # タイトル（一番下から配置）
        y_offset = text_area_height - title_size - 10
        convert_cmd.extend([
            '-fill', 'white',
            '-pointsize', str(title_size),
            '-font', jp_font,
            '-annotate', f'+0+{y_offset}', f"♪ {title}",
        ])
        
        # アーティスト情報
        if artist_line:
            y_offset -= info_size + 8
            convert_cmd.extend([
                '-fill', 'white',
                '-pointsize', str(info_size),
                '-font', jp_font,
                '-annotate', f'+0+{y_offset}', artist_line,
            ])
        
        # アルバム情報
        if album_line:
            y_offset -= small_size + 8
            convert_cmd.extend([
                '-fill', 'white',
                '-pointsize', str(small_size),
                '-font', jp_font,
                '-annotate', f'+0+{y_offset}', album_line,
            ])
        
        convert_cmd.append(output_path)
        
        # 画像を生成
        subprocess.run(convert_cmd, capture_output=True, check=True, timeout=5)
        
        # ★★★ モードバッジをジャケット右上に合成（3条件） ★★★
        badge_label = None
        if musikverein_room_effects and air_particle_layer:
            badge_label = 'Musikverein\u300c\u594f\u5728\u300d\u30e2\u30fc\u30c9'
            badge_bg    = 'rgba(10,10,10,0.82)'
            badge_fg    = '#ffffff'
        elif musikverein_room_effects:
            badge_label = 'Musikverein\u30e2\u30fc\u30c9'
            badge_bg    = 'rgba(10,10,10,0.82)'
            badge_fg    = '#ffffff'
        elif air_particle_layer:
            badge_label = '\u300c\u594f\u5728\u300d\u30e2\u30fc\u30c9'
            badge_bg    = 'rgba(10,10,10,0.82)'
            badge_fg    = '#ffffff'
        
        if badge_label:
            badge_path = os.path.join(temp_dir, "mode_badge.png")
            badge_font = jp_font
            try:
                badge_cmd = [
                    'convert',
                    '-size', '320x48',
                    'xc:none',
                    '-fill', badge_bg,
                    '-draw', 'roundrectangle 0,0 319,47 12,12',
                    '-font', badge_font,
                    '-pointsize', '19',
                    '-fill', badge_fg,
                    '-gravity', 'Center',
                    '-annotate', '+0+0', badge_label,
                    badge_path
                ]
                subprocess.run(badge_cmd, capture_output=True, check=True, timeout=5)
                if os.path.exists(badge_path):
                    composite_cmd = [
                        'convert', output_path,
                        badge_path,
                        '-gravity', 'NorthEast',
                        '-geometry', '+12+12',
                        '-composite',
                        output_path
                    ]
                    subprocess.run(composite_cmd, capture_output=True, check=True, timeout=5)
            except Exception:
                pass  # バッジ生成失敗は無視して通常画像を使用
        
        # ★★★ Soundfield preset badge (top-left): mirrors the preset badge
        #     already shown in the Android/browser Now Playing mirror, on the
        #     PC's own cover-art display too ★★★
        try:
            _gain_labels_for_badge = {
                'classical': 'Classical',
                'general':   'General',
                'jazz_pop':  'Pop',
                'loud':      'Loud',
            }
            _filter_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
            _gain_label = _gain_labels_for_badge.get(current_gain_preset, current_gain_preset)
            preset_badge_label = f"🎼 {_filter_label}  |  🎚 {_gain_label}"

            preset_badge_path = os.path.join(temp_dir, "preset_badge.png")
            preset_badge_cmd = [
                'convert',
                '-size', '440x48',
                'xc:none',
                '-fill', 'rgba(10,10,10,0.82)',
                '-draw', 'roundrectangle 0,0 439,47 12,12',
                '-font', jp_font,
                '-pointsize', '17',
                '-fill', '#ffffff',
                '-gravity', 'Center',
                '-annotate', '+0+0', preset_badge_label,
                preset_badge_path
            ]
            subprocess.run(preset_badge_cmd, capture_output=True, check=True, timeout=5)
            if os.path.exists(preset_badge_path):
                preset_composite_cmd = [
                    'convert', output_path,
                    preset_badge_path,
                    '-gravity', 'NorthWest',
                    '-geometry', '+12+12',
                    '-composite',
                    output_path
                ]
                subprocess.run(preset_composite_cmd, capture_output=True, check=True, timeout=5)
        except Exception:
            pass  # プリセットバッジ生成失敗は無視して通常画像を使用

        # ★★★ Sound-field badge (top-left, 2nd row): shows the active CamillaDSP venue (V1-V8) ★★★
        try:
            if current_dsp_venue:
                _venue_badge_label = DSP_VENUE_LABELS.get(current_dsp_venue, f"V{current_dsp_venue}")
                _venue_badge_text = f"🎧 {_venue_badge_label}"

                venue_badge_path = os.path.join(temp_dir, "venue_badge.png")
                venue_badge_cmd = [
                    'convert',
                    '-size', '320x48',
                    'xc:none',
                    '-fill', 'rgba(10,10,10,0.82)',
                    '-draw', 'roundrectangle 0,0 319,47 12,12',
                    '-font', jp_font,
                    '-pointsize', '17',
                    '-fill', '#ffffff',
                    '-gravity', 'Center',
                    '-annotate', '+0+0', _venue_badge_text,
                    venue_badge_path
                ]
                subprocess.run(venue_badge_cmd, capture_output=True, check=True, timeout=5)
                if os.path.exists(venue_badge_path):
                    venue_composite_cmd = [
                        'convert', output_path,
                        venue_badge_path,
                        '-gravity', 'NorthWest',
                        '-geometry', '+12+68',  # ★ Placed directly below the preset badge (48px height + 12px top margin)
                        '-composite',
                        output_path
                    ]
                    subprocess.run(venue_composite_cmd, capture_output=True, check=True, timeout=5)
        except Exception:
            pass  # If the sound-field badge fails to render, just use the plain image
        
        if os.path.exists(output_path):
            os.replace(output_path, final_output_path)
            return final_output_path
        return image_path
    
    except Exception as e:
        # エラーが発生した場合は元の画像を返す
        print(f"⚠️ Error generating track-info image: {e}")
        return image_path


def show_cover_image_with_info(image_path, track_info=None):
    """曲情報付きジャケット画像を表示"""
    global current_image_path
    
    if image_path is None:
        return None
    
    # 曲情報がある場合は情報を重ねた画像を作成
    if track_info:
        display_image = create_cover_with_info(image_path, track_info)
    else:
        display_image = image_path
    
    current_image_path = display_image
    
    try:
        subprocess.run(['which', 'feh'], check=True, capture_output=True)
    except subprocess.CalledProcessError:
        print("⚠️ 'feh' command not found — skipping cover art display.")
        return None
    
    cmd = [
        "feh",
        "--fullscreen",
        "--auto-zoom",
        "--hide-pointer",
        "--borderless",
        "--no-menus",
        "--reload", "1",
        display_image
    ]
    
    try:
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"⚠️ Cover art display error: {e}")
        return None


def cleanup_processes():
    """再生用プロセス(ffmpeg/aplay/feh)をクリーンアップする。

    ★★★ 重要 ★★★
    CamillaDSP / wobble はプログラム起動時に一度だけ立ち上げる「常駐」プロセスであり、
    ループバック→DACへの音声転送を担っている。ここで毎回killしてしまうと、
    ラジオ視聴やトラック切り替えのたびにDSPそのものが死んでしまい、
    以後どの音源を再生してもDSP経由の音が一切出なくなる（再起動する箇所が無いため）。
    そのためDSP/wobbleの終了処理は shutdown_dsp() に分離し、
    プログラム終了時にのみ呼び出す。
    """
    global current_processes
    
    # ★★★ 曲情報表示を停止 ★★★
    stop_info_display()
    
    for proc_name, proc in current_processes.items():
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except:
                try:
                    proc.kill()
                except:
                    pass
    current_processes = {'ffmpeg': None, 'aplay': None, 'feh': None}


def shutdown_dsp():
    """CamillaDSP + wobble の常駐プロセスを終了する。
    プログラム終了時（atexit）にのみ呼び出すこと。
    cleanup_processes() からは呼ばない。
    ★ ターミナルの自動クローズと連動するよう、即座にSIGKILLで終了させる
      （SIGTERMでの穏やかな終了待ちは行わず、体感の待ち時間を最小化する）"""
    import builtins as _bi_cleanup
    for _proc_name, _proc in [
        ('watchdog',   getattr(_bi_cleanup, '_watchdog_proc', None)),
        ('wobble',     getattr(_bi_cleanup, '_wobble_proc', None)),
        ('camilladsp', getattr(_bi_cleanup, '_cdsp_proc',   None)),
    ]:
        try:
            if _proc and _proc.poll() is None:
                _proc.kill()  # SIGKILLで即座に終了（terminate+waitより高速）
        except Exception:
            pass
    # 念のためpkillでも確実に終了（-9で即座に、タイムアウトも短縮）
    try:
        import subprocess as _sub_cleanup
        _sub_cleanup.run(['pkill', '-9', '-f', 'camilladsp'], capture_output=True, timeout=1)
        _sub_cleanup.run(['pkill', '-9', '-f', 'wobble_simple'], capture_output=True, timeout=1)
        _sub_cleanup.run(['pkill', '-9', '-f', 'wobble_v3'], capture_output=True, timeout=1)
        _sub_cleanup.run(['pkill', '-9', '-f', 'cdsp_watchdog'], capture_output=True, timeout=1)
    except Exception:
        pass
    setattr(_bi_cleanup, '_cdsp_proc', None)
    setattr(_bi_cleanup, '_wobble_proc', None)
    setattr(_bi_cleanup, '_watchdog_proc', None)


def switch_dsp_venue(dsp_choice):
    """
    ★ Live-switch the DSP venue (V1-V8) during playback with the [1]-[8] keys.

    Unlike reinitialize_dsp_output(), this does not reselect the DAC.
    The currently active DAC output (device/format) is saved first and
    carried over unchanged into the new venue's YAML, so only the sound
    field changes — the output destination stays the same.
    Returns True on success, False on failure.
    """
    global current_dsp_venue
    try:
        with _DSP_SWITCH_LOCK:
            return _switch_dsp_venue_impl(dsp_choice)
    except Exception as _e:
        # ★★★ Last line of defense ★★★
        # If this exception isn't caught here, it would break out of
        # keyboard_listener()'s while loop and kill the whole thread,
        # leaving the keyboard completely unresponsive.
        terminal_print(f"❌ Unexpected error while switching DSP mode: {_e}")
        terminal_print("💡 Playback continues. If DSP is left in an unstable state, restart Qji.")
        return False


def _switch_dsp_venue_impl(dsp_choice):
    """Actual implementation for switch_dsp_venue(). May raise — the caller
    (switch_dsp_venue()) must always wrap this in try/except."""
    global current_dsp_venue
    _usb_prev = _usb_guard_status()  # ★ USB noise-guard state before the switch (carried over to the restarted PIDs)
    _HOME = os.path.expanduser("~")
    _live_yml = f'{_HOME}/camilladsp_test/spatial_final.yml'

    _yml_map = {
        '1': f'{_HOME}/qjidsp_backup_v1/spatial_final.yml',
        '2': f'{_HOME}/qjidsp_backup_v2/spatial_final.yml',
        '3': f'{_HOME}/qjidsp_backup_v3/spatial_final.yml',
        '4': f'{_HOME}/qjidsp_backup_v4/spatial_final.yml',
        '5': f'{_HOME}/qjidsp_backup_v5/spatial_final.yml',
        '6': f'{_HOME}/qjidsp_backup_v6/spatial_final.yml',
        '7': f'{_HOME}/qjidsp_backup_v7/spatial_final.yml',
        '8': f'{_HOME}/qjidsp_backup_v8/spatial_final.yml',
    }
    _wobble_map = {
        '1': f'{_HOME}/camilladsp_test/wobble_v1.py',
        '2': f'{_HOME}/camilladsp_test/wobble_v2.py',
        '3': f'{_HOME}/camilladsp_test/wobble_v3_static.py',
        '4': f'{_HOME}/camilladsp_test/wobble_v4.py',
        '5': f'{_HOME}/camilladsp_test/wobble_v5.py',
        '6': f'{_HOME}/camilladsp_test/wobble_v5_harmonics_hp.py',
        '7': f'{_HOME}/camilladsp_test/wobble_v7.py',
        '8': f'{_HOME}/camilladsp_test/wobble_v8.py',
    }

    if dsp_choice not in _yml_map:
        terminal_print(f"⚠️ Unknown DSP mode requested: {dsp_choice}")
        return False

    # ★ Save the currently active DAC output (device/format lines) before switching
    _current_device_line = None
    _current_format_line = None
    try:
        with open(_live_yml, 'r') as _yf:
            _lines = _yf.readlines()
        _in_playback = False
        for _line in _lines:
            _stripped = _line.strip()
            if _stripped == 'playback:':
                _in_playback = True
            elif _stripped.startswith('capture:') or _stripped.startswith('mixers:') or _stripped.startswith('filters:') or _stripped.startswith('pipeline:'):
                _in_playback = False
            if _in_playback and _stripped.startswith('device:') and _current_device_line is None:
                _current_device_line = _line
            if _in_playback and _stripped.startswith('format:') and _current_format_line is None:
                _current_format_line = _line
    except Exception as _e:
        terminal_print(f"⚠️ Failed to read the current DAC settings: {_e}")

    # ★ Pre-flight check: if the new venue's config / wobble script is missing, abort without stopping anything.
    #   (Shutting down first and then failing would leave CamillaDSP stopped and the audio silent.)
    _missing = [_p for _p in (_yml_map[dsp_choice], _wobble_map[dsp_choice]) if not os.path.exists(_p)]
    if _missing:
        terminal_print(f"❌ Files required for DSP v{dsp_choice} were not found (nothing was switched; playback continues):")
        for _p in _missing:
            terminal_print(f"   - {_p}")
        return False

    # ★ Read and prepare the new venue's YAML BEFORE stopping the DSP
    try:
        with open(_yml_map[dsp_choice], 'r', encoding='utf-8') as _f_src:
            _yml_content = _f_src.read()
        _yml_content = _yml_content.replace('{HOME}', _HOME)

        # ★ Carry the saved DAC device/format settings over into the new venue's YAML
        if _current_device_line or _current_format_line:
            _new_lines2 = []
            _in_playback2 = False
            for _line in _yml_content.splitlines(keepends=True):
                _stripped2 = _line.strip()
                if _stripped2 == 'playback:':
                    _in_playback2 = True
                elif _stripped2.startswith('capture:') or _stripped2.startswith('mixers:') or _stripped2.startswith('filters:') or _stripped2.startswith('pipeline:'):
                    _in_playback2 = False
                if _in_playback2 and _stripped2.startswith('device:') and _current_device_line:
                    _new_lines2.append(_current_device_line)
                    continue
                if _in_playback2 and _stripped2.startswith('format:') and _current_format_line:
                    _new_lines2.append(_current_format_line)
                    continue
                _new_lines2.append(_line)
            _yml_content = ''.join(_new_lines2)

    except Exception as _e:
        terminal_print(f"❌ Failed to rewrite the YAML config: {_e}")
        return False

    terminal_print(f"\n🎛️ Switching to DSP v{dsp_choice}...")
    shutdown_dsp()

    try:
        with open(_live_yml, 'w', encoding='utf-8') as _f_dst:
            _f_dst.write(_yml_content)
    except Exception as _e:
        terminal_print(f"❌ Failed to rewrite the YAML config: {_e}")
        return False

    import builtins as _bi4
    _cdsp_log = open('/tmp/camilladsp.log', 'w')
    _bi4._cdsp_proc = subprocess.Popen(
        ['camilladsp', _live_yml, '--port', '1234'],
        stdout=_cdsp_log, stderr=_cdsp_log
    )
    time.sleep(3.0)

    _wobble_log = open('/tmp/wobble.log', 'w')
    _wobble_path = _wobble_map[dsp_choice]
    _bi4._wobble_proc = subprocess.Popen(
        ['python3', _wobble_path],
        stdout=_wobble_log, stderr=_wobble_log
    )
    _bi4._wobble_script_path = _wobble_path
    time.sleep(1.0)

    _watchdog_log = open('/tmp/cdsp_watchdog.log', 'w')
    _bi4._watchdog_proc = subprocess.Popen(
        ['python3', f'{_HOME}/camilladsp_test/cdsp_watchdog.py'],
        stdout=_watchdog_log, stderr=_watchdog_log
    )

    _reapply_usb_guard(_usb_prev)  # ★ carry the RT priority over to the new CamillaDSP/wobble PIDs
    current_dsp_venue = dsp_choice
    try:
        if _qjifield is not None:
            _qjifield.set_venue(dsp_choice)   # ★ v7/v8: switch the strength of reverberance / wobble / volume-link
    except Exception:
        pass
    terminal_print(f"✅ Switched to DSP v{dsp_choice}")
    return True


def _usb_guard_status():
    """★ Query the *actual* state of the USB output noise guard straight from the system (independent of the external module).
    Returns: {'as': True/False/None, 'rt': True/False/None}
      as = USB autosuspend guard (ON if power/control is "on")
      rt = CamillaDSP real-time priority (ON for SCHED_FIFO/RR)
      None = cannot tell (not a USB DAC output, no process, etc.)"""
    import builtins as _b_ug
    _st = {'as': None, 'rt': None}
    _cnum = getattr(_b_ug, '_qji_usb_cnum', None)
    if _cnum is None:
        return _st
    try:
        _dev = os.path.realpath(f'/sys/class/sound/card{_cnum}/device')
        for _cand in (os.path.dirname(_dev), _dev):  # USB device itself first, then the interface
            _ctl = os.path.join(_cand, 'power', 'control')
            if os.path.exists(_ctl):
                with open(_ctl) as _f:
                    _st['as'] = (_f.read().strip() == 'on')
                break
    except Exception:
        pass
    try:
        _cp = getattr(_b_ug, '_cdsp_proc', None)
        if _cp is not None and _cp.poll() is None:
            _r = subprocess.run(['ps', '-o', 'cls=', '-p', str(_cp.pid)],
                                capture_output=True, text=True, timeout=1)
            _cls = _r.stdout.strip()
            if _cls:
                _st['rt'] = _cls in ('FF', 'RR')
    except Exception:
        pass
    return _st


def _usb_guard_summary():
    """★ Short status text for the key guide etc., e.g. 'AS:ON RT:OFF' / 'n/a (not a USB output)'"""
    if not USB_NOISE_GUARD_AVAILABLE:
        return "usb_noise_guard not installed"
    _st = _usb_guard_status()
    if _st['as'] is None and _st['rt'] is None:
        return "n/a (USB DAC output only)"
    _f = lambda v: '?' if v is None else ('ON' if v else 'OFF')
    return f"AS:{_f(_st['as'])} RT:{_f(_st['rt'])}"


def _reapply_usb_guard(prev_state):
    """★ After a venue switch changes the CamillaDSP/wobble PIDs, carry the RT-priority guard over to the new PIDs,
    only if it was ON before the switch. If only the autosuspend guard was deliberately turned OFF, that state is kept."""
    try:
        import builtins as _b_ru
        if not (prev_state and prev_state.get('rt')):
            return
        _cnum = getattr(_b_ru, '_qji_usb_cnum', None)
        if _cnum is None:
            return
        _pids = []
        for _n in ('_cdsp_proc', '_wobble_proc'):
            _p = getattr(_b_ru, _n, None)
            if _p is not None and _p.poll() is None:
                _pids.append(_p.pid)
        optimize_usb_audio_output(_cnum, extra_pids=_pids)
        if prev_state.get('as') is False and _usb_guard_status().get('as'):
            toggle_autosuspend_guard()  # restore OFF if the AS guard was OFF before the switch
    except Exception as _e:
        terminal_print(f"⚠️ Failed to re-apply the USB noise guard (playback continues): {_e}")


def _build_dsp_passthrough_yml(src_text):
    """★ Build a pass-through (V0) YAML from the current CamillaDSP config.
    The devices section (I/O devices, sample rate, etc.) is carried over verbatim,
    and mixers/filters/pipeline/processors are replaced by a pipeline containing only a 0 dB Gain.
    Returns (yaml_text, None) on success / (None, reason) on failure."""
    import re as _re_v0
    _drop = ('mixers', 'filters', 'pipeline', 'processors')
    blocks, cur_key, cur = [], None, []
    for _ln in src_text.splitlines(keepends=True):
        _m = _re_v0.match(r'^([A-Za-z_][\w-]*)\s*:', _ln)
        if _m:
            blocks.append((cur_key, cur))
            cur_key, cur = _m.group(1), [_ln]
        else:
            cur.append(_ln)
    blocks.append((cur_key, cur))

    _dev = [b for k, b in blocks if k == 'devices']
    if not _dev:
        return None, "No 'devices' section found"
    _sec, _ch = None, {}
    for _ln in _dev[0]:
        _st = _ln.strip()
        if _st == 'capture:':
            _sec = 'capture'
        elif _st == 'playback:':
            _sec = 'playback'
        else:
            _mc = _re_v0.match(r'^\s+channels:\s*(\d+)', _ln)
            if _mc and _sec and _sec not in _ch:
                _ch[_sec] = int(_mc.group(1))
    if 'capture' not in _ch or 'playback' not in _ch:
        return None, "Cannot read the capture/playback channel counts"
    if _ch['capture'] != _ch['playback']:
        return None, f"Input/output channel counts differ (capture={_ch['capture']}, playback={_ch['playback']})"
    _n = _ch['playback']

    _pipe_txt = ''.join(''.join(b) for k, b in blocks if k == 'pipeline')
    _plural = (not _re_v0.search(r'\bchannel:\s*\d', _pipe_txt)) and bool(_re_v0.search(r'\bchannels:\s*\[', _pipe_txt))

    _out = []
    for _k, _b in blocks:
        if _k in _drop:
            continue
        _out.append(''.join(_b))
    _text = ''.join(_out)
    if not _text.endswith('\n'):
        _text += '\n'
    _text += "\nfilters:\n  qji_v0_passthrough:\n    type: Gain\n    parameters:\n      gain: 0.0\n\npipeline:\n"
    if _plural:
        _text += "  - type: Filter\n    channels: [" + ", ".join(str(i) for i in range(_n)) + "]\n    names:\n      - qji_v0_passthrough\n"
    else:
        for _i in range(_n):
            _text += f"  - type: Filter\n    channel: {_i}\n    names:\n      - qji_v0_passthrough\n"
    return _text, None


def _enable_dsp_bypass():
    """★ Swap the CamillaDSP config to a pass-through (V0) via SIGHUP, without restarting it.
    Steps: build pass-through YAML -> validate with camilladsp -c -> stop wobble -> replace live YAML -> SIGHUP -> check process/log.
    If validation fails nothing is changed. If anything looks wrong after the reload, fall back to the previous venue via a full restart."""
    global current_dsp_venue, _dsp_venue_before_bypass
    import builtins as _bi_v0
    import signal as _sig_v0
    _HOME = os.path.expanduser("~")
    _live_yml = f'{_HOME}/camilladsp_test/spatial_final.yml'
    _prev = current_dsp_venue

    try:
        with open(_live_yml, 'r', encoding='utf-8') as _f:
            _src = _f.read()
    except Exception as _e:
        terminal_print(f"❌ Cannot read the current DSP config: {_e}")
        return False
    _new, _err = _build_dsp_passthrough_yml(_src)
    if _new is None:
        terminal_print(f"❌ Cannot build the bypass config: {_err}")
        return False

    _tmp_check = '/tmp/qji_v0_check.yml'
    with open(_tmp_check, 'w', encoding='utf-8') as _f:
        _f.write(_new)
    try:
        _r = subprocess.run(['camilladsp', '-c', _tmp_check], capture_output=True, text=True, timeout=10)
    except Exception as _e:
        terminal_print(f"❌ Cannot run the camilladsp config check: {_e}")
        return False
    if _r.returncode != 0:
        _msg = ((_r.stdout or '') + (_r.stderr or '')).strip().splitlines()
        terminal_print("❌ The bypass config failed validation (nothing was changed)")
        for _l in _msg[-4:]:
            terminal_print(f"   {_l}")
        return False

    _cdsp = getattr(_bi_v0, '_cdsp_proc', None)
    _pid = _cdsp.pid if (_cdsp and _cdsp.poll() is None) else None
    if _pid is None:
        try:
            _pg = subprocess.run(['pgrep', '-x', 'camilladsp'], capture_output=True, text=True, timeout=2)
            _pids = _pg.stdout.split()
            _pid = int(_pids[0]) if _pids else None
        except Exception:
            _pid = None
    if _pid is None:
        terminal_print("❌ No running CamillaDSP process found")
        return False

    terminal_print("\n⚪ Switching to DSP bypass (pass-through)...")
    # wobble drives filters of the old config, so stop it first
    try:
        _w = getattr(_bi_v0, '_wobble_proc', None)
        if _w and _w.poll() is None:
            _w.kill()
        _wp = getattr(_bi_v0, '_wobble_script_path', None)
        if _wp:
            subprocess.run(['pkill', '-9', '-f', os.path.basename(_wp)], capture_output=True, timeout=1)
    except Exception:
        pass

    _log = '/tmp/camilladsp.log'
    try:
        _log_pos = os.path.getsize(_log)
    except Exception:
        _log_pos = 0
    try:
        _tmp_live = _live_yml + '.v0tmp'
        with open(_tmp_live, 'w', encoding='utf-8') as _f:
            _f.write(_new)
        os.replace(_tmp_live, _live_yml)
        os.kill(_pid, _sig_v0.SIGHUP)
    except Exception as _e:
        terminal_print(f"❌ Failed to swap the config: {_e}")
        if _prev and _prev != '0':
            _switch_dsp_venue_impl(_prev)
        return False

    time.sleep(1.2)
    # ★ A finished Popen child lingers as a zombie and os.kill(pid, 0) still succeeds,
    #   so check liveness with poll() whenever we hold the Popen object
    if _cdsp is not None and _cdsp.pid == _pid:
        _alive = (_cdsp.poll() is None)
    else:
        _alive = True
        try:
            os.kill(_pid, 0)
        except Exception:
            _alive = False
    _log_err = False
    try:
        with open(_log, 'r', errors='replace') as _f:
            _f.seek(_log_pos)
            _log_err = bool(re.search(r'\bERROR\b', _f.read()))
    except Exception:
        pass
    if (not _alive) or _log_err:
        terminal_print("❌ A problem was detected after the reload. Returning to the previous venue (check /tmp/camilladsp.log)")
        if _prev and _prev != '0':
            _switch_dsp_venue_impl(_prev)
        return False

    _dsp_venue_before_bypass = _prev if _prev and _prev != '0' else (_dsp_venue_before_bypass or '1')
    current_dsp_venue = '0'
    terminal_print("✅ DSP bypass: ON (CamillaDSP is pass-through; for the ffmpeg-side processing, also choose [c] -> bypass)")
    return True


def toggle_dsp_bypass():
    """★ [0] key: toggle DSP bypass (V0). Turning it off returns to the previous venue by a full restart (~4 s).
    Returns True on success, False on failure."""
    try:
        if current_dsp_venue == '0':
            _back = _dsp_venue_before_bypass or '1'
            terminal_print(f"\n🎛️ Leaving DSP bypass, returning to {DSP_VENUE_LABELS.get(_back, 'V' + _back)}...")
            with _DSP_SWITCH_LOCK:
                return _switch_dsp_venue_impl(_back)
        with _DSP_SWITCH_LOCK:
            return _enable_dsp_bypass()
    except Exception as _e:
        terminal_print(f"❌ Unexpected error while toggling DSP bypass: {_e}")
        terminal_print("💡 Playback continues. If things seem unstable, pick a venue again with [1]-[8].")
        return False


def _usb_guard_key_action(key):
    """★ Shared handler for [u]/[k]/[j]/[y] during radio / AirPlay / DLNA playback (same behaviour as in local playback).
    [u] = both / [k] = autosuspend only / [j] = RT priority only: toggle ON/OFF; [m]/[y] = show the state only.
    Exceptions are swallowed here so the playback loop is never interrupted."""
    try:
        _legend = "(AS = autosuspend guard / RT = real-time priority)"
        _specs = {
            'u': (toggle_usb_audio_output, "USB output noise guard: ON (autosuspend disabled + RT priority)", "USB output noise guard: OFF (back to the normal state for comparison)"),
            'k': (toggle_autosuspend_guard, "USB autosuspend guard only: ON", "USB autosuspend guard only: OFF"),
            'j': (toggle_rtprio_guard, "Real-time priority guard only: ON", "Real-time priority guard only: OFF"),
        }
        if key in _specs:
            _fn, _on, _off = _specs[key]
            _st = _fn()
            if _st is True:
                terminal_print(f"\n🔌 {_on}")
            elif _st is False:
                terminal_print(f"\n🔌 {_off}")
            terminal_print(f"🔌 Now: {_usb_guard_summary()}  {_legend}")
        else:
            terminal_print(f"\n🔌 USB noise-guard state: {_usb_guard_summary()}  {_legend}")
    except Exception as _e:
        terminal_print(f"⚠️ Error while operating the USB noise guard (playback continues): {_e}")


def _switch_dsp_venue_from_stream_key(key):
    """★ Shared wrapper for the [0]-[8] keys during radio / AirPlay / DLNA playback.
    Audio (ffmpeg -> aplay) keeps running; only the CamillaDSP venue changes (~4 s).
    Returns True = switched / False = failed or DSP inactive / None = already on that venue."""
    if not dsp_mode_active:
        print("\n   ⚠️ DSP mode is not active (Qji was not started in DSP mode)")
        return False
    if key == '0':  # ★ DSP bypass (pass-through) ON/OFF
        _ok = toggle_dsp_bypass()
    elif current_dsp_venue == key:
        print(f"\n   ℹ️ Already on {DSP_VENUE_LABELS.get(key, 'V' + key)}")
        return None
    else:
        _ok = switch_dsp_venue(key)
    try:
        import termios as _tm_v
        _tm_v.tcflush(sys.stdin, _tm_v.TCIFLUSH)  # discard keys buffered during the switch
    except Exception:
        pass
    if _ok:
        _cur = current_dsp_venue or key
        print(f"   🎛️ Current venue: {DSP_VENUE_LABELS.get(_cur, 'V' + str(_cur))}")
    return _ok


def _scan_dac_list():
    """接続中のALSAカード + BlueALSAを走査し、DSP出力先の候補一覧を返す。
    起動時のDAC選択と「DSP出力デバイスの再認識」メニューの両方から使う。"""
    import re as _re2, shutil as _sh2, subprocess as _sp2
    _dac_list = {}
    try:
        with open('/proc/asound/cards', 'r') as _ac:
            for _line in _ac:
                _m2 = _re2.match(r'^\s*(\d+)\s+\[([^\]]+)\]:\s+\S+\s+-\s+(.+)', _line)
                if _m2:
                    _cnum2 = _m2.group(1)
                    _cname2 = _m2.group(2).strip()
                    _clabel2 = _m2.group(3).strip()
                    if 'Loopback' not in _cname2 and 'PCH' not in _cname2 and 'HDMI' not in _cname2:
                        _dac_list[_cnum2] = {
                            'device': f'plughw:{_cnum2},0',
                            'name': _clabel2,
                            'type': 'alsa',
                            'format': 'S32_LE',
                            'samplerate': '48000'
                        }
    except Exception:
        pass
    if _sh2.which('bluealsa-aplay') or os.path.exists('/var/run/bluealsa'):
        try:
            _ba_result = _sp2.run(
                ['bluealsa-aplay', '--list-pcms'],
                capture_output=True, text=True, timeout=5
            )
            _ba_lines = _ba_result.stdout.splitlines()
            _ba_idx = 0
            for _bi2, _bline in enumerate(_ba_lines):
                if _bline.startswith('bluealsa:') and 'a2dp' in _bline.lower():
                    _ba_name = _ba_lines[_bi2 + 1].strip() if _bi2 + 1 < len(_ba_lines) else 'Bluetooth'
                    # キーは常に'b'に統一（複数BTデバイスは最初の1つを使用）
                    _dac_list['b'] = {
                        'device': _bline.strip(),
                        'name': f'🎧 {_ba_name.split(",")[0]}',
                        'type': 'bluealsa',
                        'format': 'S16_LE',
                        'samplerate': '48000'
                    }
                    _ba_idx += 1
                    break  # 最初の1デバイスのみ使用
            if _ba_idx == 0:
                _dac_list['b'] = {
                    'device': 'bluealsa',
                    'name': '🎧 Bluetooth (BlueALSA — connect a device first)',
                    'type': 'bluealsa',
                    'format': 'S16_LE',
                    'samplerate': '48000'
                }
        except Exception:
            _dac_list['b'] = {
                'device': 'bluealsa',
                'name': '🎧 Bluetooth (BlueALSA)',
                'type': 'bluealsa',
                'format': 'S16_LE',
                'samplerate': '48000'
            }
    return _dac_list


def _find_loopback_device():
    """★ GUI/--dsp 用: /proc/asound/cards から ALSA Loopback のカードを探し 'hw:N,0' を返す(無ければ None)。"""
    try:
        with open('/proc/asound/cards', 'r') as _f:
            for _line in _f:
                _m = re.match(r'^\s*(\d+)\s+\[([^\]]+)\]', _line)
                if _m and 'Loopback' in _m.group(2):
                    return f'hw:{_m.group(1)},0'
    except Exception:
        pass
    return None


def _resolve_dac_arg(_dac_list, _arg):
    """★ GUI/--dac 用: 一覧のキー('2'や'b')、またはdevice文字列('plughw:2,0'/'hw:2,0'など)から
    Picks one DAC candidate. Returns None if none is found (the caller falls back to the normal interactive selection)."""
    if not _arg:
        return None
    _a = str(_arg).strip()
    if _a in _dac_list:
        return _dac_list[_a]['device'], _dac_list[_a]
    _norm = lambda d: str(d).replace('plughw:', 'hw:')
    for _k, _v in _dac_list.items():
        if _a == _v['device'] or _norm(_a) == _norm(_v['device']):
            return _v['device'], _v
    return None


def _select_dac_interactive(_dac_list):
    """Qji標準スタイルでDAC選択メニューを表示する。Enterのみでhw:2,0を自動選択。"""
    print('\n' + '=' * 60)
    print('🔊 Select DSP output device')
    print('=' * 60)
    for _k2, _v2 in sorted(_dac_list.items()):
        _marker = '  ◀ default' if _v2['device'] in ('plughw:2,0', 'hw:2,0') else ''
        print(f'  {_k2}. {_v2["device"]:35s}  {_v2["name"]}{_marker}')
    print(f'\n  Enter only → auto-select the default DSP output card (hw:2,0)')
    print('=' * 60)
    try:
        _dac_raw = input('Enter a number (Enter for hw:2,0): ').strip()
    except (EOFError, KeyboardInterrupt):
        _dac_raw = ''
    if _dac_raw == '':
        _dac_device = 'plughw:2,0'
        _dac_info = {
            'device': _dac_device, 'name': 'DSP default output',
            'type': 'alsa', 'format': 'S32_LE', 'samplerate': '48000'
        }
        print(f'✅ Auto-selected the default DSP output card, hw:2,0')
    elif _dac_raw in _dac_list:
        _dac_info = _dac_list[_dac_raw]
        _dac_device = _dac_info['device']
        print(f'🔊 DSP output device: {_dac_device}  ({_dac_info["name"]})')
    else:
        _dac_device = 'plughw:2,0'
        _dac_info = {
            'device': _dac_device, 'name': 'DSP default output',
            'type': 'alsa', 'format': 'S32_LE', 'samplerate': '48000'
        }
        print(f'⚠️ No valid number entered — auto-selected hw:2,0')
    return _dac_device, _dac_info


_dsp_output_current = None   # ★ GUI用: いまDSP(CamillaDSP)が使っている出力先 {'device','name','type'}。_write_dsp_output_device が記録する


def _write_dsp_output_device(_dac_device, _dac_info):
    """spatial_final.yml内のplayback deviceを行単位で書き換える（正規表現不使用）"""
    global _dsp_output_current
    _HOME = os.path.expanduser("~")
    _yml_path = f'{_HOME}/camilladsp_test/spatial_final.yml'
    _is_bluealsa = _dac_info['type'] == 'bluealsa'
    _target_format = 'S16_LE' if _is_bluealsa else 'S32_LE'
    try:
        with open(_yml_path, 'r') as _yf:
            _lines = _yf.readlines()
        _in_playback = False
        _device_replaced = False
        _format_replaced = False
        _new_lines = []
        for _line in _lines:
            _stripped = _line.strip()
            # playbackセクションの開始を検出
            if _stripped == 'playback:':
                _in_playback = True
            elif _stripped.startswith('capture:') or _stripped.startswith('mixers:') or _stripped.startswith('filters:') or _stripped.startswith('pipeline:'):
                _in_playback = False
            # playbackセクション内のdeviceを書き換え
            if _in_playback and _stripped.startswith('device:') and not _device_replaced:
                _indent = len(_line) - len(_line.lstrip())
                _new_lines.append(' ' * _indent + f'device: "{_dac_device}"\n')
                _device_replaced = True
                continue
            # playbackセクション内のformatを書き換え
            if _in_playback and _stripped.startswith('format:') and not _format_replaced:
                _indent = len(_line) - len(_line.lstrip())
                _new_lines.append(' ' * _indent + f'format: {_target_format}\n')
                _format_replaced = True
                continue
            _new_lines.append(_line)
        with open(_yml_path, 'w') as _yf:
            _yf.writelines(_new_lines)
        print(f'🔊 DSP output: {_dac_device} / {_target_format}')
        if not _device_replaced:
            print('⚠️ No device line found')
        else:
            _dsp_output_current = {'device': _dac_device, 'name': str(_dac_info.get('name', '')),
                                   'type': str(_dac_info.get('type', ''))}
        return _device_replaced
    except Exception as _e2:
        print(f'⚠️ Device configuration error: {_e2}')
        return False


def reinitialize_dsp_output():
    """CamillaDSP/wobbleだけを再起動し、DACを再検出・選び直す。

    CamillaDSPは起動時に一度だけ出力デバイスを開く常駐プロセスのため、
    起動後にDAC(XMOSなど)を後から接続しても、そのままでは掴み直してくれない。
    これまではQji自体を再起動するしかなかったが、この機能でCamillaDSPと
    wobbleだけを止めて再起動し、その時点で接続されているDACを新たに掴ませる。
    """
    import builtins as _bi3
    _cdsp_proc = getattr(_bi3, '_cdsp_proc', None)
    _wobble_proc = getattr(_bi3, '_wobble_proc', None)
    if _cdsp_proc is None and _wobble_proc is None:
        print("⚠️ DSP is not currently running (this menu doesn't apply if Qji was started without DSP)")
        return

    print("\n" + "=" * 60)
    print("🔄 Re-detect DSP output device")
    print("=" * 60)
    print("Stopping CamillaDSP...")
    shutdown_dsp()

    _dac_list = _scan_dac_list()
    _dac_device, _dac_info = _select_dac_interactive(_dac_list)
    if not _write_dsp_output_device(_dac_device, _dac_info):
        print("❌ Failed to rewrite the configuration — could not restart DSP")
        return

    _HOME = os.path.expanduser("~")
    _cdsp_log = open('/tmp/camilladsp.log', 'w')
    _bi3._cdsp_proc = subprocess.Popen(
        ['camilladsp', f'{_HOME}/camilladsp_test/spatial_final.yml', '--port', '1234'],
        stdout=_cdsp_log, stderr=_cdsp_log
    )
    time.sleep(3.0)

    _wobble_path = getattr(_bi3, '_wobble_script_path', None)
    if _wobble_path and os.path.exists(_wobble_path):
        _wobble_log = open('/tmp/wobble.log', 'w')
        _bi3._wobble_proc = subprocess.Popen(
            ['python3', _wobble_path],
            stdout=_wobble_log, stderr=_wobble_log
        )
        time.sleep(1.0)
    else:
        _bi3._wobble_proc = None
        print("⚠️ Couldn't locate the wobble script, so wobble was not started (the sound field itself will still play)")

    # ★ ウォッチドッグ再起動（shutdown_dsp() で止まっているため、CamillaDSP死活監視を復帰させる）
    #   起動時・音場切替([1]〜[8])・GUI版の出力カード再設定と同じ。これが無いと [X] のあと監視が外れたままになる
    _watchdog_log = open('/tmp/cdsp_watchdog.log', 'w')
    _bi3._watchdog_proc = subprocess.Popen(
        ['python3', f'{_HOME}/camilladsp_test/cdsp_watchdog.py'],
        stdout=_watchdog_log, stderr=_watchdog_log
    )

    # ★★★ USB出力デジタルノイズ対策（オートサスペンド無効化+RT優先度付与） ★★★
    _usb_cnum = card_num_from_alsa_device(_dac_device)
    _bi3._qji_usb_cnum = _usb_cnum  # ★ remembered for status display / re-application
    if _usb_cnum is not None:
        _extra_pids = [_bi3._cdsp_proc.pid]
        if _bi3._wobble_proc is not None:
            _extra_pids.append(_bi3._wobble_proc.pid)
        optimize_usb_audio_output(_usb_cnum, extra_pids=_extra_pids)

    print(f"✅ DSP restarted. New output: {_dac_device}")

# ===========================================================================
# ★★★ GUI: 出力カードの再設定（メイン画面の [X]「DSP出力デバイスの再認識」と同じ働き） ★★★
#   端末の [X] は、CamillaDSP/wobble を止める → DACを走査して番号で選ぶ(input) → 再起動、という対話式。
#   こちらはGUIから「選んだカード」を受け取って、同じ流れを非対話で行う(端末の reinitialize_dsp_output は変更していない)。
#   ・音場の切替([1]〜[8])と同じ排他ロック(_DSP_SWITCH_LOCK)を使う。再生中でも使える(約5秒、音が止まる)。
#   ・同じカードを選んでも、必ず掴み直す(DACをつなぎ直したあとに使うのが主な用途のため)。
#   ・選んだカードでCamillaDSPが起動できなければ、元の設定に戻して再起動する(無音のまま残さない)。
# ===========================================================================
def _gui_output_state():
    """GET /api/state の output: いまのDSP出力先 {'device','name','type'}。まだ分からなければ None"""
    _c = _dsp_output_current
    return dict(_c) if _c else None


def _gui_dac_options():
    """DSP出力先の候補一覧(GUIの選択肢用)。起動時の選択・端末の [X] と同じ走査(_scan_dac_list)を使う"""
    _cur = _gui_output_state()
    _out = []
    for _k, _v in sorted(_scan_dac_list().items()):
        _out.append({'key': _k, 'device': _v['device'], 'name': _v['name'], 'type': _v['type'],
                     'current': bool(_cur and _cur['device'] == _v['device'])})
    return _out


def _gui_restart_dsp_output(_dac_device, _dac_info):
    """選んだ出力先で、CamillaDSP + wobble + ウォッチドッグを再起動する。排他ロックは呼び出し側が持つこと。
    Returns: 'ok' (switched) / 'write_failed' (the configuration could not be rewritten; nothing was stopped)
            / 'restored' (could not start on the new output; reverted to the original and restarted) / 'dead' (could not revert either; DSP is stopped)"""
    global _dsp_output_current
    import builtins as _bi
    _HOME = os.path.expanduser("~")
    _live_yml = f'{_HOME}/camilladsp_test/spatial_final.yml'
    try:
        with open(_live_yml, 'r') as _yf:
            _orig_yml = _yf.read()
    except Exception as _e:
        terminal_print(f"❌ Could not read the current DSP configuration (nothing was changed): {_e}")
        return 'write_failed'
    _prev_out = _dsp_output_current
    _prev_cnum = getattr(_bi, '_qji_usb_cnum', None)
    _usb_prev = _usb_guard_status()
    _bypass = (str(current_dsp_venue) == '0')   # バイパス(素通し)中はwobbleを動かさない(音場の設定が無いため)
    _wobble_path = getattr(_bi, '_wobble_script_path', None)

    def _restore_yml():
        try:
            with open(_live_yml, 'w') as _yf:
                _yf.write(_orig_yml)
        except Exception as _e2:
            terminal_print(f"⚠️ Failed to restore the original DSP configuration: {_e2}")

    def _launch():
        """Starts CamillaDSP (+ wobble + watchdog). Returns True if CamillaDSP is alive"""
        _cdsp_log = open('/tmp/camilladsp.log', 'w')
        _bi._cdsp_proc = subprocess.Popen(
            ['camilladsp', _live_yml, '--port', '1234'],
            stdout=_cdsp_log, stderr=_cdsp_log
        )
        time.sleep(3.0)
        if _bi._cdsp_proc.poll() is not None:
            return False
        if (not _bypass) and _wobble_path and os.path.exists(_wobble_path):
            _wobble_log = open('/tmp/wobble.log', 'w')
            _bi._wobble_proc = subprocess.Popen(
                ['python3', _wobble_path],
                stdout=_wobble_log, stderr=_wobble_log
            )
            time.sleep(1.0)
        else:
            _bi._wobble_proc = None
        _watchdog_log = open('/tmp/cdsp_watchdog.log', 'w')
        _bi._watchdog_proc = subprocess.Popen(
            ['python3', f'{_HOME}/camilladsp_test/cdsp_watchdog.py'],
            stdout=_watchdog_log, stderr=_watchdog_log
        )
        return True

    terminal_print("\n" + "=" * 60)
    terminal_print("🔄 Re-detecting the DSP output device (from the GUI)")
    terminal_print("=" * 60)
    # 設定ファイルの書き換えは、DSPを止める前に済ませる(書き換えに失敗しても、DSPは動いたまま)
    if not _write_dsp_output_device(_dac_device, _dac_info):
        _restore_yml()
        _dsp_output_current = _prev_out
        terminal_print("❌ Failed to rewrite the output target (DSP is still running as before)")
        return 'write_failed'
    terminal_print("Stopping CamillaDSP...")
    shutdown_dsp()
    if _launch():
        _cnum = card_num_from_alsa_device(_dac_device)
        _bi._qji_usb_cnum = _cnum   # 状態表示・再付与用に記録(端末の [X] と同じ)
        if _cnum is not None:
            try:
                _pids = [_pr.pid for _pr in (getattr(_bi, '_cdsp_proc', None), getattr(_bi, '_wobble_proc', None))
                         if _pr is not None]
                optimize_usb_audio_output(_cnum, extra_pids=_pids)
            except Exception as _e:
                terminal_print(f"⚠️ Failed to apply the USB noise guard (playback continues): {_e}")
        terminal_print(f"✅ DSP restarted. New output: {_dac_device}")
        return 'ok'

    # ---- 新しい出力先で起動できなかった: 元の設定へ戻して再起動する ----
    terminal_print(f"❌ Could not start CamillaDSP on {_dac_device} (check /tmp/camilladsp.log). Returning to the previous output...")
    shutdown_dsp()
    _restore_yml()
    _dsp_output_current = _prev_out
    _bi._qji_usb_cnum = _prev_cnum
    if _launch():
        _reapply_usb_guard(_usb_prev)
        terminal_print("↩️ Restarted DSP on the previous output")
        return 'restored'
    terminal_print("❌ Could not start on the previous output either. DSP is stopped. Check the sound card connection and try again (or restart Qji)")
    return 'dead'


def _gui_api_dac_command(data):
    """Handles dac_list / dac_set of POST /cmd. Returns a dict for the JSON response.
    dac_list: returns the output candidates (read-only; nothing is stopped)
    dac_set {key}: restarts DSP on the output given by key from the list (or a device name). Takes about 5 seconds (the response is returned after completion)
    result: ok / failed (error: write_failed / restored / dsp_down) / busy (another switch in progress) / error (dsp_not_active / invalid_value / not_found / scan_failed)"""
    action = data.get('action', '')
    _out = lambda: _gui_output_state()
    if not dsp_mode_active:
        return {'result': 'error', 'error': 'dsp_not_active', 'output': _out()}
    if action == 'dac_list':
        try:
            return {'result': 'ok', 'options': _gui_dac_options(), 'output': _out()}
        except Exception as _e:
            terminal_print(f"⚠️ Error while scanning outputs: {_e}")
            return {'result': 'error', 'error': 'scan_failed', 'output': _out()}
    _key = data.get('key')
    if not isinstance(_key, str) or not _key.strip() or len(_key) > 200:
        return {'result': 'error', 'error': 'invalid_value', 'output': _out()}
    if not _DSP_SWITCH_LOCK.acquire(blocking=False):
        return {'result': 'busy', 'output': _out()}
    try:
        _pre = _resolve_dac_arg(_scan_dac_list(), _key)
        if not _pre:
            return {'result': 'error', 'error': 'not_found', 'output': _out()}
        _st = _gui_restart_dsp_output(_pre[0], _pre[1])
        if _st == 'ok':
            return {'result': 'ok', 'output': _out()}
        return {'result': 'failed', 'error': {'dead': 'dsp_down'}.get(_st, _st), 'output': _out()}
    except Exception as _e:
        terminal_print(f"⚠️ Error while re-selecting the output card from the GUI: {_e}")
        return {'result': 'failed', 'error': 'exception', 'output': _out()}
    finally:
        _DSP_SWITCH_LOCK.release()


def _widen_pipe_buffer(pipe_obj, target_bytes=1048576):
    """ffmpeg → aplay/arecord をつなぐOSパイプのバッファを拡張する（Linux限定）。

    Linuxのパイプはデフォルトで64KB (S32LE 2ch 44.1kHzで約93ミリ秒分) しか
    保持できない。CamillaDSPのwobble制御スレッドや他の作業でCPUが一瞬でも
    競合し、ffmpeg側の書き込みが数百ミリ秒遅れると、aplay側のALSAバッファが
    どれだけ大きく設定されていても供給が追いつかず一瞬無音になる。
    F_SETPIPE_SZ でパイプ自体の容量を広げておくことで、この種の瞬間的な
    処理落ちに対する耐性を大きく上げられる（失敗しても無害・無音でフォールバック）。
    """
    try:
        import fcntl as _fcntl
        _F_SETPIPE_SZ = getattr(_fcntl, 'F_SETPIPE_SZ', 1031)  # Linux固有: python3.10未満には定数が無いため直値でフォールバック
        _fcntl.fcntl(pipe_obj.fileno(), _F_SETPIPE_SZ, target_bytes)
    except Exception:
        pass


# ===========================================================================
# ★★★ ラジオ局別音場プリセット 保存・読み込み ★★★
# ===========================================================================

# ── デフォルト音場設定（リセット用基準値）──
_RADIO_DEFAULT_PRESET = {
    'filter_preset':            'radio',       # ★ ラジオ向け軽量プリセット
    'musikverein_room_effects': True,
    'air_particle_layer':       False,         # ★ Air Particle OFFをデフォルトに
    'echo_mode':                'classical',
    'gain_preset':              'classical',
    'volume':                   12,
    'tinnitus_reduction_mode':  False,
    'loudness_normalization':   False,
    'si_eq':                    {},
    'si_base_preset':           None,
    'si_acoustic_space':        None,
}


def _collect_radio_preset() -> dict:
    """現在のラジオ音場設定を辞書にまとめる。SI EQデルタ・音響空間設定を含む完全版。"""
    data = {
        'filter_preset':            current_filter_preset,
        'musikverein_room_effects': musikverein_room_effects,
        'air_particle_layer':       air_particle_layer,
        'echo_mode':                musikverein_echo_mode,
        'gain_preset':              current_gain_preset,
        'volume':                   CURRENT_VOLUME,
        'tinnitus_reduction_mode':  tinnitus_reduction_mode,
        'loudness_normalization':   loudness_normalization,
        'si_eq':                    {},
        'si_base_preset':           None,
        'si_acoustic_space':        None,
    }
    if SI_AVAILABLE and _si_instance and _si_instance.current_params:
        p = _si_instance.current_params
        if hasattr(p, 'eq') and p.eq:
            data['si_eq'] = {k: v for k, v in p.eq.items() if abs(v) >= 0.05}
        data['si_base_preset']    = (getattr(p, 'preset_name', None)
                                     or getattr(p, 'base_preset', None))
        data['si_acoustic_space'] = getattr(p, 'acoustic_space', None)
    return data


def _apply_radio_preset(p: dict):
    """保存済みプリセット辞書 p の設定を現在のグローバルへ適用する（SI EQデルタも復元）。"""
    global current_filter_preset, musikverein_room_effects, air_particle_layer
    global musikverein_echo_mode, current_gain_preset, CURRENT_VOLUME
    global tinnitus_reduction_mode, loudness_normalization

    current_filter_preset     = p.get('filter_preset',            'radio')
    musikverein_room_effects  = p.get('musikverein_room_effects',  True)
    air_particle_layer        = p.get('air_particle_layer',        False)
    musikverein_echo_mode     = p.get('echo_mode',                 'classical')
    current_gain_preset       = p.get('gain_preset',              'classical')
    CURRENT_VOLUME            = p.get('volume',                    CURRENT_VOLUME)
    tinnitus_reduction_mode   = p.get('tinnitus_reduction_mode',   False)
    loudness_normalization    = p.get('loudness_normalization',     False)

    if SI_AVAILABLE and _si_instance:
        si_eq       = p.get('si_eq', {})
        si_base     = p.get('si_base_preset', None)
        si_acoustic = p.get('si_acoustic_space', None)
        try:
            if si_base or si_eq or si_acoustic:
                from filter_builder import params_from_preset
                params = params_from_preset(si_base or 'default')
                if hasattr(params, 'eq') and si_eq:
                    for band, gain in si_eq.items():
                        params.eq[band] = gain
                if si_acoustic and hasattr(params, 'acoustic_space'):
                    params.acoustic_space = si_acoustic
                _si_instance.current_params = params
            else:
                if _si_instance.current_params and hasattr(_si_instance.current_params, 'eq'):
                    _si_instance.current_params.eq = {}
        except Exception:
            pass


def _radio_tty_input(prompt: str) -> str:
    """ストリーム再生中に /dev/tty 経由でキー入力を受け取るユーティリティ。"""
    result = ''
    try:
        _tty = open("/dev/tty", "r", encoding="utf-8", errors="replace")
        import subprocess as _sp
        _sp.run(["stty", "sane"], stdin=_tty, check=False, timeout=1)
        print(prompt, end="", flush=True)
        result = _tty.readline().rstrip("\n").strip()
        _tty.close()
    except Exception as e:
        print(f"\n⚠️ Input error: {e}")
    return result


def _radio_preset_summary_lines(p: dict) -> list:
    """プリセット辞書を人間が読める行リストに変換する。"""
    _fp  = FILTER_PRESET_LABELS.get(p.get('filter_preset', ''), p.get('filter_preset', '---'))
    _apl = ('Kanzai Full'   if (p.get('musikverein_room_effects') and p.get('air_particle_layer'))
            else 'Musikverein only' if p.get('musikverein_room_effects')
            else 'Air Particle' if p.get('air_particle_layer') else 'OFF')
    _gain_labels = {'classical': 'Classical(0dB)', 'general': 'General(-1.5dB)', 'jazz_pop': 'Pop(-3.5dB)', 'loud': 'Loud(-5dB)'}
    _gain = _gain_labels.get(p.get('gain_preset', ''), p.get('gain_preset', '---'))
    _vol  = p.get('volume', 0)
    _echo = p.get('echo_mode', '---')
    _tin  = 'ON' if p.get('tinnitus_reduction_mode') else 'OFF'
    _loud = 'ON' if p.get('loudness_normalization')  else 'OFF'
    si_eq = p.get('si_eq', {})
    lines = [
        f"  Filter    : {_fp}",
        f"  Air Layer : {_apl}  Echo: {_echo}",
        f"  Input gain: {_gain}  Output: {_vol:+d}dB",
        f"  Tinnitus  : {_tin}  Loudness norm: {_loud}",
    ]
    if si_eq:
        _eq_str = '  '.join(f"{k}:{v:+.1f}" for k, v in si_eq.items() if abs(v) >= 0.1)
        lines.append(f"  SI EQ     : {_eq_str[:50]}")
    return lines


def _save_radio_station_preset(station):
    """
    [s]キー: 現在の音場設定（SI EQデルタ含む）をラジオ局ごとに保存する。
    ストリームは止めずにそのまま継続する。
    保存先: PRESETS_FILE の "radio_stations" セクション（キー=URL）
    """
    url  = station['url']
    name = station.get('name', url)
    preset_data = _collect_radio_preset()

    lines = _radio_preset_summary_lines(preset_data)
    print("\n")
    print("┌──────────────────────────────────────────────────────┐")
    print("│  💾  Save radio station preset                       │")
    print("├──────────────────────────────────────────────────────┤")
    print(f"│  Station : {name[:41]:<41} │")
    print("├──────────────────────────────────────────────────────┤")
    for line in lines:
        print(f"│{line:<54} │")
    print("├──────────────────────────────────────────────────────┤")
    print("│  Save these settings for this station?               │")
    print("│    [y] Save  /  Enter = Cancel                       │")
    print("└──────────────────────────────────────────────────────┘")

    choice = _radio_tty_input("  Select → ")
    if choice.lower() != 'y':
        print("  Cancelled")
        return

    preset_data['station_name'] = name
    preset_data['timestamp']    = time.strftime('%Y-%m-%d %H:%M:%S')
    try:
        presets = load_presets()
        if 'radio_stations' not in presets:
            presets['radio_stations'] = {}
        presets['radio_stations'][url] = preset_data
        with open(PRESETS_FILE, 'w', encoding='utf-8') as f:
            json.dump(presets, f, ensure_ascii=False, indent=2)
        _si_mark = '（SI EQデルタ含む）' if preset_data.get('si_eq') else ''
        print(f"\n  ✅ Audio settings saved for '{name}' {_si_mark}")
        print(f"     Will load automatically next time this station plays")
    except Exception as e:
        print(f"\n  ⚠️ Save failed: {e}")


def _load_radio_station_preset(station) -> bool:
    """起動時専用: 保存済みプリセットを自動読み込みして適用する。"""
    url = station['url']
    try:
        presets = load_presets()
        radio_presets = presets.get('radio_stations', {})
        if url not in radio_presets:
            return False
        _apply_radio_preset(radio_presets[url])
        return True
    except Exception as e:
        print(f"⚠️ Radio preset load error: {e}")
        return False


def _copy_from_station_menu(current_station) -> bool:
    """
    [l]キー: 保存済み局プリセット一覧を表示し、選んだ局の設定を現在の局に適用する。
    戻り値 True → 呼び出し側でストリームを再起動する。
    """
    try:
        presets   = load_presets()
        radio_all = presets.get('radio_stations', {})
    except Exception as e:
        print(f"\n  ⚠️ Preset load error: {e}")
        return False

    current_url    = current_station['url']
    other_stations = [(url, p) for url, p in radio_all.items() if url != current_url]

    if not other_stations:
        print("\n  ℹ️  No presets saved for other stations")
        print("     Save settings for other stations first with [s], then try again")
        _radio_tty_input("  [Press Enter to go back] ")
        return False

    print("\n")
    print("┌──────────────────────────────────────────────────────┐")
    print("│  📋  Saved radio station presets                     │")
    print("│  ─ Select a station number to copy settings from ─   │")
    print("├──────────────────────────────────────────────────────┤")
    for i, (url, p) in enumerate(other_stations, 1):
        sname = p.get('station_name', url)[:38]
        ts    = p.get('timestamp', '')[:10]
        _fp   = FILTER_PRESET_LABELS.get(p.get('filter_preset', ''), '---')
        _apl  = ('Kanzai Full'  if (p.get('musikverein_room_effects') and p.get('air_particle_layer'))
                 else 'Musikverein'  if p.get('musikverein_room_effects')
                 else 'AirLayer'  if p.get('air_particle_layer') else 'OFF')
        _si_mark = ' ✦SI' if p.get('si_eq') else ''
        print(f"│  {i:2d}. {sname:<38} │")
        print(f"│      {_fp} | {_apl}{_si_mark:<20}  ({ts}) │")
        print("│                                                      │")
    print("├──────────────────────────────────────────────────────┤")
    print("│  [Number] to select  /  Enter = Cancel               │")
    print("└──────────────────────────────────────────────────────┘")

    choice = _radio_tty_input("  Select number → ")
    if not choice.strip().isdigit():
        print("  Cancelled")
        return False
    idx = int(choice.strip()) - 1
    if not (0 <= idx < len(other_stations)):
        print("  Invalid number")
        return False

    src_url, src_preset = other_stations[idx]
    src_name = src_preset.get('station_name', src_url)

    print(f"\n  ── Settings from '{src_name}' ──")
    for line in _radio_preset_summary_lines(src_preset):
        print(f" {line}")
    confirm = _radio_tty_input(f"\n  Apply these settings to the current station? [y/Enter=cancel] → ")
    if confirm.lower() != 'y':
        print("  Cancelled")
        return False

    _apply_radio_preset(src_preset)
    print(f"\n  ✅ Settings from '{src_name}' applied → restarting stream")
    return True


def _reset_radio_preset() -> bool:
    """
    [r] key: reset the radio venue settings to the system defaults.
    戻り値 True → 呼び出し側でストリームを再起動する。
    """
    print("\n")
    print("┌──────────────────────────────────────────────────────┐")
    print("│  🔄  Reset audio settings to default                 │")
    print("├──────────────────────────────────────────────────────┤")
    print("│  Will revert to:                                     │")
    for line in _radio_preset_summary_lines(_RADIO_DEFAULT_PRESET):
        print(f"│{line:<54} │")
    print("├──────────────────────────────────────────────────────┤")
    print("│    [y] Reset  /  Enter = Cancel                      │")
    print("└──────────────────────────────────────────────────────┘")

    choice = _radio_tty_input("  Select → ")
    if choice.lower() != 'y':
        print("  Cancelled")
        return False

    _apply_radio_preset(_RADIO_DEFAULT_PRESET)
    print("\n  ✅ Reset to defaults → restarting stream")
    return True

# ===========================================================================
# ★★★ ラジオ局別音場プリセット ここまで ★★★
# ===========================================================================


def play_radio_stream(station):
    """Radio playback (the real work is in _play_radio_stream_impl). A thin wrapper that sets the playing flag (for the GUI helper app) and always clears it when done."""
    global _gui_radio_active, _gui_radio_now, _gui_radio_stop
    with _GUI_MENU_LOCK:
        _gui_radio_active, _gui_radio_now, _gui_radio_stop = True, dict(station), False
    try:
        _play_radio_stream_impl(station)
    finally:
        with _GUI_MENU_LOCK:
            _gui_radio_active, _gui_radio_now, _gui_radio_stop = False, None, False


def _play_radio_stream_impl(station):
    """
    指定されたラジオステーションをストリーミング再生する。
    _build_audio_filter_args を使用し、Air Particle Layer を含む全音場調整を適用。

    起動時: 保存済みプリセットがあれば自動読み込み（SI EQデルタ含む）
    キー操作:
      [c] フィルタープリセット変更（再起動）
      [x] SI音響プリセット選択（SI有効時のみ / 再起動）
      [s] 現在の音場設定をこの局に保存（SI EQデルタ含む / ストリーム継続）
      [l] 保存済み他局プリセット一覧→選択して適用（再起動）
      [r] Reset to the default settings (restart)
      [0] DSP bypass (pass-through) ON/OFF, [1]-[8] switch DSP venue (DSP mode only; the stream keeps running)
      [q] 停止してメインメニューへ
    """
    global stop_playback, current_processes
    global tinnitus_reduction_mode, musikverein_room_effects, air_particle_layer
    global current_filter_preset

    url         = station['url']
    name        = station['name']
    description = station.get('description', '')
    country     = station.get('country', '')

    try:
        _normal_term = termios.tcgetattr(sys.stdin)
    except Exception:
        _normal_term = None

    restart_stream = True
    _first_start   = True

    while restart_stream:
        restart_stream = False
        if _gui_radio_stop:       # GUIから止める/切り替える依頼(接続前)
            break
        _gui_radio_restart_clear()   # これから組み立てるffmpegには、いまの current_filter_preset が反映される
        stop_playback  = False
        cleanup_processes()

        if _normal_term is not None:
            try:
                termios.tcsetattr(sys.stdin, termios.TCSANOW, _normal_term)
                termios.tcflush(sys.stdin, termios.TCIFLUSH)
            except Exception:
                pass

        # ── 初回起動時のみ: 保存済みプリセットを自動読み込み ──
        if _first_start:
            _first_start = False
            if _load_radio_station_preset(station):
                print(f"   💾 Loaded saved audio settings for '{name}'")
            else:
                _apply_radio_preset(_RADIO_DEFAULT_PRESET)

        print(f"\n📻 Radio: {country} {name}")
        print(f"   {description}")
        print(f"   URL: {url}")

        if upsampling_target_rate > 0:
            output_sample_rate = str(upsampling_target_rate)
            print(f"   📊 Sample rate: → {upsampling_target_rate} Hz (upsampled)")
        else:
            output_sample_rate = '48000' if dsp_mode_active else '44100'  # ★ DSPモード時は48000Hzに揃える（Loopback→CamillaDSPとレート一致）

        gain_db = GAIN_PRESETS.get(current_gain_preset, 0.0)
        print(f"   🎛️  Gain preset: {current_gain_preset} ({gain_db:+.1f} dB)")

        loudness_filter = ''
        if loudness_normalization:
            loudness_filter = 'loudnorm=I=-16:TP=-2.0:LRA=11,'
            print("   🔊 Loudness norm.: ON")

        if tinnitus_reduction_mode:
            print("   👂 Tinnitus reduction: ON")

        eq_filter = get_equalizer_ffmpeg_filter()
        eq_part   = f'{eq_filter},' if eq_filter else ''

        _fp_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
        if musikverein_room_effects and air_particle_layer:
            _space_label = 'Kanzai Full'
        elif musikverein_room_effects:
            _space_label = 'Musikverein room only'
        elif air_particle_layer:
            _space_label = 'Air Particle only'
        else:
            _space_label = 'OFF'
        print(f"   🏛️  Filter preset: {_fp_label}  |  Air Particle: {_space_label}")

        # SI EQデルタが有効なら表示
        if SI_AVAILABLE and _si_instance and _si_instance.current_params:
            _p = _si_instance.current_params
            if hasattr(_p, 'eq') and _p.eq:
                _eq_active = {k: v for k, v in _p.eq.items() if abs(v) >= 0.1}
                if _eq_active:
                    _eq_str = '  '.join(f"{k}:{v:+.1f}" for k, v in _eq_active.items())
                    print(f"   🎚️  SI EQ: {_eq_str[:55]}")

        print("=" * 60)
        print("⏳ Connecting to stream...")

        filter_args = _build_audio_filter_args(
            gain_db, tinnitus_reduction_mode, musikverein_room_effects,
            loudness_filter, eq_part, CURRENT_VOLUME, air_particle_layer,
            echo_mode=musikverein_echo_mode
        )

        # ★★★ ピークモニターGUI用ログ出力: ラジオ再生でも有効化 ★★★
        # （通常再生と同じ astats+ametadata パススルー方式。音声そのものには影響しない）
        _radio_declip_log_path = f'/tmp/qji_declip_{os.getpid()}.log'
        try:
            if os.path.exists(_radio_declip_log_path):
                os.remove(_radio_declip_log_path)
        except Exception:
            pass
        filter_args = _wrap_filter_args_with_declip_monitor(filter_args, _radio_declip_log_path)

        ffmpeg_cmd = (
            [
                'ffmpeg',
                '-loglevel', 'warning',
                '-reconnect', '1',
                '-reconnect_streamed', '1',
                '-reconnect_delay_max', '10',
                # ★ icecast/shoutcastサーバーが疑似的にEOFを送ってストリームを
                #   区切ってくることがあり、これが「一瞬無音→即再生再開」の主因になる。
                '-reconnect_at_eof', '1',
                '-timeout', '15000000',
                '-protocol_whitelist', 'http,https,tcp,tls,crypto',
                '-i', url,
                '-vn',
                '-ar', output_sample_rate,
                '-acodec', 'pcm_s32le',
            ]
            + filter_args
            + ['-f', 's32le', '-']
        )

        aplay_cmd = [
            'aplay',
            '-D', output_device,
            '-f', 'S32_LE',
            '-r', output_sample_rate,
            '-c', '2',
            '--buffer-size=262144',
            '--period-size=32768'
        ]

        ffmpeg_proc  = None
        aplay_proc   = None
        old_settings = None

        # ★ ffmpeg/aplayのstderrを読み捨てずに放置すると、OSのパイプバッファが
        #   警告メッセージで埋まった時点でffmpeg側のwrite()がブロックし、
        #   音声処理そのものが一時停止してしまう。専用スレッドで常時読み捨てつつ、
        #   reconnect / underrun 等の重要な行だけを画面に出す。
        _ffmpeg_log_lines = []
        _stop_log_threads = threading.Event()

        def _drain_stream_stderr(proc, tag):
            try:
                for _raw_line in iter(proc.stderr.readline, b''):
                    if _stop_log_threads.is_set():
                        break
                    try:
                        _text = _raw_line.decode('utf-8', errors='replace').rstrip()
                    except Exception:
                        continue
                    if not _text:
                        continue
                    _ffmpeg_log_lines.append(f'[{tag}] {_text}')
                    if len(_ffmpeg_log_lines) > 30:
                        _ffmpeg_log_lines.pop(0)
                    _low = _text.lower()
                    if any(k in _low for k in ('reconnect', 'error', 'severe', 'eof', 'underrun', 'overrun')):
                        print(f"\n   ⚠️ [{tag}] {_text}")
            except Exception:
                pass

        try:
            ffmpeg_proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            _widen_pipe_buffer(ffmpeg_proc.stdout)  # ★ パイプ容量を拡張(耐性の上限を底上げ)
            current_processes['ffmpeg'] = ffmpeg_proc
            threading.Thread(target=_drain_stream_stderr, args=(ffmpeg_proc, 'ffmpeg'), daemon=True).start()

            # ★★★ 本当の事前バッファリング ★★★
            # 今までは ffmpeg と aplay を同時に起動していたため、パイプの中身は
            # 常にほぼ空で「バッファリング中」の表示は実質的な意味を持っていなかった。
            # ここで aplay を起動する前に ffmpeg だけを少し先行させ、拡張した
            # パイプ(最大約1MB≒3秒弱)に音声を貯めてから再生を始めることで、
            # 開始時点から実質的な「貯金」を持った状態にする。
            _PREBUFFER_SECONDS = 4.0 if dsp_mode_active else 2.0
            print(f"⏳ Pre-buffering ({_PREBUFFER_SECONDS:.0f}s)...", end='', flush=True)
            _prebuffer_deadline = time.time() + _PREBUFFER_SECONDS
            _early_fail = False
            while time.time() < _prebuffer_deadline:
                time.sleep(0.2)
                print('.', end='', flush=True)
                if _gui_radio_stop:
                    break
                if ffmpeg_proc.poll() is not None:
                    _early_fail = True
                    break

            if _gui_radio_stop:       # GUIから止める/切り替える依頼(バッファリング中)
                print("\n⏹  Stopping at the GUI's request...")
                _stop_log_threads.set()
                return

            if _early_fail:
                ret = ffmpeg_proc.poll()
                print(f"\n❌ ffmpeg exited (code: {ret})")
                time.sleep(0.2)
                if _ffmpeg_log_lines:
                    for line in _ffmpeg_log_lines[-8:]:
                        print(f"   {line}")
                print(f"\n💡 Check the URL: {url}")
                _stop_log_threads.set()
                return

            aplay_proc  = subprocess.Popen(aplay_cmd,  stdin=ffmpeg_proc.stdout, stderr=subprocess.PIPE)
            current_processes['aplay']  = aplay_proc
            threading.Thread(target=_drain_stream_stderr, args=(aplay_proc, 'aplay'), daemon=True).start()

            print("\n⏳ Checking connection...", end='', flush=True)
            for i in range(20):
                time.sleep(0.5)
                print('.', end='', flush=True)
                if _gui_radio_stop:   # GUIから止める/切り替える依頼(接続確認中)
                    print("\n⏹  Stopping at the GUI's request...")
                    _stop_log_threads.set()
                    return
                ret = ffmpeg_proc.poll()
                if ret is not None:
                    print(f"\n❌ ffmpeg exited (code: {ret})")
                    time.sleep(0.2)  # ドレインスレッドが最後の行を拾うのを待つ
                    if _ffmpeg_log_lines:
                        for line in _ffmpeg_log_lines[-8:]:
                            print(f"   {line}")
                    print(f"\n💡 Check the URL: {url}")
                    _stop_log_threads.set()
                    return


            _fp_now = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
            print(f"\n✅ Connected!")
            print(f"🎵 Playing: {country} {name}")
            print(f"   🏛️  {_fp_now}  |  Air Particle: {_space_label}")
            _ctrl_hint = ("[c]Filter | [x]SI preset | [a]Air layer | [0]Bypass/[1-8]Venue | [u/k/j/m]USB guard | [s]Save | [l]Copy station | [r]Reset | [q]Stop"
                          if SI_AVAILABLE else
                          "[c]Filter | [a]Air layer | [0]Bypass/[1-8]Venue | [u/k/j/m]USB guard | [s]Save | [l]Copy station | [r]Reset | [q]Stop")
            print(f"   {_ctrl_hint}")
            print("=" * 60)

            old_settings = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())

            while ffmpeg_proc.poll() is None and aplay_proc.poll() is None:
                if _gui_radio_stop:   # GUIから止める/切り替える依頼
                    print("\n⏹  Stopping at the GUI's request...")
                    break
                if _gui_radio_restart:   # GUIからのフィルター変更: 端末の [c] と同じく接続し直して反映
                    _gui_radio_restart_clear()
                    print("\n   🔄 [GUI] Reconnecting the radio to apply the filter change...")
                    restart_stream = True
                    break
                if select.select([sys.stdin], [], [], 0.3)[0]:
                    key = sys.stdin.read(1).lower()

                    if key == 'q':
                        print("\n⏹  Stopping...")
                        break

                    elif key in ('u', 'k', 'j', 'm', 'y'):
                        # ★ Toggle / show the USB noise guard (the stream keeps running)
                        _usb_guard_key_action(key)

                    elif key in ('0', '1', '2', '3', '4', '5', '6', '7', '8'):
                        # ★ [0]=DSP bypass, [1]-[8]=switch the DSP venue in place (the stream keeps running)
                        _switch_dsp_venue_from_stream_key(key)

                    elif key in ('c', 'x', 'l', 'r', 'a'):
                        # ── 再起動が必要なキー: ターミナル復元 → ストリーム停止 → 処理 ──
                        termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
                        old_settings = None
                        termios.tcflush(sys.stdin, termios.TCIFLUSH)
                        for _p in (ffmpeg_proc, aplay_proc):
                            try:
                                _p.terminate(); _p.wait(timeout=2)
                            except Exception:
                                try: _p.kill()
                                except Exception: pass

                        if key == 'c':
                            _do_filter_select(station_name=f"{country} {name}".strip())
                            restart_stream = True
                        elif key == 'x' and SI_AVAILABLE:
                            # ── ラジオはon_track_startを通らないため
                            #    current_paramsが未設定の場合がある。
                            #    current_filter_presetに対応するデフォルト値で初期化する。──
                            if _si_instance.current_params is None:
                                try:
                                    from filter_builder import params_from_preset
                                    _fp_to_si = {
                                        'musikverein': 'orchestra',
                                        'piano':       'piano',
                                        'chamber':     'chamber',
                                        'vocal':       'vocal',
                                        'jazz':        'jazz',
                                    }
                                    _si_init_name = _fp_to_si.get(current_filter_preset, 'default')
                                    _si_instance.current_params = params_from_preset(_si_init_name)
                                    print(f"\n  🎛️  SI init: starting with '{_si_init_name}' base preset")
                                except Exception as _e:
                                    print(f"\n  ⚠️ SI init error: {_e}")
                            _si_do_preset_menu()
                            restart_stream = True
                        elif key == 'x' and not SI_AVAILABLE:
                            print("\n  ⚠️ Sonia Intelligence is not available")
                        elif key == 'l':
                            restart_stream = _copy_from_station_menu(station)
                        elif key == 'r':
                            restart_stream = _reset_radio_preset()
                        elif key == 'a':
                            air_particle_layer = not air_particle_layer
                            if musikverein_room_effects and air_particle_layer:
                                _apl_new = 'Kanzai Full (Musikverein + Air Particle)'
                            elif musikverein_room_effects:
                                _apl_new = 'Musikverein room only (Air Particle OFF)'
                            elif air_particle_layer:
                                _apl_new = 'Air Particle only'
                            else:
                                _apl_new = 'OFF'
                            print(f"\n   🌿 Air Particle: {_apl_new}")
                            restart_stream = True

                        if _normal_term is not None:
                            try:
                                termios.tcsetattr(sys.stdin, termios.TCSANOW, _normal_term)
                                termios.tcflush(sys.stdin, termios.TCIFLUSH)
                            except Exception:
                                pass
                        if restart_stream:
                            break
                        else:
                            # キャンセルされた場合はストリームを再起動して聴き続ける
                            restart_stream = True
                            break

                    elif key == 's':
                        # ── [s] ストリーム継続したまま保存 ──
                        termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
                        termios.tcflush(sys.stdin, termios.TCIFLUSH)
                        _save_radio_station_preset(station)
                        termios.tcflush(sys.stdin, termios.TCIFLUSH)
                        tty.setcbreak(sys.stdin.fileno())
                        _fp_now2 = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
                        print(f"\n   🎵 Still playing: {country} {name}")
                        print(f"   🏛️  {_fp_now2}  |  {_ctrl_hint}")

            if not restart_stream and not _gui_radio_stop:
                if ffmpeg_proc.poll() is not None and aplay_proc.poll() is not None:
                    print("\n⚠️  Stream disconnected")
                    if _ffmpeg_log_lines:
                        print("   Recent log:")
                        for line in _ffmpeg_log_lines[-8:]:
                            print(f"   {line}")

        except FileNotFoundError as e:
            print(f"\n❌ Command not found: {e}")
            print("   Install with: sudo apt install ffmpeg alsa-utils")
        except Exception as e:
            print(f"\n❌ Radio playback error: {e}")
            import traceback
            traceback.print_exc()
        finally:
            _stop_log_threads.set()
            # 戻す先は、ffmpeg を起動する前に控えた端末設定(_normal_term)。ffmpeg は起動時に端末の設定を変え、
            # 自分で終了するとき(配信が切れたとき等)は元に戻すので、起動後に控えた old_settings に戻すと raw のまま残ることがある
            _restore_term = _normal_term if _normal_term is not None else old_settings
            if _restore_term is not None:
                try:
                    termios.tcsetattr(sys.stdin, termios.TCSANOW, _restore_term)
                except Exception:
                    pass
            try:
                termios.tcflush(sys.stdin, termios.TCIFLUSH)
            except Exception:
                pass
            cleanup_processes()

            if restart_stream:
                _new_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
                print(f"\n🔄 Settings changed: {_new_label} → restarting stream...")
                time.sleep(0.5)
            else:
                print("📻 Radio playback ended\n")


# ===== ★★★ AirPlay 受信モード ★★★ =====

def _find_loopback_card():
    """snd-aloop のカード番号を返す。見つからない場合は None。
    日本語ロケール（カード N）・英語ロケール（card N）の両方に対応。"""
    try:
        result = subprocess.run(['aplay', '-l'], capture_output=True, text=True)
        for line in result.stdout.splitlines():
            if 'Loopback' in line:
                # 英語: "card 7: Loopback ..."  日本語: "カード 7: Loopback ..."
                m = re.search(r'(?:card|カード)\s+(\d+)', line, re.IGNORECASE)
                if m:
                    return int(m.group(1))
    except Exception:
        pass
    return None


_AIRPLAY_METADATA_PIPE = '/tmp/qji_shairport_metadata'
_feh_proc       = None   # AirPlay カバーアート表示用 feh プロセス（永続インスタンス）
_last_pict_data = b''    # 最後に受信したカバーアートキャッシュ

def _write_shairport_conf(device_name=None, loopback_card=None):
    """shairport-sync 用設定ファイルを生成する（ALSA ループバック出力）。
    S32 / mmap=no が Amanero Combo384 との相性で必要。
    metadata セクションでカバーアートパイプを有効化する。"""
    name = device_name or _AIRPLAY_DEVICE_NAME
    card = loopback_card if loopback_card is not None else 7
    conf = (
        '// shairport-sync configuration for Qji AirPlay receiver\n\n'
        'general = {\n'
        f'  name = "{name}";\n'
        '  ignore_volume_control = "yes";\n'
        '};\n\n'
        'alsa = {\n'
        f'  output_device = "hw:{card},0";\n'
        '  output_format = "S32";\n'
        '  mmap = "no";\n'
        # mixer_control_name を完全に省略し、CTL アクセスを無効化する。
        # Loopback デバイスはミキサーを持たないため、空文字や省略でも
        # CTL を開こうとして Invalid CTL エラーが発生する。
        # use_hardware_mute_if_available = "no" でこれを防ぐ。
        '  use_hardware_mute_if_available = "no";\n'
        '};\n\n'
        'metadata = {\n'
        '  enabled = "yes";\n'
        '  include_cover_art = "yes";\n'
        f'  pipe_name = "{_AIRPLAY_METADATA_PIPE}";\n'
        '};\n'
    )
    os.makedirs(os.path.dirname(_SHAIRPORT_CONF_PATH), exist_ok=True)
    with open(_SHAIRPORT_CONF_PATH, 'w') as _f:
        _f.write(conf)
    # メタデータパイプが存在しなければ作成（named pipe）
    if not os.path.exists(_AIRPLAY_METADATA_PIPE):
        try:
            os.mkfifo(_AIRPLAY_METADATA_PIPE)
        except OSError:
            pass  # すでに存在する場合など


def _airplay_show_cover(image_data: bytes, title: str, artist: str, album: str):
    """
    カバーアートを表示する。
    - caption:@file で文字幅に関わらず自動フィット
    - feh --auto-reload 2 で永続インスタンス管理（ユーザーが閉じたときのみ再起動）
    """
    global _feh_proc, _last_pict_data

    cover_dir    = '/tmp/qji_airplay_covers'
    orig_path    = os.path.join(cover_dir, 'original_cover.jpg')
    final_path   = os.path.join(cover_dir, 'current_cover.jpg')
    text_bar     = os.path.join(cover_dir, 'text_bar.png')
    caption_file = os.path.join(cover_dir, 'caption.txt')
    tmp_path     = os.path.join(cover_dir, 'tmp_cover.jpg')
    os.makedirs(cover_dir, exist_ok=True)

    try:
        with open(orig_path, 'wb') as _f:
            _f.write(image_data)

        # ── テキスト合成（ImageMagick） ──────────────────────────────────
        if shutil.which('convert') and shutil.which('identify'):
            try:
                id_out = subprocess.run(
                    ['identify', '-format', '%w %h', orig_path],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip().split()
                img_w, img_h = int(id_out[0]), int(id_out[1])
                text_h = max(img_h // 4, 90)   # 3行分の余裕（25%）
                font   = _find_japanese_font()

                # ── フォントサイズを「文字数×幅」と「行高さ」の両方から計算 ──
                # 最も長い行が画像幅(85%)に収まるよう上限を設ける
                max_chars = max(len(title or ''), len(artist or ''),
                                len(album or ''), 10)
                sz_by_width  = int(img_w * 0.85 / (max_chars * 0.58))
                sz_by_height = max(img_h // 28, 12)
                font_sz = max(min(sz_by_width, sz_by_height, 44), 10)

                # 3行を text_h 内に均等配置（gravity South 基準）
                # 下から: album → artist → title の順
                pad  = max(font_sz // 2, 8)
                y_al = pad                       # album  （最下）
                y_ar = pad + font_sz + pad // 2  # artist （中）
                y_ti = pad + (font_sz + pad // 2) * 2  # title（最上）

                tmp_path = os.path.join(cover_dir, 'tmp_cover.jpg')
                cmd = [
                    'convert', orig_path,
                    '-gravity',    'South',
                    '-background', 'black',
                    '-splice',     f'0x{text_h}',
                    '-font',       font,
                    '-fill',       'white',
                    '-pointsize',  str(font_sz),
                ]
                if title:
                    cmd += ['-annotate', f'+0+{y_ti}', title]
                if artist:
                    cmd += ['-annotate', f'+0+{y_ar}', artist]
                if album:
                    cmd += ['-annotate', f'+0+{y_al}', album]
                cmd.append(tmp_path)

                r = subprocess.run(cmd, capture_output=True, timeout=15)
                if r.returncode != 0:
                    _airplay_log(f'annotate error: {r.stderr.decode()[:300]}')

                if os.path.isfile(tmp_path):
                    os.replace(tmp_path, final_path)
                else:
                    shutil.copy2(orig_path, final_path)
            except Exception as _e:
                _airplay_log(f'text compose error: {_e}')
                shutil.copy2(orig_path, final_path)
        else:
            shutil.copy2(orig_path, final_path)

        _airplay_log(f'show_cover: {len(image_data)}B written → {final_path}')

        # ── feh 表示（永続インスタンス） ────────────────────────────────
        env = dict(os.environ)
        env.setdefault('DISPLAY', ':0')

        if _feh_proc is not None and _feh_proc.poll() is None:
            # feh 生存中 → ファイルを書き換えるだけで --auto-reload が更新する
            _airplay_log('feh alive — auto-reload will refresh')
            return

        # feh 死亡（初回 or ユーザーが閉じた）→ 再起動
        subprocess.run(['pkill', '-f', 'feh.*current_cover'], capture_output=True)
        time.sleep(0.1)
        _airplay_log('launching feh --auto-reload 2')
        _feh_proc = subprocess.Popen(
            ['feh', '--fullscreen', '--auto-zoom', '--borderless',
             '--no-menus', '--auto-reload', '2',
             '--title', 'Now Playing', final_path],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    except Exception as _e:
        _airplay_log(f'show_cover exception: {_e}')


_AIRPLAY_COVER_LOG = '/tmp/qji_airplay_cover.log'


def _airplay_log(msg: str):
    """カバーアートポーラー専用デバッグログ（/tmp/qji_airplay_cover.log）。"""
    try:
        ts = time.strftime('%H:%M:%S')
        with open(_AIRPLAY_COVER_LOG, 'a', encoding='utf-8') as _lf:
            _lf.write(f'[{ts}] {msg}\n')
    except Exception:
        pass


def _airplay_metadata_poller(stop_event):
    """
    shairport-sync のメタデータパイプを読み続け、カバーアートを feh で表示する。
    shairport-sync はパイプに XML アイテムのストリームを書き込む:
      <item><type>core</type><code>minm</code><length>N</length><data encoding="base64">...</data></item>
      <item><type>core</type><code>asar</code>...  ← artist
      <item><type>core</type><code>asal</code>...  ← album
      <item><type>ssnc</type><code>PICT</code>...  ← cover art (very large)

    バグ修正点:
      - buf.find(b'</item>') を start から検索（先頭の残骸 </item> を踏まない）
      - <item> より前のゴミバイトを都度 trim してバッファ肥大を防ぐ
      - ライター未接続の即時 EOF をカウントで判定し busy-loop 回避
      - デバッグログを /tmp/qji_airplay_cover.log に記録
    """
    import base64
    import xml.etree.ElementTree as ET
    import select as _sel

    _title        = ''
    _artist       = ''
    _album        = ''
    global _feh_proc, _last_pict_data
    pipe_path     = _AIRPLAY_METADATA_PIPE
    buf           = b''

    # ── 起動時に古いログを消去して新規作成 ─────────────────────────────
    try:
        with open(_AIRPLAY_COVER_LOG, 'w', encoding='utf-8') as _lf:
            _lf.write(f'[{time.strftime("%H:%M:%S")}] === AirPlay cover poller started ===\n')
            _lf.write(f'[{time.strftime("%H:%M:%S")}] pipe={pipe_path}\n')
    except Exception:
        pass

    # ── ヘルパー ────────────────────────────────────────────────────────
    def _decode_data(item_el):
        """<data encoding="base64">...</data> からバイナリを取得。"""
        data_el = item_el.find('data')
        if data_el is None or data_el.text is None:
            return b''
        enc = data_el.get('encoding', '')
        raw = data_el.text.strip()
        if enc == 'base64':
            try:
                return base64.b64decode(raw)
            except Exception as _e:
                _airplay_log(f'base64 decode error: {_e}')
                return b''
        return raw.encode('utf-8', errors='replace')

    def _decode_text(item_el):
        return _decode_data(item_el).decode('utf-8', errors='replace').strip()

    # ── メインループ ────────────────────────────────────────────────────
    while not stop_event.is_set():
        if not os.path.exists(pipe_path):
            _airplay_log(f'pipe not found: {pipe_path}  — waiting...')
            time.sleep(2.0)
            continue

        try:
            _airplay_log('opening pipe...')
            fd = os.open(pipe_path, os.O_RDONLY | os.O_NONBLOCK)
            _airplay_log('pipe fd opened OK')

            with os.fdopen(fd, 'rb', buffering=0) as pipe:
                empty_streak = 0   # 連続空読み取りカウント

                while not stop_event.is_set():
                    ready, _, _ = _sel.select([pipe], [], [], 1.0)
                    if stop_event.is_set():
                        break
                    if not ready:
                        # タイムアウト — ライターがまだ接続待ち or 無音中
                        empty_streak = 0   # selectタイムアウトはEOFではない
                        continue

                    chunk = pipe.read(65536)
                    if not chunk:
                        # select が ready を返したのに空 → ライターなし(EOF)
                        empty_streak += 1
                        if empty_streak >= 3:
                            _airplay_log('pipe EOF (no writer) — reopening in 2s')
                            break
                        time.sleep(0.2)
                        continue

                    empty_streak = 0
                    buf += chunk
                    _airplay_log(f'recv {len(chunk)}B  buf={len(buf)}B')

                    # ── <item>…</item> を buf から切り出してパース ──────
                    while True:
                        start = buf.find(b'<item>')
                        if start == -1:
                            buf = b''          # <item> なし — バッファを空に
                            break
                        if start > 0:
                            buf = buf[start:]  # <item> 前のゴミを捨てる
                            start = 0

                        # </item> を <item> より後ろから検索（★バグ修正）
                        end = buf.find(b'</item>', start)
                        if end == -1:
                            break              # まだ末尾が来ていない — 次の read を待つ

                        xml_bytes = buf[start: end + 7]   # "</item>" = 7文字
                        buf       = buf[end + 7:]

                        try:
                            item = ET.fromstring(xml_bytes)
                        except ET.ParseError as _e:
                            _airplay_log(f'XML parse error: {_e}')
                            continue

                        # shairport-sync は type/code を HEX 文字列で送る
                        # 例: 'minm' → '6d696e6d', 'PICT' → '50494354'
                        def _h(s):
                            try: return bytes.fromhex(s).decode('ascii')
                            except Exception: return s

                        itype = _h(item.findtext('type') or '')
                        code  = _h(item.findtext('code') or '')
                        _airplay_log(f'item: type={itype!r}  code={code!r}')

                        if code == 'minm':
                            _title  = _decode_text(item)
                            _airplay_log(f'  → title  = {_title!r}')
                        elif code == 'asar':
                            _artist = _decode_text(item)
                            _airplay_log(f'  → artist = {_artist!r}')
                        elif code == 'asal':
                            _album  = _decode_text(item)
                            _airplay_log(f'  → album  = {_album!r}')
                        elif code == 'PICT':
                            pic = _decode_data(item)
                            _airplay_log(f'  → PICT   = {len(pic)} bytes')
                            if pic:
                                _last_pict_data = pic   # キャッシュ
                                threading.Thread(
                                    target=_airplay_show_cover,
                                    args=(pic, _title, _artist, _album),
                                    daemon=True,
                                    name='airplay-show-cover',
                                ).start()
                        elif code == 'mden':
                            # メタデータ終端: PICT なし（同一アルバム）かつ
                            # feh が死んでいれば キャッシュ画像で再表示
                            if _last_pict_data and (
                                _feh_proc is None or _feh_proc.poll() is not None
                            ):
                                _airplay_log('mden: feh dead — re-showing cached cover')
                                threading.Thread(
                                    target=_airplay_show_cover,
                                    args=(_last_pict_data, _title, _artist, _album),
                                    daemon=True,
                                    name='airplay-show-cover',
                                ).start()

        except OSError as _e:
            _airplay_log(f'OSError: {_e}')
        except Exception as _e:
            _airplay_log(f'Exception: {type(_e).__name__}: {_e}')

        if not stop_event.is_set():
            time.sleep(2.0)   # 再オープン待ち

    _airplay_log('poller stopped')
    subprocess.run(['pkill', '-f', 'feh.*current_cover'], capture_output=True)


def _stop_system_shairport_service(report=False):
    """Stops the OS-side shairport-sync service (the systemd service installed by apt, which holds port 5000) only when it is running.
    It used to call `sudo systemctl stop` every time even when the service was not running, so depending on the sudo setup (a no-password setup, or
    a machine with no recent sudo use) the password was asked every time. Now it asks only when necessary, in this order:
      1) The service is stopped -> sudo is not used (no password prompt)
      2) It is running -> first stop it with `sudo -n` (no password prompt). Machines that need no password / already have it cached finish here
      3) A password is needed -> when started from the GUI, report the reason and abort instead of waiting in the terminal (when report=True).
         When started from the keyboard, ask for the sudo password as before (and explain how to set it up just once)
    Returns True if it was stopped (or did not need stopping), False if started from the GUI and it could not be stopped."""
    try:
        _active = subprocess.run(['systemctl', 'is-active', '--quiet', 'shairport-sync'],
                                 capture_output=True, timeout=5).returncode == 0
    except Exception:
        _active = True            # 調べられないときは、従来どおり止めにいく
    if not _active:
        return True
    try:
        if subprocess.run(['sudo', '-n', 'systemctl', 'stop', 'shairport-sync'],
                          capture_output=True, timeout=10).returncode == 0:
            return True
    except Exception:
        pass
    if _gui_receiver_auto:
        if report:
            _gui_receiver_fail('The OS shairport-sync service is running, and stopping it needs your sudo password. '
                               'Run "sudo systemctl disable --now shairport-sync" once in a terminal (no password needed after that)')
        return False
    print('\n   💡 The OS shairport-sync service is running, so stopping it needs your sudo password.')
    print('      Qji starts its own shairport-sync. If you only use AirPlay through Qji, run the following once,')
    print('      and you will not be asked for the password again:  sudo systemctl disable --now shairport-sync')
    subprocess.run(['sudo', 'systemctl', 'stop', 'shairport-sync'], capture_output=True)
    return True


def _stop_shairport_all(report=False):
    """Stops every shairport-sync instance, including the systemd service.
    With report=True (at AirPlay start), returns False if started from the GUI and it could not be stopped (the reason is shown in the GUI)."""
    _ok = _stop_system_shairport_service(report)
    if not _ok and report:
        return False              # 開始時にOSのサービスを止められない: 続けても使えないので中止(再起動中の呼び出しは、自分の shairport-sync を止めるために続ける)
    subprocess.run(['systemctl', '--user', 'stop', 'shairport-sync'],
                   capture_output=True)
    # プロセスを直接 kill
    subprocess.run(['pkill', '-f', 'shairport-sync'], capture_output=True)
    time.sleep(1.5)   # ポート 5000 の解放を待つ
    return True


# ===== ★★★ AirPlay 音場メモリー([m]) / 音場プリセット([e]) ★★★ =====
# AirPlayは「曲」を持たないため、[e]→[m] の曲/アルバム記憶は使えない。
# かわりに AirPlay 中の [m] で、いまの音場設定に名前(jazz 等)を付けて保存/呼び出し/削除する。
# 保存するもの: [c] フィルター / [a] Air Particle・[h] 楽友協会 / DSP音場[1]〜[8] /
#               [x] SIのEQ / [e] 音場プリセット(楽器・声楽・揺らぎ・音量連動)
_AIRPLAY_FIELDS_PATH = os.path.expanduser('~/qji_airplay_fields.json')
_APF_NAME_MAX = 30
_airplay_active = False        # AirPlay受信ループの動作中(GUI補助アプリ用)
_gui_airplay_restart = False   # GUIからの呼び出し後に、AirPlayループへ再起動を依頼する


def _apf_load():
    """Returns the saved named sound-field settings {name: settings dict} (in saved order). If the file is corrupt it is set aside and we start empty."""
    try:
        with open(_AIRPLAY_FIELDS_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get('presets'), dict):
            return {str(k): v for k, v in d['presets'].items() if isinstance(v, dict)}
    except FileNotFoundError:
        return {}
    except Exception:
        try:
            os.replace(_AIRPLAY_FIELDS_PATH,
                       _AIRPLAY_FIELDS_PATH + time.strftime('.broken-%Y%m%d-%H%M%S'))
        except Exception:
            pass
    return {}


def _apf_save(presets):
    try:
        tmp = _AIRPLAY_FIELDS_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'version': 1, 'presets': presets}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _AIRPLAY_FIELDS_PATH)
        return True
    except Exception:
        return False


def _airplay_ensure_si_params(force=False):
    """AirPlay has no per-track SI settings, so plain SI parameters are prepared from the filter name.
    With force=True they are rebuilt so that the previous local track's EQ is not carried over."""
    if not (SI_AVAILABLE and _si_instance):
        return None
    if force or _si_instance.current_params is None:
        try:
            from filter_builder import params_from_preset
            _map = {'musikverein': 'orchestra', 'piano': 'piano',
                    'chamber': 'chamber', 'vocal': 'vocal', 'jazz': 'jazz'}
            _si_instance.current_params = params_from_preset(
                _map.get(current_filter_preset, 'default'))
        except Exception as _e:
            print(f'\n  ⚠️ SI init error: {_e}')
    return _si_instance.current_params


def _apf_capture(si):
    """Collects the current sound-field settings into a dict."""
    rec = {'saved': time.strftime('%Y-%m-%d'),
           'filter_preset': current_filter_preset,
           'air_particle': bool(air_particle_layer),
           'room_effects': bool(musikverein_room_effects),
           'venue': (str(current_dsp_venue)
                     if dsp_mode_active and str(current_dsp_venue) in tuple('12345678') else None),
           'si_eq': {}, 'field': None}
    p = getattr(si, 'current_params', None) if si else None
    try:
        rec['si_eq'] = {b: round(float(v), 2)
                        for b, v in (getattr(p, 'eq', None) or {}).items()
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) > 0.01}
    except Exception:
        rec['si_eq'] = {}
    if _qjifield is not None and hasattr(_qjifield, 'snapshot'):
        try:
            rec['field'] = _qjifield.snapshot()
        except Exception:
            rec['field'] = None
    return rec


def _apf_summary(rec):
    parts = [FILTER_PRESET_LABELS.get(rec.get('filter_preset'), str(rec.get('filter_preset', '?')))]
    v = rec.get('venue')
    if v:
        parts.append(DSP_VENUE_LABELS.get(str(v), f'V{v}'))
    f = rec.get('field')
    if f is not None and _qjifield is not None and hasattr(_qjifield, 'snapshot_label'):
        try:
            parts.append('🎛 ' + _qjifield.snapshot_label(f))
        except Exception:
            pass
    n = len(rec.get('si_eq') or {})
    if n:
        parts.append(f'SI-EQ {n} bands')
    return ' / '.join(parts)


def _apf_apply(rec, si):
    """Restores the saved settings to the current state (the filter rebuild takes effect with the restart that follows)."""
    global current_filter_preset, air_particle_layer, musikverein_room_effects
    fp = rec.get('filter_preset')
    if fp in _FILTER_PRESET_MAP:
        current_filter_preset = fp
    else:
        print(f'   ⚠️ Filter "{fp}" does not exist in this Qji (the filter is left unchanged)')
    if 'air_particle' in rec:
        air_particle_layer = bool(rec['air_particle'])
    if 'room_effects' in rec:
        musikverein_room_effects = bool(rec['room_effects'])
    v = rec.get('venue')
    if v and str(v) in tuple('12345678'):
        if not dsp_mode_active:
            print('   ⚠️ Not in DSP mode, so the DSP sound-field switch was skipped')
        elif str(current_dsp_venue) != str(v):
            if _switch_dsp_venue_from_stream_key(str(v)) is False:
                print(f'   ⚠️ Failed to switch to DSP sound field V{v}')
    p = _airplay_ensure_si_params()
    if p is not None:
        try:
            p.eq = dict(rec.get('si_eq') or {})
        except Exception as _e:
            print(f'   ⚠️ Could not restore the SI EQ: {_e}')
    f = rec.get('field')
    if f is not None and _qjifield is not None and hasattr(_qjifield, 'apply_snapshot'):
        try:
            _qjifield.apply_snapshot(f)
        except Exception as _e:
            print(f'   ⚠️ Could not restore the sound-field preset: {_e}')


def _apf_readline(prompt):
    """_si_readline returns to raw mode when it ends, so switch back to AirPlay's cbreak mode."""
    try:
        return _si_readline(prompt)
    finally:
        try:
            tty.setcbreak(sys.stdin.fileno())
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
        except Exception:
            pass


def _airplay_field_memory_menu():
    """AirPlay [m]: save / recall / delete a named sound-field setting.
    Returns: True = a setting was recalled, so the stream (filter) must be restarted"""
    si = _si_instance if SI_AVAILABLE else None
    presets = _apf_load()
    names = list(presets.keys())
    print('\n┌─ 💾 AirPlay sound-field memory ──────────────────────────')
    if names:
        for i, n in enumerate(names, 1):
            print(f'│ {i:2d}. {n}   {_apf_summary(presets[n])}')
    else:
        print('│ (no saved sound-field settings yet)')
    print(f'├ Current settings: {_apf_summary(_apf_capture(si))}')
    print('│ [s] save with a name  [number] recall  [d+number] delete  [Enter] cancel')
    print('└────────────────────────────────────────────────')
    ans = _apf_readline('  Choose -> ').strip().lower().replace(' ', '')
    if not ans:
        print('   (cancelled)')
        return False

    if ans == 's':
        name = ''.join(ch for ch in _apf_readline('  Name (e.g. jazz) -> ') if ch.isprintable()).strip()
        if not name:
            print('   (cancelled)')
            return False
        name = name[:_APF_NAME_MAX]
        if name in presets:
            if _apf_readline(f'  "{name}" already exists. Overwrite? (y / Enter = no) -> ').strip().lower() != 'y':
                print('   (cancelled)')
                return False
        presets[name] = _apf_capture(si)
        if _apf_save(presets):
            print(f'   💾 Saved as "{name}": {_apf_summary(presets[name])}')
        else:
            print('   ⚠️ Failed to save')
        return False

    if ans.startswith('d') and ans[1:].isdigit():
        idx = int(ans[1:]) - 1
        if not (0 <= idx < len(names)):
            print('   Invalid number')
            return False
        n = names[idx]
        if _apf_readline(f'  Delete "{n}"? (y / Enter = no) -> ').strip().lower() != 'y':
            print('   (cancelled)')
            return False
        presets.pop(n, None)
        print(f'   🗑 Deleted "{n}"' if _apf_save(presets) else '   ⚠️ Failed to save the deletion')
        return False

    if ans.isdigit():
        idx = int(ans) - 1
        if not (0 <= idx < len(names)):
            print('   Invalid number')
            return False
        n = names[idx]
        _apf_apply(presets[n], si)
        print(f'   ✅ Recalled "{n}": {_apf_summary(presets[n])}')
        return True

    print('   (not found)')
    return False


# ── AirPlay 用ファイアウォール(ufw)の案内 ────────────────────────────────
# ufw が有効だと、AirPlay の接続・ジャケット(TCP 5000)は通るのに、音そのもの(UDP 6000〜6011)が
# 遮断されて無音になることがある。iPhone/Mac は音を IPv6 リンクローカル(fe80::)で送ることが多く、
# IPv4 だけ許可していても落ちる。起動時に ufw を調べ、足りないルールを案内する(設定は変更しない)。
_FW_LANG = 'en'    # 日本語版は 'ja' / 英語版(qji_en.py)は 'en'
_FW_OFF_MARK = os.path.expanduser('~/.config/qji_ufw_airplay_notice_off')


def _ufw_is_active():
    """ufw が有効なら True。ufw が無い・無効なら False(root 権限は不要)"""
    enabled = None
    try:
        with open('/etc/ufw/ufw.conf', 'r') as _f:
            for _ln in _f:
                _s = _ln.strip()
                if _s.startswith('ENABLED='):
                    enabled = _s.split('=', 1)[1].strip().strip('"\'').lower() == 'yes'
    except OSError:
        pass
    if enabled is False:
        return False
    try:
        return subprocess.run(['systemctl', 'is-active', '--quiet', 'ufw'],
                              capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


def _ufw_lan_networks():
    """このPCのLAN(IPv4)のネットワークを返す。例: ['192.168.11.0/24']。docker/仮想ブリッジ等は除く"""
    import ipaddress
    nets = []
    try:
        out = subprocess.run(['ip', '-4', '-o', 'addr', 'show', 'scope', 'global'],
                             capture_output=True, text=True, timeout=5).stdout
        for _ln in out.splitlines():
            _m = re.match(r'^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+/\d+)', _ln)
            if not _m or _m.group(1).startswith(('docker', 'br-', 'veth', 'virbr', 'lxc', 'tailscale', 'tun', 'wg')):
                continue
            _n = str(ipaddress.ip_interface(_m.group(2)).network)
            if _n not in nets:
                nets.append(_n)
    except Exception:
        pass
    return nets


def _ufw_read_status():
    """`ufw status` の出力を返す。読めなければ None(root でなく、パスワード無しの sudo も使えない場合)"""
    cmds = [['ufw', 'status']] if os.geteuid() == 0 else [['sudo', '-n', 'ufw', 'status']]
    for _c in cmds:
        try:
            _r = subprocess.run(_c, capture_output=True, text=True, timeout=8, env=dict(os.environ, LC_ALL='C'))
            if _r.returncode == 0 and _r.stdout.strip():
                return _r.stdout
        except Exception:
            pass
    return None


def _ufw_parse_rules(text):
    """`ufw status` の ALLOW 行を [(proto, lo, hi, from, v6)] に直す。proto は ''(両方)/'tcp'/'udp'。To が Anywhere なら全ポート"""
    rules = []
    for _ln in text.splitlines():
        _m = re.match(r'^(\S+)(?:\s+\(v6\))?\s+ALLOW(?:\s+IN)?\s+(.*?)\s*$', _ln.strip())
        if not _m:
            continue
        _to, _frm = _m.group(1), _m.group(2)
        _toks = _frm.split()
        _src = _toks[0] if _toks else 'Anywhere'
        _v6 = ('(v6)' in _ln) or (':' in _src)
        if _to == 'Anywhere':
            rules.append(('', 1, 65535, _src, _v6))
            continue
        _spec, _, _proto = _to.partition('/')
        if _proto not in ('', 'tcp', 'udp'):
            continue
        for _part in _spec.split(','):
            _a, _, _b = _part.partition(':')
            if _a.isdigit() and (_b == '' or _b.isdigit()):
                rules.append((_proto, int(_a), int(_b or _a), _src, _v6))
    return rules


def _ufw_covers(rules, proto, lo, hi, net):
    """proto/ポート lo〜hi を、送信元 net(例 '192.168.11.0/24' / 'fe80::/10')から受け付けるルールがあるか"""
    import ipaddress
    want = ipaddress.ip_network(net, strict=False)
    for _p, _lo, _hi, _src, _v6 in rules:
        if _p not in ('', proto) or not (_lo <= lo and hi <= _hi):
            continue
        if _v6 != (want.version == 6):
            continue
        if _src == 'Anywhere':
            return True
        try:
            if ipaddress.ip_network(_src, strict=False).overlaps(want):
                return True
        except ValueError:
            continue
    return False


def _airplay_firewall_notice():
    """AirPlay 起動前に、ufw が有効で、必要なルールが足りない(または確認できない)ときだけ案内を出す。
    ルールは変更しない。「今後表示しない」を選ぶと ~/.config/qji_ufw_airplay_notice_off を作る。"""
    try:
        if os.path.exists(_FW_OFF_MARK) or not _ufw_is_active():
            return
        lan = _ufw_lan_networks() or ['192.168.0.0/16']
        need = []     # (送信元, proto, コマンド用ポート, 確認用lo, 確認用hi)。UDPは shairport-sync の実際の範囲 6001〜6011 を確認し、案内は 6000:6011
        for _n in lan + ['fe80::/10']:
            need.append((_n, 'tcp', '5000', 5000, 5000))
            need.append((_n, 'udp', '6000:6011', 6001, 6011))
        status = _ufw_read_status()
        verified = status is not None
        if verified:
            rules = _ufw_parse_rules(status)
            need = [x for x in need if not _ufw_covers(rules, x[1], x[3], x[4], x[0])]
            if not need:
                return          # 必要なルールはそろっている
        cmds = [f'sudo ufw allow from {n} to any port {ports} proto {pr}' for n, pr, ports, _lo, _hi in need]
        ja = _FW_LANG == 'ja'
        print()
        print('⚠️  ' + ('ファイアウォール(ufw)が有効です。AirPlay の音(UDP)が遮断されると、接続とジャケットは出るのに無音になります。'
                          if ja else 'The firewall (ufw) is active. If AirPlay audio (UDP) is blocked, the connection and cover art work but there is no sound.'))
        if verified:
            print('   ' + ('次のルールが足りません。ターミナルで実行してください(同じLAN内だけを許可します):'
                            if ja else 'These rules are missing. Run them in a terminal (they allow your local network only):'))
        else:
            print('   ' + ('ルールを自動で確認できませんでした。未設定なら、ターミナルで実行してください(同じLAN内だけを許可します):'
                            if ja else 'Could not check the rules automatically. If not set yet, run these in a terminal (local network only):'))
        for _c in cmds:
            print('     ' + _c)
        print('   ' + ('※ fe80::/10 は IPv6 のLAN内です。iPhone/Mac は音をこちらで送ることが多く、これが無いと無音になります(IPv6 を無効にしている場合は不要)。'
                        if ja else '* fe80::/10 is your IPv6 local network. iPhone/Mac often send audio over it; without this rule you get silence (not needed if IPv6 is disabled).'))
        print('   ' + ('機器が見つからないときは `sudo ufw allow 5353/udp` も試してください。'
                        if ja else 'If the receiver is not found, also try `sudo ufw allow 5353/udp`.'))
        try:
            _ans = _recv_input('   ' + ('[Enter] Continue / [s] Already set up, do not show this notice again: '
                                  if ja else '[Enter] continue / [s] already configured, do not show this again: ')).strip().lower()
        except (EOFError, KeyboardInterrupt):
            _ans = ''
        if _ans == 's':
            os.makedirs(os.path.dirname(_FW_OFF_MARK), exist_ok=True)
            open(_FW_OFF_MARK, 'w').close()
    except Exception as _e:      # 案内の失敗で AirPlay を止めない
        _airplay_log(f'firewall notice error: {_e}')


def play_airplay_stream():
    """
    shairport-sync (ALSA loopback) → ffmpeg (Musikverein 等フィルター) → aplay
    snd-aloop 経由で Qji フィルターチェーンをフル適用する。

    ── キー操作 ──
      [c] フィルター変更  [h] 楽友協会  [a] Air Particle
      [x] SI プリセット   [+/-] 音量    [q] 停止
      [e] Sound-field presets (instrument / vocal / wobble / volume-linked)
      [m] Sound-field memory (save / recall / delete by name; the [c] filter etc. are saved too)
    """
    global stop_playback, current_processes
    global tinnitus_reduction_mode, musikverein_room_effects, air_particle_layer
    global current_filter_preset, CURRENT_VOLUME, musikverein_echo_mode
    global _airplay_active, _gui_airplay_restart   # ★ GUI補助アプリ連携用
    global _gui_receiver_stop, _gui_receiver_name

    # ── shairport-sync 確認 ───────────────────────────────────────────────
    if subprocess.run(['which', 'shairport-sync'], capture_output=True).returncode != 0:
        print('\n❌ shairport-sync not found.')
        _gui_receiver_fail('shairport-sync not found (sudo apt install shairport-sync)')
        _recv_input('   [Press Enter to return to menu...]')
        return

    # ── avahi-daemon 確認 ─────────────────────────────────────────────────
    if subprocess.run(['systemctl', 'is-active', '--quiet', 'avahi-daemon'],
                      capture_output=True).returncode != 0:
        print('\n⚠️  avahi-daemon is not running.')
        print('   sudo systemctl start avahi-daemon')
        if _recv_input('   Continue anyway? [y/N]: ', 'n').strip().lower() != 'y':
            _gui_receiver_fail('avahi-daemon is not running (run: sudo systemctl start avahi-daemon)')
            return

    # ── ファイアウォール(ufw)の案内(有効で、必要なルールが足りない/確認できないときだけ) ──
    _airplay_firewall_notice()

    # ── ALSA ループバック確認 ─────────────────────────────────────────────
    loopback_card = _find_loopback_card()
    if loopback_card is None:
        print('\n❌ ALSA loopback device not found.')
        print('   Run: sudo modprobe snd-aloop  then try again.')
        print('   To persist: add snd-aloop to /etc/modules')
        _gui_receiver_fail('ALSA loopback not found (sudo modprobe snd-aloop)')
        _recv_input('   [Press Enter to return to menu...]')
        return
    loopback_play = f'hw:{loopback_card},0'   # shairport-sync 出力先
    loopback_cap  = f'hw:{loopback_card},1'   # ffmpeg 入力元

    # ── systemd サービス版を含め全インスタンスを停止 ─────────────────────
    print('\n🔄 Stopping existing shairport-sync (including systemd)...')
    if not _stop_shairport_all(report=True):
        return

    # ポート 5000 が解放されたか確認
    import socket
    for _retry in range(5):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as _s:
            _s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if _s.connect_ex(('127.0.0.1', 5000)) != 0:
                break
        print(f'   Waiting for port 5000 to be free... ({_retry+1}/5)')
        time.sleep(1.0)

    # ── デバイス名 ────────────────────────────────────────────────────────
    print(f'\n📡 AirPlay receiver name (default: {_AIRPLAY_DEVICE_NAME})')
    custom_name = _recv_input('   Name (Enter to keep default): ').strip()
    device_name = custom_name if custom_name else _AIRPLAY_DEVICE_NAME
    _gui_receiver_name = device_name
    _write_shairport_conf(device_name, loopback_card=loopback_card)

    # ★ AirPlayは「曲」を持たない: 直前のローカル曲との紐づけと、持ち越しのSI-EQ/音場プリセットをリセット
    try:
        if _qjifield is not None and hasattr(_qjifield, 'detach_track'):
            _qjifield.detach_track(reset=True)
            if dsp_mode_active and current_dsp_venue:
                _qjifield.set_venue(current_dsp_venue)
        _airplay_ensure_si_params(force=True)
    except Exception as _e:
        print(f'   ⚠️ Sound-field initialization error: {_e}')

    restart_stream  = True
    _keep_shairport = False   # フィルター変更時 True → shairport-sync の接続を維持

    shairport_proc = None   # while ループをまたいで保持（フィルター変更時に再利用）

    # ── カバーアート ポーラースレッド起動 ────────────────────────────────
    _cover_stop   = threading.Event()
    _cover_thread = threading.Thread(
        target=_airplay_metadata_poller,
        args=(_cover_stop,),
        daemon=True,
        name='airplay-cover-poller',
    )
    _cover_thread.start()

    _airplay_active = True   # ★ GUI補助アプリ用: AirPlay受信ループの動作中を示す
    try:
        while restart_stream:
            restart_stream = False
            _keep_shairport = False   # ループ先頭でリセット
            stop_playback  = False
            cleanup_processes()

            # ── フィルターチェーン構築 ────────────────────────────────────
            gain_db         = GAIN_PRESETS.get(current_gain_preset, 0.0)
            loudness_filter = 'loudnorm=I=-16:TP=-2.0:LRA=11,' if loudness_normalization else ''
            eq_filter       = get_equalizer_ffmpeg_filter()
            eq_part         = f'{eq_filter},' if eq_filter else ''
            # ★ SIのEQ([x])と音場プリセットの楽器EQ([e])を合成(ローカル再生と同じ方式)
            if SI_AVAILABLE and _si_instance and _si_instance.current_params:
                try:
                    _ap_eq_src = (_qjifield.params_with_scene(_si_instance.current_params)
                                  if _qjifield is not None else _si_instance.current_params)
                    _ap_eq_str = _si_get_eq_filters(_ap_eq_src)
                except Exception as _e:
                    print(f'   ⚠️ SI EQ merge error: {_e}')
                    _ap_eq_str = ''
                if _ap_eq_str:
                    eq_part = eq_part + _ap_eq_str + ','
            _fp_label       = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)

            if musikverein_room_effects and air_particle_layer:
                _space_label = 'Kanzai Full'
            elif musikverein_room_effects:
                _space_label = 'Musikverein room only'
            elif air_particle_layer:
                _space_label = 'Air Particle only'
            else:
                _space_label = 'OFF'

            filter_args = _build_audio_filter_args(
                gain_db, tinnitus_reduction_mode, musikverein_room_effects,
                loudness_filter, eq_part, CURRENT_VOLUME, air_particle_layer,
                echo_mode=musikverein_echo_mode,
            )
            output_sample_rate = str(upsampling_target_rate) if upsampling_target_rate > 0 else ('48000' if dsp_mode_active else '44100')  # ★ DSPモード時は48000Hzに揃える（Loopback→CamillaDSPとレート一致）

            # ★★★ ピークモニターGUI用ログ出力: AirPlay再生でも有効化 ★★★
            _airplay_declip_log_path = f'/tmp/qji_declip_{os.getpid()}.log'
            try:
                if os.path.exists(_airplay_declip_log_path):
                    os.remove(_airplay_declip_log_path)
            except Exception:
                pass
            filter_args = _wrap_filter_args_with_declip_monitor(filter_args, _airplay_declip_log_path)

            # ── arecord → ffmpeg → aplay パイプライン ─────────────────────
            # arecord は常に S32_LE（shairport-sync が S32 で書き込むため）
            # ffmpeg 出力と aplay フォーマットは出力デバイスで分岐する:
            #   bluealsa  → WAV(S16_LE)  Bluetooth A2DP は 16bit が基本
            #   hw デバイス → raw S32_LE  Amanero 等は S32_LE のみ受け付ける
            arecord_cmd = [
                'arecord', '-D', loopback_cap,
                '-f', 'S32_LE', '-r', '44100', '-c', '2', '-t', 'raw',
            ]

            if _is_bluealsa_device(output_device):
                # BlueALSA: S16_LE WAV 出力（WAV ヘッダからフォーマット自動判定）
                # BlueALSA は 44100Hz S16_LE のみ対応。アップサンプリングは無効。
                # --buffer-size/--period-size は BlueALSA では使用しない
                ffmpeg_cmd = (
                    ['ffmpeg', '-loglevel', 'error',
                     '-f', 's32le', '-ar', '44100', '-ac', '2', '-i', 'pipe:0',
                     '-vn', '-ar', '44100', '-acodec', 'pcm_s16le']
                    + filter_args
                    + ['-f', 'wav', '-']
                )
                aplay_cmd = [
                    'aplay', '-D', output_device,
                    # WAV ヘッダでフォーマット確定するため -f/-r/-c 不要
                    # BlueALSA は buffer-size/period-size 指定不可
                ]
                _fmt_label = 'S16_LE WAV → Bluetooth A2DP'
            else:
                # ハードウェア DAC: raw S32_LE（WAV ヘッダなし）
                ffmpeg_cmd = (
                    ['ffmpeg', '-loglevel', 'error',
                     '-f', 's32le', '-ar', '44100', '-ac', '2', '-i', 'pipe:0',
                     '-vn', '-ar', output_sample_rate]
                    + filter_args
                    + ['-f', 's32le', '-']
                )
                aplay_cmd = [
                    'aplay', '-D', output_device,
                    '-f', 'S32_LE', '-r', output_sample_rate, '-c', '2',
                    '--buffer-size=262144', '--period-size=32768',
                ]
                _fmt_label = 'S32_LE raw'

            print(f'\n📡 AirPlay receiver starting: "{device_name}"')
            print(f'   Loopback: {loopback_play} → {loopback_cap} → {output_device} ({_fmt_label})')
            print(f'   🏛️  {_fp_label}  |  Air Particle: {_space_label}')
            if _qjifield is not None and hasattr(_qjifield, 'current_label'):
                try:
                    print(f'   🎛 Sound-field preset: {_qjifield.current_label()}')
                except Exception:
                    pass
            _hint = ('[c]Filter|[x]SI preset|[e]Sound-field preset|[m]Sound-field memory|[a]Air layer|[h]Musikverein|[0]Bypass/[1-8]Venue|[u/k/j/y]USB|[i]Image|[+/-]Vol|[q]Stop'
                     if SI_AVAILABLE else
                     '[c]Filter|[e]Sound-field preset|[m]Sound-field memory|[a]Air layer|[h]Musikverein|[0]Bypass/[1-8]Venue|[u/k/j/y]USB|[i]Image|[+/-]Vol|[q]Stop')
            print(f'   {_hint}')
            print('=' * 60)
            print('⏳ Select "Qji" as AirPlay output on your iPhone / Mac...')

            old_settings   = None
            arecord_proc   = None
            ffmpeg_proc    = None
            aplay_proc     = None

            try:
                # shairport-sync: 生きていれば再利用（AirPlay 接続を維持するため）
                # 死んでいる場合（初回・接続断など）のみ新規起動する
                if shairport_proc is None or shairport_proc.poll() is not None:
                    _sp_log = open('/tmp/qji_shairport.log', 'w')
                    shairport_proc = subprocess.Popen(
                        ['shairport-sync', '-o', 'alsa',
                         '--configfile', _SHAIRPORT_CONF_PATH],
                        stdout=subprocess.DEVNULL,
                        stderr=_sp_log,
                    )
                    # 起動確認
                    time.sleep(1.5)
                    if shairport_proc.poll() is not None:
                        print(f'\n❌ shairport-sync failed to start (exit code: {shairport_proc.returncode})')
                        print('   Hint: if port 5000 is in use, run:')
                        print('   sudo systemctl stop shairport-sync')
                        print('   sudo systemctl disable shairport-sync')
                        print('   Details: journalctl -u shairport-sync -n 20')
                        _gui_receiver_fail('Could not start shairport-sync (port 5000 may be in use: sudo systemctl stop shairport-sync)')
                        return
                    print(f'\n✅ Waiting — select "{device_name}" via AirPlay and start playing')
                else:
                    print(f'\n🔄 Filter updated — restarting while keeping AirPlay connection...')

                # arecord はループバックキャプチャ側から読む
                _ar_log = open('/tmp/qji_arecord.log', 'w')
                arecord_proc = subprocess.Popen(
                    arecord_cmd,
                    stdout=subprocess.PIPE,
                    stderr=_ar_log,
                )

                # ffmpeg は arecord の stdout を stdin として受け取る
                _ff_log = open('/tmp/qji_ffmpeg.log', 'w')
                ffmpeg_proc = subprocess.Popen(
                    ffmpeg_cmd,
                    stdin=arecord_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=_ff_log,
                )
                arecord_proc.stdout.close()

                _ap_log = open('/tmp/qji_aplay.log', 'w')
                aplay_proc = subprocess.Popen(
                    aplay_cmd,
                    stdin=ffmpeg_proc.stdout,
                    stderr=_ap_log,
                )
                ffmpeg_proc.stdout.close()

                current_processes['ffmpeg'] = ffmpeg_proc
                current_processes['aplay']  = aplay_proc

                # shairport-sync 起動確認は上の if ブロック内で実施済み

                old_settings = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())

                _user_quit = False
                while not _user_quit:
                    # ── ★ GUIからの「受信を止めてメニューへ」([q] と同じ) ──
                    if _gui_receiver_stop:
                        _gui_receiver_stop = False
                        print('\n⏹  [GUI] Stopping AirPlay reception...')
                        _user_quit = True
                        break
                    # ── ★ GUI補助アプリからの名前付き音場の呼び出し([m]の呼び出し後と同じ再起動) ──
                    if _gui_airplay_restart:
                        _gui_airplay_restart = False
                        print('\n   🔄 [GUI] Restarting while keeping the AirPlay connection, to apply the sound-field settings...')
                        _keep_shairport = True
                        restart_stream = True
                        break
                    # ── キー入力チェック ──────────────────────────
                    if select.select([sys.stdin], [], [], 0.3)[0]:
                        key = sys.stdin.read(1).lower()

                        if key == 'q':
                            print('\n⏹  Stopping AirPlay receiver...')
                            _user_quit = True
                            break

                        elif key in ('+', '='):
                            CURRENT_VOLUME = min(CURRENT_VOLUME + 1, 6)
                            print(f'\n   🔊 Output gain: {CURRENT_VOLUME:+d} dB')
                            restart_stream = True; break

                        elif key == '-':
                            CURRENT_VOLUME = max(CURRENT_VOLUME - 1, -20)
                            print(f'\n   🔊 Output gain: {CURRENT_VOLUME:+d} dB')
                            restart_stream = True; break

                        elif key == 'i':
                            # ジャケット画像再表示
                            _img = current_image_path
                            if not _img or not os.path.exists(_img):
                                if current_playing_track and current_playing_track.get('path'):
                                    _img = find_cover_image_safe(current_playing_track['path'])
                            # AirPlayはshairport-syncのカバーアートを使う
                            # /tmp/qji_airplay_covers/current_cover.jpg が最新
                            _ap_cover = '/tmp/qji_airplay_covers/current_cover.jpg'
                            if not _img or not os.path.exists(_img):
                                if os.path.exists(_ap_cover):
                                    _img = _ap_cover
                            if _img and os.path.exists(_img):
                                if current_processes['feh'] and current_processes['feh'].poll() is None:
                                    try:
                                        current_processes['feh'].terminate()
                                        current_processes['feh'].wait(timeout=1)
                                    except Exception:
                                        pass
                                current_processes['feh'] = show_cover_image(_img)
                                print(f'\n🖼️ Cover redisplayed: {os.path.basename(_img)}')
                            else:
                                print('\n⚠️ Cover image not found')

                        elif key in ('u', 'k', 'j', 'y'):
                            # ★ USBノイズ対策の切替/状態表示（ストリームは止めない）
                            # ※AirPlayでは [m] を音場メモリーに譲った(USB状態表示は [y])
                            _usb_guard_key_action(key)

                        elif key == 'e':
                            # ★ [e] 音場プリセット(楽器・声楽・揺らぎ・音量連動)。音は止めずにメニューを出し、
                            #   楽器EQが変わったときだけ、AirPlay接続を維持してストリームを再起動する
                            _eq_changed = False
                            if _qjifield is None:
                                print('\n   ⚠️ qji_field_ctl.py not found (put it in ~/qji/camilladsp_test/, or install with the QjiDSP installer)')
                            else:
                                if not dsp_mode_active:
                                    print('\n   ⚠️ Not in DSP mode, so wobble and volume-linking have no effect (instrument EQ only)')
                                elif str(current_dsp_venue) not in ('7', '8'):
                                    print('\n   ℹ️ Not on V7/V8, so wobble and volume-linking have no effect (switch with [7] or [8])')
                                try:
                                    _eq_changed = _qjifield.handle_two_stage_key(
                                        _si_instance if SI_AVAILABLE else None, say=print)
                                except Exception as _e:
                                    print(f'\n   ⚠️ Sound-field preset error: {_e}')
                                try: termios.tcflush(sys.stdin, termios.TCIFLUSH)
                                except Exception: pass
                            if _eq_changed:
                                print('   🔄 Restarting while keeping the AirPlay connection, to apply the instrument EQ...')
                                _keep_shairport = True
                                restart_stream = True
                                break

                        elif key == 'm':
                            # ★ [m] 音場メモリー(名前を付けて保存/呼び出し/削除)。保存だけなら音は止めない
                            _need_restart = False
                            try:
                                _need_restart = _airplay_field_memory_menu()
                            except Exception as _e:
                                print(f'\n   ⚠️ Sound-field memory error: {_e}')
                            try:
                                tty.setcbreak(sys.stdin.fileno())
                                termios.tcflush(sys.stdin, termios.TCIFLUSH)
                            except Exception: pass
                            if _need_restart:
                                _keep_shairport = True
                                restart_stream = True
                                break

                        elif key in ('0', '1', '2', '3', '4', '5', '6', '7', '8'):
                            # ★ [0]=DSP bypass, [1]-[8]=switch the DSP venue in place (the pipeline keeps running)
                            _switch_dsp_venue_from_stream_key(key)

                        elif key in ('c', 'x', 'a', 'h'):
                            termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
                            old_settings = None
                            termios.tcflush(sys.stdin, termios.TCIFLUSH)
                            _keep_shairport = True
                            for _p in (arecord_proc, ffmpeg_proc, aplay_proc):
                                try: _p.terminate(); _p.wait(timeout=2)
                                except Exception:
                                    try: _p.kill()
                                    except Exception: pass

                            if key == 'c':
                                _do_filter_select(airplay_mode=True); restart_stream = True
                            elif key == 'x' and SI_AVAILABLE:
                                if _si_instance and _si_instance.current_params is None:
                                    try:
                                        from filter_builder import params_from_preset
                                        _map = {'musikverein':'orchestra','piano':'piano',
                                                'chamber':'chamber','vocal':'vocal','jazz':'jazz'}
                                        _si_instance.current_params = params_from_preset(
                                            _map.get(current_filter_preset, 'default'))
                                    except Exception as _e:
                                        print(f'\n  ⚠️ SI init error: {_e}')
                                _si_do_preset_menu()
                                try:   # AirPlayは曲を持たない: xメニューが前のローカル曲へ結びつけた確定値を外す
                                    if _qjifield is not None and hasattr(_qjifield, 'clear_si_override'):
                                        _qjifield.clear_si_override()
                                except Exception: pass
                                restart_stream = True
                            elif key == 'x':
                                print('\n  ⚠️ Sonia Intelligence is not available')
                                restart_stream = True
                            elif key == 'a':
                                air_particle_layer = not air_particle_layer
                                print(f'\n   🌿 Air Particle: {"ON" if air_particle_layer else "OFF"}')
                                restart_stream = True
                            elif key == 'h':
                                musikverein_room_effects = not musikverein_room_effects
                                print(f'\n   🏛️  Musikverein: {"ON" if musikverein_room_effects else "OFF"}')
                                restart_stream = True
                            break

                    # ── プロセス死活監視・自動再起動 ──────────────
                    # shairport-sync が落ちたら接続断 → 外側ループで再起動
                    if shairport_proc.poll() is not None:
                        print('\n📡 AirPlay connection lost. Restarting...')
                        _stop_shairport_all()
                        restart_stream = True
                        break

                    # arecord/ffmpeg/aplay が落ちた場合は静かに再起動
                    # （iPhoneが未再生のときは arecord が即死するため）
                    _pipe_dead = (
                        arecord_proc.poll() is not None or
                        ffmpeg_proc.poll()  is not None or
                        aplay_proc.poll()   is not None
                    )
                    if _pipe_dead:
                        # プロセスを全部止めてから作り直す
                        for _p in (arecord_proc, ffmpeg_proc, aplay_proc):
                            try: _p.terminate(); _p.wait(timeout=1)
                            except Exception: pass
                        time.sleep(0.5)
                        _ar_log2 = open('/tmp/qji_arecord.log', 'w')
                        arecord_proc = subprocess.Popen(
                            arecord_cmd, stdout=subprocess.PIPE, stderr=_ar_log2)
                        _ff_log2 = open('/tmp/qji_ffmpeg.log', 'w')
                        ffmpeg_proc = subprocess.Popen(
                            ffmpeg_cmd, stdin=arecord_proc.stdout,
                            stdout=subprocess.PIPE, stderr=_ff_log2)
                        arecord_proc.stdout.close()
                        _ap_log2 = open('/tmp/qji_aplay.log', 'w')
                        aplay_proc = subprocess.Popen(
                            aplay_cmd, stdin=ffmpeg_proc.stdout, stderr=_ap_log2)
                        ffmpeg_proc.stdout.close()
                        current_processes['ffmpeg'] = ffmpeg_proc
                        current_processes['aplay']  = aplay_proc

                if not restart_stream and shairport_proc.poll() is not None:
                    print('\n📡 AirPlay connection lost. Restarting...')
                    _stop_shairport_all()
                    restart_stream = True

                # ── 診断: どのプロセスが先に落ちたか ─────────────────────
                if not restart_stream:
                    _dead = [(n, p) for n, p in [
                        ('shairport-sync', shairport_proc),
                        ('arecord',        arecord_proc),
                        ('ffmpeg',         ffmpeg_proc),
                        ('aplay',          aplay_proc),
                    ] if p and p.poll() is not None]
                    if _dead:
                        print('\n🔍 Exited processes:')
                        for _n, _p in _dead:
                            print(f'   {_n}: exit code {_p.returncode}')
                        print('   Logs: /tmp/qji_shairport.log  /tmp/qji_arecord.log  /tmp/qji_ffmpeg.log')

            except FileNotFoundError as e:
                print(f'\n❌ Command not found: {e}')
            except Exception as e:
                print(f'\n❌ AirPlay error: {e}')
                import traceback; traceback.print_exc()
            finally:
                # ── ターミナル復元（確実に行う） ────────────────────────────
                if old_settings is not None:
                    try: termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
                    except Exception: pass
                try: termios.tcflush(sys.stdin, termios.TCIFLUSH)
                except Exception: pass
                # stty sane でフォールバック（cbreak 等が残った場合の保険）
                try: subprocess.run(['stty', 'sane'], stdin=sys.stdin,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception: pass

                # ── プロセス終了 ────────────────────────────────────────────
                # restart_stream=True（フィルター変更等）のときは shairport-sync を維持
                # restart_stream=False（[q] 停止・エラー）のときは全プロセスを終了
                procs_to_kill = (
                    [arecord_proc, ffmpeg_proc, aplay_proc]
                    if restart_stream
                    else [shairport_proc, arecord_proc, ffmpeg_proc, aplay_proc]
                )
                for _p in procs_to_kill:
                    if _p and _p.poll() is None:
                        try: _p.terminate(); _p.wait(timeout=2)
                        except Exception:
                            try: _p.kill()
                            except Exception: pass
                current_processes['ffmpeg'] = None
                current_processes['aplay']  = None

            if restart_stream:
                _lbl = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
                if _keep_shairport:
                    print(f'\n🔄 Filter updated: {_lbl} — restarting (AirPlay connection kept)...')
                else:
                    print(f'\n🔄 Restarting: {_lbl} ...')
                    _stop_shairport_all()

    finally:
        _airplay_active = False
        _gui_airplay_restart = False
        # ── カバーアートスレッド停止 ─────────────────────────────────────
        _cover_stop.set()
        _cover_thread.join(timeout=3.0)
        _stop_shairport_all()
        print('\n📡 AirPlay receiver stopped\n')


# ===== ★★★ AirPlay 受信モード ここまで ★★★ =====


# ===== ★★★ UPnP/DLNA レシーバーモード ★★★ =====

def _find_japanese_font():
    """日本語フォントのパスを返す（gmediarender カバーアート用）。"""
    candidates = [
        '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/fonts-japanese-gothic.ttf',
        '/usr/share/fonts/truetype/takao-gothic/TakaoPGothic.ttf',
        '/usr/share/fonts/truetype/vlgothic/VL-Gothic-Regular.ttf',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    if shutil.which('fc-list'):
        try:
            out = subprocess.run(
                ['fc-list', ':lang=ja', 'file'],
                capture_output=True, text=True, timeout=3,
            ).stdout
            line = out.strip().splitlines()[0] if out.strip() else ''
            font = line.split(':')[0].strip()
            if font and os.path.isfile(font):
                return font
        except Exception:
            pass
    return '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'


def _gmrender_show_cover(cover_url: str, title: str, artist: str, album: str):
    """
    カバーアートをダウンロードし、テキストを合成してデスクトップに feh 表示。
    バックグラウンドスレッドから nice -n 19 相当で呼ばれる。
    ImageMagick (convert/identify) がない場合は素の画像のみ表示。
    """
    import urllib.request
    cover_dir = '/tmp/gmediarender_covers'
    os.makedirs(cover_dir, exist_ok=True)
    orig_path  = os.path.join(cover_dir, 'original_cover.jpg')
    final_path = os.path.join(cover_dir, 'current_cover.jpg')

    # ★★★ Diagnostic log: for investigating why DLNA cover art doesn't show ★★★
    _log_path = '/tmp/qji_gmrender_cover_debug.log'
    def _dbglog(msg):
        try:
            with open(_log_path, 'a', encoding='utf-8') as _lf:
                _lf.write(f"{time.strftime('%H:%M:%S')} [show_cover] {msg}\n")
        except Exception:
            pass

    _dbglog(f"start: url={cover_url!r} title={title!r}")

    try:
        # ── カバー画像ダウンロード ──────────────────────────────────────
        req = urllib.request.Request(cover_url,
                                     headers={'User-Agent': 'Qji/1.0'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            with open(orig_path, 'wb') as f:
                f.write(resp.read())
        _dbglog(f"download OK: {os.path.getsize(orig_path)} bytes")

        # ── テキスト合成（ImageMagick があれば）────────────────────────
        if shutil.which('convert') and shutil.which('identify'):
            try:
                id_out = subprocess.run(
                    ['identify', '-format', '%w %h', orig_path],
                    capture_output=True, text=True, timeout=5,
                ).stdout.strip().split()
                img_w, img_h = int(id_out[0]), int(id_out[1])
                text_h   = img_h // 8
                font     = _find_japanese_font()
                title_sz = max(img_h // 35, 12)
                artst_sz = max(img_h // 45, 10)
                album_sz = max(img_h // 50, 9)
                tmp_path = os.path.join(cover_dir, 'tmp_cover.jpg')
                subprocess.run([
                    'convert', orig_path,
                    '-gravity',    'South',
                    '-background', 'black',
                    '-splice',     f'0x{text_h}',
                    '-font',       font,
                    '-fill',       'white',
                    '-pointsize',  str(title_sz),
                    '-annotate',   f'+0+{text_h - 15}',  title,
                    '-pointsize',  str(artst_sz),
                    '-annotate',   f'+0+{text_h // 2}',  artist,
                    '-pointsize',  str(album_sz),
                    '-annotate',   '+0+15',               album,
                    tmp_path,
                ], capture_output=True, timeout=15)
                if os.path.isfile(tmp_path):
                    os.replace(tmp_path, final_path)
                else:
                    _dbglog("convert produced no tmp_path — falling back to plain cover")
                    shutil.copy2(orig_path, final_path)
            except Exception as _e_conv:
                _dbglog(f"convert step failed: {_e_conv!r} — falling back to plain cover")
                shutil.copy2(orig_path, final_path)
        else:
            _dbglog("ImageMagick (convert/identify) not found — using plain cover")
            shutil.copy2(orig_path, final_path)

        # ── feh 表示 ───────────────────────────────────────────────────
        subprocess.run(['pkill', '-f', 'feh.*current_cover'],
                       capture_output=True)
        time.sleep(0.05)
        env = dict(os.environ)
        env.setdefault('DISPLAY', ':0')
        _feh_proc = subprocess.Popen(
            ['feh', '--fullscreen', '--auto-zoom', '--borderless',
             '--no-menus', '--title', 'Now Playing', final_path],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.3)
        if _feh_proc.poll() is not None:
            # ★ feh exited immediately = it probably could not display (DISPLAY / X access, etc.)
            _dbglog(f"feh exited immediately with code {_feh_proc.returncode} "
                    f"(DISPLAY={env.get('DISPLAY')}) — image was likely NOT shown")
        else:
            _dbglog(f"feh launched OK (pid={_feh_proc.pid}, DISPLAY={env.get('DISPLAY')})")
    except Exception as e:
        _dbglog(f"EXCEPTION: {e!r}")
        pass   # Cover-display failures are silently ignored (but recorded in the log)


def _gmrender_cover_poller(stop_event, port=49494):
    """
    gmrender-resurrect の UPnP GetPositionInfo を 2 秒ごとポーリング。
    ログ出力形式に完全に依存しない方式でメタデータを取得しカバーアートを表示する。

    gmrender は port 49494 で UPnP HTTP サービスを公開しており、
    SOAP 経由で現在再生中のトラック情報を取得できる。
    daemon スレッドとして起動する。stop_event.set() で停止。
    """
    import urllib.request
    import html as _html
    import re as _re
    import hashlib
    import socket as _socket
    import subprocess as _subprocess
    import shutil as _shutil

    _log_path = '/tmp/qji_gmrender_cover_debug.log'
    def _dbglog(msg):
        try:
            with open(_log_path, 'a', encoding='utf-8') as _lf:
                _lf.write(f"{time.strftime('%H:%M:%S')} [poller] {msg}\n")
        except Exception:
            pass

    # ★★★ Fix: stop "guessing" the LAN IP via a dummy UDP connection; instead read the IPv4
    #   address gmediarender actually binds to directly from ss/netstat.
    #
    #   On machines with several IPs (wired + Wi-Fi, stale DHCP leases, etc.), the IP the OS
    #   would use for the destination (from the dummy UDP connection) can differ from the IP
    #   gmediarender (libupnp) really binds to, and then the poller gets
    #   "Connection refused" forever (this bug actually occurred).
    #   Looking at the IP that is actually LISTENing makes this mismatch impossible in principle.
    def _get_gmediarender_bound_ip():
        try:
            for _tool_cmd in (['ss', '-ltnp'], ['netstat', '-ltnp']):
                if not _shutil.which(_tool_cmd[0]):
                    continue
                _out = _subprocess.run(_tool_cmd, capture_output=True, text=True, timeout=3).stdout
                for _line in _out.splitlines():
                    if 'gmediarender' not in _line:
                        continue
                    _m = _re.search(r'(\d+\.\d+\.\d+\.\d+):' + str(port) + r'\b', _line)
                    if _m and _m.group(1) != '0.0.0.0':
                        return _m.group(1)
                break  # One available tool is enough. If missing, try the next tool
        except Exception:
            pass
        return None

    # ★ Kept only as the last-resort fallback for environments where the above is unavailable
    #   (no ss/netstat, etc.): the dummy UDP connection method.
    def _get_lan_ip_fallback():
        try:
            with _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM) as _s:
                _s.connect(('192.168.0.1', 1))   # 送信しない。OSがsrcIPを決める
                return _s.getsockname()[0]
        except Exception:
            return '127.0.0.1'

    _SOAP = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"'
        b' s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        b'<s:Body>'
        b'<u:GetPositionInfo xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
        b'<InstanceID>0</InstanceID>'
        b'</u:GetPositionInfo>'
        b'</s:Body>'
        b'</s:Envelope>'
    )
    # description.xml から AVTransport の正しい control URL を取得
    # （gmrender-resurrect のバージョンによって URL が異なるため自動検出）
    def _find_ctrl_url(ip):
        try:
            with urllib.request.urlopen(
                f'http://{ip}:{port}/description.xml', timeout=5
            ) as _r:
                _desc = _r.read().decode('utf-8')
            _m = _re.search(
                r'AVTransport.*?<controlURL>([^<]+)</controlURL>',
                _desc, _re.DOTALL
            )
            if _m:
                return f'http://{ip}:{port}{_m.group(1).strip()}'
        except Exception:
            pass
        return f'http://{ip}:{port}/upnp/control/rendertransport1'  # fallback

    _ip = None    # ★ None until determined inside the loop (it may not be bound yet right after startup)
    _CTRL = None
    _ACTION = '"urn:schemas-upnp-org:service:AVTransport:1#GetPositionInfo"'

    _dbglog(f"started (waiting to detect gmediarender's actual bound IP)")

    last_hash = ''
    _err_count = 0

    while not stop_event.is_set():
        stop_event.wait(2.0)   # 2 秒待機。stop_event.set() で即時脱出
        if stop_event.is_set():
            break

        # ★ If the IP isn't determined yet, detect gmediarender's actual bind address again.
        #   This check runs only while the IP is undetermined (normally settled within the first 1-2 passes).
        if _CTRL is None:
            _detected_ip = _get_gmediarender_bound_ip()
            if _detected_ip:
                _ip = _detected_ip
                _CTRL = _find_ctrl_url(_ip)
                _dbglog(f"Detected gmediarender's actual bound IP: {_ip} -> ctrl_url={_CTRL}")
            else:
                _fallback_ip = _get_lan_ip_fallback()
                _dbglog(f"Could not detect the bound IP via ss/netstat; using the fallback LAN-IP guess: {_fallback_ip} "
                        f"(this method can disagree with the real bind address on multi-IP machines)")
                _ip = _fallback_ip
                _CTRL = _find_ctrl_url(_ip)

        try:
            req = urllib.request.Request(
                _CTRL, data=_SOAP,
                headers={
                    'Content-Type': 'text/xml; charset="utf-8"',
                    'SOAPAction': _ACTION,
                }
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                body = resp.read().decode('utf-8')

            # TrackMetaData タグを取得（DIDL-Lite が HTML エンコードで入っている）
            m = _re.search(r'<TrackMetaData>(.*?)</TrackMetaData>', body, _re.DOTALL)
            if not m:
                _dbglog("no <TrackMetaData> tag in GetPositionInfo response")
                continue
            raw = m.group(1).strip()
            if not raw or raw in ('NOT_IMPLEMENTED', 'NO_MEDIA_PRESENT', ''):
                _dbglog(f"TrackMetaData empty/placeholder: {raw!r}")
                continue

            meta = _html.unescape(raw)   # &lt; → < 等を戻す

            h = hashlib.md5(meta.encode()).hexdigest()
            if h == last_hash:
                continue
            last_hash = h

            title  = _re.search(r'<dc:title>([^<]*)</dc:title>',               meta)
            artist = _re.search(r'<upnp:artist>([^<]*)</upnp:artist>',         meta)
            album  = _re.search(r'<upnp:album>([^<]*)</upnp:album>',           meta)
            cover  = _re.search(r'<upnp:albumArtURI>([^<]*)</upnp:albumArtURI>', meta)

            if not title or not cover:
                # ★ The most common reason for "no image": the control app does not include
                #   the album-art URI in its DIDL metadata in the first place.
                #   Log the head of the metadata so the cause is obvious next time.
                _dbglog(f"missing title or albumArtURI (title={bool(title)}, cover={bool(cover)}); "
                        f"meta head: {meta[:300]!r}")
                continue

            _dbglog(f"new track detected: title={title.group(1).strip()!r} "
                    f"cover_url={cover.group(1).strip()!r}")

            threading.Thread(
                target=_gmrender_show_cover,
                args=(
                    cover.group(1).strip(),
                    title.group(1).strip(),
                    artist.group(1).strip() if artist else '',
                    album.group(1).strip()  if album  else '',
                ),
                daemon=True,
            ).start()

        except Exception as e:
            _err_count += 1
            if _err_count <= 3 or _err_count % 30 == 0:
                # ★ Exceptions right after startup / after stopping are normal, so log only the first few
                #   and then every 30th (about once a minute) so the log doesn't balloon
                _dbglog(f"poll exception (#{_err_count}): {e!r}")
            pass   # Exceptions before gmrender starts / after it stops are ignored (but logged)


def _stop_gmediarender_all():
    """実行中の gmediarender プロセスを全て停止する。
    sudo systemctl は capture_output 下でパスワードプロンプトがタイムアウトするため使わない。
    ユーザーサービスは --user で試み、残存プロセスは pkill で確実に止める。
    """
    # ユーザーサービス停止（sudo 不要）
    for svc in ['gmediarender', 'gmediarenderer']:
        subprocess.run(['systemctl', '--user', 'stop', svc],
                       capture_output=True, timeout=3)
    # プロセス直接終了（サービス登録の有無にかかわらず確実に止まる）
    subprocess.run(['pkill', '-x', 'gmediarender'], capture_output=True)
    subprocess.run(['pkill', '-f', 'feh.*current_cover'], capture_output=True)
    time.sleep(0.5)


def play_gmediarender_stream():
    """
    gmediarender (ALSA loopback) → ffmpeg (Musikverein 等フィルター) → aplay
    --gstout-audiopipe で S32_LE を強制し、AirPlay と同一パイプラインを共用する。

    ── キー操作 ──
      [c] フィルター変更  [h] 楽友協会  [a] Air Particle
      [x] SI preset   [i] Show image  [+/-] Volume    [q] Stop
    """
    global stop_playback, current_processes
    global tinnitus_reduction_mode, musikverein_room_effects, air_particle_layer
    global current_filter_preset, CURRENT_VOLUME, musikverein_echo_mode
    global _gui_receiver_stop, _gui_receiver_name   # ★ GUIから開始・停止するため

    # ── gmediarender 確認 ─────────────────────────────────────────────────
    if subprocess.run(['which', 'gmediarender'], capture_output=True).returncode != 0:
        print('\n❌ gmediarender not found.')
        print('   Install with: sudo apt install gmediarender')
        _gui_receiver_fail('gmediarender not found (sudo apt install gmediarender)')
        _recv_input('   [Press Enter to return to menu...]')
        return

    # ── ALSA ループバック確認 ─────────────────────────────────────────────
    loopback_card = _find_loopback_card()
    if loopback_card is None:
        print('\n❌ ALSA loopback device not found.')
        print('   Run: sudo modprobe snd-aloop  then try again.')
        print('   To persist: add snd-aloop to /etc/modules')
        _gui_receiver_fail('ALSA loopback not found (sudo modprobe snd-aloop)')
        _recv_input('   [Press Enter to return to menu...]')
        return
    loopback_play = f'hw:{loopback_card},0'   # gmediarender 出力先
    loopback_cap  = f'hw:{loopback_card},1'   # arecord 入力元

    # ── 既存インスタンス停止 ──────────────────────────────────────────────
    print('\n🔄 Stopping existing gmediarender...')
    _stop_gmediarender_all()

    # ── デバイス名 ────────────────────────────────────────────────────────
    print(f'\n📡 UPnP/DLNA receiver name (default: {_GMRENDER_DEVICE_NAME})')
    custom_name = _recv_input('   Name (Enter to keep default): ').strip()
    device_name = custom_name if custom_name else _GMRENDER_DEVICE_NAME
    _gui_receiver_name = device_name

    restart_stream  = True
    _keep_gmrender  = False   # フィルター変更時 True → gmediarender 接続を維持

    gmrender_proc   = None   # while ループをまたいで保持
    _cover_stop     = threading.Event()   # カバーアートポーラー停止フラグ
    _cover_started  = False               # ポーラースレッドを一度だけ起動する
    _pending_action = None                # finally後に呼ぶメニュー: 'filter' | 'si' | None

    try:
        while restart_stream:
            restart_stream = False
            _keep_gmrender  = False
            stop_playback   = False
            cleanup_processes()

            # ── フィルターチェーン構築（AirPlay と同一ロジック）────────────
            gain_db         = GAIN_PRESETS.get(current_gain_preset, 0.0)
            loudness_filter = 'loudnorm=I=-16:TP=-2.0:LRA=11,' if loudness_normalization else ''
            eq_filter       = get_equalizer_ffmpeg_filter()
            eq_part         = f'{eq_filter},' if eq_filter else ''
            _fp_label       = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)

            if musikverein_room_effects and air_particle_layer:
                _space_label = 'Kanzai Full'
            elif musikverein_room_effects:
                _space_label = 'Musikverein room only'
            elif air_particle_layer:
                _space_label = 'Air Particle only'
            else:
                _space_label = 'OFF'

            filter_args = _build_audio_filter_args(
                gain_db, tinnitus_reduction_mode, musikverein_room_effects,
                loudness_filter, eq_part, CURRENT_VOLUME, air_particle_layer,
                echo_mode=musikverein_echo_mode,
            )
            output_sample_rate = str(upsampling_target_rate) if upsampling_target_rate > 0 else ('48000' if dsp_mode_active else '44100')  # ★ DSPモード時は48000Hzに揃える（Loopback→CamillaDSPとレート一致）

            # ★★★ ピークモニターGUI用ログ出力: UPnP/DLNA再生でも有効化 ★★★
            _upnp_declip_log_path = f'/tmp/qji_declip_{os.getpid()}.log'
            try:
                if os.path.exists(_upnp_declip_log_path):
                    os.remove(_upnp_declip_log_path)
            except Exception:
                pass
            filter_args = _wrap_filter_args_with_declip_monitor(filter_args, _upnp_declip_log_path)

            # ── arecord → ffmpeg → aplay（AirPlay と同一。S32_LE で統一）──
            arecord_cmd = [
                'arecord', '-D', loopback_cap,
                '-f', 'S32_LE', '-r', '44100', '-c', '2', '-t', 'raw',
            ]

            if _is_bluealsa_device(output_device):
                ffmpeg_cmd = (
                    ['ffmpeg', '-loglevel', 'error',
                     '-f', 's32le', '-ar', '44100', '-ac', '2', '-i', 'pipe:0',
                     '-vn', '-ar', '44100', '-acodec', 'pcm_s16le']
                    + filter_args
                    + ['-f', 'wav', '-']
                )
                aplay_cmd = [
                    'aplay', '-D', output_device,
                ]
                _fmt_label = 'S16_LE WAV → Bluetooth A2DP'
            else:
                ffmpeg_cmd = (
                    ['ffmpeg', '-loglevel', 'error',
                     '-f', 's32le', '-ar', '44100', '-ac', '2', '-i', 'pipe:0',
                     '-vn', '-ar', output_sample_rate]
                    + filter_args
                    + ['-f', 's32le', '-']
                )
                aplay_cmd = [
                    'aplay', '-D', output_device,
                    '-f', 'S32_LE', '-r', output_sample_rate, '-c', '2',
                    '--buffer-size=262144', '--period-size=32768',
                ]
                _fmt_label = 'S32_LE raw'

            print(f'\n📡 UPnP/DLNA receiver starting: "{device_name}"')
            print(f'   Loopback: {loopback_play} → {loopback_cap} → {output_device} ({_fmt_label})')
            print(f'   🏛️  {_fp_label}  |  Space: {_space_label}')
            _hint = ('[c]Filter|[x]SI preset|[a]Air layer|[h]Musikverein|[0]Bypass/[1-8]Venue|[u/k/j/m]USB|[i]Image|[+/-]Vol|[q]Stop'
                     if SI_AVAILABLE else
                     '[c]Filter|[a]Air layer|[h]Musikverein|[0]Bypass/[1-8]Venue|[u/k/j/m]USB|[i]Image|[+/-]Vol|[q]Stop')
            print(f'   {_hint}')
            print('=' * 60)

            old_settings  = None
            arecord_proc  = None
            ffmpeg_proc   = None
            aplay_proc    = None

            try:
                # ── gmediarender 起動（フィルター変更時は接続維持して再利用）──
                if gmrender_proc is None or gmrender_proc.poll() is not None:
                    # --gstout-audiopipe: GStreamer pipeline で S32LE を強制
                    # AirPlay (shairport-sync S32_LE) と同一フォーマットに統一する
                    _gst_pipe = (
                        f'audioconvert ! audioresample ! '
                        f'audio/x-raw,format=S32LE,rate=44100,channels=2 ! '
                        f'alsasink device={loopback_play}'
                    )
                    _gm_log = open('/tmp/qji_gmediarender.log', 'w')
                    gmrender_proc = subprocess.Popen(
                        [
                            'gmediarender',
                            '--port', '49494',
                            '--friendly-name', device_name,
                            f'--gstout-audiopipe={_gst_pipe}',
                            '--gstout-initial-volume-db=0',
                        ],
                        stdout=_gm_log,
                        stderr=_gm_log,
                    )
                    # カバーアートポーラースレッドを一度だけ起動
                    # （フィルター変更で gmrender を再利用する間も動き続ける）
                    if not _cover_started:
                        threading.Thread(
                            target=_gmrender_cover_poller,
                            args=(_cover_stop,),
                            daemon=True,
                        ).start()
                        _cover_started = True
                    time.sleep(1.5)
                    if gmrender_proc.poll() is not None:
                        print(f'\n❌ gmediarender failed to start (exit code: {gmrender_proc.returncode})')
                        print('   Log: /tmp/qji_gmediarender.log')
                        _gui_receiver_fail('Could not start gmediarender (log: /tmp/qji_gmediarender.log)')
                        _recv_input('   [Press Enter to return to menu...]')
                        return
                    # ★★★ Diagnostics: record which port gmediarender is actually listening on ★★★
                    # Even with --port 49494, depending on the gmediarender build it may
                    # not be reflected in the real listening port, in which case the cover-art
                    # poller (which sends SOAP to port 49494 fixed) gets "Connection refused"
                    # forever. Recording the real listen state here makes it easy to tell at a glance.
                    def _log_listen_snapshot(_when_label):
                        try:
                            _ss_out = None
                            for _tool_cmd in (['ss', '-ltnp'], ['netstat', '-ltnp']):
                                if shutil.which(_tool_cmd[0]):
                                    _ss_out = subprocess.run(
                                        _tool_cmd, capture_output=True, text=True, timeout=3
                                    ).stdout
                                    break
                            with open('/tmp/qji_gmrender_cover_debug.log', 'a', encoding='utf-8') as _lf:
                                if _ss_out is None:
                                    _lf.write(f"{time.strftime('%H:%M:%S')} [launch/{_when_label}] "
                                              f"ss/netstat not found, so the listening state could not be checked\n")
                                else:
                                    _gm_lines = [l for l in _ss_out.splitlines()
                                                 if str(gmrender_proc.pid) in l or 'gmediarender' in l]
                                    _lf.write(f"{time.strftime('%H:%M:%S')} [launch/{_when_label}] "
                                              f"gmediarender pid={gmrender_proc.pid}, listening sockets:\n")
                                    if _gm_lines:
                                        for _l in _gm_lines:
                                            _lf.write(f"    {_l}\n")
                                    else:
                                        _lf.write("    (no matching LISTEN socket found"
                                                  " — gmediarender may not have opened its HTTP server)\n")
                        except Exception as _e_ss:
                            try:
                                with open('/tmp/qji_gmrender_cover_debug.log', 'a', encoding='utf-8') as _lf:
                                    _lf.write(f"{time.strftime('%H:%M:%S')} [launch/{_when_label}] ss check failed: {_e_ss!r}\n")
                            except Exception:
                                pass

                    # ★ Take two snapshots: right after launch (~1.5 s) and after a short wait (~6 s).
                    #   This tells apart the case where gmediarender's HTTP server starts slowly.
                    _log_listen_snapshot('right-after')
                    threading.Timer(5.0, _log_listen_snapshot, args=('6s-later',)).start()

                    print(f'\n✅ Waiting — select "{device_name}" in your UPnP controller and start playing')
                    print('   💡 If the cover art does not appear, check /tmp/qji_gmrender_cover_debug.log')
                else:
                    print(f'\n🔄 Filter updated — restarting (UPnP connection kept)...')

                # ── arecord ───────────────────────────────────────────────
                _ar_log = open('/tmp/qji_gm_arecord.log', 'w')
                arecord_proc = subprocess.Popen(
                    arecord_cmd,
                    stdout=subprocess.PIPE,
                    stderr=_ar_log,
                )
                # ── ffmpeg ────────────────────────────────────────────────
                _ff_log = open('/tmp/qji_gm_ffmpeg.log', 'w')
                ffmpeg_proc = subprocess.Popen(
                    ffmpeg_cmd,
                    stdin=arecord_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=_ff_log,
                )
                arecord_proc.stdout.close()
                # ── aplay ─────────────────────────────────────────────────
                _ap_log = open('/tmp/qji_gm_aplay.log', 'w')
                aplay_proc = subprocess.Popen(
                    aplay_cmd,
                    stdin=ffmpeg_proc.stdout,
                    stderr=_ap_log,
                )
                ffmpeg_proc.stdout.close()

                current_processes['ffmpeg'] = ffmpeg_proc
                current_processes['aplay']  = aplay_proc

                # ── キー入力ループ ─────────────────────────────────────────
                old_settings = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())

                while (gmrender_proc.poll() is None and
                       arecord_proc.poll()  is None and
                       ffmpeg_proc.poll()   is None and
                       aplay_proc.poll()    is None):
                    if _gui_receiver_stop:       # ★ GUIからの「受信を止めてメニューへ」([q] と同じ)
                        _gui_receiver_stop = False
                        print('\n⏹  [GUI] Stopping UPnP/DLNA reception...')
                        break
                    if select.select([sys.stdin], [], [], 0.3)[0]:
                        key = sys.stdin.read(1).lower()

                        if key == 'q':
                            print('\n⏹  Stopping UPnP/DLNA receiver...')
                            break

                        elif key in ('+', '='):
                            CURRENT_VOLUME = min(CURRENT_VOLUME + 1, 6)
                            print(f'\n   🔊 Output gain: {CURRENT_VOLUME:+d} dB')
                            _keep_gmrender = True; restart_stream = True; break

                        elif key == '-':
                            CURRENT_VOLUME = max(CURRENT_VOLUME - 1, -20)
                            print(f'\n   🔊 Output gain: {CURRENT_VOLUME:+d} dB')
                            _keep_gmrender = True; restart_stream = True; break

                        elif key == 'i':
                            # ★★★ [i] Redisplay the cover image shown last ★★★
                            # _gmrender_show_cover() always overwrites the same fixed path
                            # (/tmp/gmediarender_covers/current_cover.jpg), so the file is still there
                            # after closing with Esc. No re-download is needed;
                            # just launch feh again (unrelated to playback / audio).
                            _dlna_cover_path = '/tmp/gmediarender_covers/current_cover.jpg'
                            if os.path.exists(_dlna_cover_path):
                                subprocess.run(['pkill', '-f', 'feh.*current_cover'],
                                               capture_output=True)
                                time.sleep(0.05)
                                _env_i = dict(os.environ)
                                _env_i.setdefault('DISPLAY', ':0')
                                subprocess.Popen(
                                    ['feh', '--fullscreen', '--auto-zoom', '--borderless',
                                     '--no-menus', '--title', 'Now Playing', _dlna_cover_path],
                                    env=_env_i,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                )
                                print('\n   🖼️  Cover image shown again')
                            else:
                                print('\n   ⚠️ No cover image yet (it will appear when the track changes)')

                        elif key in ('u', 'k', 'j', 'm', 'y'):
                            # ★ Toggle / show the USB noise guard (the stream keeps running)
                            _usb_guard_key_action(key)

                        elif key in ('0', '1', '2', '3', '4', '5', '6', '7', '8'):
                            # ★ [0]=DSP bypass, [1]-[8]=switch the DSP venue in place (the pipeline keeps running)
                            _switch_dsp_venue_from_stream_key(key)

                        elif key in ('c', 'x', 'a', 'h'):
                            # ★ ターミナル操作・プロセス停止は finally に任せる。
                            #   メニュー呼び出しも finally 後（端末完全復元後）に行う。
                            _keep_gmrender = True
                            restart_stream  = True
                            if key == 'c':
                                _pending_action = 'filter'
                            elif key == 'x':
                                _pending_action = 'si'
                            elif key == 'a':
                                air_particle_layer = not air_particle_layer
                                print(f'\n   🌿 Air Particle: {"ON" if air_particle_layer else "OFF"}')
                            elif key == 'h':
                                musikverein_room_effects = not musikverein_room_effects
                                print(f'\n   🏛️  Musikverein: {"ON" if musikverein_room_effects else "OFF"}')
                            break

                # ── gmediarender 接続断検出 ────────────────────────────────
                if not restart_stream and gmrender_proc.poll() is not None:
                    print('\n📡 gmediarender exited. Restarting...')
                    gmrender_proc = None
                    restart_stream = True

                # ── 診断ログ ──────────────────────────────────────────────
                if not restart_stream:
                    _dead = [(n, p) for n, p in [
                        ('gmediarender', gmrender_proc),
                        ('arecord',      arecord_proc),
                        ('ffmpeg',       ffmpeg_proc),
                        ('aplay',        aplay_proc),
                    ] if p and p.poll() is not None]
                    if _dead:
                        print('\n🔍 Exited processes:')
                        for _n, _p in _dead:
                            print(f'   {_n}: exit code {_p.returncode}')
                        print('   Logs: /tmp/qji_gmediarender.log  /tmp/qji_gm_arecord.log  /tmp/qji_gm_ffmpeg.log')

            except FileNotFoundError as e:
                print(f'\n❌ Command not found: {e}')
            except Exception as e:
                print(f'\n❌ UPnP/DLNA error: {e}')
                import traceback; traceback.print_exc()
            finally:
                if old_settings is not None:
                    try: termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
                    except Exception: pass
                try: termios.tcflush(sys.stdin, termios.TCIFLUSH)
                except Exception: pass
                try: subprocess.run(['stty', 'sane'], stdin=sys.stdin,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception: pass

                procs_to_kill = (
                    [arecord_proc, ffmpeg_proc, aplay_proc]
                    if _keep_gmrender
                    else [gmrender_proc, arecord_proc, ffmpeg_proc, aplay_proc]
                )
                for _p in procs_to_kill:
                    if _p and _p.poll() is None:
                        try: _p.terminate(); _p.wait(timeout=2)
                        except Exception:
                            try: _p.kill()
                            except Exception: pass
                current_processes['ffmpeg'] = None
                current_processes['aplay']  = None

            if restart_stream:
                # ★ この時点で finally が完走済み → stty sane 適用済み → 入力確実
                if _pending_action == 'filter':
                    _do_filter_select(airplay_mode=True)
                elif _pending_action == 'si':
                    if SI_AVAILABLE:
                        if _si_instance and _si_instance.current_params is None:
                            try:
                                from filter_builder import params_from_preset
                                _map = {'musikverein':'orchestra','piano':'piano',
                                        'chamber':'chamber','vocal':'vocal','jazz':'jazz'}
                                _si_instance.current_params = params_from_preset(
                                    _map.get(current_filter_preset, 'default'))
                            except Exception as _e:
                                print(f'\n  ⚠️ SI init error: {_e}')
                        _si_do_preset_menu()
                    else:
                        print('\n  ⚠️ Sonia Intelligence is not available')
                _pending_action = None

                _lbl = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
                if _keep_gmrender:
                    print(f'\n🔄 Filter updated: {_lbl} — restarting (UPnP connection kept)...')
                else:
                    print(f'\n🔄 Restarting: {_lbl} ...')
                    _stop_gmediarender_all()

    finally:
        _cover_stop.set()          # カバーアートポーラー停止
        _stop_gmediarender_all()
        print('\n📡 UPnP/DLNA receiver stopped\n')


# ===== ★★★ UPnP/DLNA レシーバーモード ここまで ★★★ =====


def radio_menu():
    """ラジオステーション選択メニュー"""
    while True:
        print("\n📻 Radio stations")
        print("=" * 60)
        for i, station in enumerate(RADIO_STATIONS, 1):
            country = station.get('country', '')
            print(f"  {i}. {country} {station['name']}  —  {station.get('description', '')}")
        print("  0. Return to main menu")
        print("=" * 60)

        choice = input("Select (number): ").strip()

        if choice == '0' or choice.lower() == 'q':
            break

        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(RADIO_STATIONS):
                if _gui_radio_run(RADIO_STATIONS[idx]):
                    break     # GUIの「止める/メニューに戻る/別の音源」で止まった → 局メニューにも留まらずメイン画面へ
                # 再生終了後もメニューに留まる
            else:
                print("⚠️ Invalid number")
        else:
            print("⚠️ Please enter a number")


def get_mood_color(mood):
    """ムードに応じた色コードを返す"""
    colors = {
        'happy': '\033[93m',
        'calm': '\033[94m',
        'energetic': '\033[91m',
        'melancholy': '\033[95m',
        'intense': '\033[31m',
        'ambient': '\033[96m',
        'moderate': '\033[97m'
    }
    reset = '\033[0m'
    return colors.get(mood, ''), reset


def get_mood_emoji(mood):
    """ムードに応じた絵文字を返す"""
    emojis = {
        'happy': '😊',
        'calm': '😌',
        'energetic': '⚡',
        'melancholy': '😢',
        'intense': '🔥',
        'ambient': '🌫️',
        'moderate': '😐'
    }
    return emojis.get(mood, '🎵')
# -*- coding: utf-8 -*-
"""
musicaplayerg27.py - Part 2/4
検索機能と音声認識機能
"""

# ===== 音声認識関連 =====

def extract_number_from_speech(text):
    """音声認識結果から数字を抽出する"""
    japanese_numbers = {
        'ゼロ': '0', 'れい': '0',
        'いち': '1', 'ひとつ': '1', 'いっこ': '1',
        'に': '2', 'ふたつ': '2',
        'さん': '3', 'みっつ': '3',
        'よん': '4', 'し': '4', 'よっつ': '4',
        'ご': '5', 'いつつ': '5',
        'ろく': '6', 'むっつ': '6',
        'なな': '7', 'しち': '7', 'ななつ': '7',
        'はち': '8', 'やっつ': '8',
        'きゅう': '9', 'く': '9', 'ここのつ': '9',
        'じゅう': '10',
    }
    digit_match = re.search(r'\d+', text)
    if digit_match:
        return int(digit_match.group())
    for jp_num, digit in japanese_numbers.items():
        if jp_num in text:
            return int(digit)
    return None


def extract_tempo_from_speech(text):
    """音声認識結果からテンポを抽出する"""
    number = extract_number_from_speech(text)
    if number and 50 <= number <= 200:
        return number

    if any(keyword in text for keyword in ['はやい', '速い', 'アップテンポ']):
        return 140
    elif any(keyword in text for keyword in ['おそい', '遅い', 'スロー']):
        return 80
    elif 'ふつう' in text or '普通' in text:
        return 120

    return None


def extract_search_keyword_from_speech(text, mode):
    """音声認識結果から検索キーワードを抽出"""
    composer_keywords = {
        'ベートーヴェン': 'Beethoven',
        'べーとーべん': 'Beethoven',
        'モーツァルト': 'Mozart',
        'もーつぁると': 'Mozart',
        'バッハ': 'Bach',
        'ばっは': 'Bach',
        'ショパン': 'Chopin',
        'しょぱん': 'Chopin',
        'チャイコフスキー': 'Tchaikovsky',
        'ちゃいこふすきー': 'Tchaikovsky',
        'ドビュッシー': 'Debussy',
        'どびゅっしー': 'Debussy',
        'ブラームス': 'Brahms',
        'ぶらーむす': 'Brahms',
        'リスト': 'Liszt',
        'りすと': 'Liszt',
    }

    performer_keywords = {
        'ベルリン': 'Berlin',
        'べるりん': 'Berlin',
        'ウィーン': 'Vienna',
        'うぃーん': 'Vienna',
        'フィル': 'Phil',
        'ふぃる': 'Phil',
        'カラヤン': 'Karajan',
        'からやん': 'Karajan',
    }

    genre_keywords = {
        'クラシック': 'Classical',
        'くらしっく': 'Classical',
        'ジャズ': 'Jazz',
        'じゃず': 'Jazz',
        'ロック': 'Rock',
        'ろっく': 'Rock',
        'ポップ': 'Pop',
        'ぽっぷ': 'Pop',
    }

    mood_keywords = {
        'ハッピー': 'happy',
        'はっぴー': 'happy',
        '明るい': 'happy',
        'カーム': 'calm',
        'かーむ': 'calm',
        '静か': 'calm',
        '穏やか': 'calm',
        'エナジェティック': 'energetic',
        'えなじぇてぃっく': 'energetic',
        '元気': 'energetic',
        'メランコリー': 'melancholy',
        'めらんこりー': 'melancholy',
        '悲しい': 'melancholy',
        'インテンス': 'intense',
        '激しい': 'intense',
        'アンビエント': 'ambient',
        '環境音': 'ambient',
        'モデレート': 'moderate',
        '普通': 'moderate'
    }

    if mode == 'composer':
        for jp_name, en_name in composer_keywords.items():
            if jp_name in text:
                return en_name
    elif mode in ['performer', 'conductor']:
        for jp_name, en_name in performer_keywords.items():
            if jp_name in text:
                return en_name
    elif mode == 'genre':
        for jp_name, en_name in genre_keywords.items():
            if jp_name in text:
                return en_name
    elif mode == 'mood':
        for jp_name, en_name in mood_keywords.items():
            if jp_name in text:
                return en_name

    words = text.split()
    for word in words:
        if len(word) > 2:
            return word.capitalize()

    return None


def voice_input_listener_thread(timeout_seconds=15, listen_for_tempo=False, listen_for_keyword=False, mode='composer'):
    """音声入力を待機するスレッド関数(改良版)"""
    global voice_input_result, voice_input_waiting, voice_recognition_active, input_received
    if not VOICE_RECOGNITION_AVAILABLE:
        return
    if not os.path.exists(VOSK_MODEL_PATH):
        print("⚠️ Vosk model not found:", VOSK_MODEL_PATH)
        return
    voice_input_result = None
    voice_recognition_active = True
    q = queue.Queue()
    model = Model(VOSK_MODEL_PATH)

    # デバイスとサンプルレートを問い合わせ（外部マイクが 44100/48000 の場合に対応）
    device_id = USB_MIC_DEVICE_ID if USB_MIC_DEVICE_ID is not None else None
    try:
        import sounddevice as sd
        if device_id is not None:
            dev_info = sd.query_devices(device_id)
        else:
            # default input
            default_dev = sd.default.device
            device_id = int(default_dev[0]) if isinstance(default_dev, (list, tuple)) and default_dev[0] is not None else device_id
            dev_info = sd.query_devices(device_id) if device_id is not None else None
        samplerate = int(dev_info['default_samplerate']) if dev_info and 'default_samplerate' in dev_info else 16000
    except Exception:
        samplerate = 16000

    rec = KaldiRecognizer(model, samplerate)

    def callback(indata, frames, time_, status):
        # PortAudio の input overflow 等は負荷時に頻発。stderr へ出すと TTY 上の枠線UIと混線するため既定では出さない
        if status and os.environ.get("SOUNDDEVICE_DEBUG"):
            print(status, file=sys.stderr)
        # indata は RawInputStream だと bytes-like、InputStream だと ndarray のことがあるので安全に処理
        try:
            if hasattr(indata, 'tobytes'):
                q.put(indata.tobytes())
            else:
                q.put(bytes(indata))
        except Exception:
            try:
                q.put(bytes(indata))
            except:
                pass

    start_time = time.time()
    try:
        if device_id is not None:
            print(f"🎤 Using device {device_id}, sample rate: {samplerate}")
        else:
            print("🎤 Using default mic, sample rate: {samplerate}")

        # RawInputStream を使う（生データをそのまま Vosk に渡す）
        with sd.RawInputStream(samplerate=samplerate, blocksize=8000, dtype='int16',
                               channels=1, callback=callback, device=device_id):
            while voice_input_waiting and not input_received and (time.time() - start_time) < timeout_seconds:
                try:
                    data = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if not voice_recognition_active or input_received:
                    break
                # data は bytes のはず（上で統一）
                if rec.AcceptWaveform(data):
                    result = json.loads(rec.Result())
                    command = result.get("text", "").strip()
                    if command:
                        print(f"🎤 Voice recognised: {command}")
                        if listen_for_tempo:
                            tempo = extract_tempo_from_speech(command)
                            if tempo:
                                voice_input_result = tempo
                                input_received = True
                                break
                        elif listen_for_keyword:
                            keyword = extract_search_keyword_from_speech(command, mode)
                            if keyword:
                                voice_input_result = keyword
                                input_received = True
                                break
                        else:
                            number = extract_number_from_speech(command)
                            if number is not None:
                                voice_input_result = number
                                input_received = True
                                break
    except Exception as e:
        print(f"Voice recognition error: {e}")
        print("💡 Hint: try specifying the device ID with --mic-device.")
    finally:
        voice_recognition_active = False


def keyboard_input_listener_thread(listen_for_tempo=False, listen_for_keyword=False, prompt=""):
    """キーボード入力を待機するスレッド関数"""
    global voice_input_result, input_received
    try:
        if prompt:
            print(prompt, end='', flush=True)
        elif listen_for_tempo:
            print("⌨️ Enter tempo (50-200) and press Enter: ", end='', flush=True)
        elif listen_for_keyword:
            print("⌨️ Enter search keyword and press Enter: ", end='', flush=True)
        else:
            print("⌨️ Enter a number and press Enter: ", end='', flush=True)

        while not input_received:
            if select.select([sys.stdin], [], [], 0.1)[0]:
                try:
                    line = sys.stdin.readline().strip()
                    if line == '':
                        continue

                    if listen_for_tempo:
                        if line.isdigit():
                            number = int(line)
                            if number < 50 or number > 200:
                                print(f"⚠ Tempo must be 50-200 (entered: {number})")
                                print("⌨️ Enter tempo (50-200) and press Enter: ", end='', flush=True)
                                continue
                            voice_input_result = number
                            input_received = True
                            print(f"⌨️ Keyboard input: {line}")
                            break
                        else:
                            print(f"⚠ Please enter a number (entered: '{line}')")
                            print("⌨️ Enter tempo (50-200) and press Enter: ", end='', flush=True)
                    elif listen_for_keyword:
                        voice_input_result = line
                        input_received = True
                        print(f"⌨️ Keyboard input: {line}")
                        break
                    else:
                        if line.isdigit():
                            voice_input_result = int(line)
                            input_received = True
                            print(f"⌨️ Keyboard input: {line}")
                            break
                        else:
                            print(f"⚠ Please enter a number (entered: '{line}')")
                            if prompt:
                                print(prompt, end='', flush=True)
                            else:
                                print("⌨️ Enter a number and press Enter: ", end='', flush=True)
                except (ValueError, EOFError):
                    continue
            if input_received:
                break
    except KeyboardInterrupt:
        input_received = True


def get_tempo_input(timeout_seconds=15):
    """テンポの音声・キーボード同時入力"""
    global voice_input_result, voice_input_waiting, input_received
    print("\n🎯 Enter tempo (BPM) by voice or keyboard")
    if VOICE_RECOGNITION_AVAILABLE and os.path.exists(VOSK_MODEL_PATH):
        print("   🎤 Voice: say the tempo (e.g. '120', 'fast', 'slow')")
    print("   ⌨️ Keyboard: type a number (50-200) and press Enter")
    print(f"   ⏱️ Timeout: {timeout_seconds}s")

    voice_input_result = None
    voice_input_waiting = True
    input_received = False
    threads = []

    if VOICE_RECOGNITION_AVAILABLE and os.path.exists(VOSK_MODEL_PATH):
        voice_thread = threading.Thread(target=voice_input_listener_thread,
                                       args=(timeout_seconds, True, False, 'tempo'))
        voice_thread.daemon = True
        voice_thread.start()
        threads.append(voice_thread)
        print("🎤 Voice recognition started...")

    keyboard_thread = threading.Thread(target=keyboard_input_listener_thread, args=(True, False, ""))
    keyboard_thread.daemon = True
    keyboard_thread.start()
    threads.append(keyboard_thread)

    start_time = time.time()
    while not input_received and (time.time() - start_time) < timeout_seconds:
        time.sleep(0.1)

    voice_input_waiting = False
    input_received = True
    time.sleep(0.2)

    if voice_input_result is not None and 50 <= voice_input_result <= 200:
        print(f"✅ Tempo entered: {voice_input_result} BPM")
        return voice_input_result
    elif voice_input_result is not None:
        print(f"⚠ Invalid tempo (must be 50-200)")
        return None
    else:
        print("⏰ Timeout or invalid input")
        return None


def get_keyword_input(mode='composer', timeout_seconds=20):
    """検索キーワードの音声・キーボード同時入力"""
    global voice_input_result, voice_input_waiting, input_received

    mode_names = {
        'composer': 'composer',
        'performer': 'performer',
        'conductor': 'conductor',
        'genre': 'genre',
        'mood': 'mood'
    }
    mode_name = mode_names.get(mode, mode)

    print(f"\n🔍 Enter {mode_name} by voice or keyboard")
    if VOICE_RECOGNITION_AVAILABLE and os.path.exists(VOSK_MODEL_PATH):
        print(f"   🎤 Voice: say the {mode_name} name (e.g. 'Beethoven', 'Berlin')")
    print(f"   ⌨️ Keyboard: type the {mode_name} name and press Enter")
    print(f"   ⏱️ Timeout: {timeout_seconds}s")

    voice_input_result = None
    voice_input_waiting = True
    input_received = False
    threads = []

    if VOICE_RECOGNITION_AVAILABLE and os.path.exists(VOSK_MODEL_PATH):
        voice_thread = threading.Thread(target=voice_input_listener_thread,
                                       args=(timeout_seconds, False, True, mode))
        voice_thread.daemon = True
        voice_thread.start()
        threads.append(voice_thread)
        print("🎤 Voice recognition started...")

    keyboard_thread = threading.Thread(target=keyboard_input_listener_thread,
                                       args=(False, True, ""))
    keyboard_thread.daemon = True
    keyboard_thread.start()
    threads.append(keyboard_thread)

    start_time = time.time()
    while not input_received and (time.time() - start_time) < timeout_seconds:
        time.sleep(0.1)

    voice_input_waiting = False
    input_received = True
    time.sleep(0.2)

    if voice_input_result and isinstance(voice_input_result, str):
        print(f"✅ {mode_name} entered: {voice_input_result}")
        return voice_input_result
    else:
        print("⏰ Timeout or invalid input")
        return None
    # -*- coding: utf-8 -*-
"""
musicaplayerg27.py - Part 3/4
検索・選曲機能とジャケット画像選曲機能
"""

# ===== 選曲・検索機能 =====

def get_available_options(mode='composer', db=None):
    """Gets the available choices in the database. If db is given it is used (for the GUI candidate API; loaded as before when omitted)"""
    if db is None:
        db = safe_load_database()
    if not db:
        return []

    options = {}

    for track in db:
        if mode == 'composer':
            value = track.get('composer', 'Unknown')
        elif mode == 'performer':
            value = track.get('performer', 'Unknown')
            if value == 'Unknown':
                value = track.get('artist', 'Unknown')
        elif mode == 'conductor':
            value = track.get('conductor', 'Unknown')
        elif mode == 'genre':
            value = track.get('genre', 'Unknown')
        elif mode == 'mood':
            value = track.get('mood', 'Unknown')
        else:
            continue

        if value and value != 'Unknown':
            options[value] = options.get(value, 0) + 1

    sorted_options = sorted(options.items(), key=lambda x: x[1], reverse=True)
    return sorted_options


def curses_search_select(stdscr, options, mode='composer'):
    """cursesを使用したリアルタイム検索UI"""
    curses.curs_set(1)
    curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)
    
    mode_names = {
        'composer': 'composer',
        'performer': 'performer',
        'conductor': 'conductor',
        'genre': 'genre',
        'mood': 'mood'
    }
    mode_name = mode_names.get(mode, mode)
    
    search_text = ""
    selected_idx = 0
    scroll_offset = 0
    
    while True:
        stdscr.clear()
        height, width = stdscr.getmaxyx()
        
        if search_text:
            matches = [(name, count) for name, count in options 
                      if search_text.lower() in name.lower()]
        else:
            matches = options
        
        if matches:
            selected_idx = max(0, min(selected_idx, len(matches) - 1))
        else:
            selected_idx = 0
        
        display_count = min(height - 7, 20)
        if selected_idx < scroll_offset:
            scroll_offset = selected_idx
        elif selected_idx >= scroll_offset + display_count:
            scroll_offset = selected_idx - display_count + 1
        
        try:
            header = f"🔍 {mode_name}検索"
            stdscr.addstr(0, 0, header[:width-1], curses.A_BOLD)
            
            search_display = f"検索語: {search_text}_"
            stdscr.addstr(1, 0, search_display[:width-1])
            
            result_info = f"該当: {len(matches)}件"
            if len(matches) > display_count:
                result_info += f" (表示: {scroll_offset+1}-{min(scroll_offset+display_count, len(matches))})"
            stdscr.addstr(2, 0, result_info[:width-1])
            
            stdscr.addstr(3, 0, "="*min(60, width-1))
        except:
            pass
        
        if not matches:
            try:
                stdscr.addstr(5, 0, "❌ 該当する項目がありません", curses.A_DIM)
            except:
                pass
        else:
            for i in range(display_count):
                list_idx = scroll_offset + i
                if list_idx < len(matches):
                    name, count = matches[list_idx]
                    line = f" {list_idx+1:3d}. {name[:45]:45} ({count:3d}曲)"
                    
                    try:
                        if list_idx == selected_idx:
                            stdscr.addstr(4+i, 0, "▶" + line[:width-2], curses.color_pair(1) | curses.A_BOLD)
                        else:
                            stdscr.addstr(4+i, 0, " " + line[:width-2])
                    except:
                        pass
        
        try:
            footer_line = height - 2
            stdscr.addstr(footer_line, 0, "="*min(60, width-1))
            
            controls = "↑↓:選択移動 | Enter:決定 | BackSpace:削除 | Esc/Ctrl+C:戻る"
            stdscr.addstr(footer_line + 1, 0, controls[:width-1], curses.A_REVERSE)
        except:
            pass
        
        stdscr.refresh()
        
        try:
            key = stdscr.getch()
        except:
            continue
        
        if key == 27:
            return None
        elif key == 3:
            return None
        elif key == 10 or key == curses.KEY_ENTER:
            if matches and 0 <= selected_idx < len(matches):
                return matches[selected_idx][0]
        elif key == curses.KEY_UP:
            if selected_idx > 0:
                selected_idx -= 1
        elif key == curses.KEY_DOWN:
            if matches and selected_idx < len(matches) - 1:
                selected_idx += 1
        elif key == curses.KEY_PPAGE:
            selected_idx = max(0, selected_idx - display_count)
        elif key == curses.KEY_NPAGE:
            if matches:
                selected_idx = min(len(matches) - 1, selected_idx + display_count)
        elif key == curses.KEY_HOME:
            selected_idx = 0
            scroll_offset = 0
        elif key == curses.KEY_END:
            if matches:
                selected_idx = len(matches) - 1
        elif key == curses.KEY_BACKSPACE or key == 127 or key == 8:
            if search_text:
                search_text = search_text[:-1]
                selected_idx = 0
                scroll_offset = 0
        elif key == 330:
            search_text = ""
            selected_idx = 0
            scroll_offset = 0
        elif 32 <= key <= 126:
            search_text += chr(key)
            selected_idx = 0
            scroll_offset = 0


def interactive_search_with_curses(options, mode='composer'):
    """cursesラッパー関数(エラーハンドリング付き)"""
    mode_names = {
        'composer': 'composer',
        'performer': 'performer',
        'conductor': 'conductor',
        'genre': 'genre',
        'mood': 'mood'
    }
    mode_name = mode_names.get(mode, mode)
    
    if not options:
        print(f"⚠️ No {mode_name} data in database")
        return None
    
    try:
        result = curses.wrapper(curses_search_select, options, mode)
        print("\n")
        return result
    except KeyboardInterrupt:
        print("\n⚠️ Search cancelled")
        return None
    except Exception as e:
        print(f"\n⚠️ Search UI error: {e}")
        return None


def get_tracks_by_tempo(target_tempo, tolerance=10, limit=200):
    """テンポで楽曲を検索"""
    db = safe_load_database()
    if not db:
        return []

    tracks = []
    min_tempo = target_tempo - tolerance
    max_tempo = target_tempo + tolerance
    unique_paths = set()

    for track in db:
        features = track.get('features', {})
        track_tempo = features.get('tempo', 0)
        if min_tempo <= track_tempo <= max_tempo:
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                tracks.append(track)

    random.shuffle(tracks)
    return tracks[:limit]


def get_tracks_by_composer(composer_name, limit=200):
    """作曲家で楽曲を検索"""
    db = safe_load_database()
    if not db:
        return []

    tracks = []
    unique_paths = set()

    for track in db:
        composer = track.get('composer', '')
        if composer.lower() == composer_name.lower():
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                tracks.append(track)

    if not tracks:
        for track in db:
            composer = track.get('composer', '')
            composer_words = set(composer.lower().split())
            search_words = set(composer_name.lower().split())
            if search_words.issubset(composer_words) or composer_name.lower() in composer.lower():
                path = track.get('path')
                if path and path not in unique_paths:
                    unique_paths.add(path)
                    tracks.append(track)

    random.shuffle(tracks)
    return tracks[:limit]


def get_tracks_by_performer(performer_name, limit=200):
    """演奏者で楽曲を検索"""
    db = safe_load_database()
    if not db:
        return []

    tracks = []
    unique_paths = set()

    for track in db:
        performer = track.get('performer', '')
        artist = track.get('artist', '')

        if performer.lower() == performer_name.lower() or artist.lower() == performer_name.lower():
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                tracks.append(track)

    if not tracks:
        for track in db:
            performer = track.get('performer', '')
            artist = track.get('artist', '')

            performer_words = set(performer.lower().split())
            artist_words = set(artist.lower().split())
            search_words = set(performer_name.lower().split())

            if search_words.issubset(performer_words) or search_words.issubset(artist_words) or performer_name.lower() in performer.lower() or performer_name.lower() in artist.lower():
                path = track.get('path')
                if path and path not in unique_paths:
                    unique_paths.add(path)
                    tracks.append(track)

    random.shuffle(tracks)
    return tracks[:limit]


def get_tracks_by_conductor(conductor_name, limit=200):
    """指揮者で楽曲を検索"""
    db = safe_load_database()
    if not db:
        return []

    tracks = []
    unique_paths = set()

    for track in db:
        conductor = track.get('conductor', '')
        if conductor.lower() == conductor_name.lower():
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                tracks.append(track)

    if not tracks:
        for track in db:
            conductor = track.get('conductor', '')
            conductor_words = set(conductor.lower().split())
            search_words = set(conductor_name.lower().split())

            if search_words.issubset(conductor_words) or conductor_name.lower() in conductor.lower():
                path = track.get('path')
                if path and path not in unique_paths:
                    unique_paths.add(path)
                    tracks.append(track)

    random.shuffle(tracks)
    return tracks[:limit]


def get_tracks_by_genre(genre_name, limit=200):
    """ジャンルで楽曲を検索"""
    db = safe_load_database()
    if not db:
        return []

    tracks = []
    unique_paths = set()

    for track in db:
        genre = track.get('genre', '')
        if genre.lower() == genre_name.lower():
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                tracks.append(track)

    if not tracks:
        for track in db:
            genre = track.get('genre', '')
            genre_words = set(genre.lower().split())
            search_words = set(genre_name.lower().split())

            if search_words.issubset(genre_words) or genre_name.lower() in genre.lower():
                path = track.get('path')
                if path and path not in unique_paths:
                    unique_paths.add(path)
                    tracks.append(track)

    random.seed(time.time())
    random.shuffle(tracks)
    random.seed()
    return tracks[:limit]


def get_tracks_by_mood(mood_name, limit=200):
    """ムードで楽曲を検索"""
    db = safe_load_database()
    if not db:
        return []

    tracks = []
    unique_paths = set()

    for track in db:
        mood = track.get('mood', '')
        if mood.lower() == mood_name.lower():
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                tracks.append(track)

    if not tracks:
        for track in db:
            mood = track.get('mood', '')
            mood_words = set(mood.lower().split())
            search_words = set(mood_name.lower().split())

            if search_words.issubset(mood_words) or mood_name.lower() in mood.lower():
                path = track.get('path')
                if path and path not in unique_paths:
                    unique_paths.add(path)
                    tracks.append(track)

    random.shuffle(tracks)
    return tracks[:limit]


def get_tracks_by_keyword(keyword, limit=200, debug=False, db=None):
    """Searches tracks by keyword across all fields (if db is given, that DB is used; loaded as before when omitted)"""
    if db is None:
        db = safe_load_database()
    if not db:
        return []

    tracks = []
    unique_paths = set()
    keyword_lower = keyword.lower()
    
    match_fields = {'title': 0, 'artist': 0, 'composer': 0, 'performer': 0, 
                   'conductor': 0, 'genre': 0, 'mood': 0, 'filename': 0, 'path': 0}

    for track in db:
        path = track.get('path', '')
        if path in unique_paths or not path:
            continue
        
        title = (track.get('title') or '').lower()
        artist = (track.get('artist') or '').lower()
        composer = (track.get('composer') or '').lower()
        performer = (track.get('performer') or '').lower()
        conductor = (track.get('conductor') or '').lower()
        genre = (track.get('genre') or '').lower()
        mood = (track.get('mood') or '').lower()
        filename = os.path.basename(path).lower()
        fullpath = path.lower()
        
        matched = False
        match_reason = []
        
        if keyword_lower in title:
            matched = True
            match_reason.append('title')
            match_fields['title'] += 1
        if keyword_lower in artist:
            matched = True
            match_reason.append('artist')
            match_fields['artist'] += 1
        if keyword_lower in composer:
            matched = True
            match_reason.append('composer')
            match_fields['composer'] += 1
        if keyword_lower in performer:
            matched = True
            match_reason.append('performer')
            match_fields['performer'] += 1
        if keyword_lower in conductor:
            matched = True
            match_reason.append('conductor')
            match_fields['conductor'] += 1
        if keyword_lower in genre:
            matched = True
            match_reason.append('genre')
            match_fields['genre'] += 1
        if keyword_lower in mood:
            matched = True
            match_reason.append('mood')
            match_fields['mood'] += 1
        if keyword_lower in filename:
            matched = True
            match_reason.append('filename')
            match_fields['filename'] += 1
        if keyword_lower in fullpath:
            matched = True
            match_reason.append('path')
            match_fields['path'] += 1
        
        if matched:
            unique_paths.add(path)
            track['_match_reason'] = match_reason
            tracks.append(track)
            
            if debug and len(tracks) <= 5:
                print(f"\n  [Match {len(tracks)}] {match_reason}:")
                print(f"    Title: {track.get('title', 'N/A')}")
                print(f"    Artist: {track.get('artist', 'N/A')}")
                print(f"    Filename: {filename}")

    if debug:
        print(f"\n🔍 Search stats (keyword: '{keyword}'):")
        print(f"  Total matches: {len(tracks)}")
        print(f"  By field:")
        for field, count in match_fields.items():
            if count > 0:
                print(f"    {field}: {count}")

    random.shuffle(tracks)
    return tracks[:limit]


def get_tracks_by_mood_group(group_name, limit=200):
    """ムードグループで検索"""
    moods = MOOD_GROUPS.get(group_name, [])
    if not moods:
        print(f"⚠️ Unknown mood group: {group_name}")
        return []
    
    all_tracks = []
    unique_paths = set()
    
    for mood in moods:
        mood_tracks = get_tracks_by_mood(mood, limit=limit*2)
        for track in mood_tracks:
            path = track.get('path')
            if path and path not in unique_paths:
                unique_paths.add(path)
                all_tracks.append(track)
    
    random.shuffle(all_tracks)
    return all_tracks[:limit]


def match_track_with_filters(track, filters):
    """単一トラックが指定された複数フィルタに一致するかを判定する"""
    if 'tempo' in filters and filters['tempo'] is not None:
        target, tolerance = filters['tempo']
        track_tempo = track.get('features', {}).get('tempo', 0)
        if not (target - tolerance <= track_tempo <= target + tolerance):
            return False

    if 'composer' in filters and filters['composer']:
        wanted = filters['composer'].lower()
        composer = (track.get('composer') or '').lower()
        if composer == '' or (wanted not in composer and not set(wanted.split()).issubset(set(composer.split()))):
            return False

    if 'performer' in filters and filters['performer']:
        wanted = filters['performer'].lower()
        performer = (track.get('performer') or '').lower()
        artist = (track.get('artist') or '').lower()
        if performer == '' and artist == '':
            return False
        if wanted not in performer and wanted not in artist and not set(wanted.split()).issubset(set(performer.split())) and not set(wanted.split()).issubset(set(artist.split())):
            return False

    if 'conductor' in filters and filters['conductor']:
        wanted = filters['conductor'].lower()
        conductor = (track.get('conductor') or '').lower()
        if conductor == '' or (wanted not in conductor and not set(wanted.split()).issubset(set(conductor.split()))):
            return False

    if 'genre' in filters and filters['genre']:
        wanted = filters['genre'].lower()
        genre = (track.get('genre') or '').lower()
        if genre == '' or (wanted not in genre and not set(wanted.split()).issubset(set(genre.split()))):
            return False

    if 'mood' in filters and filters['mood']:
        wanted = filters['mood'].lower()
        mood = (track.get('mood') or '').lower()
        if mood == '' or (wanted not in mood and not set(wanted.split()).issubset(set(mood.split()))):
            return False
    
    # ★★★ キーワード検索を追加 ★★★
    if 'keyword' in filters and filters['keyword']:
        keyword = filters['keyword'].lower()
        # タイトル、アーティスト、アルバム、作曲家、演奏者、指揮者、ジャンルから検索
        title = (track.get('title') or '').lower()
        artist = (track.get('artist') or '').lower()
        album = (track.get('album') or '').lower()
        composer = (track.get('composer') or '').lower()
        performer = (track.get('performer') or '').lower()
        conductor = (track.get('conductor') or '').lower()
        genre = (track.get('genre') or '').lower()
        
        # いずれかのフィールドにキーワードが含まれているかチェック
        if not (keyword in title or keyword in artist or keyword in album or 
                keyword in composer or keyword in performer or keyword in conductor or keyword in genre):
            return False
    
    return True


def get_tracks_by_filters(filters, limit=200, db=None):
    """Returns the tracks matching multiple conditions (filters) (if db is given, that DB is used; loaded as before when omitted)"""
    if db is None:
        db = safe_load_database()
    if not db:
        return []

    results = []
    unique_paths = set()
    for track in db:
        path = track.get('path')
        if not path or path in unique_paths:
            continue
        try:
            if match_track_with_filters(track, filters):
                unique_paths.add(path)
                results.append(track)
        except Exception:
            continue

    random.shuffle(results)
    return results[:limit]


def show_mood_statistics():
    """データベース内のムード分布を表示"""
    db = safe_load_database()
    if not db:
        print("⚠️ Could not load database")
        return
    
    mood_count = {}
    for track in db:
        mood = track.get('mood', 'Unknown')
        mood_count[mood] = mood_count.get(mood, 0) + 1
    
    total = len(db)
    print("\n" + "="*60)
    print("📊 Mood distribution statistics")
    print("="*60)
    
    mood_names = {
        'happy': '😊 Happy',
        'calm': '😌 Calm', 
        'energetic': '⚡ Energetic',
        'melancholy': '😢 Melancholy',
        'intense': '🔥 Intense',
        'ambient': '🌫️ Ambient',
        'moderate': '😐 Moderate',
        'Unknown': '❓ Unclassified'
    }
    
    for mood, count in sorted(mood_count.items(), key=lambda x: x[1], reverse=True):
        percentage = (count / total) * 100
        mood_display = mood_names.get(mood, mood)
        bar_length = int(percentage / 2)
        bar = '█' * bar_length
        color, reset = get_mood_color(mood)
        print(f"  {mood_display:20} {color}{bar}{reset} {count:4} tracks ({percentage:5.1f}%)")
    
    print("="*60)
    print(f"Total: {total} tracks\n")


# ===== ジャケット画像選曲機能 =====

def collect_album_covers(tracks, limit=500):
    """トラックリストからアルバムジャケット画像を収集（厳格版）"""
    folder_images = {}
    
    print(f"🔍 Collecting cover art from {len(tracks)} tracks...")
    
    # 渡されたトラックだけを使用
    for track in tracks:
        track_path = track.get('path')
        if not track_path or not os.path.exists(track_path):
            continue
        
        folder = os.path.dirname(track_path)
        
        if folder in folder_images:
            # 同じフォルダの曲を追加
            folder_images[folder][1].append(track)
            continue
        
        image_path = find_cover_image_safe(track_path)
        if image_path:
            # 新しいフォルダとして追加（渡されたトラックのみ）
            folder_images[folder] = (image_path, [track])
    
    result = []
    for folder, (image_path, track_list) in folder_images.items():
        # track_listには渡されたtracksの中の曲だけが含まれる
        result.append((image_path, folder, len(track_list)))
    
    # 曲数の多い順にソート
    result.sort(key=lambda x: x[2], reverse=True)
    
    print(f"✅ Found {len(result)} album folder(s)")
    
    # デバッグ：最初の5個を表示
    if result:
        print("📁 Discovered albums (top 5):")
        for i, (img, folder, count) in enumerate(result[:5], 1):
            folder_name = os.path.basename(folder)
            print(f"   {i}. {folder_name[:50]} ({count} tracks)")
    
    return result[:limit]


# 修正箇所: display_album_covers_with_feh関数内
# ブラウザキャッシュクリア機能を追加

def clear_browser_cache():
    """Chromeのキャッシュと閲覧履歴を完全にクリア"""
    try:
        import subprocess
        import os
        import glob
        
        print("\n🧹 Clearing browser cache...")
        
        # Chromeプロセスを全て終了
        subprocess.run(['pkill', '-f', 'chrome'], stderr=subprocess.DEVNULL)
        subprocess.run(['pkill', '-f', 'chromium'], stderr=subprocess.DEVNULL)
        time.sleep(1)
        
        # Chromeキャッシュディレクトリパス
        home = os.path.expanduser('~')
        cache_dirs = [
            f"{home}/.cache/google-chrome",
            f"{home}/.cache/chromium",
            f"{home}/.config/google-chrome/Default/Cache",
            f"{home}/.config/google-chrome/Default/Code Cache",
            f"{home}/.config/chromium/Default/Cache",
            f"{home}/.config/chromium/Default/Code Cache",
        ]
        
        # 履歴ファイルパス
        history_files = [
            f"{home}/.config/google-chrome/Default/History",
            f"{home}/.config/google-chrome/Default/History-journal",
            f"{home}/.config/chromium/Default/History",
            f"{home}/.config/chromium/Default/History-journal",
        ]
        
        # キャッシュディレクトリを削除
        for cache_dir in cache_dirs:
            if os.path.exists(cache_dir):
                try:
                    shutil.rmtree(cache_dir)
                    print(f"  ✓ Deleted: {cache_dir}")
                except Exception as e:
                    print(f"  ⚠️ Failed to delete {cache_dir}: {e}")
        
        # 履歴ファイルを削除
        for hist_file in history_files:
            if os.path.exists(hist_file):
                try:
                    os.remove(hist_file)
                    print(f"  ✓ Deleted: {hist_file}")
                except Exception as e:
                    print(f"  ⚠️ Failed to delete {hist_file}: {e}")
        
        print("✅ Browser cache cleared")
        
    except Exception as e:
        print(f"⚠️ Cache clear error: {e}")


def _kill_stale_chrome_for_profile(profile_dir):
    """
    ★★★ 取り残されたChromeプロセス対策 ★★★
    ターミナルを強制終了した際などに、専用プロファイル(profile_dir)を
    握ったままのChromeプロセスが残っていると、次回起動時にそのプロセスへ
    新しいタブが追加され「タブが2つ開く」原因になる。
    新しいChromeを起動する直前に、同じプロファイルを使っている
    既存プロセスを確実に終了させておく。
    """
    try:
        result = subprocess.run(
            ['pgrep', '-f', f'user-data-dir={profile_dir}'],
            capture_output=True, text=True, timeout=2
        )
        pids = [p for p in result.stdout.split() if p.isdigit()]
        if not pids:
            return
        print(f"🧹 Terminating leftover Chrome processes holding the dedicated profile ({len(pids)})")
        for pid in pids:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            except Exception:
                pass
        time.sleep(0.5)
        # まだ残っていればSIGKILL
        result2 = subprocess.run(
            ['pgrep', '-f', f'user-data-dir={profile_dir}'],
            capture_output=True, text=True, timeout=2
        )
        for pid in result2.stdout.split():
            if pid.isdigit():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except Exception:
                    pass
    except FileNotFoundError:
        # pgrepが無い環境では諦める(致命的ではない)
        pass
    except Exception as e:
        print(f"⚠️ Error while checking for existing Chrome processes: {e}")


def display_album_covers_with_feh(album_covers, keep_browser_open=False, existing_server=None):
    """HTMLギャラリーでアルバムジャケット画像を表示し、クリックまたは番号入力で再生"""
    global web_selection_result, web_server_running, web_server_instance, next_album_selection
    
    if not album_covers:
        print("⚠️ No cover art available to display")
        return None, None
    
    # 一時ディレクトリを作成
    temp_dir = os.path.expanduser('~/music_covers_gallery')
    if not keep_browser_open and os.path.exists(temp_dir):
        try:
            shutil.rmtree(temp_dir)
        except:
            pass
    if not os.path.exists(temp_dir):
        os.makedirs(temp_dir, mode=0o700)
    
    try:
        os.chmod(temp_dir, 0o700)
    except:
        pass
    
    try:
        print(f"\n🖼️  Preparing {len(album_covers)} album covers...")
        
        # 画像をコピー
        image_files = []
        timestamp = int(time.time())
        
        for i, (image_path, folder, track_count) in enumerate(album_covers, 1):
            ext = os.path.splitext(image_path)[1]
            new_name = f"{i:03d}_{timestamp}{ext}"
            new_path = os.path.join(temp_dir, new_name)
            # ★ シンボリックリンクで即座に完了（コピー不要）
            try:
                if os.path.lexists(new_path):
                    os.remove(new_path)
                os.symlink(image_path, new_path)
            except OSError:
                try:
                    shutil.copy2(image_path, new_path)
                    os.chmod(new_path, 0o644)
                except Exception:
                    pass
            # フォルダーパスを追加
            image_files.append((i, new_name, os.path.basename(folder), track_count, folder))
        
        # HTMLギャラリーを生成
        if _GALLERY_SEC['token'] is None:
            _GALLERY_SEC['token'] = _secrets.token_urlsafe(12)
        _GALLERY_SEC['count'] = len(album_covers)
        _GALLERY_SEC['folders'] = set(os.path.realpath(_f) for (_ip, _f, _tc) in album_covers)
        html_content = """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
    <meta http-equiv="Pragma" content="no-cache">
    <meta http-equiv="Expires" content="0">
    <title>アルバムジャケット選択</title>
    <style>
        body {
            background-color: #1a1a1a;
            color: #ffffff;
            font-family: Arial, sans-serif;
            margin: 0;
            padding: 20px;
        }
        .header {
            text-align: center;
            padding: 20px;
            background-color: #2a2a2a;
            border-radius: 10px;
            margin-bottom: 30px;
        }
        .header h1 {
            margin: 0;
            color: #4a9eff;
        }
        .header p {
            margin: 10px 0 0 0;
            color: #aaaaaa;
        }
        .status {
            text-align: center;
            padding: 10px;
            margin-bottom: 20px;
            background-color: #2a2a2a;
            border-radius: 8px;
            color: #4a9eff;
            font-weight: bold;
            display: none;
        }
        .status.show {
            display: block;
        }
        .gallery {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
            gap: 15px;
            padding: 20px;
        }
        .album {
            position: relative;
            cursor: pointer;
            border-radius: 8px;
            overflow: hidden;
            transition: transform 0.2s, box-shadow 0.2s;
            background-color: #2a2a2a;
        }
        .album:hover {
            transform: scale(1.05);
            box-shadow: 0 8px 16px rgba(74, 158, 255, 0.4);
        }
        .album.selected {
            border: 3px solid #4a9eff;
            transform: scale(1.1);
            box-shadow: 0 12px 24px rgba(74, 158, 255, 0.6);
        }
        .album.played {
            opacity: 0.5;
            border: 2px solid #666;
        }
        .album img {
            width: 100%;
            height: 100px;
            object-fit: cover;
            display: block;
        }
        .album-number {
            position: absolute;
            top: 5px;
            right: 5px;
            background-color: rgba(0, 0, 0, 0.8);
            color: #ffffff;
            padding: 3px 8px;
            border-radius: 4px;
            font-weight: bold;
            font-size: 14px;
            border: 2px solid #4a9eff;
        }
        .album-info {
            padding: 10px;
            text-align: center;
            font-size: 12px;
            color: #aaaaaa;
        }
        .played-mark {
            position: absolute;
            top: 50%;
            left: 50%;
            transform: translate(-50%, -50%);
            font-size: 48px;
            color: #4a9eff;
            display: none;
        }
        .album.played .played-mark {
            display: block;
        }
        /* キューパネル */
        .queue-panel {
            position: fixed;
            bottom: 20px;
            right: 20px;
            background-color: #1e2a3a;
            border: 2px solid #4a9eff;
            border-radius: 12px;
            padding: 14px 18px;
            min-width: 240px;
            max-width: 320px;
            max-height: 60vh;
            overflow-y: auto;
            z-index: 500;
            box-shadow: 0 8px 24px rgba(0,0,0,0.6);
        }
        .queue-panel h3 {
            margin: 0 0 10px 0;
            color: #4a9eff;
            font-size: 14px;
        }
        .queue-item {
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 5px 0;
            border-bottom: 1px solid #333;
            font-size: 12px;
            color: #ccc;
        }
        .queue-item:last-child { border-bottom: none; }
        .queue-pos {
            background: #4a9eff;
            color: #fff;
            border-radius: 50%;
            width: 20px;
            height: 20px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 11px;
            flex-shrink: 0;
        }
        .queue-empty {
            color: #666;
            font-size: 12px;
            text-align: center;
        }
        .queue-clear {
            margin-top: 10px;
            width: 100%;
            background: #333;
            color: #aaa;
            border: 1px solid #555;
            border-radius: 6px;
            padding: 4px 8px;
            cursor: pointer;
            font-size: 11px;
        }
        .queue-clear:hover { background: #444; color: #fff; }
        /* コンテキストメニューのスタイル */
        .context-menu {
            display: none;
            position: fixed;
            background-color: #2a2a2a;
            border: 2px solid #4a9eff;
            border-radius: 8px;
            padding: 5px 0;
            z-index: 1000;
            box-shadow: 0 4px 12px rgba(0, 0, 0, 0.5);
            min-width: 200px;
        }
        .context-menu-item {
            padding: 12px 20px;
            cursor: pointer;
            color: #ffffff;
            transition: background-color 0.2s;
        }
        .context-menu-item:hover {
            background-color: #4a9eff;
            color: #1a1a1a;
        }
        .context-menu-item i {
            margin-right: 10px;
            width: 20px;
            display: inline-block;
            text-align: center;
        }
    </style>
</head>
<body>
    <div class="header">
        <h1>🎵 Album Cover Browser</h1>
        <p>Click an album cover to play it</p>
        <p>Right-click an image to open its folder</p>
        <p>全 """ + str(len(album_covers)) + """ albums</p>
    </div>
    <div id="status" class="status">Waiting...</div>
    
    <!-- キューパネル -->
    <div class="queue-panel">
        <h3>📋 Playback Queue</h3>
        <div id="queueList"><div class="queue-empty">Click to add</div></div>
        <button class="queue-clear" onclick="clearQueue()">🗑 Clear queue</button>
    </div>
    
    <!-- コンテキストメニュー -->
    <div id="contextMenu" class="context-menu">
        <div class="context-menu-item" onclick="openFolder()">
            <i>📁</i>Open folder
        </div>
    </div>
    
    <div class="gallery">
"""
        
        for i, filename, folder_name, track_count, folder_path in image_files:
            cache_buster = f"?v={timestamp}"
            # フォルダーパスをエスケープしてdata属性に追加
            escaped_folder = _htmlmod.escape(folder_path, quote=True)
            html_content += f"""
        <div class="album" id="album-{i}" onclick="selectAlbum({i}, this)" data-folder="{escaped_folder}" data-name="{_htmlmod.escape(folder_name[:40], quote=True)}">
            <img src="{_htmlmod.escape(filename, quote=True)}{cache_buster}" alt="Album {i}">
            <div class="album-number">{i}</div>
            <div class="album-info">{track_count} tracks</div>
            <div class="played-mark">✓</div>
        </div>
"""
        
        html_content += """
    </div>
    <script>
        let playedAlbums = [];
        let queueList = [];       // { num, name } の順序付きキュー
        let currentContextFolder = '';
        
        function renderQueue() {
            const el = document.getElementById('queueList');
            if (queueList.length === 0) {
                el.innerHTML = '<div class="queue-empty">Click to add</div>';
                return;
            }
            el.innerHTML = '';
            queueList.forEach(function(item, idx) {
                const row = document.createElement('div');
                row.className = 'queue-item';
                const pos = document.createElement('span');
                pos.className = 'queue-pos';
                pos.textContent = String(idx + 1);
                const nm = document.createElement('span');
                nm.textContent = item.name || ('Album ' + item.num);
                row.appendChild(pos);
                row.appendChild(nm);
                el.appendChild(row);
            });
        }
        
        function clearQueue() {
            queueList = [];
            renderQueue();
        }
        
        function selectAlbum(number, el) {
            const name = el ? el.getAttribute('data-name') : ('Album ' + number);
            
            // キューに追加
            queueList.push({ num: number, name: name });
            renderQueue();
            
            // ステータス表示
            document.getElementById('status').textContent =
                'Added album ' + number + ' to queue (total: ' + queueList.length + ')';
            document.getElementById('status').classList.add('show');
            
            // 選択ハイライト
            document.querySelectorAll('.album').forEach(function(a) {
                a.classList.remove('selected');
            });
            if (el) el.classList.add('selected');
            
            playedAlbums.push(number);
            document.getElementById('album-' + number).classList.add('played');
            
            localStorage.setItem('selected_album', number);
            
            // サーバーに送信
            fetch('select.php?num=' + number + '&t=__QJI_TOKEN__', {method: 'POST'})
                .catch(function() {});
            
            setTimeout(function() {
                document.getElementById('status').textContent =
                'Queue: ' + queueList.length + ' — click more to add';
            }, 2000);
        }
        
        // コンテキストメニューの表示制御
        function showContextMenu(event, folder) {
            event.preventDefault();
            event.stopPropagation();
            
            const menu = document.getElementById('contextMenu');
            currentContextFolder = folder;
            
            menu.style.display = 'block';
            menu.style.left = event.pageX + 'px';
            menu.style.top = event.pageY + 'px';
        }
        
        // コンテキストメニューを閉じる
        function hideContextMenu() {
            document.getElementById('contextMenu').style.display = 'none';
        }
        
        // フォルダーを開く
        function openFolder() {
            if (currentContextFolder) {
                fetch('open_folder.php?path=' + encodeURIComponent(currentContextFolder) + '&t=__QJI_TOKEN__', {method: 'POST'})
                    .then(response => {
                        document.getElementById('status').textContent = 'Folder opened';
                        document.getElementById('status').classList.add('show');
                        setTimeout(function() {
                            document.getElementById('status').classList.remove('show');
                        }, 2000);
                    })
                    .catch(function() {});
            }
            hideContextMenu();
        }
        
        // すべてのアルバムに右クリックイベントを追加
        document.querySelectorAll('.album').forEach(function(albumEl) {
            albumEl.addEventListener('contextmenu', function(e) {
                showContextMenu(e, this.getAttribute('data-folder'));
            });
        });
        
        // ページ全体でクリックしたらメニューを閉じる
        document.addEventListener('click', hideContextMenu);
        
        localStorage.removeItem('selected_album');
        renderQueue();
    </script>
</body>
</html>
"""
        
        html_content = html_content.replace('__QJI_TOKEN__', _GALLERY_SEC['token'])
        html_file = os.path.join(temp_dir, 'gallery.html')
        with open(html_file, 'w', encoding='utf-8') as f:
            f.write(html_content)
        
        try:
            os.chmod(html_file, 0o600)
        except:
            pass
        
        # ★★★ サーバーの再利用ロジック ★★★
        server_port = 8765
        
        # 既存のサーバーがあればそれを使用
        if existing_server is None:
            class SelectionHandler(SimpleHTTPRequestHandler):
                timeout = 10  # drop connections that stall while being read, after a while

                def _host_ok(self):
                    host = (self.headers.get('Host') or '').strip().lower()
                    port = self.server.server_address[1]
                    return host in (f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}')

                def _deny(self, code=403):
                    try:
                        self.send_response(code)
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                    except Exception:
                        pass

                def list_directory(self, path):
                    self.send_error(404, 'Not Found')
                    return None

                def do_GET(self):
                    if not self._host_ok():
                        return self._deny(403)
                    super().do_GET()

                def do_HEAD(self):
                    if not self._host_ok():
                        return self._deny(403)
                    super().do_HEAD()

                def do_POST(self):
                    global web_selection_result, next_album_selection
                    if not self._host_ok():
                        return self._deny(403)
                    import urllib.parse as _upm
                    _qq = _upm.parse_qs(_upm.urlparse(self.path).query)
                    if not _token_ok((_qq.get('t') or [''])[0], _GALLERY_SEC['token']):
                        return self._deny(403)
                    if 'select.php' in self.path:
                        import urllib.parse
                        query = urllib.parse.urlparse(self.path).query
                        params = urllib.parse.parse_qs(query)
                        if 'num' in params:
                            try:
                                num = int(params['num'][0])
                            except ValueError:
                                return self._deny(400)
                            if not (1 <= num <= _GALLERY_SEC['count']) or len(next_album_selection) >= 500:
                                return self._deny(400)
                            next_album_selection.append(num)
                            web_selection_result = num  # 互換性のため残す
                            q_len = len(next_album_selection)
                            print(f"\n🖱️ Album {num} added to queue via browser (queue: {q_len})")
                    
                    # フォルダーを開く処理
                    elif 'open_folder.php' in self.path:
                        import urllib.parse
                        query = urllib.parse.urlparse(self.path).query
                        params = urllib.parse.parse_qs(query)
                        if 'path' in params:
                            folder_path = params['path'][0]
                            if os.path.realpath(folder_path) not in _GALLERY_SEC['folders']:
                                return self._deny(403)
                            print(f"\n📁 Opening folder: {folder_path}")
                            try:
                                # ファイルマネージャーでフォルダーを開く
                                if os.path.exists(folder_path):
                                    # Linuxの一般的なファイルマネージャーを試行
                                    for fm in ['xdg-open', 'nautilus', 'dolphin', 'thunar', 'pcmanfm', 'nemo']:
                                        if shutil.which(fm):
                                            subprocess.Popen([fm, folder_path], 
                                                           stdout=subprocess.DEVNULL, 
                                                           stderr=subprocess.DEVNULL)
                                            print(f"✅ Folder opened with {fm}")
                                            break
                                else:
                                    print(f"⚠️ Folder not found: {folder_path}")
                            except Exception as e:
                                print(f"⚠️ Could not open folder: {e}")
                    
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'OK')
                
                def log_message(self, format, *args):
                    pass
            
            web_server_running = True
            web_selection_result = None
            
            def run_server():
                global web_server_instance
                os.chdir(temp_dir)
                # ★★★ SO_REUSEADDRオプションを追加 ★★★
                socketserver.TCPServer.allow_reuse_address = True
                try:
                    with socketserver.TCPServer(("127.0.0.1", server_port), SelectionHandler) as httpd:
                        web_server_instance = httpd
                        httpd.timeout = 1
                        while web_server_running:
                            httpd.handle_request()
                except OSError as e:
                    if e.errno == 98:  # Address already in use
                        print(f"⚠️ Port {server_port} is already in use — reusing existing server.")
                    else:
                        raise
            
            server_thread = threading.Thread(target=run_server, daemon=True)
            server_thread.start()
            time.sleep(0.5)  # サーバー起動待ち
        else:
            print("♻️ Reusing existing server")
        
        print("=" * 60)
        print("📋 Album list (number and track count):")
        for i, (image_path, folder, track_count) in enumerate(album_covers, 1):
            folder_name = os.path.basename(folder)
            print(f"  {i:3d}. {folder_name[:60]:60} ({track_count} tracks)")
        
        print("\n" + "=" * 60)
        print(f"💡 Open in browser: http://127.0.0.1:{server_port}/gallery.html")
        print("=" * 60)
        print("🎵 How to use:")
        print("   1. Open the URL above in a browser")
        print("   2. Click a cover art image → playback starts immediately")
        print("   3. Or type a number directly in this terminal")
        print("   4. Enter 'q' or 'back' to exit")
        print("=" * 60)
        
        browser_url = f"http://127.0.0.1:{server_port}/gallery.html"
        browser_process = None
        
        profile_dir = os.path.expanduser('~/music_player_chrome_profile')
        
        chrome_options = [
            f'--user-data-dir={profile_dir}',
            '--disable-cache',
            '--disk-cache-size=1',
            '--no-first-run',
            '--no-default-browser-check',
            f'--app={browser_url}'
        ]
        
        if not keep_browser_open:
            # ★ 新規起動前に、取り残された同一プロファイルのChromeを掃除
            #   (プロセスが残っていた場合の保険として引き続き実施)
            _kill_stale_chrome_for_profile(profile_dir)
            for browser in ['google-chrome', 'chromium-browser', 'chromium', 'chrome']:
                browser_path = shutil.which(browser)
                if browser_path:
                    try:
                        browser_process = subprocess.Popen(
                            [browser_path] + chrome_options,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True
                        )
                        print(f"\n🌐 Browser ({browser}) opened with dedicated profile")
                        break
                    except Exception as e:
                        print(f"⚠️ Failed to launch {browser}: {e}")
                        continue
        
        if not browser_process and not keep_browser_open:
            print("\n💡 Browser did not open automatically")
            print(f"   Open manually: {browser_url}")
        
        print("\n⏳ Waiting for a click or number input...")
        
        selected_index = None
        
        try:
            while selected_index is None:
                if _gui_jacket_abort:   # GUI補助アプリからの依頼 → 選択を待たずに戻る
                    print("\n🖥️ [GUI] Returning to the main menu")
                    break
                if next_album_selection:
                    num = next_album_selection.pop(0)
                    candidate = num - 1
                    if 0 <= candidate < len(album_covers):
                        selected_folder = album_covers[candidate][1]
                        remaining = len(next_album_selection)
                        print(f"✅ Browser selected: {os.path.basename(selected_folder)} ({album_covers[candidate][2]} tracks)")
                        if remaining > 0:
                            print(f"   📋 {remaining} item(s) in queue")
                        selected_index = candidate
                        break
                    else:
                        print(f"⚠️ Invalid selection: {num}")
                        selected_index = None
                
                if select.select([sys.stdin], [], [], 0.1)[0]:
                    try:
                        choice = sys.stdin.readline().strip()
                        
                        if choice.lower() == 'q' or choice.lower() == 'back':
                            print("⚠️ Selection cancelled")
                            break
                        
                        if choice.isdigit():
                            idx = int(choice) - 1
                            if 0 <= idx < len(album_covers):
                                selected_index = idx
                                selected_folder = album_covers[idx][1]
                                print(f"✅ Selected by number: {os.path.basename(selected_folder)} ({album_covers[idx][2]} tracks)")
                                break
                            else:
                                print(f"⚠️ Enter a number from 1 to {len(album_covers)}")
                        else:
                            if choice:
                                print("⚠️ Please enter a number")
                    
                    except (EOFError, KeyboardInterrupt):
                        print("\n⚠️ Selection cancelled")
                        break
                
                time.sleep(0.1)
        
        finally:
            pass  # サーバーとブラウザは維持
        
        return selected_index, browser_process
    
    except Exception as e:
        print(f"⚠️ Error: {e}")
        import traceback
        traceback.print_exc()
        return None, None


def get_recently_added_folders(n=10, quiet=False):
    """
    MUSIC_DIRSの中から最近追加されたアルバムフォルダを最大n個返す。
    ★高速化版★ 2段階方式:
      Phase1: フォルダのmtime(stat1回)だけで候補を絞る
      Phase2: 上位候補フォルダのみファイルctimeを確認
    さらに重複パスを除去してスキャンを最小化。
    ~/A のような明示指定フォルダは必ずPhase2対象に含める。
    """
    _say = (lambda *a, **k: None) if quiet else print   # GUI用: 表示なしで使える
    EXPAND_ROOTS = {'/media', '/mnt', os.path.expanduser('~/Desktop')}

    # Step0: MUSIC_DIRSを展開しつつ重複・包含関係を除去
    raw_dirs = []
    for d in MUSIC_DIRS:
        if not os.path.isdir(d):
            continue
        if d in EXPAND_ROOTS:
            try:
                for sub in os.listdir(d):
                    sub_path = os.path.join(d, sub)
                    if os.path.isdir(sub_path):
                        raw_dirs.append(sub_path)
            except OSError:
                pass
        else:
            raw_dirs.append(d)

    raw_dirs = sorted(set(raw_dirs))
    search_dirs = []
    for d in raw_dirs:
        dominated = any(
            d != other and d.startswith(other.rstrip('/') + '/')
            for other in raw_dirs
        )
        if not dominated:
            search_dirs.append(d)

    _say(f"  📂 Scanning {len(search_dirs)} drive(s)")

    # Phase1: フォルダmtime(stat1回)だけで候補を絞る
    PHASE1_CANDIDATE_MULT = 8
    folder_dir_mtime = {}

    for search_dir in search_dirs:
        for root, dirs, files in os.walk(search_dir):
            dirs.sort()
            if files:
                try:
                    dir_mt = os.stat(root).st_mtime
                    folder_dir_mtime[root] = dir_mt
                except OSError:
                    pass

    if not folder_dir_mtime:
        return []

    sorted_by_dir_mtime = sorted(
        folder_dir_mtime.items(), key=lambda x: x[1], reverse=True
    )
    top_candidate_folders = [f for f, _ in sorted_by_dir_mtime[:n * PHASE1_CANDIDATE_MULT]]

    _say(f"  🔍 Phase 1 candidates: {len(top_candidate_folders)} folder(s) → Phase 2 detail check")

    # Phase2: 候補フォルダのみファイルctimeを確認
    folder_ctimes = {}
    for folder in top_candidate_folders:
        try:
            files_in_folder = os.listdir(folder)
        except OSError:
            continue
        newest_ctime = 0.0
        has_audio = False
        for fname in files_in_folder:
            if fname.lower().endswith(SUPPORTED_EXTENSIONS):
                fpath = os.path.join(folder, fname)
                try:
                    ct = os.stat(fpath).st_ctime
                    has_audio = True
                    if ct > newest_ctime:
                        newest_ctime = ct
                except OSError:
                    pass
        if has_audio:
            folder_ctimes[folder] = newest_ctime

    if not folder_ctimes:
        _say("  ⚠️ Phase 2 found no music folders — falling back to full scan...")
        for search_dir in search_dirs:
            for root, dirs, files in os.walk(search_dir):
                newest_ctime = 0.0
                has_audio = False
                for fname in files:
                    if fname.lower().endswith(SUPPORTED_EXTENSIONS):
                        fpath = os.path.join(root, fname)
                        try:
                            ct = os.stat(fpath).st_ctime
                            has_audio = True
                            if ct > newest_ctime:
                                newest_ctime = ct
                        except OSError:
                            pass
                if has_audio:
                    folder_ctimes[root] = newest_ctime

    if not folder_ctimes:
        return []

    sorted_folders = sorted(folder_ctimes.items(), key=lambda x: x[1], reverse=True)
    return sorted_folders[:n]


def select_recently_added_jacket_mode(n=10):
    """
    最近追加された音源 n セットをジャケット画像で表示し、
    ジャケットモードに準じて再生する（オプション N）。
    """
    global web_server_running, web_server_instance, web_selection_result, next_album_selection

    print(f"\n🆕  Recently added (latest {n} sets) — cover-art browser")
    print("=" * 60)
    print(f"📂 Searching for recently added album folders...")

    recent_folders = get_recently_added_folders(n=n)

    if not recent_folders:
        print("⚠️ No recently added folders found")
        return

    print(f"✅ Found {len(recent_folders)} recent folder(s):")
    for i, (folder, mtime) in enumerate(recent_folders, 1):
        dt_str = time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))
        print(f"   {i:2d}. [{dt_str}]  {os.path.basename(folder)}")

    # 各フォルダからトラックを収集してジャケット用データを作る
    all_tracks = []
    for folder, _ in recent_folders:
        folder_tracks = get_folder_tracks(folder)
        all_tracks.extend(folder_tracks)

    if not all_tracks:
        print("⚠️ No music files found")
        return

    album_covers = collect_album_covers(all_tracks, limit=n)

    if not album_covers:
        print("⚠️ No cover art found (the folder may not contain image files)")
        return

    # ===== 以下はジャケットモードと同じループ =====
    # グローバル状態リセット
    next_album_selection.clear()
    web_selection_result = None

    def clear_input_buffer():
        try:
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
        except:
            pass
        while select.select([sys.stdin], [], [], 0.0)[0]:
            try:
                sys.stdin.readline()
            except:
                break

    browser_process = None

    _gui_jacket_loop_begin()   # GUI補助アプリ: このループの最中も、GUIの to_menu / source を受け付ける
    try:
        selected_index, browser_proc = display_album_covers_with_feh(
            album_covers,
            keep_browser_open=False,
            existing_server=None
        )

        if browser_proc:
            browser_process = browser_proc

        if selected_index is None:
            print("\n📱 Album selection cancelled")
            return

        while True:
            selected_folder = album_covers[selected_index][1]
            folder_tracks = get_folder_tracks(selected_folder)

            if not folder_tracks:
                print("⚠️ No music files found in the selected folder")
                break

            # 追加日時を表示
            folder_mtime_map = {f: mt for f, mt in recent_folders}
            mt = folder_mtime_map.get(selected_folder, 0)
            dt_str = time.strftime('%Y-%m-%d %H:%M', time.localtime(mt)) if mt else "不明"

            print(f"\n📂 Folder: {os.path.basename(selected_folder)}")
            print(f"📅 Added: {dt_str}")
            print(f"🎵 Playing {len(folder_tracks)} tracks in folder mode")
            q_pending = len(next_album_selection)
            if q_pending > 0:
                print(f"📋 You can click more albums in the browser during playback (queue: {q_pending})")
            else:
                print(f"💡 You can click the next album in the browser during playback")

            # ★ 開始曲番号の選択
            if _gui_jacket_abort:   # GUI補助アプリから「メニューに戻る/別の音源」の依頼があった
                print("\n🖥️ [GUI] Returning to the main menu")
                break
            folder_tracks = ask_start_track(folder_tracks)
            if _gui_jacket_abort:   # GUI補助アプリから「メニューに戻る/別の音源」の依頼があった
                print("\n🖥️ [GUI] Returning to the main menu")
                break

            play_music_with_mode_switching({'mode': 'folder', 'tracks': folder_tracks})
            if _gui_jacket_abort:   # GUI補助アプリから「メニューに戻る/別の音源」の依頼があった
                print("\n🖥️ [GUI] Returning to the main menu")
                break

            print("\n" + "=" * 60)
            print("✅ Album playback complete")

            time.sleep(0.5)
            clear_input_buffer()

            if next_album_selection:
                num = next_album_selection.pop(0)
                idx = num - 1
                if 0 <= idx < len(album_covers):
                    selected_index = idx
                    remaining = len(next_album_selection)
                    print(f"▶️  Playing queued album #{num} (remaining: {remaining})")
                    continue
                else:
                    print(f"⚠️ Invalid queue number: {num}")

            print("\n💡 Select the next album from the browser")
            print("   or type a number in this terminal")
            print("   Enter 'q' to return to the menu")
            print("=" * 60)

            # ★ 修正: readline()前にターミナルをcanonicalモードに戻す
            try:
                import subprocess as _sp
                _sp.run(['stty', 'sane'], check=False, timeout=1)
            except Exception:
                pass
            try:
                termios.tcflush(sys.stdin, termios.TCIFLUSH)
            except Exception:
                pass

            user_quit = False
            timeout_counter = 0
            max_timeout = 3000

            while timeout_counter < max_timeout:
                if _gui_jacket_abort:   # GUI補助アプリからの依頼 → 待ち画面を抜けてメインに戻る
                    print("\n🖥️ [GUI] Returning to the main menu")
                    user_quit = True
                    break
                if select.select([sys.stdin], [], [], 0.1)[0]:
                    try:
                        choice = sys.stdin.readline().strip()
                        if choice.lower() in ('q', 'back'):
                            print("\n📱 Exiting recently-added mode")
                            user_quit = True
                            break
                        if choice.isdigit():
                            idx = int(choice) - 1
                            if 0 <= idx < len(album_covers):
                                selected_index = idx
                                print(f"✅ Album #{choice} selected")
                                break
                            else:
                                print(f"⚠️ Enter a number from 1 to {len(album_covers)}")
                    except Exception as e:
                        print(f"⚠️ Input error: {e}")

                if next_album_selection:
                    num = next_album_selection.pop(0)
                    idx = num - 1
                    if 0 <= idx < len(album_covers):
                        selected_index = idx
                        remaining = len(next_album_selection)
                        print(f"\n▶️  Album #{num} selected (remaining: {remaining})")
                        break
                    else:
                        print(f"⚠️ Invalid selection: {num}")

                timeout_counter += 1

            if user_quit:
                break
            if timeout_counter >= max_timeout:
                print("\n⏰ Timeout: returning to menu")
                break

    except KeyboardInterrupt:
        print("\n⚠️ Ctrl+C pressed")
    except Exception as e:
        print(f"\n⚠️ Error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        print("\n🧹 Exiting recently-added mode...")
        web_server_running = False
        time.sleep(1.0)
        if web_server_instance:
            try:
                web_server_instance.server_close()
            except Exception as e:
                print(f"⚠️ Warning while stopping server: {e}")
        web_server_instance = None
        if browser_process and browser_process.poll() is None:
            try:
                browser_process.terminate()
                browser_process.wait(timeout=2)
            except:
                try:
                    browser_process.kill()
                except:
                    pass
        clear_input_buffer()
        try:
            import termios
            old_settings = termios.tcgetattr(sys.stdin)
            termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
        except:
            pass
        time.sleep(0.3)
        next_album_selection.clear()
        web_selection_result = None
        print("✅ Recently-added mode exited\n")
        _gui_jacket_loop_end()   # GUI補助アプリ: ジャケット選曲ループの終了


def select_album_by_cover_image_loop(mode='all', filters=None):
    """ジャケット画像から選曲するメイン関数(ループ対応版)"""
    global web_server_running, web_server_instance, web_selection_result, next_album_selection
    
    print("\n🖼️  Cover-art browser mode")
    print("=" * 60)
    
    # トラック一覧を取得
    if mode == 'all':
        print("📦 Collecting all album covers from the database...")
        db = safe_load_database()
        if not db:
            return
        tracks = db
    elif mode == 'filtered' and filters:
        print(f"📦 Collecting cover art matching {filters}...")
        tracks = get_tracks_by_filters(filters, limit=10000)
        if not tracks:
            print("⚠️ No tracks matched the filter")
            return
    else:
        print("⚠️ Invalid mode")
        return
    
    album_covers = collect_album_covers(tracks, limit=1000)
    
    if not album_covers:
        print("⚠️ No cover art found")
        return
    
    print(f"✅ Found {len(album_covers)} album cover(s)")
    
    browser_process = None
    
    # ★★★ グローバル状態を完全にリセット ★★★
    next_album_selection.clear()
    web_selection_result = None
    
    # ★★★ 入力バッファをクリアする関数 ★★★
    def clear_input_buffer():
        """標準入力バッファをクリア"""
        try:
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
        except:
            pass
        while select.select([sys.stdin], [], [], 0.0)[0]:
            try:
                sys.stdin.readline()
            except:
                break
    
    _gui_jacket_loop_begin()   # GUI補助アプリ: このループの最中も、GUIの to_menu / source を受け付ける
    try:
        # 初回の選択
        selected_index, browser_proc = display_album_covers_with_feh(
            album_covers, 
            keep_browser_open=False,
            existing_server=None
        )
        
        if browser_proc:
            browser_process = browser_proc
        
        if selected_index is None:
            print("\n📱 Album selection cancelled")
            return
        
        # ★★★ メインループ ★★★
        while True:
            # 現在のアルバムを再生
            selected_folder = album_covers[selected_index][1]
            folder_tracks = get_folder_tracks(selected_folder)
            
            if not folder_tracks:
                print("⚠️ No music files found in the selected folder")
                break
            
            print(f"\n📂 Folder: {os.path.basename(selected_folder)}")
            print(f"🎵 Playing {len(folder_tracks)} tracks in folder mode")
            q_pending = len(next_album_selection)
            if q_pending > 0:
                print(f"📋 You can click more albums in the browser during playback (queue: {q_pending})")
            else:
                print(f"💡 You can click the next album in the browser during playback")
            
            # ★ 開始曲番号の選択
            if _gui_jacket_abort:   # GUI補助アプリから「メニューに戻る/別の音源」の依頼があった
                print("\n🖥️ [GUI] Returning to the main menu")
                break
            folder_tracks = ask_start_track(folder_tracks)
            if _gui_jacket_abort:   # GUI補助アプリから「メニューに戻る/別の音源」の依頼があった
                print("\n🖥️ [GUI] Returning to the main menu")
                break
            
            # 再生開始
            play_music_with_mode_switching({'mode': 'folder', 'tracks': folder_tracks})
            if _gui_jacket_abort:   # GUI補助アプリから「メニューに戻る/別の音源」の依頼があった
                print("\n🖥️ [GUI] Returning to the main menu")
                break
            
            print("\n" + "=" * 60)
            print("✅ Album playback complete")
            
            time.sleep(0.5)
            clear_input_buffer()
            
            # キューに予約されたアルバムをすべて順番に処理
            if next_album_selection:
                num = next_album_selection.pop(0)
                idx = num - 1
                if 0 <= idx < len(album_covers):
                    selected_index = idx
                    remaining = len(next_album_selection)
                    print(f"▶️  Playing queued album #{num} (remaining: {remaining})")
                    continue
                else:
                    print(f"⚠️ Invalid queue number: {num}")
            
            # キューが空のとき次の選択を待つ
            print("\n💡 Select the next album from the browser")
            print("   or type a number in this terminal")
            print("   Enter 'q' to return to the menu")
            print("=" * 60)
            
            # ★ 修正: readline()を呼ぶ前にターミナルをcanonical（通常）モードに確実に戻す
            # play_music_with_mode_switching → keyboard_listener がrawモードを
            # 使用するため、ここで明示的にリセットしないとreadline()がブロックする
            try:
                import subprocess as _sp
                _sp.run(['stty', 'sane'], check=False, timeout=1)
            except Exception:
                pass
            try:
                termios.tcflush(sys.stdin, termios.TCIFLUSH)
            except Exception:
                pass
            
            # ★★★ シンプルな入力待機 ★★★
            user_quit = False
            timeout_counter = 0
            max_timeout = 3000
            
            while timeout_counter < max_timeout:
                if _gui_jacket_abort:   # GUI補助アプリからの依頼 → 待ち画面を抜けてメインに戻る
                    print("\n🖥️ [GUI] Returning to the main menu")
                    user_quit = True
                    break
                # キーボード入力チェック
                if select.select([sys.stdin], [], [], 0.1)[0]:
                    try:
                        choice = sys.stdin.readline().strip()
                        
                        if choice.lower() == 'q' or choice.lower() == 'back':
                            print("\n📱 Exiting cover-art browser")
                            user_quit = True
                            break
                        
                        if choice.isdigit():
                            idx = int(choice) - 1
                            if 0 <= idx < len(album_covers):
                                selected_index = idx
                                print(f"✅ Album #{choice} selected")
                                break
                            else:
                                print(f"⚠️ Enter a number from 1 to {len(album_covers)}")
                    except Exception as e:
                        print(f"⚠️ Input error: {e}")
                
                # キューからのクリックチェック
                if next_album_selection:
                    num = next_album_selection.pop(0)
                    idx = num - 1
                    if 0 <= idx < len(album_covers):
                        selected_index = idx
                        remaining = len(next_album_selection)
                        print(f"\n▶️  Album #{num} selected (remaining: {remaining})")
                        break
                    else:
                        print(f"⚠️ Invalid selection: {num}")
                
                timeout_counter += 1
            
            if user_quit:
                break
            
            if timeout_counter >= max_timeout:
                print("\n⏰ Timeout: returning to menu")
                break
    
    except KeyboardInterrupt:
        print("\n⚠️ Ctrl+C pressed")
    except Exception as e:
        print(f"\n⚠️ Error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        print("\n🧹 Exiting cover-art browser...")
        
        # ★★★ 重要: サーバー停止フラグを先に立てる ★★★
        web_server_running = False
        
        # ★★★ サーバースレッドが終了するまで少し待つ ★★★
        time.sleep(1.0)
        
        # ★★★ サーバーインスタンスの処理（shutdown()は使わない） ★★★
        if web_server_instance:
            try:
                # shutdown()の代わりにserver_close()だけを使う
                web_server_instance.server_close()
                print("✓ Server stopped")
            except Exception as e:
                print(f"⚠️ Warning while stopping server: {e}")
        web_server_instance = None
        
        # ブラウザプロセス終了
        if browser_process and browser_process.poll() is None:
            try:
                browser_process.terminate()
                browser_process.wait(timeout=2)
                print("✓ Browser closed")
            except:
                try:
                    browser_process.kill()
                except:
                    pass
        
        # 入力バッファクリア
        clear_input_buffer()
        
        # ターミナルリセット
        try:
            import termios
            old_settings = termios.tcgetattr(sys.stdin)
            termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
        except:
            pass
        
        time.sleep(0.3)
        
        # リセット
        next_album_selection.clear()
        web_selection_result = None
        
        print("✅ Cover-art browser exited\n")
        _gui_jacket_loop_end()   # GUI補助アプリ: ジャケット選曲ループの終了
        print("💡 Please wait a moment for the menu to appear...")


# ===== 音楽再生機能 =====

def apply_audio_preset_via_sox(input_file, output_device, preset_name='none'):
    """SoXを使ってプリセットを適用しながらリアルタイム再生"""
    preset = AUDIO_PRESETS.get(preset_name, None)
    
    if preset is None:
        return None
    
    try:
        # ★★★ 修正: soxiが失敗した場合のフォールバック処理を追加 ★★★
        orig_rate = None
        try:
            result = subprocess.run(['soxi', '-r', input_file], 
                                  capture_output=True, text=True, timeout=2)
            if result.returncode == 0 and result.stdout.strip():
                orig_rate = result.stdout.strip()
                print(f"📊 soxi sample rate: {orig_rate} Hz")
        except Exception as e:
            print(f"⚠️ soxi warning: {e} — trying fallback")
        
        # ★★★ soxiが失敗した場合、get_sample_rate関数を使用 ★★★
        if not orig_rate:
            print("📊 Getting sample rate via fallback...")
            orig_rate = str(get_sample_rate(input_file))
            print(f"📊 Sample rate: {orig_rate} Hz")

        vol_minus_8db = ["vol", "-8dB"]
        
        sox_cmd = [
            'sox', input_file,
            '--buffer', '16384',
            '-t', 'alsa',
            '-b', '32',
            '-r', orig_rate,
            output_device
        ] + vol_minus_8db + preset
        
        # ★★★ イコライザー統合 ★★★
        eq_filters = get_equalizer_sox_filters()
        if eq_filters:
            sox_cmd.extend(eq_filters)
        
        # ── ピーククリッピング防止（alimiter相当: 0.98dBFS 超をカット）──
        # compand attack,decay  dB_in:dB_out_pairs  gain
        sox_cmd.extend(['compand', '0,0.005', '2:-inf,-inf,-0.18,-0.18', '0'])
        
        print(f"🎵 Running SoX...")
        # ★★★ 修正: エラー出力を確認できるようにする ★★★
        sox_process = subprocess.Popen(sox_cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
        
        # ★★★ 修正: プロセスが正常に起動したか確認 ★★★
        time.sleep(0.3)  # プロセス起動を待つ
        if sox_process.poll() is not None:
            # プロセスがすぐに終了した場合
            stderr_output = sox_process.stderr.read().decode('utf-8', errors='replace')
            print(f"⚠️ SoX process exited immediately")
            print(f"⚠️ Error details: {stderr_output}")
            return None
        
        print(f"✅ SoX process started (PID: {sox_process.pid})")
        return sox_process
        
    except Exception as e:
        print(f"⚠️ SoX preset error: {e}")
        import traceback
        traceback.print_exc()
        return None



# ===== ★★★ Sonia Intelligence 補助関数 ★★★ =====

_SI_EQ_BANDS = {
    "sub_bass":  (40,   60),   "bass":      (80,   100),
    "low_mid":   (200,  160),  "mid":       (500,  300),
    "upper_mid": (1000, 500),  "presence":  (2000, 800),
    "high_mid":  (4000, 1500), "air_low":   (6000, 2000),
    "air":       (10000,3000), "air_high":  (16000,4000),
}

def _si_get_eq_filters(params) -> str:
    if not SI_AVAILABLE or not params or not params.eq:
        return ""
    parts = []
    for band, gain in params.eq.items():
        if abs(gain) < 0.1:
            continue
        if band in _SI_EQ_BANDS:
            freq, width = _SI_EQ_BANDS[band]
            parts.append(f"equalizer=f={freq}:t=h:width={width}:g={gain:.1f}")
    return ",".join(parts)

def _si_status_line() -> str:
    if not SI_AVAILABLE or not _si_instance or not _si_instance.current_params:
        return ""
    p = _si_instance.current_params
    try:
        space = _si_get_space(p.acoustic_space)
        rt60 = p.rt60_override or (space.reverb.rt60_sec if space else 0)
        space_short = space.display_name.split("(")[0].strip()[:18] if space else p.acoustic_space
    except:
        rt60 = 0; space_short = p.acoustic_space
    if _si_instance.current_profile_id:
        prof = _si_instance.db.get(_si_instance.current_profile_id)
        pname = prof.display_name[:18] if prof else "---"
    else:
        pname = "---"
    return f"🎵SI: {pname} | {space_short} | RT60={rt60:.1f}s"

def _si_readline(prompt="  → ") -> str:
    """
    SI専用の入力読み取り。
    /dev/ttyを直接開いてkeyboard_listenerスレッドの干渉を避ける。
    日本語入力・コピペ両方に対応。
    """
    global si_input_active
    si_input_active = True
    _si_display_event.clear()   # 情報表示スレッドを完全停止
    result = ""
    tty_fd = None
    try:
        import subprocess as _sp
        # keyboard_listenerがraw modeを手放すのを待つ（display_threadはEvent停止済み）
        time.sleep(0.15)
        # /dev/ttyを直接開く（sys.stdinとは独立）
        tty_fd = open("/dev/tty", "r", encoding="utf-8", errors="replace")
        # canonicalモード + echoを確実に有効化
        _sp.run(["stty", "sane"], stdin=tty_fd, check=False, timeout=1)
        # ★★★ 修正: プロンプト表示の直前にもう一度flush ★★★
        # 呼び出し元（特にラジオ再生の[c]キー等）ではキー押下からここに来るまでに
        # プロセス停止処理やsleepで数秒かかることがあり、その間にユーザーが焦って
        # 続けて数字やEnterを叩くと端末の入力キューに溜まってしまう。
        # プロンプトを出す直前にflushすることで、それらの「フライング入力」を
        # 確実に読み捨て、メニュー表示後に打った入力だけを拾うようにする。
        try:
            termios.tcflush(tty_fd, termios.TCIFLUSH)
        except Exception:
            pass
        print(prompt, end="", flush=True)
        result = tty_fd.readline().rstrip("\n").strip()
    except Exception as e:
        print(f"\n⚠️ Input error: {e}")
    finally:
        if tty_fd:
            try: tty_fd.close()
            except: pass
        si_input_active = False
        _si_display_event.set()   # 情報表示スレッドを再開
        # keyboard_listenerのraw modeを復元
        try:
            time.sleep(0.05)
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
            tty.setraw(sys.stdin.fileno())
        except: pass
    return result


def _si_do_feedback():
    """[z]キー: Sonia Intelligence フィードバック入力"""
    if not SI_AVAILABLE or not _si_instance:
        return
    time.sleep(0.60)  # info_display_threadのsleep(0.5)より長く待つ
    sys.stdout.write("\033[2J\033[H")  # 画面全体クリア＋先頭
    sys.stdout.flush()
    print("\n")
    print("┌──────────────────────────────────────────────────┐")
    print("│  🎵 Sonia Intelligence — Enter your listening feedback │")
    print("├──────────────────────────────────────────────────┤")
    print("│  e.g.: more piano forward / more hall depth           │")
    print("│       bass too heavy / boost string brilliance        │")
    print("│  [Empty Enter = cancel]                               │")
    print("└──────────────────────────────────────────────────┘")
    text = _si_readline("  → ")
    if not text:
        print("  Cancelled")
        return
    try:
        _, explanation = _si_instance.on_feedback(text)
        print()
        for line in explanation.split("\n")[:6]:
            if line.strip():
                print(f"  ✓ {line}")
    except Exception as e:
        print(f"  ⚠️ Error: {e}")
    _si_readline("  [Press Enter to resume] ")


def _si_do_hall_select():
    """[h]キー: ホール（音響空間）選択"""
    if not SI_AVAILABLE or not _si_instance:
        return
    try:
        from acoustic_spaces import list_spaces
        spaces = list_spaces()
    except Exception as e:
        print(f"\n⚠️ Error getting acoustic space list: {e}")
        return
    sys.stdout.write("\033[2J\033[H")  # 画面全体クリア＋先頭（Eventで停止済み）
    sys.stdout.flush()
    cur = _si_instance.current_params.acoustic_space if _si_instance.current_params else ""
    print("\n")
    print("┌───────────────────────────────────────────────────────┐")
    print("│  🏛️  Sonia Intelligence — Acoustic space selection       │")
    print("├───────────────────────────────────────────────────────┤")
    for i, s in enumerate(spaces, 1):
        mark = "●" if s["name"] == cur else " "
        rt = s["rt60"]; bar = "█" * int(rt * 3)
        print(f"│  {mark} {i}. {s['display_name'][:36]:<36} RT={rt:.1f}s {bar:<6} │")
    print("└───────────────────────────────────────────────────────┘")
    choice = _si_readline("  Select → ")
    if choice.isdigit():
        idx = int(choice) - 1
        if 0 <= idx < len(spaces) and _si_instance.current_params:
            sn = spaces[idx]["name"]
            _si_instance.current_params.acoustic_space = sn
            for attr in ("rt60_override","wet_override","pre_delay_override","side_ratio_override"):
                setattr(_si_instance.current_params, attr, None)
            print(f"\n  ✓ Acoustic space changed: {spaces[idx]['display_name']}")
    _si_readline("  [Press Enter to resume] ")


def _si_do_profile_select():
    """[p]キー: SIプロファイル選択"""
    if not SI_AVAILABLE or not _si_instance:
        return
    try:
        from genre_presets import list_presets
        from filter_builder import params_from_preset
        profiles = _si_instance.db.list_profiles()
        presets = list_presets()
    except Exception as e:
        print(f"\n⚠️ Error getting profile list: {e}")
        return
    sys.stdout.write("\033[2J\033[H")  # 画面全体クリア＋先頭（Eventで停止済み）
    sys.stdout.flush()
    print("\n")
    print("┌──────────────────────────────────────────────┐")
    print("│  🎵 Sonia Intelligence — Profile selection    │")
    print("├──────────────────────────────────────────────┤")
    if profiles:
        for i, p in enumerate(profiles[:8], 1):
            fb = f"({len(p.tuning_history)}回)" if p.tuning_history else ""
            mark = "●" if p.profile_id == _si_instance.current_profile_id else " "
            print(f"│  {mark} {i}. {p.display_name[:28]:<28} {fb:<6} │")
        print("├──────────────────────────────────────────────┤")
    offset = len(profiles[:8])
    for i, p in enumerate(presets, offset + 1):
        print(f"│    {i}. {p['display_name'][:38]:<38} │")
    print("└──────────────────────────────────────────────┘")
    choice = _si_readline("  Select → ")
    if choice.isdigit():
        idx = int(choice) - 1
        try:
            if 0 <= idx < len(profiles):
                prof = profiles[idx]
                params = _si_instance.db._dict_to_params(prof.current_params, prof.base_preset)
                _si_instance.current_params = params
                _si_instance.current_profile_id = prof.profile_id
                print(f"\n  ✓ Profile applied: {prof.display_name}")
            elif offset <= idx < offset + len(presets):
                preset = presets[idx - offset]
                params = params_from_preset(preset["name"])
                _si_instance.current_params = params
                _si_instance.current_profile_id = None
                print(f"\n  ✓ Preset applied: {preset['display_name']}")
        except Exception as e:
            print(f"\n  ⚠️ Apply error: {e}")
    _si_readline("  [Press Enter to resume] ")




def _si_write_back_to_music_db(album: str, folder: str, preset_name: str):
    """
    music_mood_db.json の該当アルバム全トラックに
    si_preset フィールドを書き戻す。次回再生時に自動適用される。
    """
    try:
        if not os.path.exists(DATABASE_FILE):
            return
        with open(DATABASE_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
        if not isinstance(db, list):
            return
        folder_norm = os.path.normpath(folder) if folder else ""
        updated = 0
        for track in db:
            track_album  = track.get("album", "")
            track_folder = os.path.normpath(os.path.dirname(track.get("path", "")))
            if ((album and track_album == album)
                    or (folder_norm and track_folder == folder_norm)):
                track["si_preset"] = preset_name
                updated += 1
        if updated > 0:
            with open(DATABASE_FILE, "w", encoding="utf-8") as f:
                json.dump(db, f, ensure_ascii=False, indent=2)
            print(f"  📝 music_mood_db: recorded si_preset=\'{preset_name}\' for {updated} track(s)")
    except Exception as e:
        print(f"  ⚠️ DB write-back error: {e}")


def _si_do_album_preset():
    """
    [a]キー: このアルバム/フォルダにプリセットを手動登録。
    次回から自動適用される。
    """
    if not SI_AVAILABLE or not _si_instance:
        return
    try:
        from genre_presets import list_presets, get_preset
        presets = list_presets()
    except Exception as e:
        print(f"\n⚠️ Error getting preset list: {e}")
        return

    album = _si_instance._pending_album
    folder = os.path.basename(_si_instance._pending_folder.rstrip("/")) if _si_instance._pending_folder else ""
    display_name = album or folder or "（不明）"

    time.sleep(0.60)
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()

    print("\n")
    print("┌─────────────────────────────────────────────────────┐")
    print("│  📀 Sonia Intelligence — Register album preset       │")
    print("├─────────────────────────────────────────────────────┤")
    album_disp = display_name[:45]
    print(f"│  Album: {album_disp:<46} │")
    print("│  Select the acoustic preset for this album           │")
    print("├─────────────────────────────────────────────────────┤")

    # カテゴリを整理して表示
    CATEGORIES = [
        ("クラシック — ピアノ", [
            "piano_solo_intimate", "piano_concerto_romantic", "piano_concerto_modern"
        ]),
        ("クラシック — 弦楽・管弦楽", [
            "string_quartet", "violin_concerto", "symphony_full"
        ]),
        ("クラシック — 声楽・オペラ", [
            "opera_aria"
        ]),
        ("ジャズ", [
            "jazz_trio", "jazz_vocal"
        ]),
        ("汎用", [
            "default"
        ]),
    ]

    num = 0
    num_to_preset = {}
    for cat_name, preset_names in CATEGORIES:
        print(f"│  ── {cat_name:<47} │")
        for pname in preset_names:
            p = get_preset(pname)
            num += 1
            num_to_preset[num] = pname
            cur_mark = "●" if (not _si_instance._last_was_default and
                               _si_instance._pending_album and
                               _si_instance.db.get_album_preset(album, _si_instance._pending_folder) == pname) else " "
            print(f"│  {cur_mark} {num:2d}. {p.display_name[:44]:<44} │")

    print("├─────────────────────────────────────────────────────┤")
    print("│  [Enter only] Cancel                                 │")
    print("└─────────────────────────────────────────────────────┘")

    choice = _si_readline("  Enter number → ")
    if not choice or not choice.strip().isdigit():
        print("  Cancelled")
        return

    idx = int(choice.strip())
    if idx not in num_to_preset:
        print("  Invalid number")
        return

    preset_name = num_to_preset[idx]
    try:
        _si_instance.apply_album_preset(preset_name)
        p = get_preset(preset_name)
        print(f"\n  ✅ Registered: {display_name}")
        print(f"     → {p.display_name}")
        print(f"     Will be applied automatically from next playback")
        # music_mood_db.jsonにも書き戻す
        _si_write_back_to_music_db(album, _si_instance._pending_folder, preset_name)
    except Exception as e:
        print(f"\n  ⚠️ Registration error: {e}")

    _si_readline("\n  [Press Enter to resume] ")


def _si_do_preset_menu():
    """
    [x]キー: Sonia Intelligence 音響プリセット番号選択メニュー
    自然言語を入力しなくても番号を選ぶだけで音響調整ができる。
    """
    if not SI_AVAILABLE or not _si_instance:
        return

    time.sleep(0.60)  # info_display_threadのsleep(0.5)より長く待つ
    sys.stdout.write("\033[2J\033[H")  # 画面全体クリア＋先頭
    sys.stdout.flush()

    # ── プリセット定義 ────────────────────────────────────────────
    # (表示ラベル, フィードバックテキスト, カテゴリ, eq_delta)
    # eq_delta が非空の項目 → current_params.eq に直接加算（NLP解釈バイパス）
    # eq_delta が空 {}     → on_feedback 経由（残響・空間系など）
    # バンド: sub_bass/bass/low_mid/mid/upper_mid/presence/high_mid/air_low/air/air_high
    PRESETS = [
        # ── リセット ─────────────────────────────
        ("リセット",    None,                          None,    None),
        ("EQ全解除（SI補正をクリア）",  None,          "reset", "RESET"),
        # ── 空間・残響 ──────────────────────────
        ("空間・残響",  None,                          None,    None),
        ("部屋を広く（残響+）",          "ホールの奥行きをもっと",         "space", {}),
        ("部屋を狭く（残響−）",          "エコーを少なく",                 "space", {}),
        ("残響をかなり増やす",           "残響をもっと",                   "space", {}),
        ("残響をかなり減らす",           "残響を減らして",                 "space", {}),
        ("包まれ感を強める",             "包まれ感をもっと",               "space", {}),
        # ── 低域 ────────────────────────────────
        ("低域",        None,                          None,    None),
        ("低音を強く",                   "低音をもっと",                   "bass",  {"sub_bass": +2.0, "bass": +3.0}),
        ("低音を弱く",                   "低音が重すぎる",                 "bass",  {"sub_bass": -2.0, "bass": -3.0}),
        ("ベースをもっと前に",           "ベースをもっと",                 "bass",  {"bass": +2.0, "low_mid": +1.0}),
        ("低域のこもりを解消",           "低域がぼわぼわする",             "bass",  {"low_mid": -2.5, "bass": -1.0}),
        # ── 中高域・存在感 ──────────────────────
        ("中高域・存在感", None,                       None,    None),
        ("ピアノをもっと前に",           "ピアノをもっと前に",             "mid",   {"upper_mid": +2.0, "presence": +1.5}),
        ("弦をもっと前に",               "弦をもっと",                     "mid",   {"presence": +2.0, "high_mid": +1.0}),
        ("ヴォーカルをもっと前に",       "声を前に",                       "mid",   {"mid": +2.0, "upper_mid": +1.5}),
        ("明瞭度を上げる",               "もっとクリアに",                 "mid",   {"presence": +2.0, "high_mid": +1.0, "low_mid": -1.0}),
        ("温かさを出す",                 "温かみをもっと",                 "mid",   {"mid": +1.5, "bass": +1.0, "air": -1.0}),
        ("籠り感を減らす",               "籠り感がある",                   "mid",   {"low_mid": -2.5, "presence": +1.5}),
        # ── 高域・空気感 ────────────────────────
        ("高域・空気感", None,                         None,    None),
        ("高音を強く",                   "高音を強く",                     "air",   {"air": +3.0, "air_high": +2.0, "air_low": +1.0}),
        ("空気感を増やす",               "空気感をもっと",                 "air",   {"air": +2.0, "air_high": +2.5, "air_low": +1.0}),
        ("透明感を高く",                 "透明感をもっと",                 "air",   {"air": +1.8, "air_low": +0.8, "high_mid": +0.4}),
        ("高域の刺さりを緩和",           "高音が刺さる",                   "air",   {"air": -2.0, "air_high": -1.5, "presence": -1.0}),
        ("艶を加える",                   "艶をもっと",                     "air",   {"presence": +1.5, "upper_mid": +1.0, "air_low": +0.5}),
        # ── 全体バランス・キャラクター ──────────
        ("全体バランス・キャラクター", None,           None,    None),
        ("もっとクールに",               "クールにして",                   "dyn",   {"mid": -1.0, "bass": -1.0, "air": +1.0}),
        ("ダイナミクスを強調",           "もっと迫力を",                   "dyn",   {"sub_bass": +1.5, "presence": +1.5}),
        ("聴き疲れを軽減",               "聴き疲れる",                     "dyn",   {"presence": -2.0, "air": -1.0, "air_high": -1.0}),
        ("もっと自然な音に",             "もっと自然な音に",               "dyn",   {}),
        ("うるさい感じを緩和",           "うるさい",                       "dyn",   {"presence": -2.0, "upper_mid": -1.0, "air": -0.5}),
    ]

    # ── 表示 ─────────────────────────────────────────────────────
    print("\n")
    print("┌─────────────────────────────────────────────────────┐")
    print("│  🎛️  Sonia Intelligence — Acoustic preset selection  │")
    print("├─────────────────────────────────────────────────────┤")

    num = 0
    num_map = {}   # 番号 → PRESETSインデックス
    for i, (label, text, cat, *_) in enumerate(PRESETS):
        if cat is None:
            # カテゴリヘッダー
            print(f"│  ── {label:<45} │")
        else:
            num += 1
            num_map[num] = i
            print(f"│  {num:2d}. {label:<43} │")

    print("├─────────────────────────────────────────────────────┤")
    print("│  Multi-select: enter numbers separated by spaces     │")
    print("│  [Enter only] Cancel                                 │")
    print("└─────────────────────────────────────────────────────┘")

    choice = _si_readline("  Select → ")
    if not choice:
        print("  Cancelled")
        return

    # 番号をパース（複数可）
    selected_nums = []
    for token in choice.replace("、", " ").replace(",", " ").split():
        if token.isdigit():
            n = int(token)
            if n in num_map:
                selected_nums.append(n)

    if not selected_nums:
        print("  No valid number entered")
        return

    # 選択されたプリセットを順番に適用
    print()
    for n in selected_nums:
        idx = num_map[n]
        label, feedback_text, _, eq_delta = PRESETS[idx]

        if eq_delta == "RESET":
            # ── EQ全解除 ──
            if _si_instance.current_params:
                _si_instance.current_params.eq = {}
                print(f"  ✓ {label}")
                print(f"    Cleared all SI EQ corrections")
            else:
                print(f"  ⚠️ {label}: current_params not set")
        elif eq_delta:
            # ── EQデルタ定義あり → NLP解釈を完全バイパスして直接適用 ──
            if _si_instance.current_params:
                p = _si_instance.current_params
                if not hasattr(p, 'eq') or p.eq is None:
                    p.eq = {}
                for band, delta in eq_delta.items():
                    p.eq[band] = round(p.eq.get(band, 0.0) + delta, 2)
                print(f"  ✓ {label}")
                changed = [(b, v) for b, v in p.eq.items() if abs(v) >= 0.5]
                if changed:
                    bands_str = "  ".join(f"{b}:{v:+.1f}dB" for b, v in changed[:5])
                    print(f"    Accumulated EQ: {bands_str}")
            else:
                print(f"  ⚠️ {label}: current_params not set")
        else:
            # ── eq_delta 空 → on_feedback 経由（残響・空間系） ──
            try:
                _, explanation = _si_instance.on_feedback(feedback_text)
                print(f"  ✓ {label}")
                for line in explanation.split("\n")[:3]:
                    if line.strip() and "解釈:" not in line:
                        print(f"    {line.strip()}")
            except Exception as e:
                print(f"  ⚠️ {label}: {e}")

    # ★★★ Remember the SI EQ confirmed in the [x] menu as the fixed value for this track ★★★
    #   Stops the automatic reload that follows from re-reading the saved profile / SI memory
    #   and undoing an [EQ off] or other adjustment. Valid until the track changes; [s] saves this value.
    try:
        if (_qjifield is not None and _si_instance.current_params is not None
                and current_playing_track):
            _qjifield.set_si_eq_override(
                current_playing_track.get('path', ''),
                dict(getattr(_si_instance.current_params, 'eq', None) or {}))
    except Exception:
        pass

    _si_readline("\n  [Press Enter to resume] ")


# ===== ★★★ Sonia Intelligence 補助関数ここまで ★★★ =====

# ===========================================================================
# ★★★ 音響プリセット定義（sonia_filter_presets 埋め込み版） ★★★
# ===========================================================================

def _preset_musikverein(gain_db, current_volume, eq_part, musikverein_room_effects,
                        air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """楽友協会ホール音場。オーケストラ全般・管弦楽・交響曲を対象とした標準プリセット。"""
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # ─── 倍音生成（エキサイター）の追加 ───
    # level_in/out=1 (原音維持), amount=3 (倍音量), drive=6 (倍音の歪み/深さ), blend=5 (高域ブレンド)
    # これにより、ホール残響に送る前の原音に「脳を錯覚させる倍音の種」を蒔きます。
    #parts.append('aexciter=level_in=1:level_out=1:amount=3:drive=6:blend=5')
    # driveを6→3へ下げ、blendをマイナスにしてチリチリ感を排除
    #parts.append('aexciter=level_in=1:level_out=1:amount=2:drive=2:blend=-5')
    # 4500Hz以上をターゲットにして、中高域のチリチリ感を物理的に避ける
    #parts.append('aexciter=level_in=1:level_out=1:amount=2:drive=3:blend=-2:freq=4500')
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')

    
    parts += [
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=400:t=q:w=1.0:g=-1.4',
        'equalizer=f=600:t=q:w=1.0:g=-2.0',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=2200:t=q:w=1.4:g=1.0',
        'equalizer=f=3000:t=q:w=1.2:g=-0.4',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.0',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    ]
    if musikverein_room_effects:
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.88:0.92:17:0.13')
            parts.append('aecho=0.78:0.85:31:0.11')
        else:
            parts.append('aecho=0.88:0.92:17:0.22')
            parts.append('aecho=0.78:0.85:31:0.18')
        parts.append('acompressor=threshold=-27dB:ratio=1.15:attack=40:release=120:makeup=1.15')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.6:0.7:29:0.08')
        else:
            parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.55:0.65:65:0.05')
        else:
            parts.append('aecho=0.55:0.65:65:0.09')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        parts.append('treble=g=1.0')
        if not tinnitus_reduction_mode:
            parts.append('highshelf=f=7000:g=1.4:w=0.7')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50')
    if musikverein_room_effects:
        parts.append('equalizer=f=2800:t=q:w=1.3:g=0.6')
        parts.append('equalizer=f=1800:t=q:w=1.2:g=0.25')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        _se = ('[str]aecho=0.65:0.75:11:0.019[side];' if echo_mode == 'jazz_vocal'
               else '[str]aecho=0.65:0.75:11:0.031[side];')
        _ce = ('[side]aecho=0.55:0.65:6:0.012[diff];' if echo_mode == 'jazz_vocal'
               else '[side]aecho=0.55:0.65:6:0.02[diff];')
        fc = (
            f'[0:a]{main_chain}[main];'
            + '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];'
            + _se + _ce
            + '[diff]volume=14dB[diffg];'
            + 'anoisesrc=color=pink:amplitude=0.00070:r=48000:d=86400[air];'
            + '[air]highpass=f=130,lowpass=f=10500[airband];'
            + '[airband]volume=0.035,apulsator=hz=0.14:amount=0.12:mode=sine[airbed];'
            + 'anoisesrc=color=brown:amplitude=0.00016:r=48000:d=86400[aud];'
            + '[aud]highpass=f=180,volume=0.018[audience];'
            + "[diffg][airbed][audience]amix=inputs=3:weights='1 0.018 0.007':normalize=0:duration=first[premix];"
            + '[premix]alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


def _preset_piano(gain_db, current_volume, eq_part, musikverein_room_effects,
                  air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """ピアノソロ専用プリセット。打鍵トランジェントとダイナミクスを最大限に再現。"""
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=220:t=q:w=1.1:g=0.5',
        'equalizer=f=320:t=q:w=1.1:g=-0.3',
        'equalizer=f=400:t=q:w=1.0:g=-1.4',
        'equalizer=f=600:t=q:w=1.0:g=-2.0',
        'equalizer=f=700:t=q:w=1.1:g=0.5',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=1800:t=q:w=1.1:g=0.6',
        'equalizer=f=2200:t=q:w=1.4:g=1.0',
        'equalizer=f=3000:t=q:w=1.1:g=-0.2',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.0',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    ]
    if musikverein_room_effects:
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.88:0.92:17:0.13')
            parts.append('aecho=0.78:0.85:31:0.11')
        else:
            parts.append('aecho=0.88:0.92:17:0.22')
            parts.append('aecho=0.78:0.85:31:0.18')
        parts.append('acompressor=threshold=-27dB:ratio=1.14:attack=38:release=110')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.6:0.7:29:0.08')
        else:
            parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.55:0.65:65:0.05')
        else:
            parts.append('aecho=0.55:0.65:68:0.11')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        parts.append('treble=g=1.0')
        if not tinnitus_reduction_mode:
            parts.append('highshelf=f=7000:g=1.4:w=0.7')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=65')
    if musikverein_room_effects:
        parts.append('equalizer=f=2800:t=q:w=1.3:g=0.6')
        parts.append('equalizer=f=1800:t=q:w=1.2:g=0.25')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=65'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        _se = ('[str]aecho=0.65:0.75:11:0.019[side];' if echo_mode == 'jazz_vocal'
               else '[str]aecho=0.65:0.75:11:0.031[side];')
        _ce = ('[side]aecho=0.55:0.65:6:0.012[diff];' if echo_mode == 'jazz_vocal'
               else '[side]aecho=0.55:0.65:6:0.02[diff];')
        fc = (
            f'[0:a]{main_chain}[main];'
            + '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];'
            + _se + _ce
            + '[diff]volume=16dB[diffg];'
            + 'anoisesrc=color=pink:amplitude=0.00070:r=48000:d=86400[air];'
            + '[air]highpass=f=130,lowpass=f=10500[airband];'
            + '[airband]volume=0.042,apulsator=hz=0.14:amount=0.12:mode=sine[airbed];'
            + 'anoisesrc=color=brown:amplitude=0.00016:r=48000:d=86400[aud];'
            + '[aud]highpass=f=180,volume=0.018[audience];'
            + "[diffg][airbed][audience]amix=inputs=3:weights='1 0.018 0.007':normalize=0:duration=first[premix];"
            + '[premix]alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=65[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


def _preset_chamber(gain_db, current_volume, eq_part, musikverein_room_effects, air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """室内楽プリセット。弦楽四重奏・ピアノトリオ等。ピアノフォルテのクリップを二段コンプで防止。"""
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        'equalizer=f=40:t=q:w=0.75:g=1.0',
        'equalizer=f=60:t=q:w=0.8:g=1.2',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8', # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6', # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0', # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2', # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=1.0',
        'equalizer=f=90:t=q:w=0.8:g=0.4',
        'equalizer=f=100:t=q:w=0.9:g=-0.4',
        'equalizer=f=220:t=q:w=1.1:g=0.35',
        'equalizer=f=250:t=q:w=1.0:g=-0.3',
        'equalizer=f=400:t=q:w=1.0:g=-1.8',
        'equalizer=f=600:t=q:w=1.0:g=-1.9',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=950:t=q:w=0.9:g=0.3',
        'equalizer=f=1300:t=q:w=0.85:g=1.6',
        'equalizer=f=1800:t=q:w=1.1:g=0.6',
        'equalizer=f=2200:t=q:w=1.2:g=1.6',
        'equalizer=f=3000:t=q:w=1.2:g=0.15',
        'equalizer=f=4200:t=q:w=1.3:g=0.25',
        'equalizer=f=5000:t=q:w=1.4:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.2',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    ]
    
    if musikverein_room_effects:
        parts.append('aecho=0.85:0.88:5:0.04')
        parts.append('aecho=0.90:0.92:3:0.035')
        parts.append('aecho=0.86:0.92:7:0.18')
        parts.append('aecho=0.75:0.82:17:0.08')
        parts.append('aecho=0.60:0.70:58:0.07')
        parts.append('acompressor=threshold=-20dB:ratio=1.45:attack=3:release=60:makeup=1.06')
        parts.append('acompressor=threshold=-30dB:ratio=1.32:attack=10:release=120:makeup=1.10')
        parts.append('treble=g=1.1')
        
    if tinnitus_reduction_mode:
        parts.append('highshelf=f=10000:g=-1.2:w=0.5')
    else:
        parts.append('highshelf=f=7000:g=0.9:w=0.7')
        
    parts.append('acompressor=threshold=-18dB:ratio=1.08:attack=1:release=25:makeup=1.0')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.96:attack=1:release=50')
    
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
        
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    # Don't allow anything above 0 dB (= further boosting). Only attenuation (negative side) is effective.
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    
    # Change 1: for the else route (-af), subtract a flat 2 dB from the last volume stage of main_chain
    _post_gain_reduced = _post_gain - 2
    parts.append(
        f'{eq_part}volume={_post_gain_reduced}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.92:attack=1:release=50'
    )
    
    main_chain = ','.join(parts)
    
    if musikverein_room_effects and air_particle_layer:
        _se = ('[str]aecho=0.65:0.75:11:0.019[side];' if echo_mode == 'jazz_vocal' else '[str]aecho=0.65:0.75:11:0.031[side];')
        _ce = ('[side]aecho=0.55:0.65:6:0.012[diff];' if echo_mode == 'jazz_vocal' else '[side]aecho=0.55:0.65:6:0.02[diff];')
        
        # Change 2: for the filter_complex route ([out]), add volume=-2dB at the final stage (after [premix])
        fc = (
            f'[0:a]{main_chain}[main];' +
            '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];' +
            _se + _ce +
            '[diff]volume=16dB[diffg];' +
            'anoisesrc=color=pink:amplitude=0.00040:r=48000:d=86400[air];' +
            '[air]highpass=f=180,lowpass=f=8000[airband];' +
            '[airband]volume=0.020,apulsator=hz=0.12:amount=0.08[airbed];' +
            'anoisesrc=color=brown:amplitude=0.00010:r=48000:d=86400[aud];' +
            '[aud]highpass=f=220,volume=0.010[audience];' +
            "[diffg][airbed][audience]amix=inputs=3:weights='1 0.012 0.005':normalize=0:duration=first[premix];" +
            '[premix]volume=-2dB,alimiter=level_in=1.0:level_out=1.0:limit=0.92:attack=1:release=50[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]



def _preset_vocal(gain_db, current_volume, eq_part, musikverein_room_effects,
                  air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """声楽プリセット。オペラ・リート・ポップスボーカル。声帯マイクロモジュレーション付き。"""
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=350:t=q:w=0.9:g=0.6',
        'equalizer=f=400:t=q:w=1.0:g=-0.5',
        'equalizer=f=500:t=q:w=0.9:g=1.0',
        'equalizer=f=600:t=q:w=1.0:g=-0.8',
        'equalizer=f=900:t=q:w=0.9:g=2.0',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=1500:t=q:w=1.0:g=1.8',
        'equalizer=f=2000:t=q:w=0.9:g=1.2',
        'equalizer=f=2200:t=q:w=1.0:g=0.8',
        'equalizer=f=2500:t=q:w=1.2:g=2.1',
        'equalizer=f=2800:t=q:w=1.2:g=1.6',
        'equalizer=f=3000:t=q:w=1.2:g=-0.4',
        'equalizer=f=4000:t=q:w=1.3:g=1.2',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=6500:t=q:w=1.3:g=-0.3',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
        'equalizer=f=8000:t=q:w=1.5:g=0.6',
    ]
    parts.append('apulsator=hz=6.2:amount=0.040:mode=sine')
    parts.append('apulsator=hz=0.7:amount=0.018:mode=sine')
    parts.append('aecho=0.92:0.96:22:0.035')
    parts.append('treble=g=1.4')
    parts.append('equalizer=f=7000:t=q:w=1.4:g=-0.3')
    if musikverein_room_effects:
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.88:0.92:17:0.13')
            parts.append('aecho=0.78:0.85:31:0.11')
        else:
            parts.append('aecho=0.7:0.8:9:0.08')
            parts.append('aecho=0.6:0.7:18:0.05')
        parts.append('acompressor=threshold=-26dB:ratio=1.08:attack=8:release=70:makeup=1.04')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.55:0.65:32:0.04')
        else:
            parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.55:0.65:65:0.05')
        else:
            parts.append('aecho=0.55:0.65:48:0.04')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        parts.append('treble=g=0.6')
        if not tinnitus_reduction_mode:
            parts.append('highshelf=f=7500:g=0.8:w=0.7')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50')
    if musikverein_room_effects:
        parts.append('equalizer=f=3200:t=q:w=1.0:g=2.0')
        parts.append('equalizer=f=1800:t=q:w=1.0:g=1.2')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        _se = ('[str]aecho=0.65:0.75:11:0.019[side];' if echo_mode == 'jazz_vocal'
               else '[str]aecho=0.65:0.75:11:0.031[side];')
        _ce = ('[side]aecho=0.55:0.65:6:0.012[diff];' if echo_mode == 'jazz_vocal'
               else '[side]aecho=0.55:0.65:6:0.02[diff];')
        fc = (
            f'[0:a]{main_chain}[main];'
            + '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];'
            + _se + _ce
            + '[diff]volume=14dB[diffg];'
            + 'anoisesrc=color=pink:amplitude=0.00070:r=48000:d=86400[air];'
            + '[air]highpass=f=130,lowpass=f=10500[airband];'
            + '[airband]volume=0.014,apulsator=hz=0.11:amount=0.07:mode=sine[airbed];'
            + 'anoisesrc=color=brown:amplitude=0.00016:r=48000:d=86400[aud];'
            + '[aud]highpass=f=180,volume=0.014[audience];'
            + "[diffg][airbed][audience]amix=inputs=3:weights='1 0.018 0.007':normalize=0:duration=first[premix];"
            + '[premix]alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


def _preset_jazz(gain_db, current_volume, eq_part, musikverein_room_effects,
                 air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """ジャズプリセット。ウッドベースの芯（140/180Hz）とシンバル解像度（8kHz+）を両立。
    ★ 歪み対策：元のEQ/コンプ/makeup を完全復元。
       デジタルクリップのみ asoftclip=type=tanh で阻止。
       tanh 関数は真空管飽和特性に近く、音楽的倍音を保ちながら角を丸める。
    """
    parts = []
    # ★ EQ補償オフセット：ジャズEQの累積ブースト（低域+2.2dB、中域+2.2dB、makeup+1.3dB相当）
    #    を先に引いておくことで asoftclip への入力を適正レベルに保つ。
    #    音楽的な豊かさ・ダイナミクスはそのまま。外部ゲインプリセットには影響しない。
    _jazz_eq_offset = -0.7  # -1.8 → -0.7：音量感を戻しつつ歪みを抑制  # EQ累積ブーストの実測ピーク補正値
    #_jazz_eq_offset = -1.8  # -1.8 → -0.7：音量感を戻しつつ歪みを抑制  # EQ累積ブーストの実測ピーク補正値
    parts.append(f'volume={gain_db + _jazz_eq_offset}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    #parts += [
        #'equalizer=f=30:t=q:w=0.7:g=2.0',
        #'equalizer=f=40:t=q:w=0.75:g=2.2',
        #'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        #'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        #'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        #'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        #'equalizer=f=60:t=q:w=0.8:g=0.8',
        #'equalizer=f=80:t=q:w=0.85:g=0.2',
        #'equalizer=f=90:t=q:w=0.8:g=0.0',
        #'equalizer=f=100:t=q:w=0.9:g=-1.2',
        #'equalizer=f=100:t=q:w=0.9:g=-0.8',
        #'equalizer=f=140:t=q:w=1.0:g=0.6',
        #'equalizer=f=180:t=q:w=1.0:g=0.4',
        #'equalizer=f=220:t=q:w=1.1:g=0.5',
        #'equalizer=f=250:t=q:w=1.0:g=-0.5',
        #'equalizer=f=400:t=q:w=1.0:g=-1.8',
        #'equalizer=f=600:t=q:w=1.0:g=-1.9',
        #'equalizer=f=950:t=q:w=0.9:g=0.3',
        #'equalizer=f=1000:t=q:w=1.0:g=2.2',
        #'equalizer=f=1300:t=q:w=0.85:g=1.6',
        #'equalizer=f=1800:t=q:w=1.1:g=0.6',
        #'equalizer=f=2200:t=q:w=1.2:g=1.6',
        #'equalizer=f=3000:t=q:w=1.2:g=-0.5',
        #'equalizer=f=4200:t=q:w=1.3:g=0.25',
        #'equalizer=f=5000:t=q:w=1.4:g=0.8',
        #'equalizer=f=8000:t=q:w=0.9:g=0.6',
        #'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    #]
    parts += [
        'equalizer=f=30:t=q:w=0.7:g=0.8',     # 0.5 -> 0.8 超低域の空気感をわずかに戻す
        'equalizer=f=40:t=q:w=0.75:g=1.2',    # 1.0 -> 1.5 重低音のズッシリ感を強化
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=60:t=q:w=0.8:g=0.8',     # 1.2 -> 2.5 キックの重量感と押し出しを大幅強化
        'equalizer=f=80:t=q:w=0.85:g=2.2',    # 0.5 -> 2.2 ベースの硬い芯とアタック感を強調
        'equalizer=f=90:t=q:w=0.8:g=1.8',     # 0.0 -> 1.5 押し出し感の輪郭をさらにハッキリと
        'equalizer=f=100:t=q:w=0.9:g=-0.8',   # -1.5 -> -0.6 パワーが痩せすぎないようカットを緩和
        'equalizer=f=100:t=q:w=0.9:g=-0.4',   # -1.0 -> -0.4 （重複箇所の調整）
        'equalizer=f=140:t=q:w=1.0:g=-0.5',   # -0.4 -> -0.5 モヤつきの原因なのでしっかりカット
        'equalizer=f=180:t=q:w=1.0:g=-0.4',   # -0.2 -> -0.4 濁りを抑えて引き締まりをキープ
        'equalizer=f=220:t=q:w=1.1:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=400:t=q:w=1.0:g=-1.8',
        'equalizer=f=600:t=q:w=1.0:g=-1.9',
        'equalizer=f=950:t=q:w=0.9:g=0.3',
        'equalizer=f=1000:t=q:w=1.0:g=2.2',
        'equalizer=f=1300:t=q:w=0.85:g=1.6',
        'equalizer=f=1800:t=q:w=1.1:g=0.6',
        'equalizer=f=2200:t=q:w=1.2:g=1.6',
        'equalizer=f=3000:t=q:w=1.2:g=-0.5',
        'equalizer=f=4200:t=q:w=1.3:g=0.25',
        'equalizer=f=5000:t=q:w=1.4:g=0.8',
        'equalizer=f=8000:t=q:w=0.9:g=0.6',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    ]
    if musikverein_room_effects:
        parts.append('aecho=0.85:0.88:5:0.04')
        parts.append('aecho=0.90:0.92:3:0.035')
        parts.append('aecho=0.86:0.92:7:0.18')
        parts.append('aecho=0.75:0.82:17:0.08')
        parts.append('bass=g=0.8:f=85:w=0.5')
        parts.append('aecho=0.60:0.70:58:0.07')
        parts.append('acompressor=threshold=-20dB:ratio=1.45:attack=3:release=60:makeup=1.06')
        parts.append('acompressor=threshold=-30dB:ratio=1.32:attack=10:release=120:makeup=1.10')
        parts.append('acompressor=threshold=-24dB:ratio=1.2:attack=8:release=120')
        parts.append('treble=g=1.1')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.2:w=0.5')
        else:
            parts.append('highshelf=f=7000:g=0.9:w=0.7')
    parts.append('acompressor=threshold=-18dB:ratio=1.08:attack=1:release=25:makeup=1.0')
    # ★ ソフトクリッパー：tanh特性で真空管的に角を丸める。
    #    デジタルの硬いクリップだけを防ぎ、音楽的な倍音・ダイナミクスは一切手を触れない。
    #    threshold=0.95：-0.45dBFS を超えた瞬間だけ作動。ピアニッシモには完全無干渉。
    parts.append('asoftclip=type=tanh:threshold=0.95:output=0.95')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'asoftclip=type=tanh:threshold=0.95:output=0.95'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        _se = ('[str]aecho=0.65:0.75:11:0.019[side];' if echo_mode == 'jazz_vocal'
               else '[str]aecho=0.65:0.75:11:0.031[side];')
        _ce = ('[side]aecho=0.55:0.65:6:0.012[diff];' if echo_mode == 'jazz_vocal'
               else '[side]aecho=0.55:0.65:6:0.02[diff];')
        fc = (
            f'[0:a]{main_chain}[main];'
            + 'anoisesrc=color=white:amplitude=0.00005:r=48000:d=86400[n1];'
            + '[n1]highpass=f=1500,lowpass=f=9000[n1b];'
            + '[n1b]apulsator=hz=0.27:amount=0.15[n1c];'
            + '[main]asplit=2[dry][tap];'
            + '[tap]adelay=1|2[tapd];'
            + "[dry][tapd]amix=inputs=2:weights='1 0.06'[body];"
            + "[body][n1c]amix=inputs=2:weights='1 0.018':normalize=0:duration=first[pres];"
            + '[pres]asoftclip=type=tanh:threshold=0.95:output=0.95[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


def _preset_radio(gain_db, current_volume, eq_part, musikverein_room_effects,
                  air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """ラジオ向け標準プリセット。旧バージョン (qji-q.py) の軽量フィルターチェーンに準拠。
    Air Particle Layer は使用せず、常にシンプルな -af チェーンで動作する。
    コンプレッサーは ratio=1.28 / release=360ms（旧版設定）、treble=0.4（穏やか）。
    """
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=400:t=q:w=1.0:g=-1.4',
        'equalizer=f=600:t=q:w=1.0:g=-2.0',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=2200:t=q:w=1.4:g=1.0',
        'equalizer=f=3000:t=q:w=1.2:g=-0.4',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.0',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    ]
    if musikverein_room_effects:
        parts.append('aecho=0.88:0.92:17:0.22')
        parts.append('aecho=0.78:0.85:31:0.18')
        parts.append('acompressor=threshold=-27dB:ratio=1.28:attack=40:release=360:makeup=1.15')
        parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        parts.append('treble=g=0.4')
        parts.append('equalizer=f=2800:t=q:w=1.3:g=0.6')
        parts.append('equalizer=f=1800:t=q:w=1.2:g=0.25')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50'
    )
    main_chain = ','.join(parts)
    return ['-af', main_chain]


def _preset_spatial(gain_db, current_volume, eq_part, musikverein_room_effects,
                    air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """🌐 Spatial（3D空間音響）プリセット。
    ヘッドホン・イヤホンでの「ながら聴き」向け立体音響。
    extrastereoによるステレオ拡張と、左右・前後に遅延差を持たせた
    多段階aechoで「ふあーっと漂う」包まれ感を演出する。
    音割れ防止のため入力音圧を-4dB補正済み。
    """
    parts = []
    parts.append(f'volume={gain_db}dB')
    parts.append('volume=-2dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=400:t=q:w=1.0:g=-1.4',
        'equalizer=f=600:t=q:w=1.0:g=-2.0',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=2200:t=q:w=1.4:g=1.0',
        'equalizer=f=3000:t=q:w=1.2:g=-0.4',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.0',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
    ]
    if musikverein_room_effects:
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.88:0.92:17:0.13')
            parts.append('aecho=0.78:0.85:31:0.11')
        else:
            parts.append('aecho=0.88:0.92:17:0.22')
            parts.append('aecho=0.78:0.85:31:0.18')
        parts.append('acompressor=threshold=-27dB:ratio=1.15:attack=40:release=120:makeup=1.15')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.6:0.7:29:0.08')
        else:
            parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        parts.append('extrastereo=m=1.03')
        parts.append('stereotools=phase=0.02')
        if echo_mode == 'jazz_vocal':
            parts.append('aecho=0.55:0.65:65:0.05')
        else:
            parts.append('aecho=0.55:0.65:65:0.09')

        # ★ 微弱後方反射（Musikverein Late Reflection）
        parts.append(
            'aecho=0.90:0.82:'
            '18|60|180|320:'
            '0.015|0.010|0.006|0.002'
        )

        parts.append(
           #'apulsator=hz=0.08:amount=0.03:mode=sine'
           #'apulsator=hz=0.12:amount=0.05:mode=sine'
           'apulsator=hz=0.04:amount=0.08:mode=sine'
        )
        
        parts.append('volume=8dB'
        )

        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        parts.append('treble=g=1.0')
        if not tinnitus_reduction_mode:
            parts.append('highshelf=f=7000:g=1.4:w=0.7')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50')
    if musikverein_room_effects:
        parts.append('equalizer=f=2800:t=q:w=1.3:g=0.6')
        parts.append('equalizer=f=1800:t=q:w=1.2:g=0.35')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        _se = ('[str]aecho=0.65:0.75:11:0.019[side];' if echo_mode == 'jazz_vocal'
               else '[str]aecho=0.65:0.75:11:0.031[side];')
        _ce = ('[side]aecho=0.55:0.65:6:0.012[diff];' if echo_mode == 'jazz_vocal'
               else '[side]aecho=0.55:0.65:6:0.02[diff];')
        fc = (
            f'[0:a]{main_chain}[main];'
            + '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];'
            + _se + _ce
            + '[diff]volume=14dB[diffg];'
            + 'anoisesrc=color=pink:amplitude=0.00070:r=48000:d=86400[air];'
            + '[air]highpass=f=130,lowpass=f=10500[airband];'
            + '[airband]volume=0.035,apulsator=hz=0.14:amount=0.12:mode=sine[airbed];'
            + 'anoisesrc=color=brown:amplitude=0.00016:r=48000:d=86400[aud];'
            + '[aud]highpass=f=180,volume=0.018[audience];'
            + "[diffg][airbed][audience]amix=inputs=3:weights='1 0.018 0.007':normalize=0:duration=first[premix];"
            + '[premix]alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


def _preset_bypass(gain_db, current_volume, eq_part, musikverein_room_effects,
                   air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """バイパスモード: EQ・リバーブ・APL・コンプなど全音響処理なし。
    ffmpeg はデコード専用として使用し、入力ゲイン・出力音量・alimiter のみ適用する。
    Musikverein 等の音響効果を比較するためのリファレンス再生。

    ※ 他プリセットと同様に gain_db（入力ゲイン）と alimiter を適用することで
       音割れを防ぎつつ、EQ/リバーブ/APL のみを取り除いた純粋な比較ができる。
    """
    chain = (
        f'volume={gain_db}dB,'          # 入力ゲイン（他プリセットと同条件）
        f'{eq_part}'                    # ユーザー手動EQのみ（空の場合は無影響）
        f'volume={current_volume}dB,'   # 出力音量（[+]/[-]キー）
        'alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50'  # 音割れ防止
    )
    return ['-af', chain]


def _preset_vinyl_emotion(gain_db, current_volume, eq_part, musikverein_room_effects,
                          air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """Vinyl Emotion（ヴァイナル・エモーション）音場 ★v6。
    バイパスモードに準じ、Musikverein の残響・Air Particle Layer 等の
    空間演出は一切適用しない、固定フィルターチェーンのみのプリセット。

    ★ v5→v6 の変更理由：
       密度の高いフォルティッシモ（ピアノ等）で「音が中央に寄って
       団子になる／ぐじゃっとする」との報告。原因調査のため、この
       コードベースの他プリセット（Musikverein等）のacompressor設定を
       全て確認したところ、比率(ratio)はどれも1.08〜1.45に収まって
       いた。対してv5の第1段は ratio=3:1 という、このコードベース内
       で唯一の強い圧縮だった。強い比率の圧縮は密度の高い箇所で音場を
       押し潰し、団子状の窮屈な印象を生みやすい。v6では他プリセットと
       同じ「穏やかな多段グルー」に揃え、ピーク保護の最終防衛は
       asoftclip/alimiter（本来の役割）に委ねる設計に戻した。
       あわせてbassシェルフも少し軽くし、密度の高い低中域の
       混雑感を減らした。

    ★ sticky プリセット（_STICKY_FILTER_PRESETS）に含まれるため、
       一度 [c]（再生中）/ [F]（起動画面）でこのプリセットを選択すると、
       改めて [c]/[F] で他のプリセットに変更するまで、SI/ジャンル自動
       判定やトラック別保存プロファイルによる自動上書きを受けず維持
       される。
    """
    chain = (
        f'volume={gain_db}dB,'           # 入力ゲイン
        'volume=-2.1dB,'                 # EQ前の歪み対策
        'asubcut=cutoff=18:order=4,'     # 【変更】22Hzから18Hzへ下げ、ホールの超低域（空気振動）を残す
        # 【削除】lowpassを完全に削除。レコードの持つ最高域の倍音成分をすべて活かします
        'equalizer=f=600:width_type=q:width=0.5:g=-0.8,'  # 【変更】中音域の曇りをもう少しカット（-0.6 → -0.8）
        'equalizer=f=1600:width_type=q:width=0.4:g=-0.4,' # 張り付き感除去
        'equalizer=f=2500:width_type=q:width=0.6:g=0.8,'  # 【変更】管楽器・ピアノの輪郭を少し前へ（0.6 → 0.8）
        'equalizer=f=3000:width_type=q:width=0.5:g=-0.8,' # 【変更】頭割れ防止を最低限に緩和（-1.2 → -0.8）
        'equalizer=f=3800:width_type=q:width=0.7:g=-0.4,' # 【変更】バイオリンのトゲを抑えつつ艶を残す（-0.6 → -0.4）
        'equalizer=f=6000:width_type=q:width=0.8:g=1.5,'  # 【変更】フルートやシンバルの透明感をアップ（1.2 → 1.5）
        'equalizer=f=12000:width_type=q:width=1.2:g=1.4,' # 【変更】10kHzから12kHz（超高域の輝き・空気感）へシフトして増強
        'equalizer=f=315:width_type=q:width=0.35:g=0.3,'  # 【変更】籠りの原因になりやすい帯域を微調整（350Hz → 315Hz、1.4dB → 0.3dB）
        'extrastereo=m=1.12:c=1,'        # 左右の広がり
        'acompressor=threshold=-24dB:ratio=1.4:attack=2:release=70:makeup=1,' # コンプレッサー
        'volume=-12.0dB,'                 # 中間ゲイン調整
        f'{eq_part}'                     # ユーザー手動EQ
        f'volume={current_volume}dB,'    # 出力音量
        'alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=0.5:release=80' # 最終保険
    )
    return ['-af', chain]



def _preset_calm(gain_db, current_volume, eq_part, musikverein_room_effects,
                 air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """Calm（安らぎ）音場。
    心の安定と深い休息をもたらす、穏やかで包み込むような音場。
    Musikverein の黄金反射をベースに、EQ の上限を穏やかに丸め、
    Air Particle Layer の揺らぎを超低周波（hz=0.055）・小振幅（amount=0.065）に抑えることで
    静水面のような安定した空間を作り出す。
    就寝前の音楽鑑賞、瞑想的聴取、長時間の内省的リスニングに最適。
    """
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        # ── 基幹 EQ（Musikverein ベース、高域を穏やかに抑制） ──
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=400:t=q:w=1.0:g=-1.4',
        'equalizer=f=600:t=q:w=1.0:g=-2.0',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=2200:t=q:w=1.4:g=1.0',
        'equalizer=f=3000:t=q:w=1.2:g=-0.4',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.0',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
        # Calm 独自: 3kHz 帯域をやや引き下げ刺激を減らす
        'equalizer=f=3000:t=q:w=1.0:g=-1.5',
        # Calm 独自: 5.2kHz を微細に持ち上げ（0.34dB）→ 倍音の温かみを保つ
        'equalizer=f=5200:t=q:w=0.5:g=0.34',
        # Calm 独自: 3.5kHz の僅かな上乗せ（0.5dB）→ 声の柔らかな輪郭
        'equalizer=f=3500:t=q:w=0.35:g=0.5',
    ]
    if musikverein_room_effects:
        # 初期反射は Musikverein 標準（17ms, 31ms）を踏襲し温かみを維持
        parts.append('aecho=0.88:0.92:17:0.22')
        parts.append('aecho=0.78:0.85:31:0.18')
        parts.append('acompressor=threshold=-27dB:ratio=1.15:attack=40:release=120:makeup=1.15')
        parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        parts.append('aecho=0.55:0.65:65:0.09')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        # Calm: treble を控えめに（Musikverein=1.0 → 0.5）
        parts.append('treble=g=0.5')
        if not tinnitus_reduction_mode:
            # Calm: 高域の艶も控えめに（+0.7dB → フラット気味）
            parts.append('highshelf=f=7000:g=0.6:w=0.7')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50')
    if musikverein_room_effects:
        parts.append('equalizer=f=2800:t=q:w=1.3:g=0.6')
        parts.append('equalizer=f=1800:t=q:w=1.2:g=0.25')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        # Calm の Air Particle Layer:
        #   - diffusion volume: 11.5dB（やや穏やか）
        #   - apulsator hz=0.055（超低速の揺らぎ → 静水面のような安定感）
        #   - apulsator amount=0.065（小振幅 → 穏やかな揺れ）
        fc = (
            f'[0:a]{main_chain}[main];'
            + '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];'
            + '[str]aecho=0.60:0.70:11:0.037[side];'
            + '[side]aecho=0.50:0.60:6:0.025[diff];'
            + '[diff]volume=11.5dB[diffg];'
            + 'anoisesrc=color=pink:amplitude=0.00070:r=48000:d=86400[air];'
            + '[air]highpass=f=130,lowpass=f=9000[airband];'
            + '[airband]volume=0.0465,apulsator=hz=0.055:amount=0.065:mode=sine[airbed];'
            + 'anoisesrc=color=brown:amplitude=0.00016:r=48000:d=86400[aud];'
            + '[aud]highpass=f=180,volume=0.018[audience];'
            + "[diffg][airbed][audience]amix=inputs=3:weights='1 0.018 0.007':normalize=0:duration=first[premix];"
            + '[premix]alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


def _preset_deep(gain_db, current_volume, eq_part, musikverein_room_effects,
                 air_particle_layer, echo_mode, tinnitus_reduction_mode, loudness_filter):
    """Deep（深淵）音場。
    音楽の奥底に沈み込むような、濃密で内省的な音場。
    短い初期反射（11ms, 6ms）で音の近接感・密度を高め、
    Air Particle Layer の揺らぎを最低速（hz=0.040）・中程度振幅（amount=0.085）に設定することで
    深海底の静寂のような厚みある空間を作り出す。
    深夜の独奏聴取、ピアノ小品、弦楽の内省的作品に最適。
    """
    parts = []
    parts.append(f'volume={gain_db}dB')
    
    # freqを6500に引き上げ、blendを-5まで下げることで、ザラツキの「種」を物理的に耳の可聴域から遠ざけます
    parts.append('aexciter=level_in=1:level_out=1:amount=1.2:drive=1.5:blend=-5:freq=6500')
    
    parts += [
        # ── 基幹 EQ（低域の重みを活かしつつ高域を抑制） ──
        'equalizer=f=40:t=q:w=0.75:g=2.2',
        'equalizer=f=60:t=q:w=0.8:g=3.0',
        'equalizer=f=2500:t=q:w=2.0:g=-0.8',  # Remove the gritty core of the violin
        'equalizer=f=3800:t=q:w=2.0:g=-0.6',  # Remove the hardness / muddiness of piano attacks
        'equalizer=f=6200:t=q:w=3.0:g=-1.0',  # Hit the starting point of the exciter's fizz
        'equalizer=f=7400:t=q:w=3.0:g=-1.2',  # Pinpoint-remove the harsh high-frequency scraping
        'equalizer=f=80:t=q:w=0.85:g=2.6',
        'equalizer=f=110:t=q:w=0.9:g=-0.6',
        'equalizer=f=140:t=q:w=0.95:g=-0.6',
        'equalizer=f=95:t=q:w=0.85:g=-0.6',
        'equalizer=f=125:t=q:w=0.9:g=-0.5',
        'equalizer=f=60:t=q:w=0.8:g=0.2',
        'equalizer=f=40:t=q:w=0.75:g=0.2',
        'equalizer=f=250:t=q:w=1.0:g=-0.5',
        'equalizer=f=400:t=q:w=1.0:g=-1.4',
        'equalizer=f=600:t=q:w=1.0:g=-2.0',
        'equalizer=f=1000:t=q:w=1.0:g=2.0',
        'equalizer=f=2200:t=q:w=1.4:g=1.0',
        'equalizer=f=3000:t=q:w=1.2:g=-0.4',
        'equalizer=f=5000:t=q:w=1.5:g=0.8',
        'equalizer=f=8000:t=q:w=1.5:g=0.0',
        'equalizer=f=6500:t=q:w=1.3:g=-0.5',
        # Deep 独自: 3kHz 帯域を引き下げ（-1.5dB）→ 中高域の刺激を除去
        'equalizer=f=3000:t=q:w=1.0:g=-1.5',
        # Deep 独自: 5.2kHz フラット → 倍音の輝きを抑え沈み込む質感
        'equalizer=f=5200:t=q:w=0.5:g=0.0',
        # Deep 独自: 3.5kHz を極小上乗せ（+0.2dB）→ 弦の基音輪郭だけ残す
        'equalizer=f=3500:t=q:w=0.4:g=0.2',
    ]
    if musikverein_room_effects:
        # Deep の初期反射: 短い遅延（11ms, 6ms）→ 音の近接感・密度・包囲感
        parts.append('aecho=0.58:0.68:11:0.042')
        parts.append('aecho=0.48:0.58:6:0.030')
        parts.append('acompressor=threshold=-27dB:ratio=1.15:attack=40:release=120:makeup=1.15')
        parts.append('aecho=0.6:0.7:29:0.13')
        parts.append('bass=g=2.8:f=45:w=0.6')
        parts.append('bass=g=2.0:f=80:w=0.6')
        parts.append('aecho=0.55:0.65:65:0.09')
        if tinnitus_reduction_mode:
            parts.append('highshelf=f=10000:g=-1.5:w=0.5')
        # Deep: treble をさらに抑制（Musikverein=1.0 → 0.3）
        parts.append('treble=g=0.3')
        if not tinnitus_reduction_mode:
            # Deep: 高域の艶を最小限に（0.3dB）→ 暗くて深みのある音質
            parts.append('highshelf=f=7000:g=0.3:w=0.7')
    parts.append('alimiter=level_in=1.0:level_out=1.0:limit=0.98:attack=2:release=50')
    if musikverein_room_effects:
        parts.append('equalizer=f=2800:t=q:w=1.3:g=0.6')
        parts.append('equalizer=f=1800:t=q:w=1.2:g=0.25')
    if loudness_filter:
        parts.append(loudness_filter.rstrip(','))
    # ★ loudnorm使用時は既に-2.0dBTPまで詰まっているため、この段の出力ゲインは
    #   0dB超（＝さらなるブースト）を許可しない。減衰(マイナス側)のみ有効。
    _post_gain = current_volume if not loudness_filter else min(current_volume, 0)
    parts.append(
        f'{eq_part}volume={_post_gain}dB,'
        'alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50'
    )
    main_chain = ','.join(parts)
    if musikverein_room_effects and air_particle_layer:
        # Deep の Air Particle Layer:
        #   - diffusion volume: 10.5dB（やや抑え気味）
        #   - apulsator hz=0.040（最低速の揺らぎ → 深海底の揺れ）
        #   - apulsator amount=0.085（中振幅 → 厚みある包囲感）
        fc = (
            f'[0:a]{main_chain}[main];'
            + '[main]equalizer=f=250:t=q:w=1.3:g=0.4[str];'
            + '[str]aecho=0.60:0.70:11:0.037[side];'
            + '[side]aecho=0.50:0.60:6:0.025[diff];'
            + '[diff]volume=10.5dB[diffg];'
            + 'anoisesrc=color=pink:amplitude=0.00070:r=48000:d=86400[air];'
            + '[air]highpass=f=130,lowpass=f=9000[airband];'
            + '[airband]volume=0.052,apulsator=hz=0.040:amount=0.085:mode=sine[airbed];'
            + 'anoisesrc=color=brown:amplitude=0.00016:r=48000:d=86400[aud];'
            + '[aud]highpass=f=180,volume=0.018[audience];'
            + "[diffg][airbed][audience]amix=inputs=3:weights='1 0.018 0.007':normalize=0:duration=first[premix];"
            + '[premix]alimiter=level_in=1.0:level_out=1.0:limit=0.95:attack=2:release=50[out]'
        )
        return ['-filter_complex', fc, '-map', '[out]']
    else:
        return ['-af', main_chain]


# プリセットディスパッチャー
_FILTER_PRESET_MAP = {
    'musikverein': _preset_musikverein,
    'piano':       _preset_piano,
    'chamber':     _preset_chamber,
    'vocal':       _preset_vocal,
    'jazz':        _preset_jazz,
    'calm':        _preset_calm,     # ★ 心の安定①: 静水面の安らぎ
    'deep':        _preset_deep,     # ★ 心の安定②: 深淵の沈潜
    'spatial':     _preset_spatial,  # ★ 3D空間音響: ヘッドホン向け立体音響
    'radio':       _preset_radio,
    'bypass':      _preset_bypass,   # ★ 音響処理なし（リファレンス再生）
    'vinyl_emotion': _preset_vinyl_emotion,  # ★ アナログレコード風の質感・空気感
}

FILTER_PRESET_LABELS = {
    'musikverein': '🎻 Musikverein (Orchestra)',
    'piano':       '🎹 Piano',
    'chamber':     '🏠 Chamber',
    'vocal':       '🎙 Vocal',
    'jazz':        '🎷 Jazz',
    'calm':        '🌿 Calm (soothing)',
    'deep':        '🌊 Deep (abyssal)',
    'spatial':     '🌐 Spatial (3D spatial audio)',
    'radio':       '📻 Radio (standard)',
    'bypass':      '⚪ Bypass (no processing / reference)',
    'vinyl_emotion': '💿 Vinyl Emotion (analog texture)',
}

# SI プリセット → フィルタープリセット マッピング
SI_PRESET_TO_FILTER_PRESET = {
    'default':               'musikverein',
    'piano_solo_intimate':   'piano',
    'piano_concerto_romantic':'piano',
    'piano_concerto_modern': 'piano',
    'string_quartet':        'chamber',
    'violin_concerto':       'musikverein',
    'symphony_full':         'musikverein',
    'opera_aria':            'vocal',
    'jazz_trio':             'jazz',
    'jazz_vocal':            'vocal',
}

# ★★★ ジャンルキーワード → フィルタープリセット 自動マッピング ★★★
# 音源情報が不完全な場合でも、ジャンルタグからフィルターを自動選択する
GENRE_TO_FILTER_PRESET = {
    # Jazz系
    'jazz':       'jazz',
    'ジャズ':     'jazz',
    'swing':      'jazz',
    'bebop':      'jazz',
    'blues':      'jazz',
    'bossa':      'jazz',
    'soul':       'jazz',
    'funk':       'jazz',
    'ブルース':   'jazz',
    # Vocal系
    'vocal':      'vocal',
    'ボーカル':   'vocal',
    'opera':      'vocal',
    'オペラ':     'vocal',
    'singer':     'vocal',
    'pop':        'vocal',
    'ポップ':     'vocal',
    'rock':       'vocal',
    'ロック':     'vocal',
    'folk':       'vocal',
    'フォーク':   'vocal',
    # Chamber系
    'chamber':    'chamber',
    '室内楽':     'chamber',
    'quartet':    'chamber',
    'trio':       'chamber',
    'duo':        'chamber',
    # Piano系（ソロ）
    'piano':      'piano',
    'ピアノ':     'piano',
    # Orchestra系 → musikverein
    'orchestra':  'musikverein',
    'symphony':   'musikverein',
    'classical':  'musikverein',
    'クラシック': 'musikverein',
    '交響':       'musikverein',
    'concerto':   'musikverein',
    'baroque':    'musikverein',
    'バロック':   'musikverein',
    # Calm系（安らぎ）
    'calm':       'calm',
    'ambient':    'calm',
    'meditation': 'calm',
    'sleep':      'calm',
    'relax':      'calm',
    '安らぎ':     'calm',
    '瞑想':       'calm',
    'アンビエント': 'calm',
    # Deep系（深淵）
    'deep':       'deep',
    '深夜':       'deep',
    'nocturne':   'deep',
    'nocturnal':  'deep',
}

def _genre_to_filter_preset(genre_str: str) -> str:
    """ジャンル文字列からフィルタープリセットを自動判定する。
    マッチしない場合は '' を返す（呼び出し側でデフォルト維持）。"""
    if not genre_str:
        return ''
    genre_lower = genre_str.lower()
    for keyword, preset in GENRE_TO_FILTER_PRESET.items():
        if keyword.lower() in genre_lower:
            return preset
    return 


# ★★★ タイトル・アーティスト名キーワード → フィルタープリセット ★★★
# ジャンルタグが空・未認識のときの補助判定。ジャンルタグより優先度は低い。
TITLE_KEYWORDS_TO_FILTER_PRESET = {
    # ── Jazz系: 著名アーティスト名 ──
    'miles davis':      'jazz',
    'coltrane':         'jazz',
    'john coltrane':    'jazz',
    'bill evans':       'jazz',
    'charlie parker':   'jazz',
    'dizzy gillespie':  'jazz',
    'oscar peterson':   'jazz',
    'dave brubeck':     'jazz',
    'thelonious monk':  'jazz',
    'herbie hancock':   'jazz',
    'pat metheny':      'jazz',
    'chick corea':      'jazz',
    'wes montgomery':   'jazz',
    'art tatum':        'jazz',
    'stan getz':        'jazz',
    'cannonball adderley': 'jazz',
    'gerry mulligan':   'jazz',
    'chet baker':       'jazz',
    'clifford brown':   'jazz',
    'lee morgan':       'jazz',
    'freddie hubbard':  'jazz',
    'wayne shorter':    'jazz',
    'sonny rollins':    'jazz',
    'charles mingus':   'jazz',
    'keith jarrett':    'jazz',
    'mccoy tyner':      'jazz',
    'milt jackson':     'jazz',
    'django reinhardt': 'jazz',
    'django':           'jazz',
    'kind of blue':     'jazz',
    # ── Jazz系: タイトルキーワード ──
    'jazz':             'jazz',
    'ジャズ':           'jazz',
    'swing':            'jazz',
    'bebop':            'jazz',
    'bossa nova':       'jazz',
    'ブルース':         'jazz',
    # ── Vocal/Opera系: 著名歌手名 ──
    'pavarotti':        'vocal',
    'domingo':          'vocal',
    'carreras':         'vocal',
    'callas':           'vocal',
    'netrebko':         'vocal',
    'gheorghiu':        'vocal',
    'sutherland':       'vocal',
    'bartoli':          'vocal',
    'villazon':         'vocal',
    'villazón':         'vocal',
    'kaufmann':         'vocal',
    'hampson':          'vocal',
    'fischer-dieskau':  'vocal',
    'schwarzkopf':      'vocal',
    'flagstad':         'vocal',
    'bjorling':         'vocal',
    'björling':         'vocal',
    'gigli':            'vocal',
    'tebaldi':          'vocal',
    'bergonzi':         'vocal',
    'freni':            'vocal',
    'te kanawa':        'vocal',
    # ── Vocal系: タイトルキーワード ──
    'aria':             'vocal',
    'arie':             'vocal',
    'lieder':           'vocal',
    'lied ':            'vocal',
    'recital':          'vocal',
    'soprano':          'vocal',
    'tenor':            'vocal',
    'baritone':         'vocal',
    'mezzo':            'vocal',
    # ── Chamber系: タイトルキーワード ──
    'string quartet':   'chamber',
    '弦楽四重奏':       'chamber',
    'piano trio':       'chamber',
    'ピアノ三重奏':     'chamber',
    'piano quartet':    'chamber',
    'string trio':      'chamber',
    'string quintet':   'chamber',
    # ── Piano系: タイトルキーワード ──
    'nocturne':         'piano',
    'nocturnes':        'piano',
    'ノクターン':       'piano',
    'ballade':          'piano',
    'バラード':         'piano',
    'impromptu':        'piano',
    'étude':            'piano',
    'piano sonata':     'piano',
    'ピアノソナタ':     'piano',
}


def _title_to_filter_preset(title: str, artist: str = '', album: str = '',
                              composer: str = '', performer: str = '') -> str:
    """タイトル・アーティスト・アルバム名等からフィルタープリセットを補助判定する。
    ジャンルタグで判定できなかった場合のみ呼び出す。
    マッチしない場合は '' を返す。"""
    combined = ' '.join(filter(None, [title, artist, album, composer, performer])).lower()
    if not combined.strip():
        return ''
    for keyword, preset in TITLE_KEYWORDS_TO_FILTER_PRESET.items():
        if keyword.lower() in combined:
            return preset
    return ''
''

# ===========================================================================
# ★★★ 音響プリセット定義 ここまで ★★★
# ===========================================================================


def _build_audio_filter_args(gain_db, tinnitus_reduction_mode, musikverein_room_effects,
                             loudness_filter, eq_part, current_volume, air_particle_layer=True,
                             echo_mode='classical'):
    """
    ffmpeg オーディオフィルター引数リストを構築して返す。
    current_filter_preset に応じた埋め込みプリセット関数にディスパッチする。

    Returns:
        list: ffmpeg コマンドに追加するフィルター引数のリスト
    """
    _builder = _FILTER_PRESET_MAP.get(current_filter_preset, _preset_musikverein)
    return _builder(
        gain_db=gain_db,
        current_volume=current_volume,
        eq_part=eq_part,
        musikverein_room_effects=musikverein_room_effects,
        air_particle_layer=air_particle_layer,
        echo_mode=echo_mode,
        tinnitus_reduction_mode=tinnitus_reduction_mode,
        loudness_filter=loudness_filter,
    )



# ===========================================================================
# ★★★ 自動歪み軽減装置（Auto De-Clip） ★★★
# ffmpegの最終出力段を asplit で分岐し、astats+ametadata でピークレベルを
# ファイルへ書き出す監視用の枝を追加する。再生される音声そのものには
# 一切手を加えない（分岐先は -map しない）。
#
# ログ出力（ピークモニターGUI向け）は通常再生・ランダム再生・フォルダー
# 再生・ジャケットモードのすべてで常に有効。
# 一方、しきい値超え検出時に入力ゲインを自動で下げる「トリガー」動作は
# 従来通り通常/ランダム再生時のみに限定する（フォルダー再生では
# 曲送り・リプレイ制御と競合するため作動させない）。
# ===========================================================================

def _wrap_filter_args_with_declip_monitor(filter_args, log_path):
    """既存の filter_args（-af または -filter_complex）の最終出力の直前に
    astats+ametadata（パススルー型の解析フィルター）を差し込み、
    ピークレベルを監視ログへ書き出す。astats/ametadataは音声を変化させず
    そのまま通過させるフィルターなので、分岐(asplit)は不要かつ安全。"""
    if not filter_args:
        return filter_args
    mon = (
        'astats=metadata=1:reset=1,'
        f'ametadata=print:key=lavfi.astats.Overall.Peak_level:file={log_path}:direct=1'
    )
    try:
        if filter_args[0] == '-filter_complex':
            fc = filter_args[1]
            if '[out]' not in fc:
                return filter_args  # 想定外の形式は安全側でスキップ
            fc = fc.replace('[out]', f',{mon}[out]', 1)
            return ['-filter_complex', fc, '-map', '[out]']
        elif filter_args[0] == '-af':
            chain = filter_args[1]
            return ['-af', f'{chain},{mon}']
    except Exception:
        pass
    return filter_args


def _declip_trigger_step():
    """歪み検出時に呼ばれる：入力ゲインプリセットを次の段階へ進めて曲を再生し直す。
    [g]キーと全く同じ current_gain_preset / replay_requested の経路を使う。"""
    global current_gain_preset, replay_requested, _declip_baseline_preset, _declip_auto_step
    if not auto_declip_enabled:
        return
    if _declip_baseline_preset is None:
        _declip_baseline_preset = current_gain_preset  # 初回トリガー時点の値を退避
    idx = _DECLIP_GAIN_ORDER.index(current_gain_preset) if current_gain_preset in _DECLIP_GAIN_ORDER else 0
    if idx >= len(_DECLIP_GAIN_ORDER) - 1:
        terminal_print("\n⚠️ Auto De-Clip: distortion persists even at the final stage (Loud, -5dB). Consider adjusting manually.")
        return
    current_gain_preset = _DECLIP_GAIN_ORDER[idx + 1]
    _declip_auto_step += 1
    _labels = {'classical': 'Classical (0dB)', 'general': 'General (-1.5dB)',
               'jazz_pop': 'Pop (-3.5dB)', 'loud': 'Loud (-5dB)'}
    terminal_print(f"\n🛡️ Auto De-Clip: output distortion detected → auto-adjusting input gain to {_labels[current_gain_preset]} and replaying (stage {_declip_auto_step})")
    replay_requested = True


def _declip_monitor_thread_func(log_path, stop_event, threshold_db=-0.38, hits_needed=3, window_sec=2.0):
    """astats ログを監視し、しきい値超えが window_sec 内に hits_needed 回起きたら
    _declip_trigger_step() を呼ぶ。トリガー後は自身が停止されるまで待機のみ
    （replay により新しいスレッドが起動されるため）。"""
    pos = 0
    hits = []
    while not stop_event.is_set():
        try:
            if os.path.exists(log_path):
                with open(log_path, 'r', errors='ignore') as f:
                    f.seek(pos)
                    new_data = f.read()
                    pos = f.tell()
                for line in new_data.splitlines():
                    if 'lavfi.astats.Overall.Peak_level=' not in line:
                        continue
                    try:
                        val = float(line.split('=', 1)[1].strip())
                    except ValueError:
                        continue
                    now = time.time()
                    if val >= threshold_db:
                        hits.append(now)
                    hits[:] = [t for t in hits if now - t <= window_sec]
                    if len(hits) >= hits_needed:
                        _declip_trigger_step()
                        return  # このトラック分の監視は終了（replayで再度起動される）
        except Exception:
            pass
        stop_event.wait(0.2)


def play_one_track(track, show_controls=True):
    """1曲を再生(プリセット対応版) - 音切れ改善版"""
    global stop_playback, current_processes, current_playing_track, current_image_path
    global next_track_requested, prev_track_requested, current_audio_preset
    global mode_change_requested, current_playlist, replay_requested  # ★★★ replay_requestedを追加 ★★★
    global tinnitus_reduction_mode, musikverein_room_effects, air_particle_layer
    global current_filter_preset, current_gain_preset  # ★★★ 追加: フィルター・ゲインプリセット ★★★
    global _declip_baseline_preset, _declip_auto_step, _declip_last_track_path  # ★★★ 自動歪み軽減装置 ★★★
    global _gain_preset_auto_linked_jazz  # ★★★ 追加: jazz自動ゲイン連動の引き継ぎ防止フラグ ★★★

    current_playing_track = track
    
    # ★★★ 曲情報を更新 ★★★
    track_path = track.get('path', '')
    track_num = current_playlist.index(track) + 1 if track in current_playlist else 0
    total_tracks = len(current_playlist)
    update_track_info(track_path, mode=current_playback_mode, track_num=track_num, total_tracks=total_tracks)

    # ★★★ 自動歪み軽減装置: 「新しい曲」に切り替わった場合のみ初期設定へ復元 ★★★
    # （replay_requested による同曲リプレイの場合は track_path が変わらないため復元しない）
    if track_path != _declip_last_track_path:
        if _declip_baseline_preset is not None:
            current_gain_preset = _declip_baseline_preset
        _declip_baseline_preset = None
        _declip_auto_step = 0
        _declip_last_track_path = track_path

    # ★★★ 【最優先】music_mood_dbの audio_profile を復元（全設定を一括ロード） ★★★
    _profile_loaded = _load_audio_profile_from_track(track)

    # ★★★ Sonia Intelligence: トラック開始時にプロファイル自動選択 ★★★
    # audio_profile が保存されていない場合のみ SI / ジャンル自動判定を行う
    # ★ バイパスモード中はSI/ジャンル自動判定をスキップ（ユーザー選択を維持）
    # ★★★ 修正: [c]キーでDBに明示的に保存した filter_preset がある場合も、
    # audio_profile保存分と同様にSI自動判定をスキップし、保存済み設定を優先する。
    # track['filter_preset'] の有無をチェックしないと、SI自動判定（ジャンル判定等）が
    # 先に current_filter_preset を上書きしてしまい、[c]キーで保存した設定が
    # 再生開始時に反映されない不具合が起きる。
    _has_saved_filter_preset = bool(track.get('filter_preset', '')) and track.get('filter_preset', '') in _FILTER_PRESET_MAP
    if not _profile_loaded and not _has_saved_filter_preset and SI_AVAILABLE and _si_instance and current_filter_preset != 'bypass':
        with info_display_lock:
            _ti = current_track_info.copy()
        # music_mood_dbのsi_presetフィールドを参照
        _si_preset_hint = track.get('si_preset', '') if track else ''
        _si_instance.on_track_start(
            genre=_ti.get('genre', ''),
            title=_ti.get('title', ''),
            artist=_ti.get('artist', ''),
            album=_ti.get('album', ''),
            composer=_ti.get('composer', ''),
            performer=_ti.get('performer', ''),
            si_preset=_si_preset_hint,
        )
        # 汎用プリセットになった場合は通知
        if _si_instance._last_was_default:
            with terminal_io_lock:
                sys.stdout.write("\033[s\033[10;1H  💡 [a]: register preset for this album\033[K\033[u")
                sys.stdout.flush()

        # ★★★ SI→フィルタープリセット 自動連動（2段階）★★★
        # 優先度: SI登録プロファイル > ジャンル自動判定 > 現状維持
        # ★ bypass/calm/deep/spatial(3D)中はユーザー選択を維持（自動変更しない）
        _si_preset_resolved = current_filter_preset in _STICKY_FILTER_PRESETS
        try:
            # 【第1段階】SI登録プロファイルが明示的に決まっている場合はそれを使う
            if not _si_preset_resolved and _si_instance.current_profile_id and not _si_instance._last_was_default:
                _si_prof = _si_instance.db.get(_si_instance.current_profile_id)
                if _si_prof and hasattr(_si_prof, 'base_preset') and _si_prof.base_preset in SI_PRESET_TO_FILTER_PRESET:
                    _new_fp = SI_PRESET_TO_FILTER_PRESET[_si_prof.base_preset]
                    if _new_fp != 'default':
                        current_filter_preset = _new_fp
                        _si_preset_resolved = True
            elif not _si_preset_resolved and _si_instance.current_params and not _si_instance._last_was_default:
                _bp = getattr(_si_instance.current_params, 'preset_name', None) or \
                      getattr(_si_instance.current_params, 'base_preset', None)
                if _bp and _bp in SI_PRESET_TO_FILTER_PRESET and SI_PRESET_TO_FILTER_PRESET[_bp] != 'default':
                    current_filter_preset = SI_PRESET_TO_FILTER_PRESET[_bp]
                    _si_preset_resolved = True
        except Exception:
            pass

        # 【第2段階】SI未登録 or デフォルトプロファイルの場合はジャンルで自動判定
        # ジャンルタグで判定できない場合はタイトル・アーティスト名を補助参照
        if not _si_preset_resolved:
            _genre_str = _ti.get('genre', '') or track.get('genre', '')
            _genre_fp = _genre_to_filter_preset(_genre_str)
            if _genre_fp:
                current_filter_preset = _genre_fp
            else:
                _title_fp = _title_to_filter_preset(
                    _ti.get('title', '')     or track.get('title', ''),
                    _ti.get('artist', '')    or track.get('artist', ''),
                    _ti.get('album', '')     or track.get('album', ''),
                    _ti.get('composer', '')  or track.get('composer', ''),
                    _ti.get('performer', '') or track.get('performer', ''),
                )
                if _title_fp:
                    current_filter_preset = _title_fp
                else:
                    # ★★★ 修正: ジャンル・タイトルどちらにも一致しなかった場合、
                    # current_filter_preset を前の曲の値のまま放置しない。
                    # （例: 前曲がボーカル物でvocalに設定された後、
                    #  ジャンル情報の薄いストラヴィンスキーやヴィヴァルディの
                    #  ようなオーケストラ曲が続くと、誤ってvocal/pianoのまま
                    #  再生されてしまっていた。判定不能時は既定のオーケストラ
                    #  プリセットへ明示的にリセットする。）
                    current_filter_preset = 'musikverein'

    # ★★★ 【第3段階】music_mood_dbに手動設定した filter_preset があればそれを優先 ★★★
    # audio_profile がない場合のフォールバック
    # ★★★ 修正: [c]キーで明示的にDBへ保存したfilter_presetは、
    # audio_profile保存分と同様、常に最優先で復元する（stickyチェックを外す）。
    # stickyチェックは「SI自動判定による上書き防止」が目的であり、
    # ユーザーが[c]キーで明示的に保存した設定の復元を妨げるべきではない。
    if not _profile_loaded and current_filter_preset not in _STICKY_FILTER_PRESETS:
        _db_fp = track.get('filter_preset', '')
        if _db_fp and _db_fp in _FILTER_PRESET_MAP:
            current_filter_preset = _db_fp

    # ★★★ 【ジャズ自動ゲイン連動】★★★
    # 保存済みプロファイルがない場合のみ filter_preset に応じて入力ゲインを自動切替。
    # jazz → classical だった場合のみ jazz_pop (-3.5dB) に自動昇格。
    # 手動で general/jazz_pop/loud を選んでいる場合はそのまま維持する。
    # ★★★ 修正: ランダム再生等でJazzの次にMusikverein等クラシック系プリセットへ
    # 切り替わった際、この自動連動で上げたjazz_popゲインが引き継がれてしまう不具合を修正。
    # 自動昇格した場合のみ _gain_preset_auto_linked_jazz を立て、jazz以外に
    # 切り替わったタイミングでclassicalへ自動的に戻す。[g]キーでの手動変更時は
    # フラグをクリアするため、ユーザーが明示的に選んだゲインは上書きしない。
    if not _profile_loaded:
        if current_filter_preset == 'jazz':
            if current_gain_preset == 'classical':
                current_gain_preset = 'jazz_pop'
                _gain_preset_auto_linked_jazz = True
        else:
            if _gain_preset_auto_linked_jazz and current_gain_preset == 'jazz_pop':
                current_gain_preset = 'classical'
            _gain_preset_auto_linked_jazz = False

    # ★★★ Auto-apply sound-field presets (track memory > album memory > title rules > default) ★★★
    #   Reflected into the SI EQ and wobble before the filter is built, so no [r] reload is needed.
    try:
        if _qjifield is not None:
            _qjifield.on_track_start(track, _si_instance if SI_AVAILABLE else None, say=(terminal_print if SI_AVAILABLE else (lambda *_a, **_k: None)),
                                          context={'dsp': dsp_mode_active, 'venue': current_dsp_venue, 'filter_preset': current_filter_preset})
    except Exception:
        pass

    terminal_print(f"\n▶ Now playing: {track.get('title', 'Unknown')}")
    terminal_print(f"   Artist: {track.get('artist', 'Unknown')}")
    if _profile_loaded:
        terminal_print(f"   💾 Applied saved profile")

    # ★★★ Sonia Intelligence 音響設定表示 ★★★
    if SI_AVAILABLE and _si_instance and _si_instance.current_params:
        _si_line = _si_status_line()
        if _si_line:
            terminal_print(f"   {_si_line}")
        _fp_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
        # ジャンル自動判定かSI登録かを示す
        if SI_AVAILABLE and _si_instance and _si_instance._last_was_default:
            terminal_print(f"   🎛️  Filter: {_fp_label}  ✦auto-genre")
        else:
            terminal_print(f"   🎛️  Filter: {_fp_label}")
    elif not SI_AVAILABLE:
        # SI非使用時もジャンル自動判定を表示
        # ジャンルタグで判定できない場合はタイトル・アーティスト名を補助参照
        # ★ バイパス・calm・deep・spatial(3D)モード中はジャンル自動判定をスキップ（ユーザー選択を維持）
        if current_filter_preset not in _STICKY_FILTER_PRESETS:
            _genre_str = track.get('genre', '')
            _genre_fp = _genre_to_filter_preset(_genre_str)
            if _genre_fp:
                current_filter_preset = _genre_fp
            else:
                _title_fp = _title_to_filter_preset(
                    track.get('title', ''),
                    track.get('artist', ''),
                    track.get('album', ''),
                    track.get('composer', ''),
                    track.get('performer', ''),
                )
                if _title_fp:
                    current_filter_preset = _title_fp
                else:
                    # ★★★ 修正: 前の曲のフィルターを誤って引き継がないよう、
                    # 判定不能時は既定のオーケストラプリセットへリセットする ★★★
                    current_filter_preset = 'musikverein'
            # ★★★ 手動設定 filter_preset を優先 ★★★
            _db_fp = track.get('filter_preset', '')
            if _db_fp and _db_fp in _FILTER_PRESET_MAP:
                current_filter_preset = _db_fp
        _fp_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
        terminal_print(f"   🎛️  Filter: {_fp_label}  ✦auto-genre")
        # ★ Without SI, the filter preset is only settled here. Re-evaluate the per-venue default (V7/V8 x Musikverein, etc.) now that it is known
        try:
            if _qjifield is not None:
                _qjifield.on_track_start(track, None, say=terminal_print,
                                              context={'dsp': dsp_mode_active, 'venue': current_dsp_venue, 'filter_preset': current_filter_preset})
        except Exception:
            pass

    if current_audio_preset != 'none':
        preset_names = {
            'vocal': '🎤 Vocal preset',
            'soloist': '🎻 Soloist preset',
            'hall': '🏛️ Hall preset',
            'chamber': '🎼 Chamber preset',
            'stage': '🎭 Stage preset',
            'strings': '🎸 Strings preset'
        }
        terminal_print(f"   Sound: {preset_names.get(current_audio_preset, current_audio_preset)}")

    composer = track.get('composer', 'Unknown')
    conductor = track.get('conductor', 'Unknown')
    performer = track.get('performer', 'Unknown')

    if composer != 'Unknown':
        terminal_print(f"   Composer: {composer}")
    if conductor != 'Unknown':
        terminal_print(f"   Conductor: {conductor}")
    if performer != 'Unknown' and performer != track.get('artist', 'Unknown'):
        terminal_print(f"   Performer: {performer}")

    if current_playback_mode == 'tempo':
        features = track.get('features', {})
        tempo = features.get('tempo', 0)
        terminal_print(f"   Tempo: {tempo:.0f} BPM")

    mood = track.get('mood', 'Unknown')
    if mood != 'Unknown':
        color, reset = get_mood_color(mood)
        emoji = get_mood_emoji(mood)
        mood_names = {
            'happy': 'Happy',
            'calm': 'Calm',
            'energetic': 'Energetic',
            'melancholy': 'Melancholy',
            'intense': 'Intense',
            'ambient': 'Ambient',
            'moderate': 'Moderate'
        }
        mood_en = mood_names.get(mood, mood)
        terminal_print(f"   Mood: {color}{emoji} {mood_en}{reset}")
    
    if show_controls:
        terminal_print(f"🎹 [r]Restart | [f]Play folder in order | [n]Next | [b]Prev | [i]Show image again | [o]Add to favorites | [ and ] Volume | [v]Volume ON/OFF | [0]Bypass/[1-8]Sound field (DSP) | [u/k/j/m]USB guard (all/AS/RT/status): {_usb_guard_summary()} | [q]Quit to menu")
        _gp_labels = {'classical': 'Classical(0dB)', 'general': 'General(-1.5dB)', 'jazz_pop': 'Pop(-3.5dB)', 'loud': 'Loud(-5dB)'}
        terminal_print(f"🔊 [+][-]Output gain ({CURRENT_VOLUME:+d} dB) | [g]Input gain ({_gp_labels.get(current_gain_preset, current_gain_preset)}) | [c]Filter | [s]Save", end="")
        if SI_AVAILABLE:
            terminal_print(" | [z]Feedback | [x]Preset | [a]Register album | [h]Hall | [p]Profile | [e]Sound-field preset")
        else:
            terminal_print()

    track_path = track.get('path', '')
    if not os.path.exists(track_path):
        terminal_print(f"⚠ File not found: {track_path}")
        return False

    # ★★★ 修正1: 前回のプロセスを完全に終了 ★★★
    if current_processes['ffmpeg'] and current_processes['ffmpeg'].poll() is None:
        try:
            current_processes['ffmpeg'].terminate()
            current_processes['ffmpeg'].wait(timeout=1)
        except:
            try:
                current_processes['ffmpeg'].kill()
                current_processes['ffmpeg'].wait(timeout=0.5)
            except:
                pass
        time.sleep(0.15)  # プロセス終了後の安定化

    if current_processes['aplay'] and current_processes['aplay'].poll() is None:
        try:
            current_processes['aplay'].terminate()
            current_processes['aplay'].wait(timeout=1)
        except:
            try:
                current_processes['aplay'].kill()
                current_processes['aplay'].wait(timeout=0.5)
            except:
                pass
        time.sleep(0.15)  # プロセス終了後の安定化

    image_path = find_cover_image_safe(track_path)
    if image_path:
        feh_running = current_processes['feh'] and current_processes['feh'].poll() is None
        # ★★★ Folder playback: swap only the composited image without closing feh (no desktop flash between tracks) ★★★
        _cover_swapped = False
        if (COVER_SEAMLESS_FOLDER and feh_running
                and current_playback_mode == 'folder'
                and current_image_path == COVER_WITH_INFO_PATH):
            with info_display_lock:
                _seamless_info = current_track_info.copy()
            try:
                if create_cover_with_info(image_path, _seamless_info) == COVER_WITH_INFO_PATH:
                    _cover_swapped = True   # feh's --reload updates to the new image within a few hundred ms to 1 s
            except Exception:
                _cover_swapped = False      # On failure, relaunch feh as before
        if not _cover_swapped and (not feh_running or current_image_path != image_path):
            if feh_running:
                try:
                    current_processes['feh'].terminate()
                    current_processes['feh'].wait(timeout=1)
                except:
                    pass
            # ★★★ 曲情報付きで画像を表示 ★★★
            with info_display_lock:
                track_info_copy = current_track_info.copy()
            current_processes['feh'] = show_cover_image_with_info(image_path, track_info_copy)
            if current_processes['feh']:
                with terminal_io_lock:
                    sys.stdout.write(f"\033[s\033[9;1H🖼️ Cover: {os.path.basename(image_path)[:40]}\033[K\033[u")
                    sys.stdout.flush()

    try:
        subprocess.run(['which', 'ffmpeg'], check=True, capture_output=True)
        subprocess.run(['which', 'aplay'], check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        terminal_print(f"⚠ Required command not found: {e}")
        return False

    # ★★★ 自動歪み軽減装置: finally節で安全に参照できるよう既定値を用意 ★★★
    _declip_monitor_log_active = False
    _declip_trigger_active = False
    _declip_log_path = None
    _declip_stop_event = None
    _declip_thread = None

    try:
        if current_audio_preset != 'none':
            terminal_print(f"🎵 Playing with SoX (preset: {current_audio_preset})")
            sox_process = apply_audio_preset_via_sox(track_path, output_device, current_audio_preset)
            if sox_process:
                current_processes['aplay'] = sox_process
                time.sleep(0.2)  # ★★★ SoX起動後の安定化 ★★★
                
                while not stop_playback and not next_track_requested and not prev_track_requested and not mode_change_requested and not replay_requested:
                    try:
                        result = sox_process.poll()
                        if result is not None:
                            break
                        time.sleep(0.1)
                    except:
                        break
                
                if mode_change_requested:
                    try:
                        sox_process.terminate()
                        sox_process.wait(timeout=1)
                    except:
                        try:
                            sox_process.kill()
                        except:
                            pass
                return True
            else:
                # ★★★ 修正: SoXが失敗した場合のエラーメッセージを明確化 ★★★
                terminal_print("⚠️ SoX playback failed. Trying FFmpeg instead.")
        
        pass  # 🎵 FFmpeg再生中（情報バーに表示済み）
        
        # ★★★ 元のファイルのサンプリングレートを取得 ★★★
        original_sample_rate = get_sample_rate(track_path)
        
        # ★★★ アップサンプリング設定に応じて出力サンプリングレートを決定 ★★★
        if upsampling_target_rate > 0:
            output_sample_rate = upsampling_target_rate
            pass  # サンプリングレート情報（情報バーに表示済み）
        else:
            output_sample_rate = 48000 if dsp_mode_active else original_sample_rate
            pass  # サンプリングレート情報
        
        # ★★★ イコライザー統合 ★★★
        eq_filter = get_equalizer_ffmpeg_filter()
        eq_part = f'{eq_filter},' if eq_filter else ''

        # ★★★ Sonia Intelligence: SI EQデルタをeq_partに追加 ★★★
        if SI_AVAILABLE and _si_instance and _si_instance.current_params:
            _si_eq_str = _si_get_eq_filters(_qjifield.params_with_scene(_si_instance.current_params)
                                           if _qjifield is not None else _si_instance.current_params)
            if _si_eq_str:
                eq_part = eq_part + _si_eq_str + ','
        
        # ★★★ ゲインプリセットを取得 ★★★
        gain_db = GAIN_PRESETS.get(current_gain_preset, 0.0)
        
        # ★★★ 音量一定化フィルターを構築 ★★★
        # ※ かつては2パス実測方式が「解析待ちで再生が止まる」問題があり保留していたが、
        #    今回：キャッシュに実測値があれば即座に2パス(linear=true)の正確な正規化を使い、
        #    無ければ従来の1パス(dynamic)で再生しつつ、裏でこの曲と次の曲を先読み実測する
        #    方式に変更。再生開始は一切ブロックしない。
        loudness_filter = ''
        if loudness_normalization:
            _measured = _peek_cached_loudness(track_path) if track_path else None
            if _measured:
                loudness_filter = _format_linear_loudnorm(_measured)
            else:
                loudness_filter = 'loudnorm=I=-16:TP=-2.0:LRA=11,'
                if track_path:
                    _prefetch_loudness_async(track_path)  # 次回のために裏で今すぐ実測

            # 次に再生される曲も先読みで実測しておく（フォルダー再生は対象外）
            if current_playback_mode != 'folder':
                try:
                    _idx = current_playlist.index(track)
                    if _idx + 1 < len(current_playlist):
                        _next_path = current_playlist[_idx + 1].get('path', '')
                        if _next_path:
                            _prefetch_loudness_async(_next_path)
                except ValueError:
                    pass
        
        # ★★★ フィルター引数を構築（Air Particle Layer 対応） ★★★
        filter_args = _build_audio_filter_args(
            gain_db, tinnitus_reduction_mode, musikverein_room_effects,
            loudness_filter, eq_part, CURRENT_VOLUME, air_particle_layer,
            echo_mode=musikverein_echo_mode
        )

        # ★★★ ピークモニターGUI用ログ出力: 全再生モードで常時有効 ★★★
        # （ジャケットモード／フォルダー再生モードでもピークモニターGUIが表示できるように、
        #  astats+ametadataによるログ書き出し自体は再生モードを問わず常に行う。
        #  一方、自動歪み軽減装置の「ゲイン自動調整トリガー」は、従来通り
        #  フォルダー再生では作動させない（[f]や曲送りとの競合を避けるため）。）
        _declip_monitor_log_active = True
        _declip_trigger_active = auto_declip_enabled and current_playback_mode != 'folder'
        _declip_log_path = f'/tmp/qji_declip_{os.getpid()}.log'
        _declip_stop_event = None
        _declip_thread = None
        if _declip_monitor_log_active:
            try:
                if os.path.exists(_declip_log_path):
                    os.remove(_declip_log_path)
            except Exception:
                pass
            filter_args = _wrap_filter_args_with_declip_monitor(filter_args, _declip_log_path)

        # ── 頭切れ防止: パイプライン起動ラグ吸収のため微小な無音を先頭に注入 ──
        # ffmpeg起動(t=0) → aplay起動(t+100ms) → ALSAデバイス初期化(t+数十ms) の
        # 合計ラグ (~200ms) を吸収する。adelay はサンプリングレート非依存。
        # ★ バイパスモードは filter_args = ['-af', 'volume=...'] なので通常通り処理される。
        HEAD_PAD_MS = 300  # 頭切れ防止パディング(ミリ秒) ← 環境に応じて調整可
        if filter_args:  # バイパス含む全モード: filter_args が空でないことを確認
            if filter_args[0] == '-filter_complex':
                # Air Particle Layer ON: [0:a] の直後に adelay を挿入
                filter_args[1] = filter_args[1].replace(
                    '[0:a]',
                    f'[0:a]adelay={HEAD_PAD_MS}|{HEAD_PAD_MS},',
                    1  # 最初の1箇所のみ置換
                )
            else:
                # -af モード: フィルターチェーンの先頭に adelay を追加
                filter_args[1] = f'adelay={HEAD_PAD_MS}|{HEAD_PAD_MS},' + filter_args[1]

        ffmpeg_cmd = (
            ['ffmpeg', '-i', track_path, '-vn',
             '-ar', str(output_sample_rate),  # ★★★ サンプリングレートを明示的に指定 ★★★
             '-acodec', 'pcm_s32le']
            + filter_args
            + ['-f', 's32le', '-']  # ★ Switched from a WAV container to raw PCM (no header parsing needed for the gain relay)
        )

        # ★★★ aplayコマンドにもサンプリングレートを明示的に指定 ★★★
        aplay_cmd = [
            'aplay', 
            '-D', output_device, 
            '-f', 'S32_LE', '-c', '2', '-t', 'raw',  # ★ Explicitly raw PCM (no header)
            '-r', str(output_sample_rate),
            '--buffer-size=262144', 
            '--period-size=32768'
        ]

        # ★★★ Improve volume-adjustment responsiveness: a small-buffer variant used only when the gain relay is active ★★★
        # The normal --buffer-size=262144 (roughly 5.5s at 48kHz) is needed for glitch-free playback,
        # but while the gain relay is ON, that same ALSA ring buffer holds several seconds of audio
        # already rendered at the OLD volume — this is the main cause of the ~7-second lag before
        # [ / ] key presses or the Android slider actually take effect.
        # Shrink the buffer to roughly a quarter only while the relay is active, prioritizing
        # responsiveness (the direct-pipe path — same as the original qji.py — keeps the
        # stability-first buffer unchanged).
        aplay_cmd_live = [
            'aplay', 
            '-D', output_device, 
            '-f', 'S32_LE', '-c', '2', '-t', 'raw',
            '-r', str(output_sample_rate),  # ★ Always match ffmpeg's output rate (raw PCM has no header; keeps upsampling playing at the right speed)
            '--buffer-size=65536',   # ★ Roughly 1.4s at 48kHz
            '--period-size=8192'
        ]

        # ★★★ 診断用: Vinyl Emotion再生中に限り、ffmpeg/aplayのstderrを
        #     ログファイルに残す（通常はDEVNULLで握りつぶしていたため、
        #     "ぐじゃる"症状がバッファアンダーラン/ffmpeg側エラーなのか
        #     判別できなかった）。原因特定後はこの分岐は不要になる。
        _vinyl_debug = (current_filter_preset == 'vinyl_emotion')
        _ffmpeg_stderr = open('/tmp/qji_ffmpeg_debug.log', 'ab') if _vinyl_debug else subprocess.DEVNULL
        _aplay_stderr  = open('/tmp/qji_aplay_debug.log',  'ab') if _vinyl_debug else subprocess.DEVNULL
        if _vinyl_debug:
            _ts = time.strftime('%Y-%m-%d %H:%M:%S')
            for _f, _lbl in ((_ffmpeg_stderr, 'ffmpeg'), (_aplay_stderr, 'aplay')):
                _f.write(f'\n===== {_ts} [{_lbl}] track start: {track_path} =====\n'.encode())
                _f.flush()

        current_processes['ffmpeg'] = subprocess.Popen(
            ffmpeg_cmd,
            stdout=subprocess.PIPE,
            stderr=_ffmpeg_stderr
        )
        _widen_pipe_buffer(current_processes['ffmpeg'].stdout)  # ★ CPU競合時の音切れ耐性を上げる
        # adelay で起動ラグを吸収するため、ffmpeg→aplay 間の待機は最小限に短縮
        time.sleep(0.05)

        _gain_relay_stop = threading.Event()
        if GAIN_RELAY_AVAILABLE and is_live_gain_enabled():
            # ★ Insert the software gain relay just before aplay (lets [ / ] adjust volume
            #   instantly during normal/random playback too)
            current_processes['aplay'] = subprocess.Popen(
                aplay_cmd_live,
                stdin=subprocess.PIPE,
                stderr=_aplay_stderr
            )
            threading.Thread(
                target=_gain_relay_thread,
                args=(current_processes['ffmpeg'].stdout, current_processes['aplay'].stdin, _gain_relay_stop),
                daemon=True
            ).start()
        else:
            current_processes['aplay'] = subprocess.Popen(
                aplay_cmd,
                stdin=current_processes['ffmpeg'].stdout,
                stderr=_aplay_stderr
            )
            current_processes['ffmpeg'].stdout.close()

        # パイプライン安定化 (adelayが吸収するため短縮)
        time.sleep(0.05)

        # ★★★ 自動歪み軽減装置: 監視スレッド開始（ゲイン自動調整トリガーは通常/ランダム再生のみ） ★★★
        if _declip_trigger_active:
            _declip_stop_event = threading.Event()
            _declip_thread = threading.Thread(
                target=_declip_monitor_thread_func,
                args=(_declip_log_path, _declip_stop_event),
                daemon=True
            )
            _declip_thread.start()

        playback_start_time = time.time()
        while not stop_playback and not next_track_requested and not prev_track_requested and not mode_change_requested and not replay_requested:
            try:
                aplay_result = current_processes['aplay'].poll()
                if aplay_result is not None:
                    elapsed = time.time() - playback_start_time
                    ffmpeg_still_running = (
                        current_processes['ffmpeg'] and
                        current_processes['ffmpeg'].poll() is None
                    )
                    # ★★★ 修正: aplayが異常終了(非ゼロ)かつffmpegがまだ動いている場合は
                    # XRUNなどのデバイスエラー → ffmpegも停止して再生エラー扱いにする ★★★
                    if aplay_result != 0 and ffmpeg_still_running:
                        terminal_print(f"⚠️ aplay exited abnormally (code={aplay_result}, elapsed={elapsed:.1f}s) — possible device error")
                        try:
                            current_processes['ffmpeg'].terminate()
                            current_processes['ffmpeg'].wait(timeout=1)
                        except:
                            pass
                    break
                time.sleep(0.1)
            except:
                break

        if mode_change_requested:
            if current_processes['ffmpeg'] and current_processes['ffmpeg'].poll() is None:
                try:
                    current_processes['ffmpeg'].terminate()
                    current_processes['ffmpeg'].wait(timeout=1)
                except:
                    pass
            if current_processes['aplay'] and current_processes['aplay'].poll() is None:
                try:
                    current_processes['aplay'].terminate()
                    current_processes['aplay'].wait(timeout=1)
                except:
                    pass

        return True

    except Exception as e:
        terminal_print(f"⚠ Playback error: {e}")
        return False
    finally:
        # ★★★ 自動歪み軽減装置: 監視スレッド停止＆ログ後始末 ★★★
        if _declip_stop_event is not None:
            try:
                _declip_stop_event.set()
                if _declip_thread is not None:
                    _declip_thread.join(timeout=0.5)
            except Exception:
                pass
        if _declip_log_path:
            try:
                if os.path.exists(_declip_log_path):
                    os.remove(_declip_log_path)
            except Exception:
                pass

        if not next_track_requested and not prev_track_requested and not mode_change_requested:
            if current_processes['ffmpeg'] and current_processes['ffmpeg'].poll() is None:
                try:
                    current_processes['ffmpeg'].terminate()
                    current_processes['ffmpeg'].wait(timeout=2)
                except:
                    pass
            if current_processes['aplay'] and current_processes['aplay'].poll() is None:
                try:
                    current_processes['aplay'].terminate()
                    current_processes['aplay'].wait(timeout=2)
                except:
                    pass
        
        if _is_bluealsa_device(output_device):
            time.sleep(0.4)
        else:
            time.sleep(0.1)

# ===========================================================================
# ★★★ 音源別オーディオプロファイル 保存・読み込み ★★★
# ===========================================================================

def _collect_audio_profile() -> dict:
    """現在の全音響設定を辞書にまとめて返す。"""
    profile = {
        'filter_preset':          current_filter_preset,
        'gain_preset':            current_gain_preset,
        'musikverein_room_effects': musikverein_room_effects,
        'air_particle_layer':     air_particle_layer,
        'echo_mode':              musikverein_echo_mode,
        'tinnitus_reduction_mode': tinnitus_reduction_mode,
        'si_preset':              None,
        'si_params':              None,
    }
    # SI情報を追加
    if SI_AVAILABLE and _si_instance:
        # si_preset（アルバム登録プリセット名）
        if _si_instance.current_profile_id:
            prof = _si_instance.db.get(_si_instance.current_profile_id)
            if prof:
                profile['si_preset'] = getattr(prof, 'base_preset', None)
        # si_params（現在のパラメーター状態を直列化）
        if _si_instance.current_params:
            p = _si_instance.current_params
            profile['si_params'] = {
                'acoustic_space':    getattr(p, 'acoustic_space', None),
                'rt60_override':     getattr(p, 'rt60_override', None),
                'wet_override':      getattr(p, 'wet_override', None),
                'pre_delay_override':getattr(p, 'pre_delay_override', None),
                'side_ratio_override':getattr(p, 'side_ratio_override', None),
                'eq':                (_qjifield.eq_without_scene(dict(p.eq))
                                      if (_qjifield is not None and hasattr(p, 'eq') and p.eq)
                                      else (dict(p.eq) if hasattr(p, 'eq') and p.eq else {})),
                'base_preset':       getattr(p, 'preset_name', None)
                                     or getattr(p, 'base_preset', None),
            }
    return profile


def _save_audio_profile_to_db(album: str, folder: str, profile: dict):
    """
    music_mood_db.json の該当アルバム全トラックに audio_profile を書き戻す。
    album または folder でマッチング（どちらかが一致すれば対象）。
    """
    try:
        if not os.path.exists(DATABASE_FILE):
            print("  ⚠️ music_mood_db.json not found")
            return 0
        with open(DATABASE_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
        if not isinstance(db, list):
            return 0
        folder_norm = os.path.normpath(folder) if folder else ""
        updated = 0
        for track in db:
            t_album  = track.get("album", "")
            t_folder = os.path.normpath(os.path.dirname(track.get("path", "")))
            if ((album and t_album == album)
                    or (folder_norm and t_folder == folder_norm)):
                track["audio_profile"] = profile
                # 互換性のため個別フィールドも更新
                if profile.get('filter_preset'):
                    track["filter_preset"] = profile['filter_preset']
                if profile.get('si_preset'):
                    track["si_preset"] = profile['si_preset']
                updated += 1
        if updated > 0:
            with open(DATABASE_FILE, "w", encoding="utf-8") as f:
                json.dump(db, f, ensure_ascii=False, indent=2)
        return updated
    except Exception as e:
        print(f"  ⚠️ Profile save error: {e}")
        return 0


def _load_audio_profile_from_track(track: dict):
    """
    トラックの audio_profile フィールドを読み込み、全設定を復元する。
    呼び出しは play_one_track の冒頭で行う。
    """
    global current_filter_preset, current_gain_preset
    global musikverein_room_effects, air_particle_layer, musikverein_echo_mode
    global tinnitus_reduction_mode

    profile = track.get('audio_profile', None)
    if not profile or not isinstance(profile, dict):
        return False  # プロファイルなし

    # 基本設定を復元
    # ★★★ 修正: 保存済みプロファイルは常に最優先で復元する ★★★
    # stickyチェック（bypass/calm/deep/spatial維持）は「SI自動判定による上書き防止」が
    # 目的であり、ユーザーが明示的に保存したプロファイルの復元を妨げるべきではない。
    # ランダム再生等で直前の曲の処理中にcurrent_filter_presetがたまたま
    # stickyプリセットの値になっていた場合でも、保存済みプロファイルは必ず復元する。
    if 'filter_preset' in profile and profile['filter_preset'] in _FILTER_PRESET_MAP:
        current_filter_preset = profile['filter_preset']
    if 'gain_preset' in profile and profile['gain_preset'] in GAIN_PRESETS:
        current_gain_preset = profile['gain_preset']
    if 'musikverein_room_effects' in profile:
        musikverein_room_effects = bool(profile['musikverein_room_effects'])
    if 'air_particle_layer' in profile:
        air_particle_layer = bool(profile['air_particle_layer'])
    if 'echo_mode' in profile:
        musikverein_echo_mode = profile['echo_mode']
    if 'tinnitus_reduction_mode' in profile:
        tinnitus_reduction_mode = bool(profile['tinnitus_reduction_mode'])

    # SI パラメーターを復元
    if SI_AVAILABLE and _si_instance:
        si_params_dict = profile.get('si_params', None)
        if si_params_dict and isinstance(si_params_dict, dict):
            try:
                from filter_builder import params_from_preset
                base = si_params_dict.get('base_preset') or 'default'
                params = params_from_preset(base)
                # 各オーバーライドを適用
                for attr in ('acoustic_space', 'rt60_override', 'wet_override',
                             'pre_delay_override', 'side_ratio_override'):
                    val = si_params_dict.get(attr)
                    if val is not None:
                        setattr(params, attr, val)
                # EQデルタを復元
                eq_saved = si_params_dict.get('eq', {})
                if eq_saved and hasattr(params, 'eq'):
                    for band, gain in eq_saved.items():
                        params.eq[band] = gain
                _si_instance.current_params = params
            except Exception as e:
                pass  # SI復元失敗は無視して続行

    return True


def _suggest_save_granularity(title: str, genre: str, album: str) -> str:
    """
    曲タイトル・ジャンル・アルバム名から保存粒度の推奨を返す。
    'album'  → アルバム単位推奨
    'track'  → 曲単位推奨
    """
    haystack = ' '.join([title, genre, album]).lower()

    album_keywords = [
        'symphony', 'symphonie', 'sinfonie', 'sinfonia',
        '交響曲', '交響詩',
        'concerto', 'konzert', '協奏曲',
        'sonata', 'sonate', 'ソナタ',
        'quartet', 'quintett', 'string quartet',
        '弦楽四重奏', '弦楽五重奏', '室内楽',
        'suite', 'partita', 'セレナーデ', 'serenade',
        'mass', 'messe', 'missa', 'requiem', 'レクイエム',
        'oratorio', 'cantata', 'カンタータ',
        'opera', 'オペラ', 'overture', '序曲',
        'trio', 'piano trio', '三重奏',
        'classical', 'クラシック',
        'op.', 'no.', 'k.',
    ]

    track_keywords = [
        'nocturne', '夜想曲', 'ノクターン',
        'etude', 'étude', '練習曲', 'エチュード',
        'prelude', '前奏曲', 'プレリュード',
        'impromptu', '即興曲',
        'ballade', 'バラード',
        'mazurka', 'マズルカ',
        'waltz', 'valse', 'ワルツ',
        'jazz', 'ジャズ', 'blues', 'ブルース',
        'pop', 'ポップ', 'rock', 'ロック',
        'vocal', 'ヴォーカル', 'song', '歌',
        'folk', 'フォーク', 'bossa', 'samba',
    ]

    album_score = sum(1 for kw in album_keywords if kw in haystack)
    track_score = sum(1 for kw in track_keywords if kw in haystack)

    if track_score > album_score:
        return 'track'
    else:
        return 'album'  # 同点・判断不能はアルバム単位をデフォルト


def _save_audio_profile_to_track(file_path: str, profile: dict) -> bool:
    """
    music_mood_db.json の指定ファイルパスの1曲のみに
    audio_profile を書き戻す（曲単位保存）。
    """
    try:
        if not os.path.exists(DATABASE_FILE):
            print("  ⚠️ music_mood_db.json not found")
            return False
        with open(DATABASE_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
        if not isinstance(db, list):
            return False
        norm_path = os.path.normpath(file_path)
        for track in db:
            if os.path.normpath(track.get("path", "")) == norm_path:
                track["audio_profile"] = profile
                if profile.get('filter_preset'):
                    track["filter_preset"] = profile['filter_preset']
                if profile.get('si_preset'):
                    track["si_preset"] = profile['si_preset']
                with open(DATABASE_FILE, "w", encoding="utf-8") as f:
                    json.dump(db, f, ensure_ascii=False, indent=2)
                return True
        print("  ⚠️ Target track not found in database")
        return False
    except Exception as e:
        print(f"  ⚠️ Profile save error: {e}")
        return False


def _sync_profile_to_memory(profile: dict, file_path: str = None,
                             album: str = None, folder: str = None):
    """
    [s]キーでDBへ保存したプロファイルを、メモリ上のトラック辞書
    （current_playing_track / current_playlist / current_folder_tracks）
    にも即座に反映する。
    ★★★ 修正: これまでDB書き込みのみ行い、メモリ上のtrack辞書を
    更新していなかったため、保存直後にリプレイしても
    audio_profileが空のままSI/ジャンル自動判定が再び走ってしまい、
    「保存したはずのフィルターが元に戻る」不具合の原因になっていた。 ★★★
    file_path 指定時は曲単位、album/folder 指定時はアルバム単位でマッチする。
    """
    global current_playing_track, current_playlist, current_folder_tracks

    norm_path = os.path.normpath(file_path) if file_path else None
    folder_norm = os.path.normpath(folder) if folder else ""

    def _matches(t):
        if norm_path is not None:
            return os.path.normpath(t.get("path", "")) == norm_path
        t_album = t.get("album", "")
        t_folder = os.path.normpath(os.path.dirname(t.get("path", "")))
        return ((album and t_album == album)
                or (folder_norm and t_folder == folder_norm))

    def _apply(t):
        t["audio_profile"] = profile
        if profile.get('filter_preset'):
            t["filter_preset"] = profile['filter_preset']
        if profile.get('si_preset'):
            t["si_preset"] = profile['si_preset']

    try:
        if current_playing_track is not None and _matches(current_playing_track):
            _apply(current_playing_track)
        for t in current_playlist:
            if _matches(t):
                _apply(t)
        for t in current_folder_tracks:
            if _matches(t):
                _apply(t)
    except Exception:
        pass


def _redisplay_current_cover() -> bool:
    """
    Re-display the currently playing track's cover art (with the info
    overlay), used right after saving an audio profile with [s].

    Playback itself is never touched here (no ffmpeg/aplay calls) — only the
    cover window is redrawn — so audio keeps playing gaplessly and the track
    doesn't restart. Returns True if a cover was shown, False otherwise
    (e.g. no artwork found for this track).
    """
    global current_image_path

    try:
        # Identify the path of the playing track (current_playing_track first, otherwise from the display info)
        track_path = None
        if current_playing_track and current_playing_track.get('path'):
            track_path = current_playing_track.get('path')
        if not track_path:
            with info_display_lock:
                track_path = current_track_info.copy().get('file_path')
        if not track_path:
            return False

        image_path = find_cover_image_safe(track_path)
        if not image_path:
            return False

        with info_display_lock:
            _ti_copy = current_track_info.copy()

        # Close any existing feh window before showing it again (prevents duplicate windows)
        _feh = current_processes.get('feh')
        if _feh and _feh.poll() is None:
            try:
                _feh.terminate()
                _feh.wait(timeout=1)
            except Exception:
                try:
                    _feh.kill()
                except Exception:
                    pass

        current_processes['feh'] = show_cover_image_with_info(image_path, _ti_copy)
        # NOTE: current_image_path is already set correctly inside
        # show_cover_image_with_info() (to the composited image with the
        # info overlay). Do NOT overwrite it here with the raw image_path —
        # doing so used to make the later [i] (redisplay) key show the plain
        # jacket with no info overlay, since show_cover_image() just
        # redisplays whatever current_image_path currently points to.
        return bool(current_processes['feh'])
    except Exception as e:
        try:
            terminal_print(f"⚠️ Failed to redisplay cover art: {e}")
        except Exception:
            pass
        return False


def _do_save_profile():
    """
    [s]キー: 現在の全音響設定を音源プロファイルとして保存。
    曲単位 / アルバム単位をジャンル・タイトルから推奨し、ユーザーが選択する。
    """
    global current_gain_preset, _gain_preset_auto_linked_jazz

    _si_display_event.clear()
    try:
        time.sleep(0.60)

        # Fix: clear any "left-over jazz auto-promoted gain" before saving.
        # current_gain_preset is a carried-over variable that is not reset between tracks;
        # it is promoted to jazz_pop automatically only for the jazz preset, and is restored
        # automatically only when switching back to a non-jazz preset (that rewind runs only
        # on a normal track advance, not for tracks that have a saved profile).
        # So if you press [s] on a classical track right after a jazz track, the stale
        # jazz_pop used to be saved for the whole album, and that album then always played
        # with the "Pop" gain from then on.
        # Resolve just this inconsistency right before saving (a manual choice with the
        # [g] key sets _gain_preset_auto_linked_jazz to False, so it is not overwritten).
        if (_gain_preset_auto_linked_jazz
                and current_filter_preset != 'jazz'
                and current_gain_preset == 'jazz_pop'):
            current_gain_preset = 'classical'
            _gain_preset_auto_linked_jazz = False

        with info_display_lock:
            _ti = current_track_info.copy()
        title     = _ti.get('title',     '---')
        album     = _ti.get('album',     '')
        genre     = _ti.get('genre',     '')
        file_path = _ti.get('file_path', '')
        folder    = os.path.dirname(file_path)

        profile   = _collect_audio_profile()
        _fp_label = FILTER_PRESET_LABELS.get(profile['filter_preset'], profile['filter_preset'])

        suggestion = _suggest_save_granularity(title, genre, album)

        with terminal_io_lock:
            sys.stdout.write("\n" * 3)
            sys.stdout.flush()
            print("\n")
            print("┌──────────────────────────────────────────────────────┐")
            print("│  💾  Save audio profile                              │")
            print("├──────────────────────────────────────────────────────┤")
            print(f"│  Track : {title[:43]:<43} │")
            print(f"│  Album : {(album or '---')[:43]:<43} │")
            print(f"│  Genre : {(genre or '---')[:43]:<43} │")
            print("├──────────────────────────────────────────────────────┤")
            _gp_label_for_confirm = {
                'classical': 'Classical (0 dB)',
                'general':   'General (-1.5 dB)',
                'jazz_pop':  'Pop (-3.5 dB)',
                'loud':      'Loud (-5 dB)',
            }.get(profile['gain_preset'], profile['gain_preset'])
            print(f"│  Filter        : {_fp_label:<38} │")
            print(f"│  Input gain    : {_gp_label_for_confirm:<38} │")
            print(f"│  Output gain   : {CURRENT_VOLUME:+d} dB{'':<35} │")
            print(f"│  Musikverein   : {'ON' if profile['musikverein_room_effects'] else 'OFF':<38} │")
            print(f"│  Air Layer     : {'ON' if profile['air_particle_layer'] else 'OFF':<38} │")
            print(f"│  Echo mode     : {profile['echo_mode']:<38} │")
            print(f"│  Tinnitus red. : {'ON' if profile['tinnitus_reduction_mode'] else 'OFF':<38} │")
            if profile.get('si_params') and profile['si_params'].get('acoustic_space'):
                print(f"│  Acoustic space: {profile['si_params']['acoustic_space']:<38} │")
            if profile.get('si_params') and profile['si_params'].get('eq'):
                eq_str = str({k: f"{v:+.1f}" for k, v in profile['si_params']['eq'].items()
                              if abs(v) >= 0.1})[:38]
                print(f"│  EQ delta      : {eq_str:<38} │")
            print("├──────────────────────────────────────────────────────┤")
            t_mark = "  ← ★ recommended" if suggestion == 'track' else ""
            a_mark = "  ← ★ recommended" if suggestion == 'album' else ""
            print(f"│  Select save scope:                                  │")
            print(f"│    1. 🎵 This track only{t_mark:<27} │")
            print(f"│    2. 🏛️  Entire album{a_mark:<29} │")
            print(f"│    Enter = Cancel                                    │")
            print("└──────────────────────────────────────────────────────┘")
            sys.stdout.flush()

        choice = _si_readline("  Select (1/2): ").strip()

        _saved_ok = False  # if the save succeeds, return to the cover automatically

        if choice == '1':
            if not file_path:
                with terminal_io_lock:
                    print("  ⚠️ File path unavailable")
            else:
                ok = _save_audio_profile_to_track(file_path, profile)
                if ok:
                    _sync_profile_to_memory(profile, file_path=file_path)
                    _saved_ok = True
                with terminal_io_lock:
                    if ok:
                        print(f"\n  ✅ Profile saved for '{title[:40]}'")
                        print(f"     Will be applied automatically next time this track plays")
                    else:
                        print("  ⚠️ Could not save")

        elif choice == '2':
            updated = _save_audio_profile_to_db(album, folder, profile)
            if updated > 0:
                _sync_profile_to_memory(profile, album=album, folder=folder)
                _saved_ok = True
            with terminal_io_lock:
                if updated > 0:
                    tgt = album or os.path.basename(folder) or 'Unknown'
                    print(f"\n  ✅ Profile saved for {updated} track(s) in '{tgt[:40]}'")
                    print(f"     Will be applied automatically from next playback")
                else:
                    print("  ⚠️ Could not save (no matching tracks found in the database)")

        else:
            with terminal_io_lock:
                print("  Cancelled")

        # ★★★ On a successful save, skip the Enter prompt and go straight back
        #     to the cover art. Playback was never actually paused, so the old
        #     "[Press Enter to resume]" prompt did nothing useful and never
        #     brought the cover back either. ★★★
        if _saved_ok:
            with terminal_io_lock:
                print("\n  🖼️  Returning to cover art...")
                sys.stdout.flush()
            time.sleep(0.4)
            if not _redisplay_current_cover():
                with terminal_io_lock:
                    print("  ℹ️  No cover art found (playback continues).")
                    sys.stdout.flush()
        else:
            _si_readline("  [Press Enter to return] ")
    finally:
        _si_display_event.set()


# ===========================================================================
# ★★★ 音源別オーディオプロファイル ここまで ★★★
# ===========================================================================


def _do_filter_select(airplay_mode=False, station_name=None):
    """
    [c]キー: 再生中フィルタープリセットを手動変更。
    選択後にmusic_mood_db.jsonへ書き戻すオプションあり。
    airplay_mode=True のときは Enter 待ちをスキップして自動再開する。
    station_name が指定された場合（ラジオ再生時）は、見出しとサブタイトルを
    「ラジオ音場選択」表記に切り替え、曲名ではなく局名を表示する。
    """
    global current_filter_preset, current_playlist

    _si_display_event.clear()
    try:
        time.sleep(0.60)  # info_display_threadのsleep(0.5)より長く待つ

        # 現在再生中の曲情報を取得
        with info_display_lock:
            _ti = current_track_info.copy()
        title  = _ti.get('title', '---')[:40]
        album  = _ti.get('album', '')
        folder = os.path.dirname(_ti.get('file_path', ''))

        _PRESETS_LIST = [
            ('musikverein', '🎻  Musikverein (Orchestra)   Standard orchestral'),
            ('piano',       '🎹  Piano                    Solo piano'),
            ('chamber',     '🏠  Chamber                  Chamber music / string quartet'),
            ('vocal',       '🎙  Vocal                    Vocal / opera'),
            ('jazz',        '🎷  Jazz                     Jazz'),
            ('calm',        '🌿  Calm                     Calm, still water'),
            ('deep',        '🌊  Deep                     Deep, submerged'),
            ('spatial',     '🌐  Spatial                  3D spatial audio, for headphones'),
            ('vinyl_emotion','💿  Vinyl Emotion            Analog texture / warmth'),
            ('radio',       '📻  Radio                    Lightweight, stable ffmpeg field for radio'),
        ]

        with terminal_io_lock:
            sys.stdout.write("\033[2J\033[H")
            sys.stdout.flush()
            print("\n")
            print("┌──────────────────────────────────────────────────────┐")
            if station_name:
                print("│  🎛️  Select radio sound field                        │")
            else:
                print("│  🎛️  Change filter preset                            │")
            print("├──────────────────────────────────────────────────────┤")
            if station_name:
                print(f"│  Station: {station_name[:40]:<41} │")
            else:
                print(f"│  Track: {title:<43} │")
            print("├──────────────────────────────────────────────────────┤")

            for i, (key, label) in enumerate(_PRESETS_LIST, 1):
                cur = "●" if key == current_filter_preset else " "
                print(f"│  {cur} {i}. {label:<47} │")

            print("├──────────────────────────────────────────────────────┤")
            print("│  [Enter only] Cancel                                 │")
            print("└──────────────────────────────────────────────────────┘")
            sys.stdout.flush()

        choice = _si_readline("  Select a number → ")
        if not choice or not choice.strip().isdigit():
            with terminal_io_lock:
                print("  Cancelled")
            return

        idx = int(choice.strip()) - 1
        if not (0 <= idx < len(_PRESETS_LIST)):
            with terminal_io_lock:
                print("  Invalid number")
            return

        new_preset, new_label = _PRESETS_LIST[idx]
        old_preset = current_filter_preset
        current_filter_preset = new_preset
        with terminal_io_lock:
            print(f"\n  ✅ Filter changed: {FILTER_PRESET_LABELS.get(new_preset, new_preset)}")

        # ── music_mood_db への書き戻しを確認 ──
        if album or folder:
            save_choice = _si_readline("  Remember this for the whole album? (y/Enter=skip) → ")
            if save_choice.strip().lower() == 'y':
                try:
                    if not os.path.exists(DATABASE_FILE):
                        with terminal_io_lock:
                            print("  ⚠️ music_mood_db.json not found")
                    else:
                        with open(DATABASE_FILE, "r", encoding="utf-8") as f:
                            db = json.load(f)
                        if isinstance(db, list):
                            folder_norm = os.path.normpath(folder) if folder else ""
                            updated = 0
                            for track in db:
                                t_album  = track.get("album", "")
                                t_folder = os.path.normpath(os.path.dirname(track.get("path", "")))
                                if ((album and t_album == album)
                                        or (folder_norm and t_folder == folder_norm)):
                                    track["filter_preset"] = new_preset
                                    # ★★★ 修正: audio_profile内にも独自のfilter_presetが
                                    # 保存されている場合、それが再生時に無条件で最優先されて
                                    # しまい、今回のアルバム一括変更が反映されない不具合が
                                    # あった（[s]で個別保存済みの曲だけ再現）。
                                    # audio_profile側のfilter_presetも同時に揃えることで、
                                    # 「曲によっては適用されない」現象を防ぐ。
                                    _ap = track.get("audio_profile")
                                    if isinstance(_ap, dict) and "filter_preset" in _ap:
                                        _ap["filter_preset"] = new_preset
                                    updated += 1
                            if updated > 0:
                                with open(DATABASE_FILE, "w", encoding="utf-8") as f:
                                    json.dump(db, f, ensure_ascii=False, indent=2)
                                with terminal_io_lock:
                                    print(f"  📝 Recorded filter_preset='{new_preset}' for {updated} track(s)")
                                # ★ 修正: メモリ上の current_playlist のトラック辞書も更新する。
                                # DB書き込みだけではリプレイ時の track.get('filter_preset') が
                                # 空のままになり、SI が上書きするバグを防ぐ。
                                try:
                                    _fn = os.path.normpath(folder) if folder else ""
                                    for _t in current_playlist:
                                        _ta = _t.get("album", "")
                                        _tf = os.path.normpath(os.path.dirname(_t.get("path", "")))
                                        if ((album and _ta == album)
                                                or (_fn and _tf == _fn)):
                                            _t["filter_preset"] = new_preset
                                            _tap = _t.get("audio_profile")
                                            if isinstance(_tap, dict) and "filter_preset" in _tap:
                                                _tap["filter_preset"] = new_preset
                                    # ★★★ 修正: フォルダー/ジャケットモード再生中の
                                    # current_folder_tracks も同様に更新する。
                                    # ここを更新しないと、フォルダー再生中に[c]で
                                    # アルバム一括保存しても同フォルダー内の次の曲で
                                    # 反映されない不具合が起きる。 ★★★
                                    for _t in current_folder_tracks:
                                        _ta = _t.get("album", "")
                                        _tf = os.path.normpath(os.path.dirname(_t.get("path", "")))
                                        if ((album and _ta == album)
                                                or (_fn and _tf == _fn)):
                                            _t["filter_preset"] = new_preset
                                            _tap = _t.get("audio_profile")
                                            if isinstance(_tap, dict) and "filter_preset" in _tap:
                                                _tap["filter_preset"] = new_preset
                                except Exception:
                                    pass
                            else:
                                with terminal_io_lock:
                                    print("  ⚠️ No matching tracks found in the database")
                except Exception as e:
                    with terminal_io_lock:
                        print(f"  ⚠️ Error writing back to database: {e}")

        if not airplay_mode:
            _si_readline("  [Press Enter to resume playback with new filter] ")
    finally:
        _si_display_event.set()


def keyboard_listener():
    """キーボードリスナー"""
    global stop_playback, next_track_requested, prev_track_requested, current_image_path
    global current_playback_mode, mode_change_requested, current_folder_tracks, replay_requested  # ★★★ replay_requestedを追加 ★★★
    global air_particle_layer, si_feedback_requested, si_hall_requested, si_input_active
    global current_filter_preset  # ★★★ 追加: 再生中フィルター変更対応 ★★★
    global CURRENT_VOLUME, current_gain_preset  # ★★★ 追加: 再生中ゲイン調整対応 ★★★
    global _gain_preset_auto_linked_jazz  # ★★★ 追加: 手動変更時はjazz自動連動フラグを解除 ★★★
    # ★ 修正: setraw()を呼ぶ前にターミナル設定を保存（より安全）
    try:
        old_settings = termios.tcgetattr(sys.stdin)
        # ★ すでに raw の状態(前のキー入力スレッドがまだ生きている等)を「元の設定」として覚えると、
        #   終了時にその raw を復元してしまい、ターミナルが元に戻らなくなる。ふつうの状態の設定があれば、そちらを使う。
        if not (old_settings[3] & termios.ICANON) and _TERM_BASELINE is not None:
            old_settings = _TERM_BASELINE
    except Exception:
        old_settings = None
    try:
        tty.setraw(sys.stdin.fileno())
        # ★ setraw() also disables output post-processing (OPOST), so a plain print("\n") moves down
        #   without a carriage return and text drifts into a staircase. Re-enable output processing
        #   only (key input stays raw).
        try:
            _oa = termios.tcgetattr(sys.stdin)
            _oa[1] |= (termios.OPOST | termios.ONLCR)
            termios.tcsetattr(sys.stdin, termios.TCSANOW, _oa)
        except Exception:
            pass
        # ★★★ 修正: 起動時にstdinの残留バッファをフラッシュ（メニュー操作の残り入力を無視） ★★★
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
        # バッファに溜まっていた入力を読み捨てる（最大50文字）
        _flush_count = 0
        while _flush_count < 50 and select.select([sys.stdin], [], [], 0)[0]:
            sys.stdin.read(1)
            _flush_count += 1
        while not stop_playback:
            # ★★★ SI入力中はkeyboard_listenerを一時停止 ★★★
            if si_input_active:
                time.sleep(0.05)
                continue
            if select.select([sys.stdin], [], [], 0.1)[0]:
                key = sys.stdin.read(1).lower()
                if key == 'r':
                    # ★★★ 追加: 曲を頭から再生し直す ★★★
                    replay_requested = True
                    terminal_print("\n🔄 Restarting track from beginning")
                elif key == 'f':
                    if current_playing_track and current_playing_track.get('path'):
                        folder_path = os.path.dirname(current_playing_track['path'])
                        current_folder_tracks = get_folder_tracks(folder_path)
                        if current_folder_tracks:
                            current_playback_mode = 'folder'
                            mode_change_requested = True
                            terminal_print(f"\n📁 Switched to folder mode: {len(current_folder_tracks)} tracks")
                elif key == 'i':
                    if current_image_path and os.path.exists(current_image_path):
                        if current_processes['feh'] and current_processes['feh'].poll() is None:
                            try:
                                current_processes['feh'].terminate()
                                current_processes['feh'].wait(timeout=1)
                            except:
                                pass
                        current_processes['feh'] = show_cover_image(current_image_path)
                        terminal_print(f"🖼️ Cover image redisplayed: {os.path.basename(current_image_path)}")
                elif key == 'q':
                    stop_playback = True
                    cleanup_processes()
                    break
                elif key == 'n':
                    next_track_requested = True
                elif key == 'b':
                    prev_track_requested = True
                elif key == 'w':
                    # ★★★ 音場調整（Air Particle Layer）ON/OFF トグル ★★★
                    air_particle_layer = not air_particle_layer
                    state = 'ON 🌿' if air_particle_layer else 'OFF'
                    terminal_print(f"\n👂 Air Particle Layer: {state}")
                    if air_particle_layer:
                        terminal_print("   Pink-noise layer enabled → applied from next track (press R to restart now)")
                    replay_requested = True  # 即座に現在曲に反映

                elif key == 'o':
                    # ★★★ [o] Add the currently playing track to Favorites ★★★
                    if current_playing_track and current_playing_track.get('path'):
                        _ok, _msg = add_favorite(current_playing_track)
                        terminal_print(f"\n{_msg}")
                    else:
                        terminal_print("\n⚠️ Couldn't get info for the currently playing track")

                # ━━ Sonia Intelligence キー ━━━━━━━━━━━━━━━
                elif key == 'z' and SI_AVAILABLE:
                    # ★★★ [z] Sonia Intelligence フィードバック入力 ★★★
                    _si_do_feedback()
                    replay_requested = True  # フィードバック適用後に現在曲を再開

                elif key == 'h' and SI_AVAILABLE:
                    # ★★★ [h] ホール（音響空間）選択 ★★★
                    _si_do_hall_select()
                    replay_requested = True

                elif key == 'p' and SI_AVAILABLE:
                    # ★★★ [p] SIプロファイル選択 ★★★
                    _si_do_profile_select()
                    replay_requested = True

                elif key == 'x' and SI_AVAILABLE:
                    # ★★★ [x] SI音響プリセット番号選択 ★★★
                    _si_do_preset_menu()
                    replay_requested = True

                elif key == 'a' and SI_AVAILABLE:
                    # ★★★ [a] アルバムプリセット手動登録 ★★★
                    _si_do_album_preset()
                    replay_requested = True

                elif key == 'c':
                    # ★★★ [c] フィルタープリセット手動変更 ★★★
                    _do_filter_select()
                    replay_requested = True  # 変更を即座に反映

                elif key in ('+', '='):
                    # ★★★ [+] 再生中ゲイン（音量）を +1dB ★★★
                    CURRENT_VOLUME = min(CURRENT_VOLUME + 1, 30)
                    terminal_print(f"\n🔊 Output gain: {CURRENT_VOLUME:+d} dB  ([+] up / [-] down)")
                    replay_requested = True  # 現在曲に即反映

                elif key == '-':
                    # ★★★ [-] 再生中ゲイン（音量）を -1dB ★★★
                    CURRENT_VOLUME = max(CURRENT_VOLUME - 1, -30)
                    terminal_print(f"\n🔉 Output gain: {CURRENT_VOLUME:+d} dB  ([+] up / [-] down)")
                    replay_requested = True  # 現在曲に即反映

                elif key == ']':
                    # ★★★ [ ] instant on-the-fly volume adjustment (+1dB, takes effect without stopping the track) ★★★
                    if is_live_gain_enabled():
                        _new_db = adjust_live_gain_db(+1.0)
                        terminal_print(f"\n🔊 Live volume adjustment: {_new_db:+.0f} dB  (] up / [ down)")
                    else:
                        terminal_print("\n⏸  Volume adjustment is OFF (press [v] to enable)")

                elif key == '[':
                    # ★★★ [ [ ] instant on-the-fly volume adjustment (-1dB, takes effect without stopping the track) ★★★
                    if is_live_gain_enabled():
                        _new_db = adjust_live_gain_db(-1.0)
                        terminal_print(f"\n🔉 Live volume adjustment: {_new_db:+.0f} dB  (] up / [ down)")
                    else:
                        terminal_print("\n⏸  Volume adjustment is OFF (press [v] to enable)")

                elif key == 'v':
                    # ★★★ [v] toggle the volume-adjustment feature itself ON/OFF (for strict A/B listening) ★★★
                    # ★ Fix: previously this only took effect "from the next track", requiring a manual
                    #   reload with [r] to affect the current track (confusing — easy to forget).
                    #   Set replay_requested so the current track reloads immediately, applying the
                    #   new routing (relay thread or direct pipe) right away.
                    _enabled = toggle_live_gain_enabled()
                    replay_requested = True
                    if _enabled:
                        terminal_print(f"\n🔊 Volume adjustment: ON (switched to the relay thread, applied to the current track now. Adjust with ]/[)")
                    else:
                        terminal_print(f"\n⏸  Volume adjustment: OFF (switched back to a direct pipe, applied to the current track now — same path as the original qji.py)")

                elif key == 'g':
                    # ★★★ [g] 入力ゲインプリセット循環 ★★★
                    _gain_order = ['classical', 'general', 'jazz_pop', 'loud']
                    _gain_labels = {
                        'classical': 'Classical (0 dB)',
                        'general':   'General (-1.5 dB)',
                        'jazz_pop':  'Pop (-3.5 dB)',
                        'loud':      'Loud (-5 dB)',
                    }
                    _cur_idx = _gain_order.index(current_gain_preset) if current_gain_preset in _gain_order else 0
                    current_gain_preset = _gain_order[(_cur_idx + 1) % len(_gain_order)]
                    _gain_preset_auto_linked_jazz = False  # ★ 手動選択なのでjazz自動連動の対象から外す
                    terminal_print(f"\n🎚️  Input gain preset: {_gain_labels[current_gain_preset]}  ([g] cycle / [s] save)")
                    replay_requested = True  # 現在曲に即反映

                elif key == 'u':
                    # ★★★ [u] Toggle both USB output noise guards ON/OFF together (for A/B comparison) ★★★
                    _new_state = toggle_usb_audio_output()
                    if _new_state is True:
                        terminal_print("\n🔌 USB output noise guard: ON (autosuspend disabled + RT priority)")
                    elif _new_state is False:
                        terminal_print("\n🔌 USB output noise guard: OFF (back to the normal state for comparison)")
                    terminal_print(f"🔌 Now: {_usb_guard_summary()}  (AS = autosuspend guard / RT = real-time priority)")

                elif key == 'k':
                    # ★★★ [k] Toggle only the USB autosuspend guard (for isolating causes) ★★★
                    _new_state = toggle_autosuspend_guard()
                    if _new_state is True:
                        terminal_print("\n🔌 USB autosuspend guard only: ON")
                    elif _new_state is False:
                        terminal_print("\n🔌 USB autosuspend guard only: OFF")
                    terminal_print(f"🔌 Now: {_usb_guard_summary()}")

                elif key == 'j':
                    # ★★★ [j] Toggle only the real-time priority guard (for isolating causes) ★★★
                    _new_state = toggle_rtprio_guard()
                    if _new_state is True:
                        terminal_print("\n🔌 Real-time priority guard only: ON")
                    elif _new_state is False:
                        terminal_print("\n🔌 Real-time priority guard only: OFF")
                    terminal_print(f"🔌 Now: {_usb_guard_summary()}")

                elif key in ('m', 'y'):
                    # ★★★ [m] (alias: y) Show the current USB noise-guard state (no toggling) ★★★
                    terminal_print(f"\n🔌 USB noise-guard state: {_usb_guard_summary()}  (AS = autosuspend guard / RT = real-time priority)")

                elif key in ('0', '1', '2', '3', '4', '5', '6', '7', '8'):
                    # ★★★ [0]=DSP bypass, [1]-[8] switch the DSP venue directly, in place ★★★
                    if dsp_mode_active:
                        if (toggle_dsp_bypass() if key == '0' else switch_dsp_venue(key)):
                            # ★ Playback (ffmpeg->aplay) is never touched — only the cover-art
                            #   badge is redrawn for the new DSP mode (no restart of the track).
                            _redisplay_current_cover()
                    else:
                        terminal_print("\n⚠️ DSP mode switching isn't available because Qji wasn't started in DSP mode (select Loopback at startup to enable it)")

                elif key == 's':
                    # ★★★ [s] 現在の全音響設定をプロファイルとして保存 ★★★
                    _do_save_profile()
                    # 保存のみ。再生は続行（replay不要）
                    # 画面クリア後にコントロール表示を再描画
                    try:
                        time.sleep(0.1)
                        terminal_print(f"\n🎹 [r]Restart | [f]Folder | [n]Next | [b]Prev | [i]Show image | [o]Favorite | [ and ] Volume | [v]Vol ON/OFF | [0]Bypass/[1-8]DSP | [u/k/j/m]USB guard: {_usb_guard_summary()} | [q]Menu")
                        _gp_l = {'classical': 'Classical(0dB)', 'general': 'General(-1.5dB)', 'jazz_pop': 'Pop(-3.5dB)', 'loud': 'Loud(-5dB)'}
                        terminal_print(f"🔊 [+][-]Output gain ({CURRENT_VOLUME:+d} dB) | [g]Gain ({_gp_l.get(current_gain_preset, current_gain_preset)}) | [c]Filter | [s]Save", end="")
                        if SI_AVAILABLE:
                            terminal_print(" | [z]Feedback | [x]Preset | [a]Album | [h]Hall | [p]Profile | [e]Sound-field preset")
                        else:
                            terminal_print()
                    except:
                        pass
                    # ── 画面クリア後にキーガイドを再表示 ──
                    time.sleep(0.1)
                    terminal_print(f"\n🎹 [r]Restart | [f]Folder | [n]Next | [b]Prev | [i]Show image | [o]Favorite | [ and ] Volume | [v]Vol ON/OFF | [0]Bypass/[1-8]DSP | [u/k/j/m]USB guard: {_usb_guard_summary()} | [q]Menu")
                    _fp = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
                    _gp_l2 = {'classical': 'Classical(0dB)', 'general': 'General(-1.5dB)', 'jazz_pop': 'Pop(-3.5dB)', 'loud': 'Loud(-5dB)'}
                    terminal_print(f"🔊 [+][-]Output gain ({CURRENT_VOLUME:+d} dB) | [g]Gain ({_gp_l2.get(current_gain_preset, current_gain_preset)}) | [c]Filter ({_fp}) | [s]Save", end="")
                    if SI_AVAILABLE:
                        terminal_print(" | [z]Feedback | [x]Preset | [a]Album | [h]Hall | [p]Profile | [e]Sound-field preset")
                    else:
                        terminal_print()

                elif key == 'e':
                    # ★★★ [e] -> [instrument / vocal / wobble / volume-link / memory (m) / current settings (?)] sound-field presets ★★★
                    #   Adjusts wobble_v7/v8 without restarting them (v7/v8 only). Instrument EQ takes effect from the next track / [r] reload.
                    try:
                        if _qjifield is None:
                            terminal_print("\n⚠️ qji_field_ctl.py (sound-field presets) was not found. Put it in ~/qji/camilladsp_test/ or install it with the QjiDSP installer")
                        else:
                            if not dsp_mode_active:
                                terminal_print("\n⚠️ Not in DSP mode, so the wobble side has no effect (instrument EQ only)")
                            elif current_dsp_venue not in ('7', '8'):
                                terminal_print("\nℹ️ You are not on v7/v8, so the wobble side is not applied (switch to [7] or [8])")
                            _qjifield.handle_two_stage_key(_si_instance if SI_AVAILABLE else None, say=terminal_print)
                            # ★ Once saved, return to the cover-art display like [s] does (audio keeps playing) ★
                            if _qjifield.consume_saved():
                                with terminal_io_lock:
                                    print("\n  🖼️  Returning to the cover-art display...")
                                    sys.stdout.flush()
                                time.sleep(0.4)
                                if not _redisplay_current_cover():
                                    with terminal_io_lock:
                                        print("  ℹ️  No cover image found (playback continues)")
                                        sys.stdout.flush()
                            try:
                                termios.tcflush(sys.stdin, termios.TCIFLUSH)
                            except Exception:
                                pass
                    except Exception as _e:
                        terminal_print(f"\n⚠️ Sound-field preset error: {_e}")
    except Exception as e:
        terminal_print(f"Keyboard listener error: {e}")
    finally:
        # ★ 修正: TCSADRAIN（出力バッファ待ち）→ TCSANOW（即時復元）
        # TCSADRAIN はffmpeg/aplayがまだ書き込み中だと長時間ブロックし
        # ターミナルがrawモードのまま固まる原因になる
        if old_settings is not None:
            try:
                termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
            except Exception:
                pass


def voice_listener():
    """再生中の音声コマンド認識（改良版）"""
    global stop_playback, next_track_requested, prev_track_requested
    global current_playback_mode, mode_change_requested, current_folder_tracks, replay_requested  # ★★★ replay_requestedを追加 ★★★
    if not VOICE_RECOGNITION_AVAILABLE:
        return
    if not os.path.exists(VOSK_MODEL_PATH):
        print("⚠️ Vosk model not found:", VOSK_MODEL_PATH)
        return

    q = queue.Queue()
    model = Model(VOSK_MODEL_PATH)

    device_id = USB_MIC_DEVICE_ID if USB_MIC_DEVICE_ID is not None else None
    try:
        import sounddevice as sd
        if device_id is not None:
            dev_info = sd.query_devices(device_id)
        else:
            default_dev = sd.default.device
            device_id = int(default_dev[0]) if isinstance(default_dev, (list, tuple)) and default_dev[0] is not None else device_id
            dev_info = sd.query_devices(device_id) if device_id is not None else None
        samplerate = int(dev_info['default_samplerate']) if dev_info and 'default_samplerate' in dev_info else 16000
    except Exception:
        samplerate = 16000

    rec = KaldiRecognizer(model, samplerate)

    def callback(indata, frames, time_, status):
        if status and os.environ.get("SOUNDDEVICE_DEBUG"):
            print(status, file=sys.stderr)
        try:
            if hasattr(indata, 'tobytes'):
                q.put(indata.tobytes())
            else:
                q.put(bytes(indata))
        except Exception:
            try:
                q.put(bytes(indata))
            except:
                pass

    try:
        with sd.RawInputStream(samplerate=samplerate, blocksize=8000, dtype='int16',
                               channels=1, callback=callback, device=device_id):
            terminal_print("🎤 Voice recognition started (offline Vosk)")
            terminal_print(f"🎤 Sample rate: {samplerate} Hz, device: {device_id}")
            while not stop_playback:
                try:
                    data = q.get(timeout=1)
                except queue.Empty:
                    continue
                if rec.AcceptWaveform(data):
                    result = json.loads(rec.Result())
                    command = result.get("text", "").strip()
                    if not command:
                        continue
                    terminal_print(f"🎤 Recognised: {command}")
                    # （既存のコマンド判定ロジックをそのまま使用）
                    if "フォルダ" in command or "フォルダー" in command:
                        if current_playing_track and current_playing_track.get('path'):
                            folder_path = os.path.dirname(current_playing_track['path'])
                            current_folder_tracks = get_folder_tracks(folder_path)
                            if current_folder_tracks:
                                current_playback_mode = 'folder'
                                mode_change_requested = True
                                terminal_print(f"\n📁 Switched to folder mode: {len(current_folder_tracks)} tracks")
                    elif "テンポ" in command:
                        current_playback_mode = 'tempo'
                        mode_change_requested = True
                        terminal_print("\n🎵 Switched to tempo mode")
                    elif "作曲家" in command or "さっきょくか" in command:
                        current_playback_mode = 'composer'
                        mode_change_requested = True
                        terminal_print("\n🎼 Switched to composer mode")
                    elif "演奏" in command or "えんそう" in command or "オーケストラ" in command:
                        current_playback_mode = 'performer'
                        mode_change_requested = True
                        terminal_print("\n🎻 Switched to performer mode")
                    elif "指揮" in command or "しき" in command:
                        current_playback_mode = 'conductor'
                        mode_change_requested = True
                        terminal_print("\n🎺 Switched to conductor mode")
                    elif "ジャンル" in command or "じゃんる" in command:
                        current_playback_mode = 'genre'
                        mode_change_requested = True
                        terminal_print("\n🎭 Switched to genre mode")
                    elif "ムード" in command or "むーど" in command:
                        current_playback_mode = 'mood'
                        mode_change_requested = True
                        terminal_print("\n🎭 Switched to mood mode")
                    elif "次" in command:
                        next_track_requested = True
                    elif "前" in command:
                        prev_track_requested = True
                    elif "もう一度" in command or "もういちど" in command or "リプレイ" in command or "最初から" in command:
                        # ★★★ 追加: 曲を頭から再生し直す音声コマンド ★★★
                        replay_requested = True
                        terminal_print("\n🔄 Restarting track from beginning")
                    elif "終了" in command or "ストップ" in command or "停止" in command:
                        stop_playback = True
                        cleanup_processes()
                        break
                    elif "画像" in command or "ジャケット" in command:
                        if current_image_path and os.path.exists(current_image_path):
                            if current_processes['feh'] and current_processes['feh'].poll() is None:
                                try:
                                    current_processes['feh'].terminate()
                                    current_processes['feh'].wait(timeout=1)
                                except:
                                    pass
                            current_processes['feh'] = show_cover_image(current_image_path)
                            terminal_print(f"🖼️ Cover image redisplayed: {os.path.basename(current_image_path)}")
    except Exception as e:
        terminal_print(f"Voice recognition error: {e}")
        terminal_print("💡 Hint: check that your USB microphone is connected")


# ===== ギャップレス再生機能 =====

def _gain_relay_thread(src_fh, dst_fh, stop_event, bytes_per_sample=4, channels=2):
    """
    Reads ffmpeg's stdout (raw PCM output, no header) and relays it to aplay's stdin,
    applying a software gain (_live_gain_db, attenuation only) along the way.

    - To avoid degrading audio quality: (1) attenuation only (0dB to -30dB), never
      amplification (so it can never clip); (2) processed vectorized with numpy
      (never a per-sample Python loop); (3) rounded before converting back to
      integers (to avoid a bias from truncation error).
    - Assumes raw PCM (S32_LE) with no container header, so no parsing is needed.
    """
    try:
        frame_bytes = bytes_per_sample * max(channels, 1)
        # ★ Favor smaller chunks for responsiveness (CPU load stays light thanks to numpy vectorization)
        # ★ A trade-off value between responsiveness and overhead (syscall frequency)
        read_size = 32768 - (32768 % frame_bytes) if frame_bytes else 32768
        dtype = {1: np.int8, 2: np.int16, 4: np.int32}.get(bytes_per_sample, np.int32)
        int_min = np.iinfo(dtype).min
        int_max = np.iinfo(dtype).max
        leftover = b''

        while not stop_event.is_set():
            raw = src_fh.read(read_size)
            if not raw:
                break
            data = leftover + raw
            usable_len = len(data) - (len(data) % frame_bytes)
            if usable_len <= 0:
                leftover = data
                continue
            leftover = data[usable_len:]
            block = data[:usable_len]

            gain = _get_live_gain_linear()
            if gain >= 0.999999:
                # While at 0dB (no attenuation), skip the computation and pass through as-is
                dst_fh.write(block)
            else:
                samples = np.frombuffer(block, dtype=dtype)
                scaled = np.round(samples.astype(np.float64) * gain)
                scaled = np.clip(scaled, int_min, int_max).astype(dtype)
                dst_fh.write(scaled.tobytes())
            dst_fh.flush()
    except (BrokenPipeError, ValueError, OSError):
        pass
    except Exception:
        pass
    finally:
        try:
            dst_fh.close()
        except Exception:
            pass


def create_concat_file_for_gapless(tracks, temp_dir):
    """
    FFmpegのconcatデマルチプレクサ用のファイルリストを作成

    Args:
        tracks: 再生する曲のリスト (track辞書のリスト)
        temp_dir: 一時ファイルを保存するディレクトリ

    Returns:
        concat_file_path: 作成されたconcatファイルのパス
    """
    concat_file_path = os.path.join(temp_dir, 'gapless_playlist.txt')

    with open(concat_file_path, 'w', encoding='utf-8') as f:
        for track in tracks:
            track_path = track.get('path', '')
            if os.path.exists(track_path):
                # ★★★ Fixed single-quote escaping ★★★
                # Previously replaced "'" with "'''" (three quotes), which is
                # NOT valid escaping for ffmpeg's concat file format. The
                # correct escape is close-quote + backslash-escaped-quote +
                # open-quote, i.e. "'\''" (4 characters). With the old,
                # incorrect "'''" escaping, any track whose filename contains
                # an apostrophe (e.g. an Italian tempo marking like
                # "L'istesso tempo") would have its path silently truncated
                # by ffmpeg's concat parser, causing ffmpeg to fail to open
                # the next file and the whole gapless stream to end right
                # after the previous track — with no error shown to the user.
                safe_path = track_path.replace("'", "'\\''")
                f.write(f"file '{safe_path}'\n")

    return concat_file_path

def _gapless_track_bounds(batch_tracks):
    """Returns the cumulative end time (in seconds) of each track in gapless playback (for tracking the current track).
    If even one track has no length in its tags, returns None (then no tracking is done and the first track stays as the current one)."""
    bounds = []
    total = 0.0
    for _t in batch_tracks:
        try:
            _a = File(_t.get('path', ''))
            _ln = float(_a.info.length)
        except Exception:
            return None
        if not (_ln > 0):
            return None
        total += _ln
        bounds.append(total)
    return bounds


def play_tracks_gapless(tracks, start_index=0):
    """
    ギャップレス再生で複数の曲を連続再生
    
    Args:
        tracks: 再生する曲のリスト (track辞書のリスト)
        start_index: 開始インデックス
    
    Returns:
        最後に再生された曲のインデックス
    """
    global stop_playback, current_processes, next_track_requested, prev_track_requested
    global current_playing_track, gapless_current_index, current_image_path
    global _gapless_restart_index, replay_requested
    
    if not tracks or start_index >= len(tracks):
        return start_index
    
    temp_dir = tempfile.mkdtemp()
    current_batch_start = start_index

    # ★★★ ピークモニターGUI用ログ出力: finally節で安全に参照できるよう既定値を用意 ★★★
    _declip_log_path = None

    try:
        # 再生する曲のリストを作成
        batch_tracks = tracks[start_index:]
        
        if not batch_tracks:
            return start_index
        
        # ★★★ 元のファイルのサンプリングレートを取得（最初の曲から） ★★★
        original_sample_rate = 48000  # デフォルト値
        if batch_tracks:
            first_track_path = batch_tracks[0].get('path', '')
            if os.path.exists(first_track_path):
                original_sample_rate = get_sample_rate(first_track_path)

        # ★★★ Pre-check for format mismatches (diagnostic warning only; playback is not stopped) ★★★
        _check_gapless_batch_format_mismatch(batch_tracks, original_sample_rate)

        # Concatファイルを作成
        concat_file = create_concat_file_for_gapless(batch_tracks, temp_dir)

        # ★★★ Sound-field presets: gapless runs through a single filter, so the first track's settings apply to the whole batch ★★★
        try:
            if _qjifield is not None and batch_tracks:
                _qjifield.on_track_start(batch_tracks[0], _si_instance if SI_AVAILABLE else None, say=terminal_print,
                                              context={'dsp': dsp_mode_active, 'venue': current_dsp_venue, 'filter_preset': current_filter_preset})
        except Exception:
            pass

        # ★★★ アップサンプリング設定に応じて出力サンプリングレートを決定 ★★★
        if upsampling_target_rate > 0:
            output_sample_rate = upsampling_target_rate
            pass  # サンプリングレート情報（情報バーに表示済み）
        else:
            output_sample_rate = 48000 if dsp_mode_active else original_sample_rate
            pass  # サンプリングレート情報
        
        # FFmpegコマンドを構築
        ffmpeg_cmd = ['ffmpeg', '-f', 'concat', '-safe', '0', '-i', concat_file]
        
        # ★★★ イコライザー統合 ★★★
        eq_filter = get_equalizer_ffmpeg_filter()
        eq_part = f'{eq_filter},' if eq_filter else ''

        # ★★★ Sonia Intelligence: SI EQデルタをeq_partに追加 ★★★
        if SI_AVAILABLE and _si_instance and _si_instance.current_params:
            _si_eq_str = _si_get_eq_filters(_qjifield.params_with_scene(_si_instance.current_params)
                                           if _qjifield is not None else _si_instance.current_params)
            if _si_eq_str:
                eq_part = eq_part + _si_eq_str + ','
        
        # ★★★ ゲインプリセットを取得 ★★★
        gain_db = GAIN_PRESETS.get(current_gain_preset, 0.0)
        
        # ★★★ 音量一定化フィルターを構築 ★★★
        # ※ ギャップレス再生は複数曲を1本のffmpegストリームに連結するため、
        #    曲ごとの2パス実測(build_loudnorm_filter)は適用できない。
        #    従来通りのリアルタイム1パス(dynamic)方式を使用する。
        loudness_filter = ''
        if loudness_normalization:
            loudness_filter = 'loudnorm=I=-16:TP=-2.0:LRA=11,'
        
        # ★★★ フィルター引数を構築（Air Particle Layer 対応） ★★★
        filter_args = _build_audio_filter_args(
            gain_db, tinnitus_reduction_mode, musikverein_room_effects,
            loudness_filter, eq_part, CURRENT_VOLUME, air_particle_layer,
            echo_mode=musikverein_echo_mode
        )

        # ★★★ ピークモニターGUI用ログ出力（フォルダー/ジャケットモードのギャップレス再生でも
        #     ピークモニターGUIを使えるように、astats+ametadataの監視分岐を追加する。
        #     このログ書き出しは音声を変化させないパススルー処理で、
        #     自動歪み軽減装置のゲイン自動調整トリガーはここでは行わない） ★★★
        _declip_log_path = f'/tmp/qji_declip_{os.getpid()}.log'
        try:
            if os.path.exists(_declip_log_path):
                os.remove(_declip_log_path)
        except Exception:
            pass
        filter_args = _wrap_filter_args_with_declip_monitor(filter_args, _declip_log_path)

        # ★★★ リクロッカー安定化: adelay で先頭7秒の無音を注入 ★★★
        # concatデマルチプレクサは全ファイルが同一コーデックである必要があるため
        # 無音WAVを混在させる代わりに ffmpeg フィルターで遅延（無音）を付加する。
        # adelay はサンプリングレート非依存で 44.1/48/96/192kHz すべてに対応。
        RECLOCKER_SILENCE_MS = 7000  # DCD-8 安定化に必要な無音長（ミリ秒）
        if filter_args[0] == '-filter_complex':
            # Air Particle Layer ON: [0:a] の直後に adelay を挿入
            filter_args[1] = filter_args[1].replace(
                '[0:a]',
                f'[0:a]adelay={RECLOCKER_SILENCE_MS}|{RECLOCKER_SILENCE_MS},',
                1  # 最初の1箇所のみ置換
            )
        else:
            # -af モード: フィルターチェーンの先頭に adelay を追加
            filter_args[1] = f'adelay={RECLOCKER_SILENCE_MS}|{RECLOCKER_SILENCE_MS},' + filter_args[1]
        print(f"🔇 Reclocker stabilisation: adding {RECLOCKER_SILENCE_MS // 1000}s silence at start")
        ffmpeg_cmd.extend(
            ['-vn', '-ar', str(output_sample_rate), '-acodec', 'pcm_s32le']
            + filter_args
            + ['-f', 's32le', '-']  # ★ Switched from a WAV container to raw PCM (no header parsing needed for the gain relay)
        )
        
        # ★★★ aplayコマンドにもサンプリングレートとバッファサイズを指定 ★★★
        aplay_cmd = [
            'aplay', 
            '-D', output_device, 
            '-f', 'S32_LE', '-c', '2', '-t', 'raw',  # ★ Explicitly raw PCM (no header)
            '-r', str(output_sample_rate),  # ★ Always match ffmpeg's output rate (raw PCM has no header; keeps upsampling playing at the right speed)
            '--buffer-size=262144', 
            '--period-size=32768'
        ]

        # ★★★ Improve volume-adjustment responsiveness: small-buffer variant for when the gain relay is active (same reasoning as play_one_track) ★★★
        aplay_cmd_live = [
            'aplay', 
            '-D', output_device, 
            '-f', 'S32_LE', '-c', '2', '-t', 'raw',
            '-r', str(output_sample_rate),  # ★ Always match ffmpeg's output rate (raw PCM has no header; keeps upsampling playing at the right speed)
            '--buffer-size=65536',   # ★ Roughly 1.4s at 48kHz
            '--period-size=8192'
        ]
        
        print(f"\n🎵 Gapless mode: playing {len(batch_tracks)} tracks continuously")
        print("=" * 60)
        for i, track in enumerate(batch_tracks[:5]):  # 最初の5曲だけ表示
            track_name = track.get('title', os.path.basename(track.get('path', '')))
            print(f"  [{current_batch_start + i + 1}] {track_name}")
        if len(batch_tracks) > 5:
            print(f"  ... and {len(batch_tracks) - 5} more")
        print("=" * 60)
        
        # FFmpegとaplayをパイプで接続
        # ★ Don't throw ffmpeg's stderr into DEVNULL; keep it in a log file
        #   (so that when the concat demuxer terminates abnormally because of a format
        #    mismatch or similar, the actual error can be checked afterwards)
        _gapless_ffmpeg_log_path = f'/tmp/qji_gapless_ffmpeg_{os.getpid()}.log'
        try:
            _gapless_ffmpeg_log = open(_gapless_ffmpeg_log_path, 'w', encoding='utf-8', errors='replace')
        except Exception:
            _gapless_ffmpeg_log = subprocess.DEVNULL
            _gapless_ffmpeg_log_path = None

        ffmpeg_proc = subprocess.Popen(
            ffmpeg_cmd,
            stdout=subprocess.PIPE,
            stderr=_gapless_ffmpeg_log
        )

        _gain_relay_stop = threading.Event()
        if GAIN_RELAY_AVAILABLE and is_live_gain_enabled():
            # ★ Insert the software gain relay just before aplay (volume can be adjusted on the fly)
            aplay_proc = subprocess.Popen(
                aplay_cmd_live,
                stdin=subprocess.PIPE,
                stderr=subprocess.DEVNULL
            )
            threading.Thread(
                target=_gain_relay_thread,
                args=(ffmpeg_proc.stdout, aplay_proc.stdin, _gain_relay_stop),
                daemon=True
            ).start()
        else:
            # numpy未導入時は従来通り直結(リアルタイム音量調整キーは効かない)
            aplay_proc = subprocess.Popen(
                aplay_cmd,
                stdin=ffmpeg_proc.stdout,
                stderr=subprocess.DEVNULL
            )
            # ★ 親プロセスのstdout参照を閉じる（パイプ衛生）
            # これをしないとaplayが死んでもffmpegのパイプバッファが詰まりハングする
            ffmpeg_proc.stdout.close()

        current_processes['ffmpeg'] = ffmpeg_proc
        current_processes['aplay'] = aplay_proc
        
        # 曲の進行を追跡する。ギャップレスは1本のffmpegに全曲をつなぐので、曲の切れ目は直接は分からない。
        # そこで、各曲の長さ(タグの値)を足し合わせ、再生開始からの経過時間で「いま何曲目か」を見積もる
        # (数百ミリ秒ほどの誤差あり。以前は先頭の曲のまま動かず、曲名・ジャケット・GUIの表示が最初の曲に固定されていた)。
        _gl_t0 = time.time()
        gapless_current_index = start_index
        _gl_bounds = _gapless_track_bounds(batch_tracks)
        _gl_shown = [0]

        def _gl_halt():
            """Stops ffmpeg / aplay and waits for them to finish (so that the ALSA device is not still in use when the next playback starts)"""
            _gain_relay_stop.set()
            # ffmpeg は即時に止める(ゲイン中継の経路では、読み手が先に居なくなると、ffmpegが書き込みで詰まり、
            # SIGTERMでは終わらないことがある)。aplay は通常どおり終了を依頼する。
            try:
                ffmpeg_proc.kill()
            except Exception:
                pass
            try:
                aplay_proc.terminate()
            except Exception:
                pass
            for _p in (ffmpeg_proc, aplay_proc):
                try:
                    _p.wait(timeout=2)
                except Exception:
                    try:
                        _p.kill()
                    except Exception:
                        pass
            try:
                if _gapless_ffmpeg_log is not subprocess.DEVNULL:
                    _gapless_ffmpeg_log.close()
            except Exception:
                pass

        def _gl_show(_i):
            """Makes track _i of the batch the "current track" (track info / cover art)"""
            global gapless_current_index, current_playing_track, current_image_path
            _g = start_index + _i
            if _g >= len(tracks):
                return
            gapless_current_index = _g
            _tr = tracks[_g]
            current_playing_track = _tr
            _tp = _tr.get('path', '')
            try:
                update_track_info(_tp, mode=current_playback_mode, track_num=_g + 1, total_tracks=len(tracks))
            except Exception:
                pass
            if _tp:
                _img = find_cover_image_safe(_tp)
                if _img and _img != current_image_path:
                    _old = current_processes.get('feh')
                    current_processes['feh'] = show_cover_image(_img)
                    current_image_path = _img
                    if _old and _old.poll() is None:
                        # 新しい画像が出てから古い方を閉じる(曲の切れ目で、ジャケットが一瞬消えないように)
                        def _close_later(_pp=_old):
                            time.sleep(0.5)
                            try:
                                _pp.terminate()
                            except Exception:
                                pass
                        threading.Thread(target=_close_later, daemon=True).start()

        _gl_show(0)

        # プロセスの完了を待つ(ユーザー操作も監視)
        while ffmpeg_proc.poll() is None:
            time.sleep(0.1)

            # 経過時間から、いまの曲を見積もる(曲が変わったときだけ表示を更新)
            if _gl_bounds:
                _pos = time.time() - _gl_t0 - RECLOCKER_SILENCE_MS / 1000.0
                _i = 0
                while _i < len(_gl_bounds) - 1 and _pos >= _gl_bounds[_i]:
                    _i += 1
                if _i != _gl_shown[0]:
                    _gl_shown[0] = _i
                    _gl_show(_i)

            # ユーザー操作チェック
            if stop_playback:
                _gl_halt()
                return gapless_current_index

            # 次へ・前へ・再読込: 全体を止めて、その曲から再開する(再開は呼び出し側のループが行う)
            if next_track_requested:
                next_track_requested = False
                _gl_halt()
                _gapless_restart_index = gapless_current_index + 1
                return _gapless_restart_index

            if prev_track_requested:
                prev_track_requested = False
                _gl_halt()
                _gapless_restart_index = max(0, gapless_current_index - 1)
                return _gapless_restart_index

            # ギャップレス中の[f]・音声コマンドのモード切替: 止めて呼び出し側に任せる
            if mode_change_requested:
                _gl_halt()
                return gapless_current_index

            if replay_requested:
                # [r]・[w]・[e]の再読込・[s]保存後などの「いまの曲を頭から」。フィルター等を作り直して同じ曲から再開する
                replay_requested = False
                _gl_halt()
                _gapless_restart_index = gapless_current_index
                print("🔄 Restarting current track")
                return _gapless_restart_index

        # プロセスの終了待ち
        ffmpeg_proc.wait()
        aplay_proc.wait()

        try:
            if _gapless_ffmpeg_log is not subprocess.DEVNULL:
                _gapless_ffmpeg_log.close()
        except Exception:
            pass

        # ★ [q]やGUIの停止は、別スレッドが先にffmpegを止めることがある。その場合にここまで来ると、
        #   下の「全曲再生完了」と同じ扱いになり、GUIの予約が「次のアルバム」へ進んでしまっていた。
        if stop_playback:
            return gapless_current_index

        # ★ ffmpegが異常終了していた場合、それまで「全曲再生完了」と
        #   同じ扱いになっていた（returncodeを見ていなかったため）。
        #   ここで区別し、クラッシュ時はその旨とログの場所を表示する。
        if ffmpeg_proc.returncode not in (0, None, -15, -9):
            print(f"\n⚠️  Gapless playback ended abnormally part-way through "
                  f"(around track {gapless_current_index + 1}/{len(tracks)}, "
                  f"ffmpeg exit code: {ffmpeg_proc.returncode})")
            if _gapless_ffmpeg_log_path and os.path.exists(_gapless_ffmpeg_log_path):
                try:
                    with open(_gapless_ffmpeg_log_path, 'r', encoding='utf-8', errors='replace') as f:
                        _tail = f.readlines()[-15:]
                    if _tail:
                        print("   --- Latest ffmpeg log ---")
                        for line in _tail:
                            print(f"   {line.rstrip()}")
                        print(f"   (full log: {_gapless_ffmpeg_log_path})")
                except Exception:
                    pass
            return gapless_current_index

        # 全曲再生完了
        return len(tracks)
    
    except Exception as e:
        print(f"⚠️ Gapless playback error: {e}")
        import traceback
        traceback.print_exc()
        try:
            if '_gapless_ffmpeg_log' in locals() and _gapless_ffmpeg_log is not subprocess.DEVNULL:
                _gapless_ffmpeg_log.close()
        except Exception:
            pass
        return start_index
    
    finally:
        # 一時ディレクトリを削除
        try:
            shutil.rmtree(temp_dir)
        except:
            pass

        # ★★★ ピークモニターGUI用ログの後始末 ★★★
        if _declip_log_path:
            try:
                if os.path.exists(_declip_log_path):
                    os.remove(_declip_log_path)
            except Exception:
                pass

        current_processes['ffmpeg'] = None
        current_processes['aplay'] = None


def _term_note_baseline():
    """Remembers the terminal settings while the terminal is in its normal state (line-input mode)."""
    global _TERM_BASELINE
    try:
        _a = termios.tcgetattr(sys.stdin)
        if _a[3] & termios.ICANON:
            _TERM_BASELINE = _a
    except Exception:
        pass


def _kb_reap_previous(timeout=1.5):
    """If the key-input thread of the previous playback is still alive, wait for it to finish.
    If the next playback (e.g. a reserved album) starts right after gapless playback ends, stop_playback
    is reset to False first, two key-input threads overlap because the previous one has not ended,
    and the terminal stays in raw mode (neither q nor Enter works); this prevents that."""
    global _kb_thread_ref, stop_playback
    _th = _kb_thread_ref
    if _th is not None and _th.is_alive() and _th is not threading.current_thread():
        stop_playback = True
        try:
            _th.join(timeout=timeout)
        except Exception:
            pass
        if _th.is_alive():
            print("⚠️ The previous key-input thread did not finish (continuing)")
    _kb_thread_ref = None


def _kb_session_teardown(kb_thread, saved_term):
    """Playback cleanup: waits for the key-input thread to end, restores the terminal to its normal state and discards leftover input.
    Called from both normal and gapless playback (previously this cleanup was missing on the gapless side)."""
    global _kb_thread_ref
    try:
        kb_thread.join(timeout=0.5)
    except Exception:
        pass
    _target = saved_term if (saved_term is not None and (saved_term[3] & termios.ICANON)) else _TERM_BASELINE
    if _target is None:
        _target = saved_term
    if _target is not None:
        try:
            termios.tcsetattr(sys.stdin, termios.TCSANOW, _target)
        except Exception:
            pass
    try:
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except Exception:
        pass
    if _kb_thread_ref is kb_thread and not kb_thread.is_alive():
        _kb_thread_ref = None


def _play_gapless_list(tracks):
    """tracks を先頭からギャップレス再生する(次へ・前へ・再読込は、その曲から再開)。
    戻り値: 'done'=最後まで再生 / 'mode'=再生中にモード切替の要求 / 'stopped'=停止・異常終了"""
    global _gapless_restart_index
    start = 0
    while True:
        _gapless_restart_index = None
        last_index = play_tracks_gapless(tracks, start_index=start)
        if stop_playback:
            break
        if mode_change_requested:
            return 'mode'
        if _gapless_restart_index is None:
            break
        if _gapless_restart_index >= len(tracks):    # 最後の曲で次へ → 全曲再生の扱い
            return 'done'
        start = max(0, _gapless_restart_index)
    return 'done' if last_index >= len(tracks) else 'stopped'


def play_music_with_mode_switching(initial_playlist):
    """Music playback (supports switching to folder mode). A wrapper that sets the "local playback in progress" flag for the GUI helper app."""
    global _gui_play_session
    _gui_play_session = True
    try:
        return _play_music_with_mode_switching_impl(initial_playlist)
    finally:
        _gui_play_session = False


def _play_music_with_mode_switching_impl(initial_playlist):
    """音楽再生(フォルダーモード切替対応)"""
    global stop_playback, next_track_requested, prev_track_requested, mode_change_requested
    global current_playback_mode, current_folder_tracks, current_playlist, replay_requested  # ★★★ replay_requestedを追加 ★★★
    global _gui_play_natural_end, _gapless_restart_index, _kb_thread_ref
    _gui_play_natural_end = False   # GUI補助アプリ: 「リストの最後まで再生して終わった」ときだけ True にする(q・GUIの停止では False のまま)
    
    # ★★★ 曲情報表示スレッドを開始 ★★★
    start_info_display()
    
    # 辞書形式でフォルダモードが指定されている場合
    folder_mode_start = False
    if isinstance(initial_playlist, dict) and initial_playlist.get('mode') == 'folder':
        folder_mode_start = True
        folder_tracks = initial_playlist.get('tracks', [])
        initial_playlist = folder_tracks.copy()
        current_folder_tracks = folder_tracks.copy()
        current_playback_mode = 'folder'
        print(f"📁 Starting in folder mode: {len(initial_playlist)} tracks")
    
    if not initial_playlist:
        print("⚠ Nothing to play")
        stop_playback = True
        cleanup_processes()
        return
    
    # フォルダモードの場合はシャッフルしない
    if not folder_mode_start:
        random.shuffle(initial_playlist)
        print(f"🎧 Starting playback: {len(initial_playlist)} tracks")
    else:
        print(f"🎧 Playing folder tracks in order")
    
    print(f"💡 Press [q] during playback to return to the menu")
    _kb_reap_previous()      # 前の再生のキー入力スレッドが残っていれば、終わるのを待つ
    _term_note_baseline()    # ふつうの状態のターミナル設定を覚える(終了時の復元の保険)
    stop_playback = False
    next_track_requested = False
    prev_track_requested = False
    mode_change_requested = False
    replay_requested = False  # ★★★ 追加: リプレイリクエストを初期化 ★★★
    
    # ★ 修正: スレッドを変数に保存してfinally内でjoinできるようにする
    # またターミナル設定をここで保存する（keyboard_listenerより先）
    _saved_term = None
    try:
        _saved_term = termios.tcgetattr(sys.stdin)
    except Exception:
        pass

    _kb_thread = threading.Thread(target=keyboard_listener, daemon=True)
    _kb_thread.start()
    _kb_thread_ref = _kb_thread
    if VOICE_RECOGNITION_AVAILABLE and VOICE_RECOGNITION_ENABLED:
        threading.Thread(target=voice_listener, daemon=True).start()
    elif VOICE_RECOGNITION_AVAILABLE and not VOICE_RECOGNITION_ENABLED:
        terminal_print("🔇 Voice recognition disabled (--no-voice)")
    
    # ★★★ フォルダモードの場合はギャップレス再生を使用 ★★★
    if folder_mode_start and gapless_mode_enabled:
        print("\n🎵 Starting gapless playback mode")
        try:
            while True:
                result = _play_gapless_list(initial_playlist)
                if result != 'mode':
                    break
                # アルバム再生中の[f]は、そのフォルダーを先頭から(通常再生と同じ)
                mode_change_requested = False
                if current_playback_mode == 'folder' and current_folder_tracks:
                    initial_playlist = current_folder_tracks.copy()
            if result == 'done':
                print(f"\n✅ Gapless playback complete ({len(initial_playlist)} tracks)")
                _gui_play_natural_end = True
            else:
                print("\n⏹ Gapless playback finished")
        except KeyboardInterrupt:
            print("\n⏸️ Playback stopped")
            stop_playback = True
        finally:
            stop_playback = True
            cleanup_processes()
            # ★ 通常再生と同じ後始末(キー入力スレッドの終了待ち・ターミナルの復元・残った入力の破棄)。
            #   以前はこの枝だけ抜けていて、直後に次の再生が始まるとターミナルが raw のまま戻らなくなることがあった。
            _kb_session_teardown(_kb_thread, _saved_term)
            if current_playback_mode == 'folder':
                current_playback_mode = 'tempo'
                current_folder_tracks = []
        return
    
    # ★★★ 通常再生モード（従来の動作） ★★★
    try:
        current_track_index = 0
        folder_return_index = None   # [f]/GUIでフォルダー再生に切り替えたとき、元のプレイリストで聴いていた位置(終わったらここに戻る)
        # ★ 修正: current_playlist をメモリ上のトラック辞書の実体に紐付ける。
        # base_playlist は shallow copy なので辞書オブジェクトは共有される。
        # これにより change_filter_preset 等がトラック辞書を更新すると
        # base_playlist 経由の再生にも即座に反映される。
        current_playlist = initial_playlist
        base_playlist = initial_playlist.copy()
        
        while not stop_playback:
            if current_playback_mode == 'folder':
                playlist = current_folder_tracks
            else:
                playlist = base_playlist

            if not playlist or current_track_index >= len(playlist) or current_track_index < 0:
                # ★★★ 修正: フォルダモードの場合は終了する ★★★
                if current_playback_mode == 'folder' and folder_mode_start:
                    print("📁 All folder tracks played")
                    _gui_play_natural_end = True
                    stop_playback = True
                    break
                elif current_playback_mode == 'folder':
                    # フォルダモードから通常モードに戻る場合
                    current_playback_mode = 'tempo'
                    current_folder_tracks = []
                    playlist = base_playlist
                    current_track_index = folder_return_index if (folder_return_index is not None and 0 <= folder_return_index < len(base_playlist)) else 0
                    folder_return_index = None
                    print("📁 Folder playback finished, returning to the original playlist (resuming from the start of the interrupted track)")
                    if not playlist:
                        stop_playback = True
                        break
                else:
                    # 通常モードで曲が終了
                    print("✅ All tracks in playlist played")
                    _gui_play_natural_end = True
                    stop_playback = True
                    break

            # ★ [f]/GUIで切り替えたフォルダー再生も、ギャップレスがONならギャップレスで再生する
            if current_playback_mode == 'folder' and not folder_mode_start and gapless_mode_enabled:
                result = _play_gapless_list(current_folder_tracks.copy())
                if stop_playback:
                    break
                if result == 'mode':
                    mode_change_requested = False
                    if current_playback_mode != 'folder':
                        folder_return_index = None
                    current_track_index = 0
                    continue
                current_playback_mode = 'tempo'
                current_folder_tracks = []
                current_track_index = folder_return_index if (folder_return_index is not None and 0 <= folder_return_index < len(base_playlist)) else 0
                folder_return_index = None
                print("📁 Folder playback finished, returning to the original playlist (resuming from the start of the interrupted track)")
                continue

            track = playlist[current_track_index]

            success = play_one_track(track, show_controls=True)
            if not success:
                print(f"⚠ Playback failed: {track.get('title', 'Unknown')}")
                # ★★★ 修正: 連続エラーによる高速スキップを防ぐため少し待機 ★★★
                time.sleep(0.5)
                current_track_index += 1
                continue

            if mode_change_requested:
                mode_change_requested = False
                if current_playback_mode == 'folder':
                    if folder_return_index is None and not folder_mode_start:
                        folder_return_index = current_track_index   # 中断した曲の位置を覚えておく
                    current_track_index = 0
                    playlist = current_folder_tracks.copy()
                else:
                    folder_return_index = None
                    current_track_index = 0
                    playlist = base_playlist
                continue

            # ★★★ 追加: replay_requestedの処理 ★★★
            if replay_requested:
                replay_requested = False
                # 同じ曲をもう一度再生（current_track_indexは変えない）
                print("🔄 Restarting current track")
                continue
            # ★★★ ここまで追加 ★★★

            if next_track_requested:
                next_track_requested = False
                current_track_index += 1
            elif prev_track_requested:
                prev_track_requested = False
                current_track_index = max(0, current_track_index - 1)
            else:
                current_track_index += 1

            # ★★★ 修正: フォルダモード終了判定を改善 ★★★
            if current_playback_mode == 'folder' and current_track_index >= len(current_folder_tracks):
                if folder_mode_start:
                    # ジャケット選択から開始したフォルダモードは終了
                    print("📁 All folder tracks played")
                    _gui_play_natural_end = True
                    stop_playback = True
                    break
                else:
                    # [f]キーで切り替えたフォルダモードは元に戻る
                    current_playback_mode = 'tempo'
                    current_folder_tracks = []
                    current_track_index = folder_return_index if (folder_return_index is not None and 0 <= folder_return_index < len(base_playlist)) else 0
                    folder_return_index = None
                    playlist = base_playlist
                    print("📁 Folder playback finished, returning to the original playlist (resuming from the start of the interrupted track)")

    except KeyboardInterrupt:
        print("\n⏸️ Playback stopped")
        stop_playback = True
    finally:
        stop_playback = True
        cleanup_processes()
        # ★ 修正: keyboard_listenerスレッドの終了を待ち（最大0.5秒）、
        # その後ターミナルを確実に復元する。
        # これにより rawモードのままreadline()が呼ばれるフリーズを防ぐ。
        # (ギャップレス再生側と共通の後始末)
        _kb_session_teardown(_kb_thread, _saved_term)
        # フォルダモードをリセット
        if current_playback_mode == 'folder':
            current_playback_mode = 'tempo'
            current_folder_tracks = []


# ===== メイン処理 =====

# ★★★ 起動時スプラッシュスクリーン ★★★

def _detect_jp_font():
    """日本語対応フォントを自動検出して返す（フォールバック: DejaVu-Sans）"""
    candidates = [
        'Noto-Sans-CJK-JP-Bold', 'Noto-Sans-CJK-JP',
        'NotoSansCJK-Bold', 'NotoSansCJK',
        'VL-Gothic', 'TakaoPGothic', 'IPAGothic',
        'DejaVu-Sans-Bold', 'DejaVu-Sans',
    ]
    try:
        result = subprocess.run(['convert', '-list', 'font'],
                                capture_output=True, text=True, timeout=3)
        available = result.stdout
        for f in candidates:
            if f in available:
                return f
    except Exception:
        pass
    return 'DejaVu-Sans'


def create_splash_image():
    """ImageMagick convert でスプラッシュ画像を生成して一時パスを返す。
    失敗した場合は None を返す。"""
    tmp_path = tempfile.mktemp(suffix='.png')
    jp_font  = _detect_jp_font()
    # 「Sonia」はラテン文字なので DejaVu-Sans-Bold を優先
    en_font  = 'DejaVu-Sans-Bold' if 'DejaVu-Sans-Bold' != jp_font else jp_font
    try:
        cmd = [
            'convert',
            '-size', '2160x960',
            'xc:#050518',                       # 深夜ブルー背景
            # --- "Sonia"（ラテン大文字・シアン）---
            '-font', en_font,
            '-pointsize', '270',
            '-fill', '#00cfff',
            '-gravity', 'Center',
            '-annotate', '+0-240', 'Sonia',
            # --- 「奏在」（日本語フォント・白）---
            '-font', jp_font,
            '-pointsize', '156',
            '-fill', '#ffffff',
            '-annotate', '+0+54', '\u300c\u594f\u5728\u300d',
            # --- サブタイトル（日本語フォント・グレー）---
            '-font', jp_font,
            '-pointsize', '51',
            '-fill', '#7799bb',
            '-annotate', '+0+300',
            '\u9ad8\u97f3\u8cea\u97f3\u697d\u518d\u751f\u30b7\u30b9\u30c6\u30e0'
            '  |  Musikverein Concert Hall Acoustics',
            tmp_path
        ]
        result = subprocess.run(cmd, capture_output=True, timeout=15)
        if result.returncode == 0 and os.path.exists(tmp_path):
            return tmp_path
    except Exception:
        pass
    return None


def _find_splash_logo():
    """Qjilogo.png のパスを探して返す。見つからなければ None。
    優先順: スクリプトと同じディレクトリ → ~/Qjilogo.png"""
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'Qjilogo.png'),
        os.path.expanduser('~/Qjilogo.png'),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def _get_bluealsa_device() -> str:
    """
    bluealsa-aplay --list-pcms から A2DP 再生デバイスのフル PCM 文字列を返す。
    複数接続されている場合は最初のものを返す。見つからない場合は空文字列。
    例: 'bluealsa:DEV=B0:67:2F:1C:E6:2B,PROFILE=a2dp,SRV=org.bluealsa'
    """
    try:
        result = subprocess.run(
            ['bluealsa-aplay', '--list-pcms'],
            capture_output=True, text=True, timeout=5,
        )
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith('bluealsa:') and 'PROFILE=a2dp' in line.upper():
                return line
    except Exception:
        pass
    return ''


def _is_bluealsa_device(dev: str) -> bool:
    """output_device が BlueALSA デバイスかどうかを判定する。"""
    return dev.startswith('bluealsa')


def select_output_device_interactive():
    """/proc/asound/cards を読んでサウンドカード一覧を表示し、
    カード番号そのままで出力デバイスを手動選択する。"""
    global output_device

    devices = {}  # {card_num_str: {'hw': ..., 'name': ...}}
    try:
        with open('/proc/asound/cards', 'r') as f:
            for line in f:
                m = re.match(r'^\s*(\d+)\s+\[([^\]]+)\]:\s+\S+\s+-\s+(.+)', line)
                if m:
                    card_num  = m.group(1)
                    card_name = m.group(3).strip()
                    hw_str    = f"hw:{card_num},0"
                    devices[card_num] = {'hw': hw_str, 'name': card_name}
    except Exception as e:
        print(f"⚠️ Failed to read /proc/asound/cards: {e}")

    # BlueALSA を追加 — 実際に接続中のデバイスのフル PCM 文字列を取得
    _ba_dev  = _get_bluealsa_device()
    _ba_name = 'Bluetooth (BlueALSA)'
    if _ba_dev:
        # 接続中デバイスが取得できた場合はデバイス名も表示
        try:
            _ba_info = subprocess.run(
                ['bluealsa-aplay', '--list-pcms'],
                capture_output=True, text=True, timeout=5,
            )
            _lines = _ba_info.stdout.splitlines()
            for i, ln in enumerate(_lines):
                if ln.strip() == _ba_dev and i + 1 < len(_lines):
                    _ba_name = f'Bluetooth: {_lines[i+1].strip().split(",")[0]}'
                    break
        except Exception:
            pass
        devices['b'] = {'hw': _ba_dev, 'name': _ba_name}
    elif shutil.which('bluealsa-aplay') or os.path.exists('/var/run/bluealsa'):
        # bluealsa-aplay はあるが接続中デバイスなし
        devices['b'] = {'hw': 'bluealsa', 'name': 'Bluetooth (BlueALSA — no device connected)'}

    if not devices:
        print("\n" + "=" * 60)
        print("⚠️ No sound card found.")
        print(f"\n  Enter only → use the default (hw:2,0)")
        print("=" * 60)
        try:
            raw = input("Enter number (Enter for default): ").strip()
        except (EOFError, KeyboardInterrupt):
            raw = ''
        if raw == '':
            output_device = 'hw:2,0'
            print(f"✅ Auto-selected the default DSP output card, hw:2,0")
        else:
            print(f"⚠️ No valid number entered — auto-selected the default DSP output card, hw:2,0")
            output_device = 'hw:2,0'
        return output_device

    print("\n" + "=" * 60)
    print("🔊 Select an output sound card")
    print("=" * 60)
    for key in sorted(devices.keys()):
        d = devices[key]
        marker = "  ◀ current" if d['hw'] == output_device else ""
        print(f"  {key}. {d['hw']:14s}  {d['name']}{marker}")
    print(f"\n  Enter only → keep current setting ({output_device})")
    print("=" * 60)

    for _ in range(3):
        try:
            raw = input("Enter number: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if raw == '':
            if output_device == 'hw:2,0':
                print(f"✅ Auto-selected the default DSP output card, hw:2,0")
            else:
                print(f"✅ Keeping device: {output_device}")
            return output_device
        if raw in devices:
            chosen = devices[raw]
            output_device = chosen['hw']
            print(f"✅ Output device: {output_device}  ({chosen['name']})")
            _cnum = card_num_from_alsa_device(output_device)
            if _cnum is not None:
                optimize_usb_audio_output(_cnum)
            return output_device
        print("⚠️ Please enter a valid number")

    if output_device == 'hw:2,0':
        print(f"✅ Auto-selected the default DSP output card, hw:2,0")
    else:
        print(f"✅ Keeping device: {output_device}")
    _cnum = card_num_from_alsa_device(output_device)
    if _cnum is not None:
        optimize_usb_audio_output(_cnum)
    return output_device


def select_voice_recognition_interactive():
    """Let the user enable/disable voice recognition at startup.
    Does nothing if VOICE_RECOGNITION_AVAILABLE is False.
    Returns True (enabled) / False (disabled).
    """
    global VOICE_RECOGNITION_ENABLED

    if not VOICE_RECOGNITION_AVAILABLE:
        return True  # Voskが入っていなければそもそも関係なし

    print("\n" + "=" * 60)
    print("🎤 Voice recognition (microphone) setup")
    print("=" * 60)
    current_label = "Enabled 🎤" if VOICE_RECOGNITION_ENABLED else "Disabled 🔇"
    print(f"  1. Enable  🎤  (voice commands available)")
    print(f"  2. Disable  🔇  (noisy environment / no microphone)")
    print(f"\n  Enter only → keep current setting ({current_label})")
    print("=" * 60)

    for _ in range(3):
        try:
            raw = input("Enter number: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if raw == '':
            print(f"✅ Keeping voice recognition setting: {current_label}")
            return VOICE_RECOGNITION_ENABLED
        if raw == '1':
            VOICE_RECOGNITION_ENABLED = True
            print("✅ Voice recognition: Enabled 🎤")
            return True
        if raw == '2':
            VOICE_RECOGNITION_ENABLED = False
            print("🔇 Voice recognition: Disabled")
            return False
        print("⚠️ Please enter 1 or 2")

    print(f"✅ Keeping voice recognition setting: {current_label}")
    return VOICE_RECOGNITION_ENABLED


def show_splash_screen():
    """Startup splash:
        - Display Sonia 奏在 ASCII art in the terminal
        - Show Souzailogo.png fullscreen via feh
        - Auto-clear after ~4 s and return to the main screen
    """
    os.system('clear')

    # ---- Terminal ASCII art ----
    art = [
        "",
        "  \033[1;36m ██████╗ \033[0m\033[1;34m ██████╗ \033[0m\033[1;36m███╗   ██╗\033[0m"
        "\033[1;34m██╗\033[0m\033[1;36m █████╗ \033[0m",
        "  \033[1;36m██╔════╝ \033[0m\033[1;34m██╔═══██╗\033[0m\033[1;36m████╗  ██║\033[0m"
        "\033[1;34m██║\033[0m\033[1;36m██╔══██╗\033[0m",
        "  \033[1;97m███████╗ \033[0m\033[1;97m██║   ██║\033[0m\033[1;97m██╔██╗ ██║\033[0m"
        "\033[1;97m██║\033[0m\033[1;97m███████║\033[0m",
        "  \033[1;36m╚════██║ \033[0m\033[1;34m██║   ██║\033[0m\033[1;36m██║╚██╗██║\033[0m"
        "\033[1;34m██║\033[0m\033[1;36m██╔══██║\033[0m",
        "  \033[1;97m███████║ \033[0m\033[1;97m╚██████╔╝\033[0m\033[1;97m██║ ╚████║\033[0m"
        "\033[1;97m██║\033[0m\033[1;97m██║  ██║\033[0m",
        "  \033[1;36m╚══════╝ \033[0m\033[1;34m ╚═════╝ \033[0m\033[1;36m╚═╝  ╚═══╝\033[0m"
        "\033[1;34m╚═╝\033[0m\033[1;36m╚═╝  ╚═╝\033[0m",
        "",
        "  \033[1;33m           ♪   奏   在   ♪\033[0m",
        "",
        "  \033[0;37m  高音質音楽再生システム  |"
        "  Musikverein Concert Hall Acoustics\033[0m",
        "",
    ]
    for line in art:
        print(line)
    sys.stdout.flush()

    # ---- Display logo image fullscreen via feh ----
    feh_proc = None
    logo_path = _find_splash_logo()
    if logo_path and shutil.which('feh'):
        try:
            feh_proc = subprocess.Popen(
                [
                    'feh',
                    '--fullscreen',       # デスクトップ全体
                    '--auto-zoom',        # アスペクト比を保ってズーム
                    '--hide-pointer',     # マウスカーソルを隠す
                    '--borderless',       # 枠なし
                    '--no-menus',
                    '--title', 'Sonia \u300c\u594f\u5728\u300d',
                    logo_path,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            feh_proc = None

    # ---- Wait 4 seconds ----
    time.sleep(4)

    # ---- Cleanup ----
    if feh_proc is not None and feh_proc.poll() is None:
        feh_proc.terminate()

    os.system('clear')

# ★★★ スプラッシュスクリーンここまで ★★★


def dsp_venue_menu():
    """★ Home-screen menu to switch the DSP venue (V1-V8).
    Uses the same switch_dsp_venue() as the in-playback [1]-[8] keys,
    so the DAC is not re-selected - only the venue changes.
    Streaming sources (radio, Qobuz, etc.) simply play through whichever venue is chosen here."""
    global current_dsp_venue
    if not dsp_mode_active:
        print("⚠️ DSP mode is not active (Qji was not started in DSP mode)")
        return
    while True:
        print("\n🎛️ Switch DSP venue")
        print("=" * 60)
        for _k in ('1', '2', '3', '4', '5', '6', '7', '8'):
            _mark = "  ◀ current" if current_dsp_venue == _k else ""
            print(f"  {_k}. {DSP_VENUE_LABELS.get(_k, 'V' + _k)}{_mark}")
        print("  0. Back")
        print("=" * 60)
        _sel = input("\nSelect venue (1-8, 0=back): ").strip()
        if _sel in ('', '0', 'q'):
            return
        if _sel not in ('1', '2', '3', '4', '5', '6', '7', '8'):
            print("⚠️ Invalid choice")
            continue
        if _sel == current_dsp_venue:
            print(f"ℹ️ Already on {DSP_VENUE_LABELS.get(_sel)}")
            continue
        if switch_dsp_venue(_sel):
            print(f"✅ Current venue: {DSP_VENUE_LABELS.get(_sel)}")
        else:
            print("❌ Switch failed (check /tmp/camilladsp.log)")
        return


def interactive_mode():
    """Interactive mode (with cover-art album browser)"""
    global output_device, current_playback_mode, current_audio_preset, current_gain_preset, loudness_normalization, tinnitus_reduction_mode, gapless_mode_enabled, upsampling_target_rate, musikverein_room_effects, air_particle_layer, CURRENT_VOLUME, musikverein_echo_mode, current_filter_preset
    global _gui_receiver_kind, _gui_receiver_auto, _gui_receiver_stop   # ★ AirPlay/DLNA をGUIから開始・停止するため

    if not os.path.exists(DATABASE_FILE):
        # ★ 音楽ライブラリー(データベース)が未作成でも、ラジオ・Qobuz・SoundCloud・YouTube Music・AirPlay・DLNA は使える
        print("\nℹ️ The music library (database) has not been created yet.")
        print("   Playing local music needs \"Build Music Library\" from the main Qji installation.")
        print("   Radio, Qobuz, SoundCloud, YouTube Music, AirPlay and DLNA can still be used as they are.")
        if os.environ.get('QJI_NO_LIBRARY_OK') == '1':      # QjiDSP コントロールから起動したとき(確認済み)
            _nolib_ans = 'y'
        else:
            try:
                _nolib_ans = input("\n   Continue using Qji anyway? [Y/n]: ").strip().lower()
            except EOFError:
                _nolib_ans = 'n'
        if _nolib_ans in ('n', 'no', 'いいえ'):
            return
        db = []
    else:
        db = safe_load_database()
        if db is None:
            return

    print(f"\n==== Qji Music Player QjiDSP v{QJIDSP_VERSION} (output: {output_device}) ====")

    # ★★★ Now Playingミラーサーバーを自動起動 ★★★
    start_now_playing_server()

    # ★★★ ターミナルを初期化 ★★★
    try:
        import termios
        import tty
        old_settings = termios.tcgetattr(sys.stdin)
        # 念のため標準設定に戻す
        termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
    except:
        pass

    while True:
        # ★★★ ループの最初でもバッファクリア ★★★
        try:
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
        except:
            pass
        
        print("\n🎵 Qji Music Player")
        print("=" * 60)
        print("Select a playback mode:")
        print("  0. Random shuffle (all tracks)")
        print("  1. Tempo-based playback")
        print("  2. Composer-based playback")
        print("  3. Performer-based playback")
        print("  4. Conductor-based playback")
        print("  5. Genre-based playback")
        print("  6. Mood-based playback")
        print("  7. 🔍 Keyword search")
        print("  8. 🔷 Multi-filter search")
        print("  9. 📊 Mood statistics")
        print("  J. 🖼️  Browse by cover art")
        print("  N. 🆕  Recently added (cover-art browser)")  # ★★★ 追加: 最新アルバム ★★★
        print("  R. 📻 Radio stations")  # ★★★ 追加: ラジオ ★★★
        print("  P. 💾 Preset management")  # ★★★ 追加 ★★★
        print(f"  K. ⭐ Favorites ({len(load_favorites())} tracks)")  # ★★★ Favorites feature ★★★
        print("  A. 🎚️ Audio preset")
        print("  G. 🎛️ Gain preset")
        print("  L. 🔊 Loudness normalisation")  # ★★★ 追加 ★★★
        print("  T. 👂 Tinnitus-reduction mode (high-freq rolloff)")  # ★★★ 追加 ★★★
        print(f"  W. 🌿 Air Particle Layer: {'ON 🌿' if air_particle_layer else 'OFF'}")  # ★★★ 追加 ★★★
        print(f"  V. 🎻 Musikverein room effects: {'ON' if musikverein_room_effects else 'OFF'} (below golden reflections)")  # ★★★ 追加 ★★★
        _fp_label = FILTER_PRESET_LABELS.get(current_filter_preset, current_filter_preset)
        print(f"  F. 🎼 Filter preset (genre-based): {_fp_label}")  # ★★★ 追加 ★★★
        echo_mode_label = 'Classical 🎻' if musikverein_echo_mode == 'classical' else 'Jazz/Vocal 🎷'
        print(f"  E. 🎷 Echo mode: {echo_mode_label}")
        print(f"  Z. 🔗 Gapless playback: {'ON' if gapless_mode_enabled else 'OFF'}")  # ★★★ 追加 ★★★
        upsampling_status = 'OFF' if upsampling_target_rate == 0 else f'{upsampling_target_rate//1000}kHz'
        print(f"  U. 🎼 Upsampling: {upsampling_status}")  # ★★★ 追加 ★★★
        print(f"  M. 📱 Now Playing mirror: {'ON ' + get_local_ip() + ':' + str(NOW_PLAYING_PORT) if now_playing_server_running else 'OFF'}")  # ★★★ 追加 ★★★
        print("  QB. 🎵 Qobuz streaming")
        print("  S. 🟠 SoundCloud streaming")  # ← この1行を追加 
        print("  Y. 🔴 YouTube Music streaming")  # ★★★ 追加 ★★★
        print("  AP. 📡 AirPlay receiver (from iPhone / Mac)")  # ★★★ AirPlay ★★★
        print("  DL. 📻 UPnP/DLNA receiver (BubbleUPnP etc.)")  # ★★★ UPnP/DLNA ★★★
        if dsp_mode_active:
            print(f"  D. 🎛️ Switch DSP venue (V1-V8): now {DSP_VENUE_LABELS.get(current_dsp_venue, '-')}")
        print("  Q. Quit")
        print("=" * 60)
        print("💡 Press [q] during playback to return to this menu")

        try:
            choice = _gui_menu_input("\nChoice (0-9, J, N, M, R, P, K, A, G, L, T, W, V, F, E, Z, U, QB, S, Y, AP, DL, D, X, Q): ").strip().lower()

            if choice == '0':
                print("\n🎵 Random shuffle mode — all tracks")
                db = safe_load_database()
                if db:
                    all_tracks = db.copy()
                    random.shuffle(all_tracks)
                    playlist = all_tracks[:500] if len(all_tracks) > 500 else all_tracks
                    print(f"✅ Playing {len(playlist)} tracks selected at random from {len(db)} in the database")
                    play_music_with_mode_switching(playlist)
                else:
                    print("⚠️ Could not load database")
                continue

            elif choice == _GUI_SRC_SENTINEL:   # ★ GUI補助アプリから条件を指定した音源(テンポ/作曲家/演奏者/指揮者/ジャンル/ムード)
                _gui_play_conditional_source()
                continue

            elif choice == 'a':
                print("\n🎚️ Audio preset:")
                print("  0. None (default)")
                print("  1. Vocal forward")
                print("  2. Soloist forward")
                print("  3. Wide hall (subtle)")
                print("  4. Natural chamber")
                print("  5. Stage presence")
                print("  6. Strings clarity")
                
                preset_choice = input("\nSelect (0-6): ").strip()
                preset_map = {
                    '0': 'none',
                    '1': 'vocal',
                    '2': 'soloist',
                    '3': 'hall',
                    '4': 'chamber',
                    '5': 'stage',
                    '6': 'strings'
                }
                
                if preset_choice in preset_map:
                    current_audio_preset = preset_map[preset_choice]
                    if current_audio_preset == 'none':
                        print("✅ Preset: None (standard EQ)")
                    else:
                        print(f"✅ Preset: {current_audio_preset}")
                else:
                    print("⚠️ Invalid selection")
                
                continue
            
            # ★★★ ゲインプリセット設定メニューを追加 ★★★
            elif choice == 'g':
                print("\n🎛️ Gain preset (input-stage level adjust):")
                print("  1. Classical (0 dB — ideal for delicate strings etc.)")
                print("  2. General (-1.5 dB — balanced, suits most genres)")
                print("  3. Jazz / Pop (-3.5 dB — prevents distortion on loud material)")
                print("  4. Loud material (-5 dB — high-level recordings, live, etc.)")
                print(f"\nCurrent setting: {current_gain_preset}")
                
                gain_choice = input("\nSelect (1-4): ").strip()
                
                if gain_choice == '1':
                    current_gain_preset = 'classical'
                    print("✅ Gain preset: Classical (0 dB)")
                elif gain_choice == '2':
                    current_gain_preset = 'general'
                    print("✅ Gain preset: General (-1.5 dB)")
                elif gain_choice == '3':
                    current_gain_preset = 'jazz_pop'
                    print("✅ Gain preset: Jazz / Pop (-3.5 dB)")
                elif gain_choice == '4':
                    current_gain_preset = 'loud'
                    print("✅ Gain preset: Loud material (-5 dB)")
                else:
                    print("⚠️ Invalid selection")
                
                continue
            
            # ★★★ 音量一定化オプション ★★★
            elif choice == 'l':
                print("\n🔊 Loudness normalisation")
                print("=" * 60)
                print("Reduces volume differences between tracks for a comfortable listening experience.")
                print("")
                print("⚠️  Note:")
                print("  - Slight reduction in dynamic punch is possible")
                print("  - Dynamic range is compressed")
                print("  - May not suit delicate material such as classical")
                print("")
                print(f"Current state: {'ON' if loudness_normalization else 'OFF'}")
                print("")
                print("  1. Turn ON (normalise volume)")
                print("  2. Turn OFF (keep original volume)")
                
                loud_choice = input("\nSelect (1-2): ").strip()
                
                if loud_choice == '1':
                    loudness_normalization = True
                    print("✅ Loudness normalisation: ON")
                    print("💡 Applied from the next track")
                elif loud_choice == '2':
                    loudness_normalization = False
                    print("✅ Loudness normalisation: OFF")
                    print("💡 Original volume restored from next track")
                else:
                    print("⚠️ Invalid selection")
                
                continue
            
            # ★★★ 耳鳴り低減モード ★★★
            elif choice == 't':
                print("\n👂 Tinnitus-reduction mode (high-frequency rolloff)")
                print("=" * 60)
                print("Gently rolls off frequencies above 10 kHz to reduce ear fatigue.")
                print("Designed for listeners sensitive to high frequencies or experiencing tinnitus.")
                print("")
                print("🎵 Changes:")
                print("  - 10 kHz, 12 kHz boost → cut")
                print("  - High-shelf filter added above 10 kHz (−1.5 dB)")
                print("  - Preserves tonal character while reducing harshness")
                print("")
                print(f"Current state: {'ON (HF rolloff active)' if tinnitus_reduction_mode else 'OFF (normal)'}")
                print("")
                print("  1. Turn ON (roll off high frequencies)")
                print("  2. Turn OFF (normal HF response)")
                
                tinnitus_choice = input("\nSelect (1-2): ").strip()
                
                if tinnitus_choice == '1':
                    tinnitus_reduction_mode = True
                    print("✅ Tinnitus-reduction mode: ON")
                    print("💡 Applied from the next track")
                    print("👂 High-frequency harshness reduced")
                elif tinnitus_choice == '2':
                    tinnitus_reduction_mode = False
                    print("✅ Tinnitus-reduction mode: OFF")
                    print("💡 Normal HF response restored")
                else:
                    print("⚠️ Invalid selection")
                
                continue
            
            # ★★★ 音響プリセット（ジャンル別フィルター）切り替え ★★★
            elif choice == 'f':
                print("\n🎼 Filter preset (genre-based)")
                print("=" * 60)
                print("Select a filter chain to match the genre of your music.")
                print("Applied from the next track.\n")
                _fp_keys = list(FILTER_PRESET_LABELS.keys())
                for i, k in enumerate(_fp_keys, 1):
                    mark = '▶' if k == current_filter_preset else ' '
                    print(f"  {i}. {mark} {FILTER_PRESET_LABELS[k]}")
                print("")
                fp_choice = input("Select number (Enter to cancel): ").strip()
                if fp_choice.isdigit() and 1 <= int(fp_choice) <= len(_fp_keys):
                    _old_fp = current_filter_preset
                    current_filter_preset = _fp_keys[int(fp_choice) - 1]
                    print(f"✅ Filter preset → {FILTER_PRESET_LABELS[current_filter_preset]}")
                    # ★ Bypass（無処理リファレンス再生）は他プリセットのような
                    #   EQ/コンプでの音量抑制が一切無いため、+12dB等の一般的な
                    #   出力音量のままだとハイレゾ／大音量ソースで音割れしやすい。
                    #   Bypass に切り替えた瞬間だけ出力音量を 0dB にリセットする
                    #   （[+]/[-]キーでの再調整は従来通り可能）。
                    if current_filter_preset == 'bypass' and _old_fp != 'bypass':
                        CURRENT_VOLUME = 0
                        print(f"🔊 Reset output volume to {CURRENT_VOLUME:+d}dB for Bypass")
                    print("💡 Applied from the next track")
                elif fp_choice == '':
                    print("⚪ Cancelled")
                else:
                    print("⚠️ Invalid selection")
                continue

            # ★★★ 楽友協会ルームエフェクト ON/OFF ★★★
            elif choice == 'v':
                print("\n🎻 Musikverein room-effect settings")
                print("=" * 60)
                print("Golden reflections (early reflections ①②) are kept;")
                print("everything below them is toggled on/off together.")
                print("")
                print("[Disabled when OFF]")
                print("  - Room volume (acompressor)")
                print("  - Low-end: floor and box resonance (aecho 29 ms)")
                print("  - Bass damping (45 Hz / 80 Hz)")
                print("  - Tinnitus-reduction high-shelf")
                print("  - High-end sheen (treble)")
                print("  - Stage brightness (EQ 2800 Hz)")
                print("  - Conductor presence (EQ 1800 Hz)")
                print("")
                print(f"Current state: {'ON' if musikverein_room_effects else 'OFF'}")
                print("")
                print("  1. Turn ON (all room effects active)")
                print("  2. Turn OFF (golden reflections only)")
                
                v_choice = input("\nSelect (1-2): ").strip()
                
                if v_choice == '1':
                    musikverein_room_effects = True
                    CURRENT_VOLUME = 12
                    print("✅ Musikverein room effects: ON")
                    print(f"🔊 Output volume set to {CURRENT_VOLUME} dB")
                    print("💡 Applied from the next track")
                elif v_choice == '2':
                    musikverein_room_effects = False
                    CURRENT_VOLUME = 6
                    print("✅ Musikverein room effects: OFF (early reflections only)")
                    print(f"🔊 Output volume auto-adjusted to {CURRENT_VOLUME} dB")
                    print("💡 Applied from the next track")
                else:
                    print("⚠️ Invalid selection")
                
                continue
            
            elif choice == 'e':  # ★★★ エコーモード切替 ★★★
                print("\n🎷 Echo mode (Musikverein echo level):")
                print("=" * 60)
                print("  Classical: full echo (best for strings / orchestra)")
                print("  Jazz/Vocal: ~40 % echo reduction (best for vocals / jazz)")
                print("")
                print(f"Current setting: {'Classical 🎻' if musikverein_echo_mode == 'classical' else 'Jazz/Vocal 🎷'}")
                print("")
                print("  1. Classical 🎻 (default)")
                print("  2. Jazz/Vocal 🎷")

                echo_choice = input("\nSelect (1-2): ").strip()
                if echo_choice == '1':
                    musikverein_echo_mode = 'classical'
                    print("✅ Echo mode: Classical 🎻")
                elif echo_choice == '2':
                    musikverein_echo_mode = 'jazz_vocal'
                    print("✅ Echo mode: Jazz/Vocal 🎷")
                else:
                    print("⚠️ Invalid selection")
                continue

            elif choice == 'w':
                # ★★★ 音場調整（Air Particle Layer）メニュー ★★★
                print("\n🌿 Air Particle Layer settings")
                print("=" * 60)
                print("Mixes an ultra-faint trace of pink noise (air-particle layer) to")
                print("widen the soundstage and ease high-frequency tinnitus.")
                print("※ Only active when V (Musikverein effects) is ON.")
                print("")
                print(f"Current state: {'ON 🌿' if air_particle_layer else 'OFF'}")
                print(f"Musikverein effects (V): {'ON' if musikverein_room_effects else 'OFF (must be ON)'}")
                print("")
                print("  1. Turn ON")
                print("  2. Turn OFF")

                apl_choice = input("\nSelect (1-2): ").strip()

                if apl_choice == '1':
                    air_particle_layer = True
                    print("✅ Air Particle Layer: ON 🌿")
                    print("💡 Applied from the next track")
                elif apl_choice == '2':
                    air_particle_layer = False
                    print("✅ Air Particle Layer: OFF")
                    print("💡 Applied from the next track")
                else:
                    print("⚠️ Invalid selection")

                continue

            elif choice == 'z':
                print("=" * 60)
                print("In folder mode and cover-art mode,")
                print("plays tracks continuously with no silence between them.")
                print("")
                print(f"Current state: {'ON' if gapless_mode_enabled else 'OFF'}")
                print("")
                print("  1. Turn ON (gapless)")
                print("  2. Turn OFF (normal)")
                
                gapless_choice = input("\nSelect (1-2): ").strip()
                
                if gapless_choice == '1':
                    gapless_mode_enabled = True
                    print("✅ Gapless mode: ON")
                    print("💡 Applied in folder mode / cover-art mode")
                    print("🎵 Continuous playback with no silence between tracks")
                elif gapless_choice == '2':
                    gapless_mode_enabled = False
                    print("✅ Gapless mode: OFF")
                    print("💡 Returning to normal playback")
                else:
                    print("⚠️ Invalid selection")
                
                continue
            
            elif choice == 'u':
                print("\n🎼 Upsampling settings")
                print("=" * 60)
                print("Upsamples all audio to a higher sample rate before playback.")
                print("")
                print("✨ Benefits:")
                print("  - May reduce roughness in the upper midrange")
                print("  - May allow the DAC to operate in a more optimal range")
                print("  - Effective for 44.1 kHz, 48 kHz, 96 kHz and similar sources")
                print("")
                print("⚠️  Note:")
                print("  - Does not add information beyond what is in the source")
                print("  - Higher rates increase CPU load")
                print("")
                current_status = 'OFF (original rate)' if upsampling_target_rate == 0 else f'converting to {upsampling_target_rate//1000} kHz'
                print(f"Current state: {current_status}")
                print("")
                print("  1. Upsample to 192 kHz")
                print("  2. Upsample to 384 kHz (smoother)")
                print("  3. OFF (keep original sample rate)")
                
                upsample_choice = input("\nSelect (1-3): ").strip()
                
                if upsample_choice == '1':
                    upsampling_target_rate = 192000
                    print("✅ Upsampling: 192 kHz")
                    print("💡 192 kHz from next track")
                    print("🎵 Upper-midrange smoothing expected")
                elif upsample_choice == '2':
                    upsampling_target_rate = 384000
                    print("✅ Upsampling: 384 kHz")
                    print("💡 384 kHz from next track")
                    print("🎵 Further smoothing expected")
                    print("⚠️  High CPU load")
                elif upsample_choice == '3':
                    upsampling_target_rate = 0
                    print("✅ Upsampling: OFF")
                    print("💡 Playing at original sample rate")
                else:
                    print("⚠️ Invalid selection")
                
                continue

            elif choice == '1':
                current_playback_mode = 'tempo'
                tempo = get_tempo_input(timeout_seconds=20)
                if tempo:
                    print(f"\n🔍 Searching for tracks at {tempo} ±10 BPM...")
                    playlist = get_tracks_by_tempo(tempo, tolerance=10, limit=200)
                    if playlist:
                        print(f"✅ Found {len(playlist)} track(s)")
                        play_music_with_mode_switching(playlist)
                    else:
                        print(f"⚠ No tracks found at {tempo} ±10 BPM")

            elif choice == '2':
                current_playback_mode = 'composer'
                options = get_available_options(mode='composer')
                if options:
                    composer = interactive_search_with_curses(options, mode='composer')
                else:
                    print("⚠️ No composer data in database")
                    composer = None
    
                if composer:
                    print(f"\n🔍 Searching for tracks by composer '{composer}'...")
                    playlist = get_tracks_by_composer(composer, limit=200)
                    if playlist:
                        print(f"✅ Found {len(playlist)} track(s)")
                        play_music_with_mode_switching(playlist)
                    else:
                        print(f"⚠️ No tracks found for composer '{composer}'")

            elif choice == '3':
                current_playback_mode = 'performer'
                options = get_available_options(mode='performer')
                if options:
                    performer = interactive_search_with_curses(options, mode='performer')
                else:
                    print("⚠️ No performer data in database")
                    performer = None
    
                if performer:
                    print(f"\n🔍 Searching for tracks by performer '{performer}'...")
                    playlist = get_tracks_by_performer(performer, limit=200)
                    if playlist:
                        print(f"✅ Found {len(playlist)} track(s)")
                        play_music_with_mode_switching(playlist)
                    else:
                        print(f"⚠️ No tracks found for performer '{performer}'")

            elif choice == '4':
                current_playback_mode = 'conductor'
                options = get_available_options(mode='conductor')
                if options:
                    conductor = interactive_search_with_curses(options, mode='conductor')
                else:
                    print("⚠️ No conductor data in database")
                    conductor = None
    
                if conductor:
                    print(f"\n🔍 Searching for tracks by conductor '{conductor}'...")
                    playlist = get_tracks_by_conductor(conductor, limit=200)
                    if playlist:
                        print(f"✅ Found {len(playlist)} track(s)")
                        play_music_with_mode_switching(playlist)
                    else:
                        print(f"⚠️ No tracks found for conductor '{conductor}'")

            elif choice == '5':
                current_playback_mode = 'genre'
                options = get_available_options(mode='genre')
                if options:
                    genre = interactive_search_with_curses(options, mode='genre')
                else:
                    print("⚠️ No genre data in database")
                    genre = None
    
                if genre:
                    print(f"\n🔍 Searching for tracks in genre '{genre}'...")
                    playlist = get_tracks_by_genre(genre, limit=200)
                    if playlist:
                        print(f"✅ Found {len(playlist)} track(s)")
                        play_music_with_mode_switching(playlist)
                    else:
                        print(f"⚠️ No tracks found for genre '{genre}'")

            elif choice == '6':
                current_playback_mode = 'mood'
                
                print("\n🎭 Mood selection:")
                print("  1. Select by individual mood")
                print("  2. Select by mood group")
                
                mood_choice = input("Select (1/2): ").strip()
                
                if mood_choice == '2':
                    print("\n🔍 Mood groups:")
                    print("  1. Positive (bright, energetic)")
                    print("  2. Negative (melancholy, intense)")
                    print("  3. Neutral (calm, ambient, moderate)")
                    
                    group_choice = input("Select (1-3): ").strip()
                    group_map = {'1': 'positive', '2': 'negative', '3': 'neutral'}
                    group_name = group_map.get(group_choice)
                    
                    if group_name:
                        print(f"\n🔍 Searching for tracks in mood group '{group_name}'...")
                        playlist = get_tracks_by_mood_group(group_name, limit=200)
                        if playlist:
                            print(f"✅ Found {len(playlist)} track(s)")
                            play_music_with_mode_switching(playlist)
                        else:
                            print(f"⚠️ No tracks found in mood group '{group_name}'")
                else:
                    options = get_available_options(mode='mood')
                    if options:
                        mood = interactive_search_with_curses(options, mode='mood')
                    else:
                        print("⚠️ No mood data in database")
                        mood = None
        
                    if mood:
                        print(f"\n🔍 Searching for tracks with mood '{mood}'...")
                        playlist = get_tracks_by_mood(mood, limit=200)
                        if playlist:
                            print(f"✅ Found {len(playlist)} track(s)")
                            play_music_with_mode_switching(playlist)
                        else:
                            print(f"⚠️ No tracks found with mood '{mood}'")

            elif choice == '7':
                current_playback_mode = 'keyword'
                print("\n🔍 Keyword search mode")
                print("=" * 60)
                print("Searches: title, artist, composer, performer, conductor,")
                print("         genre, mood, filename, folder path")
                print("=" * 60)
                print("e.g.: disney, bach, beethoven, symphony, etc.")
                print("💡 Enter 'debug:keyword' for verbose output")
                
                keyword_input = input("\nEnter keyword: ").strip()
                
                if keyword_input:
                    debug_mode = False
                    if keyword_input.lower().startswith('debug:'):
                        debug_mode = True
                        keyword = keyword_input[6:].strip()
                    else:
                        keyword = keyword_input
                    
                    print(f"\n🔍 Searching for '{keyword}'...")
                    playlist = get_tracks_by_keyword(keyword, limit=200, debug=debug_mode)
                    
                    if playlist:
                        print(f"\n✅ Found {len(playlist)} track(s)")
                        
                        reason_count = {}
                        for track in playlist:
                            reasons = track.get('_match_reason', [])
                            for r in reasons:
                                reason_count[r] = reason_count.get(r, 0) + 1
                        
                        if reason_count:
                            print("\n📊 Match breakdown:")
                            reason_names = {
                                'title': 'Title',
                                'artist': 'Artist',
                                'composer': 'Composer',
                                'performer': 'Performer',
                                'conductor': 'Conductor',
                                'genre': 'Genre',
                                'mood': 'Mood',
                                'filename': 'Filename',
                                'path': 'Folder path'
                            }
                            for reason, count in sorted(reason_count.items(), key=lambda x: x[1], reverse=True):
                                print(f"  {reason_names.get(reason, reason)}: {count}")
                        
                        print("\n📋 Sample results (first 10):")
                        for i, track in enumerate(playlist[:10], 1):
                            reasons = track.get('_match_reason', [])
                            reason_str = ','.join(reasons)
                            print(f"  {i:2d}. {track.get('title', 'Unknown'):40} [{reason_str}]")
                            print(f"      {track.get('artist', 'Unknown')}")
                        if len(playlist) > 10:
                            print(f"  ... and {len(playlist) - 10} more")
                        
                        confirm = input(f"\n▶️ Play these {len(playlist)} track(s)? (y/n): ").strip().lower()
                        if confirm == 'y' or confirm == '':
                            play_music_with_mode_switching(playlist)
                    else:
                        print(f"\n⚠️ No tracks matched '{keyword}'")
                        print("\n💡 Troubleshooting:")
                        print("  1. Try 'debug:keyword' for verbose output")
                        print("  2. Check that metadata is correctly registered in the database")
                        print("  3. Check that the filename or folder name contains the search string")
                else:
                    print("⚠️ No keyword entered")

            elif choice == '8':
                filters = {}
                print("\n🔷 Multi-filter search. Available filters:")
                print("   1: Tempo")
                print("   2: Composer")
                print("   3: Performer")
                print("   4: Conductor")
                print("   5: Genre")
                print("   6: Mood")
                print("💡 e.g. enter '1,2' to combine tempo and composer")
                sel = input("Enter filter numbers separated by commas (e.g. 1,2) or 'back': ").strip()
                if sel.lower() == 'back' or sel == '':
                    continue
                selected = [s.strip() for s in sel.split(',') if s.strip() in ['1','2','3','4','5','6']]
                if not selected:
                    print("⚠ Invalid selection")
                    continue

                for s in selected:
                    if s == '1':
                        tempo = get_tempo_input(timeout_seconds=20)
                        if tempo:
                            tol_input = input("Tempo tolerance in BPM (default 10): ").strip()
                            try:
                                tol = int(tol_input) if tol_input != '' else 10
                            except:
                                tol = 10
                            filters['tempo'] = (tempo, tol)
                        else:
                            print("⚠ No tempo entered — filter removed.")
                    elif s == '2':
                        options = get_available_options(mode='composer')
                        if options:
                            composer = interactive_search_with_curses(options, mode='composer')
                            if composer:
                                filters['composer'] = composer
                            else:
                                print("⚠ No composer entered — filter removed.")
                        else:
                            print("⚠️ No composer data — filter removed.")
                    elif s == '3':
                        options = get_available_options(mode='performer')
                        if options:
                            performer = interactive_search_with_curses(options, mode='performer')
                            if performer:
                                filters['performer'] = performer
                            else:
                                print("⚠ No performer entered — filter removed.")
                        else:
                            print("⚠️ No performer data — filter removed.")
                    elif s == '4':
                        options = get_available_options(mode='conductor')
                        if options:
                            conductor = interactive_search_with_curses(options, mode='conductor')
                            if conductor:
                                filters['conductor'] = conductor
                            else:
                                print("⚠ No conductor entered — filter removed.")
                        else:
                            print("⚠️ No conductor data — filter removed.")
                    elif s == '5':
                        options = get_available_options(mode='genre')
                        if options:
                            genre = interactive_search_with_curses(options, mode='genre')
                            if genre:
                                filters['genre'] = genre
                            else:
                                print("⚠ No genre entered — filter removed.")
                        else:
                            print("⚠️ No genre data — filter removed.")
                    elif s == '6':
                        options = get_available_options(mode='mood')
                        if options:
                            mood = interactive_search_with_curses(options, mode='mood')
                            if mood:
                                filters['mood'] = mood
                            else:
                                print("⚠ No mood entered — filter removed.")
                        else:
                            print("⚠️ No mood data — filter removed.")

                if not filters:
                    print("⚠ No filters specified — returning.")
                    continue

                print(f"\n🔍 Searching with filters: {filters}")
                playlist = get_tracks_by_filters(filters, limit=500)
                if playlist:
                    print(f"✅ Found {len(playlist)} tracks (shuffled, up to 500)")
                    play_music_with_mode_switching(playlist)
                else:
                    print("⚠ No tracks matched the specified filters")

            elif choice == '9':
                show_mood_statistics()
                input("\nPress Enter to return to menu...")
                continue

            elif choice == 'j':  # ← ジャケット画像選曲
                # グローバル状態をリセット
                cleanup_processes()
                current_folder_tracks = []
                current_playlist = []
                
                print("\n🖼️  Browse by cover art")
                print("=" * 60)
                print("Select:")
                print("  1. Browse all albums by cover art")
                print("  2. Filter first, then browse by cover art")
                
                cover_choice = input("\nSelect (1/2): ").strip()
                
                if cover_choice == '1':
                    # ★★★ 修正箇所 ★★★
                    select_album_by_cover_image_loop(mode='all')
                
                elif cover_choice == '2':
                    print("\n📋 Select a filter:")
                    print("  1. Filter by composer")
                    print("  2. Filter by genre")
                    print("  3. Filter by mood")
                    print("  4. Filter by keyword search")  # ★★★ 追加 ★★★
        
                    filter_choice = input("\nSelect (1-4): ").strip()
                    filters = {}
        
                    if filter_choice == '1':
                        options = get_available_options(mode='composer')
                        if options:
                            composer = interactive_search_with_curses(options, mode='composer')
                            if composer:
                                filters['composer'] = composer
        
                    elif filter_choice == '2':
                        options = get_available_options(mode='genre')
                        if options:
                            genre = interactive_search_with_curses(options, mode='genre')
                            if genre:
                                filters['genre'] = genre
        
                    elif filter_choice == '3':
                        options = get_available_options(mode='mood')
                        if options:
                            mood = interactive_search_with_curses(options, mode='mood')
                            if mood:
                                filters['mood'] = mood
                    
                    # ★★★ キーワード検索を追加 ★★★
                    elif filter_choice == '4':
                        keyword = input("\n🔍 Enter keyword: ").strip()
                        if keyword:
                            filters['keyword'] = keyword
                            print(f"✓ Filtering by keyword '{keyword}'")
                        else:
                            print("⚠️ No keyword entered")
        
                    if filters:
                        # ★★★ 修正箇所 ★★★
                        select_album_by_cover_image_loop(mode='filtered', filters=filters)
                    else:
                        print("⚠️ No filter specified")

            elif choice == 'n':  # ★★★ 最近追加した音源 ジャケット選曲 ★★★
                cleanup_processes()
                current_folder_tracks = []
                current_playlist = []

                print("\n🆕  Recently added — cover-art browser")
                print("=" * 60)
                n_input = input("Number of sets to show (default 10): ").strip()
                try:
                    n_count = int(n_input) if n_input.isdigit() and int(n_input) > 0 else 10
                except:
                    n_count = 10
                select_recently_added_jacket_mode(n=n_count)

            elif choice == 'm':  # ★★★ Now Playing ミラーサーバー ★★★
                if now_playing_server_running:
                    stop_now_playing_server()
                    print("\n📱 Now Playing mirror stopped")
                else:
                    start_now_playing_server()
                continue

            elif choice == 'r':  # ★★★ ラジオステーション ★★★
                radio_menu()
                continue

            elif choice == 'ap':  # ★★★ AirPlay レシーバー ★★★
                _gui_receiver_kind, _gui_receiver_stop = 'airplay', False
                try:
                    play_airplay_stream()
                finally:
                    _gui_receiver_kind, _gui_receiver_auto = None, False
                continue

            elif choice == 'dl':  # ★★★ UPnP/DLNA レシーバー ★★★
                _gui_receiver_kind, _gui_receiver_stop = 'dlna', False
                try:
                    play_gmediarender_stream()
                finally:
                    _gui_receiver_kind, _gui_receiver_auto = None, False
                continue

            elif choice == 'p':  # ★★★ プリセット管理 ★★★
                preset_management_menu()
                continue

            elif choice == 'k':  # ★★★ Favorites ★★★
                favorites_menu()
                continue

            elif choice == 'qb':
                # ★★★ Qobuz ストリーミング ★★★
                import qji_qobuzdsp as qji_qobuz
                _gain_db = GAIN_PRESETS.get(current_gain_preset, 0.0)
                _loudness = "loudnorm=I=-16:TP=-2.0:LRA=11," if loudness_normalization else ""
                qji_qobuz.run(
                    build_filter_func=_build_audio_filter_args,
                    gain_preset=current_gain_preset,
                    tinnitus=tinnitus_reduction_mode,
                    musikverein=musikverein_room_effects,
                    loudness_filter=_loudness,
                    eq_part="",
                    volume=CURRENT_VOLUME,
                    air_layer=air_particle_layer,
                    echo_mode=musikverein_echo_mode,
                    output_device=output_device,
                )

            elif choice == 's':   # ★★★ SoundCloud ストリーミング ★★★
                import qji_soundcloud
                _loudness = "loudnorm=I=-16:TP=-2.0:LRA=11," if loudness_normalization else ""
                qji_soundcloud.run(
                    build_filter_func=_build_audio_filter_args,
                    gain_preset=current_gain_preset,
                    tinnitus=tinnitus_reduction_mode,
                    musikverein=musikverein_room_effects,
                    loudness_filter=_loudness,
                    eq_part="",
                    volume=CURRENT_VOLUME,
                    air_layer=air_particle_layer,
                    echo_mode=musikverein_echo_mode,
                    output_device=output_device,
                )
 
            elif choice == 'y':   # ★★★ YouTube Music ストリーミング ★★★
                import qji_ytmusic
                _loudness = "loudnorm=I=-16:TP=-2.0:LRA=11," if loudness_normalization else ""
                qji_ytmusic.run(
                    build_filter_func=_build_audio_filter_args,
                    gain_preset=current_gain_preset,
                    tinnitus=tinnitus_reduction_mode,
                    musikverein=musikverein_room_effects,
                    loudness_filter=_loudness,
                    eq_part="",
                    volume=CURRENT_VOLUME,
                    air_layer=air_particle_layer,
                    echo_mode=musikverein_echo_mode,
                    output_device=output_device,
                )

            elif choice == 'd':  # ★★★ Switch DSP venue (V1-V8) ★★★
                dsp_venue_menu()
                continue

            elif choice == 'x':
                reinitialize_dsp_output()
                continue

            elif choice == 'q':
                print("👋 Exiting Qji Music Player")
                stop_now_playing_server()  # ★★★ ミラーサーバー停止 ★★★
                break

            else:
                print("⚠️ Invalid selection")
        
        except (EOFError, KeyboardInterrupt):
            print("\n👋 Exiting Qji Music Player")
            break
        except Exception as e:
            print(f"⚠️ Error: {e}")
            # エラー時もバッファクリア
            try:
                import termios
                termios.tcflush(sys.stdin, termios.TCIFLUSH)
            except:
                pass

    # ★★★ 終了時の完全クリーンアップ ★★★
    try:
        import termios
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
        old_settings = termios.tcgetattr(sys.stdin)
        termios.tcsetattr(sys.stdin, termios.TCSANOW, old_settings)
    except:
        pass
    
    cleanup_processes()
    # ★ os._exit() は atexit ハンドラを実行しないため、ここで明示的にDSPを停止する
    shutdown_dsp()
    _gui_api_remove_info()  # ★ os._exit() では atexit が走らないため、終了時にここで接続情報を消す
    print("✅ System exited cleanly")
    # ★★★ サウンドデバイス等の内部スレッドによるハングを防ぐため強制終了 ★★★
    os._exit(0)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Qji Music Player (with cover-art browser)")
    parser.add_argument('--version', action='version', version=f'QjiDSP {QJIDSP_VERSION}')
    parser.add_argument('--tempo', type=int, help='Specify tempo (BPM) directly (can be combined)')
    parser.add_argument('--tempo-tol', type=int, default=10, help='Tempo tolerance (±BPM, default 10)')
    parser.add_argument('--composer', type=str, help='Specify composer name (can be combined)')
    parser.add_argument('--performer', type=str, help='Specify performer name (can be combined)')
    parser.add_argument('--conductor', type=str, help='Specify conductor name (can be combined)')
    parser.add_argument('--genre', type=str, help='Specify genre name (can be combined)')
    parser.add_argument('--mood', type=str, help='Specify mood (can be combined)')
    parser.add_argument('--device', type=str, choices=['hw:0,0', 'hw:1,0', 'hw:2,0', 'hw:3,0', 'bluealsa'],
                        help='Specify output device')
    parser.add_argument('--mic-device', type=int, help='Manually specify microphone device ID')
    parser.add_argument('--no-voice', dest='voice', action='store_false',
                        help='Disable voice recognition at startup (no microphone)')
    parser.add_argument('--dsp', type=str, choices=['1', '2', '3', '4', '5', '6', '7', '8'],
                        help='Start DSP mode non-interactively with this sound field (1-8; auto-selects Loopback; for the GUI helper app)')
    parser.add_argument('--dac', type=str,
                        help='Output DAC for DSP (number from the list, or a device name such as plughw:2,0). Use together with --dsp')
    parser.add_argument('--list-dacs', action='store_true',
                        help='Print the candidate output DACs for DSP as JSON and exit (for the GUI helper app)')
    parser.set_defaults(voice=True)
    args = parser.parse_args()

    if args.list_dacs:
        _lst = _scan_dac_list()
        print(json.dumps([{'key': _k, 'device': _v['device'], 'name': _v['name'], 'type': _v['type']}
                          for _k, _v in sorted(_lst.items())], ensure_ascii=False))
        sys.exit(0)

    try:
        # --no-voice 指定時はコマンドラインで即座に無効化
        if not args.voice:
            VOICE_RECOGNITION_ENABLED = False
            print("🔇 Voice recognition: disabled (--no-voice)")

        # ★ --dsp 指定時は、ALSA Loopback を自動で出力デバイスにする（対話の出力カード選択を省く）
        if args.dsp and not args.device:
            _lb_dev = _find_loopback_device()
            if _lb_dev:
                args.device = _lb_dev
                print(f"🎛️  --dsp {args.dsp}: automatically selected Loopback ({_lb_dev})")
            else:
                print("⚠️ ALSA Loopback not found, so --dsp is ignored and normal interactive selection continues")
                args.dsp = None

        if args.device:
            output_device = args.device
            print(f"🔊 Output device: {output_device}")

        # ★★★ 起動スプラッシュ ★★★
        show_splash_screen()

        # ★★★ 起動時サウンドカード選択（--device 未指定時のみ） ★★★
        if not args.device:
            select_output_device_interactive()

        # ★★★ DSPモード選択 ★★★
        import subprocess as _sp, time as _time, builtins as _bi, shutil as _sh
        _HOME = os.path.expanduser("~")  # ユーザーホームディレクトリ（汎用化）
        _bi._cdsp_proc = None
        _bi._wobble_proc = None
        # ★ Loopbackデバイスかどうかを/proc/asound/cardsで確認（カード番号に依存しない）
        def _is_loopback(dev):
            if 'Loopback' in dev:
                return True
            import re as _re_lb
            m = _re_lb.match(r'hw:(\d+)', dev)
            if not m:
                return False
            card_num = m.group(1)
            try:
                with open('/proc/asound/cards', 'r') as _f:
                    for _line in _f:
                        _m = _re_lb.match(r'^\s*(\d+)\s+\[([^\]]+)\]', _line)
                        if _m and _m.group(1) == card_num and 'Loopback' in _m.group(2):
                            return True
            except Exception:
                pass
            return False
        if _is_loopback(output_device):
            _yml_map = {
                '1': f'{_HOME}/qjidsp_backup_v1/spatial_final.yml',
                '2': f'{_HOME}/qjidsp_backup_v2/spatial_final.yml',
                '3': f'{_HOME}/qjidsp_backup_v3/spatial_final.yml',
                '4': f'{_HOME}/qjidsp_backup_v4/spatial_final.yml',
                '5': f'{_HOME}/qjidsp_backup_v5/spatial_final.yml',
                '6': f'{_HOME}/qjidsp_backup_v6/spatial_final.yml',
                '7': f'{_HOME}/qjidsp_backup_v7/spatial_final.yml',
                '8': f'{_HOME}/qjidsp_backup_v8/spatial_final.yml',
            }
            _wobble_map = {
                '1': f'{_HOME}/camilladsp_test/wobble_v1.py',
                '2': f'{_HOME}/camilladsp_test/wobble_v2.py',
                '3': f'{_HOME}/camilladsp_test/wobble_v3_static.py',
                '4': f'{_HOME}/camilladsp_test/wobble_v4.py',
                '5': f'{_HOME}/camilladsp_test/wobble_v5.py',
                '6': f'{_HOME}/camilladsp_test/wobble_v5_harmonics_hp.py',
                '7': f'{_HOME}/camilladsp_test/wobble_v7.py',
                '8': f'{_HOME}/camilladsp_test/wobble_v8.py',
            }
            # ★ Loopback選択時はDSPモードの使用が前提のため、「DSPなしで起動」は
            #   選択肢として提示しない（音が出ない矛盾した状態を防ぐ）。
            #   1〜6のいずれかを選ぶまでループする。
            _dsp_choice = ''
            if args.dsp:  # ★ 起動引数(--dsp)による非対話指定。必要なファイルが無ければ、通常の対話選択へ戻る
                _pre = str(args.dsp)
                _pre_missing = [_p for _p in (_yml_map.get(_pre), _wobble_map.get(_pre)) if _p and not os.path.exists(_p)]
                if _pre in _yml_map and not _pre_missing:
                    _dsp_choice = _pre
                    print(f"🎛️  --dsp specified: starting with v{_pre}")
                else:
                    print(f"⚠️ Files required for --dsp {_pre} were not found, so normal interactive selection continues")
            while _dsp_choice not in _yml_map:
                print("\n" + "=" * 60)
                print("🎛️  3D DSP mode detected")
                print("=" * 60)
                print("  1) v1 Rich hall (still)   — full EQ, calm reverberance")
                print("  2) v2 Rich hall (moving)  — full EQ, sense of air movement")
                print("  3) v3 Natural tone (still)   — simple, focus on realism")
                print("  4) v4 Natural tone (moving)  — simple, washitsu-style panning")
                print("  5) v5 Harmonics mode        — violin resonance / shakuhachi-style overtones")
                print("  6) v6 Harmonics mode (headphones) — tuned for closed/open headphones")
                print("  7) v7 Harmonic Hall mode  — v5-based hall. Not muffled, easy to listen to")
                print("  8) v8 Tangible Hall       — v5-based hall. Denser reverberance, strong physical presence")
                print("=" * 60)
                # ★ Venues that aren't installed (YAML or wobble missing) are explained and re-asked instead of crashing
                _unavail = {_k: [_p for _p in (_yml_map[_k], _wobble_map[_k]) if not os.path.exists(_p)]
                            for _k in _yml_map}
                if any(_unavail.values()):
                    print("  Note: these venues can't be selected because required files are missing: "
                          + ", ".join(f"v{_k}" for _k, _m in _unavail.items() if _m))
                _dsp_choice = input("Select DSP mode (1/2/3/4/5/6/7/8) → ").strip()
                if _dsp_choice not in _yml_map:
                    print("⚠️ Please select 1–8 (DSP startup is required when Loopback is selected)")
                elif _unavail.get(_dsp_choice):
                    print(f"\n❌ Required files for v{_dsp_choice} were not found:")
                    for _p in _unavail[_dsp_choice]:
                        print(f"   - {_p}")
                    print("   Install them with the latest QjiDSP installer, or choose another venue.")
                    _dsp_choice = ''
            if True:
                # ★ {HOME}プレースホルダを実際のホームパスへ展開してからコピーする
                #   （単純な shutil.copy だと {HOME} が文字列のまま残り、
                #    別環境ではCamillaDSPがファイルを見つけられずに即死するため）
                with open(_yml_map[_dsp_choice], 'r', encoding='utf-8') as _f_src:
                    _yml_content = _f_src.read()
                _yml_content = _yml_content.replace('{HOME}', _HOME)
                with open(f'{_HOME}/camilladsp_test/spatial_final.yml', 'w', encoding='utf-8') as _f_dst:
                    _f_dst.write(_yml_content)
                # ★ DAC一覧の取得・選択・yml書き換えは共通関数を使う
                #   （「DSP出力デバイスの再認識」メニューと処理を共通化するため）
                _dac_list = _scan_dac_list()
                _dac_pre = _resolve_dac_arg(_dac_list, args.dac)
                if _dac_pre:  # ★ 起動引数(--dac)による非対話指定
                    _dac_device, _dac_info = _dac_pre
                    print(f"🔊 --dac specified: {_dac_device}  ({_dac_info.get('name', '')})")
                else:
                    if args.dac:
                        print(f"⚠️ --dac {args.dac} was not found, so normal interactive selection continues")
                    _dac_device, _dac_info = _select_dac_interactive(_dac_list)
                _write_dsp_output_device(_dac_device, _dac_info)

                _cdsp_log = open('/tmp/camilladsp.log', 'w')
                _bi._cdsp_proc = _sp.Popen(
                    ['camilladsp', f'{_HOME}/camilladsp_test/spatial_final.yml', '--port', '1234'],
                    stdout=_cdsp_log, stderr=_cdsp_log
                )
                _time.sleep(3.0)
                _wobble_log = open('/tmp/wobble.log', 'w')
                _bi._wobble_proc = _sp.Popen(
                    ['python3', _wobble_map[_dsp_choice]],
                    stdout=_wobble_log, stderr=_wobble_log
                )
                _bi._wobble_script_path = _wobble_map[_dsp_choice]  # ★ 再認識メニューで再利用
                # ★ ウォッチドッグ起動（CamillaDSP死活監視）
                _watchdog_log = open('/tmp/cdsp_watchdog.log', 'w')
                _bi._watchdog_proc = _sp.Popen(
                    ['python3', f'{_HOME}/camilladsp_test/cdsp_watchdog.py'],
                    stdout=_watchdog_log, stderr=_watchdog_log
                )
                _time.sleep(1.0)
                print(f"🎛️  DSP v{_dsp_choice} started")
                dsp_mode_active = True
                current_dsp_venue = _dsp_choice  # ★ Recorded for later [1]-[8] key switching and the cover-art badge
                try:
                    if _qjifield is not None:
                        _qjifield.set_venue(_dsp_choice)
                except Exception:
                    pass
                # ★ CamillaDSP/wobbleはここで一度だけ起動する常駐プロセス。
                #   プログラム終了時にのみ確実に停止させる（途中のcleanup_processes()では止めない）
                atexit.register(shutdown_dsp)

                # ★★★ USB output digital-noise guard (disable autosuspend + grant RT priority) ★★★
                _usb_cnum = card_num_from_alsa_device(_dac_device)
                _bi._qji_usb_cnum = _usb_cnum  # ★ remembered for status display / re-application
                if _usb_cnum is not None:
                    optimize_usb_audio_output(
                        _usb_cnum,
                        extra_pids=[_bi._cdsp_proc.pid, _bi._wobble_proc.pid]
                    )

        # ★★★ 起動時マイク設定（--no-voice 未指定時のみ） ★★★
        if args.voice:
            select_voice_recognition_interactive()

        # ★★★ マイク設定確定後にUSBマイク検出 ★★★
        if VOICE_RECOGNITION_AVAILABLE and VOICE_RECOGNITION_ENABLED:
            if args.mic_device is not None:
                USB_MIC_DEVICE_ID = args.mic_device
                print(f"🎤 Manually specified mic device: {USB_MIC_DEVICE_ID}")
            else:
                detect_usb_microphone()

        cli_filters = {}
        if args.tempo:
            cli_filters['tempo'] = (args.tempo, args.tempo_tol)
        if args.composer:
            cli_filters['composer'] = args.composer
        if args.performer:
            cli_filters['performer'] = args.performer
        if args.conductor:
            cli_filters['conductor'] = args.conductor
        if args.genre:
            cli_filters['genre'] = args.genre
        if args.mood:
            cli_filters['mood'] = args.mood

        if cli_filters:
            print(f"🔍 Searching with CLI filters: {cli_filters}")
            playlist = get_tracks_by_filters(cli_filters, limit=500)
            if playlist:
                print(f"🎵 Playing {len(playlist)} matching track(s)")
                play_music_with_mode_switching(playlist)
            else:
                print("⚠ No tracks matched the specified filters")
        else:
            print("🎵 Starting Qji Music Player")
            interactive_mode()

    except KeyboardInterrupt:
        print("\n👋 Exiting")
    except Exception as e:
        print(f"⚠ An error occurred: {e}")
        import traceback
        traceback.print_exc()
