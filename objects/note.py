import enum
import struct
from dataclasses import dataclass, field

from objects.types import FixedInteger


class NoteFlag(enum.Enum):
    none = 0
    trace = 1
    damage = 2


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


class ConnectionRole(enum.Enum):
    """ロングノーツ接続点の役割。"""

    start = 0
    connector = 1
    end = 2


class EndpointType(enum.Enum):
    """ロング始点/終点の判定・表示タイプ。"""

    normal = 0
    trace = 1
    none = 2


class ConnectorType(enum.Enum):
    """ロング中間点（コネクター）の種類。

    normal: 通常の可視中継点（形状・曲線に影響）
    invisible: 不可視の中継点（形状・曲線には影響するが点/判定なし）
    ignored: 無視する中継点（形状・曲線から除外し前後を直接つなぐ）
    """

    normal = 0
    invisible = 1
    ignored = 2


class SkyAnchorKind(enum.Enum):
    """スカイノーツのアンカー種別。"""

    note = 0
    long = 1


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
class Connection:
    """ロングノーツが所有する接続点（始点・中間点・終点）。"""

    role: ConnectionRole
    beat: float
    lane: float
    width: float
    curveType: CurveType = CurveType.linear
    # start / end のみ意味を持つ
    endpointType: EndpointType = EndpointType.normal
    # connector のみ意味を持つ
    connectorType: ConnectorType = ConnectorType.normal
    # start / end のみ意味を持つ（connector は常に none）
    flickType: FlickType = FlickType.none
    # エディタ実行時のみ使う一意ID（ファイルには保存しない。通常ノーツIDと衝突しない負数）
    id: int = field(default=0, compare=False)

    @property
    def isStart(self) -> bool:
        return self.role == ConnectionRole.start

    @property
    def isEnd(self) -> bool:
        return self.role == ConnectionRole.end

    @property
    def isEndpoint(self) -> bool:
        return self.role in (ConnectionRole.start, ConnectionRole.end)

    @property
    def isConnector(self) -> bool:
        return self.role == ConnectionRole.connector

    @property
    def subtypeValue(self) -> int:
        if self.role == ConnectionRole.connector:
            return self.connectorType.value
        return self.endpointType.value

    def toBytes(self) -> bytes:
        flick = self.flickType.value if self.isEndpoint else 0
        return struct.pack(
            "<fffBBBB",
            self.beat,
            self.lane,
            self.width,
            self.curveType.value,
            self.role.value,
            self.subtypeValue,
            flick,
        )


@dataclass(kw_only=True)
class LongNote:
    id: int
    # ロングノーツ内は同一レイヤー
    layer: int
    connections: list[Connection]

    @property
    def start(self) -> Connection:
        return self.connections[0]

    @property
    def end(self) -> Connection:
        return self.connections[-1]

    @property
    def connectors(self) -> list[Connection]:
        return self.connections[1:-1]

    def effectiveConnections(self) -> list[Connection]:
        """形状計算で使う接続点。ignored の中間点は除外し、前後を直接つなぐ。"""
        result: list[Connection] = []
        for index, connection in enumerate(self.connections):
            if (
                connection.isConnector
                and connection.connectorType == ConnectorType.ignored
            ):
                continue
            result.append(connection)
        return result

    def toBytes(self) -> list[bytes]:
        return [
            struct.pack("<HHH", self.id, self.layer, len(self.connections)),
            *[connection.toBytes() for connection in self.connections],
        ]


@dataclass(kw_only=True)
class SkyNoteFloating:
    beat: float
    lane: float
    positionY: float  # 浮動位置のY座標（5.0でちょうど1）
    # この点から次の点までの補間曲線（lane と positionY で独立に指定）。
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
    anchorKind: SkyAnchorKind
    anchorId: int
    floatings: list[SkyNoteFloating]

    @property
    def anchorKey(self) -> tuple[SkyAnchorKind, int]:
        return (self.anchorKind, self.anchorId)

    def toBytes(self) -> list[bytes]:
        return [
            struct.pack(
                "<BHH",
                self.anchorKind.value,
                self.anchorId,
                len(self.floatings),
            ),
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

    def toBytes(self) -> bytes:
        return struct.pack(
            "<HfffBBBH",
            self.id,
            self.beat,
            self.lane,
            self.width,
            self.curveType.value,
            self.flickType.value,
            self.flag.value,
            self.layer,
        )


__all__ = [
    "SKY_CURVE_AUTO_VALUE",
    "Change",
    "Connection",
    "ConnectionRole",
    "ConnectorType",
    "CurveType",
    "EndpointType",
    "FixedInteger",
    "FlickType",
    "Layer",
    "LongNote",
    "Note",
    "NoteFlag",
    "SkyAnchorKind",
    "SkyNote",
    "SkyNoteFloating",
]
