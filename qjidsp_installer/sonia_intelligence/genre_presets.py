"""
genre_presets.py — Sonia Intelligence
ジャンル・楽器編成別の初期パラメータプリセット

各プリセットはAI初期プロファイル生成の「骨格」として機能し、
フィードバックループによって個人の美学に育てられていく。
"""

from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class InstrumentFocus:
    """楽器フォーカス設定 — 特定楽器を音場の前景に置く"""
    instrument: str = "none"          # piano / violin / cello / voice / brass / ...
    foreground_db: float = 0.0        # 前景化量 (0〜+6dB)
    focus_eq_band: str = "presence"   # フォーカスのEQバンド
    focus_eq_gain: float = 0.0        # フォーカスEQゲイン
    blend_mode: str = "ensemble"      # "solo_focus" / "ensemble_blend"


@dataclass
class GenrePreset:
    """
    ジャンル・楽器編成別の完全パラメータプリセット。
    acoustic_spaceの名前はacoustic_spaces.pyのキーを参照。
    """
    name: str
    display_name: str
    description: str

    # 音響空間
    acoustic_space: str = "musikverein"

    # EQ (各バンドのゲイン dB、デフォルトは0)
    eq: dict = field(default_factory=dict)

    # Dynamics
    compressor_threshold_db: float = -20.0
    compressor_ratio: float = 2.0
    compressor_attack_ms: float = 100.0
    compressor_release_ms: float = 400.0
    compressor_makeup_db: float = 0.0

    # Limiter
    limiter_limit_db: float = -1.5
    limiter_attack_ms: float = 8.0
    limiter_release_ms: float = 80.0

    # 楽器フォーカス
    instrument_focus: InstrumentFocus = field(default_factory=InstrumentFocus)

    # マッチングルール（楽曲メタデータとの照合用）
    match_tags: list = field(default_factory=list)
    match_period: list = field(default_factory=list)
    match_instrumentation: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ══════════════════════════════════════════════════════
# ジャンルプリセット定義
# ══════════════════════════════════════════════════════

