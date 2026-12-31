from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

from objects.chart import (
    Chart,
    enforceLongNoteConnectionOrder,
    ensureConnectionIds,
    ensureLayers,
    findItemById,
    findSkyNote,
    longNoteOfConnection,
    validateChart,
)
from objects.note import (
    Change,
    Connection,
    ConnectionRole,
    ConnectorType,
    CurveType,
    EndpointType,
    FlickType,
    Layer,
    LongNote,
    Note,
    SkyAnchorKind,
    SkyNote,
    SkyNoteFloating,
)
from objects.types import FixedInteger

ActionType = Literal[
    "note_place",
    "note_remove",
    "long_note_place",
    "long_note_remove",
    "long_note_connector",
    "long_note_split",
    "long_note_connect",
    "sky_place",
    "sky_remove",
    "chart_state",
]


def _copyFloating(floating: SkyNoteFloating) -> SkyNoteFloating:
    """knot を値コピーする（Undo 用に実体を共有しない）。"""
    return SkyNoteFloating(
        beat=floating.beat,
        lane=floating.lane,
        positionY=floating.positionY,
        laneCurveType=floating.laneCurveType,
        positionYCurveType=floating.positionYCurveType,
    )


def _copyFloatings(floatings: list[SkyNoteFloating]) -> list[SkyNoteFloating]:
    return [_copyFloating(floating) for floating in floatings]


def _defaultFloating(item: Note | Connection) -> SkyNoteFloating:
    """knot が空になった側へ補う既定 knot（始点中央・Y=0）。"""
    return SkyNoteFloating(
        beat=item.beat,
        lane=item.lane + item.width / 2,
        positionY=0.0,
    )


def _noteRangesOverlap(
    first: Note | Connection, second: Note | Connection, epsilon: float = 1e-6
) -> bool:
    """2ノーツが横方向（lane〜lane+width）で重なっているか。"""
    firstWidth = max(1.0, first.width)
    secondWidth = max(1.0, second.width)
    return (
        first.lane < second.lane + secondWidth - epsilon
        and second.lane < first.lane + firstWidth - epsilon
    )


@dataclass(kw_only=True)
class Action:
    type: ActionType
    data: Any


@dataclass(kw_only=True)
class NoteAction(Action):
    data: Note
    # スカイノーツの場合、同一idのSkyNoteを一緒に扱う
    skyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNoteAction(Action):
    """ロングノーツをまとめて削除/復元する（接続点はLongNoteが所有）"""

    data: LongNote
    skyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNotePlaceAction(Action):
    """ロングノーツを新規配置する。"""

    data: LongNote
    skyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNoteConnectorAction(Action):
    """ロングノーツに中間点（コネクター）を追加する。"""

    data: LongNote
    connection: Connection
    connectionsBefore: list[Connection]
    connectionsAfter: list[Connection]


@dataclass(kw_only=True)
class LongNoteSplitAction(Action):
    """ロングノーツを中継点（コネクター）で2つに分割する操作（MMWの「切断」相当）。"""

    data: LongNote
    originalConnections: list[Connection]
    firstHalfConnections: list[Connection]
    newLongNote: LongNote
    newConnections: list[Connection]
    skyNote: SkyNote | None = None
    originalFloatings: list[SkyNoteFloating] | None = None
    firstHalfFloatings: list[SkyNoteFloating] | None = None
    newSkyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNoteConnectAction(Action):
    """2つのロングノーツを連結して1つにする（MMW4CCの「連結」相当）。"""

    data: LongNote
    originalConnections: list[Connection]
    mergedConnections: list[Connection]
    removedLongNote: LongNote
    newConnections: list[Connection]
    earlierSkyNote: SkyNote | None = None
    earlierOriginalFloatings: list[SkyNoteFloating] | None = None
    mergedFloatings: list[SkyNoteFloating] | None = None
    laterSkyNote: SkyNote | None = None
    laterSkyOriginalId: int | None = None
    removeLaterSky: bool = False


@dataclass(kw_only=True)
class SkyNoteAction(Action):
    """既存ノーツへのスカイノーツ付与/解除"""

    data: SkyNote
    note: Any = None


class EditMode(Enum):
    SELECT = 0
    TAP_NOTE = 1
    TRACE_NOTE = 2
    LONG_NOTE = 3
    LONG_NOTE_CONNECTOR = 4
    EVENT = 5
    FLICK_NOTE = 6
    SKY_NOTE = 7
    DAMAGE_NOTE = 8


@dataclass(kw_only=True)
class HistoryEntry:
    """1回のUndo/Redoで戻す/やり直す操作群。"""

    actions: list[Action]
    selectionBefore: list[int]
    selectionAfter: list[int]


@dataclass
class ChartState:
    """直接編集（ドラッグ・リサイズ・数値入力）用の譜面スナップショット。"""

    notes: dict[int, tuple]
    longNotes: dict[int, tuple]
    skyNotes: dict[tuple[SkyAnchorKind, int], tuple]
    chartMeta: tuple
    selection: tuple[int, ...]


@dataclass
class ChartStateDiff:
    """スナップショット間で変更された部分だけを保持する。"""

    notes: dict[int, tuple]
    longNotes: dict[int, tuple]
    skyNotes: dict[tuple[SkyAnchorKind, int], tuple]
    # 変更が無い場合はNone
    chartMeta: tuple | None


