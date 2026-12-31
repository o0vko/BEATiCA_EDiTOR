"""譜面の全体像を1枚のPNG画像にする（譜面画像の書き出し用）。

レイアウト:
- 1小節 = 1セル。セル内は 横=lane、縦=小節内の時間（下が小節頭、上が小節末）。
- セルを下から上へ N 小節分積み、次の列へ進む。
- 列は左から右へ並ぶ。つまり「下から上、右へ」の譜面帳スタイル。
- N は画像が横長になりすぎないよう譜面の小節数から自動調整する。
"""

from __future__ import annotations

import bisect
import itertools
import math
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)

from etc.constants import LANE_COUNT, NOTE_HEIGHT, assetPath
from objects.chart import Chart
from objects.note import (
    Change,
    Connection,
    ConnectorType,
    CurveType,
    EndpointType,
    FlickType,
    Layer,
    Note,
    NoteFlag,
    SkyAnchorKind,
)
from objects.types import FixedInteger

# --- 画像レイアウト定数 ---
MARGIN = 24
HEADER_HEIGHT = 112
TOP_GAP = 12
BOTTOM_MARGIN = 24
CELL_WIDTH = 224
CELL_HEIGHT = 190
CELL_GAP_X = 18
CELL_GAP_Y = 14
CELL_PADDING = 12
TARGET_ASPECT = 1.35
MAX_MEASURES_PER_COLUMN = 24
MIN_IMAGE_MEASURES = 8

# --- 色 ---
BG_COLOR = QColor("#000000")
CELL_COLOR = QColor("#000000")
CELL_BORDER = QColor("#3a3a3a")
BEAT_LINE = QColor("#888888")
MEASURE_EDGE = QColor("#dddddd")
TEXT = QColor("#e5e7eb")
MUTED = QColor("#9ca3af")
ACCENT = QColor("#22d3ee")
TAP = QColor("#e8f2ff")
TRACE = QColor("#67e8f9")
FLICK = QColor("#fbbf24")
DAMAGE = QColor("#f87171")
LONG_BODY = QColor(59, 130, 246, 210)
LONG_CAP = QColor("#93c5fd")
HIDDEN = QColor("#64748b")
SKY = QColor(167, 139, 250, 150)


@dataclass(frozen=True)
class _Textures:
    """エディタ本体と同じノーツテクスチャ。"""

    tap: QPixmap
    damage: QPixmap
    trace: QPixmap
    long: QPixmap
    connector: QPixmap
    flick: QPixmap
    flickTrace: QPixmap
    flickArrow: QPixmap
    sky: QPixmap
    skyTrace: QPixmap
    skyFlick: QPixmap
    skyFlickTrace: QPixmap


@lru_cache(maxsize=1)
def _textures() -> _Textures:
    def load(name: str) -> QPixmap:
        return QPixmap(assetPath("images", name))

    return _Textures(
        tap=load("tap_note.png"),
        damage=load("damage_note.png"),
        trace=load("trace_note.png"),
        long=load("long_note.png"),
        connector=load("long_note_connector.png"),
        flick=load("flick_note.png"),
        flickTrace=load("flick_trace_note.png"),
        flickArrow=load("flick_note_arrow.png"),
        sky=load("sky_note.png"),
        skyTrace=load("sky_trace_note.png"),
        skyFlick=load("sky_flick_note.png"),
        skyFlickTrace=load("sky_flick_trace_note.png"),
    )


@dataclass
class _Measure:
    index: int
    start: float
    length: float
    bpm: float
    major: int
    minor: int
    segmentStart: bool = False


@dataclass
class _Layout:
    measures: list[_Measure]
    starts: list[float]
    measuresPerColumn: int
    laneCount: int
    laneWidth: float
    laneOrigin: float
    imageWidth: int
    imageHeight: int
    activeLayerId: int | None = None

    def cellRect(self, measureIndex: int) -> QRectF:
        column = measureIndex // self.measuresPerColumn
        row = measureIndex % self.measuresPerColumn
        x = MARGIN + column * (CELL_WIDTH + CELL_GAP_X)
        y = (
            HEADER_HEIGHT
            + TOP_GAP
            + (self.measuresPerColumn - 1 - row) * (CELL_HEIGHT + CELL_GAP_Y)
        )
        return QRectF(x, y, CELL_WIDTH, CELL_HEIGHT)

    def point(self, measureIndex: int, beat: float, lane: float) -> QPointF:
        measure = self.measures[measureIndex]
        rect = self.cellRect(measureIndex)
        if measure.length <= 1e-9:
            t = 0.0
        else:
            t = max(0.0, min(1.0, (beat - measure.start) / measure.length))
        inner = rect.adjusted(
            CELL_PADDING, CELL_PADDING, -CELL_PADDING, -CELL_PADDING
        )
        x = inner.left() + (lane - self.laneOrigin) * self.laneWidth
        y = inner.bottom() - t * inner.height()
        return QPointF(x, y)


