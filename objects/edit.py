from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

from objects.chart import (
    Chart,
    enforceSkyKnotBeats,
    ensureLayers,
    normalizeLongNotes,
)
from objects.note import (
    Change,
    CurveType,
    FlickType,
    Layer,
    LongNote,
    Note,
    NoteFlag,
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


def _defaultFloating(note: Note) -> SkyNoteFloating:
    """knot が空になった側へ補う既定 knot（始点中央・Y=0）。"""
    return SkyNoteFloating(
        beat=note.beat,
        lane=note.lane + note.width / 2,
        positionY=0.0,
    )


def _noteRangesOverlap(first: Note, second: Note, epsilon: float = 1e-6) -> bool:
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
    # スカイノーツの場合、ノーツと同一idのSkyNoteを一緒に扱う
    skyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNoteAction(Action):
    """ロングノーツをまとめて削除/復元する（始点・終点・支点のノーツごと）"""

    data: LongNote
    notes: list[Note]
    skyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNotePlaceAction(Action):
    """ロングノーツを新規配置する。"""

    data: LongNote
    notes: list[Note]
    skyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNoteConnectorAction(Action):
    """ロングノーツに中間点（コネクター）を追加する。"""

    data: LongNote
    note: Note
    stepsBefore: list[int]
    stepsAfter: list[int]


@dataclass(kw_only=True)
class LongNoteSplitAction(Action):
    """ロングノーツを中継点（コネクター）で2つに分割する操作（MMWの「切断」相当）。

    data: 分割される元のロングノーツ（ライブ参照。steps は分割で変化する）
    originalSteps: 分割前の steps（undo で復元する）
    firstHalfSteps: 分割後の前半ロングノーツの steps（redo で適用する）
    newLongNote: 新設する後半のロングノーツ
    newNotes: 新設したノーツ（[前半の終点, 後半の始点]）
    removedNote: 分割に使用した中継点ノーツ（削除される）
    skyNote: 元ロングノーツに紐づくスカイノーツ（あれば）
    originalFloatings: 分割前の skyNote.floatings（undo 用）
    firstHalfFloatings: 分割後の前半の knot 列（redo 用）
    newSkyNote: 後半に新設するスカイノーツ（あれば）
    """

    data: LongNote
    originalSteps: list[int]
    firstHalfSteps: list[int]
    newLongNote: LongNote
    newNotes: list[Note]
    removedNote: Note
    skyNote: SkyNote | None = None
    originalFloatings: list[SkyNoteFloating] | None = None
    firstHalfFloatings: list[SkyNoteFloating] | None = None
    newSkyNote: SkyNote | None = None


@dataclass(kw_only=True)
class LongNoteConnectAction(Action):
    """2つのロングノーツを連結して1つにする操作（MMWの「連結」相当）。

    data: 連結後に残る元のロングノーツ（ライブ参照。steps は連結で変化する）
    originalSteps: 連結前の steps（undo で復元する）
    mergedSteps: 連結後の steps（redo で適用する）
    removedLongNote: 連結で削除される後半のロングノーツ
    removedNotes: 削除されるノーツ（[前半の終点, 後半の始点]）
    newNotes: 新設する中継点ノーツ（終点と始点が同位置なら1つ）
    earlierSkyNote: 前半ロングノーツのスカイノーツ（あれば）
    earlierOriginalFloatings: 連結前の前半スカイの knot 列（undo 用）
    mergedFloatings: 連結後の前半スカイの knot 列（redo 用）
    laterSkyNote: 後半ロングノーツのスカイノーツ（あれば）
    laterSkyOriginalId: 後半スカイの元の id（undo 用）
    removeLaterSky: redo で後半スカイを削除するか
    """

    data: LongNote
    originalSteps: list[int]
    mergedSteps: list[int]
    removedLongNote: LongNote
    removedNotes: list[Note]
    newNotes: list[Note]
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
    note: Note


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
    skyNotes: dict[int, tuple]
    chartMeta: tuple
    selection: tuple[int, ...]


@dataclass
class ChartStateDiff:
    """スナップショット間で変更された部分だけを保持する。"""

    notes: dict[int, tuple]
    longNotes: dict[int, tuple]
    skyNotes: dict[int, tuple]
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
    selectedNotes: list[Note] = field(default_factory=list)
    editMode: EditMode = EditMode.SELECT
    nextNoteId: int = field(init=False, default=0)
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
        default=None, init=False, repr=False
    )
    _groupSelectionBefore: list[int] | None = field(
        default=None, init=False, repr=False
    )

    # --- レイヤー操作 ---
    def activeLayer(self) -> Layer | None:
        """現在アクティブなレイヤーを返す（無ければ None）"""
        return next(
            (layer for layer in self.chart.layers if layer.id == self.activeLayerId),
            None,
        )

    def activeLayerChanges(self) -> list[Change]:
        """アクティブレイヤーの変更リスト（実体を返す。無ければ空リスト）"""
        layer = self.activeLayer()
        return layer.changes if layer is not None else []

    def setActiveLayer(self, layer_id: int) -> None:
        if any(layer.id == layer_id for layer in self.chart.layers):
            self.activeLayerId = layer_id

    def addLayer(self, name: str | None = None) -> Layer:
        """新しいレイヤーを追加し、アクティブにする。

        新しいレイヤーは現在のアクティブレイヤーの変更（小節線・BPM等）を
        コピーして初期化する（空だと時間計算・描画が破綻するため）。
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
        if self.activeLayerId == layer_id:
            self.activeLayerId = fallback
        return True

    def renameLayer(self, layer_id: int, name: str) -> None:
        layer = next(
            (layer for layer in self.chart.layers if layer.id == layer_id), None
        )
        if layer is not None:
            layer.name = name

    def longNoteSkyNote(self, longNote: LongNote) -> SkyNote | None:
        """ロングノーツに紐づくSkyNoteを返す。

        スカイノーツは常に「アンカーノーツのid」で識別する（通常ノーツと同じ
        規則）。ロングノーツのアンカーは始点(steps[0])。
        """
        if not longNote.steps:
            return None
        anchorId = longNote.steps[0]
        return next(
            (s for s in self.chart.skyNotes if s.id == anchorId),
            None,
        )

    def splitLongNoteAt(self, note: Note) -> list[Note] | None:
        """ロングノーツの中継点ノーツでロングノーツを2つに分割する。

        MMW4CCの「切断」(Split Hold) 相当。note を消費し、その位置に
        「前半の終点」「後半の始点」の2ノーツを新設する。後半のステップは
        新設したロングノーツへ移す。成功したら新設2ノーツを返し、
        分割できなければ None を返す。
        """
        longNote = next(
            (ln for ln in self.chart.longNotes if note.id in ln.steps), None
        )
        if longNote is None or len(longNote.steps) < 3:
            return None
        pos = longNote.steps.index(note.id)
        # 始点・終点以外（中継点）でのみ分割できる
        if pos <= 0 or pos >= len(longNote.steps) - 1:
            return None
        startNote = next(
            (n for n in self.chart.notes if n.id == longNote.steps[0]), None
        )
        if startNote is None:
            return None

        originalSteps = list(longNote.steps)

        # 分割位置に「前半の終点」ノーツを新設（終点の曲線は描画に使われない）
        newEndId = self.nextNoteId
        self.nextNoteId += 1
        newEndNote = Note(
            id=newEndId,
            beat=note.beat,
            lane=note.lane,
            width=note.width,
            curveType=CurveType.linear,
            flickType=FlickType.none,
            flag=NoteFlag.longNote,
            layer=startNote.layer,
        )

        # 分割位置に「後半の始点」ノーツを新設（中継点から先の曲線を踏襲）
        newStartId = self.nextNoteId
        self.nextNoteId += 1
        newStartNote = Note(
            id=newStartId,
            beat=note.beat,
            lane=note.lane,
            width=note.width,
            curveType=note.curveType,
            flickType=FlickType.none,
            flag=NoteFlag.longNote,
            layer=startNote.layer,
        )

        # 後半のロングノーツを新設（始点は新設、以降は元の中継点以降のステップ）
        newLongNote = LongNote(
            id=self.nextNoteId,
            steps=[newStartId] + originalSteps[pos + 1 :],
        )
        self.nextNoteId += 1

        # 前半は元のロングノーツを短くして終点を新設ノーツに差し替える
        firstHalfSteps = originalSteps[:pos] + [newEndId]

        # スカイノーツは拍で前半・後半に分配する。分割拍の knot は
        # 両方にコピーする（同拍重複はレギュレーションで警告）。
        skyNote = self.longNoteSkyNote(longNote)
        originalFloatings = None
        firstHalfFloatings = None
        newSkyNote = None
        if skyNote is not None:
            originalFloatings = _copyFloatings(skyNote.floatings)
            firstHalfFloatings = [
                _copyFloating(floating)
                for floating in skyNote.floatings
                if floating.beat <= note.beat + 1e-6
            ]
            secondHalfFloatings = [
                _copyFloating(floating)
                for floating in skyNote.floatings
                if floating.beat >= note.beat - 1e-6
            ]
            if not firstHalfFloatings:
                firstHalfFloatings = [_defaultFloating(startNote)]
            if not secondHalfFloatings:
                secondHalfFloatings = [_defaultFloating(newStartNote)]
            enforceSkyKnotBeats(firstHalfFloatings)
            enforceSkyKnotBeats(secondHalfFloatings)
            newSkyNote = SkyNote(
                id=newStartId,
                floatings=secondHalfFloatings,
            )

        self.pushAction(
            LongNoteSplitAction(
                type="long_note_split",
                data=longNote,
                originalSteps=originalSteps,
                firstHalfSteps=firstHalfSteps,
                newLongNote=newLongNote,
                newNotes=[newEndNote, newStartNote],
                removedNote=note,
                skyNote=skyNote,
                originalFloatings=originalFloatings,
                firstHalfFloatings=firstHalfFloatings,
                newSkyNote=newSkyNote,
            )
        )
        return [newEndNote, newStartNote]

    def canConnectNotes(self, note1: Note, note2: Note) -> bool:
        """2ノーツがロングノーツの連結（前半の終点＋後半の始点）に使えるか。

        MMW4CCの selectionCanConnect 相当。異なるロングノーツの終点と始点で、
        終点が始点より前（または同時刻）のときだけ連結できる。
        """
        if note1.id == note2.id:
            return False
        ln1 = next(
            (ln for ln in self.chart.longNotes if note1.id in ln.steps), None
        )
        ln2 = next(
            (ln for ln in self.chart.longNotes if note2.id in ln.steps), None
        )
        if ln1 is None or ln2 is None or ln1.id == ln2.id:
            return False
        if len(ln1.steps) < 2 or len(ln2.steps) < 2:
            return False

        # 一方は終点(steps[-1])、他方は始点(steps[0])でなければならない
        if ln1.steps[-1] == note1.id and ln2.steps[0] == note2.id:
            endNote, startNote = note1, note2
        elif ln2.steps[-1] == note2.id and ln1.steps[0] == note1.id:
            endNote, startNote = note2, note1
        else:
            return False

        # 終点が始点より前（または同時刻）でなければならない
        return endNote.beat <= startNote.beat + 1e-6

    def connectLongNotes(self, note1: Note, note2: Note) -> list[Note] | None:
        """2つのロングノーツを連結して1つにする（MMW4CCの「連結」相当）。

        前半の終点ノーツと後半の始点ノーツを消費し、その位置に中継点
        ノーツを新設する（終点と始点が同じ位置なら1つにまとめる）。
        後半のステップは前半のロングノーツへ移す。
        成功したら新設ノーツを返し、連結できなければ None を返す。
        """
        if not self.canConnectNotes(note1, note2):
            return None

        ln1 = next(ln for ln in self.chart.longNotes if note1.id in ln.steps)
        ln2 = next(ln for ln in self.chart.longNotes if note2.id in ln.steps)
        if ln1.steps[-1] == note1.id and ln2.steps[0] == note2.id:
            endNote, startNote = note1, note2
            earlierHold, laterHold = ln1, ln2
        else:
            endNote, startNote = note2, note1
            earlierHold, laterHold = ln2, ln1

        earlierStart = next(
            (n for n in self.chart.notes if n.id == earlierHold.steps[0]), None
        )
        if earlierStart is None:
            return None

        originalSteps = list(earlierHold.steps)
        laterSteps = list(laterHold.steps)

        newNotes: list[Note]
        if abs(endNote.beat - startNote.beat) <= 1e-6:
            # 終点と始点が同じ位置: 2つ作ると同じ位置に中継点が重なるため
            # 1つの中継点にまとめる（後半始点の曲線・種類を踏襲）
            newMidId = self.nextNoteId
            self.nextNoteId += 1
            newMid = Note(
                id=newMidId,
                beat=startNote.beat,
                lane=startNote.lane,
                width=startNote.width,
                curveType=startNote.curveType,
                flickType=FlickType.none,
                flag=NoteFlag.longNote,
                layer=earlierStart.layer,
                longNoteStep=startNote.longNoteStep,
            )
            newNotes = [newMid]
            mergedSteps = originalSteps[:-1] + [newMidId] + laterSteps[1:]
        else:
            # 前半の終点位置に新設する中継点（直線で繋ぐ）
            newMid1Id = self.nextNoteId
            self.nextNoteId += 1
            newMid1 = Note(
                id=newMid1Id,
                beat=endNote.beat,
                lane=endNote.lane,
                width=endNote.width,
                curveType=CurveType.linear,
                flickType=FlickType.none,
                flag=NoteFlag.longNote,
                layer=earlierStart.layer,
            )

            # 後半の始点位置に新設する中継点（後半始点の曲線・種類を踏襲）
            newMid2Id = self.nextNoteId
            self.nextNoteId += 1
            newMid2 = Note(
                id=newMid2Id,
                beat=startNote.beat,
                lane=startNote.lane,
                width=startNote.width,
                curveType=startNote.curveType,
                flickType=FlickType.none,
                flag=NoteFlag.longNote,
                layer=earlierStart.layer,
                longNoteStep=startNote.longNoteStep,
            )
            newNotes = [newMid1, newMid2]

            # 前半のステップ（終点除く）＋新設2中継点＋後半のステップ（始点除く）
            mergedSteps = (
                originalSteps[:-1] + [newMid1Id, newMid2Id] + laterSteps[1:]
            )

        beatById = {n.id: n.beat for n in self.chart.notes}
        for note in newNotes:
            beatById[note.id] = note.beat
        mergedSteps.sort(key=lambda i: beatById[i])

        # スカイノーツの引き継ぎ。
        # - 両方にある: 後半の knot を前半へマージし、後半スカイを削除
        # - 後半だけにある: 前半の始点IDへ付け替えて引き継ぐ
        # - 前半だけにある: そのまま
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
            enforceSkyKnotBeats(mergedFloatings)
            laterSkyOriginalId = laterSkyNote.id
            removeLaterSky = True
        elif earlierSkyNote is None and laterSkyNote is not None:
            laterSkyOriginalId = laterSkyNote.id

        self.pushAction(
            LongNoteConnectAction(
                type="long_note_connect",
                data=earlierHold,
                originalSteps=originalSteps,
                mergedSteps=mergedSteps,
                removedLongNote=laterHold,
                removedNotes=[endNote, startNote],
                newNotes=newNotes,
                earlierSkyNote=earlierSkyNote,
                earlierOriginalFloatings=earlierOriginalFloatings,
                mergedFloatings=mergedFloatings,
                laterSkyNote=laterSkyNote,
                laterSkyOriginalId=laterSkyOriginalId,
                removeLaterSky=removeLaterSky,
            )
        )
        return newNotes

    def _findOverlappingLongNotePair(
        self,
        candidateNoteIds: set[int] | None = None,
        skipPairs: set[frozenset[int]] | None = None,
    ) -> tuple[Note, Note] | None:
        """終点と始点が同じ位置で重なっているロングノーツの組を1つ返す。

        始点同士・終点同士の重なりは対象外。candidateNoteIds を指定した
        場合は、そのidのノーツ（終点または始点）が関与する組だけを対象に
        する。skipPairs に含まれる組（編集前から重なっていた組）は対象外。
        """
        notesById = {note.id: note for note in self.chart.notes}
        longNotesWithEnds: list[tuple[LongNote, Note, Note]] = []
        for longNote in self.chart.longNotes:
            if len(longNote.steps) < 2:
                continue
            startNote = notesById.get(longNote.steps[0])
            endNote = notesById.get(longNote.steps[-1])
            if startNote is None or endNote is None:
                continue
            longNotesWithEnds.append((longNote, startNote, endNote))

        def checkPair(
            earlierHold: LongNote,
            endNote: Note,
            laterHold: LongNote,
            startNote: Note,
        ) -> tuple[Note, Note] | None:
            if earlierHold.id == laterHold.id:
                return None
            if skipPairs is not None and (
                frozenset((endNote.id, startNote.id)) in skipPairs
            ):
                return None
            if abs(endNote.beat - startNote.beat) > 1e-6:
                return None
            if not _noteRangesOverlap(endNote, startNote):
                return None
            if not self.canConnectNotes(endNote, startNote):
                return None
            return endNote, startNote

        candidateStarts = longNotesWithEnds
        if candidateNoteIds is not None:
            candidateStarts = [
                item
                for item in longNotesWithEnds
                if item[1].id in candidateNoteIds
            ]
        for earlierHold, _earlierStart, endNote in longNotesWithEnds:
            laterHolds = (
                longNotesWithEnds
                if candidateNoteIds is None
                or endNote.id in candidateNoteIds
                else candidateStarts
            )
            for laterHold, startNote, _laterEnd in laterHolds:
                found = checkPair(earlierHold, endNote, laterHold, startNote)
                if found is not None:
                    return found
        return None

    def _replaceSelectionNotes(
        self, removedNotes: list[Note], newNotes: list[Note]
    ) -> None:
        """連結で消えたノーツを選択していたら、近い中継点へ選択を移す。"""
        if not self.selectedNotes or not newNotes:
            return
        removedIds = {note.id for note in removedNotes}
        replaced: list[Note] = []
        replacedIds: set[int] = set()
        for note in self.selectedNotes:
            selectedNote = note
            if note.id in removedIds:
                selectedNote = min(
                    newNotes,
                    key=lambda candidate: (
                        abs(candidate.beat - note.beat)
                        + abs(candidate.lane - note.lane)
                    ),
                )
            if selectedNote.id in replacedIds:
                continue
            replacedIds.add(selectedNote.id)
            replaced.append(selectedNote)
        self.selectedNotes = replaced

    def autoConnectLongNotes(
        self,
        candidateNoteIds: set[int] | None = None,
        skipPairs: set[frozenset[int]] | None = None,
    ) -> list[Note]:
        """終点と始点が重なったロングノーツを自動で連結する。

        始点同士・終点同士が重なっていても連結しない。
        candidateNoteIds を指定した場合は、そのノーツが関与する重なりだけを
        対象にする。skipPairs に含まれる組（編集前から重なっていた組）は
        連結しない。連結で新設した中継点ノーツのリストを返す。
        """
        connected: list[Note] = []
        with self.editGroup():
            while True:
                pair = self._findOverlappingLongNotePair(
                    candidateNoteIds, skipPairs
                )
                if pair is None:
                    break
                newNotes = self.connectLongNotes(*pair)
                if not newNotes:
                    break
                self._replaceSelectionNotes(list(pair), newNotes)
                connected.extend(newNotes)
        return connected

    def skyNoteOf(self, note: Note) -> SkyNote | None:
        """ノーツに紐づくSkyNoteを返す（ロングノーツは本体に紐づく）

        ロングノーツの判定は flag ではなく steps 所属で行う。始点/終点は
        trace/hidden のタイプを持てるため、flag == longNote で判定すると
        スカイノーツを見失う。
        """
        longNote = next(
            (ln for ln in self.chart.longNotes if note.id in ln.steps),
            None,
        )
        if longNote is not None:
            return self.longNoteSkyNote(longNote)
        return next((s for s in self.chart.skyNotes if s.id == note.id), None)

    def selectedSkyNote(self):
        """選択ノーツに紐づくSkyNoteとノーツを返す（無ければ(None, None)）"""
        for note in self.selectedNotes:
            skyNote = self.skyNoteOf(note)
            if skyNote is not None:
                return note, skyNote
        return None, None

    def __post_init__(self):
        ensureLayers(self.chart)
        normalizeLongNotes(self.chart)
        self.activeLayerId = self.chart.layers[0].id if self.chart.layers else 0
        self.nextLayerId = (
            max((layer.id for layer in self.chart.layers), default=-1) + 1
        )
        self.nextNoteId = (
            max(
                (note.id for note in self.chart.notes),
                default=-1,
            )
            + 1
        )

    # --- 履歴（MMW4UC方式） ---
    def _selectionIds(self) -> list[int]:
        return [note.id for note in self.selectedNotes]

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
                    note.longNoteStep,
                )
                for note in self.chart.notes
            },
            longNotes={
                longNote.id: (tuple(longNote.steps),)
                for longNote in self.chart.longNotes
            },
            skyNotes={
                skyNote.id: tuple(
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
        skyNoteIds = set(before.skyNotes) | set(after.skyNotes)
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
                skyNoteId: before.skyNotes[skyNoteId]
                for skyNoteId in skyNoteIds
                if before.skyNotes.get(skyNoteId)
                != after.skyNotes.get(skyNoteId)
                and skyNoteId in before.skyNotes
            },
            chartMeta=(
                before.chartMeta if before.chartMeta != after.chartMeta else None
            ),
        )

    @staticmethod
    def _overlapPairKeys(
        state: ChartState, candidateNoteIds: set[int] | None = None
    ) -> set[frozenset[int]]:
        """スナップショット内で終点と始点が重なっている組のキーを返す。

        編集前から存在する重なりを自動連結の対象外にするために使う。
        candidateNoteIds を指定した場合は、そのノーツが関与する組だけを返す。
        """
        notes = state.notes
        ends: list[tuple[int, tuple]] = []
        starts: list[tuple[int, tuple]] = []
        for (steps,) in state.longNotes.values():
            if len(steps) < 2:
                continue
            startId, endId = steps[0], steps[-1]
            if startId not in notes or endId not in notes:
                continue
            starts.append((startId, notes[startId]))
            ends.append((endId, notes[endId]))

        pairs: set[frozenset[int]] = set()

        def addPair(
            endId: int, endValues: tuple, startId: int, startValues: tuple
        ) -> None:
            if endId == startId:
                return
            endBeat, endLane, endWidth = endValues[:3]
            startBeat, startLane, startWidth = startValues[:3]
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

        if candidateNoteIds is None:
            for endId, endValues in ends:
                for startId, startValues in starts:
                    addPair(endId, endValues, startId, startValues)
        else:
            candidateStarts = [
                item for item in starts if item[0] in candidateNoteIds
            ]
            for endId, endValues in ends:
                targets = (
                    starts if endId in candidateNoteIds else candidateStarts
                )
                for startId, startValues in targets:
                    addPair(endId, endValues, startId, startValues)
        return pairs

    def recordStateChange(self, before: ChartState) -> bool:
        """直接編集後の状態を履歴へ記録する（編集自体は適用済み）。"""
        after = self.captureState()
        if before == after:
            return False
        # 位置が変わった（または新設された）ノーツだけを自動連結の対象にする。
        # 編集前から重なっていた組は、分割直後など意図的な重なりなので連結しない。
        changedNoteIds = {
            noteId
            for noteId, values in after.notes.items()
            if noteId not in before.notes
            or before.notes[noteId][:3] != values[:3]
        }
        overlapsBefore = self._overlapPairKeys(before, changedNoteIds)
        action = ChartStateAction(
            type="chart_state",
            data=None,
            before=self._stateDiff(before, after),
            after=self._stateDiff(after, before),
        )
        # 状態変更と自動連結を1回のUndo/Redoにまとめる
        alreadyGrouped = self._editGroupDepth > 0
        if not alreadyGrouped:
            self.beginEdit()
            # 自動連結前の選択（＝編集前の選択）をUndo時の選択にする
            self._groupSelectionBefore = list(before.selection)
        try:
            if self._groupActions is None:
                self._groupActions = []
            self._groupActions.append(action)
            # 終点と始点が重なったロングノーツを自動連結する
            if changedNoteIds:
                self.autoConnectLongNotes(changedNoteIds, overlapsBefore)
        finally:
            if not alreadyGrouped:
                self.endEdit()
        return True

    def _commitHistory(
        self, actions: list[Action], before: list[int], after: list[int]
    ):
        # Undo後に新しい操作をした場合はRedo側を破棄する（分岐）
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
        """複数のpushActionを1回のUndo/Redoにまとめる。"""
        if self._editGroupDepth == 0:
            self._groupActions = []
            self._groupSelectionBefore = self._selectionIds()
        self._editGroupDepth += 1

    def endEdit(self):
        """beginEditで開始した操作群を履歴へ確定する。"""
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
            self._commitHistory(
                actions, before, self._selectionIds()
            )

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
        self.selectedNotes = [
            notesById[noteId] for noteId in ids if noteId in notesById
        ]
        if not any(self.skyNoteOf(note) is not None for note in self.selectedNotes):
            self.selectedKnotIndex = None

    def undo(self) -> bool:
        if self._editGroupDepth > 0 or not self.canUndo():
            return False
        self.historyCursor -= 1
        entry = self.history[self.historyCursor]
        # 操作群は逆順に戻す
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
        normalizeLongNotes(chart)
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

    def processActions(self, action: Action, redo: bool = False) -> bool:
        if isinstance(action, ChartStateAction):
            state = action.after if redo else action.before
            self._applyState(state)
            return True
        if isinstance(action, NoteAction):
            # スカイノーツのSkyNoteもノーツと同じタイミングで追加/削除する
            skyNote = action.skyNote

            def addSkyNote():
                if skyNote is not None and all(
                    s.id != skyNote.id for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(skyNote)

            def removeSkyNote():
                if skyNote is not None:
                    self.chart.skyNotes[:] = [
                        s for s in self.chart.skyNotes if s.id != skyNote.id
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
            stepIds = {note.id for note in action.notes}
            if redo:
                if all(ln.id != action.data.id for ln in self.chart.longNotes):
                    self.chart.longNotes.append(action.data)
                for note in action.notes:
                    if all(n.id != note.id for n in self.chart.notes):
                        self.chart.notes.append(note)
                if action.skyNote is not None and all(
                    s.id != action.skyNote.id for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(action.skyNote)
            else:
                self.chart.longNotes[:] = [
                    ln for ln in self.chart.longNotes if ln.id != action.data.id
                ]
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id not in stepIds
                ]
                if action.skyNote is not None:
                    self.chart.skyNotes[:] = [
                        s for s in self.chart.skyNotes
                        if s.id != action.skyNote.id
                    ]
            self.chart.notes.sort(key=lambda n: n.beat)
            return True
        if isinstance(action, LongNoteConnectorAction):
            if redo:
                if all(n.id != action.note.id for n in self.chart.notes):
                    self.chart.notes.append(action.note)
                action.data.steps[:] = list(action.stepsAfter)
            else:
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id != action.note.id
                ]
                action.data.steps[:] = list(action.stepsBefore)
            self.chart.notes.sort(key=lambda n: n.beat)
            return True
        if isinstance(action, LongNoteAction):
            # ロングノーツは本体と全ステップのノーツを同一操作で扱う
            stepIds = {note.id for note in action.notes}
            if redo:
                self.chart.longNotes[:] = [
                    ln for ln in self.chart.longNotes if ln.id != action.data.id
                ]
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id not in stepIds
                ]
                if action.skyNote is not None:
                    self.chart.skyNotes[:] = [
                        s for s in self.chart.skyNotes if s.id != action.skyNote.id
                    ]
            else:
                if all(ln.id != action.data.id for ln in self.chart.longNotes):
                    self.chart.longNotes.append(action.data)
                for note in action.notes:
                    if all(n.id != note.id for n in self.chart.notes):
                        self.chart.notes.append(note)
                if action.skyNote is not None and all(
                    s.id != action.skyNote.id for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(action.skyNote)

            self.chart.notes.sort(key=lambda n: n.beat)
            return True
        if isinstance(action, LongNoteSplitAction):
            # ロングノーツを中継点で2分割する操作を適用/復元する
            longNote = action.data
            newLongNote = action.newLongNote
            newNoteIds = {note.id for note in action.newNotes}
            if redo:
                longNote.steps[:] = list(action.firstHalfSteps)
                if all(ln.id != newLongNote.id for ln in self.chart.longNotes):
                    self.chart.longNotes.append(newLongNote)
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id != action.removedNote.id
                ]
                for note in action.newNotes:
                    if all(n.id != note.id for n in self.chart.notes):
                        self.chart.notes.append(note)
                if action.skyNote is not None:
                    if action.firstHalfFloatings is not None:
                        action.skyNote.floatings[:] = _copyFloatings(
                            action.firstHalfFloatings
                        )
                    if all(
                        s.id != action.skyNote.id for s in self.chart.skyNotes
                    ):
                        self.chart.skyNotes.append(action.skyNote)
                if action.newSkyNote is not None and all(
                    s.id != action.newSkyNote.id for s in self.chart.skyNotes
                ):
                    self.chart.skyNotes.append(action.newSkyNote)
            else:
                longNote.steps[:] = list(action.originalSteps)
                self.chart.longNotes[:] = [
                    ln for ln in self.chart.longNotes if ln.id != newLongNote.id
                ]
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id not in newNoteIds
                ]
                if all(n.id != action.removedNote.id for n in self.chart.notes):
                    self.chart.notes.append(action.removedNote)
                if action.skyNote is not None:
                    if action.originalFloatings is not None:
                        action.skyNote.floatings[:] = _copyFloatings(
                            action.originalFloatings
                        )
                    if all(
                        s.id != action.skyNote.id for s in self.chart.skyNotes
                    ):
                        self.chart.skyNotes.append(action.skyNote)
                if action.newSkyNote is not None:
                    self.chart.skyNotes[:] = [
                        s for s in self.chart.skyNotes
                        if s.id != action.newSkyNote.id
                    ]
            self.chart.notes.sort(key=lambda n: n.beat)
            return True
        if isinstance(action, LongNoteConnectAction):
            # 2つのロングノーツを連結する操作を適用/復元する
            longNote = action.data
            removedLongNote = action.removedLongNote
            removedIds = {note.id for note in action.removedNotes}
            newNoteIds = {note.id for note in action.newNotes}
            if redo:
                longNote.steps[:] = list(action.mergedSteps)
                self.chart.longNotes[:] = [
                    ln for ln in self.chart.longNotes if ln.id != removedLongNote.id
                ]
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id not in removedIds
                ]
                for note in action.newNotes:
                    if all(n.id != note.id for n in self.chart.notes):
                        self.chart.notes.append(note)
                if (
                    action.earlierSkyNote is not None
                    and action.mergedFloatings is not None
                ):
                    action.earlierSkyNote.floatings[:] = _copyFloatings(
                        action.mergedFloatings
                    )
                if action.laterSkyNote is not None:
                    if action.removeLaterSky:
                        self.chart.skyNotes[:] = [
                            s for s in self.chart.skyNotes
                            if s.id != action.laterSkyNote.id
                        ]
                    else:
                        # 後半だけにあったスカイを前半の始点IDへ付け替える
                        action.laterSkyNote.id = longNote.steps[0]
            else:
                longNote.steps[:] = list(action.originalSteps)
                if all(ln.id != removedLongNote.id for ln in self.chart.longNotes):
                    self.chart.longNotes.append(removedLongNote)
                for note in action.removedNotes:
                    if all(n.id != note.id for n in self.chart.notes):
                        self.chart.notes.append(note)
                self.chart.notes[:] = [
                    n for n in self.chart.notes if n.id not in newNoteIds
                ]
                if (
                    action.earlierSkyNote is not None
                    and action.earlierOriginalFloatings is not None
                ):
                    action.earlierSkyNote.floatings[:] = _copyFloatings(
                        action.earlierOriginalFloatings
                    )
                if action.laterSkyNote is not None:
                    if action.laterSkyOriginalId is not None:
                        action.laterSkyNote.id = action.laterSkyOriginalId
                    if action.removeLaterSky and all(
                        s.id != action.laterSkyNote.id for s in self.chart.skyNotes
                    ):
                        self.chart.skyNotes.append(action.laterSkyNote)
            self.chart.notes.sort(key=lambda n: n.beat)
            return True
        if isinstance(action, SkyNoteAction):
            skyNote = action.data
            doAdd = (action.type == "sky_place" and redo) or (
                action.type == "sky_remove" and not redo
            )
            if doAdd:
                if all(s.id != skyNote.id for s in self.chart.skyNotes):
                    self.chart.skyNotes.append(skyNote)
            else:
                self.chart.skyNotes[:] = [
                    s for s in self.chart.skyNotes if s.id != skyNote.id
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
                note.longNoteStep,
            ) = values
        self.chart.notes.sort(key=lambda note: note.beat)

        for longNote in self.chart.longNotes:
            saved = state.longNotes.get(longNote.id)
            if saved is not None:
                (steps,) = saved
                longNote.steps[:] = list(steps)

        for skyNote in self.chart.skyNotes:
            saved = state.skyNotes.get(skyNote.id)
            if saved is not None:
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
