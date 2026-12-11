import enum
import struct
from dataclasses import dataclass

from objects.types import FixedInteger


class NoteFlag(enum.Enum):
    none = 0
    trace = 1
    damage = 2
    longNote = 3
    # ロングノーツの始点/終点タイプ「なし」用。
    # MMWの NoteFlag::Hidden 相当（始点/終点キャップを描かない）。
    hidden = 4


class FlickType(enum.Enum):
    none = 0
    up = 1
    down = 2
    left = 3
    right = 4


class CurveType(enum.Enum):
    linear = 0
    easeIn = 1
    easeOut = 2
    easeInOut = 3
    easeOutIn = 4


# knot の laneCurveType / positionYCurveType 専用の「自動」値。
# ノーツ本体の curveType は 0〜4 のみで、5 は使いません。
SKY_CURVE_AUTO_VALUE = 5


class LongNoteStepType(enum.Enum):
    """ロングノーツの中間点（コネクター）の種類（MMWのEditHoldStepType相当）。

    normal: 通常（本体を描画）
    hidden: 不可視（この中間点から次への本体を描画しない）
    skip:   無視（この中間点を無視して前後の中間点を繋ぐ）
    """

    normal = 0
    hidden = 1
    skip = 2


@dataclass(kw_only=True)
class Change:
    beat: float
    bpm: float
    timeSignature: FixedInteger
    speedRate: float

    def toBytes(self) -> list[bytes]:
        return [
            struct.pack("<f", self.beat),
            struct.pack("<f", self.bpm),
            self.timeSignature.major.to_bytes(1, "little"),
            self.timeSignature.minor.to_bytes(1, "little"),
            struct.pack("<f", self.speedRate),
        ]


@dataclass(kw_only=True)
class Layer:
    id: int
    changes: list[Change]
    # エディタ用の表示名（.beaproj にのみ保存。本番バイナリには含めない）
    name: str = ""
    # エディタ用の表示フラグ（.beaproj にのみ保存）
    hidden: bool = False  # 非表示（描画しない）
    locked: bool = False  # ロック（選択・編集不可）

    def toBytes(self) -> list[bytes]:
        return [
            self.id.to_bytes(2, "little"),
            len(self.changes).to_bytes(length=2, byteorder="little"),
            *[data for changes in self.changes for data in changes.toBytes()],
        ]


@dataclass(kw_only=True)
class LongNote:
    id: int
    steps: list[int]  # 途中のノーツID（開始・終了ノーツも含む全てのノーツID）

    def toBytes(self) -> list[bytes]:
        return [
            self.id.to_bytes(2, "little"),
            len(self.steps).to_bytes(2, "little"),
        ] + [step.to_bytes(2, "little") for step in self.steps]


@dataclass(kw_only=True)
class SkyNoteFloating:
    beat: float
    lane: float
    positionY: float  # 浮動位置のY座標（5.0でちょうど1）
    # この点から次の点までの補間に使う曲線（lane と positionY で独立に指定）。
    # None は「自動」= ノーツ側の curveType に追従（旧データ互換）。
    laneCurveType: CurveType | None = None
    positionYCurveType: CurveType | None = None

    def toBytes(self) -> list[bytes]:
        # None（自動）は knot 専用の 5 として保存し、.bea でも自動を保持する。
        return [
            struct.pack("<f", self.beat),
            struct.pack("<f", self.lane),
            struct.pack("<f", self.positionY),
            (
                SKY_CURVE_AUTO_VALUE
                if self.laneCurveType is None
                else self.laneCurveType.value
            ).to_bytes(1, "little"),
            (
                SKY_CURVE_AUTO_VALUE
                if self.positionYCurveType is None
                else self.positionYCurveType.value
            ).to_bytes(1, "little"),
        ]


@dataclass(kw_only=True)
class SkyNote:
    id: int
    floatings: list[SkyNoteFloating]  # x5

    def toBytes(self) -> list[bytes]:
        return [
            self.id.to_bytes(2, "little"),
            len(self.floatings).to_bytes(2, "little"),
            *[data for floating in self.floatings for data in floating.toBytes()],
        ]


@dataclass(kw_only=True)
class Note:
    id: int
    beat: float
    lane: float
    width: float
    curveType: CurveType
    flickType: FlickType
    flag: NoteFlag
    layer: int
    # ロングノーツの中間点のみ意味を持つ（通常/不可視/無視）
    longNoteStep: LongNoteStepType = LongNoteStepType.normal

    def toBytes(self) -> list[bytes]:
        return [
            self.id.to_bytes(2, "little"),
            struct.pack("<f", self.beat),
            struct.pack("<f", self.lane),
            struct.pack("<f", self.width),
            self.curveType.value.to_bytes(1, "little"),
            self.flickType.value.to_bytes(1, "little"),
            self.flag.value.to_bytes(1, "little"),
            self.layer.to_bytes(2, "little", signed=True),
            self.longNoteStep.value.to_bytes(1, "little"),
        ]
