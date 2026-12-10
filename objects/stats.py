"""譜面の統計（ノーツ数・コンボ数）と簡易診断を計算する。"""

import bisect
import math
from dataclasses import dataclass, field

from objects.chart import Chart, Difficulty
from objects.note import (
    FlickType,
    LongNote,
    LongNoteStepType,
    Note,
    NoteFlag,
)

# 同一拍の判定に使う許容誤差。ゲーム内の最小刻みより十分小さく、
# 浮動小数の誤差だけを同一拍として扱う。
_BEAT_EPSILON = 1e-4
# ノーツの端が接しているだけの状態を「重なり」としないための許容誤差。
_RANGE_EPSILON = 1e-6

# 難易度ごとの同時タッチ上限。None は上限なし（レギュレーション無効）。
_MAX_TOUCHES_BY_DIFFICULTY = {
    Difficulty.NORMAL: 2,
    Difficulty.HARD: 2,
    Difficulty.MASTER: 5,
    Difficulty.STELLAR: None,
    Difficulty.LUNAR: None,
}
# NORMAL の同一レーン連打の下限（16分音符 = 0.25拍）。
_RAPID_TAP_MIN_BEAT_GAP = 0.25
# スカイノーツの位置範囲（ゲーム内の有効範囲）。
_SKY_MAX_LANE = 16.0
_SKY_MIN_Y = 0.0
_SKY_MAX_Y = 5.0
# スカイの位置・時間範囲チェックを行う難易度（MASTERまで）。
_SKY_RANGE_CHECK_DIFFICULTIES = {
    Difficulty.NORMAL,
    Difficulty.HARD,
    Difficulty.MASTER,
}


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
class RegulationIssue:
    """譜面レギュレーションの違反（診断用）。"""

    kind: str
    beat: float
    message: str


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
    regulation_issues: list[RegulationIssue] = field(default_factory=list)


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


def _overlapNoteType(note: Note) -> str:
    """重なり警告の「同じタイプ」判定に使うノーツ種別。"""
    if note.flag == NoteFlag.damage:
        return "damage"
    if note.flag == NoteFlag.hidden:
        return "hidden"
    if note.flickType != FlickType.none:
        return "flick"
    if note.flag == NoteFlag.longNote:
        return "long"
    return "tap"


def _skyAssociatedNoteIds(chart: Chart, longNotes) -> set[int]:
    """スカイノーツに紐づくノーツ（ロングノーツは全ステップ）の ID。"""
    skyIds = {sky.id for sky in chart.skyNotes}
    result = set(skyIds)
    for _longNote, steps in longNotes:
        if steps and any(stepId in skyIds for stepId in steps):
            result.update(steps)
    return result