GENRE_PRESETS: dict[str, GenrePreset] = {

    # ─── クラシック — ピアノ系 ────────────────────────

    "piano_concerto_romantic": GenrePreset(
        name="piano_concerto_romantic",
        display_name="Romantic piano concerto",
        description="Chopin, Liszt, Rachmaninoff, etc. Piano in front, with a rich dialogue with the orchestra.",
        acoustic_space="musikverein",
        eq={
            "sub_bass": -1.0,
            "bass": 0.0,
            "low_mid": +1.0,    # ピアノ低音域の温かみ
            "presence": +2.0,   # ピアノの打鍵の輝き
            "air": +1.0,
        },
        compressor_threshold_db=-22, compressor_ratio=2.0,
        compressor_attack_ms=200, compressor_release_ms=600,
        instrument_focus=InstrumentFocus(
            instrument="piano", foreground_db=2.5,
            focus_eq_band="presence", focus_eq_gain=1.5,
            blend_mode="solo_focus"
        ),
        match_tags=["piano concerto", "ピアノ協奏曲"],
        match_period=["romantic", "late_romantic"],
        match_instrumentation=["piano", "orchestra"],
    ),

    "piano_concerto_modern": GenrePreset(
        name="piano_concerto_modern",
        display_name="Modern piano concerto",
        description="Ravel, Prokofiev, Bartók, etc. Emphasis on clarity and sharp rhythm.",
        acoustic_space="carnegie_hall",
        eq={
            "bass": -0.5,
            "upper_mid": +1.5,  # 近現代の明瞭度
            "presence": +2.5,   # ピアノの打鍵の鋭さ
            "air": +1.5,
        },
        compressor_threshold_db=-20, compressor_ratio=2.2,
        compressor_attack_ms=80, compressor_release_ms=350,
        instrument_focus=InstrumentFocus(
            instrument="piano", foreground_db=3.0,
            focus_eq_band="presence", focus_eq_gain=2.0,
            blend_mode="solo_focus"
        ),
        match_tags=["piano concerto"],
        match_period=["modern", "20th_century", "contemporary"],
        match_instrumentation=["piano", "orchestra"],
    ),

    "piano_solo_intimate": GenrePreset(
        name="piano_solo_intimate",
        display_name="Solo piano (intimate)",
        description="Chopin nocturnes, Schubert sonatas, etc. Emphasis on closeness and delicate resonance.",
        acoustic_space="small_chamber",
        eq={
            "sub_bass": -1.5,
            "low_mid": +1.5,    # ペダルの余韻
            "mid": +1.0,
            "presence": +1.5,
            "air": +2.0,        # 鍵盤の空気感
        },
        compressor_threshold_db=-24, compressor_ratio=1.6,
        compressor_attack_ms=300, compressor_release_ms=800,
        instrument_focus=InstrumentFocus(
            instrument="piano", foreground_db=0.0,
            blend_mode="ensemble"
        ),
        match_tags=["piano solo", "nocturne", "sonata"],
        match_instrumentation=["piano"],
    ),

    # ─── クラシック — 弦楽系 ─────────────────────────

    "string_quartet": GenrePreset(
        name="string_quartet",
        display_name="String quartet",
        description="Haydn, Beethoven, Schubert, etc. Four-voice blend and intimacy.",
        acoustic_space="small_chamber",
        eq={
            "bass": -1.0,
            "low_mid": +1.5,    # チェロの胴鳴り
            "mid": +1.0,        # ヴィオラの中域
            "upper_mid": +1.5,  # ヴァイオリンの輝き
            "presence": +1.0,
        },
        compressor_threshold_db=-20, compressor_ratio=1.8,
        compressor_attack_ms=150, compressor_release_ms=500,
        instrument_focus=InstrumentFocus(blend_mode="ensemble"),
        match_tags=["string quartet", "弦楽四重奏"],
        match_instrumentation=["violin", "viola", "cello"],
    ),

    "symphony_full": GenrePreset(
        name="symphony_full",
        display_name="Symphony (full orchestra)",
        description="Brahms, Bruckner, Mahler, etc. Vast sound field and rich dynamics.",
        acoustic_space="concertgebouw",
        eq={
            "sub_bass": +0.5,
            "bass": +1.0,       # 低弦とティンパニ
            "low_mid": +0.5,
            "mid": 0.0,
            "air": +1.0,        # 木管の高域
        },
        compressor_threshold_db=-26, compressor_ratio=1.8,
        compressor_attack_ms=400, compressor_release_ms=1000,
        instrument_focus=InstrumentFocus(blend_mode="ensemble"),
        match_tags=["symphony", "交響曲"],
        match_instrumentation=["orchestra"],
    ),

    "violin_concerto": GenrePreset(
        name="violin_concerto",
        display_name="Violin concerto",
        description="Beethoven, Brahms, Tchaikovsky, etc. Violin in front.",
        acoustic_space="berliner_philharmonie",
        eq={
            "bass": -0.5,
            "upper_mid": +2.0,  # ヴァイオリン音域
            "presence": +2.5,   # 弦の艶
            "air": +2.0,
        },
        compressor_threshold_db=-20, compressor_ratio=2.0,
        compressor_attack_ms=150, compressor_release_ms=500,
        instrument_focus=InstrumentFocus(
            instrument="violin", foreground_db=2.5,
            focus_eq_band="upper_mid", focus_eq_gain=2.0,
            blend_mode="solo_focus"
        ),
        match_tags=["violin concerto", "ヴァイオリン協奏曲"],
        match_instrumentation=["violin", "orchestra"],
    ),

    # ─── クラシック — 声楽系 ─────────────────────────

    "opera_aria": GenrePreset(
        name="opera_aria",
        display_name="Opera aria",
        description="Voice in front with rich hall reverberation. Brings out sheen while keeping the lyrics intelligible.",
        acoustic_space="carnegie_hall",
        eq={
            "low_mid": +1.0,    # 声の温かみ
            "mid": +1.5,        # 声の明瞭度
            "upper_mid": +1.0,
            "presence": +1.5,   # 歯音の明瞭度
            "air": +1.0,
        },
        compressor_threshold_db=-18, compressor_ratio=2.2,
        compressor_attack_ms=40, compressor_release_ms=250,
        instrument_focus=InstrumentFocus(
            instrument="voice", foreground_db=2.0,
            focus_eq_band="mid", focus_eq_gain=1.5,
            blend_mode="solo_focus"
        ),
        match_tags=["opera", "aria", "soprano", "tenor"],
        match_instrumentation=["voice", "orchestra"],
    ),

    # ─── ジャズ系 ────────────────────────────────────

    "jazz_trio": GenrePreset(
        name="jazz_trio",
        display_name="Jazz trio (piano / bass / drums)",
        description="Closeness and warmth. Emphasis on the presence of the upright bass and the sheen of the piano.",
        acoustic_space="jazz_club",
        eq={
            "sub_bass": -1.0,
            "bass": +2.0,       # ウッドベースの基音
            "low_mid": +1.5,    # ピアノの温かみ
            "mid": +0.5,
            "upper_mid": +1.0,
            "air": -1.0,        # 近接感を出すため高域を抑える
        },
        compressor_threshold_db=-16, compressor_ratio=2.5,
        compressor_attack_ms=30, compressor_release_ms=300,
        match_tags=["jazz", "jazz trio", "piano trio"],
        match_instrumentation=["piano", "bass", "drums"],
    ),

    "jazz_vocal": GenrePreset(
        name="jazz_vocal",
        display_name="Jazz vocal",
        description="Samara Joy, Diana Krall style. Makes the most of vocal sheen, microphone texture and proximity effect.",
        acoustic_space="jazz_club",
        eq={
            "bass": +1.0,       # 近接効果（マイクの低域ブースト）
            "low_mid": +1.5,    # 声の温かみ
            "mid": +2.0,        # 声の存在感
            "presence": +1.5,   # 子音の明瞭度
            "air": +0.5,
        },
        compressor_threshold_db=-14, compressor_ratio=2.0,
        compressor_attack_ms=20, compressor_release_ms=200,
        instrument_focus=InstrumentFocus(
            instrument="voice", foreground_db=2.5,
            focus_eq_band="mid", focus_eq_gain=2.0,
            blend_mode="solo_focus"
        ),
        match_tags=["jazz vocal", "vocal jazz"],
        match_instrumentation=["voice"],
    ),

    # ─── 汎用 ────────────────────────────────────────

    "default": GenrePreset(
        name="default",
        display_name="General-purpose preset",
        description="Default setting when the genre is not determined. Sonia's basic sound design.",
        acoustic_space="musikverein",
        eq={},
        compressor_threshold_db=-20, compressor_ratio=2.0,
        compressor_attack_ms=100, compressor_release_ms=400,
        match_tags=[],
    ),
}


