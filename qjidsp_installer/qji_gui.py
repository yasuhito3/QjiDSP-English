#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
QjiDSP Control — GUI helper app for Qji

Start Qji with a button, then control the venue (V1-V8), DSP bypass, next / stop and more after it has started.
It is only a remote control that calls the API of Qji itself (qji.py) (/api/state and /cmd of the Now Playing server),
and has nothing to do with audio processing. Qji keeps running even if you close this app.

Usage:    python3 qji_gui.py
Needs:    python3-tk and Pillow   (if missing:  sudo apt install python3-tk python3-pil )
Connection info:  ~/.qji/gui.json  (written by Qji at startup)
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:
    print("tkinter was not found. Install it with the command below, then run this again:\n"
          "    sudo apt install python3-tk")
    sys.exit(1)

APP_TITLE = 'QjiDSP Control'
GUI_VERSION = '2.0.0'                     # QjiDSP の製品バージョン(リポジトリの VERSION と同じ値)
WINDOW_TITLE = f'{APP_TITLE} {GUI_VERSION}'
INFO_PATH = os.path.expanduser('~/.qji/gui.json')
SETTINGS_PATH = os.path.expanduser('~/.qji/gui_settings.json')
START_VENUE = 8   # 起動欄の音場の初期選択(V8に固定)。None にすると「前回の選択 → 最初の導入済みの音場」に戻る

# ---- 配色(Qjiのリモコン画面に合わせた暗いテーマ) ----
BG, PANEL, FG, SUB = '#111418', '#1b1f26', '#eceff4', '#9aa4b2'
BTN, BTN_ACTIVE, ACCENT, AMBER, RED = '#2b313b', '#3a4350', '#2a9d6a', '#d19a28', '#d9534f'

VENUE_NAMES = {
    1: 'Rich hall (still)', 2: 'Rich hall (moving)', 3: 'Natural tone (still)', 4: 'Natural tone (moving)',
    5: 'Harmonics mode', 6: 'Harmonics mode (HP)', 7: 'Harmonic Hall mode', 8: 'Tangible Hall',
}
_WOBBLE = {1: 'wobble_v1.py', 2: 'wobble_v2.py', 3: 'wobble_v3_static.py', 4: 'wobble_v4.py',
           5: 'wobble_v5.py', 6: 'wobble_v5_harmonics_hp.py', 7: 'wobble_v7.py', 8: 'wobble_v8.py'}
VENUE_DESC = {
    1: 'Full EQ, calm reverberance', 2: 'Full EQ, flowing air',
    3: 'Simple, emphasis on presence', 4: 'Simple, subtle Japanese-style panning',
    5: 'Violin resonance, shakuhachi-like harmonic emphasis', 6: 'Optimized for closed / open-back headphones',
    7: 'A v5-based hall. Not muffled, easy to listen to', 8: 'A v5-based hall. Denser reverberance with a strong sense of physical presence',
}
JACKET_PX = 150
# 「条件で選ぶ」(第2段階): (kind, 表示名)。kind は Qji の source / source_options の kind と同じ
COND_KINDS = [('tempo', 'Tempo'), ('composer', 'composer'), ('performer', 'performer'),
              ('conductor', 'conductor'), ('genre', 'genre'), ('mood', 'mood')]
COND_NAMES = dict(COND_KINDS, mood_group='mood', keyword='Keyword', multi='Multiple conditions', favorites='Favorites', favorite_track='Favorites', radio='Radio')
REASON_NAMES = {'title': 'Title', 'artist': 'Artist', 'composer': 'Composer', 'performer': 'performer', 'conductor': 'conductor',
                'genre': 'genre', 'mood': 'mood', 'filename': 'Filename', 'path': 'Folder'}
SRCH_KINDS = [('keyword', 'Keyword'), ('multi', 'Multiple conditions'), ('favorites', 'Favorites')]
MULTI_ROWS = [('tempo', 'Tempo'), ('composer', 'composer'), ('performer', 'performer'), ('conductor', 'conductor'),
              ('genre', 'genre'), ('mood', 'mood'), ('keyword', 'Keyword')]
ALLOWED_DEVICES = ['hw:0,0', 'hw:1,0', 'hw:2,0', 'hw:3,0']   # qji.py の --device が受け付ける値
BLANK_CHOICE = '(choose in the terminal)'


# ======================================================================
#  ロジック部(画面に依存しない。単体でテストできる)
# ======================================================================
def plain(s):
    """Removes emoji / symbols that Tk may fail to draw (avoids a known problem with Tk 8.6 and color emoji)"""
    s = re.sub('[\U00010000-\U0010FFFF\u200d\ufe0f]', '', s or '')
    s = re.sub('[\u2600-\u27bf\u2b00-\u2bff]', '', s)
    return s.strip()


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False
    return True


def _proc_cmdline(pid):
    """プロセスの起動コマンド(小文字)。Linux の /proc で調べる。調べられない環境(macOS など)では None。
    終了済みで後始末待ちのプロセス(ゾンビ)は、起動コマンドが空になる。"""
    if not os.path.isdir('/proc'):
        return None
    try:
        with open(f'/proc/{int(pid)}/cmdline', 'rb') as f:
            return f.read().replace(b'\0', b' ').decode('utf-8', 'replace').lower()
    except FileNotFoundError:
        return ''
    except Exception:
        return None


def pid_is_qji(pid):
    """その番号のプロセスが、Qji 本体に見えるか。Qji が異常終了(強制終了・端末を閉じた・停電など)すると接続情報(gui.json)が残り、
    その番号が別のプログラムに使い回されることがある。番号が生きているだけでは「Qji が動いている」とは言えない。
    Linux では、プロセスの起動コマンドに qji を含むか(このコントローラー自身 qji_gui は除く)を見る。
    調べられない環境(macOS など)では、従来どおり、生きていれば True。
    ※ 接続そのものには使わない(接続は、実際に応答するかで決まる)。「起動しているか」の最後の判断にだけ使う。"""
    if not pid_alive(pid):
        return False
    cmd = _proc_cmdline(pid)
    if cmd is None:
        return True
    return bool(cmd.strip()) and 'qji' in cmd and 'qji_gui' not in cmd


def read_info():
    """~/.qji/gui.json を読む。ファイルが無い/壊れている/書いたプロセスが既にいない(終了済みのゾンビを含む)場合は None"""
    try:
        with open(INFO_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if not pid_alive(d.get('pid')):
            return None
        if _proc_cmdline(d.get('pid')) == '':
            return None                  # 終了済みで後始末待ち(ゾンビ)。もう動いていない
        return d
    except Exception:
        return None


class QjiClient:
    """Calls the Qji API (ignores proxy settings and always connects directly to 127.0.0.1)"""
    _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __init__(self, info):
        self.info = info

    def request(self, method, path, data=None, timeout=5):
        i = self.info
        url = f"http://{i.get('host', '127.0.0.1')}:{i['port']}{path}"
        headers = {}
        if i.get('require_token', True):
            headers['Cookie'] = f"{i.get('cookie_name', 'qji_np')}={i['token']}"
        body = None
        if data is not None:
            body = json.dumps(data).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        with self._opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))

    def fetch_bytes(self, path, timeout=5):
        i = self.info
        headers = {}
        if i.get('require_token', True):
            headers['Cookie'] = f"{i.get('cookie_name', 'qji_np')}={i['token']}"
        req = urllib.request.Request(f"http://{i.get('host', '127.0.0.1')}:{i['port']}{path}", headers=headers)
        with self._opener.open(req, timeout=timeout) as r:
            return r.read()


