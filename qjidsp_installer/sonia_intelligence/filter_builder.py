"""
filter_builder.py — Sonia Intelligence
GenrePreset + AcousticSpace + ProfileParams → ffmpegフィルターチェーン文字列

Soniaのplayback関数に渡す -af オプションの文字列を動的生成する。
既存のSonia filter chain（alimiter, acompressor, aecho等）と互換性を保つ。
"""

from dataclasses import dataclass, field
from typing import Optional

from acoustic_spaces import AcousticSpace, get_space, space_to_ffmpeg_params
from genre_presets import GenrePreset, get_preset


# EQバンド定義: バンド名 → (中心周波数Hz, 幅Hz)
EQ_BAND_SPECS = {
    "sub_bass":   (40,    60),
    "bass":       (80,    100),
    "low_mid":    (200,   160),
    "mid":        (500,   300),
    "upper_mid":  (1000,  500),
    "presence":   (2000,  800),
    "high_mid":   (4000,  1500),
    "air_low":    (6000,  2000),
    "air":        (10000, 3000),
    "air_high":   (16000, 4000),
}


@dataclass
class PlayerParams:
    """
    現在のプレーヤー状態パラメータ。
    profile_db.pyのCurrentParamsから渡される。
    """
    # EQ (各バンドゲイン dB)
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

    # Acoustic space
    acoustic_space: str = "musikverein"
    # Space overrides (フィードバックによる個別調整)
    rt60_override: Optional[float] = None
    wet_override: Optional[float] = None
    pre_delay_override: Optional[float] = None
    side_ratio_override: Optional[float] = None

    # Instrument focus
    instrument_focus_db: float = 0.0
    instrument_focus_band: str = "presence"
    instrument_focus_gain: float = 0.0

    # Musikverein hall simulation toggle (Vキー互換)
    hall_simulation: bool = True

    # Echo (ジャズヴォーカル用)
    echo_enabled: bool = False


def build_filter_chain(params: PlayerParams, sample_rate: int = 44100) -> str:
    """
    PlayerParamsからffmpeg -af フィルターチェーン文字列を生成する。

    Returns:
        str: -af オプションに渡す文字列
             例: "acompressor=...,equalizer=...,aecho=...,alimiter=..."
    """
    filters = []

    # ─── 1. EQフィルター ─────────────────────────────
    eq_filters = _build_eq_filters(params.eq)
    if eq_filters:
        filters.extend(eq_filters)

    # ─── 2. 楽器フォーカスEQ ─────────────────────────
    if abs(params.instrument_focus_db) > 0.01 or abs(params.instrument_focus_gain) > 0.01:
        focus_filters = _build_instrument_focus(params)
        filters.extend(focus_filters)

    # ─── 3. ダイナミクス (acompressor) ───────────────
    compressor = _build_compressor(params)
    filters.append(compressor)

    # ─── 4. 音響空間 (aecho) ─────────────────────────
    if params.hall_simulation:
        space_filters = _build_acoustic_space(params)
        filters.extend(space_filters)

    # ─── 5. ジャズヴォーカルエコー ───────────────────
    if params.echo_enabled:
        filters.append(_build_jazz_echo())

    # ─── 6. Limiter (最終段) ─────────────────────────
    limiter = _build_limiter(params)
    filters.append(limiter)

    return ",".join(filters)


def _build_eq_filters(eq: dict) -> list[str]:
    """EQバンドをffmpeg equalizerフィルターに変換"""
    result = []
    for band_name, gain_db in eq.items():
        if abs(gain_db) < 0.1:  # 無視できる小さな変化
            continue
        if band_name not in EQ_BAND_SPECS:
            continue
        freq, width = EQ_BAND_SPECS[band_name]
        result.append(f"equalizer=f={freq}:t=h:width={width}:g={gain_db:.1f}")
    return result


