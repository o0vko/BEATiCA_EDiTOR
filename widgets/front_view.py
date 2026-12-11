import itertools
from collections.abc import Callable

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QMenu, QWidget

from etc import constants as Const
from objects.edit import EditingChart
from objects.note import (
    CurveType,
    FlickType,
    LongNoteStepType,
    Note,
    NoteFlag,
    SkyNote,
    SkyNoteFloating,
)
from widgets.frame_clock import FrameClock


def _ease(curveType: CurveType, t: float) -> float:
    if curveType == CurveType.linear:
        return t
    if curveType == CurveType.easeIn:
        return t * t
    if curveType == CurveType.easeOut:
        return 1 - (1 - t) * (1 - t)
    if curveType == CurveType.easeInOut:
        return 2 * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 2 / 2
    if curveType == CurveType.easeOutIn:
        return 1 - (-2 * t + 2) ** 2 / 2 if t < 0.5 else 2 * t * t
    return t


# スカイ曲線の「自動」フォールバック。CurveType固定か、beat→CurveTypeの関数。
SkyCurveResolver = CurveType | Callable[[float], CurveType]


class FrontViewWidget(QWidget):
    """正面図。現在の再生位置にいるノーツを表示し、スカイノーツの位置を編集できる。"""

    # 現在位置として扱う拍のウィンドウ（±この拍数）
    NOTE_WINDOW = 0.5
    MARGIN = 20

    def __init__(self, editing: EditingChart, chartView=None):
        super().__init__()
        self.editing: EditingChart = editing
        self.chartView = chartView

        self.setMinimumSize(0, 240)

        self.skyNotePixMap = QPixmap(Const.assetPath("images", "sky_note.png"))
        self.skyTraceNotePixMap = QPixmap(
            Const.assetPath("images", "sky_trace_note.png")
        )
        self.skyFlickNotePixMap = QPixmap(
            Const.assetPath("images", "sky_flick_note.png")
        )
        self.skyFlickTraceNotePixMap = QPixmap(
            Const.assetPath("images", "sky_flick_trace_note.png")
        )
        self.damageNotePixMap = QPixmap(
            Const.assetPath("images", "damage_note.png")
        )
        # knot（スカイノーツの制御点）用テクスチャ。
        # ノーツ絵を引き伸ばすと通常ノーツに見えるため、専用のknot絵を貼る。
        # 専用画像が無い場合はタイムラインのコネクター絵で代用する。
        self.knotPixMap = QPixmap(Const.assetPath("images", "sky_note_knot.png"))
        if self.knotPixMap.isNull():
            self.knotPixMap = QPixmap(
                Const.assetPath("images", "long_note_connector.png")
            )
        # 縮小済みスカイノーツ絵のキャッシュ（(cacheKey, w, h) -> pixmap）
        self._skyPixmapCache: tuple | None = None
        # 背景（黒＋グリッド）のキャッシュ（(w, h, division, ext) -> pixmap）
        self._gridCache: tuple | None = None

        # ドラッグ中のスカイノーツ
        self.draggingNote: Note | None = None
        self.draggingSkyNote: SkyNote | None = None
        # スカイドラッグのUndo用スナップショット
        self._dragStartState = None

        # 再生位置の変化に合わせて再描画。画面のリフレッシュ周期
        # （vsync相当）に合わせる。固定16msや33msだと位相がずれて
        # スカイ曲線がカクついて見える。
        self._lastPaintedBeat: float | None = None
        self.timer = FrameClock(self, self._onFrame)
        self.timer.start()
        # タイムラインの再生更新と同じ位相でも再描画する（update() は
        # Qt 側で1フレームにまとめられるため二重描画にはならない）。
        # これがないと正面図が1フレーム古い smoothTime で描くことがある。
        advanced = getattr(chartView, "playbackAdvanced", None)
        self._signalDriven = advanced is not None
        if advanced is not None:
            advanced.connect(self.update)

    def _onFrame(self):
        """タイマー1フレーム分。

        再生中でタイムライン（chartView）が playbackAdvanced を出せる場合は、
        そちらが毎フレーム再描画を促すので二重に描かない。停止中は再生位置が
        変わったときだけ描く。
        """
        playing = self.chartView is not None and getattr(
            self.chartView, "internalPlaying", False
        )
        if playing and self._signalDriven:
            return
        if not playing and self.getCurrentBeat() == self._lastPaintedBeat:
            return
        self.update()

    # --- 座標変換 ---
    def _laneExtension(self) -> int:
        """拡張レーン数（タイムラインの設定に追従）"""
        return max(0, int(getattr(self.editing.chart, "laneExtension", 0)))

    def _minLane(self) -> int:
        return -self._laneExtension()

    def _maxLane(self) -> int:
        return Const.LANE_COUNT - 1 + self._laneExtension()

    def _effectiveLaneCount(self) -> int:
        """拡張分を含めた総レーン数"""
        return Const.LANE_COUNT + 2 * self._laneExtension()

    def _laneWidth(self) -> float:
        return (self.width() - 2 * self.MARGIN) / self._effectiveLaneCount()

    def laneToX(self, lane: float) -> float:
        """レーン左端の画面X座標（拡張レーンは負側へ）"""
        ext = self._laneExtension()
        return self.MARGIN + (lane + ext) * self._laneWidth()

    def skyLaneToX(self, lane: float) -> float:
        """スカイノーツの lane を画面X座標へ変換する。

        スカイノーツの lane はノーツの中心（レーン境界の座標）なので、
        レーン左端と同じ変換でよい。+0.5レーンするとノーツとずれる。
        """
        return self.laneToX(lane)

    def xToLane(self, x: float) -> float:
        lw = self._laneWidth()
        if lw <= 0:
            return 0.0
        return (x - self.MARGIN) / lw - self._laneExtension()

    def positionYToY(self, positionY: float) -> float:
        # positionY VIEW_MIN..VIEW_MAX → 画面下..上
        span = Const.POSITION_Y_VIEW_MAX - Const.POSITION_Y_VIEW_MIN
        ny = (positionY - Const.POSITION_Y_VIEW_MIN) / span
        ny = max(0.0, min(1.0, ny))
        return self.height() - ny * self.height()

    def yToPositionY(self, y: float) -> float:
        if self.height() <= 0:
            return 0.0
        ny = 1.0 - (y / self.height())
        return Const.POSITION_Y_VIEW_MIN + max(0.0, min(1.0, ny)) * (
            Const.POSITION_Y_VIEW_MAX - Const.POSITION_Y_VIEW_MIN
        )

    # --- 現在位置 ---
    def getCurrentBeat(self) -> float:
        if self.chartView is None:
            return 0.0
        try:
            return self.chartView.getBeatFromTime(self.chartView.smoothTime)
        except ValueError:
            return 0.0

    def _showOtherLayers(self) -> bool:
        """他レイヤーのノーツも表示するか（タイムラインの設定に追従）"""
        return bool(getattr(self.chartView, "showOtherLayers", True))

    def _laneDivision(self) -> int:
        """レーン区切り数（タイムラインの設定に追従）"""
        return int(getattr(self.chartView, "laneDivision", Const.LANE_COUNT))

    def _containingLongNote(self, note: Note):
        """ノーツが属するロングノーツ（無ければ None）"""
        return next(
            (ln for ln in self.editing.chart.longNotes if note.id in ln.steps),
            None,
        )

    # --- スカイノーツのY座標（拍で補間） ---
    def getSkyPositionYAt(
        self,
        skyNote: SkyNote,
        beat: float,
        curveType: SkyCurveResolver = CurveType.linear,
    ) -> float:
        return self._interpSky(skyNote, beat, curveType, "positionY")

    def getSkyLaneAt(
        self,
        skyNote: SkyNote,
        beat: float,
        curveType: SkyCurveResolver = CurveType.linear,
    ) -> float:
        return self._interpSky(skyNote, beat, curveType, "lane")

    @staticmethod
    def _resolveSkyCurve(
        explicit: CurveType | None,
        fallback: SkyCurveResolver,
        beat: float,
    ) -> CurveType:
        """knotの明示曲線が無い場合の「自動」曲線を解決する。"""
        if explicit is not None:
            return explicit
        if callable(fallback):
            return fallback(beat)
        return fallback

    def _interpPoints(
        self,
        points: list,
        beat: float,
        valueOf: Callable,
        curveOf: Callable,
        curveType: SkyCurveResolver,
    ) -> float:
        points = sorted(points, key=lambda f: f.beat)
        if not points:
            return 0.0
        if beat <= points[0].beat:
            return valueOf(points[0])
        if beat >= points[-1].beat:
            return valueOf(points[-1])
        for a, b in itertools.pairwise(points):
            if a.beat <= beat <= b.beat:
                if b.beat == a.beat:
                    return valueOf(b)
                t = (beat - a.beat) / (b.beat - a.beat)
                segmentCurve = self._resolveSkyCurve(
                    curveOf(a), curveType, a.beat
                )
                eased = _ease(segmentCurve, t)
                va = valueOf(a)
                vb = valueOf(b)
                return va + (vb - va) * eased
        return valueOf(points[-1])

    def _interpSky(
        self,
        skyNote: SkyNote,
        beat: float,
        curveType: SkyCurveResolver,
        attr: str,
    ) -> float:
        if attr == "lane":
            curveOf = lambda f: f.laneCurveType
        else:
            curveOf = lambda f: f.positionYCurveType
        return self._interpPoints(
            skyNote.floatings,
            beat,
            lambda f: getattr(f, attr),
            curveOf,
            curveType,
        )

    def _longNoteSkySteps(
        self, skyNote: SkyNote, notesById: dict[int, Note] | None = None
    ) -> list[Note] | None:
        """スカイノーツがロングノーツのものなら、そのステップをbeat順で返す。"""
        if notesById is None:
            notesById = {n.id: n for n in self.editing.chart.notes}
        for longNote in self.editing.chart.longNotes:
            if not longNote.steps:
                continue
            if longNote.steps[0] != skyNote.id:
                continue
            steps = [
                notesById[stepId]
                for stepId in longNote.steps
                if stepId in notesById
            ]
            if len(steps) < 2:
                continue
            steps.sort(key=lambda n: n.beat)
            # 無視(skip)の中間点は本体形状から除外する（始点・終点は残す）
            last = len(steps) - 1
            steps = [
                n
                for idx, n in enumerate(steps)
                if not (
                    n.longNoteStep == LongNoteStepType.skip
                    and idx not in (0, last)
                )
            ]
            if len(steps) < 2:
                continue
            return steps
        return None

    @staticmethod
    def _longNoteCurveAt(steps: list[Note], beat: float) -> CurveType:
        """ロングノーツの指定拍が属する区間のcurveTypeを返す。"""
        for start, end in itertools.pairwise(steps):
            if start.beat <= beat <= end.beat:
                return start.curveType
        return (
            steps[0].curveType
            if beat < steps[0].beat
            else steps[-1].curveType
        )

    def _longNoteCenterAt(self, steps: list[Note], beat: float) -> float:
        """ロングノーツ本体の中心lane（境界座標）を返す。"""
        if beat <= steps[0].beat:
            note = steps[0]
            return note.lane + note.width / 2
        if beat >= steps[-1].beat:
            note = steps[-1]
            return note.lane + note.width / 2
        section = self._longNoteSectionAt(steps, beat)
        if section is None:
            note = steps[0]
            return note.lane + note.width / 2
        lane, width = section
        return lane + width / 2

    def _longNoteOffsetPoints(
        self,
        skyNote: SkyNote,
        steps: list[Note],
        curveType: SkyCurveResolver,
    ) -> list[SkyNoteFloating]:
        """ロング本体の平行移動に使うknot列を返す。

        始点と同拍のknotが無い場合は、その拍のスカイ軌道位置を「仮のknot」
        として追加する。これにより、始点より前のknot（接近軌道）も本体に
        反映され、始点でスカイマーカーと本体が一致する。
        """
        points = list(skyNote.floatings)
        if not points or not steps:
            return points
        startBeat = steps[0].beat
        if any(abs(floating.beat - startBeat) <= 1e-6 for floating in points):
            return points
        virtualLane = self.getSkyLaneAt(skyNote, startBeat, curveType)
        points.append(
            SkyNoteFloating(
                beat=startBeat,
                lane=virtualLane,
                positionY=0.0,
            )
        )
        points.sort(key=lambda floating: floating.beat)
        return points

    def _skyEffectiveLaneAt(
        self,
        skyNote: SkyNote,
        beat: float,
        curveType: SkyCurveResolver,
        notesById: dict[int, Note] | None = None,
        steps: list[Note] | None = None,
    ) -> float:
        """正面図で表示するスカイノーツのlaneを返す。

        通常ノーツはknotのlaneをそのまま使う。ロングノーツのスカイは
        「ロング本体の中心lane」＋「各knotの本体中心からのオフセット」で
        計算する（加算）。knotのbeatでは必ずknotのlaneと一致する。
        始点にknotが無い場合は始点拍のスカイ軌道位置を仮のknotにする。
        """
        if steps is None:
            steps = self._longNoteSkySteps(skyNote, notesById)
        if steps is None:
            return self._interpSky(skyNote, beat, curveType, "lane")

        bodyCenter = self._longNoteCenterAt(steps, beat)
        offsetPoints = self._longNoteOffsetPoints(skyNote, steps, curveType)
        offset = self._interpPoints(
            offsetPoints,
            beat,
            lambda f: f.lane - self._longNoteCenterAt(steps, f.beat),
            lambda f: f.laneCurveType,
            curveType,
        )
        return bodyCenter + offset

    def setSkyPositionYAt(self, skyNote: SkyNote, beat: float, positionY: float):
        # 同じ拍の浮動点をまとめて更新（単一位置のスカイノーツを一緒に動かす）
        knotsAt = [f for f in skyNote.floatings if abs(f.beat - beat) < 0.001]
        if knotsAt:
            for f in knotsAt:
                f.positionY = positionY
        elif skyNote.floatings:
            nearest = min(skyNote.floatings, key=lambda f: abs(f.beat - beat))
            nearest.positionY = positionY

    # --- 描画 ---
    def _gridKey(self) -> tuple:
        return (
            self.width(),
            self.height(),
            self._laneDivision(),
            self._laneExtension(),
        )

    def _drawGrid(self, painter: QPainter):
        """レーンとpositionYのグリッドを描く（キャッシュ生成にも使う）"""
        # レーンの縦グリッド（タイムラインのレーン区切り設定に追従）。
        # 拡張レーンも同じ密度で引く。
        division = max(1, self._laneDivision())
        step = Const.LANE_COUNT / division
        lane = self._minLane()
        while lane <= self._maxLane() + 1 + 1e-6:
            isOdd = round(lane / step) % 2 != 0
            if isOdd:
                painter.setPen(QPen(QColor("#888"), 1))
            else:
                painter.setPen(QPen(QColor("#ddd"), 1))
            x = round(self.laneToX(lane))
            # 一番左の端（レーン開始位置の区切り線）は正面図では不要。
            # 描くと左端だけ線が見えて左右非対称に見えるため描かない。
            if lane > self._minLane() + 1e-6:
                painter.drawLine(x, 0, x, self.height())
            lane += step

        # positionY のグリッド（0.5ごと、0.0と5.0は太め）
        step = 0.5
        n = round((Const.POSITION_Y_VIEW_MIN) / step)
        while n * step <= Const.POSITION_Y_VIEW_MAX + 1e-6:
            refY = n * step
            y = round(self.positionYToY(refY))
            if abs(refY) < 1e-6 or abs(refY - 5.0) < 1e-6:
                painter.setPen(QPen(QColor("#2a8"), 1))
            else:
                painter.setPen(QPen(QColor("#234"), 1))
            painter.drawLine(0, y, self.width(), y)
            n += 1

    def _gridPixmap(self) -> QPixmap:
        """背景（黒＋グリッド）をキャッシュして返す。

        グリッドはサイズ・レーン区切り・拡張レーン数が変わるまで不変なので、
        毎フレーム描き直さない。高リフレッシュレートでも描画時間を抑える。
        """
        key = self._gridKey()
        if self._gridCache is not None and self._gridCache[0] == key:
            return self._gridCache[1]
        width, height = max(1, self.width()), max(1, self.height())
        pixmap = QPixmap(width, height)
        pixmap.fill(QColor("#000"))
        painter = QPainter(pixmap)
        try:
            self._drawGrid(painter)
        finally:
            painter.end()
        self._gridCache = (key, pixmap)
        return pixmap

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            # 背景とグリッドはキャッシュから貼る（毎フレーム描かない）
            painter.drawPixmap(0, 0, self._gridPixmap())

            currentBeat = self.getCurrentBeat()
            self._lastPaintedBeat = currentBeat
            skyNotes = {s.id: s for s in self.editing.chart.skyNotes}
            zeroY = self.positionYToY(0.0)

            # 現在の再生位置にいるノーツ（通常は0.0位置、スカイは補間位置）
            for note in self.editing.chart.notes:
                if abs(note.beat - currentBeat) > self.NOTE_WINDOW:
                    continue
                # ロングノーツのステップは断面表示（_paintLongNoteSections）で描く
                if self._containingLongNote(note) is not None:
                    continue

                skyNote = skyNotes.get(note.id)
                if skyNote is not None:
                    # スカイノーツ: X=lane, Y=positionY（拍で補間）
                    lane = self._skyEffectiveLaneAt(
                        skyNote, currentBeat, note.curveType
                    )
                    posY = self.getSkyPositionYAt(
                        skyNote, currentBeat, note.curveType
                    )
                    self._paintSky(
                        painter, note, skyNote, self.skyLaneToX(lane), posY
                    )
                else:
                    x = self.laneToX(note.lane)
                    w = max(1, note.width) * self._laneWidth()
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(
                        QColor("#ff3b3b")
                        if note.flag == NoteFlag.damage
                        else QColor("#4aa3ff")
                    )
                    painter.drawRect(round(x), round(zeroY - 3), round(w), 6)

            # ロングノーツ: 再生位置での断面（補間した lane/width）を0.0位置に描く。
            # ステップのノーツ自体はここでは描かない（断面だけを表示する）。
            self._paintLongNoteSections(painter, currentBeat, zeroY)

            # ロングノーツのスカイノーツ（始点より前は接近軌道だけ表示）
            notesById = {n.id: n for n in self.editing.chart.notes}
            for longNote in self.editing.chart.longNotes:
                if len(longNote.steps) < 2:
                    continue
                skyNote = self.editing.longNoteSkyNote(longNote)
                if skyNote is None:
                    continue
                stepNotes = [
                    notesById[sid] for sid in longNote.steps if sid in notesById
                ]
                if len(stepNotes) < 2:
                    continue
                orderedSteps = sorted(stepNotes, key=lambda n: n.beat)
                startNote = orderedSteps[0]
                startBeat = startNote.beat
                endBeat = orderedSteps[-1].beat
                if currentBeat > endBeat:
                    continue
                # ロング開始前は接近中のスカイだけを表示する
                if currentBeat < startBeat - self.NOTE_WINDOW:
                    continue
                # 「自動」曲線はロング本体の区間ごとのcurveTypeに追従する
                curveAt = lambda b, steps=orderedSteps: self._longNoteCurveAt(
                    steps, b
                )
                if currentBeat < startBeat:
                    # 本体はまだ存在しない。knotの絶対軌道をそのまま表示する。
                    lane = self.getSkyLaneAt(skyNote, currentBeat, curveAt)
                    posY = self.getSkyPositionYAt(skyNote, currentBeat, curveAt)
                    width = startNote.width
                else:
                    # 正面図では「本体中心lane＋knotのオフセット」で表示する
                    lane = self._skyEffectiveLaneAt(
                        skyNote, currentBeat, curveAt, notesById, orderedSteps
                    )
                    posY = self.getSkyPositionYAt(
                        skyNote, currentBeat, curveAt
                    )
                    # 幅はロングノーツの幅の曲線（lane/width補間）に追従させる
                    section = self._longNoteSectionAt(orderedSteps, currentBeat)
                    width = section[1] if section is not None else startNote.width
                self._paintSky(
                    painter,
                    startNote,
                    skyNote,
                    self.skyLaneToX(lane),
                    posY,
                    width=width,
                )

            # スカイノーツの制御点（knot）を表示
            self._drawSkyKnots(painter)
        finally:
            # 描画中に例外が起きても QPainter を必ず閉じる。
            # 閉じないと QBackingStore::endPaint() でクラッシュする。
            painter.end()

    def _paintLongNoteSections(
        self, painter: QPainter, currentBeat: float, zeroY: float
    ):
        """再生位置でのロングノーツの断面（lane/width を補間）を描画する。

        チャートビューの台形と同じく、隣接ステップ間の lane と lane+width を
        それぞれ個別にイージングして位置と幅を求める（MMW準拠）。
        """
        notesById = {n.id: n for n in self.editing.chart.notes}
        layersById = {layer.id: layer for layer in self.editing.chart.layers}
        activeLayerId = self.editing.activeLayerId

        for longNote in self.editing.chart.longNotes:
            stepNotes = [
                notesById.get(stepId)
                for stepId in longNote.steps
                if notesById.get(stepId) is not None
            ]
            # steps の並びに依存しないよう拍順に揃える
            stepNotes.sort(key=lambda n: n.beat)
            # 無視(skip)の中間点は除外（始点・終点は常に残す）
            last = len(stepNotes) - 1
            stepNotes = [
                n
                for idx, n in enumerate(stepNotes)
                if not (n.longNoteStep == LongNoteStepType.skip and idx not in (0, last))
            ]
            if len(stepNotes) < 2:
                continue
            if not (stepNotes[0].beat <= currentBeat <= stepNotes[-1].beat):
                continue

            layer = layersById.get(stepNotes[0].layer)
            if layer is not None and layer.hidden:
                continue
            isActiveLayer = stepNotes[0].layer == activeLayerId
            if not isActiveLayer and not self._showOtherLayers():
                continue

            section = self._longNoteSectionAt(stepNotes, currentBeat)
            if section is None:
                continue
            lane, width = section

            # スカイ付きロングは、本体中心をknot位置へ滑らかに平行移動する。
            # 幅はステップのwidth補間のまま（knotは幅を変えない）。
            skyNote = self.editing.longNoteSkyNote(longNote)
            if skyNote is not None:
                curveAt = lambda b, steps=stepNotes: self._longNoteCurveAt(
                    steps, b
                )
                center = self._skyEffectiveLaneAt(
                    skyNote, currentBeat, curveAt, notesById, stepNotes
                )
                lane = center - width / 2

            painter.save()
            if not isActiveLayer:
                painter.setOpacity(0.3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#4aa3ff"))
            painter.drawRect(
                round(self.laneToX(lane)),
                round(zeroY - 3),
                max(1, round(width * self._laneWidth())),
                6,
            )
            painter.restore()

    def _longNoteSectionAt(
        self, stepNotes: list[Note], beat: float
    ) -> tuple[float, float] | None:
        """指定拍でのロングノーツの (lane, width) を補間して返す。"""
        for i in range(len(stepNotes) - 1):
            start, end = stepNotes[i], stepNotes[i + 1]
            if not (start.beat <= beat <= end.beat):
                continue
            if end.beat - start.beat <= 1e-9:
                return start.lane, start.width
            ratio = (beat - start.beat) / (end.beat - start.beat)
            easeFunc = _ease
            eased = easeFunc(start.curveType, ratio)
            left = start.lane + (end.lane - start.lane) * eased
            right = (start.lane + start.width) + (
                (end.lane + end.width) - (start.lane + start.width)
            ) * eased
            return left, right - left
        return None

    def _scaledSkyPixmap(self, pixmap: QPixmap, w: int, h: int) -> QPixmap:
        """縮小済みスカイノーツ絵をキャッシュして返す。

        QPixmap.scaled(SmoothTransformation) は 800x200 のテクスチャで
        1回 0.18ms 程度かかる。knot ごとに毎フレーム呼ぶと重いので、
        サイズ・元pixmap が変わったときだけ作り直す。
        """
        key = (pixmap.cacheKey(), w, h)
        cached = self._skyPixmapCache
        if cached is not None and cached[0] == key:
            return cached[1]
        scaled = pixmap.scaled(
            w,
            h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._skyPixmapCache = (key, scaled)
        return scaled

    def _drawSkyKnots(self, painter: QPainter):
        """スカイノーツのknotをknotテクスチャで描画する（選択中は強調）。

        正面図は「現在の再生位置」を表示する図なので、knotも再生位置の
        近くだけ描く（全knotを常時描くと、遠くのスカイノーツが画面に
        残り続けてしまう）。選択中のスカイノーツだけは編集できるよう
        全体を表示する。

        knotをノーツ絵（幅4レーン）で描くと通常ノーツに見えてしまうため、
        固定サイズのknotテクスチャを貼る。
        """
        currentBeat = self.getCurrentBeat()
        selectedIndex = self.editing.selectedKnotIndex
        selectedSky = None
        if self.chartView is not None:
            _note, selectedSky = self.editing.selectedSkyNote()

        # knotの表示サイズ。ノーツ幅とは無関係の固定サイズにする。
        knotSize = float(Const.NOTE_HEIGHT * 4)
        # 縮小済みknot絵を1フレーム1回だけ作る（knotごとに再スケールしない）
        knotTexture = None
        if not self.knotPixMap.isNull():
            knotTexture = self._scaledSkyPixmap(
                self.knotPixMap, int(knotSize), int(knotSize)
            )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        notesById = {n.id: n for n in self.editing.chart.notes}

        for skyNote in self.editing.chart.skyNotes:
            isSelectedSky = skyNote is selectedSky
            # 再生位置付近のknotが無ければ描画しない（選択中は全体表示）
            if not isSelectedSky and not any(
                abs(f.beat - currentBeat) <= self.NOTE_WINDOW
                for f in skyNote.floatings
            ):
                continue

            ordered = sorted(skyNote.floatings, key=lambda f: f.beat)
            steps = self._longNoteSkySteps(skyNote, notesById)
            if steps is not None:
                curveAt = lambda b, s=steps: self._longNoteCurveAt(s, b)
            else:
                note = notesById.get(skyNote.id)
                curveAt = (
                    note.curveType if note is not None else CurveType.linear
                )

            # 軌跡（knot 同士を結ぶ曲線）
            if len(ordered) >= 2:
                path = QPainterPath()
                first = True
                for a, b in itertools.pairwise(ordered):
                    if b.beat == a.beat:
                        continue
                    for i in range(17):
                        t = i / 16
                        beat = a.beat + (b.beat - a.beat) * t
                        if steps is not None and beat < steps[0].beat:
                            # ロング開始前は本体が無いので接近軌道をそのまま描く
                            lane = self.getSkyLaneAt(skyNote, beat, curveAt)
                        else:
                            lane = self._skyEffectiveLaneAt(
                                skyNote, beat, curveAt, notesById, steps
                            )
                        posY = self.getSkyPositionYAt(skyNote, beat, curveAt)
                        x = self.skyLaneToX(lane)
                        y = self.positionYToY(posY)
                        if first:
                            path.moveTo(x, y)
                            first = False
                        else:
                            path.lineTo(x, y)
                if not first:
                    painter.save()
                    painter.setPen(QPen(QColor("#0ff"), 2 if isSelectedSky else 1))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawPath(path)
                    painter.restore()

            for index, f in enumerate(ordered):
                if not isSelectedSky and abs(f.beat - currentBeat) > self.NOTE_WINDOW:
                    continue
                cx = self.skyLaneToX(f.lane)
                cy = self.positionYToY(f.positionY)
                rect = QRectF(
                    cx - knotSize / 2, cy - knotSize / 2, knotSize, knotSize
                )
                if knotTexture is not None:
                    painter.drawPixmap(
                        rect, knotTexture, QRectF(knotTexture.rect())
                    )
                else:
                    painter.setPen(QPen(QColor("#0ff"), 1))
                    painter.setBrush(QColor(0, 255, 255, 120))
                    painter.drawRect(rect)

                if isSelectedSky and index == selectedIndex:
                    painter.save()
                    painter.setPen(QPen(QColor("#ff0"), 2))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRect(rect.adjusted(-2, -2, 2, 2))
                    painter.restore()

        painter.restore()

    def _skyNotePixmapFor(self, note: Note) -> QPixmap:
        """スカイノーツの種類（タップ/トレース/フリック）に応じた絵を返す。"""
        if note.flag == NoteFlag.damage and not self.damageNotePixMap.isNull():
            return self.damageNotePixMap
        isTrace = note.flag == NoteFlag.trace
        isFlick = note.flickType != FlickType.none

        if isFlick:
            pixmap = (
                self.skyFlickTraceNotePixMap
                if isTrace
                else self.skyFlickNotePixMap
            )
            if pixmap.isNull():
                pixmap = (
                    self.skyTraceNotePixMap if isTrace else self.skyNotePixMap
                )
        elif isTrace:
            pixmap = self.skyTraceNotePixMap
            if pixmap.isNull():
                pixmap = self.skyNotePixMap
        else:
            pixmap = self.skyNotePixMap
        return pixmap

    def _paintSky(
        self,
        painter: QPainter,
        note,
        skyNote,
        x: float,
        posY: float,
        width: float | None = None,
    ):
        """スカイノーツのマーカーとYPositionを描画。

        x はスカイノーツの lane（=ノーツ中心）の画面X座標。幅で中央揃えに
        描く（左端基準にすると右へはみ出す）。width を渡すとノーツ幅の
        代わりにその幅で描く（ロングノーツの幅の曲線を反映するため）。
        """
        y = self.positionYToY(posY)
        pixmap = self._skyNotePixmapFor(note)
        noteWidth = note.width if width is None else width
        w = max(1, round(noteWidth * self._laneWidth()))
        h = Const.NOTE_WIDTH
        # 整数座標に丸めると、ゆっくり動くスカイノーツが1pxずつ飛んで
        # カクついて見える。小数座標のまま描いて滑らかに動かす。
        if not pixmap.isNull():
            scaled = self._scaledSkyPixmap(pixmap, w, h)
            painter.drawPixmap(QRectF(x - w / 2, y - h / 2, w, h), scaled, QRectF(scaled.rect()))
        else:
            painter.setBrush(QColor("#4aa3ff"))
            painter.drawRect(QRectF(x - w / 2, y - h / 2, w, h))

        # 現在のYPositionをわかりやすく表示（ノーツの上/下の中央、黒縁取り）
        self._drawSkyPositionLabel(painter, x, y - h / 2, w, posY)

    def _drawSkyPositionLabel(
        self, painter: QPainter, centerX: float, topY: float, w: float, posY: float
    ):
        """スカイノーツのY座標ラベルをノーツの上（無ければ下）中央に描く。"""
        text = f"Y{posY:.2f}"
        metrics = painter.fontMetrics()
        padding = 3
        rectW = metrics.horizontalAdvance(text) + padding * 2
        rectH = metrics.height() + padding
        gap = 2

        aboveY = topY - gap - rectH
        belowY = topY + Const.NOTE_WIDTH + gap
        # 上に十分なスペースが無ければ下に出す
        y = aboveY if aboveY >= 0 else belowY
        rect = QRect(round(centerX - rectW / 2), round(y), rectW, rectH)

        painter.save()
        # 黒縁取り（読みやすさのため）
        painter.setPen(QPen(QColor("#000"), 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.setPen(QColor("#fff"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    # --- スカイノーツのドラッグ編集 ---
    def _hitSkyNote(self, pos: QPoint):
        currentBeat = self.getCurrentBeat()
        notesById = {n.id: n for n in self.editing.chart.notes}
        # 見た目より当たり判定を広げる（タッチ操作ではさらに広く）
        pad = 20.0 if getattr(self.chartView, "touchScrollEnabled", False) else 8.0
        for note in self.editing.chart.notes:
            if abs(note.beat - currentBeat) > self.NOTE_WINDOW:
                continue
            skyNote = next(
                (s for s in self.editing.chart.skyNotes if s.id == note.id), None
            )
            if skyNote is None:
                continue
            lane = self._skyEffectiveLaneAt(
                skyNote, currentBeat, note.curveType, notesById
            )
            x = self.skyLaneToX(lane)
            y = self.positionYToY(
                self.getSkyPositionYAt(skyNote, currentBeat, note.curveType)
            )
            w = max(1, note.width) * self._laneWidth()
            h = Const.NOTE_WIDTH
            if (
                abs(pos.x() - x) <= w / 2 + pad
                and abs(pos.y() - y) <= h + pad
            ):
                return note, skyNote

        # ロングノーツのスカイノーツ
        for longNote in self.editing.chart.longNotes:
            if len(longNote.steps) < 2:
                continue
            skyNote = self.editing.longNoteSkyNote(longNote)
            if skyNote is None:
                continue
            stepNotes = [
                n
                for n in (
                    next(
                        (note for note in self.editing.chart.notes if note.id == sid),
                        None,
                    )
                    for sid in longNote.steps
                )
                if n is not None
            ]
            # steps の並びに依存しないよう拍順に揃える
            stepNotes.sort(key=lambda n: n.beat)
            if len(stepNotes) < 2:
                continue
            startNote = stepNotes[0]
            startBeat = startNote.beat
            endBeat = stepNotes[-1].beat
            if currentBeat > endBeat:
                continue
            if currentBeat < startBeat - self.NOTE_WINDOW:
                continue
            curveAt = lambda b, steps=stepNotes: self._longNoteCurveAt(
                steps, b
            )
            if currentBeat < startBeat:
                lane = self.getSkyLaneAt(skyNote, currentBeat, curveAt)
                noteWidth = startNote.width
            else:
                lane = self._skyEffectiveLaneAt(
                    skyNote, currentBeat, curveAt, notesById, stepNotes
                )
                # 描画と同じく幅の曲線（lane/width補間）を当たり判定にも使う
                section = self._longNoteSectionAt(stepNotes, currentBeat)
                noteWidth = (
                    section[1] if section is not None else startNote.width
                )
            x = self.skyLaneToX(lane)
            y = self.positionYToY(
                self.getSkyPositionYAt(skyNote, currentBeat, curveAt)
            )
            w = max(1, noteWidth) * self._laneWidth()
            h = Const.NOTE_WIDTH
            if (
                abs(pos.x() - x) <= w / 2 + pad
                and abs(pos.y() - y) <= h + pad
            ):
                return startNote, skyNote
        return None, None

    def mousePressEvent(self, event: QMouseEvent):
        # 右クリック: スカイノーツのコンテキストメニュー（knot操作）
        if event.button() == Qt.MouseButton.RightButton:
            note, skyNote = self._hitSkyNote(event.pos())
            if skyNote is not None:
                noSnap = (
                    self.chartView is not None and self.chartView.forceNoSnap
                ) or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self._showSkyContextMenu(
                    note, skyNote, event.pos(), event.globalPos(), noSnap
                )
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return
        note, skyNote = self._hitSkyNote(event.pos())
        if skyNote is not None:
            self._dragStartState = self.editing.captureState()
            self.draggingNote = note
            self.draggingSkyNote = skyNote

    def _showSkyContextMenu(
        self,
        note: Note,
        skyNote: SkyNote,
        pos: QPoint,
        globalPos: QPoint,
        noSnap: bool = False,
    ):
        """スカイノーツの右クリックメニュー（再生位置へのknot追加など）"""
        # ロングノーツのスカイノーツはアンカー（始点）ノーツで操作する
        anchor = self._skyAnchorNote(note)
        menu = QMenu(self)

        addAction = menu.addAction("この位置にknotを追加")
        addAction.triggered.connect(
            lambda: self._addKnotAtCurrentPosition(anchor, skyNote, noSnap)
        )

        knotIndex = self._knotIndexAtPos(skyNote, pos)
        removeAction = menu.addAction("knotを削除")
        removeAction.setEnabled(knotIndex is not None)
        if knotIndex is not None:
            removeAction.triggered.connect(
                lambda: self._removeKnotAt(anchor, skyNote, knotIndex)
            )

        menu.exec(globalPos)

    def _skyAnchorNote(self, note: Note) -> Note:
        """スカイノーツを識別するアンカーノーツ（ロングは始点）"""
        longNote = next(
            (ln for ln in self.editing.chart.longNotes if note.id in ln.steps),
            None,
        )
        if longNote is not None and longNote.steps:
            start = next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[0]),
                None,
            )
            if start is not None:
                return start
        return note

    def _knotIndexAtPos(self, skyNote: SkyNote, pos: QPoint) -> int | None:
        """クリック位置にあるknotのインデックスを返す（無ければ None）"""
        h = Const.NOTE_WIDTH
        w = 4 * self._laneWidth()
        for index, f in enumerate(skyNote.floatings):
            x = self.skyLaneToX(f.lane) - w / 2
            y = self.positionYToY(f.positionY) - h / 2
            if x <= pos.x() <= x + w and y <= pos.y() <= y + h:
                return index
        return None

    def _addKnotAtCurrentPosition(
        self, anchor: Note, skyNote: SkyNote, noSnap: bool = False
    ):
        """再生位置の lane / positionY にknotを追加する。

        追加位置はドラッグ編集と同じスナップ規則に揃える
        （beat はグリッド、lane はレーングリッド、positionY は 0.5 刻み）。
        beat をスナップした場合は、その拍での補間値を採用する。
        """
        if self.chartView is None:
            return
        beat = self.getCurrentBeat()
        if not noSnap:
            beat = self.chartView.snapBeat(beat)
        notesById = {n.id: n for n in self.editing.chart.notes}
        steps = self._longNoteSkySteps(skyNote, notesById)
        if steps is not None:
            curveAt = lambda b, s=steps: self._longNoteCurveAt(s, b)
        else:
            curveAt = anchor.curveType
        # 加算後の実表示位置にknotを追加する（そのbeatではknotのlaneと一致する）
        if steps is not None and beat < steps[0].beat:
            # ロング開始前は接近軌道の絶対位置に追加する
            lane = self.getSkyLaneAt(skyNote, beat, curveAt)
        else:
            lane = self._skyEffectiveLaneAt(
                skyNote, beat, curveAt, notesById, steps
            )
        positionY = self.getSkyPositionYAt(skyNote, beat, curveAt)
        if not noSnap:
            lane = self.chartView.snapLane(lane)
            positionY = round(positionY * 2) / 2
        self.chartView.addKnotAt(anchor, beat, lane, positionY)

    def _removeKnotAt(self, anchor: Note, skyNote: SkyNote, index: int):
        """指定knotを削除する（最低1点は残す）。"""
        if self.chartView is None or len(skyNote.floatings) <= 1:
            return
        if not (0 <= index < len(skyNote.floatings)):
            return
        # 削除後も選択位置が有効な範囲に収まるようにする
        self.editing.selectedKnotIndex = index
        self.chartView.removeKnotFrom(anchor, index)

    def mouseMoveEvent(self, event: QMouseEvent):
        if self.draggingSkyNote is None:
            return
        currentBeat = self.getCurrentBeat()
        # 縦移動のみ → positionY（0.5ごとに吸い付き、Shiftで無視）
        positionY = self.yToPositionY(event.pos().y())
        noSnap = (self.chartView is not None and self.chartView.forceNoSnap) or bool(
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        )
        if not noSnap:
            positionY = round(positionY * 2) / 2

        # 選択中のknotがあればそこを、無ければ最近傍/同拍を更新
        idx = self.editing.selectedKnotIndex
        knots = self.draggingSkyNote.floatings
        if idx is not None and 0 <= idx < len(knots):
            knots[idx].positionY = positionY
        else:
            self.setSkyPositionYAt(self.draggingSkyNote, currentBeat, positionY)

        if self.chartView is not None:
            self.chartView.skyKnotsChanged.emit()
            self.chartView.update()
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if self._dragStartState is not None:
            if self.editing.recordStateChange(self._dragStartState):
                if self.chartView is not None:
                    self.chartView.chartEdited.emit()
                    self.chartView.skyKnotsChanged.emit()
                    self.chartView.update()
                self.update()
            self._dragStartState = None
        self.draggingNote = None
        self.draggingSkyNote = None
