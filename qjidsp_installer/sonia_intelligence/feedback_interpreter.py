"""
feedback_interpreter.py — Sonia Intelligence
自然言語フィードバック → ffmpegパラメータ差分変換

「ピアノをもっと前に」「響きをもっと」「温かみを」という
人間の耳の言葉を、具体的なパラメータ変化量に翻訳する。

このモジュールがSoniaに「耳を与える」。
"""

import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ParamDelta:
    """
    パラメータの変化量。
    正の値は増加、負の値は減少を意味する。
    """
    # EQ deltas
    eq_sub_bass: float = 0.0    # 40 Hz
    eq_bass: float = 0.0        # 80 Hz
    eq_low_mid: float = 0.0     # 200 Hz
    eq_mid: float = 0.0         # 500 Hz
    eq_upper_mid: float = 0.0   # 1kHz
    eq_presence: float = 0.0    # 2kHz
    eq_high_mid: float = 0.0    # 4kHz
    eq_air_low: float = 0.0     # 6kHz
    eq_air: float = 0.0         # 10kHz
    eq_air_high: float = 0.0    # 16kHz

    # Acoustic space deltas
    rt60_delta: float = 0.0         # 残響時間 (秒)
    pre_delay_delta: float = 0.0    # プリディレイ (ms)
    side_ratio_delta: float = 0.0   # サイド反射 (0〜1)
    ceiling_ratio_delta: float = 0.0
    wet_delta: float = 0.0          # ウェット量 (0〜1)

    # Dynamics deltas
    compressor_threshold_delta: float = 0.0  # dB
    compressor_ratio_delta: float = 0.0
    compressor_release_delta: float = 0.0    # ms
    compressor_makeup_delta: float = 0.0     # dB

    # Instrument focus deltas
    foreground_db_delta: float = 0.0

    # Confidence (0〜1): AIがどの程度確信を持って変換したか
    confidence: float = 1.0

    # 解釈の説明（デバッグ・UI表示用）
    interpretation: str = ""
    matched_patterns: list = field(default_factory=list)

    def is_empty(self) -> bool:
        """変化量がすべてゼロかどうか"""
        numeric_fields = [
            self.eq_sub_bass, self.eq_bass, self.eq_low_mid, self.eq_mid,
            self.eq_upper_mid, self.eq_presence, self.eq_high_mid,
            self.eq_air_low, self.eq_air, self.eq_air_high,
            self.rt60_delta, self.pre_delay_delta, self.side_ratio_delta,
            self.ceiling_ratio_delta, self.wet_delta,
            self.compressor_threshold_delta, self.compressor_ratio_delta,
            self.compressor_release_delta, self.compressor_makeup_delta,
            self.foreground_db_delta,
        ]
        return all(v == 0.0 for v in numeric_fields)

    def scale(self, factor: float) -> "ParamDelta":
        """強度スケーリング（「もっと」「少し」の強弱調整用）"""
        d = ParamDelta()
        for f in self.__dataclass_fields__:
            val = getattr(self, f)
            if isinstance(val, float) and f not in ("confidence",):
                setattr(d, f, val * factor)
        d.confidence = self.confidence
        d.interpretation = self.interpretation
        d.matched_patterns = self.matched_patterns
        return d

    def combine(self, other: "ParamDelta") -> "ParamDelta":
        """2つのParamDeltaを合成する"""
        d = ParamDelta()
        for f in self.__dataclass_fields__:
            va = getattr(self, f)
            vb = getattr(other, f)
            if isinstance(va, float) and f not in ("confidence",):
                setattr(d, f, va + vb)
        d.confidence = min(self.confidence, other.confidence)
        d.interpretation = f"{self.interpretation} / {other.interpretation}"
        d.matched_patterns = self.matched_patterns + other.matched_patterns
        return d


# ══════════════════════════════════════════════════════
# フィードバックパターン辞書
# ══════════════════════════════════════════════════════

class FeedbackPattern:
    """一つのフィードバックパターンとその変換定義"""
    def __init__(self, keywords: list[str], delta: ParamDelta, description: str):
        self.keywords = keywords
        self.delta = delta
        self.description = description

    def matches(self, text: str) -> bool:
        return any(kw in text for kw in self.keywords)


