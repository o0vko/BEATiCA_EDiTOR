"""譜面の統計（ノーツ数・コンボ数）と簡易診断を計算する。"""

import math
from dataclasses import dataclass, field

from objects.chart import Chart
from objects.note import FlickType, LongNoteStepType, Note, NoteFlag

# 同一拍の判定に使う許容誤差。ゲーム内の最小刻みより十分小さく、
# 浮動小数の誤差だけを同一拍として扱う。
_BEAT_EPSILON = 1e-4
# ノーツの端が接しているだけの状態を「重なり」としないための許容誤差。
_RANGE_EPSILON = 1e-6


@dataclass
class OverlapIssue:
    """同じ拍で重なっているノーツ（診断用）。"""

    beat: float
    noteA: int
    laneA: float
    widthA: float
    tappableA: bool
    noteB: int
    laneB: float
    widthB: float
    tappableB: bool


@dataclass
class ChartStats:
    taps: int = 0
    traces: int = 0
    flicks: int = 0
    flick_traces: int = 0
    damages: int = 0
    holds: int = 0
    connectors: int = 0
    skies: int = 0
    total: int = 0
    combo: int = 0
    overlaps: list[OverlapIssue] = field(default_factory=list)


def _bpm_at(chart: Chart, layer_id: int, beat: float) -> float:
    """そのレイヤーの指定beatで有効なBPMを返す。"""
    layer = next((item for item in chart.layers if item.id == layer_id), None)
    if layer is None or not layer.changes:
        return 120.0

    bpm = 120.0
    for change in sorted(layer.changes, key=lambda item: item.beat):
        if change.beat <= beat + 1e-9:
            bpm = change.bpm
        else:
            break
    return bpm


def _validLongNotes(chart: Chart):
    """2ステップ以上あるロングノーツと、その重複除去済みステップを返す。"""
    notesById = {note.id: note for note in chart.notes}
    result = []
    for longNote in chart.longNotes:
        seen: set[int] = set()
        steps = []
        for stepId in longNote.steps:
            if stepId in seen or stepId not in notesById:
                continue
            seen.add(stepId)
            steps.append(stepId)
        if len(steps) >= 2:
            result.append((longNote, steps))
    return result


def _longNoteCombo(
    chart: Chart,
    notesById: dict[int, Note],
    steps: list[int],
) -> int:
    """ロングノーツ1本分のコンボ数。

    始点/終点が「なし」(hidden)でなければ+1、中間点も「不可視」
    (hidden)でなければ+1。さらに長さ8分音符（BPM>=240なら4分音符）
    1個分ごとに+1（1個未満でも+1）。
    """
    stepNotes = sorted((notesById[stepId] for stepId in steps), key=lambda n: n.beat)
    start = stepNotes[0]
    end = stepNotes[-1]

    combo = 0
    if start.flag != NoteFlag.hidden:
        combo += 1
    for middle in stepNotes[1:-1]:
        if middle.longNoteStep != LongNoteStepType.hidden:
            combo += 1
    if end.flag != NoteFlag.hidden:
        combo += 1

    lengthBeats = max(0.0, end.beat - start.beat)

    # BPM >= 240 の曲は4分音符、それ以外は8分音符を1単位にする（半減処理）
    bpm = _bpm_at(chart, start.layer, start.beat)
    unitBeats = 1.0 if bpm >= 240.0 else 0.5

    # 1単位未満でも+1。端数は切り捨て（8分音符1個分ごとに+1）。
    units = max(1, math.floor(lengthBeats / unitBeats + 1e-9))
    combo += units
    return combo


def _noteRange(note: Note) -> tuple[float, float]:
    """ノーツの描画・判定に使う横方向の範囲（lane, lane+width）を返す。"""
    width = max(1.0, note.width)
    return note.lane, note.lane + width


