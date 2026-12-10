"""
sonia_intelligence — Sonia Intelligence System
Yasuhitoの音楽的美学を宿したAI

モジュール構成:
  acoustic_spaces    : ホール・音響空間の物理モデル
  genre_presets      : ジャンル・楽器編成別初期プリセット
  feedback_interpreter: 自然言語 → パラメータ差分変換
  filter_builder     : ffmpegフィルターチェーン生成
  profile_db         : プロファイルDB管理 + SoniaIntelligence統合API
  ai_profiler        : Claude API連携（Stage 3で実装予定）
"""

from profile_db import SoniaIntelligence
from filter_builder import build_filter_chain, PlayerParams, params_from_preset
from feedback_interpreter import interpret_feedback, describe_delta
from genre_presets import detect_preset, get_preset, list_presets
from acoustic_spaces import get_space, list_spaces

__version__ = "1.0.0"
__all__ = [
    "SoniaIntelligence",
    "build_filter_chain",
    "PlayerParams",
    "params_from_preset",
    "interpret_feedback",
    "describe_delta",
    "detect_preset",
    "get_preset",
    "list_presets",
    "get_space",
    "list_spaces",
]