def _build_instrument_focus(params: PlayerParams) -> list[str]:
    """楽器フォーカス用EQ（前景化）"""
    result = []

    # 前景化: フォーカスバンドをブースト
    if abs(params.instrument_focus_gain) > 0.01:
        band = params.instrument_focus_band
        if band in EQ_BAND_SPECS:
            freq, width = EQ_BAND_SPECS[band]
            result.append(
                f"equalizer=f={freq}:t=h:width={width}:g={params.instrument_focus_gain:.1f}"
            )

    # フォーカスdBはvolume的な前景化
    # （実際はミックスバランス調整が理想だが、EQで近似）
    if abs(params.instrument_focus_db) > 0.01:
        # 存在感帯域全体を持ち上げる
        result.append(
            f"equalizer=f=2500:t=h:width=2000:g={params.instrument_focus_db * 0.5:.1f}"
        )

    return result


def _build_compressor(params: PlayerParams) -> str:
    """acompressorフィルター文字列を生成"""
    makeup = params.compressor_makeup_db
    return (
        f"acompressor="
        f"threshold={params.compressor_threshold_db:.0f}dB:"
        f"ratio={params.compressor_ratio:.1f}:"
        f"attack={params.compressor_attack_ms:.0f}:"
        f"release={params.compressor_release_ms:.0f}:"
        f"makeup={makeup:.1f}dB"
    )


def _build_acoustic_space(params: PlayerParams) -> list[str]:
    """
    AcousticSpaceをaechoフィルター群に変換。
    Early Reflections + Late Reverb の2段構成。
    """
    space = get_space(params.acoustic_space)
    if space is None:
        space = get_space("musikverein")

    # パラメータのオーバーライド適用
    if params.rt60_override is not None:
        space = space.clone_with(**{"reverb.rt60_sec": params.rt60_override})
    if params.pre_delay_override is not None:
        space = space.clone_with(**{"reverb.pre_delay_ms": params.pre_delay_override})
    if params.side_ratio_override is not None:
        space = space.clone_with(**{"early.side_ratio": params.side_ratio_override})

    p = space_to_ffmpeg_params(space)

    result = []

    # Room EQ（空間素材固有の周波数特性）
    room_eq_filters = _build_eq_filters(p.get("room_eq", {}))
    result.extend(room_eq_filters)

    # Early Reflections (aecho)
    wet = p["early_out_gain"]
    if wet > 0.01:
        result.append(
            f"aecho="
            f"in_gain={p['early_in_gain']:.2f}:"
            f"out_gain={wet:.2f}:"
            f"delays={p['early_delays']}:"
            f"decays={p['early_decays']}"
        )

    # Late Reverb (aecho 2段目)
    late_wet = p["late_out_gain"]
    if late_wet > 0.01:
        late_delay = p["late_delay"]
        late_decay = p["late_decay"]
        result.append(
            f"aecho="
            f"in_gain={p['late_in_gain']:.2f}:"
            f"out_gain={late_wet:.2f}:"
            f"delays={late_delay}:"
            f"decays={late_decay}"
        )

    # Air absorption (高域減衰: 空間の距離感)
    air_gain = p.get("air_absorption_gain", 0)
    if abs(air_gain) > 0.1:
        air_freq = p.get("air_absorption_freq", 8000)
        result.append(
            f"equalizer=f={air_freq}:t=h:width=4000:g={air_gain:.1f}"
        )

    return result


def _build_jazz_echo() -> str:
    """ジャズヴォーカルエコー（既存Sonia互換）"""
    return "aecho=0.8:0.7:60|100:0.3|0.2"


def _build_limiter(params: PlayerParams) -> str:
    """alimiterフィルター文字列（最終段）"""
    return (
        f"alimiter="
        f"limit={params.limiter_limit_db:.1f}dB:"
        f"attack={params.limiter_attack_ms:.0f}:"
        f"release={params.limiter_release_ms:.0f}:"
        f"level=disabled"
    )


# ══════════════════════════════════════════════════════
# プリセットからPlayerParamsを生成するヘルパー
# ══════════════════════════════════════════════════════

def params_from_preset(preset_name: str) -> PlayerParams:
    """GenrePreset名からPlayerParamsを生成"""
    preset = get_preset(preset_name)
    focus = preset.instrument_focus

    return PlayerParams(
        eq=preset.eq.copy(),
        compressor_threshold_db=preset.compressor_threshold_db,
        compressor_ratio=preset.compressor_ratio,
        compressor_attack_ms=preset.compressor_attack_ms,
        compressor_release_ms=preset.compressor_release_ms,
        acoustic_space=preset.acoustic_space,
        instrument_focus_db=focus.foreground_db,
        instrument_focus_band=focus.focus_eq_band,
        instrument_focus_gain=focus.focus_eq_gain,
    )