def _detectOverlaps(chart: Chart, longNotes) -> list[OverlapIssue]:
    """同一拍で横方向に重なっている通常ノーツを検出する。

    トレースとロングノーツの台形部分（中間点）、およびスカイノーツに
    紐づくノーツは対象外（スカイは別判定）。次のいずれかなら警告対象。
    - 重なっているノーツのうち1つ以上がタップ不可
    - 同じタイプ（タップ/フリック/ダメージ/ロング端点）同士の重なり
    """
    connectorIds: set[int] = set()
    for _longNote, steps in longNotes:
        connectorIds.update(steps[1:-1])
    skyNoteIds = _skyAssociatedNoteIds(chart, longNotes)

    candidates = [
        note
        for note in chart.notes
        if note.id not in connectorIds
        and note.id not in skyNoteIds
        and note.flag != NoteFlag.trace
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
            sameType = _overlapNoteType(first) == _overlapNoteType(second)
            if tappableFirst and tappableSecond and not sameType:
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


def _isTouchNote(note: Note) -> bool:
    """同時タッチ数に数えるノーツかどうか。"""
    return note.flag not in (NoteFlag.trace, NoteFlag.damage, NoteFlag.hidden)


def _beatGroups(beats: list[float]) -> list[float]:
    """近接する拍を 1 グループにまとめた代表拍のリスト。"""
    groups: list[float] = []
    for beat in sorted(beats):
        if groups and abs(beat - groups[-1]) <= _BEAT_EPSILON:
            continue
        groups.append(beat)
    return groups


def _longNoteBeatRanges(
    longNotes, notesById: dict[int, Note]
) -> list[tuple[float, float]]:
    ranges: list[tuple[float, float]] = []
    for _longNote, steps in longNotes:
        stepNotes = [
            notesById[stepId] for stepId in steps if stepId in notesById
        ]
        if len(stepNotes) < 2:
            continue
        ranges.append(
            (
                min(note.beat for note in stepNotes),
                max(note.beat for note in stepNotes),
            )
        )
    return ranges


def _detectTouchLimit(
    chart: Chart,
    longNotes,
    notesById: dict[int, Note],
    longStepIds: set[int],
    maxTouches: int,
) -> list[RegulationIssue]:
    """同時タッチ数が難易度の上限を超えていないか調べる。

    タップ/フリック/ロングノーツを 1 点として数える。トレース・
    ダメージ・判定なし端点は数えない。ロングノーツは押している間
    ずっと 1 点として扱う。
    """
    issues: list[RegulationIssue] = []
    regularBeats = sorted(
        note.beat
        for note in chart.notes
        if note.id not in longStepIds and _isTouchNote(note)
    )
    ranges = _longNoteBeatRanges(longNotes, notesById)
    starts = sorted(start for start, _end in ranges)
    ends = sorted(end for _start, end in ranges)

    for beat in _beatGroups([note.beat for note in chart.notes]):
        activeHolds = bisect.bisect_right(
            starts, beat + _BEAT_EPSILON
        ) - bisect.bisect_left(ends, beat - _BEAT_EPSILON)
        regularCount = bisect.bisect_right(
            regularBeats, beat + _BEAT_EPSILON
        ) - bisect.bisect_left(regularBeats, beat - _BEAT_EPSILON)
        count = activeHolds + regularCount
        if count > maxTouches:
            issues.append(
                RegulationIssue(
                    kind="touch_limit",
                    beat=beat,
                    message=(
                        f"拍 {beat:.3f}: 同時タッチが{count}点あります"
                        f"（{chart.difficultyType.name}の上限は"
                        f"{maxTouches}点）"
                    ),
                )
            )
    return issues


def _rapidTapIssue(run: list[Note]) -> RegulationIssue:
    start = run[0].beat
    end = run[-1].beat
    minGap = min(
        run[index + 1].beat - run[index].beat
        for index in range(len(run) - 1)
    )
    return RegulationIssue(
        kind="rapid_tap",
        beat=start,
        message=(
            f"拍 {start:.3f}〜{end:.3f}: レーン {run[0].lane:.2f} の"
            f"連打間隔が短すぎます（{len(run)}ノーツ、"
            f"最小 {minGap:.3f}拍 / NORMALの下限 "
            f"{_RAPID_TAP_MIN_BEAT_GAP:.2f}拍）"
        ),
    )


def _detectRapidTaps(
    chart: Chart, longStepIds: set[int]
) -> list[RegulationIssue]:
    """NORMAL の同一レーン連打が短すぎないか調べる。"""
    notes = [
        note
        for note in chart.notes
        if note.id not in longStepIds and note.flag == NoteFlag.none
    ]
    notes.sort(key=lambda note: (note.lane, note.beat, note.id))

    laneGroups: list[list[Note]] = []
    for note in notes:
        if (
            laneGroups
            and abs(note.lane - laneGroups[-1][0].lane) <= _RANGE_EPSILON
        ):
            laneGroups[-1].append(note)
        else:
            laneGroups.append([note])

    issues: list[RegulationIssue] = []
    for group in laneGroups:
        group.sort(key=lambda note: note.beat)
        run = [group[0]]
        for note in group[1:]:
            gap = note.beat - run[-1].beat
            if gap < _RAPID_TAP_MIN_BEAT_GAP - _BEAT_EPSILON:
                run.append(note)
            else:
                if len(run) >= 2:
                    issues.append(_rapidTapIssue(run))
                run = [note]
        if len(run) >= 2:
            issues.append(_rapidTapIssue(run))
    return issues


def _skyFirstBeat(skyNote) -> float:
    return min(
        (floating.beat for floating in skyNote.floatings),
        default=0.0,
    )


def _skyKnotOverlapBeat(first, second) -> float | None:
    """2 つのスカイノーツで同拍・同lane・同Yの knot を探す。"""
    for knotA in first.floatings:
        for knotB in second.floatings:
            if (
                abs(knotA.beat - knotB.beat) <= _BEAT_EPSILON
                and abs(knotA.lane - knotB.lane) <= _RANGE_EPSILON
                and abs(knotA.positionY - knotB.positionY)
                <= _RANGE_EPSILON
            ):
                return (knotA.beat + knotB.beat) / 2.0
    return None


def _detectSkyRegulationIssues(
    chart: Chart,
    notesById: dict[int, Note],
) -> list[RegulationIssue]:
    """スカイノーツの厳格なレギュレーションを調べる。"""
    issues: list[RegulationIssue] = []
    skyIdCounts: dict[int, int] = {}
    for skyNote in chart.skyNotes:
        skyIdCounts[skyNote.id] = skyIdCounts.get(skyNote.id, 0) + 1
    skyIdSet = set(skyIdCounts)

    longNoteByStep: dict[int, LongNote] = {}
    for longNote in chart.longNotes:
        for stepId in longNote.steps:
            longNoteByStep[stepId] = longNote

    checkRange = chart.difficultyType in _SKY_RANGE_CHECK_DIFFICULTIES
    reportedDuplicateIds: set[int] = set()

    for skyNote in chart.skyNotes:
        beat = _skyFirstBeat(skyNote)
        anchor = notesById.get(skyNote.id)
        longNote = longNoteByStep.get(skyNote.id)

        if skyIdCounts[skyNote.id] > 1 and skyNote.id not in reportedDuplicateIds:
            reportedDuplicateIds.add(skyNote.id)
            issues.append(
                RegulationIssue(
                    kind="sky_id",
                    beat=beat,
                    message=(
                        f"拍 {beat:.3f}: スカイノーツIDが重複しています"
                        f"（id={skyNote.id}）"
                    ),
                )
            )

        if anchor is None:
            issues.append(
                RegulationIssue(
                    kind="sky_anchor",
                    beat=beat,
                    message=(
                        f"拍 {beat:.3f}: スカイノーツのアンカーノーツが"
                        f"見つかりません（id={skyNote.id}）"
                    ),
                )
            )
        else:
            if anchor.flag == NoteFlag.hidden:
                issues.append(
                    RegulationIssue(
                        kind="sky_anchor",
                        beat=beat,
                        message=(
                            f"拍 {beat:.3f}: 判定なしのロング端点に"
                            "スカイノーツが付いています"
                        ),
                    )
                )
            if longNote is not None and skyNote.id != longNote.steps[0]:
                issues.append(
                    RegulationIssue(
                        kind="sky_anchor",
                        beat=beat,
                        message=(
                            f"拍 {beat:.3f}: ロングノーツの終点/中間点に"
                            "スカイノーツが付いています"
                        ),
                    )
                )

            if longNote is None:
                if anchor.skyNote != skyNote.id:
                    issues.append(
                        RegulationIssue(
                            kind="sky_link",
                            beat=beat,
                            message=(
                                f"拍 {beat:.3f}: スカイノーツの紐付けが"
                                "一致しません"
                            ),
                        )
                    )
            elif skyNote.id == longNote.steps[0]:
                if longNote.skyNote != skyNote.id:
                    issues.append(
                        RegulationIssue(
                            kind="sky_link",
                            beat=beat,
                            message=(
                                f"拍 {beat:.3f}: ロングノーツと"
                                "スカイノーツの紐付けが一致しません"
                            ),
                        )
                    )
                if anchor.skyNote != skyNote.id:
                    issues.append(
                        RegulationIssue(
                            kind="sky_link",
                            beat=beat,
                            message=(
                                f"拍 {beat:.3f}: アンカーノーツと"
                                "スカイノーツの紐付けが一致しません"
                            ),
                        )
                    )

        beats = [floating.beat for floating in skyNote.floatings]
        if not beats:
            issues.append(
                RegulationIssue(
                    kind="sky_knot",
                    beat=beat,
                    message=f"拍 {beat:.3f}: スカイノーツにknotがありません",
                )
            )
        else:
            if any(
                beats[index] > beats[index + 1] + _BEAT_EPSILON
                for index in range(len(beats) - 1)
            ):
                issues.append(
                    RegulationIssue(
                        kind="sky_knot",
                        beat=beat,
                        message=(
                            f"拍 {beat:.3f}: スカイノーツのknotが"
                            "拍順に並んでいません"
                        ),
                    )
                )
            sortedBeats = sorted(beats)
            duplicateBeat = any(
                abs(sortedBeats[index] - sortedBeats[index + 1])
                <= _BEAT_EPSILON
                for index in range(len(sortedBeats) - 1)
            )
            if duplicateBeat:
                issues.append(
                    RegulationIssue(
                        kind="sky_knot",
                        beat=beat,
                        message=(
                            f"拍 {beat:.3f}: 同じ拍に複数のknotが"
                            "あります"
                        ),
                    )
                )

        if checkRange:
            for index, floating in enumerate(skyNote.floatings):
                if (
                    floating.lane < -_RANGE_EPSILON
                    or floating.lane > _SKY_MAX_LANE + _RANGE_EPSILON
                    or floating.positionY < _SKY_MIN_Y - _RANGE_EPSILON
                    or floating.positionY > _SKY_MAX_Y + _RANGE_EPSILON
                ):
                    issues.append(
                        RegulationIssue(
                            kind="sky_range",
                            beat=floating.beat,
                            message=(
                                f"拍 {floating.beat:.3f}: スカイノーツの"
                                f"位置が範囲外です（knot #{index}: "
                                f"lane={floating.lane:.2f}, "
                                f"Y={floating.positionY:.2f}）"
                            ),
                        )
                    )
                    break

            if anchor is not None:
                if longNote is not None:
                    stepNotes = [
                        notesById[stepId]
                        for stepId in longNote.steps
                        if stepId in notesById
                    ]
                    startBeat = min(note.beat for note in stepNotes)
                    endBeat = max(note.beat for note in stepNotes)
                else:
                    startBeat = anchor.beat
                    endBeat = anchor.beat
                for index, floating in enumerate(skyNote.floatings):
                    if (
                        floating.beat < startBeat - _BEAT_EPSILON
                        or floating.beat > endBeat + _BEAT_EPSILON
                    ):
                        issues.append(
                            RegulationIssue(
                                kind="sky_range",
                                beat=floating.beat,
                                message=(
                                    f"拍 {floating.beat:.3f}: "
                                    "スカイノーツがアンカーノーツの"
                                    f"時間範囲外です（knot #{index}）"
                                ),
                            )
                        )
                        break

    for index, first in enumerate(chart.skyNotes):
        firstLong = longNoteByStep.get(first.id)
        for second in chart.skyNotes[index + 1 :]:
            if first.id == second.id:
                continue
            secondLong = longNoteByStep.get(second.id)
            # 両方がロングノーツなら、スカイ同士の重なりを許容する
            if firstLong is not None and secondLong is not None:
                continue
            overlapBeat = _skyKnotOverlapBeat(first, second)
            if overlapBeat is not None:
                issues.append(
                    RegulationIssue(
                        kind="sky_overlap",
                        beat=overlapBeat,
                        message=(
                            f"拍 {overlapBeat:.3f}: "
                            "スカイノーツが重なっています"
                        ),
                    )
                )

    for note in chart.notes:
        longNote = longNoteByStep.get(note.id)
        if (
            longNote is not None
            and longNote.steps
            and note.id != longNote.steps[0]
            and note.skyNote
        ):
            issues.append(
                RegulationIssue(
                    kind="sky_link",
                    beat=note.beat,
                    message=(
                        f"拍 {note.beat:.3f}: ロングノーツの終点/中間点に"
                        "スカイノーツの紐付けがあります"
                    ),
                )
            )
        if note.skyNote and note.skyNote not in skyIdSet:
            issues.append(
                RegulationIssue(
                    kind="sky_link",
                    beat=note.beat,
                    message=(
                        f"拍 {note.beat:.3f}: スカイノーツの紐付け先が"
                        "見つかりません"
                    ),
                )
            )
    for longNote in chart.longNotes:
        if longNote.skyNote and longNote.skyNote not in skyIdSet:
            anchor = next(
                (
                    notesById[stepId]
                    for stepId in longNote.steps
                    if stepId in notesById
                ),
                None,
            )
            beat = anchor.beat if anchor is not None else 0.0
            issues.append(
                RegulationIssue(
                    kind="sky_link",
                    beat=beat,
                    message=(
                        f"拍 {beat:.3f}: ロングノーツのスカイノーツ"
                        "紐付け先が見つかりません"
                    ),
                )
            )
        elif (
            longNote.skyNote
            and longNote.steps
            and longNote.skyNote != longNote.steps[0]
        ):
            anchor = notesById.get(longNote.steps[0])
            beat = anchor.beat if anchor is not None else 0.0
            issues.append(
                RegulationIssue(
                    kind="sky_link",
                    beat=beat,
                    message=(
                        f"拍 {beat:.3f}: ロングノーツのスカイノーツ"
                        "紐付けが始点と一致しません"
                    ),
                )
            )

    return issues


def _detectRegulationIssues(
    chart: Chart, longNotes
) -> list[RegulationIssue]:
    if chart.difficultyType == Difficulty.LUNAR:
        return []

    notesById = {note.id: note for note in chart.notes}
    longStepIds: set[int] = set()
    for _longNote, steps in longNotes:
        longStepIds.update(steps)

    issues: list[RegulationIssue] = []
    maxTouches = _MAX_TOUCHES_BY_DIFFICULTY.get(chart.difficultyType)
    if maxTouches is not None:
        issues.extend(
            _detectTouchLimit(
                chart, longNotes, notesById, longStepIds, maxTouches
            )
        )
    if chart.difficultyType == Difficulty.NORMAL:
        issues.extend(_detectRapidTaps(chart, longStepIds))
    issues.extend(_detectSkyRegulationIssues(chart, notesById))
    issues.sort(key=lambda issue: issue.beat)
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
    stats.regulation_issues = _detectRegulationIssues(chart, longNotes)
    return stats
