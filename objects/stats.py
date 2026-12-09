"""譜面の統計（ノーツ数・コンボ数）を計算する。"""

import math
from dataclasses import dataclass

from objects.chart import Chart
from objects.note import FlickType, LongNoteStepType, Note, NoteFlag


@dataclass
class ChartStats:
    taps: int = 0
    traces: int = 0
    flicks: int = 0
    flick_traces: int = 0
    holds: int = 0
    connectors: int = 0
    skies: int = 0
    total: int = 0
    combo: int = 0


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

        if note.flag == NoteFlag.trace:
            if note.flickType != FlickType.none:
                stats.flick_traces += 1
            else:
                stats.traces += 1
        elif note.flickType != FlickType.none:
            stats.flicks += 1
        else:
            stats.taps += 1

    # 通常ノーツは1個+1。ロングノーツは始点/中間点/終点と長さ分を加算する。
    stats.combo = sum(
        1 for note in chart.notes if note.id not in longStepIds
    )
    for _longNote, steps in longNotes:
        stats.combo += _longNoteCombo(chart, notesById, steps)

    return stats