def apply_delta_to_params(params: PlayerParams, delta) -> PlayerParams:
    """
    ParamDelta (feedback_interpreter.py) をPlayerParamsに適用して
    新しいPlayerParamsを返す。
    """
    import copy
    p = copy.deepcopy(params)

    # EQ
    eq_delta_map = {
        "sub_bass": delta.eq_sub_bass,
        "bass": delta.eq_bass,
        "low_mid": delta.eq_low_mid,
        "mid": delta.eq_mid,
        "upper_mid": delta.eq_upper_mid,
        "presence": delta.eq_presence,
        "high_mid": delta.eq_high_mid,
        "air_low": delta.eq_air_low,
        "air": delta.eq_air,
        "air_high": delta.eq_air_high,
    }
    for band, gain in eq_delta_map.items():
        if abs(gain) > 0.01:
            p.eq[band] = p.eq.get(band, 0.0) + gain

    # Acoustic space
    if abs(delta.rt60_delta) > 0.01:
        space = get_space(p.acoustic_space)
        base_rt60 = space.reverb.rt60_sec if space else 2.0
        current = p.rt60_override if p.rt60_override is not None else base_rt60
        p.rt60_override = max(0.3, min(5.0, current + delta.rt60_delta))

    if abs(delta.wet_delta) > 0.001:
        space = get_space(p.acoustic_space)
        base_wet = (1.0 - space.dry_wet_ratio) if space else 0.18
        current = p.wet_override if p.wet_override is not None else base_wet
        p.wet_override = max(0.0, min(0.6, current + delta.wet_delta))

    if abs(delta.pre_delay_delta) > 0.01:
        space = get_space(p.acoustic_space)
        base_pd = space.reverb.pre_delay_ms if space else 25.0
        current = p.pre_delay_override if p.pre_delay_override is not None else base_pd
        p.pre_delay_override = max(0.0, min(80.0, current + delta.pre_delay_delta))

    if abs(delta.side_ratio_delta) > 0.01:
        space = get_space(p.acoustic_space)
        base_sr = space.early.side_ratio if space else 0.6
        current = p.side_ratio_override if p.side_ratio_override is not None else base_sr
        p.side_ratio_override = max(0.0, min(1.0, current + delta.side_ratio_delta))

    # Dynamics
    if abs(delta.compressor_threshold_delta) > 0.01:
        p.compressor_threshold_db += delta.compressor_threshold_delta
    if abs(delta.compressor_ratio_delta) > 0.01:
        p.compressor_ratio = max(1.0, p.compressor_ratio + delta.compressor_ratio_delta)
    if abs(delta.compressor_release_delta) > 0.01:
        p.compressor_release_ms = max(50, p.compressor_release_ms + delta.compressor_release_delta)
    if abs(delta.compressor_makeup_delta) > 0.01:
        p.compressor_makeup_db += delta.compressor_makeup_delta

    # Instrument focus
    if abs(delta.foreground_db_delta) > 0.01:
        p.instrument_focus_db += delta.foreground_db_delta

    return p


if __name__ == "__main__":
    print("=== Sonia Intelligence — Filter Builder ===\n")

    # ラヴェル ピアノ協奏曲のプリセットでフィルターチェーンを生成
    params = params_from_preset("piano_concerto_modern")
    print("プリセット: piano_concerto_modern (ラヴェル系)")
    print("音響空間:", params.acoustic_space)
    chain = build_filter_chain(params)
    print("\nffmpeg -af フィルターチェーン:")
    print()
    for f in chain.split(","):
        print(f"  {f.strip()}")

    print("\n--- フィードバック適用テスト ---")
    from feedback_interpreter import interpret_feedback
    feedback = "ピアノをもっと前に出してほしい"
    delta = interpret_feedback(feedback)
    if delta:
        new_params = apply_delta_to_params(params, delta)
        new_chain = build_filter_chain(new_params)
        print(f"フィードバック: 「{feedback}」")
        print("適用後チェーン:")
        for f in new_chain.split(","):
            print(f"  {f.strip()}")