# ─── 強度修飾子 ──────────────────────────────────────
INTENSITY_MODIFIERS = {
    "もっと": 1.4,
    "もう少し": 0.6,
    "かなり": 1.8,
    "少し": 0.5,
    "ちょっと": 0.5,
    "大幅に": 2.0,
    "わずかに": 0.3,
    "significantly": 1.8,
    "slightly": 0.5,
    "a bit": 0.5,
    "more": 1.2,
    "a little": 0.4,
    "much more": 1.8,
}

# ─── メインパターンリスト ─────────────────────────────
FEEDBACK_PATTERNS: list[FeedbackPattern] = [

    # ── ピアノ関連 ──────────────────────────────

    FeedbackPattern(
        keywords=["ピアノを前に", "ピアノが前", "ピアノが引っ込", "ピアノを出して",
                  "ピアノを前", "ピアノ 前に", "ピアノ前に",
                  "piano forward", "bring out the piano", "piano more present"],
        delta=ParamDelta(
            eq_presence=+2.0, eq_upper_mid=+1.0,
            foreground_db_delta=+1.5,
            confidence=0.95
        ),
        description="Move the piano to the front of the sound field"
    ),

    FeedbackPattern(
        keywords=["ピアノの響き", "ピアノが響", "ピアノの余韻", "ピアノの残響",
                  "piano resonance", "piano bloom", "piano sustain"],
        delta=ParamDelta(
            rt60_delta=+0.30, side_ratio_delta=+0.08,
            wet_delta=+0.04, pre_delay_delta=+3.0,
            eq_low_mid=+1.0,
            confidence=0.90
        ),
        description="Enrich the piano's resonance and decay"
    ),

    FeedbackPattern(
        keywords=["ピアノの芯", "打鍵の輝き", "鍵盤の", "ピアノが硬",
                  "piano attack", "piano clarity", "piano brightness"],
        delta=ParamDelta(
            eq_presence=+1.5, eq_high_mid=+1.0,
            compressor_release_delta=-50,
            confidence=0.88
        ),
        description="Emphasize the core and brilliance of the piano attack"
    ),

    # ── 弦楽器関連 ──────────────────────────────

    FeedbackPattern(
        keywords=["弦が薄い", "弦をもっと", "ヴァイオリンが", "弦楽器の",
                  "strings thin", "more strings", "violin more"],
        delta=ParamDelta(
            eq_upper_mid=+1.5, eq_mid=+1.0, eq_presence=+1.0,
            confidence=0.88
        ),
        description="Strengthen the presence of the strings"
    ),

    FeedbackPattern(
        keywords=["弦の艶", "弦の輝き", "ヴァイオリンの艶", "弦が光る",
                  "string sheen", "violin shine", "strings sparkle"],
        delta=ParamDelta(
            eq_presence=+2.0, eq_air_low=+1.5,
            compressor_release_delta=+80,
            confidence=0.90
        ),
        description="Emphasize the sheen and brilliance of the strings"
    ),

    FeedbackPattern(
        keywords=["チェロ", "低弦", "コントラバス", "cello", "bass strings"],
        delta=ParamDelta(
            eq_low_mid=+2.0, eq_bass=+1.0,
            confidence=0.85
        ),
        description="Strengthen the presence of the cellos and low strings"
    ),

    # ── 音響空間関連 ──────────────────────────────

    FeedbackPattern(
        keywords=["ホールの奥行き", "空間が広", "ホール感", "奥行き", "遠くに",
                  "hall depth", "spacious", "more hall", "deeper"],
        delta=ParamDelta(
            rt60_delta=+0.40, pre_delay_delta=+5.0,
            side_ratio_delta=+0.10, ceiling_ratio_delta=+0.08,
            wet_delta=+0.04,
            confidence=0.92
        ),
        description="Expand the hall's depth and sense of space"
    ),

    FeedbackPattern(
        keywords=["残響が長", "残響をもっと", "響きが長", "残響を増",
                  "more reverb", "longer reverb", "more bloom"],
        delta=ParamDelta(
            rt60_delta=+0.50, wet_delta=+0.05,
            confidence=0.93
        ),
        description="Lengthen the reverberation time"
    ),

    FeedbackPattern(
        keywords=["残響が短", "残響を減", "響きが短", "デッドに", "近くに",
                  "less reverb", "shorter reverb", "drier", "more intimate"],
        delta=ParamDelta(
            rt60_delta=-0.40, wet_delta=-0.05, pre_delay_delta=-4.0,
            confidence=0.92
        ),
        description="Shorten the reverberation time and bring the sound closer"
    ),

    FeedbackPattern(
        keywords=["包まれ感", "囲まれ", "音に包", "サラウンド感",
                  "enveloping", "surrounded", "immersive"],
        delta=ParamDelta(
            side_ratio_delta=+0.15, ceiling_ratio_delta=+0.10,
            wet_delta=+0.05, rt60_delta=+0.20,
            confidence=0.85
        ),
        description="Strengthen the 360-degree envelopment"
    ),

    # ── 音質・テクスチャー関連 ────────────────────

    FeedbackPattern(
        keywords=["温かみ", "温かく", "暖かい", "暖かみ", "温もり",
                  "warmer", "warmth", "more warmth"],
        delta=ParamDelta(
            eq_low_mid=+1.5, eq_bass=+0.5,
            eq_air=-1.0, eq_air_high=-0.5,
            confidence=0.88
        ),
        description="Add warmth to the sound"
    ),

    FeedbackPattern(
        keywords=["艶を", "艶が", "艶やか", "光沢", "伸び", "伸びを",
                  "silky", "smooth", "lush", "velvety"],
        delta=ParamDelta(
            eq_presence=+1.0, eq_upper_mid=+1.0,
            compressor_release_delta=+100,
            compressor_ratio_delta=-0.3,
            confidence=0.85
        ),
        description="Bring out the sheen and extension of the sound"
    ),

    FeedbackPattern(
        keywords=["空気感", "空気の", "抜けを", "軽さ", "透明感",
                  "airy", "transparent", "open", "breathable"],
        delta=ParamDelta(
            eq_air=+2.0, eq_air_low=+1.5, eq_air_high=+1.0,
            eq_bass=-0.5,
            confidence=0.87
        ),
        description="Improve the transparency and airiness of the sound field"
    ),

    FeedbackPattern(
        keywords=["低音が重", "低音が多", "低音が強", "ドンシャリ", "低音を減",
                  "too much bass", "bass heavy", "reduce bass", "less bass"],
        delta=ParamDelta(
            eq_sub_bass=-2.0, eq_bass=-2.5, eq_low_mid=-1.0,
            confidence=0.90
        ),
        description="Reduce the bass"
    ),

    FeedbackPattern(
        keywords=["低音を増", "低音が少", "低音が薄", "もっと低音",
                  "more bass", "bass thin", "need more bass"],
        delta=ParamDelta(
            eq_bass=+2.0, eq_low_mid=+1.0,
            confidence=0.88
        ),
        description="Strengthen the bass"
    ),

    FeedbackPattern(
        keywords=["明瞭度", "明瞭に", "クリアに", "くっきり", "はっきり",
                  "clarity", "clearer", "more definition", "crisper"],
        delta=ParamDelta(
            eq_upper_mid=+1.5, eq_presence=+1.0,
            compressor_release_delta=-60,
            wet_delta=-0.03,
            confidence=0.87
        ),
        description="Improve clarity"
    ),

    FeedbackPattern(
        keywords=["圧迫感", "詰まった", "窮屈", "苦しい",
                  "congested", "compressed", "stuffy"],
        delta=ParamDelta(
            compressor_ratio_delta=-0.5, compressor_threshold_delta=-3.0,
            eq_mid=-1.0,
            confidence=0.82
        ),
        description="Ease the compressor to relieve the sense of pressure"
    ),

    # ── 声楽・ヴォーカル関連 ──────────────────────

    FeedbackPattern(
        keywords=["声を前に", "ボーカルを前", "歌声を", "声が引っ込",
                  "vocal forward", "bring out vocals", "voice more present"],
        delta=ParamDelta(
            eq_mid=+2.0, eq_upper_mid=+1.5,
            foreground_db_delta=+2.0,
            confidence=0.92
        ),
        description="Move the vocals to the front"
    ),

    FeedbackPattern(
        keywords=["歌詞が聞こえ", "子音が", "言葉が", "歌詞を明瞭",
                  "lyrics clearer", "diction", "consonants"],
        delta=ParamDelta(
            eq_presence=+2.0, eq_high_mid=+1.0,
            confidence=0.88
        ),
        description="Improve lyric intelligibility"
    ),

    # ── オーケストラ全体 ──────────────────────────

    FeedbackPattern(
        keywords=["バランスが悪", "バランスを", "オケが", "全体的に",
                  "balance", "orchestra balance"],
        delta=ParamDelta(
            compressor_makeup_delta=0.0,
            confidence=0.50  # 低信頼度（曖昧な指示）
        ),
        description="Balance adjustment (more information needed)"
    ),
]