def _timingLayer(chart: Chart) -> Layer | None:
    """譜面画像の小節グリッドに使うレイヤーを選ぶ。

    ノーツが最も多いレイヤーを基準にする（同数なら先頭）。
    """
    if not chart.layers:
        return None
    counts: dict[int, int] = {}
    for note in chart.notes:
        counts[note.layer] = counts.get(note.layer, 0) + 1
    for longNote in chart.longNotes:
        counts[longNote.layer] = counts.get(longNote.layer, 0) + len(
            longNote.connections
        )
    if not counts:
        return chart.layers[0]
    return max(chart.layers, key=lambda layer: counts.get(layer.id, 0))


def _layerChanges(layer: Layer | None) -> list[Change]:
    if layer is None or not layer.changes:
        return [
            Change(
                beat=0.0,
                bpm=120.0,
                timeSignature=FixedInteger(major=4, minor=4),
                speedRate=1.0,
            )
        ]
    changes = sorted(layer.changes, key=lambda change: change.beat)
    if changes[0].beat > 1e-9:
        first = changes[0]
        changes.insert(
            0,
            Change(
                beat=0.0,
                bpm=first.bpm,
                timeSignature=FixedInteger(
                    major=first.timeSignature.major,
                    minor=first.timeSignature.minor,
                ),
                speedRate=first.speedRate,
            ),
        )
    return changes


def _measureStep(major: int, minor: int) -> float:
    return max(1e-6, major * (4.0 / max(1, minor)))


def _chartEndBeat(chart: Chart) -> float:
    beats = [note.beat for note in chart.notes]
    for longNote in chart.longNotes:
        beats.extend(connection.beat for connection in longNote.connections)
    beats.extend(
        floating.beat
        for skyNote in chart.skyNotes
        for floating in skyNote.floatings
    )
    return max(beats, default=0.0)


def _buildMeasures(chart: Chart) -> list[_Measure]:
    changes = _layerChanges(_timingLayer(chart))
    contentEnd = max(0.0, _chartEndBeat(chart))
    firstStep = _measureStep(
        changes[0].timeSignature.major, changes[0].timeSignature.minor
    )
    renderEnd = contentEnd + firstStep

    measures: list[_Measure] = []
    for i, change in enumerate(changes):
        segmentStart = change.beat
        if segmentStart >= renderEnd - 1e-9:
            break
        nextStart = changes[i + 1].beat if i + 1 < len(changes) else None
        ts = change.timeSignature
        step = _measureStep(ts.major, ts.minor)
        segmentEnd = renderEnd if nextStart is None else min(nextStart, renderEnd)
        if segmentEnd <= segmentStart + 1e-9:
            continue

        count = max(
            1, math.ceil((segmentEnd - segmentStart) / step - 1e-9)
        )
        for k in range(count):
            start = segmentStart + k * step
            if start >= segmentEnd - 1e-9 and k > 0:
                break
            length = min(step, segmentEnd - start)
            if length <= 1e-9:
                continue
            measures.append(
                _Measure(
                    index=len(measures),
                    start=start,
                    length=length,
                    bpm=change.bpm,
                    major=ts.major,
                    minor=ts.minor,
                    segmentStart=(k == 0),
                )
            )

    if not measures:
        measures.append(
            _Measure(
                index=0,
                start=0.0,
                length=4.0,
                bpm=120.0,
                major=4,
                minor=4,
                segmentStart=True,
            )
        )

    # 短い譜面でも見栄えがするように最低小節数を補う
    while len(measures) < MIN_IMAGE_MEASURES:
        last = measures[-1]
        step = _measureStep(last.major, last.minor)
        measures.append(
            _Measure(
                index=len(measures),
                start=last.start + last.length,
                length=step,
                bpm=last.bpm,
                major=last.major,
                minor=last.minor,
            )
        )
    return measures