def _rangesOverlap(first: Note, second: Note) -> bool:
    firstLeft, firstRight = _noteRange(first)
    secondLeft, secondRight = _noteRange(second)
    return (
        firstLeft < secondRight - _RANGE_EPSILON
        and secondLeft < firstRight - _RANGE_EPSILON
    )


def _isTappable(note: Note) -> bool:
    """タップ判定を持つノーツかどうか。

    ロング始点/終点タイプ「なし」(hidden) とダメージノーツは
    タップ判定を持たない。トレースは重なり診断の対象外。
    """
    return note.flag not in (NoteFlag.hidden, NoteFlag.damage)


def _detectOverlaps(chart: Chart, longNotes) -> list[OverlapIssue]:
    """同一拍で横方向に重なっているノーツを検出する。

    トレースとロングノーツの台形部分（中間点）は、重なっていても
    通常ノーツの判定を妨げないため対象外。重なっているノーツのうち
    1つ以上がタップ不可（判定なしのロング端点・ダメージ）の場合だけ
    警告対象にする。
    """
    connectorIds: set[int] = set()
    for _longNote, steps in longNotes:
        connectorIds.update(steps[1:-1])

    candidates = [
        note
        for note in chart.notes
        if note.id not in connectorIds and note.flag != NoteFlag.trace
    ]
    candidates.sort(key=lambda note: (note.beat, note.lane, note.id))

    issues: list[OverlapIssue] = []
    for index, first in enumerate(candidates):
        for second in candidates[index + 1 :]:
            if second.beat > first.beat + _BEAT_EPSILON:
                break
            if abs(second.beat - first.beat) > _BEAT_EPSILON:
                continue
            if first.id == second.id or not _rangesOverlap(first, second):
                continue

            tappableFirst = _isTappable(first)
            tappableSecond = _isTappable(second)
            if tappableFirst and tappableSecond:
                continue

            issues.append(
                OverlapIssue(
                    beat=first.beat,
                    noteA=first.id,
                    laneA=first.lane,
                    widthA=max(1.0, first.width),
                    tappableA=tappableFirst,
                    noteB=second.id,
                    laneB=second.lane,
                    widthB=max(1.0, second.width),
                    tappableB=tappableSecond,
                )
            )

    issues.sort(
        key=lambda issue: (
            issue.beat,
            min(issue.laneA, issue.laneB),
            max(issue.laneA + issue.widthA, issue.laneB + issue.widthB),
        )
    )
    return issues


def calculateStatistics(chart: Chart) -> ChartStats:
    stats = ChartStats()
    notesById = {note.id: note for note in chart.notes}

    longNotes = _validLongNotes(chart)
    longStepIds: set[int] = set()
    for _longNote, steps in longNotes:
        longStepIds.update(steps)
        # 不可視の中間点は統計・コンボの対象外
        stats.connectors += sum(
            1
            for stepId in steps[1:-1]
            if notesById[stepId].longNoteStep != LongNoteStepType.hidden
        )

    stats.holds = len(longNotes)
    stats.skies = len(chart.skyNotes)
    stats.total = len(chart.notes)

    for note in chart.notes:
        if note.id in longStepIds:
            continue

        if note.flag == NoteFlag.damage:
            stats.damages += 1
        elif note.flag == NoteFlag.trace:
            if note.flickType != FlickType.none:
                stats.flick_traces += 1
            else:
                stats.traces += 1
        elif note.flickType != FlickType.none:
            stats.flicks += 1
        else:
            stats.taps += 1

    # 通常ノーツは1個+1。ダメージノーツも触れなければコンボに入るため+1。
    # ロングノーツは始点/中間点/終点と長さ分を加算する。
    stats.combo = sum(
        1 for note in chart.notes if note.id not in longStepIds
    )
    for _longNote, steps in longNotes:
        stats.combo += _longNoteCombo(chart, notesById, steps)

    stats.overlaps = _detectOverlaps(chart, longNotes)
    return stats