# ══════════════════════════════════════════════════════
# メイン解釈エンジン
# ══════════════════════════════════════════════════════

def interpret_feedback(text: str) -> Optional[ParamDelta]:
    """
    自然言語フィードバックをParamDeltaに変換する。

    Args:
        text: ユーザーの自然言語フィードバック
              例: "ピアノをもっと前に出してください"

    Returns:
        ParamDelta: パラメータ変化量。マッチなしの場合はNone。
    """
    normalized = text.lower().strip()

    # 強度修飾子の検出
    intensity_factor = 1.0
    for word, factor in INTENSITY_MODIFIERS.items():
        if word in normalized:
            intensity_factor = factor
            break

    # マッチング用：修飾語を除去した簡略版も作成
    simplified = normalized
    for filler in ['もっと', 'もう少し', 'かなり', 'ちょっと',
                   '出してほしいです', '出してほしい', '出してください', '出して',
                   'してほしいです', 'してほしい', 'ください', '下さい']:
        simplified = simplified.replace(filler, '')
    simplified = simplified.strip()

    # パターンマッチング（通常テキスト + 簡略テキストの両方でチェック）
    matched_patterns = []
    combined_delta = None

    for pattern in FEEDBACK_PATTERNS:
        if pattern.matches(normalized) or pattern.matches(simplified):
            matched_patterns.append(pattern.description)
            delta = pattern.delta.scale(intensity_factor)

            if combined_delta is None:
                combined_delta = delta
            else:
                combined_delta = combined_delta.combine(delta)

    if combined_delta is None:
        return None

    combined_delta.matched_patterns = matched_patterns
    combined_delta.interpretation = " + ".join(matched_patterns)

    return combined_delta