def _measuresPerColumn(count: int) -> int:
    if count <= 1:
        return 1
    # 画像が横長になりすぎないよう、小節数から列の高さを決める
    estimate = math.sqrt(count * CELL_WIDTH / (TARGET_ASPECT * CELL_HEIGHT))
    return max(1, min(MAX_MEASURES_PER_COLUMN, round(estimate)))


def _layout(chart: Chart, activeLayerId: int | None = None) -> _Layout:
    measures = _buildMeasures(chart)
    perColumn = _measuresPerColumn(len(measures))
    columns = math.ceil(len(measures) / perColumn)
    laneCount = LANE_COUNT + 2 * max(0, int(chart.laneExtension))
    innerWidth = CELL_WIDTH - 2 * CELL_PADDING
    width = (
        2 * MARGIN
        + columns * CELL_WIDTH
        + max(0, columns - 1) * CELL_GAP_X
    )
    height = (
        HEADER_HEIGHT
        + TOP_GAP
        + perColumn * CELL_HEIGHT
        + max(0, perColumn - 1) * CELL_GAP_Y
        + BOTTOM_MARGIN
    )
    return _Layout(
        measures=measures,
        starts=[measure.start for measure in measures],
        measuresPerColumn=perColumn,
        laneCount=laneCount,
        laneWidth=innerWidth / max(1, laneCount),
        laneOrigin=-max(0, int(chart.laneExtension)),
        imageWidth=int(width),
        imageHeight=int(height),
        activeLayerId=activeLayerId,
    )


def _measureIndexAt(starts: list[float], beat: float) -> int:
    index = bisect.bisect_right(starts, beat + 1e-9) - 1
    return max(0, min(index, len(starts) - 1))


def _segmentsBetween(layout: _Layout, start: float, end: float):
    """[start, end] を小節単位に分割して (measure, s, e) を返す。"""
    if end < start:
        start, end = end, start
    if end - start <= 1e-9:
        return
    measures = layout.measures
    index = _measureIndexAt(layout.starts, start)
    while index < len(measures):
        measure = measures[index]
        measureEnd = measure.start + measure.length
        s = max(start, measure.start)
        e = min(end, measureEnd)
        if e > s + 1e-9:
            yield measure, s, e
        if measureEnd >= end - 1e-9:
            break
        index += 1


def _interp(
    a: Note | Connection, b: Note | Connection, beat: float
) -> tuple[float, float]:
    if abs(b.beat - a.beat) <= 1e-9:
        return a.lane, a.width
    t = (beat - a.beat) / (b.beat - a.beat)
    return a.lane + (b.lane - a.lane) * t, a.width + (b.width - a.width) * t


def _itemColor(item: Note | Connection) -> QColor:
    if isinstance(item, Connection):
        if item.isConnector:
            return LONG_CAP
        if item.endpointType == EndpointType.none:
            return QColor(HIDDEN)
        if item.flickType != FlickType.none:
            return FLICK
        if item.endpointType == EndpointType.trace:
            return TRACE
        return LONG_CAP
    if item.flag == NoteFlag.damage:
        return DAMAGE
    if item.flickType != FlickType.none:
        return FLICK
    if item.flag == NoteFlag.trace:
        return TRACE
    return TAP


def _drawNoteShape(
    painter: QPainter,
    layout: _Layout,
    note: Note | Connection,
    beat: float | None = None,
    lane: float | None = None,
    width: float | None = None,
):
    measureIndex = _measureIndexAt(
        layout.starts,
        note.beat if beat is None else beat,
    )
    point = layout.point(
        measureIndex,
        note.beat if beat is None else beat,
        note.lane if lane is None else lane,
    )
    noteWidth = max(1.0, note.width if width is None else width)
    w = noteWidth * layout.laneWidth
    h = max(5.0, layout.laneWidth * 0.58)
    rect = QRectF(point.x(), point.y() - h / 2, w, h)

    isHidden = (
        isinstance(note, Connection)
        and note.endpointType == EndpointType.none
    )
    color = _itemColor(note)
    if isHidden:
        color = QColor(HIDDEN)
        painter.setBrush(Qt.BrushStyle.NoBrush)
    else:
        painter.setBrush(color)
    painter.setPen(QPen(QColor("#0b0d12"), 1))
    painter.drawRoundedRect(rect, h / 2, h / 2)

    if note.flickType != FlickType.none and not isHidden:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#111827"))
        center = rect.center()
        size = min(h * 0.55, w * 0.35)
        if note.flickType == FlickType.up:
            points = [
                QPointF(center.x(), center.y() - size),
                QPointF(center.x() - size, center.y() + size * 0.6),
                QPointF(center.x() + size, center.y() + size * 0.6),
            ]
        elif note.flickType == FlickType.down:
            points = [
                QPointF(center.x(), center.y() + size),
                QPointF(center.x() - size, center.y() - size * 0.6),
                QPointF(center.x() + size, center.y() - size * 0.6),
            ]
        elif note.flickType == FlickType.left:
            points = [
                QPointF(center.x() - size, center.y()),
                QPointF(center.x() + size * 0.6, center.y() - size),
                QPointF(center.x() + size * 0.6, center.y() + size),
            ]
        else:
            points = [
                QPointF(center.x() + size, center.y()),
                QPointF(center.x() - size * 0.6, center.y() - size),
                QPointF(center.x() - size * 0.6, center.y() + size),
            ]
        painter.drawPolygon(QPolygonF(points))


