"""
acoustic_spaces.py — Sonia Intelligence
ホール・音響空間の物理モデル

各空間はffmpegフィルターに変換可能なパラメータセットとして定義。
Early Reflections + Late Reverberation + Air Absorptionの三層構造。
"""

from dataclasses import dataclass, field, asdict
from typing import Optional
import copy


@dataclass
class EarlyReflections:
    """初期反射モデル（5〜30ms）— 空間の「大きさ」と「形」を決定"""
    delay_ms: float = 15.0        # 初期反射の到達遅延
    side_ratio: float = 0.6       # サイドウォール反射強度 (0〜1)
    ceiling_ratio: float = 0.5    # 天井反射強度 (0〜1)
    rear_ratio: float = 0.3       # 後方反射強度 (0〜1)
    clarity: float = 0.7          # 直接音との分離感 (0=ブレンド, 1=明瞭)


@dataclass
class LateReverb:
    """残響モデル — 空間の「深さ」と「素材感」"""
    rt60_sec: float = 1.8         # 残響時間 (RT60)
    pre_delay_ms: float = 25.0    # プリディレイ（直接音と残響の分離）
    decay_curve: str = "exp"      # "linear" / "exp" / "convex"
    diffusion: float = 0.7        # 拡散度 (0=単純エコー, 1=密な残響)
    air_absorption: float = 0.3   # 高域の距離減衰量 (0〜1)


@dataclass
class AcousticSpace:
    """
    音響空間の完全定義。
    ffmpegのaecho/areverb/equalizer等に変換される。
    """
    name: str
    display_name: str
    description: str
    early: EarlyReflections = field(default_factory=EarlyReflections)
    reverb: LateReverb = field(default_factory=LateReverb)

    # 空間固有のEQシグネチャ（素材・形状による周波数特性）
    room_eq: dict = field(default_factory=dict)

    # 直接音と残響のミックス比
    dry_wet_ratio: float = 0.82   # 0.82 = dry 82% / wet 18%

    def to_dict(self) -> dict:
        return asdict(self)

    def clone_with(self, **overrides) -> "AcousticSpace":
        """パラメータを上書きしたコピーを返す（微調整用）"""
        obj = copy.deepcopy(self)
        for key, val in overrides.items():
            if "." in key:
                # "early.delay_ms" のようなドット記法
                parts = key.split(".", 1)
                sub = getattr(obj, parts[0])
                setattr(sub, parts[1], val)
            elif hasattr(obj, key):
                setattr(obj, key, val)
        return obj


# ══════════════════════════════════════════════════════
# 音響空間プリセット定義
# ══════════════════════════════════════════════════════

