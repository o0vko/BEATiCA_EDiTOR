import sys
from pathlib import Path

from PySide6.QtCore import QUrl

WINDOW_WIDTH = 1920
WINDOW_HEIGHT = 1080

# pyside6-ios-deploy はプロジェクト内の .py しかバンドルしないため、
# iOS では assets/ を Qt リソース (assets_rc.py) として読み込む。
IS_IOS = sys.platform == "ios"
ASSETS_PATH = Path("assets/")

if IS_IOS:
    import assets_rc  # noqa: F401  (リソース登録の副作用が必要)


def assetPath(*parts: str) -> str:
    """アセットへのパスを返す（QPixmap / QIcon 用）。

    iOS はバンドルされた Qt リソース、それ以外は assets/ の実ファイルを読む。
    """
    if IS_IOS:
        return ":/assets/" + "/".join(parts)
    return str(ASSETS_PATH.joinpath(*parts))


def assetUrl(*parts: str) -> QUrl:
    """アセットへの QUrl を返す（QSoundEffect / QMediaPlayer 用）。"""
    if IS_IOS:
        return QUrl("qrc:/assets/" + "/".join(parts))
    return QUrl.fromLocalFile(str(ASSETS_PATH.joinpath(*parts)))


# notes view
NOTE_WIDTH = 20
NOTE_HEIGHT = 5  # 本来は width / 4
LANE_COUNT = 16
PIXELS_PER_SECOND = 500
PLAYHEAD_VIEWPORT_RATIO = (
    0.8  # 再生中、シークバーをビューポートのどの高さに固定するか（0.0=上端, 1.0=下端）
)
# 再生中の自動スクロール 1 フレームあたりの最大移動量（ビューポート高さ比）。
# MMW の visualOffset 追従に相当。小さくすると滑らか、大きくすると追従が速い。
PLAYHEAD_SCROLL_MAX_STEP = 0.06
WAVEFORM_BUCKET_SECONDS = (
    0.001  # 波形の解像度（PIXELS_PER_SECOND=100 なので 10ms = 1px）
)
DEBUG_HITBOX = False  # デバッグ: 当たり判定を薄く表示

# 音源が無い場合でも確保する最小の譜面長（小節数）
MIN_MEASURES = 16

# ズーム（縦方向の表示倍率）の下限・上限
ZOOM_MIN = 0.1
ZOOM_MAX = 20.0
ZOOM_STEP = 1.1

# スナップの候補（1拍あたりの分割数）。大きいほど細かい
SNAP_OPTIONS = [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 480, 1920]

# レーン区切り（表示グリッド分割数）の候補
LANE_DIVISIONS = [2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 96, 192]

# FrontViewのスカイノーツY座標の表示範囲（下=MIN〜上=MAX）
POSITION_Y_VIEW_MIN = -2.0
POSITION_Y_VIEW_MAX = 7.0