def _noteOpacity(
    layout: _Layout,
    item: Note | Connection,
    layer_id: int | None = None,
) -> float:
    """エディタの他レイヤー表示と同じ不透明度。"""
    if layout.activeLayerId is None:
        return 1.0
    if layer_id is None:
        layer_id = item.layer if isinstance(item, Note) else None
    return 1.0 if layer_id == layout.activeLayerId else 0.3


def _noteRect(layout: _Layout, note: Note | Connection) -> QRectF:
    """エディタと同じ寸法のノーツ矩形（テクスチャ貼り付け用）。"""
    measureIndex = _measureIndexAt(layout.starts, note.beat)
    point = layout.point(measureIndex, note.beat, note.lane)
    width = max(1.0, note.width) * layout.laneWidth
    return QRectF(
        point.x(), point.y() - NOTE_HEIGHT / 2, width, NOTE_HEIGHT
    )


def _drawPixmapRect(
    painter: QPainter, rect: QRectF, pixmap: QPixmap
) -> bool:
    if pixmap.isNull():
        return False
    painter.drawPixmap(
        rect,
        pixmap,
        QRectF(0.0, 0.0, pixmap.width(), pixmap.height()),
    )
    return True


def _skyPixmapForNote(
    textures: _Textures, item: Note | Connection, fallback: QPixmap
) -> QPixmap:
    """スカイノーツの種類に応じたテクスチャ（エディタと同じ規則）。"""
    if isinstance(item, Connection):
        if item.isConnector:
            isTrace = False
            isFlick = False
        else:
            isTrace = item.endpointType == EndpointType.trace
            isFlick = (
                item.endpointType != EndpointType.none
                and item.flickType != FlickType.none
            )
    else:
        isTrace = item.flag == NoteFlag.trace
        isFlick = item.flickType != FlickType.none
    if isFlick:
        pixmap = (
            textures.skyFlickTrace if isTrace else textures.skyFlick
        )
        if pixmap.isNull():
            pixmap = textures.skyTrace if isTrace else textures.sky
    elif isTrace:
        pixmap = textures.skyTrace
        if pixmap.isNull():
            pixmap = textures.sky
    else:
        pixmap = textures.sky
    if pixmap.isNull():
        return fallback if not fallback.isNull() else textures.tap
    return pixmap


def _longEndpointPixmap(
    textures: _Textures, connection: Connection, isSkyLong: bool
) -> QPixmap:
    """ロング始点/終点のテクスチャ（エディタと同じ規則）。"""
    isTrace = connection.endpointType == EndpointType.trace
    isHidden = connection.endpointType == EndpointType.none
    hasFlick = not isHidden and connection.flickType != FlickType.none
    if isSkyLong:
        if hasFlick:
            pixmap = (
                textures.skyFlickTrace if isTrace else textures.skyFlick
            )
            fallback = textures.skyTrace if isTrace else textures.sky
        else:
            pixmap = textures.skyTrace if isTrace else textures.sky
            fallback = textures.long
    else:
        if hasFlick:
            pixmap = (
                textures.flickTrace if isTrace else textures.flick
            )
            fallback = textures.trace if isTrace else textures.long
        else:
            pixmap = textures.trace if isTrace else textures.long
            fallback = textures.tap
    return pixmap if not pixmap.isNull() else fallback