ACOUSTIC_SPACES: dict[str, AcousticSpace] = {

    # ─── コンサートホール系 ───────────────────────────

    "musikverein": AcousticSpace(
        name="musikverein",
        display_name="Musikverein Great Hall (Vienna)",
        description="A \"shoebox\" hall of wood and stucco. Warm midrange and rich bass. RT60≈2.0s",
        early=EarlyReflections(
            delay_ms=18, side_ratio=0.75, ceiling_ratio=0.60,
            rear_ratio=0.35, clarity=0.65
        ),
        reverb=LateReverb(
            rt60_sec=2.05, pre_delay_ms=28, decay_curve="exp",
            diffusion=0.82, air_absorption=0.25
        ),
        room_eq={
            "low_mid": +1.5,   # 木材の温かみ
            "mid": +1.0,       # 胴鳴り感
            "presence": -0.5,  # 穏やかな中高域
        },
        dry_wet_ratio=0.80
    ),

    "concertgebouw": AcousticSpace(
        name="concertgebouw",
        display_name="Concertgebouw (Amsterdam)",
        description="The finest \"shoebox\" hall. Rich bass and 360-degree envelopment. RT60≈2.2s",
        early=EarlyReflections(
            delay_ms=20, side_ratio=0.80, ceiling_ratio=0.65,
            rear_ratio=0.45, clarity=0.60
        ),
        reverb=LateReverb(
            rt60_sec=2.25, pre_delay_ms=30, decay_curve="exp",
            diffusion=0.88, air_absorption=0.20
        ),
        room_eq={
            "bass": +2.0,      # 豊かな低域
            "low_mid": +1.0,
            "air": +0.5,       # 繊細な高域の抜け
        },
        dry_wet_ratio=0.78
    ),

    "carnegie_hall": AcousticSpace(
        name="carnegie_hall",
        display_name="Carnegie Hall (New York)",
        description="Combines clarity with richness. A three-dimensional sound field. RT60≈1.8s",
        early=EarlyReflections(
            delay_ms=14, side_ratio=0.65, ceiling_ratio=0.70,
            rear_ratio=0.30, clarity=0.75
        ),
        reverb=LateReverb(
            rt60_sec=1.85, pre_delay_ms=22, decay_curve="exp",
            diffusion=0.75, air_absorption=0.30
        ),
        room_eq={
            "presence": +0.5,  # 明瞭な中高域
            "air": +1.0,       # 抜けの良さ
        },
        dry_wet_ratio=0.82
    ),

    "berliner_philharmonie": AcousticSpace(
        name="berliner_philharmonie",
        display_name="Berlin Philharmonie",
        description="A \"vineyard\" hall. Even, transparent sound field with equal loudness in every seat. RT60≈2.0s",
        early=EarlyReflections(
            delay_ms=16, side_ratio=0.55, ceiling_ratio=0.75,
            rear_ratio=0.50, clarity=0.78
        ),
        reverb=LateReverb(
            rt60_sec=2.00, pre_delay_ms=24, decay_curve="convex",
            diffusion=0.85, air_absorption=0.28
        ),
        room_eq={
            "mid": -0.5,       # 透明感
            "presence": +0.5,
            "air": +1.5,       # 抜けの良い高域
        },
        dry_wet_ratio=0.81
    ),

    "salle_pleyel": AcousticSpace(
        name="salle_pleyel",
        display_name="Salle Pleyel (Paris)",
        description="The fragrance of French recordings. Delicate, brilliant treble. RT60≈1.7s",
        early=EarlyReflections(
            delay_ms=12, side_ratio=0.60, ceiling_ratio=0.55,
            rear_ratio=0.25, clarity=0.80
        ),
        reverb=LateReverb(
            rt60_sec=1.72, pre_delay_ms=20, decay_curve="exp",
            diffusion=0.70, air_absorption=0.35
        ),
        room_eq={
            "presence": +1.0,  # フランス録音の輝き
            "air": +2.0,
            "bass": -1.0,      # 締まった低域
        },
        dry_wet_ratio=0.83
    ),

    # ─── 室内楽・小ホール系 ──────────────────────────

    "small_chamber": AcousticSpace(
        name="small_chamber",
        display_name="Small hall / chamber-music space",
        description="An intimate, delicate space. Close enough to hear the breathing of the instruments. RT60≈0.9s",
        early=EarlyReflections(
            delay_ms=8, side_ratio=0.50, ceiling_ratio=0.45,
            rear_ratio=0.20, clarity=0.85
        ),
        reverb=LateReverb(
            rt60_sec=0.90, pre_delay_ms=12, decay_curve="exp",
            diffusion=0.60, air_absorption=0.40
        ),
        room_eq={
            "upper_mid": +1.0,  # 室内楽の明瞭度
            "presence": +0.5,
        },
        dry_wet_ratio=0.87
    ),

    "church": AcousticSpace(
        name="church",
        display_name="Stone church",
        description="Long reverberation and a solemn sense of space. Ideal for sacred music and organ. RT60≈3.5s",
        early=EarlyReflections(
            delay_ms=25, side_ratio=0.70, ceiling_ratio=0.80,
            rear_ratio=0.60, clarity=0.45
        ),
        reverb=LateReverb(
            rt60_sec=3.50, pre_delay_ms=40, decay_curve="linear",
            diffusion=0.90, air_absorption=0.15
        ),
        room_eq={
            "sub_bass": +2.0,  # 石の共鳴
            "bass": +1.5,
            "mid": -0.5,       # 石壁の吸音
        },
        dry_wet_ratio=0.72
    ),

    # ─── ジャズ・現代音楽系 ──────────────────────────

    "jazz_club": AcousticSpace(
        name="jazz_club",
        display_name="Jazz club",
        description="Closeness and warmth. A space close to the performers. RT60≈0.5s",
        early=EarlyReflections(
            delay_ms=6, side_ratio=0.40, ceiling_ratio=0.35,
            rear_ratio=0.15, clarity=0.90
        ),
        reverb=LateReverb(
            rt60_sec=0.52, pre_delay_ms=8, decay_curve="exp",
            diffusion=0.50, air_absorption=0.50
        ),
        room_eq={
            "bass": +1.5,      # ウッドベースの温かみ
            "low_mid": +1.0,
            "air": -1.0,       # 近接感のため高域を抑える
        },
        dry_wet_ratio=0.90
    ),

    "studio_dry": AcousticSpace(
        name="studio_dry",
        display_name="Studio (dead)",
        description="Minimal reverberation. Preserves the original sound of the recording. RT60≈0.3s",
        early=EarlyReflections(
            delay_ms=4, side_ratio=0.20, ceiling_ratio=0.20,
            rear_ratio=0.10, clarity=0.95
        ),
        reverb=LateReverb(
            rt60_sec=0.30, pre_delay_ms=5, decay_curve="exp",
            diffusion=0.40, air_absorption=0.60
        ),
        room_eq={},
        dry_wet_ratio=0.95
    ),
}