def describe_delta(delta: ParamDelta) -> str:
    """
    ParamDeltaを人間が読める形で説明する（UI表示用）。
    """
    lines = []

    if delta.eq_presence != 0:
        sign = "+" if delta.eq_presence > 0 else ""
        lines.append(f"EQ 2kHz (piano brilliance / string sheen): {sign}{delta.eq_presence:.1f}dB")
    if delta.eq_upper_mid != 0:
        sign = "+" if delta.eq_upper_mid > 0 else ""
        lines.append(f"EQ 1kHz (clarity): {sign}{delta.eq_upper_mid:.1f}dB")
    if delta.eq_bass != 0:
        sign = "+" if delta.eq_bass > 0 else ""
        lines.append(f"EQ 80Hz (bass): {sign}{delta.eq_bass:.1f}dB")
    if delta.eq_air != 0:
        sign = "+" if delta.eq_air > 0 else ""
        lines.append(f"EQ 10kHz (air): {sign}{delta.eq_air:.1f}dB")
    if delta.rt60_delta != 0:
        sign = "+" if delta.rt60_delta > 0 else ""
        lines.append(f"Reverberation time: {sign}{delta.rt60_delta:.2f}s")
    if delta.wet_delta != 0:
        sign = "+" if delta.wet_delta > 0 else ""
        lines.append(f"Reverb amount: {sign}{delta.wet_delta:.2f}")
    if delta.foreground_db_delta != 0:
        sign = "+" if delta.foreground_db_delta > 0 else ""
        lines.append(f"Instrument focus: {sign}{delta.foreground_db_delta:.1f}dB")
    if delta.compressor_ratio_delta != 0:
        sign = "+" if delta.compressor_ratio_delta > 0 else ""
        lines.append(f"Compressor ratio: {sign}{delta.compressor_ratio_delta:.1f}")

    if not lines:
        return "(no change)"

    return "\n".join(lines)


if __name__ == "__main__":
    print("=== Sonia Intelligence — Feedback Interpreter ===\n")

    test_inputs = [
        "ピアノをもっと前に出してほしいです",
        "ピアノの響きをもっと豊かに",
        "ホールの奥行きを出してください",
        "もう少し温かみを加えて",
        "弦の艶をかなり強調してほしい",
        "低音が重すぎる",
        "もっと空気感を",
        "この曲いいね",  # マッチなし
    ]

    for text in test_inputs:
        delta = interpret_feedback(text)
        print(f"入力: 「{text}」")
        if delta:
            print(f"  解釈: {delta.interpretation}")
            print(f"  信頼度: {delta.confidence:.0%}")
            print(f"  変化量:\n    " + describe_delta(delta).replace("\n", "\n    "))
        else:
            print("  → パターンマッチなし（Claude APIにフォールバック）")
        print()