def _notePixmap(
    textures: _Textures,
    note: Note,
    isLongEndpoint: bool,
    isConnector: bool,
    isSkyNote: bool,
    isSkyLong: bool,
) -> QPixmap:
    """ノーツ種別に応じたテクスチャを返す（エディタの drawNotes 相当）。"""
    if isLongEndpoint:
        return _longEndpointPixmap(textures, note, isSkyLong)
    if isConnector:
        pixmap = (
            textures.connector
            if not textures.connector.isNull()
            else textures.long
        )
        if isSkyLong:
            pixmap = _skyPixmapForNote(textures, note, fallback=pixmap)
        return pixmap
    if isSkyNote:
        if note.flag == NoteFlag.damage:
            return (
                textures.damage
                if not textures.damage.isNull()
                else textures.tap
            )
        return _skyPixmapForNote(textures, note, fallback=textures.tap)
    if note.flag == NoteFlag.damage:
        return (
            textures.damage if not textures.damage.isNull() else textures.tap
        )
    if note.flickType != FlickType.none:
        if note.flag == NoteFlag.trace:
            return (
                textures.flickTrace
                if not textures.flickTrace.isNull()
                else textures.flick
            )
        return (
            textures.flick if not textures.flick.isNull() else textures.tap
        )
    if note.flag == NoteFlag.none:
        return textures.tap
    if note.flag == NoteFlag.trace:
        return textures.trace
    return textures.long


def _drawConnectorPixmap(
    painter: QPainter,
    rect: QRectF,
    textures: _Textures,
    fallback: QPixmap,
):
    """ロング中間点をエディタと同じ小さなコネクター画像で描く。"""
    pixmap = (
        textures.connector if not textures.connector.isNull() else fallback
    )
    if pixmap.isNull():
        return
    size = NOTE_HEIGHT * 2
    center = rect.center()
    target = QRectF(
        center.x() - size / 2, center.y() - size / 2, size, size
    )
    _drawPixmapRect(painter, target, pixmap)


def _drawFlickArrow(
    painter: QPainter,
    rect: QRectF,
    flickType: FlickType,
    laneWidth: float,
    textures: _Textures,
):
    """エディタと同じフリック方向の矢印を重ねる。"""
    if textures.flickArrow.isNull():
        return
    angle = {
        FlickType.up: 0,
        FlickType.right: 45,
        FlickType.down: 180,
        FlickType.left: 315,
    }.get(flickType, 0)
    size = laneWidth * 2
    offset = laneWidth * 1.5
    center = rect.center()
    painter.save()
    painter.translate(center.x(), center.y() - offset)
    painter.rotate(angle)
    _drawPixmapRect(
        painter,
        QRectF(-size / 2, -size / 2, size, size),
        textures.flickArrow,
    )
    painter.restore()


def _drawNotes(
    painter: QPainter, layout: _Layout, chart: Chart, textures: _Textures
):
    """エディタの drawNotes と同じテクスチャでノーツを描画する。"""
    skyNormalIds = {
        skyNote.anchorId
        for skyNote in chart.skyNotes
        if skyNote.anchorKind == SkyAnchorKind.note
    }
    skyLongIds = {
        skyNote.anchorId
        for skyNote in chart.skyNotes
        if skyNote.anchorKind == SkyAnchorKind.long
    }

    layersById = {layer.id: layer for layer in chart.layers}
    for note in chart.notes:
        layer = layersById.get(note.layer)
        if layer is not None and layer.hidden:
            continue

        isSkyNote = note.id in skyNormalIds
        pixmap = _notePixmap(
            textures,
            note,
            False,
            False,
            isSkyNote,
            False,
        )
        rect = _noteRect(layout, note)
        opacity = _noteOpacity(layout, note)

        painter.save()
        painter.setOpacity(opacity)
        if not _drawPixmapRect(painter, rect, pixmap):
            _drawNoteShape(painter, layout, note)
        if note.flickType != FlickType.none and note.flag != NoteFlag.damage:
            _drawFlickArrow(
                painter, rect, note.flickType, layout.laneWidth, textures
            )
        painter.restore()

    for longNote in chart.longNotes:
        layer = layersById.get(longNote.layer)
        if layer is not None and layer.hidden:
            continue
        isSkyLong = longNote.id in skyLongIds
        for connection in longNote.connections:
            rect = _noteRect(layout, connection)
            opacity = _noteOpacity(layout, connection, longNote.layer)
            painter.save()
            painter.setOpacity(opacity)
            if connection.isConnector:
                pixmap = (
                    textures.connector
                    if not textures.connector.isNull()
                    else textures.long
                )
                if connection.connectorType == ConnectorType.invisible:
                    painter.save()
                    painter.setOpacity(opacity * 0.25)
                    _drawConnectorPixmap(painter, rect, textures, pixmap)
                    painter.restore()
                else:
                    _drawConnectorPixmap(painter, rect, textures, pixmap)
            else:
                pixmap = _longEndpointPixmap(textures, connection, isSkyLong)
                hiddenEndpoint = connection.endpointType == EndpointType.none
                if hiddenEndpoint:
                    painter.save()
                    painter.setOpacity(opacity * 0.25)
                    if not _drawPixmapRect(painter, rect, pixmap):
                        _drawNoteShape(painter, layout, connection)
                    painter.restore()
                elif not _drawPixmapRect(painter, rect, pixmap):
                    _drawNoteShape(painter, layout, connection)
                if (
                    connection.flickType != FlickType.none
                    and not hiddenEndpoint
                ):
                    _drawFlickArrow(
                        painter,
                        rect,
                        connection.flickType,
                        layout.laneWidth,
                        textures,
                    )
            painter.restore()