# ══════════════════════════════════════════════════════
# ジャンル自動判定ロジック
# ══════════════════════════════════════════════════════

def detect_preset(
    genre: str = "",
    title: str = "",
    artist: str = "",
    album: str = "",
    instrumentation: list[str] | None = None,
    period: str = "",
    composer: str = "",
    performer: str = "",
    si_preset: str = "",   # music_mood_db.jsonから読んだ手動登録値
) -> str:
    """
    メタデータからプリセット名を自動判定（多言語・演奏者名対応強化版）。
    判定優先順位:
      0. si_preset フィールド（手動登録済みなら最優先）
      1. 曲名・アルバム名のキーワード
      2. 演奏者名からの楽器推定
      3. ジャンル名（多言語対応）
    """
    # ── 0. 手動登録プリセットが設定済みなら最優先 ────────────
    if si_preset and si_preset in GENRE_PRESETS:
        return si_preset

    text = f"{genre} {title} {artist} {album} {composer} {performer}".lower()
    title_l = title.lower()
    album_l = album.lower()
    instr = [i.lower() for i in (instrumentation or [])]

    # ── クラシックジャンル判定（多言語）────────────────────────
    CLASSICAL_GENRES = [
        "classical", "classique", "klassik", "classica",
        "クラシック", "古典", "classic"
    ]
    JAZZ_GENRES = ["jazz", "ジャズ", "bossa", "blues", "swing", "bebop"]
    is_classical = any(g in genre.lower() for g in CLASSICAL_GENRES)
    # ジャズ判定: ジャンル欄だけでなくタイトル・アルバム名も参照
    is_jazz = (any(g in genre.lower() for g in JAZZ_GENRES)
               or any(g in title_l for g in JAZZ_GENRES)
               or any(g in album_l for g in JAZZ_GENRES))

    # ── ジャズ（最優先で判定） ────────────────────────────────
    if is_jazz:
        VOCAL_WORDS = ["vocal", "voice", "singer", "chant", "chanson",
                       "ヴォーカル", "ボーカル", "歌"]
        if any(w in text for w in VOCAL_WORDS):
            return "jazz_vocal"
        return "jazz_trio"

    # ── ピアノ協奏曲 ──────────────────────────────────────────
    PIANO_CONCERTO_WORDS = [
        "piano concerto", "ピアノ協奏曲", "klavierkonzert",
        "concerto pour piano", "concerto per pianoforte",
        "concerto no", "piano con",
    ]
    if any(w in text for w in PIANO_CONCERTO_WORDS):
        # 協奏曲かつオーケストラが共演 → orchestraキーワードも参照
        MODERN_COMPOSERS = [
            "ravel", "bartók", "bartok", "prokofiev", "shostakovich",
            "shostakovitch", "stravinsky", "britten", "hindemith",
            "ラヴェル", "バルトーク", "プロコフィエフ"
        ]
        if (any(p in period.lower() for p in ["modern", "20th", "contemporary"])
                or any(c in text for c in MODERN_COMPOSERS)):
            return "piano_concerto_modern"
        return "piano_concerto_romantic"

    # ── ヴァイオリン協奏曲 ───────────────────────────────────
    if any(w in text for w in ["violin concerto", "ヴァイオリン協奏曲",
                                "violinkonzert", "concerto pour violon"]):
        return "violin_concerto"

    # ── 弦楽四重奏 ───────────────────────────────────────────
    if any(w in text for w in ["string quartet", "弦楽四重奏", "streichquartett",
                                "quatuor", "quartet", "quartett"]):
        return "string_quartet"

    # ── 室内楽全般（ピアノ三重奏・五重奏等） ────────────────
    CHAMBER_WORDS = [
        "piano trio", "ピアノ三重奏", "klaviertrio",
        "piano quartet", "ピアノ四重奏",
        "piano quintet", "ピアノ五重奏",
        "string trio", "弦楽三重奏",
        "string quintet", "弦楽五重奏", "streichquintett",
        "clarinet trio", "clarinet quintet",
        "horn trio", "horn quintet",
        "chamber", "kammermusik", "musique de chambre",
        "trio", "quintet", "sextet", "octet",
        "室内楽",
    ]
    if any(w in text for w in CHAMBER_WORDS):
        return "string_quartet"  # 室内楽は弦楽四重奏プリセット（小ホール）が最適

    # ── 交響曲・管弦楽 ───────────────────────────────────────
    SYMPHONY_WORDS = [
        "symphony", "symphonie", "sinfonie", "sinfonia",
        "交響曲", "orchestral", "philharmonic", "philharmonique",
        "overture", "ouverture", "tone poem", "poème",
    ]
    if any(w in text for w in SYMPHONY_WORDS):
        return "symphony_full"

    # ── オペラ・声楽 ─────────────────────────────────────────
    VOCAL_CLASSICAL = [
        "opera", "aria", "soprano", "tenor", "mezzo", "baritone",
        "lied", "lieder", "mélodie", "cantata", "oratorio",
        "mass", "messe", "requiem", "missa",
        "声楽", "歌曲", "カンタータ", "レクイエム"
    ]
    if any(w in text for w in VOCAL_CLASSICAL):
        return "opera_aria"

    # ── ピアノ独奏（タイトル・アルバムキーワード） ──────────
    PIANO_SOLO_TITLE_WORDS = [
        "nocturne", "nocturnes",
        "prélude", "préludes", "prelude", "preludes",
        "étude", "etude", "études", "etudes",
        "ballade", "ballades",
        "sonata", "sonate", "sonatine",
        "impromptu", "impromptus",
        "mazurka", "mazurkas",
        "waltz", "waltzes", "valse", "valses",
        "scherzo",
        "intermezzo", "intermezzi",
        "berceuse", "barcarolle",
        "fantasy", "fantaisie", "fantasie",
        "variation", "variations",
        "suite", "partita",
        "moment musical", "moments musicaux",
        "klavierstück", "klavierwerke",
        "piano works", "piano music", "piano pieces",
        "ピアノ曲", "ピアノ作品", "ピアノ小品",
    ]
    if any(w in title_l for w in PIANO_SOLO_TITLE_WORDS) or \
       any(w in album_l for w in PIANO_SOLO_TITLE_WORDS):
        # タイトルにオーケストラ関連語がなければピアノ独奏と判定
        ORCH_WORDS = ["orchestra", "philharmonic", "symphon", "concerto"]
        if not any(w in text for w in ORCH_WORDS):
            return "piano_solo_intimate"

    # ── 演奏者名からピアノ独奏を推定 ─────────────────────────
    # 著名ピアニスト名が演奏者欄にある場合はピアノ独奏とみなす
    KNOWN_PIANISTS = [
        "zimerman", "argerich", "pollini", "brendel", "ashkenazy",
        "rubinstein", "horowitz", "gould", "richter", "kissin",
        "pogorelich", "perahia", "lupu", "sokolov", "uchida",
        "radu lupu", "barenboim", "ax", "andsnes", "hewitt",
        "buniatishvili", "trifonov", "feinberg", "yuja wang",
        "内田光子", "ツィメルマン", "アルゲリッチ", "ポリーニ",
    ]
    performer_l = performer.lower()
    artist_l    = artist.lower()
    if any(p in performer_l or p in artist_l for p in KNOWN_PIANISTS):
        # ピアニスト演奏 + オーケストラ語なし → ピアノ独奏
        ORCH_WORDS = ["orchestra", "philharmonic", "symphon", "concerto",
                      "conducted", "conductor", "dirigent"]
        if not any(w in text for w in ORCH_WORDS):
            return "piano_solo_intimate"
        # オーケストラ語あり → 協奏曲
        MODERN_COMPOSERS = ["ravel", "bartók", "bartok", "prokofiev",
                            "shostakovich", "ラヴェル", "バルトーク"]
        if any(c in text for c in MODERN_COMPOSERS):
            return "piano_concerto_modern"
        return "piano_concerto_romantic"

    # ── クラシック汎用フォールバック ─────────────────────────
    if is_classical:
        # albumにオーケストラ語があれば交響曲系
        ORCH_WORDS = ["orchestra", "philharmonic", "symphon", "chamber"]
        if any(w in album_l for w in ORCH_WORDS):
            return "symphony_full"
        return "default"

    return "default"


def get_preset(name: str) -> GenrePreset:
    """プリセット取得。存在しない場合はdefaultを返す。"""
    return GENRE_PRESETS.get(name, GENRE_PRESETS["default"])


def list_presets() -> list[dict]:
    """利用可能なプリセット一覧（UI表示用）"""
    return [
        {
            "name": p.name,
            "display_name": p.display_name,
            "acoustic_space": p.acoustic_space,
            "description": p.description,
        }
        for p in GENRE_PRESETS.values()
    ]


if __name__ == "__main__":
    print("=== Sonia Intelligence — Genre Presets ===\n")
    for info in list_presets():
        print(f"  [{info['name']:35s}] space={info['acoustic_space']}")

    print("\n--- 自動判定テスト ---")
    tests = [
        dict(genre="Classical", title="Piano Concerto No.2", artist="Rachmaninoff"),
        dict(genre="Classical", title="Piano Concerto in G", artist="Ravel", period="modern"),
        dict(genre="Jazz", artist="Samara Joy", instrumentation=["voice"]),
        dict(genre="Classical", title="String Quartet No.14", artist="Schubert"),
    ]
    for t in tests:
        result = detect_preset(**t)
        print(f"  {t.get('title', t.get('artist', ''))} → [{result}]")
