import enum
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from objects.note import (
    Change,
    Connection,
    ConnectorType,
    EndpointType,
    FlickType,
    Layer,
    LongNote,
    Note,
    NoteFlag,
    SkyAnchorKind,
    SkyNote,
    SkyNoteFloating,
)
from objects.types import FixedInteger

# エディタのプロジェクト形式バージョン（.beaproj の "version"）。
# 本番バイナリ（.bea）の形式バージョンとは別。
PROJECT_VERSION = 3
BEA_FORMAT_VERSION = 2

# 譜面IDに使える文字。空文字は不可。
# `.` はファイル名・パスで扱いが面倒なので禁止する。
CHART_ID_PATTERN = r"[A-Za-z0-9_-]+"
CHART_ID_MAX_LENGTH = 64
_CHART_ID_RE = re.compile(CHART_ID_PATTERN)

_BEAT_ORDER_EPSILON = 1e-9


def isValidChartId(value: str) -> bool:
    """譜面IDが [A-Za-z0-9_-]{1,64} を満たすか。"""
    return (
        1 <= len(value) <= CHART_ID_MAX_LENGTH
        and _CHART_ID_RE.fullmatch(value) is not None
    )


class Difficulty(enum.Enum):
    NORMAL = 0  # 2本指易
    HARD = 1  # 2本指難
    MASTER = 2  # 多指
    STELLAR = 3  # 多指・高難易度
    LUNAR = 4  # 譜面レギュレーション完全無視