def _easeFunction(curveType: CurveType):
    """エディタのロングノーツ曲線と同じイージング。"""
    if curveType == CurveType.linear:
        return lambda t: t
    if curveType == CurveType.easeIn:
        return lambda t: t * t
    if curveType == CurveType.easeOut:
        return lambda t: 1 - (1 - t) * (1 - t)
    if curveType == CurveType.easeInOut:
        return lambda t: (
            2 * t * t if t < 0.5 else 1 - 2 * (1 - t) * (1 - t)
        )
    if curveType == CurveType.easeOutIn:
        return lambda t: (
            2 * t - 2 * t * t
            if t < 0.5
            else 0.5 + 2 * (t - 0.5) * (t - 0.5)
        )
    return lambda t: t


def _textureQuadTransform(
    p1: QPointF, p2: QPointF, p3: QPointF, p4: QPointF
) -> QTransform | None:
    source = QPolygonF(
        [
            QPointF(0.0, 0.0),
            QPointF(1.0, 0.0),
            QPointF(1.0, 1.0),
            QPointF(0.0, 1.0),
        ]
    )
    target = QPolygonF([p1, p2, p3, p4])
    return QTransform.quadToQuad(source, target)


def _drawTexturedQuad(
    painter: QPainter,
    pixmap: QPixmap,
    p1: QPointF,
    p2: QPointF,
    p3: QPointF,
    p4: QPointF,
):
    """四角形にテクスチャを貼る（エディタの _drawTexturedQuad と同じ）。"""
    transform = _textureQuadTransform(p1, p2, p3, p4)
    if transform is None:
        return
    painter.save()
    painter.setTransform(transform)
    painter.drawPixmap(
        QRectF(0.0, 0.0, 1.0, 1.0),
        pixmap,
        QRectF(0.0, 0.0, pixmap.width(), pixmap.height()),
    )
    painter.restore()


def _drawLongSegmentTexture(
    painter: QPainter,
    layout: _Layout,
    measure: _Measure,
    a: Note,
    b: Note,
    startBeat: float,
    endBeat: float,
    pixmap: QPixmap,
):
    """1小節内のロングノーツ区間にテクスチャを貼る。"""
    total = b.beat - a.beat
    if total <= 1e-9:
        return
    t0 = (startBeat - a.beat) / total
    t1 = (endBeat - a.beat) / total
    if t1 - t0 <= 1e-9:
        return
    ease = _easeFunction(a.curveType)
    if a.curveType == CurveType.linear:
        steps = 1
    else:
        steps = max(6, min(24, int(abs(t1 - t0) * 64) + 1))

    for index in range(steps):
        ta = t0 + (t1 - t0) * index / steps
        tb = t0 + (t1 - t0) * (index + 1) / steps
        ea = ease(ta)
        eb = ease(tb)
        laneA = a.lane + (b.lane - a.lane) * ea
        laneB = a.lane + (b.lane - a.lane) * eb
        widthA = max(1.0, a.width + (b.width - a.width) * ea)
        widthB = max(1.0, a.width + (b.width - a.width) * eb)
        beatA = a.beat + total * ta
        beatB = a.beat + total * tb

        # 画像は上が後の時間なので、後の拍を上辺にする
        p1 = layout.point(measure.index, beatB, laneB)
        p2 = layout.point(measure.index, beatB, laneB + widthB)
        p3 = layout.point(measure.index, beatA, laneA + widthA)
        p4 = layout.point(measure.index, beatA, laneA)
        _drawTexturedQuad(painter, pixmap, p1, p2, p3, p4)


