import enum
from dataclasses import dataclass, field
from pathlib import Path

from objects.note import Change, Layer, LongNote, Note, SkyNote
from objects.types import FixedInteger


class Difficulty(enum.Enum):
    NORMAL = 0  # 2本指易
    HARD = 1  # 2本指難
    MASTER = 2  # 多指
    STELLAR = 4  # STELLAR譜面はカオスすぎる


@dataclass(kw_only=True)
class Chart:
    version: int = 1
    id: str
    difficultyType: Difficulty
    difficulty: FixedInteger
    offset: float
    notes: list[Note] = field(default_factory=list)
    longNotes: list[LongNote] = field(default_factory=list)
    skyNotes: list[SkyNote] = field(default_factory=list)
    layers: list[Layer] = field(default_factory=list)
    # 拡張レーン: 両端に追加するレーン数（0で既定の16レーン）。
    # エディタ専用で .beaproj にのみ保存し、.bea には出力しない。
    laneExtension: int = 0

    def export(self, path: Path):
        # 読み込み側が version で分岐できるよう、書き込みも serialize に集約する
        from objects.serialize import writeBinary

        writeBinary(self, path)


def ensureLayers(chart: Chart) -> None:
    """レイヤーが無い/空の譜面を、レイヤー基準のデータに正規化する。

    - レイヤーが 1 つも無い場合は先頭に Default レイヤーを作る。
    - 名前が空のレイヤーにはデフォルト名を割り当てる。
    - 空の changes のレイヤーには先頭にデフォルト変化を補う
      （空だと時間計算・描画が破綻するため）。

    旧形式（イベントが chart.globalChanges に存在した）からの移行は、
    読み込み側（serialize）で先頭レイヤーへ取り込んだ後にここへ来る。
    """
    if not chart.layers:
        chart.layers.append(Layer(id=0, name="Default", skyNote=0, changes=[]))

    for layer in chart.layers:
        if not layer.name:
            layer.name = "Default" if layer.id == 0 else f"レイヤー{layer.id}"
        # 空のレイヤーは描画/時間計算が破綻するため、先頭にデフォルト変化を補う
        if not layer.changes:
            layer.changes.append(
                Change(
                    beat=0.0,
                    bpm=120.0,
                    timeSignature=FixedInteger(major=4, minor=4),
                    speedRate=1.0,
                )
            )