@dataclass(kw_only=True)
class ChartStateAction(Action):
    """スナップショット前後の状態を復元するアクション。"""

    before: ChartStateDiff
    after: ChartStateDiff


@dataclass(kw_only=True)
class EditingChart:
    chart: Chart
    selectedNotes: list[Note | Connection] = field(default_factory=list)
    editMode: EditMode = EditMode.SELECT
    nextNoteId: int = field(init=False, default=0)
    nextLongNoteId: int = field(init=False, default=0)
    nextConnectionId: int = field(init=False, default=-1)
    # 編集中のスカイノーツの選択中knotインデックス
    selectedKnotIndex: int | None = None
    # 現在編集中のアクティブレイヤーIDと、新規レイヤー作成用のID
    activeLayerId: int = field(init=False, default=0)
    nextLayerId: int = field(init=False, default=0)

    # MMW4UC方式の履歴: [0, historyCursor) がUndo可能、
    # [historyCursor, len(history)) がRedo可能。
    history: list[HistoryEntry] = field(default_factory=list)
    historyCursor: int = 0
    _editGroupDepth: int = field(default=0, init=False, repr=False)
    _groupActions: list[Action] | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _groupSelectionBefore: list[int] | None = field(
        default=None,
        init=False,
        repr=False,
    )

    # --- レイヤー操作 ---
    def activeLayer(self) -> Layer | None:
        """現在のアクティブレイヤーを返す（無ければ None）"""
        return next(
            (layer for layer in self.chart.layers if layer.id == self.activeLayerId),
            None,
        )

    def activeLayerChanges(self) -> list[Change]:
        """アクティブレイヤーの変更リストを返す（実体を返す。無ければ空リスト）"""
        layer = self.activeLayer()
        return layer.changes if layer is not None else []

    def setActiveLayer(self, layer_id: int) -> None:
        if any(layer.id == layer_id for layer in self.chart.layers):
            self.activeLayerId = layer_id

    def addLayer(self, name: str | None = None) -> Layer:
        """新しいレイヤーを作成し、アクティブにする。

        新しいレイヤーは現在のアクティブレイヤーの変更をコピーして初期化する。
        """
        new_id = self.nextLayerId
        self.nextLayerId += 1
        if not name:
            name = "Default" if new_id == 0 else f"レイヤー{new_id}"
        changes = [
            Change(
                beat=c.beat,
                bpm=c.bpm,
                timeSignature=FixedInteger(
                    major=c.timeSignature.major, minor=c.timeSignature.minor
                ),
                speedRate=c.speedRate,
            )
            for c in self.activeLayerChanges()
        ]
        if not changes:
            changes.append(
                Change(
                    beat=0.0,
                    bpm=120.0,
                    timeSignature=FixedInteger(major=4, minor=4),
                    speedRate=1.0,
                )
            )
        layer = Layer(id=new_id, name=name, changes=changes)
        self.chart.layers.append(layer)
        self.activeLayerId = new_id
        return layer

    def removeLayer(self, layer_id: int) -> bool:
        """レイヤーを削除（最低1つは残す）。削除レイヤーのノーツは先頭へ移す"""
        if len(self.chart.layers) <= 1:
            return False
        layer = next(
            (layer for layer in self.chart.layers if layer.id == layer_id), None
        )
        if layer is None:
            return False
        self.chart.layers.remove(layer)
        fallback = self.chart.layers[0].id
        for note in self.chart.notes:
            if note.layer == layer_id:
                note.layer = fallback
        for longNote in self.chart.longNotes:
            if longNote.layer == layer_id:
                longNote.layer = fallback
        if self.activeLayerId == layer_id:
            self.activeLayerId = fallback
        return True

    def renameLayer(self, layer_id: int, name: str) -> None:
        layer = next(
            (layer for layer in self.chart.layers if layer.id == layer_id), None
        )
        if layer is not None:
            layer.name = name

    def findItem(self, itemId: int) -> Note | Connection | None:
        return findItemById(self.chart, itemId)

    def longNoteOf(self, item: Note | Connection) -> LongNote | None:
        if isinstance(item, Connection):
            return longNoteOfConnection(self.chart, item)
        return None

    def longNoteSkyNote(self, longNote: LongNote) -> SkyNote | None:
        """ロングノーツに紐づくSkyNoteを返す（アンカーはLongNote ID）。"""
        return findSkyNote(self.chart, SkyAnchorKind.long, longNote.id)

    def skyNoteOf(self, item: Note | Connection) -> SkyNote | None:
        """通常ノーツまたはロング接続点に紐づくSkyNoteを返す。"""
        if isinstance(item, Connection):
            longNote = self.longNoteOf(item)
            if longNote is None:
                return None
            return self.longNoteSkyNote(longNote)
        return findSkyNote(self.chart, SkyAnchorKind.note, item.id)

    def newConnection(
        self,
        *,
        role: ConnectionRole,
        beat: float,
        lane: float,
        width: float,
        curveType: CurveType = CurveType.linear,
        endpointType: EndpointType = EndpointType.normal,
        connectorType: ConnectorType = ConnectorType.normal,
        flickType: FlickType = FlickType.none,
    ) -> Connection:
        connection = Connection(
            id=self.nextConnectionId,
            role=role,
            beat=beat,
            lane=lane,
            width=width,
            curveType=curveType,
            endpointType=endpointType,
            connectorType=connectorType,
            flickType=flickType,
        )
        self.nextConnectionId -= 1
        return connection

    def splitLongNoteAt(
        self, connection: Connection
    ) -> list[Connection] | None:
        """ロングノーツの中継点でロングノーツを2つに分割する。"""
        longNote = self.longNoteOf(connection)
        if (
            longNote is None
            or not connection.isConnector
            or len(longNote.connections) < 3
        ):
            return None
        try:
            pos = next(
                index
                for index, item in enumerate(longNote.connections)
                if item is connection
            )
        except StopIteration:
            return None

        originalConnections = list(longNote.connections)
        layer = longNote.layer

        # 分割位置に「前半の終点」と「後半の始点」を新設
        newEnd = self.newConnection(
            role=ConnectionRole.end,
            beat=connection.beat,
            lane=connection.lane,
            width=connection.width,
            curveType=CurveType.linear,
            endpointType=EndpointType.normal,
            flickType=FlickType.none,
        )
        newStart = self.newConnection(
            role=ConnectionRole.start,
            beat=connection.beat,
            lane=connection.lane,
            width=connection.width,
            curveType=connection.curveType,
            endpointType=EndpointType.normal,
            flickType=FlickType.none,
        )

        newLongNote = LongNote(
            id=self.nextLongNoteId,
            layer=layer,
            connections=[newStart, *originalConnections[pos + 1 :]],
        )
        self.nextLongNoteId += 1

        firstHalfConnections = [*originalConnections[:pos], newEnd]

        # スカイノーツは拍で前半・後半に分配する。
        skyNote = self.longNoteSkyNote(longNote)
        originalFloatings = None
        firstHalfFloatings = None
        newSkyNote = None
        if skyNote is not None:
            originalFloatings = _copyFloatings(skyNote.floatings)
            firstHalfFloatings = [
                _copyFloating(floating)
                for floating in skyNote.floatings
                if floating.beat <= connection.beat + 1e-6
            ]
            secondHalfFloatings = [
                _copyFloating(floating)
                for floating in skyNote.floatings
                if floating.beat >= connection.beat - 1e-6
            ]
            if not firstHalfFloatings:
                firstHalfFloatings = [_defaultFloating(longNote.start)]
            if not secondHalfFloatings:
                secondHalfFloatings = [_defaultFloating(newStart)]
            from objects.chart import enforceSkyKnotBeats

            enforceSkyKnotBeats(firstHalfFloatings)
            enforceSkyKnotBeats(secondHalfFloatings)
            newSkyNote = SkyNote(
                anchorKind=SkyAnchorKind.long,
                anchorId=newLongNote.id,
                floatings=secondHalfFloatings,
            )

        self.pushAction(
            LongNoteSplitAction(
                type="long_note_split",
                data=longNote,
                originalConnections=originalConnections,
                firstHalfConnections=firstHalfConnections,
                newLongNote=newLongNote,
                newConnections=[newEnd, newStart],
                skyNote=skyNote,
                originalFloatings=originalFloatings,
                firstHalfFloatings=firstHalfFloatings,
                newSkyNote=newSkyNote,
            )
        )
        return [newEnd, newStart]

    def canConnectNotes(
        self, item1: Note | Connection, item2: Note | Connection
    ) -> bool:
        """2接続点がロングノーツの連結（前半の終点＋後半の始点）に使えるか。"""
        if not isinstance(item1, Connection) or not isinstance(item2, Connection):
            return False
        if item1.id == item2.id:
            return False
        ln1 = self.longNoteOf(item1)
        ln2 = self.longNoteOf(item2)
        if ln1 is None or ln2 is None or ln1.id == ln2.id:
            return False
        if len(ln1.connections) < 2 or len(ln2.connections) < 2:
            return False
        if ln1.end is item1 and ln2.start is item2:
            endConnection, startConnection = item1, item2
        elif ln2.end is item2 and ln1.start is item1:
            endConnection, startConnection = item2, item1
        else:
            return False
        return endConnection.beat <= startConnection.beat + 1e-6

    def connectLongNotes(
        self, item1: Note | Connection, item2: Note | Connection
    ) -> list[Connection] | None:
        """2つのロングノーツを連結して1つにする。"""
        if not self.canConnectNotes(item1, item2):
            return None
        assert isinstance(item1, Connection) and isinstance(item2, Connection)
        ln1 = self.longNoteOf(item1)
        ln2 = self.longNoteOf(item2)
        assert ln1 is not None and ln2 is not None
        if ln1.end is item1 and ln2.start is item2:
            endConnection, startConnection = item1, item2
            earlierHold, laterHold = ln1, ln2
        else:
            endConnection, startConnection = item2, item1
            earlierHold, laterHold = ln2, ln1

        originalConnections = list(earlierHold.connections)
        laterConnections = list(laterHold.connections)

        newConnections: list[Connection]
        if abs(endConnection.beat - startConnection.beat) <= 1e-6:
            newMid = self.newConnection(
                role=ConnectionRole.connector,
                beat=startConnection.beat,
                lane=startConnection.lane,
                width=startConnection.width,
                curveType=startConnection.curveType,
                connectorType=ConnectorType.normal,
            )
            newConnections = [newMid]
            mergedConnections = [
                *originalConnections[:-1],
                newMid,
                *laterConnections[1:],
            ]
        else:
            newMid1 = self.newConnection(
                role=ConnectionRole.connector,
                beat=endConnection.beat,
                lane=endConnection.lane,
                width=endConnection.width,
                curveType=CurveType.linear,
                connectorType=ConnectorType.normal,
            )
            newMid2 = self.newConnection(
                role=ConnectionRole.connector,
                beat=startConnection.beat,
                lane=startConnection.lane,
                width=startConnection.width,
                curveType=startConnection.curveType,
                connectorType=ConnectorType.normal,
            )
            newConnections = [newMid1, newMid2]
            mergedConnections = [
                *originalConnections[:-1],
                newMid1,
                newMid2,
                *laterConnections[1:],
            ]

        # スカイノーツの引き継ぎ。
        earlierSkyNote = self.longNoteSkyNote(earlierHold)
        laterSkyNote = self.longNoteSkyNote(laterHold)
        earlierOriginalFloatings = (
            _copyFloatings(earlierSkyNote.floatings)
            if earlierSkyNote is not None
            else None
        )
        mergedFloatings = None
        laterSkyOriginalId = None
        removeLaterSky = False
        if (
            earlierSkyNote is not None
            and laterSkyNote is not None
            and laterSkyNote is not earlierSkyNote
        ):
            mergedFloatings = _copyFloatings(
                [*earlierSkyNote.floatings, *laterSkyNote.floatings]
            )
            from objects.chart import enforceSkyKnotBeats

            enforceSkyKnotBeats(mergedFloatings)
            laterSkyOriginalId = laterSkyNote.anchorId
            removeLaterSky = True
        elif earlierSkyNote is None and laterSkyNote is not None:
            laterSkyOriginalId = laterSkyNote.anchorId

        self.pushAction(
            LongNoteConnectAction(
                type="long_note_connect",
                data=earlierHold,
                originalConnections=originalConnections,
                mergedConnections=mergedConnections,
                removedLongNote=laterHold,
                newConnections=newConnections,
                earlierSkyNote=earlierSkyNote,
                earlierOriginalFloatings=earlierOriginalFloatings,
                mergedFloatings=mergedFloatings,
                laterSkyNote=laterSkyNote,
                laterSkyOriginalId=laterSkyOriginalId,
                removeLaterSky=removeLaterSky,
            )
        )
        return newConnections

    def _findOverlappingLongNotePair(
        self,
        candidateItemIds: set[int] | None = None,
        skipPairs: set[frozenset[int]] | None = None,
    ) -> tuple[Connection, Connection] | None:
        """終点と始点が同じ位置で重なっているロングノーツの組を1つ返す。"""
        longNotesWithEnds: list[tuple[LongNote, Connection, Connection]] = []
        for longNote in self.chart.longNotes:
            if len(longNote.connections) < 2:
                continue
            longNotesWithEnds.append(
                (longNote, longNote.start, longNote.end)
            )

        def checkPair(
            earlierHold: LongNote,
            endConnection: Connection,
            laterHold: LongNote,
            startConnection: Connection,
        ) -> tuple[Connection, Connection] | None:
            if earlierHold.id == laterHold.id:
                return None
            if skipPairs is not None and (
                frozenset((endConnection.id, startConnection.id)) in skipPairs
            ):
                return None
            if abs(endConnection.beat - startConnection.beat) > 1e-6:
                return None
            if not _noteRangesOverlap(endConnection, startConnection):
                return None
            if not self.canConnectNotes(endConnection, startConnection):
                return None
            return endConnection, startConnection

        candidateStarts = longNotesWithEnds
        if candidateItemIds is not None:
            candidateStarts = [
                item
                for item in longNotesWithEnds
                if item[1].id in candidateItemIds
            ]
        for earlierHold, _earlierStart, endConnection in longNotesWithEnds:
            laterHolds = (
                longNotesWithEnds
                if candidateItemIds is None
                or endConnection.id in candidateItemIds
                else candidateStarts
            )
            for laterHold, startConnection, _laterEnd in laterHolds:
                found = checkPair(
                    earlierHold, endConnection, laterHold, startConnection
                )
                if found is not None:
                    return found
        return None

    def _replaceSelectionNotes(
        self,
        removedItems: list[Note | Connection],
        newItems: list[Note | Connection],
    ) -> None:
        """連結で消えた項目を選択していたら、近い項目へ選択を移す。"""
        if not self.selectedNotes or not newItems:
            return
        removedIds = {item.id for item in removedItems}
        replaced: list[Note | Connection] = []
        replacedIds: set[int] = set()
        for item in self.selectedNotes:
            selected = item
            if item.id in removedIds:
                selected = min(
                    newItems,
                    key=lambda candidate: (
                        abs(candidate.beat - item.beat)
                        + abs(candidate.lane - item.lane)
                    ),
                )
            if selected.id in replacedIds:
                continue
            replacedIds.add(selected.id)
            replaced.append(selected)
        self.selectedNotes = replaced

    def autoConnectLongNotes(
        self,
        candidateItemIds: set[int] | None = None,
        skipPairs: set[frozenset[int]] | None = None,
    ) -> list[Connection]:
        """終点と始点が重なったロングノーツを自動で連結する。"""
        connected: list[Connection] = []
        with self.editGroup():
            while True:
                pair = self._findOverlappingLongNotePair(
                    candidateItemIds, skipPairs
                )
                if pair is None:
                    break
                newItems = self.connectLongNotes(*pair)
                if not newItems:
                    break
                self._replaceSelectionNotes(list(pair), newItems)
                connected.extend(newItems)
        return connected

    def selectedSkyNote(self):
        """選択項目に紐づくSkyNoteと項目を返す（無ければ(None, None)）"""
        for item in self.selectedNotes:
            skyNote = self.skyNoteOf(item)
            if skyNote is not None:
                return item, skyNote
        return None, None

    def __post_init__(self):
        ensureLayers(self.chart)
        ensureConnectionIds(self.chart)
        validateChart(self.chart)
        self.activeLayerId = self.chart.layers[0].id if self.chart.layers else 0
        self.nextLayerId = (
            max((layer.id for layer in self.chart.layers), default=-1) + 1
        )
        self.nextNoteId = (
            max((note.id for note in self.chart.notes), default=-1) + 1
        )
        self.nextLongNoteId = (
            max((longNote.id for longNote in self.chart.longNotes), default=-1)
            + 1
        )
        self.nextConnectionId = (
            min(
                (
                    connection.id
                    for longNote in self.chart.longNotes
                    for connection in longNote.connections
                    if connection.id < 0
                ),
                default=0,
            )
            - 1
        )

    # --- 履歴（MMW4UC方式） ---
    def _selectionIds(self) -> list[int]:
        return [item.id for item in self.selectedNotes]

    def captureState(self) -> ChartState:
        """直接編集のUndo/Redo用に、譜面の現在状態を保存する。"""
        return ChartState(
            notes={
                note.id: (
                    note.beat,
                    note.lane,
                    note.width,
                    note.curveType,
                    note.flickType,
                    note.flag,
                    note.layer,
                )
                for note in self.chart.notes
            },
            longNotes={
                longNote.id: (
                    longNote.layer,
                    tuple(
                        (
                            connection.id,
                            connection.role,
                            connection.beat,
                            connection.lane,
                            connection.width,
                            connection.curveType,
                            connection.endpointType,
                            connection.connectorType,
                            connection.flickType,
                        )
                        for connection in longNote.connections
                    ),
                )
                for longNote in self.chart.longNotes
            },
            skyNotes={
                skyNote.anchorKey: tuple(
                    (
                        floating.beat,
                        floating.lane,
                        floating.positionY,
                        floating.laneCurveType,
                        floating.positionYCurveType,
                    )
                    for floating in skyNote.floatings
                )
                for skyNote in self.chart.skyNotes
            },
            chartMeta=(
                self.chart.id,
                self.chart.difficultyType,
                self.chart.difficulty.major,
                self.chart.difficulty.minor,
                self.chart.offset,
                self.chart.laneExtension,
            ),
            selection=tuple(self._selectionIds()),
        )

    @staticmethod
    def _stateDiff(before: ChartState, after: ChartState) -> ChartStateDiff:
        noteIds = set(before.notes) | set(after.notes)
        longNoteIds = set(before.longNotes) | set(after.longNotes)
        skyKeys = set(before.skyNotes) | set(after.skyNotes)
        return ChartStateDiff(
            notes={
                noteId: before.notes[noteId]
                for noteId in noteIds
                if before.notes.get(noteId) != after.notes.get(noteId)
                and noteId in before.notes
            },
            longNotes={
                longNoteId: before.longNotes[longNoteId]
                for longNoteId in longNoteIds
                if before.longNotes.get(longNoteId)
                != after.longNotes.get(longNoteId)
                and longNoteId in before.longNotes
            },
            skyNotes={
                key: before.skyNotes[key]
                for key in skyKeys
                if before.skyNotes.get(key) != after.skyNotes.get(key)
                and key in before.skyNotes
            },
            chartMeta=(
                before.chartMeta if before.chartMeta != after.chartMeta else None
            ),
        )

    @staticmethod
    def _stateConnectionGeometry(tuple_value: tuple) -> tuple[float, float, float]:
        return tuple_value[2], tuple_value[3], tuple_value[4]

    @classmethod
    def _overlapPairKeys(
        cls,
        state: ChartState,
        candidateItemIds: set[int] | None = None,
    ) -> set[frozenset[int]]:
        """スナップショット内で終点と始点が重なっている組のキーを返す。"""
        starts: list[tuple[int, tuple]] = []
        ends: list[tuple[int, tuple]] = []
        for _layer, connections in state.longNotes.values():
            if len(connections) < 2:
                continue
            start_tuple = connections[0]
            end_tuple = connections[-1]
            starts.append(
                (start_tuple[0], cls._stateConnectionGeometry(start_tuple))
            )
            ends.append(
                (end_tuple[0], cls._stateConnectionGeometry(end_tuple))
            )

        pairs: set[frozenset[int]] = set()

        def addPair(
            endId: int,
            endValues: tuple[float, float, float],
            startId: int,
            startValues: tuple[float, float, float],
        ) -> None:
            if endId == startId:
                return
            endBeat, endLane, endWidth = endValues
            startBeat, startLane, startWidth = startValues
            if abs(endBeat - startBeat) > 1e-6:
                return
            endWidth = max(1.0, endWidth)
            startWidth = max(1.0, startWidth)
            if not (
                endLane < startLane + startWidth - 1e-6
                and startLane < endLane + endWidth - 1e-6
            ):
                return
            pairs.add(frozenset((endId, startId)))

        if candidateItemIds is None:
            for endId, endValues in ends:
                for startId, startValues in starts:
                    addPair(endId, endValues, startId, startValues)
        else:
            candidateStarts = [
                item for item in starts if item[0] in candidateItemIds
            ]
            for endId, endValues in ends:
                targets = (
                    starts if endId in candidateItemIds else candidateStarts
                )
                for startId, startValues in targets:
                    addPair(endId, endValues, startId, startValues)
        return pairs

    def recordStateChange(self, before: ChartState) -> bool:
        """直接編集後の状態を履歴へ記録する（編集自体は適用済み）。"""
        for longNote in self.chart.longNotes:
            enforceLongNoteConnectionOrder(longNote)
        after = self.captureState()
        if before == after:
            return False

        changedItemIds: set[int] = set()
        for noteId, values in after.notes.items():
            if noteId not in before.notes or before.notes[noteId][:3] != values[:3]:
                changedItemIds.add(noteId)
        for longNoteId, (_layer, connections) in after.longNotes.items():
            previous = before.longNotes.get(longNoteId)
            if previous is None:
                changedItemIds.update(
                    connection[0] for connection in connections
                )
                continue
            previousById = {item[0]: item for item in previous[1]}
            for connection in connections:
                previousConnection = previousById.get(connection[0])
                if (
                    previousConnection is None
                    or self._stateConnectionGeometry(previousConnection)
                    != self._stateConnectionGeometry(connection)
                ):
                    changedItemIds.add(connection[0])

        overlapsBefore = self._overlapPairKeys(before, changedItemIds)
        action = ChartStateAction(
            type="chart_state",
            data=None,
            before=self._stateDiff(before, after),
            after=self._stateDiff(after, before),
        )
        alreadyGrouped = self._editGroupDepth > 0
        if not alreadyGrouped:
            self.beginEdit()
            self._groupSelectionBefore = list(before.selection)
        try:
            if self._groupActions is None:
                self._groupActions = []
            self._groupActions.append(action)
            if changedItemIds:
                self.autoConnectLongNotes(changedItemIds, overlapsBefore)
        finally:
            if not alreadyGrouped:
                self.endEdit()
        return True

    def _commitHistory(
        self, actions: list[Action], before: list[int], after: list[int]
    ):
        if self.historyCursor < len(self.history):
            del self.history[self.historyCursor :]
        self.history.append(
            HistoryEntry(
                actions=list(actions),
                selectionBefore=list(before),
                selectionAfter=list(after),
            )
        )
        self.historyCursor = len(self.history)

    def beginEdit(self):
        if self._editGroupDepth == 0:
            self._groupActions = []
            self._groupSelectionBefore = self._selectionIds()
        self._editGroupDepth += 1

    def endEdit(self):
        if self._editGroupDepth <= 0:
            return
        self._editGroupDepth -= 1
        if self._editGroupDepth > 0:
            return
        actions = self._groupActions or []
        before = self._groupSelectionBefore or []
        self._groupActions = None
        self._groupSelectionBefore = None
        if actions:
            self._commitHistory(actions, before, self._selectionIds())

    @contextmanager
    def editGroup(self) -> Iterator[None]:
        self.beginEdit()
        try:
            yield
        finally:
            self.endEdit()

    def pushAction(self, action: Action):
        before = self._selectionIds()
        self.processActions(action, True)
        if self._editGroupDepth > 0:
            if self._groupActions is None:
                self._groupActions = []
            self._groupActions.append(action)
        else:
            self._commitHistory(
                [action], before, self._selectionIds()
            )

    def canUndo(self) -> bool:
        return self.historyCursor > 0

    def canRedo(self) -> bool:
        return self.historyCursor < len(self.history)

    def _restoreSelection(self, ids: list[int]):
        notesById = {note.id: note for note in self.chart.notes}
        connectionsById = {
            connection.id: connection
            for longNote in self.chart.longNotes
            for connection in longNote.connections
        }
        items: list[Note | Connection] = []
        for itemId in ids:
            if itemId >= 0:
                item = notesById.get(itemId)
            else:
                item = connectionsById.get(itemId)
            if item is not None:
                items.append(item)
        self.selectedNotes = items
        if not any(self.skyNoteOf(item) is not None for item in self.selectedNotes):
            self.selectedKnotIndex = None

    def undo(self) -> bool:
        if self._editGroupDepth > 0 or not self.canUndo():
            return False
        self.historyCursor -= 1
        entry = self.history[self.historyCursor]
        for action in reversed(entry.actions):
            self.processActions(action, False)
        self._restoreSelection(entry.selectionBefore)
        return True

    def redo(self) -> bool:
        if self._editGroupDepth > 0 or not self.canRedo():
            return False
        entry = self.history[self.historyCursor]
        for action in entry.actions:
            self.processActions(action, True)
        self.historyCursor += 1
        self._restoreSelection(entry.selectionAfter)
        return True

    def loadChart(self, chart: Chart):
        """譜面を読み込み、履歴と選択をリセット"""
        ensureLayers(chart)
        ensureConnectionIds(chart)
        validateChart(chart)
        self.chart = chart
        self.selectedNotes = []
        self.history.clear()
        self.historyCursor = 0
        self._editGroupDepth = 0
        self._groupActions = None
        self._groupSelectionBefore = None
        self.selectedKnotIndex = None
        self.activeLayerId = chart.layers[0].id if chart.layers else 0
        self.nextLayerId = max((layer.id for layer in chart.layers), default=-1) + 1
        self.nextNoteId = max((note.id for note in chart.notes), default=-1) + 1
        self.nextLongNoteId = (
            max((longNote.id for longNote in chart.longNotes), default=-1) + 1
        )
        self.nextConnectionId = (
            min(
                (
                    connection.id
                    for longNote in chart.longNotes
                    for connection in longNote.connections
                    if connection.id < 0
                ),
                default=0,
            )
            - 1
        )

    def _skyKey(self, skyNote: SkyNote) -> tuple[SkyAnchorKind, int]:
        return skyNote.anchorKind, skyNote.anchorId

    def processActions(self, action: Action, redo: bool = False) -> bool:
        if isinstance(action, ChartStateAction):
            state = action.after if redo else action.before
            self._applyState(state)
            return True
        if isinstance(action, NoteAction):
            skyNote = action.skyNote

            def addSkyNote():
                if skyNote is not None and all(
                    s.anchorKey != skyNote.anchorKey
                    for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(skyNote)

            def removeSkyNote():
                if skyNote is not None:
                    self.chart.skyNotes[:] = [
                        s
                        for s in self.chart.skyNotes
                        if s.anchorKey != skyNote.anchorKey
                    ]

            if action.type == "note_place":
                if not redo:
                    self.chart.notes.remove(action.data)
                    removeSkyNote()
                else:
                    self.chart.notes.append(action.data)
                    addSkyNote()
            elif action.type == "note_remove":
                if redo:
                    self.chart.notes.remove(action.data)
                    removeSkyNote()
                else:
                    self.chart.notes.append(action.data)
                    addSkyNote()

            self.chart.notes.sort(key=lambda n: n.beat)
            return True
        if isinstance(action, LongNotePlaceAction):
            if redo:
                if all(
                    ln.id != action.data.id for ln in self.chart.longNotes
                ):
                    self.chart.longNotes.append(action.data)
                if action.skyNote is not None and all(
                    s.anchorKey != action.skyNote.anchorKey
                    for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(action.skyNote)
            else:
                self.chart.longNotes[:] = [
                    ln
                    for ln in self.chart.longNotes
                    if ln.id != action.data.id
                ]
                if action.skyNote is not None:
                    self.chart.skyNotes[:] = [
                        s
                        for s in self.chart.skyNotes
                        if s.anchorKey != action.skyNote.anchorKey
                    ]
            return True
        if isinstance(action, LongNoteConnectorAction):
            if redo:
                action.data.connections[:] = list(action.connectionsAfter)
            else:
                action.data.connections[:] = list(action.connectionsBefore)
            return True
        if isinstance(action, LongNoteAction):
            # ロングノーツ1本の削除/復元
            if redo:
                self.chart.longNotes[:] = [
                    ln
                    for ln in self.chart.longNotes
                    if ln.id != action.data.id
                ]
                if action.skyNote is not None:
                    self.chart.skyNotes[:] = [
                        s
                        for s in self.chart.skyNotes
                        if s.anchorKey != action.skyNote.anchorKey
                    ]
            else:
                if all(
                    ln.id != action.data.id for ln in self.chart.longNotes
                ):
                    self.chart.longNotes.append(action.data)
                if action.skyNote is not None and all(
                    s.anchorKey != action.skyNote.anchorKey
                    for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(action.skyNote)
            return True
        if isinstance(action, LongNoteSplitAction):
            longNote = action.data
            newLongNote = action.newLongNote
            if redo:
                longNote.connections[:] = list(action.firstHalfConnections)
                if all(
                    ln.id != newLongNote.id for ln in self.chart.longNotes
                ):
                    self.chart.longNotes.append(newLongNote)
                if action.skyNote is not None:
                    if action.firstHalfFloatings is not None:
                        action.skyNote.floatings[:] = _copyFloatings(
                            action.firstHalfFloatings
                        )
                    if all(
                        s.anchorKey != action.skyNote.anchorKey
                        for s in self.chart.skyNotes
                    ):
                        self.chart.skyNotes.append(action.skyNote)
                if action.newSkyNote is not None and all(
                    s.anchorKey != action.newSkyNote.anchorKey
                    for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(action.newSkyNote)
            else:
                longNote.connections[:] = list(action.originalConnections)
                self.chart.longNotes[:] = [
                    ln
                    for ln in self.chart.longNotes
                    if ln.id != newLongNote.id
                ]
                if action.skyNote is not None:
                    if action.originalFloatings is not None:
                        action.skyNote.floatings[:] = _copyFloatings(
                            action.originalFloatings
                        )
                    if all(
                        s.anchorKey != action.skyNote.anchorKey
                        for s in self.chart.skyNotes
                    ):
                        self.chart.skyNotes.append(action.skyNote)
                if action.newSkyNote is not None:
                    self.chart.skyNotes[:] = [
                        s
                        for s in self.chart.skyNotes
                        if s.anchorKey != action.newSkyNote.anchorKey
                    ]
            return True
        if isinstance(action, LongNoteConnectAction):
            longNote = action.data
            removedLongNote = action.removedLongNote
            if redo:
                longNote.connections[:] = list(action.mergedConnections)
                self.chart.longNotes[:] = [
                    ln
                    for ln in self.chart.longNotes
                    if ln.id != removedLongNote.id
                ]
                if (
                    action.earlierSkyNote is not None
                    and action.mergedFloatings is not None
                ):
                    action.earlierSkyNote.floatings[:] = _copyFloatings(
                        action.mergedFloatings
                    )
                if action.laterSkyNote is not None:
                    if action.removeLaterSky:
                        laterKey = action.laterSkyNote.anchorKey
                        self.chart.skyNotes[:] = [
                            s
                            for s in self.chart.skyNotes
                            if s.anchorKey != laterKey
                        ]
                    else:
                        action.laterSkyNote.anchorKind = SkyAnchorKind.long
                        action.laterSkyNote.anchorId = longNote.id
            else:
                longNote.connections[:] = list(action.originalConnections)
                if all(
                    ln.id != removedLongNote.id
                    for ln in self.chart.longNotes
                ):
                    self.chart.longNotes.append(removedLongNote)
                if (
                    action.earlierSkyNote is not None
                    and action.earlierOriginalFloatings is not None
                ):
                    action.earlierSkyNote.floatings[:] = _copyFloatings(
                        action.earlierOriginalFloatings
                    )
                if action.laterSkyNote is not None:
                    if action.laterSkyOriginalId is not None:
                        action.laterSkyNote.anchorKind = SkyAnchorKind.long
                        action.laterSkyNote.anchorId = action.laterSkyOriginalId
                    if action.removeLaterSky and all(
                        s.anchorKey != action.laterSkyNote.anchorKey
                        for s in self.chart.skyNotes
                    ):
                        self.chart.skyNotes.append(action.laterSkyNote)
            return True
        if isinstance(action, SkyNoteAction):
            skyNote = action.data
            doAdd = (action.type == "sky_place" and redo) or (
                action.type == "sky_remove" and not redo
            )
            if doAdd:
                if all(
                    s.anchorKey != skyNote.anchorKey
                    for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(skyNote)
            else:
                self.chart.skyNotes[:] = [
                    s
                    for s in self.chart.skyNotes
                    if s.anchorKey != skyNote.anchorKey
                ]
            return True
        return False

    def _applyState(self, state: ChartStateDiff):
        """スナップショットの差分を譜面へ適用する。"""
        notesById = {note.id: note for note in self.chart.notes}
        for noteId, values in state.notes.items():
            note = notesById.get(noteId)
            if note is None:
                continue
            (
                note.beat,
                note.lane,
                note.width,
                note.curveType,
                note.flickType,
                note.flag,
                note.layer,
            ) = values
        self.chart.notes.sort(key=lambda note: note.beat)

        for longNote in self.chart.longNotes:
            saved = state.longNotes.get(longNote.id)
            if saved is None:
                continue
            layer, connectionTuples = saved
            longNote.layer = layer
            existingById = {
                connection.id: connection
                for connection in longNote.connections
            }
            restored: list[Connection] = []
            for tupleValue in connectionTuples:
                (
                    connectionId,
                    role,
                    beat,
                    lane,
                    width,
                    curveType,
                    endpointType,
                    connectorType,
                    flickType,
                ) = tupleValue
                connection = existingById.get(connectionId)
                if connection is None:
                    connection = Connection(
                        id=connectionId,
                        role=role,
                        beat=beat,
                        lane=lane,
                        width=width,
                        curveType=curveType,
                        endpointType=endpointType,
                        connectorType=connectorType,
                        flickType=flickType,
                    )
                else:
                    connection.role = role
                    connection.beat = beat
                    connection.lane = lane
                    connection.width = width
                    connection.curveType = curveType
                    connection.endpointType = endpointType
                    connection.connectorType = connectorType
                    connection.flickType = flickType
                restored.append(connection)
            longNote.connections[:] = restored

        skyByKey = {
            skyNote.anchorKey: skyNote for skyNote in self.chart.skyNotes
        }
        for key, saved in state.skyNotes.items():
            skyNote = skyByKey.get(key)
            if skyNote is None:
                continue
            skyNote.floatings[:] = [
                SkyNoteFloating(
                    beat=beat,
                    lane=lane,
                    positionY=positionY,
                    laneCurveType=laneCurve,
                    positionYCurveType=positionCurve,
                )
                for (
                    beat,
                    lane,
                    positionY,
                    laneCurve,
                    positionCurve,
                ) in saved
            ]

        if state.chartMeta is not None:
            (
                chartId,
                difficultyType,
                major,
                minor,
                offset,
                laneExtension,
            ) = state.chartMeta
            self.chart.id = chartId
            self.chart.difficultyType = difficultyType
            self.chart.difficulty = FixedInteger(major=major, minor=minor)
            self.chart.offset = offset
            self.chart.laneExtension = int(laneExtension)
