"""ノーツプリセット（選択ノーツのパターンを保存・再利用）の永続化。

プリセットはアプリの書き込み可能ディレクトリ（iOS/Android のサンドボックス
や LiveContainer に対応）に ``presets.json`` として保存する。エディタ専用
機能であり、本番の ``.bea`` バイナリには影響しない。
"""

import json
from pathlib import Path

from PySide6.QtCore import QStandardPaths


def _presetsPath() -> Path:
    """プリセットファイルのパス（書き込み可能なアプリデータ目录）。"""
    location = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppDataLocation
    )
    base = Path(location) if location else Path.home()
    directory = base / "beat_i_ca_editor"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        directory = Path.home()
    return directory / "presets.json"


def loadPresets() -> list[dict]:
    """保存済みプリセットの一覧を返す（読めない場合は空リスト）。

    各プリセットは ``{"name": str, "notes": [note_dict, ...]}``。
    """
    path = _presetsPath()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    presets = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("notes"), list):
            name = str(item.get("name", ""))
            presets.append({"name": name, "notes": item["notes"]})
    return presets


def savePresets(presets: list[dict]) -> None:
    """プリセット一覧を保存する。"""
    path = _presetsPath()
    try:
        path.write_text(
            json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def addPreset(name: str, notes: list[dict]) -> list[dict]:
    """新しいプリセットを追加し、更新後の一覧を返す。"""
    presets = loadPresets()
    presets.append({"name": name, "notes": notes})
    savePresets(presets)
    return presets


def removePreset(index: int) -> list[dict]:
    """指定位置のプリセットを削除し、更新後の一覧を返す。"""
    presets = loadPresets()
    if 0 <= index < len(presets):
        presets.pop(index)
        savePresets(presets)
    return presets