def _drawLongFallbackSegment(
    painter: QPainter,
    layout: _Layout,
    measure: _Measure,
    a: Note,
    b: Note,
    startBeat: float,
    endBeat: float,
):
    """テクスチャが読めない場合の簡易ロング本体。"""
    lane1, width1 = _interp(a, b, startBeat)
    lane2, width2 = _interp(a, b, endBeat)
    p1 = layout.point(measure.index, startBeat, lane1)
    p2 = layout.point(measure.index, endBeat, lane2)
    penWidth = max(
        2.0, ((width1 + width2) / 2) * layout.laneWidth * 0.9
    )
    painter.setPen(
        QPen(
            LONG_BODY,
            penWidth,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.drawLine(p1, p2)


def _drawLongBodies(
    painter: QPainter,
    layout: _Layout,
    chart: Chart,
    textures: _Textures,
):
    """エディタと同じロングノーツテクスチャを貼る。"""
    skyLongIds = {
        skyNote.anchorId
        for skyNote in chart.skyNotes
        if skyNote.anchorKind == SkyAnchorKind.long
    }
    layersById = {layer.id: layer for layer in chart.layers}
    for longNote in chart.longNotes:
        effective = longNote.effectiveConnections()
        if len(effective) < 2:
            continue
        layer = layersById.get(longNote.layer)
        if layer is not None and layer.hidden:
            continue

        pixmap = textures.long
        if longNote.id in skyLongIds:
            pixmap = _skyPixmapForNote(
                textures, effective[0], fallback=textures.long
            )

        opacity = _noteOpacity(layout, effective[0], longNote.layer) * 0.5
        painter.save()
        painter.setOpacity(opacity)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for a, b in itertools.pairwise(effective):
            if abs(a.beat - b.beat) <= 1e-9:
                continue
            for measure, startBeat, endBeat in _segmentsBetween(
                layout, a.beat, b.beat
            ):
                if pixmap.isNull():
                    _drawLongFallbackSegment(
                        painter,
                        layout,
                        measure,
                        a,
                        b,
                        startBeat,
                        endBeat,
                    )
                else:
                    _drawLongSegmentTexture(
                        painter,
                        layout,
                        measure,
                        a,
                        b,
                        startBeat,
                        endBeat,
                        pixmap,
                    )
        painter.restore()


def _drawCells(painter: QPainter, layout: _Layout):
    for measure in layout.measures:
        rect = layout.cellRect(measure.index)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(CELL_COLOR)
        painter.drawRoundedRect(rect, 4, 4)

        inner = rect.adjusted(
            CELL_PADDING, CELL_PADDING, -CELL_PADDING, -CELL_PADDING
        )

        # 小節内の拍線（下が小節頭、上が小節末）
        beatStep = 4.0 / max(1, measure.minor)
        beatCount = max(1, round(measure.length / beatStep))
        for beat in range(beatCount + 1):
            t = beat / beatCount
            y = inner.bottom() - t * inner.height()
            if beat in (0, beatCount):
                painter.setPen(QPen(MEASURE_EDGE, 1.4))
            else:
                painter.setPen(QPen(BEAT_LINE, 1.0))
            painter.drawLine(
                QPointF(inner.left(), y), QPointF(inner.right(), y)
            )

        # レーン線（エディタと同じく1本おきに色を変える）
        for lane in range(layout.laneCount + 1):
            x = inner.left() + lane * layout.laneWidth
            color = (
                QColor(221, 221, 221, 120)
                if lane % 2 == 0
                else QColor(136, 136, 136, 120)
            )
            painter.setPen(QPen(color, 1.0))
            painter.drawLine(
                QPointF(x, inner.top()), QPointF(x, inner.bottom())
            )

        # 外枠
        painter.setPen(QPen(CELL_BORDER, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 4, 4)

        # 小節番号
        painter.setPen(MUTED)
        font = QFont(painter.font())
        font.setPixelSize(9)
        painter.setFont(font)
        painter.drawText(
            QRectF(rect.left() + 6, rect.top() + 4, 40, 12),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"#{measure.index + 1}",
        )
        if measure.segmentStart:
            painter.setPen(ACCENT)
            painter.drawText(
                QRectF(
                    rect.left() + rect.width() - 96,
                    rect.top() + 4,
                    90,
                    12,
                ),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{measure.bpm:g}BPM {measure.major}/{measure.minor}",
            )


def _drawHeader(
    painter: QPainter,
    layout: _Layout,
    chart: Chart,
    textures: _Textures,
):
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0d1017"))
    painter.drawRect(QRectF(0, 0, layout.imageWidth, HEADER_HEIGHT))

    painter.setPen(ACCENT)
    font = QFont(painter.font())
    font.setPixelSize(11)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(
        QRectF(MARGIN, 16, 200, 14),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        "BEATiCA CHART",
    )

    title = chart.id or "untitled"
    painter.setPen(TEXT)
    font.setPixelSize(30)
    font.setBold(True)
    painter.setFont(font)
    statsWidth = min(430, max(180, int(layout.imageWidth * 0.42)))
    statsLeft = layout.imageWidth - MARGIN - statsWidth
    titleWidth = max(120, statsLeft - MARGIN - 16)
    title = QFontMetrics(font).elidedText(
        title, Qt.TextElideMode.ElideRight, titleWidth
    )
    painter.drawText(
        QRectF(MARGIN, 34, titleWidth, 38),
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        title,
    )

    notes = len(chart.notes) + sum(
        len(longNote.connections) for longNote in chart.longNotes
    )
    longNotes = len(chart.longNotes)
    skyNotes = len(chart.skyNotes)
    measures = len(layout.measures)
    bpmValues = [change.bpm for change in _layerChanges(_timingLayer(chart))]
    if bpmValues:
        if abs(min(bpmValues) - max(bpmValues)) < 1e-6:
            bpmText = f"{min(bpmValues):g} BPM"
        else:
            bpmText = f"{min(bpmValues):g}-{max(bpmValues):g} BPM"
    else:
        bpmText = ""

    difficulty = (
        f"{chart.difficultyType.name} "
        f"{chart.difficulty.major}.{chart.difficulty.minor}"
    )
    stats = [
        difficulty,
        bpmText,
        f"{measures} measures",
        f"{notes} notes / {longNotes} long / {skyNotes} sky",
    ]
    font.setPixelSize(12)
    font.setBold(False)
    painter.setFont(font)
    y = 20
    for index, line in enumerate(stats):
        painter.setPen(TEXT if index == 0 else MUTED)
        painter.drawText(
            QRectF(statsLeft, y, statsWidth, 16),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            line,
        )
        y += 18

    # 凡例（実際のノーツテクスチャを縮小して表示）
    legend = [
        ("Tap", textures.tap, TAP),
        ("Trace", textures.trace, TRACE),
        ("Flick", textures.flick, FLICK),
        ("Damage", textures.damage, DAMAGE),
        ("Long", textures.long, LONG_CAP),
        ("Sky", textures.sky, SKY),
    ]
    x = MARGIN
    legendFont = QFont(painter.font())
    legendFont.setPixelSize(11)
    legendFont.setBold(False)
    painter.setFont(legendFont)
    for label, pixmap, color in legend:
        sample = QRectF(x, 94, 16, 6)
        if not _drawPixmapRect(painter, sample, pixmap):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(sample, 3, 3)
        painter.setPen(MUTED)
        painter.drawText(
            QRectF(x + 20, 88, 52, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            label,
        )
        x += 76


def renderChartImage(
    chart: Chart, activeLayerId: int | None = None
) -> QImage:
    """譜面全体のプレビュー画像を生成する。

    activeLayerId を指定すると、エディタと同じくそのレイヤー以外を
    薄く描画する。
    """
    layout = _layout(chart, activeLayerId)
    image = QImage(
        layout.imageWidth,
        layout.imageHeight,
        QImage.Format.Format_RGB32,
    )
    image.fill(BG_COLOR)

    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        textures = _textures()
        _drawHeader(painter, layout, chart, textures)
        _drawCells(painter, layout)

        # エディタと同じ順序: ノーツ → ロング本体
        _drawNotes(painter, layout, chart, textures)
        _drawLongBodies(painter, layout, chart, textures)
    finally:
        painter.end()
    return image


def renderChartImagePng(
    chart: Chart, activeLayerId: int | None = None
) -> bytes:
    """譜面プレビューをPNGバイト列で返す。"""
    image = renderChartImage(chart, activeLayerId)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        if not image.save(buffer, "PNG"):
            raise RuntimeError("譜面画像のPNG書き出しに失敗しました")
        return bytes(buffer.data())
    finally:
        buffer.close()