@dataclass(kw_only=True)
class Chart:
    # プロジェクト形式（.beaproj）のバージョン。
    version: int = PROJECT_VERSION
    # 本番バイナリ（.bea）の形式バージョン。プロジェクト内に保存する。
    formatVersion: int = BEA_FORMAT_VERSION
    id: str
    difficultyType: Difficulty
    difficulty: FixedInteger
    offset: float
    # 通常ノーツのみ（ロングノーツの接続点は LongNote が所有する）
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
    """
    if not chart.layers:
        chart.layers.append(Layer(id=0, name="Default", changes=[]))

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


# knot の拍は前後の knot より厳密に大きくする。規制チェックの同一拍判定
# (1e-4) より少し大きい値にして、同拍扱いにならないようにする。
SKY_KNOT_BEAT_EPSILON = 1.5e-4


def enforceSkyKnotBeats(
    floatings: list[SkyNoteFloating],
    minBeat: float | None = None,
    maxBeat: float | None = None,
) -> bool:
    """knot を拍順に並べ、前後の knot より厳密に大きくする。

    ロングノーツのステップ補正と同じく、順序が壊れている場合は並べ直し、
    同じ拍・逆順の knot は前後の間隔を空けて補正する。
    minBeat / maxBeat を指定すると、その範囲内にクランプする。
    変更があれば True を返す。
    """
    if not floatings:
        return False

    beforeIds = [id(floating) for floating in floatings]
    changed = False

    for floating in floatings:
        beat = floating.beat
        if minBeat is not None:
            beat = max(minBeat, beat)
        if maxBeat is not None:
            beat = min(maxBeat, beat)
        if abs(beat - floating.beat) > 1e-9:
            floating.beat = beat
            changed = True

    floatings.sort(key=lambda floating: floating.beat)
    count = len(floatings)
    if count >= 2:
        # 前から順に「前の knot + epsilon」より大きくする
        for index in range(1, count):
            required = (
                floatings[index - 1].beat + SKY_KNOT_BEAT_EPSILON
            )
            if floatings[index].beat < required:
                floatings[index].beat = required
                changed = True

        # 上限を超えた場合は後ろから詰める
        if maxBeat is not None and floatings[-1].beat > maxBeat:
            floatings[-1].beat = maxBeat
            changed = True
            for index in range(count - 2, -1, -1):
                required = (
                    floatings[index + 1].beat - SKY_KNOT_BEAT_EPSILON
                )
                if floatings[index].beat > required:
                    floatings[index].beat = required
                    changed = True

            # 詰めた結果、下限を割ったら範囲内へ均等配置する
            if minBeat is not None and floatings[0].beat < minBeat:
                span = max(0.0, maxBeat - minBeat)
                if span >= SKY_KNOT_BEAT_EPSILON * (count - 1):
                    for index, floating in enumerate(floatings):
                        floating.beat = (
                            minBeat + span * index / (count - 1)
                        )
                else:
                    # 物理的に収まらない場合は順序を優先する
                    for index, floating in enumerate(floatings):
                        floating.beat = (
                            minBeat + index * SKY_KNOT_BEAT_EPSILON
                        )
                changed = True

        floatings.sort(key=lambda floating: floating.beat)

    if [id(floating) for floating in floatings] != beforeIds:
        changed = True
    return changed


def normalizeSkyNotes(chart: Chart) -> None:
    """スカイノーツのknotを拍順に並べ、前後のknotと重ならないよう補正する。"""
    for skyNote in chart.skyNotes:
        enforceSkyKnotBeats(skyNote.floatings)


def ensureConnectionIds(chart: Chart) -> None:
    """接続点に一意な実行時ID（負数）を割り当てる。既存の有効IDは維持する。"""
    used: set[int] = set()
    nextId = -1
    for longNote in chart.longNotes:
        for connection in longNote.connections:
            if connection.id < 0 and connection.id not in used:
                used.add(connection.id)
                nextId = min(nextId, connection.id - 1)

    # 0 や重複・正数IDは割り当て直す
    seen: set[int] = set()
    for longNote in chart.longNotes:
        for connection in longNote.connections:
            if connection.id < 0 and connection.id not in seen:
                seen.add(connection.id)
                continue
            connection.id = nextId
            nextId -= 1


def _swapConnectionGeometry(first: Connection, second: Connection) -> None:
    first.beat, second.beat = second.beat, first.beat
    first.lane, second.lane = second.lane, first.lane
    first.width, second.width = second.width, first.width


def enforceLongNoteConnectionOrder(longNote: LongNote) -> bool:
    """接続点の拍順・0長制約を満たすよう、接続点の役割を保ったまま補正する。

    編集操作後に呼ばれる。変更があれば True。
    """
    connections = longNote.connections
    if len(connections) < 2:
        return False

    changed = False
    start = connections[0]
    end = connections[-1]
    if start.beat > end.beat:
        _swapConnectionGeometry(start, end)
        changed = True

    if len(connections) == 2:
        if (
            abs(start.beat - end.beat) <= _BEAT_ORDER_EPSILON
            and (
                abs(start.lane - end.lane) > _BEAT_ORDER_EPSILON
                or abs(start.width - end.width) > _BEAT_ORDER_EPSILON
            )
        ):
            end.lane = start.lane
            end.width = start.width
            changed = True
        return changed

    connectors = list(connections[1:-1])
    connectors.sort(key=lambda connection: connection.beat)
    ordered = [start, *connectors, end]
    for index in range(1, len(ordered)):
        previous = ordered[index - 1]
        current = ordered[index]
        if current.beat <= previous.beat + _BEAT_ORDER_EPSILON:
            current.beat = previous.beat + SKY_KNOT_BEAT_EPSILON
            changed = True
    connections[:] = ordered
    return changed


def findItemById(chart: Chart, itemId: int):
    """通常ノーツまたはロング接続点を実行時IDで検索する。"""
    if itemId >= 0:
        return next((note for note in chart.notes if note.id == itemId), None)
    for longNote in chart.longNotes:
        for connection in longNote.connections:
            if connection.id == itemId:
                return connection
    return None


def longNoteOfConnection(chart: Chart, connection: Connection) -> LongNote | None:
    """接続点が属するロングノーツを返す。"""
    for longNote in chart.longNotes:
        if any(item is connection for item in longNote.connections):
            return longNote
    return None


def findSkyNote(
    chart: Chart, anchorKind: SkyAnchorKind, anchorId: int
) -> SkyNote | None:
    return next(
        (
            skyNote
            for skyNote in chart.skyNotes
            if skyNote.anchorKind == anchorKind
            and skyNote.anchorId == anchorId
        ),
        None,
    )


def chartErrors(chart: Chart) -> list[str]:
    """譜面データの構造的な矛盾を列挙する。"""
    errors: list[str] = []

    noteIds: set[int] = set()
    for note in chart.notes:
        if note.id in noteIds:
            errors.append(f"通常ノーツIDが重複しています: {note.id}")
        noteIds.add(note.id)
        if note.id < 0:
            errors.append(f"通常ノーツIDが負数です: {note.id}")
        for value, name in (
            (note.beat, f"ノーツ{note.id}.beat"),
            (note.lane, f"ノーツ{note.id}.lane"),
            (note.width, f"ノーツ{note.id}.width"),
        ):
            if not math.isfinite(value):
                errors.append(f"{name} が有限値ではありません")
        if not isinstance(note.flag, NoteFlag):
            errors.append(f"ノーツ{note.id} の flag が不正です")

    longNoteIds: set[int] = set()
    for longNote in chart.longNotes:
        if longNote.id in longNoteIds:
            errors.append(f"ロングノーツIDが重複しています: {longNote.id}")
        longNoteIds.add(longNote.id)
        if longNote.id < 0:
            errors.append(f"ロングノーツIDが負数です: {longNote.id}")
        connections = longNote.connections
        if len(connections) < 2:
            errors.append(
                f"ロングノーツ{longNote.id} は2接点以上必要です"
            )
            continue
        if not connections[0].isStart:
            errors.append(
                f"ロングノーツ{longNote.id} の先頭が始点ではありません"
            )
        if not connections[-1].isEnd:
            errors.append(
                f"ロングノーツ{longNote.id} の末尾が終点ではありません"
            )
        for index, connection in enumerate(connections):
            if 0 < index < len(connections) - 1:
                if not connection.isConnector:
                    errors.append(
                        f"ロングノーツ{longNote.id} の途中に端点があります"
                    )
            else:
                if not connection.isEndpoint:
                    errors.append(
                        f"ロングノーツ{longNote.id} の端点位置がコネクターです"
                    )
            for value, name in (
                (connection.beat, "beat"),
                (connection.lane, "lane"),
                (connection.width, "width"),
            ):
                if not math.isfinite(value):
                    errors.append(
                        f"ロングノーツ{longNote.id} の接続点 {name} が有限値ではありません"
                    )
            if connection.isConnector:
                if connection.flickType != FlickType.none:
                    errors.append(
                        f"ロングノーツ{longNote.id} のコネクターにフリックがあります"
                    )
                if connection.endpointType != EndpointType.normal:
                    errors.append(
                        f"ロングノーツ{longNote.id} のコネクターに端点タイプがあります"
                    )
            else:
                if connection.connectorType != ConnectorType.normal:
                    errors.append(
                        f"ロングノーツ{longNote.id} の端点にコネクター種別があります"
                    )

        start = connections[0]
        end = connections[-1]
        if len(connections) == 2:
            if start.beat > end.beat + _BEAT_ORDER_EPSILON:
                errors.append(
                    f"ロングノーツ{longNote.id} の始点が終点より後ろです"
                )
            elif abs(start.beat - end.beat) <= _BEAT_ORDER_EPSILON:
                if (
                    abs(start.lane - end.lane) > _BEAT_ORDER_EPSILON
                    or abs(start.width - end.width) > _BEAT_ORDER_EPSILON
                ):
                    errors.append(
                        f"0長ロングノーツ{longNote.id} の始点と終点の位置が一致しません"
                    )
            else:
                if end.beat - start.beat <= _BEAT_ORDER_EPSILON:
                    errors.append(
                        f"ロングノーツ{longNote.id} の拍順が不正です"
                    )
        else:
            previousBeat = start.beat
            for index, connection in enumerate(connections[1:], start=1):
                if connection.beat <= previousBeat + _BEAT_ORDER_EPSILON:
                    errors.append(
                        f"ロングノーツ{longNote.id} の接続点{index}の拍が"
                        "前の接続点より後ろになっていません"
                    )
                    break
                previousBeat = connection.beat
            if start.beat > end.beat + _BEAT_ORDER_EPSILON:
                errors.append(
                    f"ロングノーツ{longNote.id} の始点が終点より後ろです"
                )
            if len(connections) > 2 and (
                abs(start.beat - end.beat) <= _BEAT_ORDER_EPSILON
            ):
                errors.append(
                    f"0長ロングノーツ{longNote.id} にコネクターがあります"
                )

    seenSkyAnchors: set[tuple[SkyAnchorKind, int]] = set()
    for skyNote in chart.skyNotes:
        key = skyNote.anchorKey
        if key in seenSkyAnchors:
            errors.append(
                f"スカイノーツのアンカーが重複しています: "
                f"{skyNote.anchorKind.name}({skyNote.anchorId})"
            )
        seenSkyAnchors.add(key)
        if skyNote.anchorKind == SkyAnchorKind.note:
            if skyNote.anchorId not in noteIds:
                errors.append(
                    f"スカイノーツのアンカーノーツが見つかりません: id={skyNote.anchorId}"
                )
        elif skyNote.anchorKind == SkyAnchorKind.long:
            if skyNote.anchorId not in longNoteIds:
                errors.append(
                    f"スカイノーツのアンカーロングノーツが見つかりません: id={skyNote.anchorId}"
                )
        else:
            errors.append("スカイノーツのアンカー種別が不正です")
        for floating in skyNote.floatings:
            for value, name in (
                (floating.beat, "beat"),
                (floating.lane, "lane"),
                (floating.positionY, "positionY"),
            ):
                if not math.isfinite(value):
                    errors.append(f"スカイノーツのknot {name} が有限値ではありません")

    return errors


def validateChart(chart: Chart) -> None:
    """構造的な矛盾があれば ValueError を投げる。"""
    errors = chartErrors(chart)
    if errors:
        raise ValueError("譜面データに矛盾があります:\n" + "\n".join(errors))