def get_space(name: str) -> Optional[AcousticSpace]:
    """名前で音響空間を取得。存在しない場合はNone。"""
    return ACOUSTIC_SPACES.get(name)


def list_spaces() -> list[dict]:
    """利用可能な音響空間の一覧を返す（UI表示用）"""
    return [
        {
            "name": s.name,
            "display_name": s.display_name,
            "rt60": s.reverb.rt60_sec,
            "description": s.description,
        }
        for s in ACOUSTIC_SPACES.values()
    ]


def space_to_ffmpeg_params(space: AcousticSpace) -> dict:
    """
    AcousticSpaceをffmpegフィルターパラメータに変換。
    filter_builder.pyで使用される。
    """
    e = space.early
    r = space.reverb
    wet = 1.0 - space.dry_wet_ratio

    # aechoフィルター用パラメータ（Early Reflections）
    # aecho=in_gain:out_gain:delays:decays
    early_delays = f"{int(e.delay_ms)}|{int(e.delay_ms * 1.6)}|{int(e.delay_ms * 2.3)}"
    early_decays = (
        f"{e.side_ratio:.2f}|"
        f"{e.ceiling_ratio * 0.8:.2f}|"
        f"{e.rear_ratio * 0.6:.2f}"
    )

    # reverb関連（aecho で近似）
    late_delay = int(r.pre_delay_ms + e.delay_ms * 3)
    late_decay = min(0.95, r.rt60_sec / 4.5)  # RT60をdecay係数に変換

    return {
        # Early Reflections
        "early_delays": early_delays,
        "early_decays": early_decays,
        "early_in_gain": 0.8,
        "early_out_gain": wet * 0.6,

        # Late Reverb
        "late_delay": late_delay,
        "late_decay": f"{late_decay:.2f}",
        "late_in_gain": 0.6,
        "late_out_gain": wet * 0.4,

        # Air absorption (高域減衰)
        "air_absorption_freq": 8000,
        "air_absorption_gain": -r.air_absorption * 3.0,

        # Room EQ
        "room_eq": space.room_eq,

        # Dry/Wet
        "dry": space.dry_wet_ratio,
        "wet": wet,
    }


if __name__ == "__main__":
    # 動作確認
    print("=== Sonia Intelligence — Acoustic Spaces ===\n")
    for info in list_spaces():
        print(f"  [{info['name']:25s}] RT60={info['rt60']:.1f}s  {info['display_name']}")

    print("\n--- Musikverein ffmpeg params ---")
    import json
    space = get_space("musikverein")
    params = space_to_ffmpeg_params(space)
    print(json.dumps(params, indent=2, ensure_ascii=False))