def make_jacket_png(raw, size=JACKET_PX):
    """Cover-art image bytes -> PNG bytes for display. With Pillow it is shrunk and converted (jpg supported).
    Without Pillow, only PNG / GIF are returned as they are (Tk cannot read jpg directly)."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert('RGB')
        im.thumbnail((size, size))
        buf = io.BytesIO()
        im.save(buf, 'PNG')
        return buf.getvalue()
    except ImportError:
        if raw[:8] == b'\x89PNG\r\n\x1a\n' or raw[:3] == b'GIF':
            return raw
    except Exception:
        pass
    return None


LAUNCHER_PATH = os.path.expanduser('~/.local/share/applications/qji-gui.desktop')


def install_launcher():
    """Registers "QjiDSP Control" in the application menu"""
    here = os.path.dirname(os.path.abspath(__file__))
    script = os.path.abspath(__file__)
    os.makedirs(os.path.dirname(LAUNCHER_PATH), exist_ok=True)
    with open(LAUNCHER_PATH, 'w', encoding='utf-8') as f:
        f.write('[Desktop Entry]\nType=Application\nName=QjiDSP Control\nName[ja]=QjiDSP コントロール\n'
                'Comment=Start and operate Qji with buttons\n'
                f'Exec="{sys.executable}" "{script}"\nPath={here}\nTerminal=false\n'
                'Categories=AudioVideo;Audio;Player;\nStartupNotify=false\n')
    os.chmod(LAUNCHER_PATH, 0o755)
    return LAUNCHER_PATH


def uninstall_launcher():
    try:
        os.remove(LAUNCHER_PATH)
        return True
    except OSError:
        return False


def _layout_roots():
    """Candidate parent folders that contain the sound-field files (qjidsp_backup_vN/ and camilladsp_test/).
    With the installer they are under ~/qji/; when placed by hand they are directly under ~/, so both are searched in turn."""
    h = os.path.expanduser('~')
    here = os.path.dirname(os.path.abspath(__file__))
    roots = []
    for r in (here, os.path.join(h, 'qji'), h):
        if r not in roots:
            roots.append(r)
    return roots


def venue_files(n):
    rel = [f'qjidsp_backup_v{n}/spatial_final.yml', f'camilladsp_test/{_WOBBLE[n]}']
    for r in _layout_roots():
        paths = [os.path.join(r, x) for x in rel]
        if all(os.path.exists(p) for p in paths):
            return paths
    r = os.path.expanduser('~')          # どこにも無い: 従来の場所を返す(venue_available が False になる)
    return [os.path.join(r, x) for x in rel]


def venue_available(n):
    return all(os.path.exists(p) for p in venue_files(n))


def list_alsa_cards():
    """([(hw:N,0, name), ...], whether Loopback exists)  Note: Loopback is not included in the list"""
    cards, loop = [], False
    try:
        with open('/proc/asound/cards', 'r') as f:
            for line in f:
                m = re.match(r'^\s*(\d+)\s+\[([^\]]+)\]:\s+\S+\s+-\s+(.+)', line)
                if m:
                    if 'Loopback' in m.group(2):
                        loop = True
                    else:
                        cards.append((f'hw:{m.group(1)},0', m.group(3).strip()))
    except OSError:
        pass
    return cards, loop


def list_dacs(qji_path):
    """Reads the last line (JSON) of qji.py --list-dacs. An empty list on failure"""
    try:
        r = subprocess.run([sys.executable, qji_path, '--list-dacs'], capture_output=True, text=True,
                           timeout=90, cwd=os.path.dirname(os.path.abspath(qji_path)))
        for line in reversed(r.stdout.strip().splitlines()):
            if line.strip().startswith('['):
                return json.loads(line.strip())
    except Exception:
        pass
    return []


def find_qji(settings):
    here = os.path.dirname(os.path.abspath(__file__))
    home = os.path.expanduser('~')
    for p in (settings.get('qji_path'), os.path.join(here, 'qji.py'), os.path.join(home, 'qji.py'),
              os.path.join(home, 'Qji', 'qji.py'), os.path.join(home, 'qji', 'qji.py'),
              os.path.join(os.getcwd(), 'qji.py')):
        if p and os.path.isfile(p):
            return p
    return None


def build_qji_argv(qji_path, mode, venue=None, dac=None, device=None, voice=False):
    argv = [sys.executable, qji_path]
    if mode == 'dsp':
        argv += ['--dsp', str(venue)]
        if dac:
            argv += ['--dac', dac]
    elif device:
        argv += ['--device', device]
    if not voice:
        argv.append('--no-voice')
    return argv


TERMINALS = [
    ('xfce4-terminal', lambda t, a: ['xfce4-terminal', '--title', t, '-x'] + a),
    ('gnome-terminal', lambda t, a: ['gnome-terminal', '--title', t, '--'] + a),
    ('mate-terminal', lambda t, a: ['mate-terminal', '--title', t, '-x'] + a),
    ('konsole', lambda t, a: ['konsole', '-e'] + a),
    ('xterm', lambda t, a: ['xterm', '-T', t, '-e'] + a),
    ('x-terminal-emulator', lambda t, a: ['x-terminal-emulator', '-e'] + a),
]


def build_terminal_command(argv, title='Qji 奏在'):
    for name, make in TERMINALS:
        if shutil.which(name):
            return make(title, argv)
    return None


def load_settings():
    try:
        with open(SETTINGS_PATH, 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_settings(d):
    try:
        os.makedirs(os.path.dirname(SETTINGS_PATH), mode=0o700, exist_ok=True)
        with open(SETTINGS_PATH, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _match_topmost(top, parent):
    """親ウィンドウが最前面のとき、ダイアログも最前面にする(親より後ろに隠れて、操作できなくなるのを防ぐ)"""
    try:
        if parent.winfo_toplevel().attributes('-topmost'):
            top.attributes('-topmost', True)
    except Exception:
        pass


def choose_dialog(parent, title, text, choices, width=470):
    """Dialog with several buttons. choices = [(label, value, emphasized), ...]. Returns the chosen value, or None when closed."""
    top = tk.Toplevel(parent)
    _match_topmost(top, parent)
    top.title(title)
    top.configure(bg=PANEL)
    top.transient(parent)
    top.resizable(False, False)
    result = [None]
    tk.Label(top, text=text, bg=PANEL, fg=FG, justify='left', anchor='w', wraplength=width,
             font=('TkDefaultFont', 11)).pack(fill='x', padx=18, pady=(16, 12))
    row = tk.Frame(top, bg=PANEL)
    row.pack(fill='x', padx=14, pady=(0, 14))

    def pick(v):
        result[0] = v
        top.destroy()
    for label, value, accent in choices:
        tk.Button(row, text=label, command=lambda v=value: pick(v), bg=ACCENT if accent else BTN, fg=FG,
                  activebackground=BTN_ACTIVE, activeforeground=FG, relief='flat', bd=0, highlightthickness=0,
                  padx=12, pady=8, cursor='hand2').pack(side='left', expand=True, fill='x', padx=4)
    top.update_idletasks()
    try:
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - top.winfo_width()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - top.winfo_height()) // 3)
        top.geometry(f'+{x}+{y}')
    except Exception:
        pass
    try:
        top.grab_set()
    except Exception:
        pass
    parent.wait_window(top)
    return result[0]


def ask_text_dialog(parent, title, text, maxlen=30):
    """One-line text input dialog. Returns the entered string, or None when cancelled."""
    top = tk.Toplevel(parent)
    _match_topmost(top, parent)
    top.title(title)
    top.configure(bg=PANEL)
    top.transient(parent)
    top.resizable(False, False)
    result = [None]
    tk.Label(top, text=text, bg=PANEL, fg=FG, justify='left', anchor='w', wraplength=420,
             font=('TkDefaultFont', 11)).pack(fill='x', padx=18, pady=(16, 8))
    var = tk.StringVar()
    ent = tk.Entry(top, textvariable=var, bg=BTN, fg=FG, insertbackground=FG, relief='flat', bd=0,
                   highlightthickness=1, highlightbackground=BTN_ACTIVE, highlightcolor=ACCENT,
                   font=('TkDefaultFont', 12))
    ent.pack(fill='x', padx=18, pady=(0, 12), ipady=5)

    def limit(*_):
        if len(var.get()) > maxlen:
            var.set(var.get()[:maxlen])
    var.trace_add('write', limit)

    def ok(_e=None):
        result[0] = var.get().strip() or None
        top.destroy()
    row = tk.Frame(top, bg=PANEL)
    row.pack(fill='x', padx=14, pady=(0, 14))
    for label, cmd, accent in (('Save', ok, True), ('Cancel', top.destroy, False)):
        tk.Button(row, text=label, command=cmd, bg=ACCENT if accent else BTN, fg=FG, activebackground=BTN_ACTIVE,
                  activeforeground=FG, relief='flat', bd=0, highlightthickness=0, padx=12, pady=8,
                  cursor='hand2').pack(side='left', expand=True, fill='x', padx=4)
    ent.bind('<Return>', ok)
    top.bind('<Escape>', lambda e: top.destroy())
    top.update_idletasks()
    try:
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - top.winfo_width()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - top.winfo_height()) // 3)
        top.geometry(f'+{x}+{y}')
    except Exception:
        pass
    ent.focus_set()
    try:
        top.grab_set()
    except Exception:
        pass
    parent.wait_window(top)
    return result[0]


def ask_station_dialog(parent, title='Add a radio station'):
    """Dialog for name, URL and description (optional). Returns {'name','url','description'}, or None when cancelled."""
    top = tk.Toplevel(parent)
    _match_topmost(top, parent)
    top.title(title)
    top.configure(bg=PANEL)
    top.transient(parent)
    top.resizable(False, False)
    result = [None]
    tk.Label(top, text='Enter the stream URL of an internet radio station (Icecast / Shoutcast, etc.).\nURLs starting with http:// or https:// can be used.',
             bg=PANEL, fg=FG, justify='left', anchor='w', wraplength=440, font=('TkDefaultFont', 10)).pack(fill='x', padx=18, pady=(16, 8))
    vars_ = {}
    ents = {}
    for key, label, maxlen in (('name', 'Station name', 60), ('url', 'Stream URL', 500), ('description', 'Description (optional)', 120)):
        tk.Label(top, text=label, bg=PANEL, fg=SUB, anchor='w', font=('TkDefaultFont', 10)).pack(fill='x', padx=18)
        v = tk.StringVar()
        vars_[key] = v
        e = tk.Entry(top, textvariable=v, bg=BTN, fg=FG, insertbackground=FG, relief='flat', bd=0, highlightthickness=1,
                     highlightbackground=BTN_ACTIVE, highlightcolor=ACCENT, font=('TkDefaultFont', 11), width=52)
        e.pack(fill='x', padx=18, pady=(0, 8), ipady=4)
        ents[key] = e
    err = tk.Label(top, text='', bg=PANEL, fg=AMBER, anchor='w', justify='left', wraplength=440, font=('TkDefaultFont', 10))
    err.pack(fill='x', padx=18)

    def ok(_e=None):
        name, url, desc = vars_['name'].get().strip(), vars_['url'].get().strip(), vars_['description'].get().strip()
        problem = radio_form_problem(name, url, desc)
        if problem:
            err.config(text=problem)
            return
        result[0] = {'name': name, 'url': url, 'description': desc}
        top.destroy()
    row = tk.Frame(top, bg=PANEL)
    row.pack(fill='x', padx=14, pady=(8, 14))
    for label, cmd, accent in (('Add', ok, True), ('Cancel', top.destroy, False)):
        tk.Button(row, text=label, command=cmd, bg=ACCENT if accent else BTN, fg=FG, activebackground=BTN_ACTIVE,
                  activeforeground=FG, relief='flat', bd=0, highlightthickness=0, padx=12, pady=8,
                  cursor='hand2').pack(side='left', expand=True, fill='x', padx=4)
    for e in ents.values():
        e.bind('<Return>', ok)
    top.bind('<Escape>', lambda e: top.destroy())
    top.update_idletasks()
    try:
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - top.winfo_width()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - top.winfo_height()) // 3)
        top.geometry(f'+{x}+{y}')
    except Exception:
        pass
    ents['name'].focus_set()
    try:
        top.grab_set()
    except Exception:
        pass
    parent.wait_window(top)
    return result[0]


def radio_form_problem(name, url, desc):
    """Validates the add form (same criteria as the check on the Qji side). Returns an explanation if there is a problem, otherwise ''"""
    if not name:
        return 'Please enter the station name.'
    if len(name) > 60:
        return 'The station name can be up to 60 characters.'
    if len(desc) > 120:
        return 'The description can be up to 120 characters.'
    if not url:
        return 'Please enter the stream URL.'
    if len(url) > 500 or any(c.isspace() for c in url):
        return 'The URL is not valid (use a URL of up to 500 characters without spaces).'
    try:
        u = urllib.parse.urlsplit(url)
        host, _port = u.hostname, u.port
    except ValueError:
        return 'The URL is not valid.'
    if u.scheme.lower() not in ('http', 'https') or not host:
        return 'The URL must start with http:// or https://.'
    return ''


# ======================================================================
#  画面部
# ======================================================================
class App:
    def __init__(self, root):
        self.root = root
        self.settings = load_settings()
        self.qji_path = find_qji(self.settings)
        self.q = queue.Queue()
        self.stop_ev = threading.Event()
        self.state = None
        self.connected = False
        self.cmd_busy = False
        self.dac_fetching = False   # 出力カードの候補を問い合わせている最中
        self.dac_opts = []          # 「各種操作」の出力カード候補(Qjiから取得)
        self.dac_loaded = False     # 候補を取得済みか(つながったら自動で1回取る)
        self.dac_prev_key = None    # 取り直す前に選んでいたカード
        self.dragging = False
        self.misses = 0
        self.hover = None
        self.field_keys = []
        self.filter_keys = []
        self.apf_sig = None
        self.apf_names = []
        self.pref_level = 2   # DSP音場調整を選んだときの強さ(既定は中)
        self.jacket_key = None
        self.jacket_img = None
        self.launching_until = 0.0
        self.dacs = []

        root.title(WINDOW_TITLE)
        root.configure(bg=BG)
        root.minsize(560, 0)
        # 既定で、ほかのウィンドウより手前に表示する(ヘッダーのチェックで切り替え。設定は gui_settings.json の topmost に保存)
        self.topmost_var = tk.BooleanVar(value=bool(self.settings.get('topmost', True)))
        self._apply_topmost()
        self._style()
        self._build()
        self._load_dacs_async()
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        threading.Thread(target=self._poll_loop, daemon=True).start()
        self.root.after(100, self._pump)
        self.refresh_launch_options()

    # ---------- 見た目 ----------
    def _style(self):
        st = ttk.Style()
        try:
            st.theme_use('clam')
        except tk.TclError:
            pass
        st.configure('TCombobox', fieldbackground=BTN, background=BTN, foreground=FG,
                     arrowcolor=FG, bordercolor=BTN_ACTIVE, lightcolor=BTN, darkcolor=BTN)
        st.map('TCombobox', fieldbackground=[('readonly', BTN), ('disabled', PANEL)],
               foreground=[('disabled', SUB)], selectbackground=[('readonly', BTN)],
               selectforeground=[('readonly', FG)])
        st.configure('TNotebook', background=BG, borderwidth=0, bordercolor=BG, lightcolor=BG, darkcolor=BG,
                     tabmargins=(12, 4, 12, 0))
        st.configure('TNotebook.Tab', background=BTN, foreground=SUB, padding=(18, 7), borderwidth=0,
                     bordercolor=BG, lightcolor=BTN, darkcolor=BTN)
        st.map('TNotebook.Tab', background=[('selected', PANEL)], foreground=[('selected', FG)],
               lightcolor=[('selected', PANEL)], darkcolor=[('selected', PANEL)], bordercolor=[('selected', BG)])
        st.configure('Qji.Horizontal.TScale', background=ACCENT, troughcolor=BTN, bordercolor=PANEL,
                     lightcolor=ACCENT, darkcolor=ACCENT)
        st.map('Qji.Horizontal.TScale', background=[('active', '#35b87c'), ('disabled', BTN_ACTIVE)])
        self.root.option_add('*TCombobox*Listbox.background', BTN)
        self.root.option_add('*TCombobox*Listbox.foreground', FG)
        self.root.option_add('*TCombobox*Listbox.selectBackground', ACCENT)
        self.root.option_add('*Font', ('TkDefaultFont', 11))

    def _label(self, parent, text='', fg=FG, bg=PANEL, size=11, bold=False, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=bg,
                        font=('TkDefaultFont', size, 'bold' if bold else 'normal'), **kw)

    def _button(self, parent, text, cmd, bg=BTN, **kw):
        kw.setdefault('pady', 8)
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=FG, activebackground=BTN_ACTIVE,
                         activeforeground=FG, disabledforeground=SUB, relief='flat', bd=0,
                         highlightthickness=0, padx=10, cursor='hand2', **kw)

    def _scroll_page(self, page):
        """Makes the page vertically scrollable and returns the frame to put the content in.
        When the content fits the screen (monitor height), everything is visible as before and no scrollbar appears.
        Only when it does not fit does a scrollbar appear on the right (a larger window shows more)."""
        cv = tk.Canvas(page, bg=BG, highlightthickness=0, bd=0, yscrollincrement=30, height=1)
        sb = tk.Scrollbar(page, orient='vertical', command=cv.yview, bg=BTN, troughcolor=BG, bd=0, highlightthickness=0)
        inner = tk.Frame(cv, bg=BG)
        win = cv.create_window((0, 0), window=inner, anchor='nw')
        cv.configure(yscrollcommand=sb.set)
        cv.pack(side='left', fill='both', expand=True)
        shown = [False]

        def on_inner(_e=None):
            h = inner.winfo_reqheight()
            cv.configure(scrollregion=(0, 0, 1, h))
            # 画面の高さから、見出し・タブ・状態表示・タスクバーなどの分を引いた範囲まで、ウィンドウを伸ばす
            cv.configure(height=min(h, max(280, cv.winfo_screenheight() - 330)))
            # 内容が後から伸びて、見える範囲がすでに上限のときは、見える範囲の大きさが変わらず on_cv が呼ばれない。
            # (予約が増えて説明文の行が増えたときなど)スクロールバーが出ないまま下が切れてしまうので、ここでも見直す
            cv.after_idle(update_sb)

        def update_sb():
            need = inner.winfo_reqheight() > cv.winfo_height() + 1
            if need and not shown[0]:
                sb.pack(side='right', fill='y', before=cv)
                shown[0] = True
            elif not need and shown[0]:
                sb.pack_forget()
                shown[0] = False
                cv.yview_moveto(0)

        def on_cv(e):
            cv.itemconfigure(win, width=e.width)
            update_sb()
        inner.bind('<Configure>', on_inner)
        cv.bind('<Configure>', on_cv)
        cv._qji_need_scroll = lambda: shown[0]
        page._qji_canvas = cv
        return inner

    def _bind_page_wheel(self, page):
        """On a scrollable page, uses the mouse wheel to scroll the page up and down (even over inner widgets).
        Lists (Listbox) and text fields keep their own scrolling. A dropdown moves the page only when it can be scrolled
        (so that the wheel does not change the selection by accident). Sliders work as before."""
        cv = getattr(page, '_qji_canvas', None)
        if cv is None:
            return

        def wheel(e):
            if not cv._qji_need_scroll():
                return None                      # 収まっているときは、何も変えない
            d = -1 if (getattr(e, 'num', 0) == 4 or getattr(e, 'delta', 0) > 0) else 1
            cv.yview_scroll(d * 2, 'units')
            return 'break'

        def walk(w):
            if isinstance(w, (tk.Listbox, tk.Text, tk.Scale, ttk.Scale)):
                return
            if isinstance(w, tk.Canvas) and w is not cv:
                return                           # ジャケット一覧など、自分でホイールを使う Canvas
            if not getattr(w, '_qji_wheel', False):
                for ev in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                    w.bind(ev, wheel, add='+')
                w._qji_wheel = True
            for c in w.winfo_children():
                walk(c)
        walk(cv)

    def _frame(self, title, parent=None):
        f = tk.LabelFrame(parent or self.root, text=f' {title} ', bg=PANEL, fg=SUB, bd=1, relief='solid',
                          highlightthickness=0, padx=12, pady=10, font=('TkDefaultFont', 10))
        f.pack(fill='x', padx=12, pady=(0, 10))
        return f

    def _build(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill='x', padx=12, pady=(10, 8))
        self._label(head, 'QjiDSP Control', bg=BG, size=15, bold=True).pack(side='left')
        self.conn_lbl = self._label(head, '', bg=BG, fg=SUB)
        self.conn_lbl.pack(side='right')
        self.topmost_chk = tk.Checkbutton(head, text='📌 Always on top', variable=self.topmost_var, command=self._toggle_topmost,
                                          bg=BG, fg=SUB, selectcolor=BTN, activebackground=BG, activeforeground=FG,
                                          highlightthickness=0, bd=0, cursor='hand2', takefocus=0, font=('TkDefaultFont', 10))
        self.topmost_chk.pack(side='right', padx=(0, 14))
        # Qjiを終了する(接続中だけ表示)。終了してもこのアプリは開いたまま、「① 起動」からまた始められる
        self.quit_btn = self._button(head, '■ Quit Qji', self.on_quit_qji, pady=2)
        self.quit_requested = False
        self.quit_ts = 0.0

        # ---- ① 起動 ----
        self.launch_frame = self._frame('① Start')
        lf = self.launch_frame
        self.mode_var = tk.StringVar(value=self.settings.get('mode', 'dsp'))
        row = tk.Frame(lf, bg=PANEL)
        row.pack(fill='x')
        self.rb_dsp = tk.Radiobutton(row, text='DSP mode (3D sound field)', variable=self.mode_var, value='dsp',
                                     command=self.refresh_launch_options, bg=PANEL, fg=FG,
                                     selectcolor=BTN, activebackground=PANEL, activeforeground=FG,
                                     highlightthickness=0)
        self.rb_dsp.pack(side='left', padx=(0, 18))
        self.rb_norm = tk.Radiobutton(row, text='No DSP (normal output)', variable=self.mode_var, value='normal',
                                      command=self.refresh_launch_options, bg=PANEL, fg=FG,
                                      selectcolor=BTN, activebackground=PANEL, activeforeground=FG,
                                      highlightthickness=0)
        self.rb_norm.pack(side='left')

        grid = tk.Frame(lf, bg=PANEL)
        grid.pack(fill='x', pady=(8, 2))
        grid.columnconfigure(1, weight=1)
        self._label(grid, 'Initial venue').grid(row=0, column=0, sticky='w', pady=3)
        self.venue_cb = ttk.Combobox(grid, state='readonly', width=34)
        self.venue_cb.grid(row=0, column=1, sticky='ew', padx=(10, 0), pady=3)
        self._label(grid, 'Output DAC').grid(row=1, column=0, sticky='w', pady=3)
        dacrow = tk.Frame(grid, bg=PANEL)
        dacrow.grid(row=1, column=1, sticky='ew', padx=(10, 0), pady=3)
        dacrow.columnconfigure(0, weight=1)
        self.dac_cb = ttk.Combobox(dacrow, state='readonly', width=34)
        self.dac_cb.grid(row=0, column=0, sticky='ew')
        self.dac_refresh = self._button(dacrow, 'Refresh', self._load_dacs_async, pady=3)
        self.dac_refresh.grid(row=0, column=1, padx=(6, 0))
        self._label(grid, 'Output device').grid(row=2, column=0, sticky='w', pady=3)
        self.dev_cb = ttk.Combobox(grid, state='readonly', width=34)
        self.dev_cb.grid(row=2, column=1, sticky='ew', padx=(10, 0), pady=3)

        self.voice_var = tk.BooleanVar(value=bool(self.settings.get('voice', False)))
        self.voice_chk = tk.Checkbutton(lf, text='Use voice recognition (you will be asked in the terminal at startup)',
                                        variable=self.voice_var, bg=PANEL, fg=FG, selectcolor=BTN,
                                        activebackground=PANEL, activeforeground=FG, highlightthickness=0)
        self.voice_chk.pack(anchor='w', pady=(4, 2))

        self.warn_lbl = self._label(lf, '', fg=AMBER, size=10, wraplength=520, justify='left')
        self.warn_lbl.pack(anchor='w')

        prow = tk.Frame(lf, bg=PANEL)
        prow.pack(fill='x', pady=(4, 6))
        self.path_lbl = self._label(prow, '', fg=SUB, size=9, anchor='w')
        self.path_lbl.pack(side='left', fill='x', expand=True)
        self.path_btn = self._button(prow, 'Choose a location…', self.choose_qji, pady=2)
        self.path_btn.pack(side='right')

        self.launch_btn = self._button(lf, '▶  Start Qji', self.on_launch, bg=ACCENT)
        self.launch_btn.pack(fill='x')

        # ---- ② 操作 ----
        self.nb = ttk.Notebook(self.root)   # 接続したときだけ表示する(6つのタブ)
        self._pg = []
        for _t in ('Sources', 'Cover-art selection', 'Radio', 'Controls', 'DSP sound field', 'Save & memory'):
            _p = tk.Frame(self.nb, bg=BG)
            self.nb.add(_p, text=_t)
            self._pg.append(_p)
        # 内容が画面に収まらないとき(小さい画面)に、下のボタンまでスクロールで届くよう、各タブをスクロールできるページにする。
        # 収まるときは、これまでどおり全部が見えて、スクロールバーは出ない
        self._build_sources(self._scroll_page(self._pg[0]))
        self._build_jacket(self._scroll_page(self._pg[1]))
        self._build_radio(self._scroll_page(self._pg[2]))
        self.ctl_frame = self._frame('Controls', self._scroll_page(self._pg[3]))   # 項目が多いので、画面に収まらないときはスクロールできる
        cf = self.ctl_frame
        top = tk.Frame(cf, bg=PANEL)
        top.pack(fill='x', pady=(0, 8))
        jf = tk.Frame(top, width=JACKET_PX, height=JACKET_PX, bg=BTN)
        jf.pack_propagate(False)
        jf.pack(side='left')
        self.jacket_lbl = tk.Label(jf, text='♪', fg=SUB, bg=BTN, font=('TkDefaultFont', 28))
        self.jacket_lbl.pack(fill='both', expand=True)
        info = tk.Frame(top, bg=PANEL)
        info.pack(side='left', fill='both', expand=True, padx=(14, 0))
        self.title_lbl = self._label(info, '—', size=14, bold=True, anchor='w', justify='left', wraplength=340)
        self.title_lbl.pack(fill='x', anchor='n')
        self.sub_lbl = self._label(info, '', fg=SUB, anchor='w', justify='left', wraplength=340)
        self.sub_lbl.pack(fill='x', anchor='n', pady=(4, 0))
        self.album_lbl = self._label(info, '', fg=SUB, size=10, anchor='w', justify='left', wraplength=340)
        self.album_lbl.pack(fill='x', anchor='n', pady=(4, 0))

        # 出力カード(端末の [X]「DSP出力デバイスの再認識」と同じ働き): DACをつなぎ直したあとに掴み直す
        self._label(cf, 'Output card (DAC)', fg=SUB, size=10).pack(anchor='w')
        orow = tk.Frame(cf, bg=PANEL)
        orow.pack(fill='x', pady=(2, 2))
        orow.columnconfigure(0, weight=1)
        self.dac_sel = ttk.Combobox(orow, state='disabled', width=34)
        self.dac_sel.grid(row=0, column=0, sticky='ew', padx=(3, 0))
        self.dac_list_btn = self._button(orow, 'Refresh', self._dac_fetch, pady=3)
        self.dac_list_btn.grid(row=0, column=1, padx=(6, 3))
        self.dac_btn = self._button(cf, '🔄  Re-select the output card (restart DSP on the chosen card)', self.on_dac, pady=6)
        self.dac_btn.pack(fill='x', padx=3, pady=(2, 2))
        self.dac_lbl = self._label(cf, '—', size=10, anchor='w', justify='left', wraplength=520)
        self.dac_lbl.pack(fill='x', padx=3)
        self.dac_note = self._label(cf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.dac_note.pack(fill='x', padx=3, pady=(0, 8))

        self._label(cf, 'Venue', fg=SUB, size=10).pack(anchor='w')
        vg = tk.Frame(cf, bg=PANEL)
        vg.pack(fill='x', pady=(2, 4))
        self.venue_btns = {}
        for n in range(1, 9):
            b = self._button(vg, f'V{n}\n{VENUE_NAMES[n]}', lambda n=n: self.on_venue(n), width=12)
            b.grid(row=(n - 1) // 4, column=(n - 1) % 4, sticky='nsew', padx=3, pady=3)
            b.bind('<Enter>', lambda e, n=n: self._set_hover(n))
            b.bind('<Leave>', lambda e: self._set_hover(None))
            self.venue_btns[n] = b
        for c in range(4):
            vg.columnconfigure(c, weight=1, uniform='v')
        self.desc_lbl = self._label(cf, '', fg=SUB, size=10, anchor='w', justify='left', wraplength=520)
        self.desc_lbl.pack(fill='x', padx=3, pady=(0, 6))
        self.bypass_btn = self._button(cf, 'DSP bypass (pass-through)', self.on_bypass)
        self.bypass_btn.pack(fill='x', padx=3, pady=(0, 8))

        self._label(cf, 'Filter', fg=SUB, size=10).pack(anchor='w')
        self.filter_cb = ttk.Combobox(cf, state='disabled', height=12)
        self.filter_cb.pack(fill='x', padx=3, pady=(2, 2))
        self.filter_cb.bind('<<ComboboxSelected>>', self.on_filter)
        self.filter_note = self._label(cf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.filter_note.pack(fill='x', padx=3, pady=(0, 8))

        self.vol_head = self._label(cf, 'Quick volume trim (attenuation)', fg=SUB, size=10, anchor='w')
        self.vol_head.pack(fill='x')
        vrow = tk.Frame(cf, bg=PANEL)
        vrow.pack(fill='x')
        self.vol_var = tk.DoubleVar(value=0.0)
        self.vol_scale = tk.Scale(vrow, from_=-30.0, to=0.0, resolution=0.5, orient='horizontal',
                                  variable=self.vol_var, showvalue=False, bg=PANEL, fg=FG, troughcolor=BTN,
                                  highlightthickness=0, bd=0, activebackground=ACCENT,
                                  command=self._on_vol_move)
        self.vol_scale.pack(side='left', fill='x', expand=True)
        self.vol_scale.bind('<ButtonPress-1>', lambda e: setattr(self, 'dragging', True))
        self.vol_scale.bind('<ButtonRelease-1>', self._on_vol_release)
        self.vol_lbl = self._label(vrow, '0.0 dB', width=8, anchor='e')
        self.vol_lbl.pack(side='right')
        self.vol_note = self._label(cf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.vol_note.pack(fill='x', pady=(0, 8))

        trow = tk.Frame(cf, bg=PANEL)
        trow.pack(fill='x')
        self.next_btn = self._button(trow, '⏭  Next track', lambda: self.send_cmd('next'))
        self.next_btn.pack(side='left', fill='x', expand=True, padx=(0, 4))
        self.stop_btn = self._button(trow, '■  Stop', lambda: self.send_cmd('stop'))
        self.stop_btn.pack(side='left', fill='x', expand=True, padx=(4, 0))
        # AirPlay・DLNA の受信中は「次の曲へ」「停止」を押せなくする(押すと受信が途切れる/終わるため)。その説明(受信中だけ出す)
        self.recv_note = self._label(cf, 'While receiving AirPlay / DLNA, control the tracks (next / stop) from the sending device (iPhone, Mac, BubbleUPnP, etc.).\n'
                                         'To stop receiving, press "Stop playback and return to the menu" on the "Sources" tab.',
                                     fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self._recv_note_shown = False
        self.folder_btn = self._button(cf, '📁  Play the folder of the current track (then return to the original playback)', self.on_folder_mode)
        self.folder_btn.pack(fill='x', pady=(6, 0))
        # ジャケット再表示(端末の [i] キーと同じ): 画像をEsc/qで消したあと、ここから出し直す
        self.cover_btn = self._button(cf, '🖼  Show cover art (close it with Esc or q)', lambda: self.send_cmd('jacket_show'))
        self.cover_btn.pack(fill='x', pady=(6, 0), before=self.folder_btn)
        # Qobuz画面のときだけ出す部品(普段は隠す): 前の曲へ / ブラウザー画面を開く / Qobuzを終了してメニューへ
        self.prev_btn = self._button(trow, '⏮  Previous track', lambda: self.send_cmd('prev'))
        self.qobuz_row = tk.Frame(cf, bg=PANEL)
        self.qobuz_browser_btn = self._button(self.qobuz_row, '🌐  Open the Qobuz browser page', lambda: self.send_cmd('qobuz_browser'))
        self.qobuz_browser_btn.pack(side='left', fill='x', expand=True, padx=(0, 4))
        self.qobuz_leave_btn = self._button(self.qobuz_row, 'Leave Qobuz and return to the menu', self.on_to_menu)
        self.qobuz_leave_btn.pack(side='left', fill='x', expand=True, padx=(4, 0))
        self.qobuz_note = self._label(cf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self._qobuz_shown = False
        self._make_gapless(cf, 'ctl')
        self._bind_page_wheel(self._pg[3])      # マウスホイールで、このページを上下にスクロール

        # ---- ③ DSP音場調整([e]) ----
        self.field_frame = self._frame('DSP sound field ([e])', self._scroll_page(self._pg[4]))
        ff = self.field_frame
        self.field_head = self._label(ff, '', size=11, bold=True, anchor='w', justify='left', wraplength=520)
        self.field_head.pack(fill='x')
        frow = tk.Frame(ff, bg=PANEL)
        frow.pack(fill='x', pady=(8, 2))
        frow.columnconfigure(1, weight=1)
        self._label(frow, 'Preset').grid(row=0, column=0, sticky='w')
        self.field_cb = ttk.Combobox(frow, state='readonly', height=14)
        self.field_cb.grid(row=0, column=1, sticky='ew', padx=(10, 0))
        self.field_cb.bind('<<ComboboxSelected>>', self.on_field_scene)
        lrow = tk.Frame(ff, bg=PANEL)
        lrow.pack(fill='x', pady=(6, 2))
        self._label(lrow, 'Strength').pack(side='left')
        self.level_var = tk.IntVar(value=2)
        self.level_rbs = []
        for v, nm in ((1, 'Weak'), (2, 'Medium'), (3, 'Strong')):
            rb = tk.Radiobutton(lrow, text=nm, variable=self.level_var, value=v, command=self.on_field_level,
                                bg=PANEL, fg=FG, selectcolor=BTN, activebackground=PANEL,
                                activeforeground=FG, disabledforeground=SUB, highlightthickness=0)
            rb.pack(side='left', padx=(12, 0))
            self.level_rbs.append(rb)
        crow = tk.Frame(ff, bg=PANEL)
        crow.pack(fill='x', pady=(2, 4))
        self.flutter_var, self.loud_var, self.sioff_var = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        self.field_chks = []
        for var, text, key in ((self.flutter_var, 'Wobble', 'flutter'), (self.loud_var, 'Volume-link', 'loud'),
                               (self.sioff_var, 'No SI EQ', 'si_off')):
            c = tk.Checkbutton(crow, text=text, variable=var, command=lambda k=key, v=var: self.send_field(**{k: bool(v.get())}),
                               bg=PANEL, fg=FG, selectcolor=BTN, activebackground=PANEL, activeforeground=FG,
                               disabledforeground=SUB, highlightthickness=0)
            c.pack(side='left', padx=(0, 16))
            self.field_chks.append((key, c))
        self.field_reset_btn = self._button(crow, 'Reset to default', lambda: self.send_field(_reset=True), pady=3)
        self.field_reset_btn.pack(side='right')
        self.field_note = self._label(ff, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.field_note.pack(fill='x')

        # ---- ④ 保存と記憶 ----
        self.save_frame = self._frame('Save & memory', self._scroll_page(self._pg[5]))
        sf = self.save_frame
        self._label(sf, 'Track profile ([s])', size=11, bold=True, anchor='w').pack(fill='x')
        prow = tk.Frame(sf, bg=PANEL)
        prow.pack(fill='x', pady=(2, 10))
        self._label(prow, 'Saves all current settings (filter, input gain, output gain, SI, etc.)\nfor this track / album.', fg=SUB,
                    size=10, anchor='w', justify='left').pack(side='left', fill='x', expand=True)
        self.profile_btn = self._button(prow, 'Save…', self.on_profile_save, pady=6)
        self.profile_btn.pack(side='right')
        self._label(sf, 'Memory of the DSP sound field ([e]->[m])', size=11, bold=True, anchor='w').pack(fill='x')
        self.mem_lbl = self._label(sf, '', fg=SUB, size=10, anchor='w', justify='left', wraplength=520)
        self.mem_lbl.pack(fill='x', pady=(2, 6))
        mg = tk.Frame(sf, bg=PANEL)
        mg.pack(fill='x')
        self.mem_btns = {}
        for i, (op, text) in enumerate((('save_track', 'Remember for this track'), ('save_album', 'Remember for the album'),
                                        ('forget_track', 'Forget this track'),
                                        ('forget_album', 'Forget the album'))):
            b = self._button(mg, text, lambda op=op: self.on_field_memory(op), pady=6)
            b.grid(row=i // 2, column=i % 2, sticky='nsew', padx=3, pady=3)
            self.mem_btns[op] = b
        mg.columnconfigure(0, weight=1, uniform='m')
        mg.columnconfigure(1, weight=1, uniform='m')
        # AirPlay 音場メモリー([m]) — 名前を付けた音場設定の保存/呼び出し/削除
        self._label(sf, 'AirPlay sound-field memory ([m])', size=11, bold=True, anchor='w').pack(fill='x', pady=(12, 0))
        self.apf_cur = self._label(sf, '', fg=SUB, size=10, anchor='w', justify='left', wraplength=520)
        self.apf_cur.pack(fill='x', pady=(2, 4))
        lbf = tk.Frame(sf, bg=PANEL)
        lbf.pack(fill='x')
        self.apf_list = tk.Listbox(lbf, height=5, bg=BTN, fg=FG, selectbackground=ACCENT, selectforeground=FG,
                                   activestyle='none', highlightthickness=0, bd=0, exportselection=False,
                                   font=('TkDefaultFont', 10))
        sb = tk.Scrollbar(lbf, command=self.apf_list.yview, bg=BTN, troughcolor=PANEL, bd=0, highlightthickness=0)
        self.apf_list.config(yscrollcommand=sb.set)
        self.apf_list.pack(side='left', fill='x', expand=True)
        sb.pack(side='right', fill='y')
        self.apf_list.bind('<<ListboxSelect>>', lambda e: self._apply_airplay((self.state or {}).get('airplay')))
        self.apf_list.bind('<Double-Button-1>', lambda e: self.root.after(50, self.on_apf_recall))
        arow = tk.Frame(sf, bg=PANEL)
        arow.pack(fill='x', pady=(6, 0))
        self.apf_btns = {}
        for key, text, cmd in (('save', 'Save current settings…', self.on_apf_save), ('recall', 'Recall', self.on_apf_recall),
                               ('delete', 'Delete', self.on_apf_delete)):
            b = self._button(arow, text, cmd, pady=6)
            b.pack(side='left', expand=True, fill='x', padx=3)
            self.apf_btns[key] = b
        self.apf_note = self._label(sf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.apf_note.pack(fill='x', pady=(4, 0))
        self.save_note = self._label(sf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.save_note.pack(fill='x', pady=(4, 0))

        self.status_lbl = self._label(self.root, '', bg=BG, fg=SUB, size=10, anchor='w', justify='left',
                                      wraplength=540)
        self.status_lbl.pack(fill='x', padx=14, pady=(0, 10))
        for _i in (0, 1, 2, 4, 5):             # ほかのタブも、ホイールでページをスクロール(すべての部品を作り終えてから)
            self._bind_page_wheel(self._pg[_i])
        self.apply_state(None)

    # ---------- 起動まわり ----------
    def _load_dacs_async(self):
        if not self.qji_path:
            return
        self.dac_refresh.config(state='disabled')
        self.dac_cb.config(values=['Loading…'])
        self.dac_cb.set('Loading…')

        def work():
            self.q.put(('dacs', list_dacs(self.qji_path)))
        threading.Thread(target=work, daemon=True).start()

    def _fill_dacs(self, dacs):
        self.dacs = dacs
        vals = [BLANK_CHOICE] + [f"{d['device']}   {plain(d['name'])}" for d in dacs]
        self.dac_cb.config(values=vals)
        want = self.settings.get('dac')
        idx = 0
        devs = [d['device'] for d in dacs]
        if want in devs:
            idx = devs.index(want) + 1
        elif 'plughw:2,0' in devs:
            idx = devs.index('plughw:2,0') + 1
        elif devs:
            idx = 1
        self.dac_cb.current(idx)
        self.dac_refresh.config(state='normal' if not self.connected else 'disabled')

    def refresh_launch_options(self):
        """Enables / disables the startup widgets, and shows the notes"""
        cards, loop = list_alsa_cards()
        # 音場
        vals = [f'V{n}  {VENUE_NAMES[n]}' + ('' if venue_available(n) else '   (not installed)') for n in range(1, 9)]
        cur = self.venue_cb.current()
        self.venue_cb.config(values=vals)
        if cur < 0:
            saved = int(self.settings.get('venue', 0) or 0)
            avail = [n for n in range(1, 9) if venue_available(n)]
            if START_VENUE in avail:          # V8に固定(前回V1で起動していても、まっさらな環境でも、同じ初期選択になる)
                pick = START_VENUE
            else:                             # V8が未導入の環境だけ、前回の選択 → 最初の導入済み
                pick = saved if saved in avail else (avail[0] if avail else 1)
            cur = pick - 1
        self.venue_cb.current(cur)
        # 通常出力のデバイス
        devs = [(h, n) for h, n in cards if h in ALLOWED_DEVICES]
        self._dev_values = [h for h, _ in devs]
        self.dev_cb.config(values=[BLANK_CHOICE] + [f'{h}   {n}' for h, n in devs])
        if self.dev_cb.current() < 0:
            want = self.settings.get('device')
            self.dev_cb.current(self._dev_values.index(want) + 1 if want in self._dev_values else 0)

        dsp = self.mode_var.get() == 'dsp'
        locked = self.connected
        self.venue_cb.config(state='disabled' if (locked or not dsp) else 'readonly')
        self.dac_cb.config(state='disabled' if (locked or not dsp) else 'readonly')
        self.dev_cb.config(state='disabled' if (locked or dsp) else 'readonly')
        for w in (self.rb_dsp, self.rb_norm, self.voice_chk, self.path_btn):
            w.config(state='disabled' if locked else 'normal')
        self.dac_refresh.config(state='disabled' if (locked or not dsp or not self.qji_path) else 'normal')

        warn = []
        if dsp and not loop:
            warn.append('ALSA Loopback was not found. To use DSP mode, Loopback must be set up.')
        if not self.qji_path:
            warn.append('qji.py was not found. Specify it with "Choose a location…".')
        if not build_terminal_command(['true']):
            warn.append('No terminal was found (xfce4-terminal / gnome-terminal / konsole / xterm, etc.).')
        self.warn_lbl.config(text='\n'.join(warn))
        self.path_lbl.config(text=f'qji.py: {self.qji_path}' if self.qji_path else 'qji.py: (not specified)')
        self.launch_btn.config(state='disabled' if (locked or not self.qji_path) else 'normal')

    def on_quit_qji(self):
        if not self.connected:
            return
        if not messagebox.askokcancel(APP_TITLE, 'This quits Qji (on the terminal side). Playback stops too.\n\n'
                                                 'This control app stays open. To use it again,\n'
                                                 'press "▶ Start Qji" under "① Start".\n\nQuit Qji?'):
            return
        self.quit_requested = True
        self.quit_ts = time.time()
        self.send_cmd('quit')

    def _apply_topmost(self):
        """ウィンドウを最前面にする/戻す。ウィンドウマネージャーが対応していない環境では、何も起きない(エラーにしない)"""
        try:
            self.root.attributes('-topmost', bool(self.topmost_var.get()))
        except Exception:
            pass

    def _toggle_topmost(self):
        self._apply_topmost()
        self.settings['topmost'] = bool(self.topmost_var.get())
        save_settings(self.settings)
        self.set_status('Always on top: on.' if self.topmost_var.get() else 'Always on top: off (other windows can cover this window).')

    def choose_qji(self):
        p = filedialog.askopenfilename(title='Choose qji.py', filetypes=[('Python', '*.py')])
        if p:
            self.qji_path = p
            self.settings['qji_path'] = p
            save_settings(self.settings)
            self.refresh_launch_options()
            self._load_dacs_async()

    def on_launch(self):
        if self.connected:
            messagebox.showinfo(APP_TITLE, 'Qji is already running.')
            return
        info = read_info()
        if info:
            # 接続情報が残っていて、その番号のプロセスが生きている。本当に Qji が応答するかを確かめる(残っているだけなら、起動してよい)
            try:
                QjiClient(info).request('GET', '/api/state', timeout=2)
                alive = True
            except Exception:
                alive = False
            if alive:
                messagebox.showinfo(APP_TITLE, 'Qji is already running.\n(It may take a few seconds to connect.)')
                return
            if not pid_is_qji(info.get('pid')):
                pass      # 応答がなく、その番号は Qji ではない別のプログラム: 接続情報が残っていただけ。そのまま起動する
            elif time.time() < self.launching_until or time.time() - float(info.get('started') or 0) < 90:
                messagebox.showinfo(APP_TITLE, 'Qji is starting. Please wait until the terminal display has progressed.')
                return
            elif not messagebox.askyesno(APP_TITLE, f"A process that looks like Qji (PID {info.get('pid')}) is still there, but it is not responding.\n"
                                                    'If Qji is shown in a terminal, quit it with [q] or similar.\n\n'
                                                    'Start a new Qji anyway? (The remaining process will not be terminated.)'):
                return
        mode = self.mode_var.get()
        venue = self.venue_cb.current() + 1
        dac = None
        di = self.dac_cb.current()
        if mode == 'dsp':
            if not venue_available(venue):
                messagebox.showwarning(APP_TITLE, f'V{venue} cannot be started because the required files were not found.\n'
                                                  'Install them with the QjiDSP installer, or choose another venue.')
                return
            if 1 <= di <= len(self.dacs):
                dac = self.dacs[di - 1]['device']
        device = None
        vi = self.dev_cb.current()
        if mode != 'dsp' and 1 <= vi <= len(self._dev_values):
            device = self._dev_values[vi - 1]
        argv = build_qji_argv(self.qji_path, mode, venue, dac, device, self.voice_var.get())
        cmd = build_terminal_command(argv)
        if not cmd:
            messagebox.showerror(APP_TITLE, 'No terminal was found.\nPlease install xfce4-terminal or similar.')
            return
        child_env = None
        if not os.path.exists(os.path.expanduser('~/music_mood_db.json')):
            # 音楽ライブラリー未作成: ローカル音源は使えないが、ラジオ・Qobuz・AirPlay・DLNAなどは使える
            if not messagebox.askyesno(APP_TITLE,
                    'The music library (database) has not been created yet.\n\n'
                    'Playing local music needs "Build Music Library" from the main Qji installation.\n'
                    'Radio, Qobuz, AirPlay, DLNA and so on can still be used as they are.\n\n'
                    'Start Qji anyway?'):
                return
            child_env = dict(os.environ, QJI_NO_LIBRARY_OK='1')
        try:
            subprocess.Popen(cmd, cwd=os.path.dirname(os.path.abspath(self.qji_path)), start_new_session=True, env=child_env)
        except Exception as e:
            messagebox.showerror(APP_TITLE, f'Could not start:\n{e}')
            return
        self.settings.update(mode=mode, venue=venue, dac=dac, device=device, voice=self.voice_var.get(),
                             qji_path=self.qji_path)
        save_settings(self.settings)
        self.launching_until = time.time() + 180
        self.set_status('Starting Qji. Please wait until the terminal display has progressed…')

    # ---------- 表示の補助 ----------
    def _set_hover(self, n):
        self.hover = n
        self._update_desc()

    def _update_desc(self):
        n = self.hover
        if n is None:
            v = (self.state or {}).get('venue')
            if v == '0':
                self.desc_lbl.config(text='Now: DSP bypass — pass-through sound that does not go through DSP.')
                return
            n = int(v) if v and v.isdigit() else None
            if n is None or n not in VENUE_NAMES:
                self.desc_lbl.config(text='')
                return
            self.desc_lbl.config(text=f'Now: V{n} {VENUE_NAMES[n]} — {VENUE_DESC[n]}')
        else:
            self.desc_lbl.config(text=f'V{n} {VENUE_NAMES[n]} — {VENUE_DESC[n]}')

    def _load_jacket_async(self, info, recheck=False):
        def fetch():
            png = None
            for _ in range(3):   # 書き込み途中などで失敗したときは、少し待って取り直す
                try:
                    png = make_jacket_png(QjiClient(info).fetch_bytes('/jacket'))
                    if png:
                        break
                except Exception:
                    pass
                time.sleep(1.2)
            return png

        def work():
            self.q.put(('jacket', fetch()))
            if recheck:   # 古いqji.py向け: 画像の更新が遅れた場合に備えて、もう一度確認する
                time.sleep(2.5)
                self.q.put(('jacket', fetch()))
        threading.Thread(target=work, daemon=True).start()

    def _show_jacket(self, png):
        img = None
        if png:
            try:
                img = tk.PhotoImage(data=png)
                big = max(img.width(), img.height())
                if big > JACKET_PX:   # Pillow が無い場合の保険(PNG/GIFを整数倍で縮小)
                    k = -(-big // JACKET_PX)
                    img = img.subsample(k, k)
            except Exception:
                img = None
        self.jacket_img = img   # 参照を保持しないと画像が消える
        if img:
            self.jacket_lbl.config(image=img, text='')
        else:
            self.jacket_lbl.config(image='', text='♪')

    # ---------- DSP音場調整([e]) ----------
    def _apply_field(self, fd):
        """Reflects the contents of the field included in the state (or an operation response) in the section ③"""
        widgets = [self.field_cb, self.field_reset_btn] + self.level_rbs + [c for _, c in self.field_chks]
        if not fd or not fd.get('available'):
            self.field_head.config(text='DSP sound field is not available (qji_field_ctl.py was not found)')
            self.field_note.config(text='')
            for w in widgets:
                w.config(state='disabled')
            return
        keys = [x['key'] for x in fd['scenes']]
        if keys != self.field_keys:
            self.field_keys = keys
            self.field_cb.config(values=['(none)'] + [plain(x['label']) for x in fd['scenes']])
        scene = fd.get('scene')
        want = 0 if not scene else (keys.index(scene) + 1 if scene in keys else 0)
        if self.field_cb.current() != want:
            self.field_cb.current(want)
        self.field_head.config(text=f"Now: {fd.get('label', '')}"
                               + (f"   [{fd['source_label']}]" if fd.get('source_label') else ''))
        if scene:
            self.level_var.set(fd.get('level', 2))
        else:
            self.level_var.set(self.pref_level)
        self.field_cb.config(state='readonly')
        self.field_reset_btn.config(state='normal')
        for rb in self.level_rbs:
            rb.config(state='normal' if scene else 'disabled')
        link = bool(fd.get('wobble_link'))
        for key, c in self.field_chks:
            c.config(state='normal' if (link or key == 'si_off') else 'disabled')
        self.flutter_var.set(bool(fd.get('flutter')))
        self.loud_var.set(bool(fd.get('loud')))
        self.sioff_var.set(bool(fd.get('si_off')))
        notes = []
        if not fd.get('wobble_effective'):
            notes.append('Wobble and volume-linking only work on V7/V8.')
        if (self.state or {}).get('venue') == '7' and scene:
            notes.append('On V7, instrument / vocal presets are mainly EQ (no reverb is added).')
        notes.append('The instrument / vocal EQ part is applied from the next track.')
        self.field_note.config(text='\n'.join(notes))

    def on_field_scene(self, _e=None):
        i = self.field_cb.current()
        if i <= 0 or i > len(self.field_keys):
            self.send_field(scene=None)
        else:
            self.send_field(scene=self.field_keys[i - 1], level=self.pref_level)

    def on_field_level(self):
        self.pref_level = int(self.level_var.get())
        self.send_field(level=self.pref_level)

    def send_field(self, **kw):
        info = read_info()
        if not info:
            self.set_status('Cannot connect to Qji.')
            return
        action = 'field_reset' if kw.pop('_reset', False) else 'field_set'

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action=action, **kw), timeout=10)
                self.q.put(('field_done', r))
            except Exception as e:
                self.q.put(('field_err', str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _field_message(self, r):
        res = r.get('result')
        if res == 'ok':
            m = f"DSP sound field: {(r.get('field') or {}).get('label', '')}"
            return m + ('    * The EQ part is applied from the next track.' if r.get('eq_pending') else '')
        if res == 'noop':
            return 'It is already in that state.'
        return {'field_unavailable': 'DSP sound field is not available (qji_field_ctl.py was not found).',
                'not_supported': 'This item cannot be used with this setup.',
                'invalid_scene': 'Unknown preset.', 'invalid_level': 'The strength is out of range.',
                'invalid_value': 'The value is not valid.'}.get(r.get('error'), f"Failed to change the DSP sound field: {r.get('error')}")

    # ---------- フィルター([c]) ----------
    def _apply_filter(self, fd):
        if not fd:
            self.filter_cb.config(state='disabled')
            self.filter_note.config(text='')
            return
        keys = [x['key'] for x in fd['presets']]
        if keys != self.filter_keys:
            self.filter_keys = keys
            self.filter_cb.config(values=[plain(x['label']) for x in fd['presets']])
        if fd.get('preset') in keys:
            want = keys.index(fd['preset'])
            if self.filter_cb.current() != want:
                self.filter_cb.current(want)
        else:
            self.filter_cb.set(plain(fd.get('label', '')))
        can = bool(fd.get('can_change'))
        self.filter_cb.config(state='readonly' if can else 'disabled')
        self.filter_note.config(text=(
            'Changing it restarts while keeping the AirPlay connection (the sound drops out for a moment).' if fd.get('mode') == 'airplay' else
            'Changing it reconnects the radio to apply it (reconnecting takes ten-odd seconds).' if fd.get('mode') == 'radio' else
            'Changing it restarts the track from the beginning. On Qobuz it becomes a manual choice, and the per-album automatic detection stops from then on.' if fd.get('mode') == 'qobuz' else
            'Changing it restarts the track from the beginning.') if can else
            'On Qobuz it can be changed only while a track is playing.' if fd.get('mode') == 'qobuz' else
            'It can be changed only while a local track, AirPlay, radio or Qobuz is playing (for DLNA etc., use the [c] key in Qji).')

    def on_filter(self, _e=None):
        i = self.filter_cb.current()
        if not (0 <= i < len(self.filter_keys)):
            return
        label = self.filter_cb.get()
        key = self.filter_keys[i]
        _fmode = (self.state or {}).get('filter', {}).get('mode')
        if _fmode in ('airplay', 'radio', 'qobuz'):
            _why = ('It restarts while keeping the AirPlay connection, so the sound drops out for a moment.' if _fmode == 'airplay' else
                    'The radio is reconnected to apply it, so the sound stops during reconnecting (ten-odd seconds).' if _fmode == 'radio' else
                    'The current track restarts from the beginning (a Qobuz track cannot be remembered for the album).\n'
                    'The filter becomes a manual choice, and the per-album automatic detection stops from then on.')
            if not messagebox.askokcancel(APP_TITLE, f'Change the filter to "{label}".\n{_why}\nContinue?'):
                self._apply_filter((self.state or {}).get('filter'))
                return
            info = read_info()
            if not info:
                self.set_status('Cannot connect to Qji.')
                return

            def work_ap():
                try:
                    r = QjiClient(info).request('POST', '/cmd', {'action': 'filter_preset', 'preset': key}, timeout=15)
                    self.q.put(('filter_done', r))
                except Exception as e:
                    self.q.put(('filter_err', str(e)))
            threading.Thread(target=work_ap, daemon=True).start()
            return
        sticky = key in ((self.state or {}).get('filter', {}).get('sticky') or
                         ('bypass', 'calm', 'deep', 'spatial', 'vinyl_emotion', 'radio'))
        if sticky:
            msg = (f'Change the filter to "{label}" and restart the track from the beginning.\n'
                   'This filter is kept until you change it again.\n\n'
                   'Remember it for this album too?\n'
                   '  Yes: remember    No: do not remember    Cancel: do not change')
        else:
            msg = (f'Change the filter to "{label}" and restart the track from the beginning.\n\n'
                   'Remember it for this album?\n'
                   '  Yes: remember (kept from then on)\n'
                   '  No: do not remember (it may revert through automatic detection when playback restarts or the next track starts)\n'
                   '  Cancel: do not change')
        ans = messagebox.askyesnocancel(APP_TITLE, msg)
        if ans is None:
            self._apply_filter((self.state or {}).get('filter'))   # 取り消し: 表示を実際の状態に戻す
            return
        info = read_info()
        if not info:
            self.set_status('Cannot connect to Qji.')
            return
        remember = bool(ans)

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', {'action': 'filter_preset', 'preset': key,
                                                             'remember': remember}, timeout=15)
                self.q.put(('filter_done', r))
            except Exception as e:
                self.q.put(('filter_err', str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _filter_message(self, r):
        res = r.get('result')
        if res == 'ok':
            m = f"Filter: {plain((r.get('filter') or {}).get('label', ''))}"
            m += ('(restarting while keeping the AirPlay connection)' if r.get('mode') == 'airplay' else
                  '(reconnecting the radio to apply it; takes ten-odd seconds)' if r.get('mode') == 'radio' else
                  '(restarting the track from the beginning)' if r.get('replayed', True) else '')
            if r.get('remember_error'):
                m += {'no_album': '    * Could not remember it (no album information).',
                      'no_db': '    * Could not remember it (music_mood_db.json was not found).',
                      'not_found': '    * Could not remember it (the track is not in the DB).'}.get(
                          r['remember_error'], f"    * Failed to remember it: {r['remember_error']}")
            elif 'remembered' in r:
                m += f"    Remembered for {r['remembered']} tracks of this album."
            return m
        if res == 'noop':
            return 'It is already that filter.'
        return {'not_local_playback': 'It can be changed only while a local track, AirPlay, radio or Qobuz (playing) is active.',
                'invalid_preset': 'Unknown filter.'}.get(r.get('error'), f"Failed to change the filter: {r.get('error')}")

    # ---------- 保存と記憶([s]・[m]) ----------
    def _apply_save(self, st):
        st = st or {}
        _f = st.get('filter') or {}
        local = (_f.get('mode') == 'local') if 'mode' in _f else bool(_f.get('can_change'))   # [s]保存はローカル再生のみ
        self.profile_btn.config(state='normal' if local else 'disabled')
        fd = st.get('field') or {}
        mem = fd.get('memory')
        if mem is None:
            for b in self.mem_btns.values():
                b.config(state='disabled')
            self.mem_lbl.config(text='')
            self.save_note.config(text='The DSP sound-field memory becomes available once you replace qji_field_ctl.py with the new version.'
                                  if fd.get('available') else 'qji_field_ctl.py was not found.')
            return
        can = bool(mem.get('can_save'))
        if can:
            self.mem_lbl.config(text=f"Memory:  this track {'yes' if mem.get('track') else 'no'}   /   "
                                     f"album \"{plain(mem.get('album_name', ''))}\" {'yes' if mem.get('album') else 'no'}")
        else:
            self.mem_lbl.config(text='')
        self.mem_btns['save_track'].config(state='normal' if can else 'disabled')
        self.mem_btns['save_album'].config(state='normal' if can else 'disabled')
        self.mem_btns['forget_track'].config(state='normal' if (can and mem.get('track')) else 'disabled')
        self.mem_btns['forget_album'].config(state='normal' if (can and mem.get('album')) else 'disabled')
        self.save_note.config(text='' if (can or local) else 'Available only while a local track is playing.')

    # ---------- AirPlay 音場メモリー([m]) ----------
    def _apply_airplay(self, ap):
        ap = ap or {}
        active = bool(ap.get('active'))
        presets = ap.get('presets') or []
        sig = tuple((p.get('name'), p.get('summary', '')) for p in presets)
        if sig != self.apf_sig:   # 一覧が変わったときだけ作り直す(選択は名前で引き継ぐ)
            keep = self._apf_selected_name()
            self.apf_sig = sig
            self.apf_names = [p.get('name') for p in presets]
            self.apf_list.delete(0, 'end')
            for p in presets:
                self.apf_list.insert('end', f"{p.get('name')}    {plain(p.get('summary', ''))}")
            if keep in self.apf_names:
                self.apf_list.selection_set(self.apf_names.index(keep))
        self.apf_cur.config(text=f"Current settings:  {plain(ap.get('current', ''))}" if active else '')
        has_sel = self._apf_selected_name() is not None
        self.apf_btns['save'].config(state='normal' if active else 'disabled')
        self.apf_btns['recall'].config(state='normal' if (active and has_sel) else 'disabled')
        self.apf_btns['delete'].config(state='normal' if (active and has_sel) else 'disabled')
        if not active:
            note = 'Available only while receiving AirPlay.'
        elif not presets:
            note = 'No settings have been saved yet. Use "Save current settings…" to save them under a name.'
        elif not has_sel:
            note = 'Choose a name from the list to enable "Recall" and "Delete" (double-click to recall).'
        else:
            note = 'Recalling restarts while keeping the AirPlay connection (the sound drops out for a moment).'
        self.apf_note.config(text=note)

    def _apf_selected_name(self):
        sel = self.apf_list.curselection()
        if sel and sel[0] < len(self.apf_names):
            return self.apf_names[sel[0]]
        return None

    def on_apf_save(self):
        name = ask_text_dialog(self.root, 'Save under a name',
                               'Save the current sound-field settings under a name (up to 30 characters).\nExamples: jazz, classical', 30)
        if name:
            self.post_cmd('airplay_preset', {'action': 'airplay_preset', 'op': 'save', 'name': name})

    def on_apf_recall(self):
        n = self._apf_selected_name()
        if n and messagebox.askokcancel(APP_TITLE, f'Recall "{n}".\nIt restarts while keeping the AirPlay connection, so '
                                                   'the sound drops out for a moment.\nContinue?'):
            self.post_cmd('airplay_preset', {'action': 'airplay_preset', 'op': 'recall', 'name': n}, timeout=30)

    def on_apf_delete(self):
        n = self._apf_selected_name()
        if n and messagebox.askokcancel(APP_TITLE, f'Delete "{n}". Continue?'):
            self.post_cmd('airplay_preset', {'action': 'airplay_preset', 'op': 'delete', 'name': n})

    def post_cmd(self, kind, payload, timeout=15):
        info = read_info()
        if not info:
            self.set_status('Cannot connect to Qji.')
            return

        def work():
            try:
                self.q.put(('gen', kind, QjiClient(info).request('POST', '/cmd', payload, timeout=timeout)))
            except Exception as e:
                self.q.put(('gen_err', kind, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def on_profile_save(self):
        self.set_status('Checking what will be saved…')
        self.post_cmd('profile_preview', {'action': 'profile_preview'})

    def on_field_memory(self, op):
        if op.startswith('forget'):
            what = 'this track' if op == 'forget_track' else 'this whole album'
            if not messagebox.askokcancel(APP_TITLE, f'Forget the DSP sound-field memory of {what}.\n'
                                                      '(From next time the automatic rules / defaults apply again)\nContinue?'):
                return
        self.post_cmd('field_memory', {'action': 'field_memory', 'op': op})

    def _on_gen(self, kind, r):
        res = r.get('result')
        err = r.get('error')
        errs = {'not_local_playback': 'Available only while a local track is playing.',
                'no_file_path': 'Could not identify the track file.', 'invalid_unit': 'The save unit is not valid.',
                'not_found': 'No matching track was found in the DB (music_mood_db.json).',
                'failed': 'Saving failed. Please check the Qji terminal display.',
                'field_memory_unavailable': 'qji_field_ctl.py is old or was not found. Please replace it with the new version.',
                'invalid_op': 'The operation is not valid.'}
        if kind == 'dac_list':
            self.dac_fetching = False
            self._on_dac_list(r)          # 先に候補を入れて取得済みにする(refresh_buttons が取り直しを始めないように)
            self.refresh_buttons()
            return
        if kind == 'profile_preview':
            if res != 'ok':
                self.set_status(errs.get(err, f'Error: {err}'))
                return
            sug = r.get('suggested')
            text = ('Save the track profile\n\n'
                    f"Track:  {r.get('title', '')}\nAlbum:  {r.get('album') or '---'}\n\n"
                    + '\n'.join('  ' + plain(x) for x in r.get('lines', []))
                    + '\n\nChoose the save unit (* = recommended from the title / genre)')
            unit = choose_dialog(self.root, APP_TITLE, text,
                                 [('This track only' + (' ★' if sug == 'track' else ''), 'track', sug == 'track'),
                                  ('Whole album' + (' ★' if sug == 'album' else ''), 'album', sug == 'album'),
                                  ('Cancel', None, False)])
            if unit is None:
                self.set_status('Saving was cancelled.')
                return
            self.post_cmd('profile_save', {'action': 'profile_save', 'unit': unit}, timeout=30)
        elif kind == 'profile_save':
            if res == 'ok':
                if r.get('unit') == 'album':
                    self.set_status(f"Saved the profile for {r.get('saved')} tracks of album \"{plain(r.get('target', ''))}\"."
                                    'It is applied automatically from the next playback.')
                else:
                    self.set_status(f"Saved the profile for \"{plain(r.get('target', ''))}\". It is applied automatically from the next playback.")
            else:
                self.set_status(errs.get(err, f'Saving failed: {err}'))
        elif kind == 'airplay_preset':
            if r.get('airplay') and self.state is not None:
                self.state['airplay'] = r['airplay']
                self._apply_airplay(r['airplay'])
            if res == 'exists':   # 同名あり: 上書きの確認
                nm = r.get('name', '')
                if messagebox.askokcancel(APP_TITLE, f'"{nm}" is already saved. Overwrite it?'):
                    self.post_cmd('airplay_preset', {'action': 'airplay_preset', 'op': 'save', 'name': nm,
                                                     'overwrite': True})
                else:
                    self.set_status('Saving was cancelled.')
            elif res == 'ok':
                nm, sm = r.get('name', ''), plain(r.get('summary', ''))
                self.set_status({'save': f'Saved as "{nm}": {sm}', 'delete': f'Deleted "{nm}".',
                                 'recall': f'Recalled "{nm}": {sm}  Restarting while keeping AirPlay.'}.get(r.get('op'), 'OK'))
            elif res == 'busy':
                self.set_status('A venue switch is in progress. Please wait a moment and try again.')
            else:
                self.set_status({'not_airplay': 'Available only while receiving AirPlay.', 'not_found': 'No setting with that name was found.',
                                 'invalid_name': 'The name is not valid.', 'save_failed': 'Saving failed.',
                                 'invalid_op': 'The operation is not valid.'}.get(err, f'Error: {err}'))
        elif kind in ('radio_list', 'radio_add', 'radio_remove'):
            self._on_radio(kind, r)
        elif kind == 'field_memory':
            if r.get('field') and self.state is not None:
                self.state['field'] = r['field']
                self._apply_save(self.state)
            if res in ('ok', 'noop'):
                self.set_status(plain(r.get('message', '')) or 'It is already in that state.')
            else:
                self.set_status(errs.get(err, f'Failed to remember: {err}'))

    # ---------- 操作 ----------
    def on_venue(self, n):
        self.send_cmd('dsp_venue', value=str(n))

    def on_bypass(self):
        self.send_cmd('dsp_bypass')

    def _dac_fetch(self):
        """Reloads the output card candidates (on "Refresh", when connected, and after a re-selection)"""
        if self.dac_fetching or not self.connected:
            return
        # 取り直したあとも、いま選んでいるカードを保てるように、先に覚えておく(「読み込み中…」に差し替えると選択が消えるため)
        self.dac_prev_key = None
        if self.dac_opts and 0 <= self.dac_sel.current() < len(self.dac_opts):
            self.dac_prev_key = self.dac_opts[self.dac_sel.current()].get('key')
        self.dac_fetching = True
        self.dac_sel.config(values=['Loading…'], state='disabled')
        self.dac_sel.set('Loading…')
        self.refresh_buttons()
        self.post_cmd('dac_list', {'action': 'dac_list'}, timeout=20)

    def _on_dac_list(self, r):
        self.dac_loaded = True       # 失敗しても自動では取り直さない(「更新」で取り直す)
        res, err = r.get('result'), r.get('error')
        prev = self.dac_prev_key
        opts = [o for o in (r.get('options') or []) if isinstance(o, dict) and o.get('key')] if res == 'ok' else []
        self.dac_opts = opts
        if res != 'ok':
            self.dac_sel.config(values=[])
            self.dac_sel.set('')
            self.set_status({'dsp_not_active': 'Qji was not started in DSP mode, so the output card cannot be changed.',
                             'scan_failed': 'Could not check the output card candidates. Please check the Qji terminal display.'
                             }.get(err, f'Could not get the output card candidates: {err or res}'))
            return
        vals = [f"{o.get('device', '')}   {plain(str(o.get('name', '')))}" + ('   <- current' if o.get('current') else '') for o in opts]
        self.dac_sel.config(values=vals)
        if not opts:
            self.dac_sel.set('')
            self.set_status('No output candidates were found. Check the DAC connection and press "Refresh".')
            return
        keys = [o['key'] for o in opts]
        idx = keys.index(prev) if prev in keys else next((i for i, o in enumerate(opts) if o.get('current')), 0)
        self.dac_sel.current(idx)

    def on_dac(self):
        """Re-selects the output card (equivalent to [X] in the terminal): restarts DSP on the card chosen in the dropdown"""
        if self.cmd_busy or self.dac_fetching:
            return
        i = self.dac_sel.current()
        if not (0 <= i < len(self.dac_opts)):
            self.set_status('Choose an output card (press "Refresh" if there are no candidates).')
            return
        self.send_cmd('dac_set', key=self.dac_opts[i]['key'])

    def _refresh_dac(self, st, free):
        """"Output card" on the Controls tab: the current output, the candidates and whether the button is enabled"""
        sup = 'output' in st                 # 古い qji.py(state に output が無い)では使えない
        dsp = bool(st.get('dsp_active'))
        out = st.get('output')
        usable = self.connected and sup and dsp
        if not self.connected:
            self.dac_loaded = False
            self.dac_opts = []
            if not self.dac_fetching:
                self.dac_sel.config(values=[])
                self.dac_sel.set('')
        if out and usable:
            txt = f"Now: {plain(str(out.get('name') or ''))}  ({out.get('device', '')})"
        elif usable:
            txt = 'Now: (unknown)'
        else:
            txt = '—'
        self.dac_lbl.config(text=txt)
        can = usable and free and not self.dac_fetching
        self.dac_list_btn.config(state='normal' if can else 'disabled')
        self.dac_sel.config(state='readonly' if (can and self.dac_opts) else 'disabled')
        self.dac_btn.config(state='normal' if (can and self.dac_opts) else 'disabled')
        if self.connected and not sup:
            self.dac_note.config(text='This Qji does not support re-selecting the output card yet. Please update qji.py.', fg=AMBER)
        elif self.connected and not dsp:
            self.dac_note.config(text='Qji was not started in DSP mode, so the output card cannot be changed.', fg=SUB)
        else:
            self.dac_note.config(text='If you reconnect the DAC later, press "Refresh" to reload the list, choose the card and press the button to grab it again (same as [X] in the terminal).', fg=SUB)
        if can and not self.dac_loaded:
            self._dac_fetch()

    def _on_vol_move(self, v):
        self.vol_lbl.config(text=f'{float(v):.1f} dB')

    def _on_vol_release(self, _e):
        self.dragging = False
        self.send_cmd('set_volume', value=float(self.vol_var.get()))

    def send_cmd(self, action, **kw):
        if self.cmd_busy:
            return
        info = read_info()
        if not info:
            self.set_status('Cannot connect to Qji.')
            return
        self.cmd_busy = True
        self.refresh_buttons()
        if action in ('dsp_venue', 'dsp_bypass'):
            self.set_status('Switching the venue… (takes a few seconds)')
        elif action == 'dac_set':
            self.set_status('Re-selecting the output card… (CamillaDSP is restarted; takes a few seconds)')
        elif action == 'source':
            self.set_status('Starting the source…')
        elif action == 'to_menu':
            self.set_status('Stopping playback and returning to the menu…')

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action=action, **kw), timeout=45)
                self.q.put(('cmd_done', action, kw, r))
            except Exception as e:
                self.q.put(('cmd_err', action, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _cmd_message(self, action, kw, r):
        res = r.get('result')
        if action == 'gapless':
            on = bool(r.get('gapless'))
            if res == 'ok' and r.get('qobuz'):
                return f"Qobuz gapless playback turned {'on' if on else 'off'}. It takes effect from the next track change."
            if res == 'ok':
                return (f"Gapless playback turned {'on' if on else 'off'}. It takes effect from the next album you start"
                        + (' (the playback in progress is unchanged).' if r.get('next_album_only') else '.'))
            if res == 'noop':
                return f"Gapless playback is already {'on' if on else 'off'}."
            return f"Error: {r.get('error') or res}"
        if action == 'dac_set':
            out = r.get('output') or {}
            if res == 'ok':
                return (f"Re-selected the output card as \"{plain(str(out.get('name') or ''))}\" ({out.get('device', '')}) and restarted DSP.")
            if res == 'busy':
                return 'Another switch is in progress. Please wait a moment and try again.'
            if res == 'failed':
                return {'write_failed': 'Could not rewrite the output setting. DSP is still running as before.',
                        'restored': 'DSP could not be started on that card, so it was returned to the previous output. Please check the card connection.',
                        'dsp_down': 'DSP could not be started and is stopped. Check the output card connection and try again (restart Qji if it does not recover).'
                        }.get(r.get('error'), 'Re-selecting the output card failed. Please check the Qji terminal display.')
            return {'dsp_not_active': 'Qji was not started in DSP mode, so the output card cannot be changed.',
                    'not_found': 'That card was not found. Check the connection, press "Refresh" to reload the list, and choose again.',
                    'invalid_value': 'The card specification is not valid.'}.get(r.get('error'), f"Error: {r.get('error') or res}")
        if action in ('dsp_venue', 'dsp_bypass'):
            name = plain(r.get('venue_label', ''))
            if res == 'ok':
                return f'Venue set to "{name}".' if not r.get('bypass') else 'Set to DSP bypass (pass-through).'
            if res == 'noop':
                return 'It is already in that state.'
            if res == 'busy':
                return 'Another switch is in progress. Please wait a moment and press again.'
            if res == 'failed':
                return 'Switching failed. Please check the Qji terminal display.'
            if res == 'error':
                return {'dsp_not_active': 'Qji was not started in DSP mode, so the venue cannot be switched.'}.get(
                    r.get('error'), f"Error: {r.get('error')}")
        if action == 'source' and kw.get('kind') == 'radio' and res in ('ok', 'noop'):
            _lb = f"Radio \"{plain(str(r.get('value_label') or ''))}\""
            if res == 'noop':
                return f'{_lb} is already playing.'
            if r.get('switched'):
                return f'Switching to {_lb} (connecting takes ten-odd seconds).'
            return (f'Stopping playback and starting {_lb} (connecting takes ten-odd seconds).' if r.get('was_playing')
                    else f'Starting {_lb} (connecting takes ten-odd seconds).')
        if action == 'source' and kw.get('kind') == 'qobuz' and res in ('ok', 'noop'):
            if res == 'noop':
                return 'You are already on the Qobuz screen. To reopen the browser page, use "Open the browser page" on the Controls tab.'
            return ('Stopping playback and starting Qobuz.' if r.get('was_playing') else 'Starting Qobuz.') + \
                   'The browser opens (the first time, or when the token has expired, follow the instructions in the Qji terminal).'
        if action == 'source' and kw.get('kind') in ('airplay', 'dlna') and res in ('ok', 'noop'):
            _nm = 'AirPlay' if kw.get('kind') == 'airplay' else 'DLNA/UPnP'
            if res == 'noop':
                return f'{_nm} is already being received. To stop, press "Stop playback and return to the menu".'
            _how = ('On your iPhone / Mac, choose "Qji" as the AirPlay output and play.' if kw.get('kind') == 'airplay' else
                    'In an app such as BubbleUPnP, choose "Qji" as the playback target and play.')
            return (f'Stopping the current playback and starting to receive {_nm}.' if r.get('was_playing') else f'Starting to receive {_nm}.') + \
                   f'It will be waiting in a few seconds. {_how} (the receiver name is "Qji" unless you changed it)'
        if action == 'quit':
            if res in ('ok', 'noop'):
                return 'Quitting Qji… (DSP is stopped before closing)'
            self.quit_requested = False
            return {'busy': 'Qji is busy with another screen, so it cannot quit. Finish that screen in the terminal and try again.',
                    'timeout': 'Playback stopped, but Qji did not return to the main screen, so it cannot quit. Please operate it in the terminal.'}.get(res, f"Could not quit: {r.get('error') or res}")
        if action == 'jacket_show':
            return ('Cover art shown. To close it, press Esc or q (on the image).' if res == 'ok' else
                    {'no_cover': ('No cover art has arrived yet. It arrives once playback starts (it does not appear for tracks without an image on the sending device).'
                                  if (self.state or {}).get('menu', {}).get('receiver') else
                                  'There is no cover art to show (available only while a track is playing).'),
                     'no_feh': 'feh was not found, so the image cannot be shown.'}.get(r.get('error'), f"Could not show the cover art: {r.get('error') or res}"))
        if action == 'prev':
            return 'Went back to the previous track.' if res == 'ok' else ('Nothing is playing.' if res == 'noop' else f"Previous track: {r.get('error') or res}")
        if action == 'qobuz_browser':
            return 'Reopened the Qobuz browser page.' if res == 'ok' else \
                   {'not_qobuz': 'This is not the Qobuz screen.', 'no_browser': 'The browser page (qji_qobuz_browser.py) is not available.'}.get(r.get('error'), 'Could not open the browser.')
        if action == 'next' and res == 'noop':
            return 'Radio has no "next track".'
        if action in ('source', 'to_menu'):
            if res == 'ok':
                if action == 'to_menu':
                    return 'Returned to the menu.'
                lb = {x.get('kind'): plain(x.get('label') or '') for x in ((r.get('menu') or {}).get('sources') or [])}.get(kw.get('kind'), 'Sources')
                if kw.get('kind') == 'album':
                    _lb = f"Album \"{plain(str(r.get('value_label') or ''))}\" ({r.get('count', '?')} tracks)"
                    return f'Stopping playback and starting {_lb}.' if r.get('was_playing') else f'Starting {_lb}.'
                if r.get('value_label'):     # 条件つきの音源: 「作曲家「ベートーヴェン」(83曲)」のように示す
                    lb = f"{COND_NAMES.get(kw.get('kind'), lb)} \"{plain(str(r['value_label']))}\" ({r.get('count', '?')} tracks)"
                    return f'Stopping playback and starting {lb}.' if r.get('was_playing') else f'Starting {lb}.'
                return f'Stopping playback and starting "{lb}".' if r.get('was_playing') else f'Starting "{lb}".'
            if res == 'noop':
                return 'You are already at the menu.'
            if res == 'busy':
                return ('Qji is on a screen other than the menu (e.g. a settings menu). '
                        'Finish what you are doing in the terminal, return to the main screen and try again.')
            if res == 'timeout':
                return 'Playback stopped, but Qji did not return to the menu. Please check the Qji terminal display.'
            if r.get('error') == 'no_tracks':
                if kw.get('kind') in ('favorites', 'favorite_track'):
                    return 'There are no playable favorites (those whose files cannot be found are excluded; the current playback is not affected).'
                return 'No tracks matched the conditions (the current playback is not affected).'
            if r.get('error') == 'invalid_value':
                if kw.get('kind') == 'album':
                    return 'That album cannot be played (a folder not in the music database, or the start track is out of range).'
                if kw.get('kind') == 'radio':
                    return 'That station is not in the list. Press "Refresh" on the Radio tab to reload the list.'
                return 'The condition value is not valid.'
            if r.get('error') == 'search_failed':
                return 'The search failed. Please check the Qji terminal display.'
            return f"Error: {r.get('error') or res}"
        if action == 'folder_mode':
            if res == 'ok':
                return f"Playing folder \"{plain(str(r.get('folder') or ''))}\" ({r.get('count', '?')} tracks). When it ends, the original playback resumes from the interrupted track."
            if res == 'noop':
                return 'A folder is already playing (when it ends, the original playback resumes).'
            if r.get('error') == 'not_playing' or res == 'busy':
                return 'Nothing is playing.'
            return {'no_track': 'The current track is unknown.', 'no_tracks': 'That folder has no playable tracks.'}.get(r.get('error'), f"Error: {r.get('error') or res}")
        if action in ('queue_add', 'queue_remove', 'queue_move', 'queue_clear', 'queue_play_now'):
            if res == 'ok':
                if action == 'queue_add':
                    n = r.get('added', 0)
                    if r.get('started'):      # 古い Qji(メニュー待ちで追加するとすぐ再生した版)用
                        return 'Started the album.' + (f'Reserved the remaining {n - 1}.' if n > 1 else '')
                    if r.get('waiting'):
                        return f'Added {n} to the reservation. Press "▶ Play reservation" to start from the top.'
                    if r.get('manual'):
                        return f'Added {n} to the reservation. The current playback does not end by itself, so press "Play reservation" to start.'
                    return f'Added {n} to the reservation. They will play in order when the current album ends.'
                if action == 'queue_play_now':
                    return 'Started the reservation.'
                return 'Updated the reservation.'
            return {'queue_unavailable': 'You cannot reserve on the terminal\'s cover-art selection ([J]/[N]) screen. Press "Stop playback and return to the menu", or reserve with an album started from the GUI.',
                    'queue_full': 'The reservation is full (up to 100).', 'empty_queue': 'The reservation is empty.',
                    'invalid_value': 'That reservation cannot be added or changed (the album was not found, or the start track is out of range).',
                    'no_tracks': 'That album has no playable tracks.',
                    'not_at_menu': 'Qji is on another screen right now. Finish what you are doing in the terminal, return to the main screen and try again.'}.get(
                r.get('error'), f"Error: {r.get('error') or res}")
        if action == 'next':
            return 'Skipped to the next track.' if res == 'ok' else f'Next track: {res}'
        if action == 'stop':
            return 'Stopped.' if res == 'ok' else f'Stop: {res}'
        if action == 'set_volume':
            return f"Set the quick attenuation to {r.get('gain_db', 0):.1f} dB." if res == 'ok' else f'Volume: {res}'
        return str(res)

    # ---------- 状態の反映 ----------
    def set_status(self, text):
        self.status_lbl.config(text=text)

    def _make_gapless(self, parent, tag):
        """The gapless-playback checkbox and its explanation. The Controls tab and the Cover-art selection tab share the same variable (gapless_var)"""
        if not hasattr(self, 'gapless_var'):
            self.gapless_var = tk.BooleanVar(value=False)
            self.gapless_widgets = []
        chk = tk.Checkbutton(parent, text='🔗  Gapless playback (join tracks without gaps in album playback)', variable=self.gapless_var,
                             command=self.on_gapless, bg=PANEL, fg=FG, selectcolor=BTN, activebackground=PANEL,
                             activeforeground=FG, disabledforeground=SUB, highlightthickness=0, anchor='w', justify='left')
        chk.pack(fill='x', pady=(10, 0))
        note = self._label(parent, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        note.pack(fill='x')
        self.gapless_widgets.append((chk, note))

    def on_gapless(self):
        self.send_cmd('gapless', value=bool(self.gapless_var.get()))

    def _gapless_refresh(self):
        if not hasattr(self, 'gapless_var'):
            return
        st = self.state or {}
        sup = 'gapless' in st            # 古い qji.py には、この項目が無い
        ok = self.connected and sup and not self.cmd_busy
        if sup and not self.cmd_busy:
            self.gapless_var.set(bool(st.get('gapless')))
        if self.connected and not sup:
            txt = 'This Qji does not support the gapless switch yet. Please update qji.py.'
        elif (st.get('qobuz') or {}).get('active'):
            txt = 'While Qobuz is playing, this is the Qobuz-side setting. It switches from the next track change.'
        else:
            txt = ('It applies to album (folder) playback such as cover-art selection and reservations. It switches from the next album you start'
                   ' (random playback and the like are one track at a time anyway).')
        for chk, note in self.gapless_widgets:
            chk.config(state='normal' if ok else 'disabled')
            note.config(text=txt, fg=AMBER if (self.connected and not sup) else SUB)

    def refresh_buttons(self):
        st = self.state or {}
        dsp = bool(st.get('dsp_active'))
        free = self.connected and not self.cmd_busy and not st.get('switching')
        cur = st.get('venue')
        for n, b in self.venue_btns.items():
            on = str(n) == cur
            b.config(state='normal' if (free and dsp) else 'disabled',
                     bg=ACCENT if on else BTN, activebackground=ACCENT if on else BTN_ACTIVE)
        self._refresh_dac(st, free)
        byp = bool(st.get('bypass'))
        self.bypass_btn.config(state='normal' if (free and dsp) else 'disabled',
                               bg=AMBER if byp else BTN, activebackground=AMBER if byp else BTN_ACTIVE,
                               text='DSP bypass: ON (pass-through) — press to return to the previous venue' if byp
                               else 'DSP bypass (pass-through)')
        ok = self.connected and not self.cmd_busy
        qb = st.get('qobuz') or {}
        _recv_on = bool((st.get('menu') or {}).get('receiver'))     # 'airplay' / 'dlna': 受信中は、送る側の機器で操作する
        self.next_btn.config(state='normal' if (ok and not _recv_on and not (st.get('radio') or {}).get('active')
                                                and (not qb.get('active') or qb.get('playing'))) else 'disabled')   # ラジオに「次の曲」は無い
        self.stop_btn.config(state='normal' if (ok and not _recv_on) else 'disabled')
        _show_note = bool(self.connected and _recv_on)
        if _show_note != self._recv_note_shown:
            self._recv_note_shown = _show_note
            if _show_note:
                self.recv_note.pack(fill='x', pady=(4, 0), before=self.cover_btn)
            else:
                self.recv_note.pack_forget()
        if self.connected and not self.quit_btn.winfo_manager():
            self.quit_btn.pack(side='right', padx=(0, 12))
        elif not self.connected and self.quit_btn.winfo_manager():
            self.quit_btn.pack_forget()
        self.quit_btn.config(state='normal' if (self.connected and not self.quit_requested) else 'disabled')
        _tr = st.get('track') or {}
        _recv = (st.get('menu') or {}).get('receiver')        # AirPlay / DLNA 受信中は曲情報(title)が空だが、カバーアートはある
        _has_cover = bool(qb.get('playing')) if qb.get('active') else (
            bool(_recv) or (bool(_tr.get('title')) and not (st.get('radio') or {}).get('active')))
        self.cover_btn.config(state='normal' if (ok and _has_cover) else 'disabled')    # 画像のない場面(ラジオ・停止中)では押せない
        self._refresh_qobuz(ok, qb)
        self._refresh_sources()
        self._refresh_radio()
        self._gapless_refresh()

    def _refresh_qobuz(self, ok, qb):
        """Only on the Qobuz screen, shows "Previous track", "Open the browser page" and "Leave Qobuz and return to the menu" on the Controls tab"""
        on = bool(self.connected and qb.get('active'))
        if on != self._qobuz_shown:
            self._qobuz_shown = on
            if on:
                self.prev_btn.pack(side='left', fill='x', expand=True, padx=(0, 4), before=self.next_btn)
                self.qobuz_row.pack(fill='x', pady=(6, 0), before=self.folder_btn)
                self.qobuz_note.pack(fill='x', pady=(2, 0), before=self.folder_btn)
            else:
                self.prev_btn.pack_forget()
                self.qobuz_row.pack_forget()
                self.qobuz_note.pack_forget()
        if not on:
            return
        self.prev_btn.config(state='normal' if (ok and qb.get('playing')) else 'disabled')
        self.qobuz_browser_btn.config(state='normal' if (ok and qb.get('browser')) else 'disabled')
        self.qobuz_leave_btn.config(state='normal' if (ok and not qb.get('leaving')) else 'disabled')
        self.qobuz_note.config(text=(
            'Choose tracks in the browser page (cover art). To switch to another album during playback, press "Stop" first.\n'
            'If you closed the browser, use "Open the browser page".' if qb.get('browser') else
            'The browser page (qji_qobuz_browser.py) is not available. Choose tracks in the Qji terminal ([u] URL, [f] favorites).'))

    def apply_state(self, st, err=None):
        self.state = st
        was = self.connected
        self.connected = st is not None
        if self.connected:
            self.launching_until = 0.0
            self.conn_lbl.config(text='● Connected' if st.get('dsp_active') else '● Connected (no DSP)', fg=ACCENT)
            tr = st.get('track', {})
            rd = st.get('radio') or {}
            qb = st.get('qobuz') or {}
            if qb.get('active'):
                _qt = plain(qb.get('title', ''))
                self.title_lbl.config(text=_qt if (qb.get('playing') and _qt) else '🎵 Qobuz (choose tracks in the browser)')
            else:
                self.title_lbl.config(text=(('📻 ' + plain(rd.get('name', ''))) if rd.get('active') else (tr.get('title') or '(not playing)')))
            # 画像の「版」(更新時刻つき)が変わったときに取り直す。曲名の変化より画像の更新が遅れても追従できる。
            # 古い qji.py(jacket_ver が無い)の場合は、従来どおり曲の変化で取り直し、少し後にもう一度確認する。
            _legacy = 'jacket_ver' not in st
            _jk = (tr.get('title'), tr.get('album'), tr.get('track_num')) if _legacy else st.get('jacket_ver')
            if _jk != self.jacket_key:
                self.jacket_key = _jk
                if _jk and (tr.get('title') or not _legacy):
                    _inf = read_info()
                    if _inf:
                        self._load_jacket_async(_inf, recheck=_legacy)
                else:
                    self._show_jacket(None)
            _v = st.get('venue')
            _vn = ('Bypass' if _v == '0' else f'V{_v}') if _v else ''
            self.root.title(f'{WINDOW_TITLE} — {_vn}' if _vn else WINDOW_TITLE)
            people = [x for x in (tr.get('composer'), tr.get('performer'), tr.get('conductor')) if x]
            n, t = tr.get('track_num', 0), tr.get('total_tracks', 0)
            alb = tr.get('album', '')
            if qb.get('active'):     # Qobuz: アーティスト / アルバムと音質
                self.sub_lbl.config(text=plain(qb.get('artist', '')) if qb.get('playing') else '')
                self.album_lbl.config(text=(plain(qb.get('album', '')) + (f"    [{plain(qb.get('fmt', ''))}]" if qb.get('fmt') else '')).strip()
                                      if qb.get('playing') else '')
            elif rd.get('active'):     # ラジオ再生中: 局の説明を出す(曲情報は無い)
                self.sub_lbl.config(text=plain(rd.get('description', '')))
                self.album_lbl.config(text='Internet radio')
            else:
                self.sub_lbl.config(text='  /  '.join(people))
                self.album_lbl.config(text=(alb + (f'    [{n}/{t}]' if n and t else '')).strip())
            gain_on = bool(st.get('live_gain_enabled'))
            if not self.dragging:
                self.vol_var.set(st.get('gain_db', 0.0))
                self._on_vol_move(st.get('gain_db', 0.0))
            self.vol_scale.config(state='normal' if gain_on else 'disabled')
            self._apply_field(st.get('field'))
            self._apply_filter(st.get('filter'))
            self._apply_save(st)
            self._apply_airplay(st.get('airplay'))
            self.vol_note.config(text='' if gain_on else
                                 '* This adjustment affects the sound only when enabled with the [v] key in Qji (currently disabled).')
        else:
            launching = time.time() < self.launching_until
            self.conn_lbl.config(text='◌ Starting…' if launching else '○ Not connected', fg=AMBER if launching else SUB)
            if was and time.time() - self.quit_ts < 90:       # 「Qjiを終了」のあと: 待機状態になったことを知らせる
                self.set_status('Qji has quit. This app stays open. To use it again, press "▶ Start Qji".')
            self.quit_requested = False
            self.title_lbl.config(text='—')
            self.sub_lbl.config(text='')
            self.album_lbl.config(text='')
            self.jacket_key = None
            self.radio_loaded = False       # 次に接続したとき、局の一覧を取り直す
            self._show_jacket(None)
            self.root.title(WINDOW_TITLE)
            self._apply_filter(None)
            self.vol_scale.config(state='disabled')
            self.vol_note.config(text='')
        self.refresh_buttons()
        self._update_desc()
        if was != self.connected:
            self.refresh_launch_options()
            # 接続中は「① 起動」の欄をたたみ、操作パネルだけのコンパクトな画面にする
            if self.connected:
                self.launch_frame.pack_forget()
                self.nb.pack(fill='x', before=self.status_lbl)
                _m = (st or {}).get('menu') or {}
                self.nb.select(0 if (_m.get('at_menu') or not _m.get('local_session')) else 3)
            else:
                self.launch_frame.pack(fill='x', padx=12, pady=(0, 10), before=self.status_lbl)
                self.nb.pack_forget()

    # ---------- ラジオ ----------
    def _build_radio(self, page):
        self.radio_frame = self._frame('Radio', page)
        rf = self.radio_frame
        self.radio_stations = []        # Qji から取った局の一覧(辞書)
        self.radio_loaded = False       # 一覧を取れたか
        self.radio_fetching = False
        self.radio_rows = []            # 表示中の行 → 局のURL
        self.radio_status = self._label(rf, '', size=11, bold=True, anchor='w', justify='left', wraplength=520)
        self.radio_status.pack(fill='x')
        lbf = tk.Frame(rf, bg=PANEL)
        lbf.pack(fill='x', pady=(8, 4))
        self.radio_list = tk.Listbox(lbf, height=12, bg=BTN, fg=FG, selectbackground=ACCENT, selectforeground=FG,
                                     activestyle='none', highlightthickness=0, bd=0, exportselection=False,
                                     font=('TkDefaultFont', 10))
        sb = tk.Scrollbar(lbf, command=self.radio_list.yview, bg=BTN, troughcolor=PANEL, bd=0, highlightthickness=0)
        self.radio_list.config(yscrollcommand=sb.set)
        self.radio_list.pack(side='left', fill='x', expand=True)
        sb.pack(side='right', fill='y')
        self.radio_list.bind('<<ListboxSelect>>', lambda e: self._refresh_radio())
        self.radio_list.bind('<Double-Button-1>', lambda e: self.root.after(50, self.on_radio_play))
        self.radio_info = self._label(rf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.radio_info.pack(fill='x', pady=(0, 6))
        self.radio_play_btn = self._button(rf, '▶  Play the selected station', self.on_radio_play, bg=ACCENT)
        self.radio_play_btn.pack(fill='x', padx=3, pady=(0, 4))
        self.radio_stop_btn = self._button(rf, '■  Stop the radio and return to the menu', self.on_to_menu)
        self.radio_stop_btn.pack(fill='x', padx=3, pady=(0, 6))
        arow = tk.Frame(rf, bg=PANEL)
        arow.pack(fill='x')
        self.radio_add_btn = self._button(arow, 'Add a station…', self.on_radio_add, pady=6)
        self.radio_add_btn.pack(side='left', expand=True, fill='x', padx=3)
        self.radio_del_btn = self._button(arow, 'Delete the selected station', self.on_radio_remove, pady=6)
        self.radio_del_btn.pack(side='left', expand=True, fill='x', padx=3)
        self.radio_refresh_btn = self._button(arow, 'Refresh', self._radio_fetch, pady=6)
        self.radio_refresh_btn.pack(side='left', expand=True, fill='x', padx=3)
        self.radio_note = self._label(rf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.radio_note.pack(fill='x', pady=(6, 0))
        self.nb.bind('<<NotebookTabChanged>>', self._on_tab_changed)

    def _on_tab_changed(self, _e=None):
        try:
            if self.nb.tab(self.nb.select(), 'text') == 'Radio' and self.connected:
                self._radio_fetch()
        except tk.TclError:
            pass

    def _radio_supported(self):
        st = self.state or {}
        return 'radio' in st and any(x.get('kind') == 'radio' for x in ((st.get('menu') or {}).get('sources') or []))

    def _radio_fetch(self):
        if not self.connected or not self._radio_supported() or self.radio_fetching:
            return
        self.radio_fetching = True
        self.post_cmd('radio_list', {'action': 'radio_stations'})

    def _radio_selected(self):
        sel = self.radio_list.curselection()
        if not sel or sel[0] >= len(self.radio_rows):
            return None
        url = self.radio_rows[sel[0]]
        for s in self.radio_stations:
            if s.get('url') == url:
                return s
        return None

    def _radio_fill(self, keep_url=None):
        """Rebuilds the list (▶ for the playing station, ★ for stations with a saved sound-field setting, + for stations you added)"""
        now = ((self.state or {}).get('radio') or {}).get('url') if (self.state or {}).get('radio', {}).get('active') else None
        keep = keep_url or (self._radio_selected() or {}).get('url')
        self.radio_list.delete(0, 'end')
        self.radio_rows = []
        for s in self.radio_stations:
            mark = ('▶ ' if s.get('url') == now else '   ') + ('★ ' if s.get('has_preset') else '') + ('+ ' if s.get('user') else '')
            text = f"{mark}{plain(s.get('name', ''))}   —   {plain(s.get('description', ''))}"
            self.radio_list.insert('end', text)
            self.radio_rows.append(s.get('url'))
        if keep in self.radio_rows:
            i = self.radio_rows.index(keep)
            self.radio_list.selection_set(i)
            self.radio_list.see(i)
        self.radio_fill_now = now

    def _on_radio(self, kind, r):
        res, err = r.get('result'), r.get('error')
        if kind == 'radio_list':
            self.radio_fetching = False
            if res == 'ok':
                self.radio_stations = r.get('stations') or []
                self.radio_user_max = r.get('user_max', 50)
                self.radio_loaded = True
                self._radio_fill()
            else:
                self.set_status(f'Could not get the radio station list: {err or res}')
        elif kind == 'radio_add':
            if res == 'ok':
                self.radio_stations = r.get('stations') or self.radio_stations
                self._radio_fill(keep_url=r.get('url'))
                self.set_status(f"Added radio station \"{plain(r.get('name', ''))}\"." + ('' if r.get('saved', True) else
                                '(it could not be saved to the file, so it is valid only during this session)'))
            elif res == 'exists':
                self.set_status('A station with the same URL already exists (' + plain(r.get('name', '')) + ').' if r.get('field') == 'url'
                                else f"A station with the same name already exists ({plain(r.get('name', ''))}). Please use a different name.")
            else:
                self.set_status({'limit': 'You can add up to 50 stations yourself. Please delete stations you do not need.',
                                 'invalid_value': {'name': 'The station name is not valid.', 'url': 'The URL is not valid (it must start with http:// or https://).',
                                                   'description': 'The description is not valid (up to 120 characters).'}.get(r.get('field'), 'The input is not valid.')}.get(err, f'Could not add it: {err or res}'))
        elif kind == 'radio_remove':
            if res == 'ok':
                self.radio_stations = r.get('stations') or self.radio_stations
                self._radio_fill()
                self.set_status(f"Deleted radio station \"{plain(r.get('name', ''))}\".")
            else:
                self.set_status({'builtin': 'Built-in stations cannot be deleted.', 'not_found': 'That station was not found.'}.get(err, f'Could not delete it: {err or res}'))
        self._refresh_radio()

    def on_radio_play(self):
        s = self._radio_selected()
        if not s:
            self.set_status('Please choose a station to play.')
            return
        self.send_cmd('source', kind='radio', value=s['url'])

    def on_radio_add(self):
        d = ask_station_dialog(self.root)
        if not d:
            return
        self.post_cmd('radio_add', dict(action='radio_add', **d))

    def on_radio_remove(self):
        s = self._radio_selected()
        if not s or not s.get('user'):
            return
        if not messagebox.askokcancel(APP_TITLE, f"Delete radio station \"{plain(s.get('name', ''))}\" from the list. Continue?\n(Built-in stations cannot be deleted)"):
            return
        self.post_cmd('radio_remove', {'action': 'radio_remove', 'url': s['url']})

    def _refresh_radio(self):
        st = self.state or {}
        m = st.get('menu') or {}
        rd = st.get('radio') or {}
        if not self.connected:
            self.radio_status.config(text='Not connected to Qji.', fg=SUB)
            self.radio_note.config(text='')
            for b in (self.radio_play_btn, self.radio_stop_btn, self.radio_add_btn, self.radio_del_btn, self.radio_refresh_btn):
                b.config(state='disabled')
            return
        if not self._radio_supported():
            self.radio_status.config(text='This Qji does not support radio control.', fg=AMBER)
            self.radio_note.config(text='Please update qji.py to a newer version.')
            for b in (self.radio_play_btn, self.radio_stop_btn, self.radio_add_btn, self.radio_del_btn, self.radio_refresh_btn):
                b.config(state='disabled')
            return
        if not self.radio_loaded and not self.radio_fetching and time.time() >= getattr(self, 'radio_retry_at', 0):
            self._radio_fetch()
        at_menu, playing = bool(m.get('at_menu')), bool(m.get('local_session')) or bool(m.get('jacket_loop')) or bool(rd.get('active'))
        if m.get('pending') == 'radio':
            self.radio_status.config(text=f"Starting radio \"{plain(m.get('pending_value') or '')}\"…", fg=ACCENT)
        elif rd.get('active'):
            self.radio_status.config(text=f"📻 Playing: {plain(rd.get('name', ''))}", fg=ACCENT)
        elif at_menu:
            self.radio_status.config(text='Waiting on the main screen. Please choose a station.', fg=ACCENT)
        elif playing:
            self.radio_status.config(text='A local source is playing. Choosing a station stops it and starts the radio.', fg=ACCENT)
        else:
            self.radio_status.config(text='Qji is on another screen right now.', fg=AMBER)
        if (rd.get('url') if rd.get('active') else None) != getattr(self, 'radio_fill_now', None) and self.radio_loaded:
            self._radio_fill()      # ▶ の位置を更新
        s = self._radio_selected()
        if s:
            self.radio_info.config(text=plain(s.get('description', '')) + '\n' + s.get('url', '')
                                   + ('\n★ This station has a saved sound-field setting (saved with [s] in the terminal; it is used automatically when playing)' if s.get('has_preset') else ''))
        else:
            self.radio_info.config(text='')
        ok = self.connected and not self.cmd_busy and (at_menu or playing)
        self.radio_play_btn.config(state='normal' if (ok and s) else 'disabled')
        self.radio_stop_btn.config(state='normal' if (self.connected and not self.cmd_busy and playing) else 'disabled')
        self.radio_add_btn.config(state='normal')
        self.radio_del_btn.config(state='normal' if (s and s.get('user')) else 'disabled')
        self.radio_refresh_btn.config(state='normal' if not self.radio_fetching else 'disabled')
        self.radio_note.config(text='Double-clicking also plays it. If you choose another station while the radio is playing, it switches immediately (connecting takes ten-odd seconds).\n'
                                    'You can switch the venue on the "Controls" tab. Saving the radio sound field ([s]) and the filter ([c]) are still done with the terminal keys, as before.')

    # ---------- 音源の選択 ----------
    def _build_sources(self, page):
        self.src_frame = self._frame('Sources', page)
        sf = self.src_frame
        self.src_status = self._label(sf, '', size=11, bold=True, anchor='w', justify='left', wraplength=520)
        self.src_status.pack(fill='x')
        self._label(sf, 'Start right away (random all / Qobuz / DLNA / AirPlay)', fg=SUB, size=10).pack(anchor='w', pady=(10, 0))
        self.src_box = tk.Frame(sf, bg=PANEL)
        self.src_box.pack(fill='x', pady=(2, 6))
        self.src_btns = {}
        self.src_kinds = None
        self._build_conditions(sf)
        self._build_search(sf)
        self.menu_btn = self._button(sf, '■  Stop playback and return to the menu', self.on_to_menu)
        self.menu_btn.pack(fill='x', padx=3, pady=(4, 6))
        self.src_note = self._label(sf, '', fg=SUB, size=9, anchor='w', justify='left', wraplength=520)
        self.src_note.pack(fill='x')

    # ---------- 条件で選ぶ(テンポ・作曲家・演奏者・指揮者・ジャンル・ムード) ----------
    def _build_conditions(self, sf):
        self._label(sf, 'Choose by condition', fg=SUB, size=10).pack(anchor='w', pady=(8, 0))
        self.cond_kind = ''
        self.cond_all = []          # 現在のカテゴリーの候補(絞り込み前)
        self.cond_shown = []        # 絞り込み後にリストへ出している候補
        self.cond_loaded = False
        self.tempo_hist = []
        self.tempo_matches = None
        self.tempo_after = None
        self.cond_var = tk.StringVar(value='')
        crow = tk.Frame(sf, bg=PANEL)
        crow.pack(fill='x', pady=(2, 4))
        self.cond_btns = {}
        for i, (k, nm) in enumerate(COND_KINDS):
            rb = tk.Radiobutton(crow, text=nm, variable=self.cond_var, value=k, indicatoron=0,
                                command=self.on_cond_kind, bg=BTN, fg=FG, selectcolor=ACCENT,
                                activebackground=BTN_ACTIVE, activeforeground=FG, disabledforeground=SUB,
                                relief='flat', bd=0, highlightthickness=0, padx=6, pady=6, cursor='hand2')
            rb.grid(row=0, column=i, sticky='nsew', padx=2)
            crow.columnconfigure(i, weight=1, uniform='cond')
            self.cond_btns[k] = rb
        self.cond_body = tk.Frame(sf, bg=PANEL)
        self.cond_body.pack(fill='x')
        # (a) 候補リスト(作曲家・演奏者・指揮者・ジャンル・ムード)
        self.cond_list_box = tk.Frame(self.cond_body, bg=PANEL)
        erow = tk.Frame(self.cond_list_box, bg=PANEL)
        erow.pack(fill='x')
        self._label(erow, 'Narrow down', fg=SUB, size=10).pack(side='left')
        self.cond_filter_var = tk.StringVar()
        self.cond_filter_var.trace_add('write', lambda *a: self._cond_apply_filter())
        self.cond_entry = tk.Entry(erow, textvariable=self.cond_filter_var, bg=BTN, fg=FG, insertbackground=FG,
                                   relief='flat', highlightthickness=1, highlightbackground=BTN_ACTIVE,
                                   highlightcolor=ACCENT)
        self.cond_entry.pack(side='left', fill='x', expand=True, padx=(8, 0), ipady=3)
        lrow = tk.Frame(self.cond_list_box, bg=PANEL)
        lrow.pack(fill='x', pady=(4, 0))
        self.cond_lb = tk.Listbox(lrow, height=8, bg=BTN, fg=FG, selectbackground=ACCENT, selectforeground=FG,
                                  activestyle='none', highlightthickness=0, relief='flat', bd=0,
                                  exportselection=False)
        sb = tk.Scrollbar(lrow, orient='vertical', command=self.cond_lb.yview, bg=BTN_ACTIVE, troughcolor=BTN,
                          activebackground=SUB, highlightthickness=0, bd=0, relief='flat', width=14)
        self.cond_lb.config(yscrollcommand=sb.set)
        self.cond_lb.pack(side='left', fill='x', expand=True)
        sb.pack(side='right', fill='y')
        self.cond_lb.bind('<<ListboxSelect>>', lambda e: self._refresh_cond_play())
        self.cond_lb.bind('<Double-Button-1>', lambda e: self.on_cond_play())
        self.cond_lb.bind('<Return>', lambda e: self.on_cond_play())
        self.cond_entry.bind('<Down>', self._cond_focus_list)
        # (b) テンポ(スライダー + DBの分布)
        self.cond_tempo_box = tk.Frame(self.cond_body, bg=PANEL)
        trow = tk.Frame(self.cond_tempo_box, bg=PANEL)
        trow.pack(fill='x')
        self.tempo_var = tk.DoubleVar(value=120)
        self.tempo_val_lbl = self._label(trow, '120 BPM', size=12, bold=True, width=9, anchor='w')
        self.tempo_val_lbl.pack(side='left')
        self.tempo_scale = ttk.Scale(trow, from_=50, to=200, orient='horizontal', variable=self.tempo_var,
                                     command=self._on_tempo_move, style='Qji.Horizontal.TScale')
        self.tempo_scale.pack(side='left', fill='x', expand=True)
        self.tempo_canvas = tk.Canvas(self.cond_tempo_box, height=66, bg=PANEL, highlightthickness=0)
        self.tempo_canvas.pack(fill='x', pady=(4, 0))
        self.tempo_canvas.bind('<Configure>', lambda e: self._draw_tempo_hist())
        self.cond_info = self._label(sf, 'Use the buttons above to choose the kind of condition you want.', fg=SUB, size=9,
                                     anchor='w', justify='left', wraplength=520)
        self.cond_info.pack(fill='x', pady=(4, 0))
        self.cond_play_btn = self._button(sf, '▶  Choose a condition', self.on_cond_play, bg=ACCENT)
        self.cond_play_btn.pack(fill='x', padx=3, pady=(4, 6))

    # ---------- 検索・お気に入り(キーワード[7]・複数条件[8]・お気に入り[K]) ----------
    def _build_search(self, sf):
        self._label(sf, 'Search & favorites', fg=SUB, size=10).pack(anchor='w', pady=(8, 0))
        self.srch_kind = ''
        self.srch_var = tk.StringVar(value='')
        self.prev_seq = 0               # プレビューの問い合わせの通し番号(古い応答は捨てる)
        self.prev_after = None
        self.prev_res = None            # 直近のプレビュー結果(いまの入力に対するもの)
        self.favs = None                # favorites_list の結果
        self.fav_shown = []             # お気に入りのリストに出している曲(絞り込み後)
        self.multi_opts_loaded = set()
        srow = tk.Frame(sf, bg=PANEL)
        srow.pack(fill='x', pady=(2, 4))
        self.srch_btns = {}
        for i, (k, nm) in enumerate(SRCH_KINDS):
            rb = tk.Radiobutton(srow, text=nm, variable=self.srch_var, value=k, indicatoron=0,
                                command=self.on_srch_kind, bg=BTN, fg=FG, selectcolor=ACCENT,
                                activebackground=BTN_ACTIVE, activeforeground=FG, disabledforeground=SUB,
                                relief='flat', bd=0, highlightthickness=0, padx=6, pady=6, cursor='hand2')
            rb.grid(row=0, column=i, sticky='nsew', padx=2)
            srow.columnconfigure(i, weight=1, uniform='srch')
            self.srch_btns[k] = rb
        self.srch_body = tk.Frame(sf, bg=PANEL)
        self.srch_body.pack(fill='x')
        entry_kw = dict(bg=BTN, fg=FG, insertbackground=FG, relief='flat', highlightthickness=1,
                        highlightbackground=BTN_ACTIVE, highlightcolor=ACCENT)
        # (a) キーワード
        self.kw_box = tk.Frame(self.srch_body, bg=PANEL)
        krow = tk.Frame(self.kw_box, bg=PANEL)
        krow.pack(fill='x')
        self._label(krow, 'Search term', fg=SUB, size=10).pack(side='left')
        self.kw_var = tk.StringVar()
        self.kw_var.trace_add('write', lambda *a: self._schedule_preview())
        self.kw_entry = tk.Entry(krow, textvariable=self.kw_var, **entry_kw)
        self.kw_entry.pack(side='left', fill='x', expand=True, padx=(8, 0), ipady=3)
        self.kw_entry.bind('<Return>', lambda e: self.on_srch_play())
        self._label(self.kw_box, 'Searches title, artist, composer, performer, conductor, genre, mood, file name and folder.',
                    fg=SUB, size=9, anchor='w', justify='left', wraplength=520).pack(fill='x', pady=(2, 0))
        # (b) 複数条件
        self.multi_box = tk.Frame(self.srch_body, bg=PANEL)
        self.multi_on, self.multi_vars, self.multi_cbs = {}, {}, {}
        for r, (k, nm) in enumerate(MULTI_ROWS):
            on = tk.BooleanVar(value=False)
            self.multi_on[k] = on
            tk.Checkbutton(self.multi_box, text=nm, variable=on, command=self._schedule_preview, bg=PANEL, fg=FG,
                           selectcolor=BTN, activebackground=PANEL, activeforeground=FG, highlightthickness=0,
                           width=8, anchor='w').grid(row=r, column=0, sticky='w', pady=1)
            if k == 'tempo':
                self.multi_tempo = tk.StringVar(value='120')
                self.multi_tol = tk.StringVar(value='10')
                tf = tk.Frame(self.multi_box, bg=PANEL)
                tf.grid(row=r, column=1, sticky='w', pady=1)
                for var, lo, hi, w, tk_name in ((self.multi_tempo, 50, 200, 5, 'tempo'), (self.multi_tol, 1, 60, 4, 'tol')):
                    if var is self.multi_tol:
                        self._label(tf, '±', size=10).pack(side='left', padx=(6, 2))
                    sp = tk.Spinbox(tf, from_=lo, to=hi, width=w, textvariable=var, command=lambda n=tk_name: self._multi_touch(n),
                                    bg=BTN, fg=FG, insertbackground=FG, buttonbackground=BTN_ACTIVE, relief='flat',
                                    highlightthickness=1, highlightbackground=BTN_ACTIVE, highlightcolor=ACCENT)
                    sp.pack(side='left')
                    var.trace_add('write', lambda *a, n=tk_name: self._multi_touch(n))      # 許容範囲(tol)を変えても、チェックは自動では入れない
                self._label(tf, 'BPM', fg=SUB, size=9).pack(side='left', padx=(4, 0))
            elif k == 'keyword':
                v = tk.StringVar()
                self.multi_vars[k] = v
                e = tk.Entry(self.multi_box, textvariable=v, **entry_kw)
                e.grid(row=r, column=1, sticky='ew', pady=1, ipady=2)
                v.trace_add('write', lambda *a, k=k: self._multi_touch(k))
            else:
                v = tk.StringVar()
                self.multi_vars[k] = v
                cb = ttk.Combobox(self.multi_box, textvariable=v, height=12)
                cb.grid(row=r, column=1, sticky='ew', pady=1)
                cb.bind('<<ComboboxSelected>>', lambda e, k=k: self._multi_touch(k))
                v.trace_add('write', lambda *a, k=k: self._multi_touch(k))
                self.multi_cbs[k] = cb
        self.multi_box.columnconfigure(1, weight=1)
        # (c) お気に入り
        self.fav_box = tk.Frame(self.srch_body, bg=PANEL)
        frow = tk.Frame(self.fav_box, bg=PANEL)
        frow.pack(fill='x')
        self._label(frow, 'Tag', fg=SUB, size=10).pack(side='left')
        self.fav_tag_cb = ttk.Combobox(frow, state='readonly', height=12)
        self.fav_tag_cb.pack(side='left', fill='x', expand=True, padx=(8, 6))
        self.fav_tag_cb.bind('<<ComboboxSelected>>', lambda e: self._fav_apply_tag())
        self._button(frow, 'Reload', self._fav_fetch, pady=2).pack(side='left')
        lrow = tk.Frame(self.fav_box, bg=PANEL)
        lrow.pack(fill='x', pady=(4, 0))
        self.fav_lb = tk.Listbox(lrow, height=8, bg=BTN, fg=FG, selectbackground=ACCENT, selectforeground=FG,
                                 activestyle='none', highlightthickness=0, relief='flat', bd=0, exportselection=False)
        fsb = tk.Scrollbar(lrow, orient='vertical', command=self.fav_lb.yview, bg=BTN_ACTIVE, troughcolor=BTN,
                           activebackground=SUB, highlightthickness=0, bd=0, relief='flat', width=14)
        self.fav_lb.config(yscrollcommand=fsb.set)
        self.fav_lb.pack(side='left', fill='x', expand=True)
        fsb.pack(side='right', fill='y')
        self.fav_lb.bind('<<ListboxSelect>>', lambda e: self._refresh_search_play())
        self.fav_lb.bind('<Double-Button-1>', lambda e: self.on_fav_one())
        self.fav_lb.bind('<Return>', lambda e: self.on_fav_one())
        # 共通: 結果の表示・見本・ボタン
        self.srch_info = self._label(sf, 'Use the buttons above to choose how to search.', fg=SUB, size=9, anchor='w',
                                     justify='left', wraplength=520)
        self.srch_info.pack(fill='x', pady=(4, 0))
        self.srch_lb = tk.Listbox(sf, height=5, bg=BTN, fg=SUB, selectbackground=BTN, selectforeground=SUB,
                                  activestyle='none', highlightthickness=0, relief='flat', bd=0, exportselection=False)
        self.srch_play_btn = self._button(sf, '▶  Choose how to search', self.on_srch_play, bg=ACCENT)
        self.srch_play_btn.pack(fill='x', padx=3, pady=(4, 2))
        self.fav_one_btn = self._button(sf, '▶  Play only the selected track', self.on_fav_one)

    def _srch_supported(self, kind):
        m = (self.state or {}).get('menu') or {}
        return any(x.get('kind') == kind and x.get('param') for x in (m.get('sources') or []))

    def on_srch_kind(self):
        k = self.srch_var.get()
        self.srch_kind, self.prev_res = k, None
        for b in (self.kw_box, self.multi_box, self.fav_box):
            b.pack_forget()
        self.srch_lb.pack_forget()
        self.fav_one_btn.pack_forget()
        self.srch_lb.delete(0, 'end')
        if k == 'keyword':
            self.kw_box.pack(fill='x')
            self.srch_lb.pack(fill='x', pady=(4, 0), before=self.srch_play_btn)
            self.kw_entry.focus_set()
        elif k == 'multi':
            self.multi_box.pack(fill='x')
            self.srch_lb.pack(fill='x', pady=(4, 0), before=self.srch_play_btn)
            self._multi_load_options()
        elif k == 'favorites':
            self.fav_box.pack(fill='x')
            self.fav_one_btn.pack(fill='x', padx=3, pady=(0, 6))
            self._fav_fetch()
        self.srch_info.config(text='', fg=SUB)
        if k in ('keyword', 'multi'):
            self._schedule_preview(now=True)
        self._refresh_search_play()

    # --- プレビュー(キーワード・複数条件): 入力が止まって0.4秒後に、曲数を問い合わせる ---
    def _multi_touch(self, k):
        if k in self.multi_on and not self.multi_on[k].get():
            # 値を入れたら、その条件を有効にする(チェックを入れ忘れないように)
            txt = (self.multi_tempo.get() if k == 'tempo' else self.multi_vars[k].get()).strip()
            if txt:
                self.multi_on[k].set(True)
        self._schedule_preview()

    def _multi_value(self):
        """Turns the checked conditions into a value dict. None if invalid (e.g. tempo is not a number), {} if there is no condition."""
        out = {}
        for k, _nm in MULTI_ROWS:
            if not self.multi_on[k].get():
                continue
            if k == 'tempo':
                try:
                    v, t = int(float(self.multi_tempo.get())), int(float(self.multi_tol.get()))
                except ValueError:
                    return None
                if not (50 <= v <= 200 and 1 <= t <= 60):
                    return None
                out['tempo'] = {'value': v, 'tolerance': t}
            else:
                txt = self.multi_vars[k].get().strip()
                if txt:
                    out[k] = txt
        return out

    def _srch_value(self):
        """Current input -> (kind, value). (kind, None) if it cannot be queried yet (empty / invalid)"""
        k = self.srch_kind
        if k == 'keyword':
            t = self.kw_var.get().strip()
            return k, (t or None)
        if k == 'multi':
            v = self._multi_value()
            return k, (v or None)
        return k, None

    def _schedule_preview(self, now=False):
        if self.srch_kind not in ('keyword', 'multi'):
            return
        self.prev_res = None
        if self.prev_after:
            self.root.after_cancel(self.prev_after)
            self.prev_after = None
        kind, value = self._srch_value()
        if value is None:
            self.prev_seq += 1
            self.srch_lb.delete(0, 'end')
            if kind == 'multi' and self._multi_value() is None:
                self.srch_info.config(text='Enter numbers: tempo value 50-200, tolerance 1-60.', fg=AMBER)
            else:
                self.srch_info.config(text='Please enter a search term.' if kind == 'keyword' else 'Tick the conditions you want to use and enter their values.', fg=SUB)
            self._refresh_search_play()
            return
        self.srch_info.config(text='Searching…', fg=SUB)
        self._refresh_search_play()
        self.prev_after = self.root.after(0 if now else 400, lambda: self._preview_fetch(kind, value))

    def _preview_fetch(self, kind, value):
        self.prev_after = None
        info = read_info()
        if not info:
            return
        self.prev_seq += 1
        seq = self.prev_seq

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action='source_preview', kind=kind, value=value), timeout=30)
                self.q.put(('prev', seq, kind, r))
            except Exception as e:
                self.q.put(('prev_err', seq, kind, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _on_prev(self, seq, kind, r):
        if seq != self.prev_seq or kind != self.srch_kind:
            return                      # 古い応答(入力が先へ進んだ/別の探し方に切り替えた)は捨てる
        if r.get('result') != 'ok':
            err = r.get('error')
            self.prev_res = None
            self.srch_info.config(fg=AMBER, text={
                'no_database': 'The music database was not found. Please build the music library first.',
                'invalid_kind': 'This Qji does not support this kind of search yet. Please update qji.py.',
                'invalid_value': 'The input value is not valid.',
            }.get(err, f'Could not look it up: {err}'))
            self._refresh_search_play()
            return
        self.prev_res = r
        n, pl = r.get('count', 0), r.get('playable', 0)
        if not n:
            self.srch_info.config(text='No matching tracks.', fg=AMBER)
        else:
            txt = f'{n} tracks match.' + (f'(the {pl} randomly chosen tracks will be played)' if pl < n else '')
            if r.get('reasons'):
                txt += '\nMatched in: ' + ' / '.join(f'{REASON_NAMES.get(k, k)} {v}'
                                                         for k, v in sorted(r['reasons'].items(), key=lambda x: -x[1]))
            self.srch_info.config(text=txt, fg=SUB)
        self.srch_lb.delete(0, 'end')
        for sm in (r.get('samples') or []):
            rs = ''
            if sm.get('reasons'):
                rs = '  [' + ','.join(REASON_NAMES.get(x, x) for x in sm['reasons']) + ']'
            self.srch_lb.insert('end', '  ' + plain(f"{sm.get('title', '?')}  — {sm.get('artist', '')}") + rs)
        if n > len(r.get('samples') or []):
            self.srch_lb.insert('end', f'  … and {n - len(r.get("samples") or [])} more tracks')
        self._refresh_search_play()

    # --- 複数条件の候補(コンボボックスの選択肢) ---
    def _multi_load_options(self):
        info = read_info()
        if not info:
            return
        for k in self.multi_cbs:
            if k in self.multi_opts_loaded:
                continue
            self.multi_opts_loaded.add(k)

            def work(k=k):
                try:
                    r = QjiClient(info).request('POST', '/cmd', dict(action='source_options', kind=k), timeout=20)
                    self.q.put(('mopts', k, r))
                except Exception:
                    self.q.put(('mopts', k, None))
            threading.Thread(target=work, daemon=True).start()

    def _on_mopts(self, k, r):
        if not r or r.get('result') != 'ok':
            self.multi_opts_loaded.discard(k)       # 次に開いたときにもう一度取りに行く
            return
        self.multi_cbs[k].config(values=[str(o['value']) for o in (r.get('options') or [])])

    # --- お気に入り ---
    def _fav_fetch(self):
        info = read_info()
        if not info:
            return
        self.srch_info.config(text='Loading favorites…', fg=SUB)

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action='favorites_list'), timeout=20)
                self.q.put(('favs', r))
            except Exception as e:
                self.q.put(('favs_err', str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _on_favs(self, r):
        if r.get('result') != 'ok':
            self.favs = None
            if self.srch_kind == 'favorites':
                self.srch_info.config(text=f"Could not get the favorites: {r.get('error')}", fg=AMBER)
            return
        self.favs = r
        if self.srch_kind != 'favorites':
            return
        cur = self._fav_tag()
        vals = [f'(all)  {r["count"]} tracks'] + [f'{plain(t["value"])}  {t["count"]} tracks' for t in r['tags']]
        self.fav_tag_cb.config(values=vals)
        idx = 0
        if cur:
            for i, t in enumerate(r['tags'], 1):
                if t['value'] == cur:
                    idx = i
        self.fav_tag_cb.current(idx)
        self._fav_apply_tag()

    def _fav_tag(self):
        """The selected tag name ('' for "all")"""
        i = self.fav_tag_cb.current()
        tags = (self.favs or {}).get('tags') or []
        return tags[i - 1]['value'] if 1 <= i <= len(tags) else ''

    def _fav_apply_tag(self):
        r = self.favs or {}
        tag = self._fav_tag()
        low = tag.lower()
        self.fav_shown = [it for it in (r.get('items') or []) if not tag or any(t.lower() == low for t in it.get('tags', []))]
        self.fav_lb.delete(0, 'end')
        for it in self.fav_shown:
            tg = f"  [{plain(', '.join(it['tags']))}]" if it.get('tags') else ''
            miss = '' if it.get('exists') else '  ⚠ file not found'
            self.fav_lb.insert('end', '  ' + plain(f"{it['title']}  — {it.get('artist', '')}") + tg + miss)
        n_play = sum(1 for it in self.fav_shown if it.get('exists'))
        if not r.get('count'):
            self.srch_info.config(text='No favorites are registered. (Register them from the Qji terminal)', fg=AMBER)
        elif not n_play:
            self.srch_info.config(text='There are no playable favorites (files not found).', fg=AMBER)
        else:
            self.srch_info.config(text=f'Of {len(self.fav_shown)} tracks, {n_play} can be played. Double-click a track to play just that one.', fg=SUB)
        self._refresh_search_play()

    def _fav_selected(self):
        sel = self.fav_lb.curselection()
        if sel and 0 <= sel[0] < len(self.fav_shown):
            return self.fav_shown[sel[0]]
        return None

    # --- ボタン ---
    def _refresh_search_play(self):
        st = self.state or {}
        m = st.get('menu')
        at_menu, playing = bool((m or {}).get('at_menu')), bool((m or {}).get('local_session')) or bool((m or {}).get('jacket_loop'))
        ok = self.connected and not self.cmd_busy and (at_menu or playing)
        for k, rb in self.srch_btns.items():
            rb.config(state='normal' if (self.connected and self._srch_supported(k if k != 'favorites' else 'favorites')) else 'disabled')
        k = self.srch_kind
        label, can = '▶  Choose how to search', False
        if k in ('keyword', 'multi'):
            r = self.prev_res
            if r and r.get('playable'):
                label, can = f"▶  Play {r['playable']} tracks" + (f"(random from all {r['count']} tracks)" if r['playable'] < r['count'] else ''), True
            elif r:
                label = '▶  No matching tracks'
            else:
                label = '▶  Please enter a value' if self._srch_value()[1] is None else '▶  Checking the track count…'
        elif k == 'favorites':
            n_play = sum(1 for it in self.fav_shown if it.get('exists'))
            tag = self._fav_tag()
            if n_play:
                label, can = (f'▶  Play tag "{plain(tag)}" ({n_play} tracks)' if tag else f'▶  Play favorites ({n_play} tracks)'), True
            else:
                label = '▶  There are no playable favorites'
        _en = bool(ok and can and self._srch_supported(k))
        self.srch_play_btn.config(text=label, state='normal' if _en else 'disabled',
                                  bg=ACCENT if _en else BTN, activebackground=ACCENT if _en else BTN_ACTIVE)
        it = self._fav_selected() if k == 'favorites' else None
        _one = bool(ok and it and it.get('exists') and self._srch_supported('favorite_track'))
        self.fav_one_btn.config(state='normal' if _one else 'disabled',
                                text=f"▶  Play only \"{plain(it['title'])}\"" if it else '▶  Play only the selected track')

    def on_srch_play(self):
        if str(self.srch_play_btn.cget('state')) == 'disabled':
            return
        k = self.srch_kind
        if k in ('keyword', 'multi'):
            kind, value = self._srch_value()
            if value is not None:
                self.send_cmd('source', kind=kind, value=value)
        elif k == 'favorites':
            self.send_cmd('source', kind='favorites', value=self._fav_tag())

    def on_fav_one(self):
        if str(self.fav_one_btn.cget('state')) == 'disabled':
            return
        it = self._fav_selected()
        if it:
            self.send_cmd('source', kind='favorite_track', value=it['path'])

    def _cond_supported(self, kind):
        m = (self.state or {}).get('menu') or {}
        return any(x.get('kind') == kind and x.get('param') for x in (m.get('sources') or []))

    def on_cond_kind(self):
        k = self.cond_var.get()
        self.cond_kind = k
        self.cond_all, self.cond_loaded = [], False
        self.cond_filter_var.set('')
        self._cond_apply_filter()
        self.cond_list_box.pack_forget()
        self.cond_tempo_box.pack_forget()
        if k == 'tempo':
            self.cond_tempo_box.pack(fill='x')
            self.tempo_matches = None
            self._on_tempo_move(self.tempo_var.get(), query=False)
            self._cond_fetch('tempo', self._tempo_val())
        elif k:
            self.cond_list_box.pack(fill='x')
            self._cond_fetch(k)
        self._refresh_cond_play()

    def _cond_fetch(self, kind, value=None):
        info = read_info()
        if not info:
            return
        self.cond_info.config(text='Loading candidates…', fg=SUB)
        kw = {} if value is None else {'value': value}

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action='source_options', kind=kind, **kw), timeout=20)
                self.q.put(('opts', kind, value, r))
            except Exception as e:
                self.q.put(('opts_err', kind, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _on_opts(self, kind, value, r):
        if kind != self.cond_kind:
            return                      # 読み込み中に別の種類へ切り替えられた(古い応答は捨てる)
        if r.get('result') != 'ok':
            err = r.get('error')
            self.cond_info.config(fg=AMBER, text={
                'no_database': 'The music database was not found. Please build the music library first.',
                'invalid_kind': 'This Qji does not support this condition yet. Please update qji.py.',
                'invalid_value': 'The tempo value is not valid.',
            }.get(err, f'Could not get the candidates: {err}'))
            return
        if kind == 'tempo':
            self.tempo_hist = r.get('histogram') or self.tempo_hist
            self._draw_tempo_hist()
            if value is not None and value == self._tempo_val():
                self.tempo_matches = r.get('matches')
                n = self.tempo_matches
                self.cond_info.config(fg=SUB if n else AMBER,
                                      text=f'Around {value} BPM, ±{r.get("tolerance", 10)} BPM: {n} tracks'
                                      + ('' if n else '(no matching tracks)'))
        else:
            items = []
            for g in (r.get('groups') or []):
                lab = plain(g.get('label') or g.get('value'))
                items.append({'kind': 'mood_group', 'value': g['value'], 'count': g['count'], 'name': lab,
                              'display': f'◆ {lab}   ({g["count"]} tracks)', 'search': (lab + ' ' + g['value']).lower()})
            for o in (r.get('options') or []):
                nm = plain(str(o.get('value')))
                items.append({'kind': kind, 'value': o['value'], 'count': o['count'], 'name': nm,
                              'display': f'{nm}   ({o["count"]} tracks)', 'search': (nm + ' ' + str(o['value'])).lower()})
            self.cond_all, self.cond_loaded = items, True
            self._cond_apply_filter()
        self._refresh_cond_play()

    def _cond_apply_filter(self):
        f = self.cond_filter_var.get().strip().lower()
        self.cond_shown = [it for it in self.cond_all if not f or f in it['search']]
        self.cond_lb.delete(0, 'end')
        for it in self.cond_shown:
            self.cond_lb.insert('end', '  ' + it['display'])
        if self.cond_kind and self.cond_kind != 'tempo' and self.cond_loaded:
            nm = COND_NAMES.get(self.cond_kind, '')
            if not self.cond_all:
                self.cond_info.config(text=f'There is no data for {nm}.', fg=AMBER)
            elif f:
                self.cond_info.config(text=f'{nm}: {len(self.cond_shown)} match (of {len(self.cond_all)})', fg=SUB)
            else:
                self.cond_info.config(text=f'{nm}: {len(self.cond_all)} items. Choose one and press "Play", or double-click.', fg=SUB)
        self._refresh_cond_play()

    def _cond_focus_list(self, event=None):
        if self.cond_shown:
            self.cond_lb.focus_set()
            self.cond_lb.selection_clear(0, 'end')
            self.cond_lb.selection_set(0)
            self.cond_lb.activate(0)
            self._refresh_cond_play()
        return 'break'

    def _cond_selected(self):
        sel = self.cond_lb.curselection()
        if sel and 0 <= sel[0] < len(self.cond_shown):
            return self.cond_shown[sel[0]]
        return None

    def _tempo_val(self):
        return int(round(float(self.tempo_var.get())))

    def _on_tempo_move(self, v, query=True):
        v = int(round(float(v)))
        self.tempo_val_lbl.config(text=f'{v} BPM')
        self._draw_tempo_hist()
        if not query:
            return
        self.tempo_matches = None
        self.cond_info.config(text='', fg=SUB)
        if self.tempo_after:
            self.root.after_cancel(self.tempo_after)
        # スライダーを動かしている最中は問い合わせず、止まってから曲数を確認する
        self.tempo_after = self.root.after(300, lambda: self._cond_fetch('tempo', self._tempo_val()))
        self._refresh_cond_play()

    def _draw_tempo_hist(self):
        c = self.tempo_canvas
        c.delete('all')
        hist = self.tempo_hist
        if not hist:
            return
        w = max(c.winfo_width(), 200)
        mx = max([x['count'] for x in hist] + [1])
        bw = w / len(hist)
        v = self._tempo_val()
        lo, hi = v - 10, v + 10
        for i, x in enumerate(hist):
            x0, x1 = i * bw + 2, (i + 1) * bw - 2
            bh = 34 * x['count'] / mx
            base = 48
            hit = x['to'] > lo and x['from'] <= hi
            c.create_rectangle(x0, base - bh, x1, base, fill=ACCENT if hit else BTN_ACTIVE, outline='')
            if x['count']:
                c.create_text((x0 + x1) / 2, base - bh - 7, text=str(x['count']), fill=SUB, font=('TkDefaultFont', 7))
            if i % 2 == 0:
                c.create_text((x0 + x1) / 2, 58, text=str(x['from']), fill=SUB, font=('TkDefaultFont', 8))

    def _refresh_cond_play(self):
        """The label of the "Choose by condition" button and whether it is enabled"""
        st = self.state or {}
        m = st.get('menu')
        at_menu, playing = bool((m or {}).get('at_menu')), bool((m or {}).get('local_session')) or bool((m or {}).get('jacket_loop'))
        ok = self.connected and not self.cmd_busy and (at_menu or playing)
        supported = {k: self._cond_supported(k) for k, _ in COND_KINDS}
        for k, rb in self.cond_btns.items():
            rb.config(state='normal' if (self.connected and supported[k]) else 'disabled')
        label, can = '▶  Choose a condition', False
        k = self.cond_kind
        if k == 'tempo':
            v = self._tempo_val()
            if self.tempo_matches:
                label, can = f'▶  Play tracks around {v} BPM ({self.tempo_matches} tracks)', True
            elif self.tempo_matches == 0:
                label = f'▶  No tracks around {v} BPM'
            else:
                label = '▶  Checking the track count…'
        elif k:
            it = self._cond_selected()
            if it:
                label, can = f'▶  Play "{it["name"]}" ({it["count"]} tracks)', True
        _en = bool(ok and can and supported.get(k, False))
        self.cond_play_btn.config(text=label, state='normal' if _en else 'disabled',
                                  bg=ACCENT if _en else BTN, activebackground=ACCENT if _en else BTN_ACTIVE)
        self._refresh_search_play()

    def on_cond_play(self):
        k = self.cond_kind
        if str(self.cond_play_btn.cget('state')) == 'disabled':
            return                      # ダブルクリック等で、ボタンが押せない状態のときは何もしない
        if k == 'tempo':
            self.send_cmd('source', kind='tempo', value=self._tempo_val())
            return
        it = self._cond_selected()
        if it:
            self.send_cmd('source', kind=it['kind'], value=it['value'])

    def _rebuild_source_buttons(self, sources):
        sources = [x for x in sources if not x.get('param')]   # 条件つきの音源は「条件で選ぶ」から
        kinds = tuple(x.get('kind') for x in sources)
        if kinds == self.src_kinds:
            return
        self.src_kinds = kinds
        for b in self.src_btns.values():
            b.destroy()
        self.src_btns = {}
        for x in sources:
            k = x.get('kind')
            b = self._button(self.src_box, '▶  ' + plain(x.get('label') or k), lambda k=k: self.on_source(k))
            b.pack(fill='x', padx=3, pady=3)
            self.src_btns[k] = b
            if k == 'random_all':
                # 全曲ランダムは、押すたびに「全曲から新しく選んだ500曲」で始まる。再生中でも、止めてからやり直す
                b2 = self._button(self.src_box, '🔀  Shuffle again (pick again from all tracks and play from the start)', lambda: self.on_source('random_all'))
                b2.pack(fill='x', padx=3, pady=(0, 3))
                self.src_btns['random_all_reshuffle'] = b2
        self._bind_page_wheel(self._pg[0])

    def _refresh_sources(self):
        st = self.state or {}
        m = st.get('menu')
        if m is None:
            if self.connected:
                self.src_status.config(text='This Qji does not support source selection.', fg=AMBER)
                self.src_note.config(text='Please update qji.py to a newer version.')
            else:
                self.src_status.config(text='Not connected to Qji.', fg=SUB)
                self.src_note.config(text='')
            for b in self.src_btns.values():
                b.config(state='disabled')
            self.menu_btn.config(state='disabled')
            self._refresh_cond_play()
            return
        self._rebuild_source_buttons(m.get('sources') or [])
        at_menu, pend = bool(m.get('at_menu')), m.get('pending')
        jl = bool(m.get('jacket_loop'))              # ターミナルの [J]/[N] のジャケット選曲の画面
        radio_on = bool(m.get('radio_active'))
        qobuz_on = bool(m.get('qobuz_active'))
        recv = m.get('receiver')                     # 'airplay' / 'dlna': AirPlay・DLNA の受信画面
        recv_name = plain(str(m.get('receiver_name') or ''))
        recv_err = m.get('receiver_error')           # 直前に受信を始められなかった理由(一定時間だけ)
        playing = bool(m.get('local_session')) or jl or radio_on or qobuz_on or bool(recv)
        labels = {x.get('kind'): plain(x.get('label') or x.get('kind')) for x in (m.get('sources') or [])}
        if pend:
            _pv = plain(m.get('pending_value') or '')
            self.src_status.config(text=(f'Starting {COND_NAMES.get(pend, pend)} "{_pv}"…' if _pv
                                         else f'Starting "{labels.get(pend, pend)}"…'), fg=ACCENT)
        elif at_menu and recv_err:
            self.src_status.config(text=f'Could not start receiving: {plain(str(recv_err))}', fg=AMBER)
        elif at_menu:
            self.src_status.config(text='Waiting on the main screen. Please choose a source.', fg=ACCENT)
        elif jl and not m.get('local_session'):
            self.src_status.config(text='This is the terminal\'s cover-art selection screen. You can choose a source here or return to the menu.', fg=ACCENT)
        elif recv == 'airplay':
            self.src_status.config(text=f'Receiving AirPlay. On your iPhone / Mac, choose "{recv_name or "Qji"}" as the AirPlay output and play.', fg=ACCENT)
        elif recv == 'dlna':
            self.src_status.config(text=f'Receiving DLNA/UPnP. In an app such as BubbleUPnP, choose "{recv_name or "Qji"}" as the playback target and play.', fg=ACCENT)
        elif qobuz_on:
            self.src_status.config(text='This is the Qobuz screen. Choose tracks in the browser page (playback and the venue are controlled here or on the Controls tab).', fg=ACCENT)
        elif radio_on:
            self.src_status.config(text='The radio is playing.', fg=ACCENT)
        elif playing:
            self.src_status.config(text='A local source is playing.', fg=ACCENT)
        else:
            self.src_status.config(text='Qji is on another screen right now.', fg=AMBER)
        if at_menu or playing:
            self.src_note.config(text=('If you choose another source while receiving AirPlay / DLNA, reception is stopped first (the sound is played / stopped on the sending device).' if recv else
                                       'If you choose another source from the Qobuz screen, Qobuz is quit (the browser is closed too) before it starts.' if qobuz_on else
                                       'If you choose a source during playback, the current playback is stopped before the chosen source starts.') if playing else
                                  'AirPlay / DLNA wait for reception once started. Playback is done on the iPhone / Mac / BubbleUPnP side.')
        else:
            self.src_note.config(text='While you are on a settings menu or similar, finish what you are doing in the terminal\n'
                                      'and return to the main screen; then you can choose a source from here.')
        ok = self.connected and not self.cmd_busy and (at_menu or playing)
        for b in self.src_btns.values():
            b.config(state='normal' if ok else 'disabled')
        self.menu_btn.config(state='normal' if (self.connected and not self.cmd_busy and playing) else 'disabled')
        self._refresh_cond_play()
        self._jk_refresh()

    # ---------- ジャケットから選ぶ(ターミナルの [J] / [N] と同じアルバム一覧を、GUIで表示) ----------
    JK_THUMB = 96
    JK_CELL_W, JK_CELL_H = 112, 138
    JK_SCOPES = [('all', 'All albums'), ('recent', 'Recently added'), ('composer', 'composer'), ('performer', 'performer'),
                 ('conductor', 'conductor'), ('genre', 'genre'), ('mood', 'mood'), ('keyword', 'Keyword')]
    JK_SORTS = [('count', 'Most tracks first'), ('name', 'By name'), ('added', 'Newest added first')]

    def _build_jacket(self, page):
        self.jk_albums, self.jk_view, self.jk_sel, self.jk_picked = [], [], None, []
        self.jk_seq, self.jk_imgs, self.jk_asked, self.jk_cell_of = 0, {}, set(), {}
        self.jk_cols, self.jk_opts_map, self.jk_scope_loaded = 1, {}, None
        self.jk_lay_after = None
        self.jk_tq = queue.Queue()
        self.jk_frame = self._frame('Choose from cover art', page)
        f = self.jk_frame
        self.jk_status = self._label(f, 'Lists the albums that have cover art. Press "Show".', fg=SUB, size=10,
                                     anchor='w', justify='left', wraplength=540)
        self.jk_status.pack(fill='x')
        row = tk.Frame(f, bg=PANEL)
        row.pack(fill='x', pady=(6, 2))
        self.jk_scope_var = tk.StringVar(value=self.JK_SCOPES[0][1])
        self.jk_scope_cb = ttk.Combobox(row, textvariable=self.jk_scope_var, values=[n for _, n in self.JK_SCOPES],
                                        state='readonly', width=10)
        self.jk_scope_cb.pack(side='left')
        self.jk_scope_cb.bind('<<ComboboxSelected>>', lambda e: self._jk_scope_changed())
        self.jk_val_var = tk.StringVar()
        self.jk_val_cb = ttk.Combobox(row, textvariable=self.jk_val_var, width=26)
        self.jk_n_var = tk.StringVar(value='10')
        self.jk_n_sp = tk.Spinbox(row, from_=1, to=100, width=4, textvariable=self.jk_n_var, bg=BTN, fg=FG,
                                  buttonbackground=BTN, relief='flat', insertbackground=FG)
        self.jk_n_lbl = self._label(row, 'Set', fg=SUB, size=10)
        self.jk_show_btn = self._button(row, 'Show', self._jk_show, bg=ACCENT, pady=3)
        self.jk_show_btn.pack(side='right')
        row2 = tk.Frame(f, bg=PANEL)
        row2.pack(fill='x', pady=(2, 4))
        self._label(row2, 'Sort order', fg=SUB, size=10).pack(side='left')
        self.jk_sort_var = tk.StringVar(value=self.JK_SORTS[0][1])
        self.jk_sort_cb = ttk.Combobox(row2, textvariable=self.jk_sort_var, values=[n for _, n in self.JK_SORTS],
                                       state='readonly', width=14)
        self.jk_sort_cb.pack(side='left', padx=(6, 0))
        self.jk_sort_cb.bind('<<ComboboxSelected>>', lambda e: self._jk_resort())
        self._jk_scope_changed(load=False)
        gf = tk.Frame(f, bg=PANEL)
        gf.pack(fill='both', expand=True)
        self.jk_canvas = tk.Canvas(gf, bg=BG, height=300, highlightthickness=0, yscrollincrement=40)
        sb = tk.Scrollbar(gf, orient='vertical', command=self.jk_canvas.yview, bg=BTN, troughcolor=BG, relief='flat')
        self.jk_canvas.configure(yscrollcommand=lambda a, b: (sb.set(a, b), self._jk_load_visible()))
        sb.pack(side='right', fill='y')
        self.jk_canvas.pack(side='left', fill='both', expand=True)
        self.jk_canvas.bind('<Configure>', lambda e: self._jk_layout_later())
        self.jk_canvas.bind('<Button-1>', self._jk_on_click)
        self.jk_canvas.bind('<MouseWheel>', lambda e: self.jk_canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units'))
        self.jk_canvas.bind('<Button-4>', lambda e: self.jk_canvas.yview_scroll(-1, 'units'))
        self.jk_canvas.bind('<Button-5>', lambda e: self.jk_canvas.yview_scroll(1, 'units'))
        self.jk_det = self._label(f, '(Click an album to select it, then press "Play this album" or "Add to reservation" below. Ctrl+click selects several)', fg=SUB, size=10,
                                  anchor='w', justify='left', wraplength=540)
        self.jk_det.pack(fill='x', pady=(8, 4))
        bf = tk.Frame(f, bg=PANEL)
        bf.pack(fill='x')
        self.jk_play_btn = self._button(bf, '▶  Play this album', self._jk_play, bg=ACCENT)
        self.jk_play_btn.pack(side='left', fill='x', expand=True, padx=(0, 4))
        self.jk_pick_btn = self._button(bf, 'Choose a start track and play…', self._jk_pick_start)
        self.jk_pick_btn.pack(side='left', fill='x', expand=True, padx=(4, 0))
        bf2 = tk.Frame(f, bg=PANEL)
        bf2.pack(fill='x', pady=(6, 0))
        self.jk_queue_btn = self._button(bf2, '+  Add to reservation', self._jk_queue_add)
        self.jk_queue_btn.pack(side='left', fill='x', expand=True, padx=(0, 4))
        self.jk_menu_btn = self._button(bf2, '■  Stop playback', self.on_to_menu)
        self.jk_menu_btn.pack(side='left', fill='x', expand=True, padx=(4, 0))
        self.jk_qhead = self._label(f, 'Reservation', fg=SUB, size=10, anchor='w', justify='left', wraplength=540)
        self.jk_qhead.pack(fill='x', pady=(10, 2))
        qf = tk.Frame(f, bg=PANEL)
        qf.pack(fill='x')
        qsb = tk.Scrollbar(qf, orient='vertical', bg=BTN, troughcolor=BG, relief='flat')
        self.jk_qlist = tk.Listbox(qf, bg=BG, fg=FG, selectbackground=ACCENT, selectforeground=FG, highlightthickness=0,
                                   relief='flat', height=4, activestyle='none', exportselection=False, yscrollcommand=qsb.set)
        qsb.config(command=self.jk_qlist.yview)
        qsb.pack(side='right', fill='y')
        self.jk_qlist.pack(side='left', fill='x', expand=True)
        self.jk_qcache = None
        self.jk_qlist.bind('<<ListboxSelect>>', lambda e: self._jk_refresh())
        qb = tk.Frame(f, bg=PANEL)
        qb.pack(fill='x', pady=(4, 0))
        self.jk_q_up = self._button(qb, '↑', lambda: self._jk_q_move(-1), pady=4)
        self.jk_q_dn = self._button(qb, '↓', lambda: self._jk_q_move(1), pady=4)
        self.jk_q_del = self._button(qb, 'Delete', self._jk_q_remove, pady=4)
        self.jk_q_clr = self._button(qb, 'Clear all', lambda: self.send_cmd('queue_clear'), pady=4)
        self.jk_q_now = self._button(qb, '▶ Play reservation', lambda: self.send_cmd('queue_play_now'), bg=ACCENT, pady=4)
        for w in (self.jk_q_up, self.jk_q_dn, self.jk_q_del, self.jk_q_clr):
            w.pack(side='left', padx=(0, 4))
        self.jk_q_now.pack(side='right')
        self._make_gapless(f, 'jk')
        self.jk_folder_btn = self._button(f, '📁  Play the folder of the current track (then return to the original playback)', self.on_folder_mode)
        self.jk_folder_btn.pack(fill='x', pady=(10, 0))
        threading.Thread(target=self._jk_thumb_worker, daemon=True).start()
        self._jk_refresh()

    # --- 絞り込み ---
    def _jk_scope(self):
        name = self.jk_scope_var.get()
        return next((k for k, n in self.JK_SCOPES if n == name), 'all')

    def _jk_scope_changed(self, load=True):
        sc = self._jk_scope()
        for w in (self.jk_val_cb, self.jk_n_sp, self.jk_n_lbl):
            w.pack_forget()
        if sc in ('composer', 'performer', 'conductor', 'genre', 'mood', 'keyword'):
            self.jk_val_var.set('')
            self.jk_val_cb.config(values=[], state='normal' if sc == 'keyword' else 'readonly')
            self.jk_val_cb.pack(side='left', padx=(8, 0))
            if sc != 'keyword' and load:
                self._jk_fetch_opts(sc)
        elif sc == 'recent':
            self.jk_n_sp.pack(side='left', padx=(8, 2))
            self.jk_n_lbl.pack(side='left')

    def _jk_fetch_opts(self, kind):
        info = read_info()
        if not info:
            return

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action='source_options', kind=kind), timeout=20)
                self.q.put(('jk_opts', kind, r))
            except Exception as e:
                self.q.put(('jk_opts', kind, {'result': 'error', 'error': str(e)}))
        threading.Thread(target=work, daemon=True).start()

    # --- 一覧の取得(集計に時間がかかるときは、くり返し問い合わせる) ---
    def _jk_request(self):
        sc = self._jk_scope()
        if sc == 'all':
            return dict(action='jacket_albums', scope='all')
        if sc == 'recent':
            try:
                n = int(self.jk_n_var.get())
            except ValueError:
                return None
            return dict(action='jacket_albums', scope='recent', n=max(1, min(100, n)))
        raw = self.jk_val_var.get().strip()
        if not raw:
            return None
        val = self.jk_opts_map.get(raw, raw)
        return dict(action='jacket_albums', scope='filter', filters={sc: val})

    def _jk_show(self, refresh=False):
        req = self._jk_request()
        if req is None:
            self.jk_status.config(text='Please choose a condition value (enter one for a keyword).', fg=AMBER)
            return
        if refresh:
            req['refresh'] = True
        info = read_info()
        if not info:
            self.jk_status.config(text='Cannot connect to Qji.', fg=AMBER)
            return
        self.jk_seq += 1
        seq = self.jk_seq
        self.jk_status.config(text='Collecting cover art…', fg=SUB)
        self.jk_show_btn.config(state='disabled')

        def work():
            try:
                t0 = time.time()
                while time.time() - t0 < 900 and not self.stop_ev.is_set() and self.jk_seq == seq:
                    r = QjiClient(info).request('POST', '/cmd', req, timeout=30)
                    if r.get('result') == 'pending':
                        self.q.put(('jk_prog', seq, r.get('elapsed', 0)))
                        time.sleep(0.8)
                        continue
                    self.q.put(('jk_done', seq, r))
                    return
            except Exception as e:
                self.q.put(('jk_err', seq, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _jk_message(self, m):
        kind = m[0]
        if kind == 'jk_prog':
            if m[1] == self.jk_seq:
                self.jk_status.config(text=f'Collecting cover art… {int(m[2])} s'
                                           '(for a large library, the first time takes a while)', fg=SUB)
        elif kind == 'jk_done':
            if m[1] != self.jk_seq:
                return
            self.jk_show_btn.config(state='normal')
            r = m[2]
            if r.get('result') != 'ok':
                err = r.get('error')
                self.jk_status.config(fg=AMBER, text={
                    'no_database': 'The music database was not found. Please build the music library first.',
                    'invalid_kind': 'This Qji does not support cover-art selection yet. Please update qji.py.',
                    'invalid_value': 'The condition value is not valid.',
                }.get(err, f"Could not build the list: {err} {r.get('detail', '')}"))
                return
            self.jk_albums = r.get('albums') or []
            self.jk_sel, self.jk_picked = None, []
            self.jk_imgs_scope = r.get('scope')
            note = '(showing up to %d)' % len(self.jk_albums) if r.get('truncated') else ''
            self.jk_status.config(fg=SUB, text=(f"{len(self.jk_albums)} albums {note}  * Only albums with cover art"
                                                if self.jk_albums else 'No albums with cover art were found.'))
            if r.get('scope') == 'recent':
                self.jk_sort_var.set(dict(self.JK_SORTS)['added'])
            elif self.jk_sort_var.get() == dict(self.JK_SORTS)['added'] and r.get('scope') != 'recent':
                pass
            self._jk_resort()
            self.jk_det.config(text='(Click an album to select it, then press "Play this album" or "Add to reservation" below. Ctrl+click selects several)')
            self._jk_refresh()
        elif kind == 'jk_err':
            if m[1] == self.jk_seq:
                self.jk_show_btn.config(state='normal')
                self.jk_status.config(text=f'Communication error: {m[2]}', fg=AMBER)
        elif kind == 'jk_thumb':
            self._jk_thumb_ready(m[1], m[2])
        elif kind == 'jk_opts':
            if m[1] != self._jk_scope():
                return
            r = m[2]
            if r.get('result') != 'ok':
                self.jk_status.config(text=f"Could not get the candidates: {r.get('error')}", fg=AMBER)
                return
            self.jk_opts_map = {}
            vals = []
            for o in (r.get('options') or []):
                nm = plain(str(o.get('value')))
                disp = f"{nm}   ({o.get('count')} tracks)"
                self.jk_opts_map[disp] = o.get('value')
                vals.append(disp)
            self.jk_val_cb.config(values=vals)
        elif kind == 'jk_tracks':
            self._jk_tracks_dialog(m[1], m[2])
        elif kind == 'jk_tracks_err':
            self.set_status(f'Could not get the track list: {m[1]}')

    # --- 並べ替えと、格子の描画(必要な分のジャケットだけ読み込む) ---
    def _jk_resort(self):
        key = next((k for k, n in self.JK_SORTS if n == self.jk_sort_var.get()), 'count')
        a = list(self.jk_albums)
        if key == 'name':
            a.sort(key=lambda x: (x.get('name') or '').lower())
        elif key == 'added':
            a.sort(key=lambda x: -(x.get('added') or 0))
        else:
            a.sort(key=lambda x: (-x.get('count', 0), x.get('name') or ''))
        keep = [x['folder'] for x in self.jk_picked]
        self.jk_view = a
        self.jk_picked = [x for f_ in keep for x in a if x['folder'] == f_]
        self.jk_sel = self.jk_picked[-1] if self.jk_picked else None
        self._jk_layout()
        self.jk_canvas.yview_moveto(0)
        self._jk_load_visible()

    def _jk_layout_later(self):
        if self.jk_lay_after:
            self.root.after_cancel(self.jk_lay_after)
        self.jk_lay_after = self.root.after(120, self._jk_layout)

    def _jk_layout(self):
        self.jk_lay_after = None
        c = self.jk_canvas
        w = max(c.winfo_width(), self.JK_CELL_W)
        cols = max(1, w // self.JK_CELL_W)
        self.jk_cols = cols
        c.delete('all')
        self.jk_cell_of = {}
        T = self.JK_THUMB
        for i, a in enumerate(self.jk_view):
            x, y = (i % cols) * self.JK_CELL_W, (i // cols) * self.JK_CELL_H
            c.create_rectangle(x + 8, y + 4, x + 8 + T, y + 4 + T, fill=BTN, outline='', tags=(f'ph{i}',))
            nm = plain(a.get('name') or '')
            c.create_text(x + self.JK_CELL_W // 2, y + T + 8, text=(nm[:34] + '…') if len(nm) > 34 else nm, fill=FG,
                          width=self.JK_CELL_W - 10, anchor='n', font=('TkDefaultFont', 8), justify='center')
            self.jk_cell_of.setdefault(a.get('cover'), []).append(i)
        rows = (len(self.jk_view) + cols - 1) // cols
        c.configure(scrollregion=(0, 0, cols * self.JK_CELL_W, max(rows * self.JK_CELL_H, 1)))
        for path, im in self.jk_imgs.items():
            self._jk_put_image(path)
        self._jk_draw_sel()
        self._jk_load_visible()

    def _jk_put_image(self, path):
        im = self.jk_imgs.get(path)
        if im is None:
            return
        T = self.JK_THUMB
        for i in self.jk_cell_of.get(path, []):
            x, y = (i % self.jk_cols) * self.JK_CELL_W, (i // self.jk_cols) * self.JK_CELL_H
            self.jk_canvas.delete(f'ph{i}')
            self.jk_canvas.create_image(x + 8 + T // 2, y + 4 + T // 2, image=im, tags=(f'im{i}',))
        self.jk_canvas.tag_lower('sel')

    def _jk_draw_sel(self):
        c = self.jk_canvas
        c.delete('sel')
        for n, a in enumerate(self.jk_picked):
            try:
                i = self.jk_view.index(a)
            except ValueError:
                continue
            x, y = (i % self.jk_cols) * self.JK_CELL_W, (i // self.jk_cols) * self.JK_CELL_H
            c.create_rectangle(x + 2, y + 1, x + self.JK_CELL_W - 2, y + self.JK_CELL_H - 2, outline=ACCENT, width=3, tags=('sel',))
            if len(self.jk_picked) > 1:     # 予約する順番
                c.create_text(x + 16, y + 14, text=str(n + 1), fill=FG, font=('TkDefaultFont', 10, 'bold'), tags=('sel',))

    def _jk_load_visible(self):
        c = self.jk_canvas
        if not self.jk_view:
            return
        top = c.canvasy(0)
        h = max(c.winfo_height(), 1)
        r0 = max(0, int(top // self.JK_CELL_H) - 1)
        r1 = int((top + h) // self.JK_CELL_H) + 1
        for r in range(r0, r1 + 1):
            for col in range(self.jk_cols):
                i = r * self.jk_cols + col
                if 0 <= i < len(self.jk_view):
                    p = self.jk_view[i].get('cover')
                    if p and p not in self.jk_asked:
                        self.jk_asked.add(p)
                        self.jk_tq.put(p)

    def _jk_thumb_worker(self):
        while not self.stop_ev.is_set():
            try:
                p = self.jk_tq.get(timeout=0.5)
            except queue.Empty:
                continue
            png = None
            try:
                if os.path.getsize(p) <= 30 * 1024 * 1024:
                    with open(p, 'rb') as fh:
                        png = make_jacket_png(fh.read(), self.JK_THUMB)
                    if png is not None and len(png) > 300000:     # Pillow が無く、縮小できなかった大きな画像は出さない
                        png = None
            except Exception:
                png = None
            self.q.put(('jk_thumb', p, png))

    def _jk_thumb_ready(self, path, png):
        if png is None:
            return
        import base64
        try:
            self.jk_imgs[path] = tk.PhotoImage(data=base64.b64encode(png))
        except tk.TclError:
            return
        self._jk_put_image(path)

    # --- 選択・再生 ---
    def _jk_index_at(self, e):
        c = self.jk_canvas
        col = int(c.canvasx(e.x) // self.JK_CELL_W)
        row = int(c.canvasy(e.y) // self.JK_CELL_H)
        i = row * self.jk_cols + col
        return i if (0 <= col < self.jk_cols and 0 <= i < len(self.jk_view)) else None

    def _jk_on_click(self, e):
        i = self._jk_index_at(e)
        if i is not None:
            self._jk_select(i, add=bool(getattr(e, 'state', 0) & 0x4))   # Ctrl+クリック=複数選択

    def _jk_select(self, i, add=False):
        if not (0 <= i < len(self.jk_view)):
            return
        a = self.jk_view[i]
        if add:
            if a in self.jk_picked:
                self.jk_picked.remove(a)
            else:
                self.jk_picked.append(a)
        else:
            self.jk_picked = [a]
        self.jk_sel = self.jk_picked[-1] if self.jk_picked else None
        if len(self.jk_picked) > 1:
            names = ', '.join(plain(x.get('name') or '') for x in self.jk_picked[:4]) + (' …' if len(self.jk_picked) > 4 else '')
            self.jk_det.config(text=f"{len(self.jk_picked)} albums selected: {names}\n(\"+ Add to reservation\" reserves them in the order you selected)", fg=FG)
        elif self.jk_sel:
            a = self.jk_sel
            sub = plain(a.get('sub') or '')
            self.jk_det.config(text=f"{plain(a.get('name') or '')}\n" + (f'{sub}  ·  ' if sub else '') +
                                    f"{a.get('count', '?')} tracks  ·  {os.path.basename(str(a.get('folder')).rstrip('/'))}", fg=FG)
        else:
            self.jk_det.config(text='(Click an album to select it, then press "Play this album" or "Add to reservation" below. Ctrl+click selects several)', fg=SUB)
        self._jk_draw_sel()
        self._jk_refresh()

    def _jk_can_start(self):
        st = self.state or {}
        m = st.get('menu') or {}
        return (self.connected and not self.cmd_busy and
                bool(m.get('at_menu') or m.get('local_session') or m.get('jacket_loop')))

    def _jk_supported(self):
        m = (self.state or {}).get('menu') or {}
        return any(x.get('kind') == 'album' for x in (m.get('sources') or []))

    def _jk_refresh(self):
        if not hasattr(self, 'jk_play_btn'):
            return
        st = self.state or {}
        m = st.get('menu') or {}
        sup = self._jk_supported()
        ok = self._jk_can_start() and sup and self.jk_sel is not None
        self.jk_play_btn.config(state='normal' if ok else 'disabled')
        self.jk_pick_btn.config(state='normal' if ok else 'disabled')
        self.jk_show_btn.config(state='normal' if (self.connected and sup) else 'disabled')
        busy = bool(m.get('local_session') or m.get('jacket_loop'))
        self.jk_menu_btn.config(state='normal' if (self.connected and not self.cmd_busy and busy) else 'disabled')
        free = self.connected and not self.cmd_busy
        qok = free and sup and bool(self.jk_picked) and bool(m.get('at_menu') or m.get('local_session')) and not m.get('jacket_loop')
        self.jk_queue_btn.config(state='normal' if qok else 'disabled',
                                 text=f'+  Add to reservation ({len(self.jk_picked)})' if len(self.jk_picked) > 1
                                 else '+  Add to reservation')
        self._folder_refresh()
        self._jk_refresh_queue(m, free)
        if self.connected and not sup and st.get('menu') is not None:
            self.jk_status.config(text='This Qji does not support cover-art selection yet. Please update qji.py.', fg=AMBER)
        elif sup and 'does not support' in self.jk_status.cget('text'):
            self.jk_status.config(text='Lists the albums that have cover art. Press "Show".', fg=SUB)


    # --- 予約 / フォルダー再生 ---
    def _folder_refresh(self):
        m = (self.state or {}).get('menu') or {}
        ok = (self.connected and not self.cmd_busy and bool(m.get('local_session')) and not m.get('folder_mode'))
        for b in (getattr(self, 'folder_btn', None), getattr(self, 'jk_folder_btn', None)):
            if b is not None:
                b.config(state='normal' if ok else 'disabled')

    def on_folder_mode(self):
        self.send_cmd('folder_mode')

    def _jk_refresh_queue(self, m, free):
        q = m.get('queue') or []
        key = (tuple((x.get('name'), x.get('count'), x.get('start')) for x in q), bool(m.get('queue_run')))
        if key != self.jk_qcache:
            self.jk_qcache = key
            sel = self.jk_qlist.curselection()
            self.jk_qlist.delete(0, 'end')
            for n, x in enumerate(q, 1):
                st = f"(from track {x['start']})" if x.get('start') else ''
                self.jk_qlist.insert('end', f"{n}.  {plain(x.get('name') or '')}  {st}  {x.get('count', '?')} tracks")
            if sel and sel[0] < len(q):
                self.jk_qlist.selection_set(sel[0])
        if not q:
            note = 'There is no reservation. Select albums and press "Add to reservation".'
        elif m.get('queue_run'):
            note = f'Reservation: {len(q)} — when the current album ends, the next one starts automatically.'
        elif m.get('local_session'):
            note = f'Reservation: {len(q)} — the current playback does not end by itself, so press "Play reservation" to start (the current playback stops).'
        else:
            note = f'Reservation: {len(q)} — press "▶ Play reservation" to start from the top, in order.'
        self.jk_qhead.config(text=note)
        sel = self.jk_qlist.curselection()
        have = bool(q)
        self.jk_q_clr.config(state='normal' if (free and have) else 'disabled')
        self.jk_q_del.config(state='normal' if (free and sel) else 'disabled')
        self.jk_q_up.config(state='normal' if (free and sel and sel[0] > 0) else 'disabled')
        self.jk_q_dn.config(state='normal' if (free and sel and sel[0] < len(q) - 1) else 'disabled')
        self.jk_q_now.config(state='normal' if (free and have and (m.get('at_menu') or m.get('local_session')) and not m.get('queue_run')
                                                 and not m.get('jacket_loop')) else 'disabled')

    def _jk_queue_add(self):
        if not self.jk_picked:
            return
        self.send_cmd('queue_add', items=[{'folder': a['folder'], 'name': a.get('name') or ''} for a in self.jk_picked])

    def _jk_q_move(self, d):
        sel = self.jk_qlist.curselection()
        if sel:
            self.send_cmd('queue_move', index=sel[0], to=sel[0] + d)
            self.jk_qlist.selection_clear(0, 'end')
            self.jk_qlist.selection_set(max(0, sel[0] + d))

    def _jk_q_remove(self):
        sel = self.jk_qlist.curselection()
        if sel:
            self.send_cmd('queue_remove', index=sel[0])

    def _jk_play(self, start=None):
        a = self.jk_sel
        if not a or not self._jk_can_start():
            return
        kw = {'kind': 'album', 'value': a['folder']}
        if start:
            kw['start'] = int(start)
        self.send_cmd('source', **kw)

    def _jk_pick_start(self):
        a = self.jk_sel
        info = read_info()
        if not a or not info or not self._jk_can_start():
            return
        self.set_status('Getting the track list…')

        def work():
            try:
                r = QjiClient(info).request('POST', '/cmd', dict(action='jacket_tracks', folder=a['folder']), timeout=30)
                if r.get('result') == 'ok':
                    self.q.put(('jk_tracks', a, r))
                else:
                    self.q.put(('jk_tracks_err', str(r.get('error'))))
            except Exception as e:
                self.q.put(('jk_tracks_err', str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _jk_tracks_dialog(self, a, r):
        self.set_status('')
        top = tk.Toplevel(self.root)
        _match_topmost(top, self.root)
        self.jk_dialog = top
        top.title('Choose a start track')
        top.configure(bg=PANEL)
        top.transient(self.root)
        self._label(top, plain(a.get('name') or ''), bold=True, anchor='w', wraplength=420, justify='left').pack(fill='x', padx=12, pady=(10, 4))
        lf = tk.Frame(top, bg=PANEL)
        lf.pack(fill='both', expand=True, padx=12)
        sb = tk.Scrollbar(lf, orient='vertical')
        lb = tk.Listbox(lf, bg=BG, fg=FG, selectbackground=ACCENT, selectforeground=FG, highlightthickness=0,
                        relief='flat', width=52, height=14, activestyle='none', yscrollcommand=sb.set, exportselection=False)
        sb.config(command=lb.yview)
        sb.pack(side='right', fill='y')
        lb.pack(side='left', fill='both', expand=True)
        for t in r.get('tracks') or []:
            lb.insert('end', f"{t['n']:>2}.  {plain(t.get('title') or '')}" + (f"  —  {plain(t['artist'])}" if t.get('artist') else ''))
        lb.selection_set(0)
        self.jk_dialog_lb = lb

        def go(e=None):
            sel = lb.curselection()
            n = (sel[0] + 1) if sel else 1
            top.destroy()
            self._jk_play(start=n)
        lb.bind('<Double-Button-1>', go)
        bf = tk.Frame(top, bg=PANEL)
        bf.pack(fill='x', padx=12, pady=10)
        self._button(bf, '▶  Play from this track', go, bg=ACCENT).pack(side='left', fill='x', expand=True, padx=(0, 4))
        self._button(bf, 'Cancel', top.destroy).pack(side='left', fill='x', expand=True, padx=(4, 0))
        self.jk_dialog_go = go

    def on_source(self, kind):
        self.send_cmd('source', kind=kind)

    def on_to_menu(self):
        self.send_cmd('to_menu')

    # ---------- スレッド連携 ----------
    def _poll_loop(self):
        while not self.stop_ev.is_set():
            info = read_info()
            st, err = None, None
            if info:
                try:
                    st = QjiClient(info).request('GET', '/api/state', timeout=4)
                except urllib.error.HTTPError as e:
                    err = f'HTTP {e.code}'
                except Exception as e:
                    err = str(e)
            self.q.put(('state', st, err))
            self.stop_ev.wait(1.0)

    def _pump(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m[0] == 'state':
                    if m[1] is None and self.connected and self.misses < 4:
                        # 一時的な途切れ(音場切替中など)では、画面を消さずに様子を見る
                        self.misses += 1
                        self.conn_lbl.config(text='◌ Reconnecting…', fg=AMBER)
                    else:
                        self.misses = 0
                        self.apply_state(m[1], m[2])
                elif m[0] == 'dacs':
                    self._fill_dacs(m[1])
                elif m[0] == 'jacket':
                    self._show_jacket(m[1])
                elif m[0] == 'field_done':
                    self.set_status(self._field_message(m[1]))
                    if m[1].get('field'):
                        self._apply_field(m[1]['field'])
                elif m[0] == 'field_err':
                    self.set_status(f'Communication error: {m[1]}')
                elif m[0] == 'filter_done':
                    self.set_status(self._filter_message(m[1]))
                    self._apply_filter(m[1].get('filter'))
                elif m[0] == 'filter_err':
                    self.set_status(f'Communication error: {m[1]}')
                elif m[0] == 'opts':
                    self._on_opts(m[1], m[2], m[3])
                elif m[0] == 'opts_err':
                    if m[1] == self.cond_kind:
                        self.cond_info.config(text=f'Could not get the candidates: {m[2]}', fg=AMBER)
                elif m[0] == 'prev':
                    self._on_prev(m[1], m[2], m[3])
                elif m[0] == 'prev_err':
                    if m[1] == self.prev_seq and m[2] == self.srch_kind:
                        self.prev_res = None
                        self.srch_info.config(text=f'Could not look it up: {m[3]}', fg=AMBER)
                        self._refresh_search_play()
                elif m[0] == 'mopts':
                    self._on_mopts(m[1], m[2])
                elif m[0] == 'favs':
                    self._on_favs(m[1])
                elif m[0] == 'favs_err':
                    if self.srch_kind == 'favorites':
                        self.srch_info.config(text=f'Could not get the favorites: {m[1]}', fg=AMBER)
                elif m[0] in ('jk_prog', 'jk_done', 'jk_err', 'jk_thumb', 'jk_opts', 'jk_tracks', 'jk_tracks_err'):
                    self._jk_message(m)
                elif m[0] == 'gen':
                    self._on_gen(m[1], m[2])
                elif m[0] == 'gen_err':
                    if m[1] == 'dac_list':
                        self.dac_fetching = False
                        self.dac_loaded = True
                        self.dac_sel.config(values=[])
                        self.dac_sel.set('')
                        self.refresh_buttons()
                    if m[1] == 'radio_list':
                        self.radio_fetching = False
                        self.radio_retry_at = time.time() + 10.0     # 失敗したら少し間をあけて読み直す
                    self.set_status(f'Communication error: {m[2]}')
                elif m[0] == 'cmd_done':
                    self.cmd_busy = False
                    if m[1] == 'gapless' and isinstance(m[3], dict) and 'gapless' in m[3] and isinstance(self.state, dict):
                        self.state['gapless'] = bool(m[3]['gapless'])
                    if m[1] == 'dac_set':
                        self.dac_loaded = False      # 候補の「◀ 現在」の印を取り直す
                        if isinstance(m[3], dict) and 'output' in m[3] and isinstance(self.state, dict):
                            self.state['output'] = m[3]['output']
                    self.set_status(self._cmd_message(m[1], m[2], m[3]))
                    self.refresh_buttons()
                elif m[0] == 'cmd_err':
                    self.cmd_busy = False
                    if m[1] == 'quit':        # 終了の最中に接続が切れた(終了できたかは、接続の状態で分かる)
                        self.quit_requested = False
                    self.set_status(f'Communication error: {m[2]}')
                    self.refresh_buttons()
        except queue.Empty:
            pass
        if not self.stop_ev.is_set():
            self.root.after(100, self._pump)

    def on_close(self):
        self.stop_ev.set()
        self.root.destroy()


def main():
    if '--version' in sys.argv:
        print(f'QjiDSP Control {GUI_VERSION}')
        return
    if '--install-launcher' in sys.argv:
        print('Registered in the menu:', install_launcher())
        print('"QjiDSP Control" appears in the application menu under "Sound & Video" and similar categories.')
        return
    if '--uninstall-launcher' in sys.argv:
        print('Unregistered.' if uninstall_launcher() else 'No registration was found.')
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
