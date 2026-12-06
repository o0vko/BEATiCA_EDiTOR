import itertools
import math
from array import array
from collections.abc import Callable

from PySide6 import QtMultimedia
from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGestureEvent,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QSpinBox,
    QWidget,
)

from etc import constants as Const
from objects.audio_engine import AudioEngine
from objects.edit import (
    EditingChart,
    EditMode,
    LongNoteAction,
    NoteAction,
    SkyNoteAction,
)
from objects.note import (
    Change,
    CurveType,
    FlickType,
    LongNote,
    LongNoteStepType,
    Note,
    NoteFlag,
    SkyNote,
    SkyNoteFloating,
)
from objects.types import FixedInteger


class ChartViewWidget(QWidget):
    # ノーツ選択変更シグナル
    noteSelectionChanged = Signal()
    # 表示設定（ズーム倍率・横ズーム・スナップ分割数・レーン区切り数）変更シグナル
    viewSettingsChanged = Signal(float, float, int, int)
    # スカイノーツのknotが変更された（リスト再表示用）
    skyKnotsChanged = Signal()
    # クリップボードが変更された（ペースト可否の更新用）
    clipboardChanged = Signal()
    # 再生状態が変化した（True=再生中, False=停止/一時停止）
    playbackStateChanged = Signal(bool)
    # 貼り付けモードの出入り（True=貼り付け中, False=通常）
    pasteModeChanged = Signal(bool)

    def __init__(
        self,
        editing: EditingChart,
        scrollArea: QScrollArea,
        player: AudioEngine,
    ):
        super().__init__()
        self.editing: EditingChart = editing
        self.scrollArea = scrollArea
        self.player = player

        # レイアウト確定でスクロール範囲が変わっても、最下部（譜面の先頭）を
        # 表示していた場合はその位置を維持する
        scrollBar = self.scrollArea.verticalScrollBar()
        self._lastScrollValue = scrollBar.value()
        self._lastScrollMax = scrollBar.maximum()
        scrollBar.valueChanged.connect(self.onScrollValueChanged)
        scrollBar.rangeChanged.connect(self.onScrollRangeChanged)

        # ノーツ配置・通過時のタップ音
        self.noteTap = QtMultimedia.QSoundEffect(self)
        self.noteTap.setSource(Const.assetUrl("sounds", "perfect.wav"))
        self.noteTap.setVolume(1.0)

        self.setMouseTracking(True)

        self.seekTimer = QTimer(self)
        self.seekTimer.setTimerType(Qt.TimerType.PreciseTimer)
        self.seekTimer.setInterval(16)  # 約60FPS
        self.seekTimer.timeout.connect(self.updateSeek)
        self.player.playbackStateChanged.connect(self.onPlaybackStateChanged)
        self.player.durationChanged.connect(self.onDurationChanged)
        self.lastSeekY = None

        # 実測位置はバックエンドの更新間隔が粗いので、その間を経過時間で補間する
        self.tickClock = QElapsedTimer()
        self.tickClock.start()
        self.rawPositionMs = 0
        self.smoothTime = 0.0
        self.waitingForPosition = True
        self.prevNoteCheckTime = 0.0
        self.internalPlaying = False
        # タッチ用: スナップ無視トグル
        self.forceNoSnap = False
        # タイムライン速度（再生速度）
        self.playbackSpeed = 1.0

        # タッチ用: ピンチズーム・長押しコンテキスト
        self.grabGesture(Qt.GestureType.PinchGesture)
        # ピンチ開始時のズーム倍率（totalScaleFactor の基準）
        self._pinchStartH: float | None = None
        self._pinchStartV: float | None = None
        # 2本指のタッチ座標（軸別ピンチのスケール算出用）
        self._pinchPts: list[QPointF] | None = None
        self._pinchStartDx: float | None = None
        self._pinchStartDy: float | None = None
        self.longPressTimer = QTimer(self)
        self.longPressTimer.setSingleShot(True)
        self.longPressTimer.setInterval(500)
        self.longPressTimer.timeout.connect(self.onLongPress)
        self.longPressPos: QPoint | None = None

        # モバイル用: 空白部分の1本指ドラッグでタイムラインをスクロールする。
        # オブジェクト上からのドラッグや選択中は編集操作を優先する。
        self.touchScrollEnabled = False
        self._touchScrollThreshold = 12
        self._touchScrollPressGlobal: QPoint | None = None
        self._touchScrollStartV = 0
        self._touchScrollStartH = 0
        self._touchScrollActive = False
        self._touchScrollPending: Callable[[QPoint], None] | None = None
        self._touchScrollLastGlobal = QPoint()
        self._touchScrollLastTime = 0
        self._touchScrollVelX = 0.0
        self._touchScrollVelY = 0.0
        self._touchScrollClock = QElapsedTimer()
        self._touchScrollFlingTimer = QTimer(self)
        self._touchScrollFlingTimer.setInterval(16)
        self._touchScrollFlingTimer.timeout.connect(self._touchScrollFlingStep)

        # ドラッグ選択時の自動パンニング（端に寄せるとスクロール）
        self.autoPanTimer = QTimer(self)
        self.autoPanTimer.setInterval(16)
        self.autoPanTimer.timeout.connect(self._autoPanStep)
        # カーソルのビューポート座標（スクロールで変化しない基準）
        self.autoPanViewportPos: QPoint | None = None
        self.autoPanEdge = 24  # 端からのスクロール開始距離(px)
        self.autoPanSpeed = 12  # 1ステップあたりのスクロール量(px)

        # 波形表示
        self.waveformPeaks = array("f")
        self.waveformPending = array("f")
        self.waveformPendingType = ""
        self.waveformMaxPeak = 0.0
        self.waveformGain = 1.0
        self.waveformRedrawClock = QElapsedTimer()
        self.waveformRedrawClock.start()
        self.audioDecoder: QtMultimedia.QAudioDecoder | None = None
        # 波形フォールバック用（iOS 等で QAudioDecoder が mp3 を扱えない場合）
        self._waveformPlayer: QtMultimedia.QMediaPlayer | None = None
        self._waveformOutput: QtMultimedia.QAudioOutput | None = None
        self._waveformBufferOutput: QtMultimedia.QAudioBufferOutput | None = None
        self.player.sourceChanged.connect(self.onSourceChanged)

        # 編集用
        self.eventRects: list[tuple[int, QRect]] = []
        self.noteRects: list[tuple[int, QRect]] = []
        self.knotRects: list[tuple[int, QRect]] = []
        self.draggingKnotIndex: int | None = None

        # コピー/ペースト・ドラッグ選択
        self.clipboard: list[dict] = []
        # 貼り付けモード（MMW4UC風）: 貼り付け内容を保持し、カーソル位置に
        # プレビューを表示、クリックで確定 / Esc・右クリックでキャンセル
        self.pasteData: list[dict] | None = None
        self.pasteOffsetBeat: float = 0.0
        self.pasteOffsetLane: float = 0.0
        self.pasteAnchorBeat: float = 0.0
        self.pasteAnchorLane: float = 0.0
        # 貼り付け中の位置決めドラッグ（タッチ/マウス共通）
        self.pasteDragging: bool = False
        # リリースで確定するか（PC=True / モバイル=False=ボタンで確定）
        self.confirmPasteOnRelease: bool = True
        self.rubberStart: QPoint | None = None
        self.rubberRect: QRect | None = None

        # ドラッグ用
        self.draggingNoteIds: set[int] = set()
        self.dragStartPos: QPoint | None = None
        self.dragStartBeats: dict[int, float] = {}
        self.dragStartLanes: dict[int, float] = {}
        self.dragMoved: bool = False
        self.pressNoteId: int | None = None
        self.pressConvertFlick: bool = False

        # リサイズ用
        self.resizingNoteId: int | None = None
        self.resizeEdge: str | None = None  # 'left' or 'right'
        self.resizeStartWidth: float = 0.0
        self.resizeStartLane: float = 0.0
        self.resizeStartX: float = 0.0

        self.tapNotePixMap = QPixmap(Const.assetPath("images", "tap_note.png"))
        self.traceNotePixMap = QPixmap(Const.assetPath("images", "trace_note.png"))
        self.longNotePixMap = QPixmap(Const.assetPath("images", "long_note.png"))
        self.longNoteConnectorPixMap = QPixmap(
            Const.assetPath("images", "long_note_connector.png")
        )
        self.flickNotePixMap = QPixmap(Const.assetPath("images", "flick_note.png"))
        self.flickTraceNotePixMap = QPixmap(
            Const.assetPath("images", "flick_trace_note.png")
        )
        self.flickNoteArrowPixMap = QPixmap(
            Const.assetPath("images", "flick_note_arrow.png")
        )
        self.skyNotePixMap = QPixmap(Const.assetPath("images", "sky_note.png"))
        self.skyTraceNotePixMap = QPixmap(
            Const.assetPath("images", "sky_trace_note.png")
        )

        # 表示倍率（縦方向のズーム）とスナップ（1拍あたりの分割数）
        self.pixelsPerSecond: float = Const.PIXELS_PER_SECOND
        # 横方向のズーム（レーン幅の拡大率）。1.0で等倍。
        self.horizontalZoom: float = 1.0
        self.laneWidth: float = Const.NOTE_WIDTH
        self.snap: int = 4
        # レーンの区切り数（表示上の縦グリッドの分割数）
        self.laneDivision: int = Const.LANE_COUNT

        # 他レイヤーのノーツ表示モード
        # True: すべて表示（非選択レイヤーは薄く） / False: 選択レイヤーのみ
        self.showOtherLayers: bool = True

        # ホバー プレビュー用
        self.hoverLane: float | None = None
        self.hoverBeat: float | None = None
        self.hoverEventBeat: float | None = None
        self.hoverLongNoteStart: tuple[float, float] | None = None

        def setup():
            self.setMinimumSize(self.scrollArea.width(), 1000)
            self.scrollArea.verticalScrollBar().setValue(
                self.scrollArea.verticalScrollBar().maximum()
            )

        QTimer.singleShot(
            0,
            setup,
        )

    def onScrollValueChanged(self, value: int):
        self._lastScrollValue = value

    def onScrollRangeChanged(self, minimum: int, maximum: int):
        """スクロール範囲が変わったとき、最下部の表示を維持する。

        起動直後はビューポートの高さがレイアウト確定前後で変わり、
        最下部（1小節目の1拍目）が画面外へずれることがある。
        """
        wasAtBottom = self._lastScrollValue >= self._lastScrollMax
        self._lastScrollMax = maximum

        bar = self.scrollArea.verticalScrollBar()
        self._lastScrollValue = bar.value()
        if wasAtBottom:
            bar.setValue(maximum)

    def syncWidth(self):
        viewport = self.scrollArea.viewport()

        duration = self.player.duration() / 1000.0
        chartEnd = self.getChartEndTime()

        # 音源と譜面の両方が収まる高さ + 上下の余白
        # 音源が無くても最低 MIN_MEASURES 小節分は確保する
        # （音源の長さはオフセット適用済み: engine.duration()）
        timelineDuration = max(
            duration,
            chartEnd,
            self.getMinTimelineDuration(),
        )
        height = max(
            viewport.height(),
            math.ceil(timelineDuration * self.pixelsPerSecond + 100),
        )

        oldHeight = self.height()
        oldScrollValue = self.scrollArea.verticalScrollBar().value()

        # 横方向: レーン域（拡張分含む）+ 左右余白がビューポートに収まらなければ
        # ウィジェットを広げて横スクロールさせる。収まる場合は従来通り。
        side_margin = self.laneWidth * 2
        needed_width = self.laneWidth * self._effectiveLaneCount() + side_margin * 2
        width = max(viewport.width(), needed_width)

        self.setMinimumSize(width, height)
        self.resize(width, height)

        # 初回のみ横位置を中央に合わせる（横スクロールが発生する時のみ。
        # 以降はユーザーのスクロール位置を尊重）
        if not getattr(self, "_horizontalCentered", False) and width > viewport.width():
            self._horizontalCentered = True
            hbar = self.scrollArea.horizontalScrollBar()
            hbar.setValue(max(0, (width - viewport.width()) // 2))

        # 高さが変わった場合、シークバーの表示位置を維持するためスクロールを補正
        if oldHeight != height:
            self.compensateSeekScroll(oldHeight, height)
        else:
            # 幅だけが変わった場合（横ズーム）は縦スクロール位置を維持する。
            # resize によって先頭へ戻ってしまうのを防ぐ。
            self.scrollArea.verticalScrollBar().setValue(oldScrollValue)

    def compensateSeekScroll(self, oldHeight: int, newHeight: int):
        """ウィジェット高さ変更時にシークバーのビューポート内位置を維持する"""
        bar = self.scrollArea.verticalScrollBar()
        if bar.isSliderDown():
            return

        # 現在のスムーズタイムでの Y 座標（旧・新）
        oldY = round(self.getYPointFromTimeAtHeight(self.smoothTime, oldHeight))
        newY = round(self.getYPointFromTimeAtHeight(self.smoothTime, newHeight))

        delta = newY - oldY
        if delta != 0:
            target = bar.value() + delta
            target = max(bar.minimum(), min(bar.maximum(), target))
            bar.setValue(target)

    def getYPointFromTimeAtHeight(self, time: float, height: int) -> float:
        return height - 50 - time * self.pixelsPerSecond

    def getYPointFromTime(self, time: float) -> float:
        return self.getYPointFromTimeAtHeight(time, self.height())

    def getTimeFromYPoint(self, y: float) -> float:
        return (self.height() - 50 - y) / self.pixelsPerSecond

    def getOffsetSeconds(self) -> float:
        return self.editing.chart.offset / 1000.0

    def _changes(self) -> list[Change]:
        """現在アクティブなレイヤーの変更リスト（小節線・イベントの元）"""
        return self.editing.activeLayerChanges()

    def setOtherLayerMode(self, show: bool):
        """他レイヤーのノーツ表示モードを設定（True=薄く表示, False=非表示）"""
        self.showOtherLayers = bool(show)
        self.update()

    def getChartEndTime(self) -> float:
        beats = [note.beat for note in self.editing.chart.notes]
        beats += [change.beat for change in self._changes()]

        if not beats:
            return 0.0

        try:
            return self.getTimeFromBeat(max(beats))
        except ValueError:
            return 0.0

    def getMinTimelineDuration(self) -> float:
        """最低限確保する譜面長（秒）。先頭から MIN_MEASURES 小節分。"""
        changes = sorted(self._changes(), key=lambda c: c.beat)
        if not changes:
            return 0.0

        ts = changes[0].timeSignature
        measureStep = ts.major * (4 / ts.minor)
        targetBeat = changes[0].beat + Const.MIN_MEASURES * measureStep

        try:
            return self.getTimeFromBeat(targetBeat)
        except ValueError:
            return 0.0

    def getYPointFromBeat(self, beat: float) -> float:
        # グリッド（小節線・ノーツ）は固定。オフセットは音源側に適用する
        # （MMW準拠: 音声時間 = タイムライン時間 - オフセット）。
        return self.getYPointFromTime(self.getTimeFromBeat(beat))

    def getBeatFromYPoint(self, y: float) -> float:
        return self.getBeatFromTime(self.getTimeFromYPoint(y))

    def snapBeat(self, beat: float) -> float:
        """小節内の分割数（self.snap）にスナップする"""
        changes = sorted(self._changes(), key=lambda c: c.beat)
        if not changes:
            step = 1.0 / self.snap
            return round(beat / step) * step

        # 対象拍が属するChange（小節の基準）を決定
        active = changes[0]
        for change in changes:
            if change.beat <= beat + 1e-9:
                active = change
            else:
                break

        ts = active.timeSignature
        beatStep = 4 / ts.minor  # 1拍の長さ
        measureStep = ts.major * beatStep  # 1小節の長さ
        step = measureStep / self.snap  # 1区切りの長さ

        k = round((beat - active.beat) / step)
        return active.beat + k * step

    def snapLane(self, lane: float) -> float:
        """レーン区切り（self.laneDivision）のグリッドに吸着する"""
        division = max(1, self.laneDivision)
        step = Const.LANE_COUNT / division
        return round(lane / step) * step

    def getTimeFromBeat(self, beat: float) -> float:
        changes = sorted(
            self._changes(),
            key=lambda c: c.beat,
        )

        if not changes:
            raise ValueError("No global changes")

        elapsed = 0.0

        for i, change in enumerate(changes):
            if change.beat >= beat:
                break

            nextBeat = changes[i + 1].beat if i + 1 < len(changes) else beat

            endBeat = min(beat, nextBeat)

            elapsed += (endBeat - change.beat) * 60.0 / change.bpm

        return elapsed

    def getBeatFromTime(self, targetTime: float) -> float:
        changes = sorted(
            self._changes(),
            key=lambda c: c.beat,
        )

        if not changes:
            raise ValueError("No global changes")

        elapsed = 0.0

        for i, change in enumerate(changes):
            nextChange = changes[i + 1] if i + 1 < len(changes) else None

            if nextChange is None:
                return change.beat + ((targetTime - elapsed) * change.bpm / 60.0)

            duration = (nextChange.beat - change.beat) * 60.0 / change.bpm

            if targetTime <= elapsed + duration:
                return change.beat + ((targetTime - elapsed) * change.bpm / 60.0)

            elapsed += duration

        return 0.0

    def _laneExtension(self) -> int:
        """拡張レーン数（両端に追加するレーン数）。0で既定。"""
        return max(0, int(getattr(self.editing.chart, "laneExtension", 0)))

    def _effectiveLaneCount(self) -> int:
        """拡張分を含めた総レーン数。"""
        return Const.LANE_COUNT + 2 * self._laneExtension()

    def _laneOrigin(self) -> float:
        """レーン域（拡張分含む）の左端 X 座標（ウィジェット幅基準）。"""
        if not self.parentWidget():
            raise SystemError()
        total = self.laneWidth * self._effectiveLaneCount()
        return (self.width() / 2) - (total / 2)

    def _minLane(self) -> int:
        """配置可能な最小レーン（拡張分だけ負側へ）。"""
        return -self._laneExtension()

    def _maxLane(self) -> int:
        """配置可能な最大レーン（拡張分だけ正側へ）。"""
        return Const.LANE_COUNT - 1 + self._laneExtension()

    def getLaneFromXPoint(self, point: float) -> float:
        if not self.parentWidget():
            raise SystemError()

        ext = self._laneExtension()
        origin = self._laneOrigin()

        return (point - origin) / self.laneWidth - ext

    def onResized(self, pos: int, index: int):
        self.syncWidth()

    def event(self, event):
        et = event.type()
        # 2本指のタッチ座標を追跡（ピンチの軸別スケール算出用）。
        # イベントは accept せず、通常のタッチ→マウス変換／ジェスチャ認識に任せる。
        if et in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate):
            pts = [
                p
                for p in event.touchPoints()
                if p.state() != Qt.TouchPointState.TouchPointReleased
            ]
            if len(pts) >= 2:
                self._pinchPts = [pts[0].position(), pts[1].position()]
        elif et in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
            self._pinchPts = None

        # ピンチズーム（軸別）。横ピンチは横だけ、縦ピンチは縦だけズームする。
        if isinstance(event, QGestureEvent):
            pinch = event.gesture(Qt.GestureType.PinchGesture)
            if pinch is not None:
                # ピンチ中は1本指スクロールの候補・慣性を止める
                self._resetTouchScroll()
                self._touchScrollFlingTimer.stop()
                state = pinch.state()
                if state == Qt.GestureState.GestureStarted:
                    self._pinchStartH = self.horizontalZoom
                    self._pinchStartV = self.getZoomFactor()
                    self._pinchStartDx = None
                    self._pinchStartDy = None
                    if self._pinchPts is not None:
                        p1, p2 = self._pinchPts
                        self._pinchStartDx = p1.x() - p2.x()
                        self._pinchStartDy = p1.y() - p2.y()
                    self.longPressTimer.stop()
                    self.longPressPos = None
                elif state == Qt.GestureState.GestureUpdated:
                    self._applyPinchZoom(pinch)
                elif state in (
                    Qt.GestureState.GestureFinished,
                    Qt.GestureState.GestureCancelled,
                ):
                    self._pinchStartH = None
                    self._pinchStartV = None
                    self._pinchPts = None
                event.accept()
                return True
        return super().event(event)

    def _applyPinchZoom(self, pinch):
        """2本指の座標から横・縦のスケールを個別に算出して適用する。"""
        if self._pinchStartH is None or self._pinchStartV is None:
            return

        sx = None
        sy = None
        if self._pinchPts is not None and self._pinchStartDx is not None:
            p1, p2 = self._pinchPts
            dx = p1.x() - p2.x()
            dy = p1.y() - p2.y()
            # 指の開きが十分ある軸だけスケール対象にする（0除算・ノイズ回避）
            if abs(self._pinchStartDx) > 20:
                sx = abs(dx) / abs(self._pinchStartDx)
            if abs(self._pinchStartDy) > 20:
                sy = abs(dy) / abs(self._pinchStartDy)

        if sx is None and sy is None:
            # タッチ座標が取れない環境では一律ズームにフォールバック
            total = pinch.totalScaleFactor()
            if total and total != 1.0:
                sx = sy = total

        # デッドゾーン: 変化が小さい軸はズームしない（軸を独立させる）
        if sx is not None and abs(sx - 1.0) < 0.05:
            sx = None
        if sy is not None and abs(sy - 1.0) < 0.05:
            sy = None

        h = self._pinchStartH * (sx if sx is not None else 1.0)
        v = self._pinchStartV * (sy if sy is not None else 1.0)
        self.setZoomFactors(h, v)

    def onLongPress(self):
        # 貼り付けモード中の長押しは何もしない（誤キャンセル防止）。
        # キャンセルはモバイルのボタン / PCのEsc・右クリックで行う。
        # 長押しメニュー表示中に指を離してもタップ操作を実行しない
        self._resetTouchScroll()
        if self.longPressPos is not None and self.pasteData is None:
            self.showContextMenu(self.longPressPos, self.mapToGlobal(self.longPressPos))
        self.longPressPos = None

    def wheelEvent(self, event):
        """Ctrl+ホイールで縦ズーム、Shift+ホイールでスナップ変更"""
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return

        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoomBy(delta)
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.cycleSnap(1 if delta > 0 else -1)
        else:
            super().wheelEvent(event)

    def zoomBy(self, delta: int):
        """ホイールの上下で表示倍率を変更（ビューポート上端の位置を維持）"""
        factor = Const.ZOOM_STEP if delta > 0 else 1.0 / Const.ZOOM_STEP
        self.zoomByFactor(factor)

    def zoomByFactor(self, factor: float):
        self.setZoomFactor(self.getZoomFactor() * factor)

    def _commitZoom(self, hFactor: float, vFactor: float):
        """横・縦ズームを反映し、ビューポート上端の時刻を維持する。"""
        bar = self.scrollArea.verticalScrollBar()
        timeTop = self.getTimeFromYPoint(bar.value())

        self.horizontalZoom = hFactor
        self.laneWidth = Const.NOTE_WIDTH * hFactor
        self.pixelsPerSecond = Const.PIXELS_PER_SECOND * vFactor
        self.syncWidth()

        bar.setValue(
            max(
                bar.minimum(),
                min(bar.maximum(), round(self.getYPointFromTime(timeTop))),
            )
        )
        self.emitViewSettings()
        self.update()

    def cycleSnap(self, direction: int):
        """スナップ分割数を候補順に切り替える"""
        options = Const.SNAP_OPTIONS
        if self.snap in options:
            index = options.index(self.snap)
        else:
            index = min(range(len(options)), key=lambda i: abs(options[i] - self.snap))
        index = max(0, min(len(options) - 1, index + direction))
        self.snap = options[index]
        self.emitViewSettings()
        self.update()

    def emitViewSettings(self):
        self.viewSettingsChanged.emit(
            self.getZoomFactor(),
            self.getHorizontalZoom(),
            self.snap,
            self.laneDivision,
        )

    def getZoomFactor(self) -> float:
        return self.pixelsPerSecond / Const.PIXELS_PER_SECOND

    def getHorizontalZoom(self) -> float:
        return self.horizontalZoom

    def setHorizontalZoom(self, factor: float):
        """横方向のズーム倍率を設定（レーン幅の拡大率）。"""
        factor = max(Const.ZOOM_MIN, min(Const.ZOOM_MAX, float(factor)))
        if abs(factor - self.horizontalZoom) < 1e-6:
            return
        self._commitZoom(factor, self.getZoomFactor())

    def horizontalZoomBy(self, factor: float):
        self.setHorizontalZoom(self.horizontalZoom * factor)

    def setZoomFactors(self, hFactor: float, vFactor: float):
        """横・縦ズームを同時に設定（ピンチ用）。"""
        h = max(Const.ZOOM_MIN, min(Const.ZOOM_MAX, float(hFactor)))
        v = max(Const.ZOOM_MIN, min(Const.ZOOM_MAX, float(vFactor)))
        if abs(h - self.horizontalZoom) < 1e-6 and abs(v - self.getZoomFactor()) < 1e-6:
            return
        self._commitZoom(h, v)

    def setZoomFactor(self, factor: float):
        """コンボボックス等からズーム倍率を設定"""
        v = max(Const.ZOOM_MIN, min(Const.ZOOM_MAX, float(factor)))
        if abs(v - self.getZoomFactor()) < 1e-6:
            return
        self._commitZoom(self.horizontalZoom, v)

    def setSnapValue(self, snap: int):
        """コンボボックス等からスナップ分割数を設定"""
        self.snap = max(1, int(snap))
        self.emitViewSettings()
        self.update()

    def setLaneDivision(self, division: int):
        """コンボボックスからレーン区切り数を設定"""
        self.laneDivision = max(1, int(division))
        self.emitViewSettings()
        self.update()

    def onDurationChanged(self, duration: int):
        self.syncWidth()

    def onSourceChanged(self, url: QUrl):
        self.stopWaveformDecode()

        self.waveformPeaks = array("f")
        self.waveformPending = array("f")
        self.waveformPendingType = ""
        self.waveformMaxPeak = 0.0
        self.waveformGain = 1.0
        self.update()

        if url.isEmpty() or not url.isLocalFile():
            return

        local = url.toLocalFile()
        # WAV は QAudioDecoder がプラットフォームによって失敗する（特に iOS）ため、
        # 手動デコードを優先する。これで確実に波形が出る。
        if local.lower().endswith(".wav") and self._decodeWavWaveform(local):
            return

        # QAudioDecoder がプラットフォーム的に非対応なら QMediaPlayer へフォールバック
        try:
            supported = QtMultimedia.QAudioDecoder.isSupported()
        except BaseException:  # noqa: BLE001
            supported = False
        if not supported:
            self._startWaveformFallback(url)
            return

        decoder = QtMultimedia.QAudioDecoder(self)
        decoder.bufferReady.connect(self.onWaveformBuffer)
        decoder.finished.connect(self.onWaveformFinished)
        decoder.error.connect(self.onWaveformError)
        self.audioDecoder = decoder

        decoder.setSource(url)
        decoder.start()

    def _decodeWavWaveform(self, path: str) -> bool:
        """WAV を Python 標準ライブラリで手動デコードして波形ピーグを埋める。

        QAudioDecoder が使えない環境（iOS 等）でも波形を表示するための
        フォールバック。成功したら True、WAV として読めなければ False。
        """
        import wave

        try:
            with wave.open(path, "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                frames = wf.readframes(wf.getnframes())
        except (wave.Error, OSError, EOFError):
            return False

        if framerate <= 0 or not frames:
            return False

        if sampwidth == 1:
            typecode, scale, bias = "B", 1 / 128, 128.0
        elif sampwidth == 2:
            typecode, scale, bias = "h", 1 / 32768, 0.0
        elif sampwidth == 4:
            typecode, scale, bias = "i", 1 / 2147483648, 0.0
        else:
            return False

        samples = array(typecode)
        try:
            samples.frombytes(frames)
        except ValueError:
            return False

        channels = max(1, channels)
        frames_per_bucket = max(1, round(framerate * Const.WAVEFORM_BUCKET_SECONDS))
        samples_per_bucket = frames_per_bucket * channels
        bucket_count = len(samples) // samples_per_bucket

        peaks = array("f")
        max_peak = 0.0
        for i in range(bucket_count):
            chunk = samples[i * samples_per_bucket : (i + 1) * samples_per_bucket]
            low = min(chunk)
            high = max(chunk)
            if bias:
                peak = max(abs(low - bias), abs(high - bias)) * scale
            else:
                peak = max(abs(low), abs(high)) * scale
            peak = min(peak, 1.0)
            peaks.append(peak)
            max_peak = max(max_peak, peak)

        self.waveformPeaks = peaks
        self.waveformMaxPeak = max_peak
        if max_peak > 0:
            self.waveformGain = min(1.0 / max_peak, 8.0)
        self.waveformRedrawClock.restart()
        self.update()
        return True

    def stopWaveformDecode(self):
        if self.audioDecoder is not None:
            self.audioDecoder.stop()
            self.audioDecoder.deleteLater()
            self.audioDecoder = None

        if self._waveformPlayer is not None:
            self._waveformPlayer.stop()
            self._waveformPlayer.deleteLater()
            self._waveformPlayer = None
        if self._waveformOutput is not None:
            self._waveformOutput.deleteLater()
            self._waveformOutput = None
        if self._waveformBufferOutput is not None:
            self._waveformBufferOutput.deleteLater()
            self._waveformBufferOutput = None

    def onWaveformBuffer(self):
        decoder = self.audioDecoder

        if decoder is None or self.sender() is not decoder:
            return

        buffer = decoder.read()

        if not buffer.isValid():
            return

        self._consumeWaveformBuffer(buffer)

    def _consumeWaveformBuffer(self, buffer):
        fmt = buffer.format()

        match fmt.sampleFormat():
            case QtMultimedia.QAudioFormat.SampleFormat.Float:
                typecode, scale, bias = "f", 1.0, 0.0
            case QtMultimedia.QAudioFormat.SampleFormat.Int16:
                typecode, scale, bias = "h", 1 / 32768, 0.0
            case QtMultimedia.QAudioFormat.SampleFormat.Int32:
                typecode, scale, bias = "i", 1 / 2147483648, 0.0
            case QtMultimedia.QAudioFormat.SampleFormat.UInt8:
                typecode, scale, bias = "B", 1 / 128, 128.0
            case _:
                return

        samples = array(typecode)
        samples.frombytes(buffer.constData())

        if typecode != self.waveformPendingType:
            self.waveformPending = array(typecode)
            self.waveformPendingType = typecode
        elif len(self.waveformPending):
            samples = self.waveformPending + samples

        channels = max(1, fmt.channelCount())
        sampleRate = fmt.sampleRate()

        if sampleRate <= 0:
            return

        framesPerBucket = max(1, round(sampleRate * Const.WAVEFORM_BUCKET_SECONDS))
        samplesPerBucket = framesPerBucket * channels
        bucketCount = len(samples) // samplesPerBucket

        for i in range(bucketCount):
            chunk = samples[i * samplesPerBucket : (i + 1) * samplesPerBucket]
            low = min(chunk)
            high = max(chunk)

            if bias:
                peak = max(abs(low - bias), abs(high - bias)) * scale
            else:
                peak = max(abs(low), abs(high)) * scale

            peak = min(peak, 1.0)
            self.waveformPeaks.append(peak)
            self.waveformMaxPeak = max(self.waveformMaxPeak, peak)

        self.waveformPending = samples[bucketCount * samplesPerBucket :]

        if self.waveformRedrawClock.elapsed() >= 100:
            self.waveformRedrawClock.restart()
            self.update()

    def _startWaveformFallback(self, url: QUrl):
        """QAudioDecoder が使えない環境で波形ピーグを作る。

        まず CoreAudio (ExtAudioFile) で PCM へ高速デコードする。失敗した
        場合のみ QMediaPlayer の音声バッファから波形を作る。
        """
        from objects.audio_decode import decode_to_pcm

        pcm = None
        if not url.isEmpty() and url.isLocalFile():
            pcm = decode_to_pcm(url.toLocalFile())
        if pcm is not None:
            data, rate, channels = pcm
            self._setWaveformFromInt16(data, rate, channels)
            return

        self.stopWaveformDecode()
        player = QtMultimedia.QMediaPlayer(self)
        output = QtMultimedia.QAudioOutput(self)
        output.setVolume(0.0)  # 波形用なので音は出さない
        player.setAudioOutput(output)
        buffer_output = QtMultimedia.QAudioBufferOutput(self)
        buffer_output.audioBufferReceived.connect(self._onWaveformBufferReceived)
        player.audioBufferOutput = buffer_output
        player.errorOccurred.connect(self._onWaveformPlayerError)
        self._waveformPlayer = player
        self._waveformOutput = output
        self._waveformBufferOutput = buffer_output
        player.setSource(url)
        player.play()

    def _setWaveformFromInt16(self, data: bytes, rate: int, channels: int):
        if rate <= 0 or not data:
            return
        samples = array("h")
        samples.frombytes(data)
        channels = max(1, channels)
        frames_per_bucket = max(1, round(rate * Const.WAVEFORM_BUCKET_SECONDS))
        samples_per_bucket = frames_per_bucket * channels
        bucket_count = len(samples) // samples_per_bucket

        peaks = array("f")
        max_peak = 0.0
        for i in range(bucket_count):
            chunk = samples[i * samples_per_bucket : (i + 1) * samples_per_bucket]
            peak = max(abs(min(chunk)), abs(max(chunk))) / 32768
            peak = min(peak, 1.0)
            peaks.append(peak)
            max_peak = max(max_peak, peak)

        self.waveformPeaks = peaks
        self.waveformMaxPeak = max_peak
        if max_peak > 0:
            self.waveformGain = min(1.0 / max_peak, 8.0)
        self.waveformRedrawClock.restart()
        self.update()

    def _onWaveformBufferReceived(self, buffer):
        if not buffer.isValid():
            return
        self._consumeWaveformBuffer(buffer)

    def _onWaveformPlayerError(self, error, error_string: str):
        from etc import diagnostics

        diagnostics.log(f"[Waveform] QMediaPlayer error: {error} {error_string}\n")

    def onWaveformFinished(self):
        decoder = self.audioDecoder

        if decoder is None or self.sender() is not decoder:
            return

        if self.waveformMaxPeak > 0:
            self.waveformGain = min(1.0 / self.waveformMaxPeak, 8.0)

        self.waveformPending = array(self.waveformPendingType or "f")
        self.waveformRedrawClock.restart()
        self.update()

    def onWaveformError(self, error):
        decoder = self.audioDecoder

        if decoder is None or self.sender() is not decoder:
            return

        from etc import diagnostics

        diagnostics.log(
            f"[Waveform] QAudioDecoder failed: {error} {decoder.errorString()}\n"
        )
        # iOS / macOS の AVFoundation では mp3 等が FormatError になるため、
        # QMediaPlayer から波形を作るフォールバックへ切り替える。
        url = decoder.source()
        self._startWaveformFallback(url)

    def onChartChanged(self):
        # オフセットが変わっていれば音源側へ反映（無音付加/トリム）
        self.player.setOffset(round(self.editing.chart.offset))
        self.syncWidth()
        self.update()

    def onPlaybackStateChanged(self, state):
        # 音源の再生状態変化で位置はリセットしない（位置は音源側が保持）
        self.rawPositionMs = self.player.position()
        self.waitingForPosition = True
        self.update()

    def hasAudioSource(self) -> bool:
        # ローカルファイルに限らず、音源が設定されていれば再生対象
        return self.player.hasSource()

    def getTimelineEnd(self) -> float:
        """音源の長さと譜面の終了位置の大きい方（秒）"""
        duration = self.player.duration() / 1000.0
        chartEnd = self.getChartEndTime()
        return max(duration, chartEnd)

    def togglePlay(self):
        if self.internalPlaying:
            self.pause()
        else:
            self.play()

    def play(self):
        if self.internalPlaying:
            return
        self.internalPlaying = True

        # 末尾に居る場合は先頭に戻す
        end = self.getTimelineEnd()
        if end > 0 and self.smoothTime >= end - 0.001:
            self.smoothTime = 0.0
            self.prevNoteCheckTime = 0.0
            self.lastSeekY = None

        self.waitingForPosition = True
        self.prevNoteCheckTime = self.smoothTime
        self.tickClock.restart()

        # 音源があれば内部時間に合わせて再生を開始
        if self.hasAudioSource():
            self.player.setPosition(round(self.smoothTime * 1000))
            self.player.play()

        self.seekTimer.start()
        self.playbackStateChanged.emit(True)

    def pause(self):
        if not self.internalPlaying:
            return
        self.internalPlaying = False
        self.seekTimer.stop()

        if self.hasAudioSource():
            self.player.pause()

        self.playbackStateChanged.emit(False)
        self.update()

    def stop(self):
        """再生を停止して先頭へ戻す"""
        if self.internalPlaying:
            self.pause()
        self.seekTo(0.0)

    def syncSmoothPosition(self):
        self.rawPositionMs = self.player.position()
        self.smoothTime = self.rawPositionMs / 1000.0
        self.tickClock.restart()

    def seekTo(self, timeSec: float):
        """指定秒へシーク（音源なしでも内部クロックを更新）"""
        self.smoothTime = max(0.0, timeSec)
        self.prevNoteCheckTime = self.smoothTime
        self.waitingForPosition = True
        self.lastSeekY = None
        self.tickClock.restart()

        if self.hasAudioSource():
            self.player.setPosition(round(self.smoothTime * 1000))

        self.update()

    def stepBeat(self, direction: int):
        """現在の再生位置をスナップ1区切りぶん前/後へ移動する"""
        step = self._beatSnapStep()
        beat = self._currentBeatSafe()
        target = beat + direction * step
        # 0 より前には進めない
        target = max(0.0, target)
        try:
            self.seekTo(self.getTimeFromBeat(target))
        except ValueError:
            pass

    def stepBeatBack(self):
        self.stepBeat(-1)

    def stepBeatForward(self):
        self.stepBeat(1)

    def setPlaybackSpeed(self, speed: float):
        """タイムライン速度（再生速度）を設定する。"""
        self.playbackSpeed = max(0.25, min(2.0, float(speed)))
        self.player.setSpeed(self.playbackSpeed)
        self.update()

    def goToMeasure(self, measure: int):
        """指定小節（1始まりの通し番号）の先頭へシークする。"""
        changes = sorted(self._changes(), key=lambda c: c.beat)
        if not changes:
            return

        beat = changes[0].beat
        remaining = max(0, int(measure) - 1)
        for i, change in enumerate(changes):
            ts = change.timeSignature
            measureStep = ts.major * (4 / ts.minor)
            segEnd = changes[i + 1].beat if i + 1 < len(changes) else None

            if segEnd is None:
                beat = change.beat + remaining * measureStep
                remaining = 0
                break

            segMeasures = (segEnd - change.beat) / measureStep
            if remaining < segMeasures:
                beat = change.beat + remaining * measureStep
                remaining = 0
                break
            remaining -= segMeasures
            beat = segEnd

        try:
            self.seekTo(self.getTimeFromBeat(beat))
        except ValueError:
            pass

    def interpolateHiSpeed(self):
        """現在の再生位置のイベント→次のイベント間を、スナップ区切りで速度線形補完。

        各中間位置に speedRate を線形補間した Change を挿入する（BPM/拍子は
        始点イベントの値を踏襲）。MMWのハイスピード補完の簡易版。
        """
        changes = self._changes()
        ordered = sorted(changes, key=lambda c: c.beat)
        if len(ordered) < 2:
            return

        beat = self._currentBeatSafe()
        active = ordered[0]
        for change in ordered:
            if change.beat <= beat + 1e-9:
                active = change
            else:
                break

        idx = ordered.index(active)
        if idx + 1 >= len(ordered):
            return  # 次のイベントが無い

        nxt = ordered[idx + 1]
        span = nxt.beat - active.beat
        if span <= 1e-6:
            return

        step = self._beatSnapStep()
        if step <= 1e-6:
            return

        newChanges: list[Change] = []
        k = 1
        while True:
            t = active.beat + k * step
            if t >= nxt.beat - 1e-6:
                break
            ratio = (t - active.beat) / span
            speed = active.speedRate + (nxt.speedRate - active.speedRate) * ratio
            newChanges.append(
                Change(
                    beat=t,
                    bpm=active.bpm,
                    timeSignature=FixedInteger(
                        major=active.timeSignature.major,
                        minor=active.timeSignature.minor,
                    ),
                    speedRate=speed,
                )
            )
            k += 1

        if not newChanges:
            return

        changes.extend(newChanges)
        changes.sort(key=lambda c: c.beat)
        self.onChartChanged()

    def updateSeek(self):
        elapsed = self.tickClock.restart() / 1000.0

        # 音源が再生中は「出力済み時間」を主時計にする（サンプル正確で
        # ドリフトしない）。音源が無い/停止時は内部クロックで前進させる。
        if self.player.isPlaying():
            self.smoothTime = self.player.position() / 1000.0
        else:
            self.smoothTime += elapsed

        snapped = False

        # タイムライン末尾で停止
        end = self.getTimelineEnd()
        if end > 0 and self.smoothTime >= end:
            self.smoothTime = end
            self.pause()

        y = round(self.getYPointFromTime(self.smoothTime))

        # 三角マーカー（高さ±6）も再描画されるよう余白を広めに取る
        margin = 8
        if self.lastSeekY is not None:
            top = min(self.lastSeekY, y) - margin
            bottom = max(self.lastSeekY, y) + margin

            self.update(
                0,
                top,
                self.width(),
                bottom - top,
            )
        else:
            self.update(0, y - margin, self.width(), margin * 2)

        self.lastSeekY = y
        self.followSeek(y)
        self.playNotesCrossed(snapped)

    def playNotesCrossed(self, snapped: bool):
        """再生中に再生位置がノーツを通過したらタップ音を鳴らす"""
        cur = self.smoothTime
        prev = self.prevNoteCheckTime
        self.prevNoteCheckTime = cur

        if snapped or not self.internalPlaying:
            return

        # 前方への通常進行のみ（シークジャンプや巻き戻しは除外）
        if cur <= prev or cur - prev > 0.5:
            return

        try:
            activeLayerId = self.editing.activeLayerId
            for note in self.editing.chart.notes:
                if note.layer != activeLayerId:
                    continue
                noteTime = self.getTimeFromBeat(note.beat)
                if prev < noteTime <= cur:
                    self.noteTap.play()
                    break
        except ValueError:
            pass

    def followSeek(self, y: float):
        bar = self.scrollArea.verticalScrollBar()

        # ユーザーがスクロールバーを操作している間は邪魔しない
        if bar.isSliderDown():
            return

        viewportHeight = self.scrollArea.viewport().height()
        target = round(y - viewportHeight * Const.PLAYHEAD_VIEWPORT_RATIO)
        target = max(bar.minimum(), min(bar.maximum(), target))

        if bar.value() != target:
            bar.setValue(target)

    def mousePressEvent(self, event: QMouseEvent):
        if Const.DEBUG_HITBOX:
            print(
                f"[DEBUG] mousePressEvent: pos={event.pos()}, mode={self.editing.editMode}"
            )

        # 長押しでコンテキストメニュー（タッチ/ペン向け、マウスでも可）
        if event.button() == Qt.MouseButton.LeftButton:
            self.longPressPos = event.pos()
            self.longPressTimer.start()

        # 右クリックはコンテキストメニュー（contextMenuEvent）に任せる
        if event.button() == Qt.MouseButton.RightButton:
            # 貼り付けモード中は右クリックでキャンセル
            if self.pasteData is not None:
                self.cancelPaste()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        # 貼り付けモード中の左プレス: 位置決めドラッグを開始（確定は離した時）
        if self.pasteData is not None:
            # 長押し（>500ms, 静止）でキャンセルできるようタイマーは残す
            self.pasteDragging = True
            self._updatePasteOffset(
                event.pos(),
                self.forceNoSnap
                or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier),
            )
            return

        # 押下状態をリセット
        self.dragMoved = False
        self.pressNoteId = None
        self.pressConvertFlick = False

        modifiers = event.modifiers()
        noSnap = self.forceNoSnap or bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        # knotハンドルのクリック判定（SELECTモードのみ）
        if self.editing.editMode == EditMode.SELECT:
            for idx, rect in self.knotRects:
                if rect.contains(event.pos()):
                    self.draggingKnotIndex = idx
                    self.editing.selectedKnotIndex = idx
                    self.skyKnotsChanged.emit()
                    return

        # イベント矩形のクリック判定（SELECTモードのみ）
        if self.editing.editMode == EditMode.SELECT:
            for idx, rect in self.eventRects:
                if rect.contains(event.pos()):
                    self.editGlobalChange(idx)
                    return

        # ノーツ矩形のクリック判定（全モード共通）
        clickedNoteId = None
        hitMargin = 8  # 判定領域を広げる（px）
        hitIds: list[int] = []
        for id, rect in self.noteRects:
            hitRect = rect.adjusted(
                -hitMargin, -Const.NOTE_HEIGHT, hitMargin, Const.NOTE_HEIGHT
            )
            if hitRect.contains(event.pos()):
                hitIds.append(id)
        if len(hitIds) > 1:
            # 重なったノーツはポップアップで選択（ノーツセレクター）
            picked = self._showNoteSelector(event.pos(), hitIds)
            if picked is None:
                return
            clickedNoteId = picked
        elif hitIds:
            clickedNoteId = hitIds[0]

        if clickedNoteId is not None:
            clickedNote = next(
                (n for n in self.editing.chart.notes if n.id == clickedNoteId), None
            )
            if clickedNote:
                rect = next(r for i, r in self.noteRects if i == clickedNoteId)
                edgeThreshold = 5
                nearLeft = abs(event.pos().x() - rect.left()) <= edgeThreshold
                nearRight = abs(event.pos().x() - rect.right()) <= edgeThreshold

                # 端を掴んだらリサイズ（全モード）
                if nearLeft or nearRight:
                    self.startResize(
                        clickedNoteId,
                        "left" if nearLeft else "right",
                        rect,
                        event.pos(),
                    )
                    self.update()
                    return

                # 本体を掴んだら選択＆ドラッグ（全モード）
                if modifiers & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.ShiftModifier
                ):
                    if clickedNote not in self.editing.selectedNotes:
                        self.editing.selectedNotes.append(clickedNote)
                else:
                    self.editing.selectedNotes = [clickedNote]

                self.noteSelectionChanged.emit()

                self.pressNoteId = clickedNoteId
                # FLICKモードでトレースノーツ: クリック(無ドラッグ)でフリック化する候補
                if (
                    self.editing.editMode == EditMode.FLICK_NOTE
                    and clickedNote.flag == NoteFlag.trace
                    and clickedNote.flickType == FlickType.none
                ):
                    self.pressConvertFlick = True

                self.startDrag(clickedNoteId, event.pos())
                self.update()
            return

        # ノーツが無い → モード別の処理
        if self.editing.editMode == EditMode.SELECT:
            # モバイル: 何も選択していないときは空白ドラッグでスクロール。
            # 選択中は従来通りラバーバンド選択を優先する。
            if self.touchScrollEnabled and not self.editing.selectedNotes:
                self._beginTouchScroll(event, noSnap)
                return
            # 空白クリック: 選択解除＋ドラッグ選択の開始（クリックならシーク）
            self.editing.selectedNotes.clear()
            self.noteSelectionChanged.emit()
            self.rubberStart = event.pos()
            self.rubberRect = None
            self.update()
        elif self.touchScrollEnabled:
            # モバイル: 空白ドラッグはスクロール、動かさず離したら配置/シーク
            self._beginTouchScroll(event, noSnap)
        else:
            self._handleEmptyPress(event.pos(), noSnap)

    def _handleEmptyPress(self, pos: QPoint, noSnap: bool = False):
        """ノーツの無い位置のタップ操作（モード別）"""
        mode = self.editing.editMode

        if mode == EditMode.SELECT:
            # 空白タップ: 選択解除＋シーク
            self.editing.selectedNotes.clear()
            self.noteSelectionChanged.emit()
            self.seekTo(self.getTimeFromYPoint(pos.y()))
            self.update()
        elif mode == EditMode.TAP_NOTE:
            self.placeNoteWithResize(pos, NoteFlag.none, FlickType.none, noSnap)
        elif mode == EditMode.TRACE_NOTE:
            self.placeNoteWithResize(pos, NoteFlag.trace, FlickType.none, noSnap)
        elif mode == EditMode.FLICK_NOTE:
            self.placeNoteWithResize(pos, NoteFlag.none, FlickType.up, noSnap)
        elif mode == EditMode.SKY_NOTE:
            self.placeSkyNote(pos, noSnap)
        elif mode == EditMode.EVENT:
            lane = math.floor(self.getLaneFromXPoint(pos.x()))

            if self._minLane() <= lane <= self._maxLane():
                beat = self.snapBeat(self.getBeatFromYPoint(pos.y()))

                # 既に同じ位置にイベントがあるか確認
                existing = next(
                    (c for c in self._changes() if abs(c.beat - beat) < 0.001),
                    None,
                )
                if existing:
                    self.editGlobalChangeAtBeat(beat)
                else:
                    self.placeEvent(beat)

                self.update()
        elif mode == EditMode.LONG_NOTE:
            noteWidth = 4.0
            lane = self.laneFromPos(pos, noteWidth, noSnap)

            if self._minLane() <= lane <= self._maxLane():
                beat = self.getBeatFromYPoint(pos.y())
                beat = beat if noSnap else self.snapBeat(beat)

                if not hasattr(self, "_longNoteStartBeat"):
                    # 最初のクリック：開始位置を記録
                    self._longNoteStartBeat = beat
                    self._longNoteStartLane = lane
                else:
                    # 2回目のクリック：終了位置でロングノーツ確定
                    endBeat = beat
                    endLane = lane
                    startBeat = self._longNoteStartBeat
                    startLane = self._longNoteStartLane

                    if abs(endBeat - startBeat) > 0.001:
                        self.placeLongNote(startBeat, endBeat, startLane, endLane)

                    delattr(self, "_longNoteStartBeat")
                    delattr(self, "_longNoteStartLane")

                self.update()
        elif mode == EditMode.LONG_NOTE_CONNECTOR:
            # ロングノーツの台形クリックで支点（コネクター）を追加
            self.addLongNoteConnector(pos, noSnap)
            self.update()

    def _beginTouchScroll(self, event: QMouseEvent, noSnap: bool):
        """モバイル: 空白押下を保留し、ドラッグでスクロール／タップで操作する。"""
        self._touchScrollFlingTimer.stop()
        self._touchScrollPressGlobal = event.globalPosition().toPoint()
        self._touchScrollStartV = self.scrollArea.verticalScrollBar().value()
        self._touchScrollStartH = self.scrollArea.horizontalScrollBar().value()
        self._touchScrollActive = False
        self._touchScrollLastGlobal = self._touchScrollPressGlobal
        self._touchScrollLastTime = 0
        self._touchScrollVelX = 0.0
        self._touchScrollVelY = 0.0
        self._touchScrollClock.start()
        # 動かさず離した場合だけ、通常のタップ操作を実行する
        self._touchScrollPending = lambda pos: self._handleEmptyPress(pos, noSnap)

    def _resetTouchScroll(self):
        self._touchScrollPressGlobal = None
        self._touchScrollPending = None
        self._touchScrollActive = False

    def _touchScrollFlingStep(self):
        """指を離した後の慣性スクロール。"""
        self._touchScrollVelX *= 0.92
        self._touchScrollVelY *= 0.92
        if abs(self._touchScrollVelX) < 0.02 and abs(self._touchScrollVelY) < 0.02:
            self._touchScrollFlingTimer.stop()
            return

        if abs(self._touchScrollVelY) >= 0.02:
            bar = self.scrollArea.verticalScrollBar()
            bar.setValue(bar.value() - round(self._touchScrollVelY * 16))
        if abs(self._touchScrollVelX) >= 0.02:
            bar = self.scrollArea.horizontalScrollBar()
            bar.setValue(bar.value() - round(self._touchScrollVelX * 16))

    def laneFromPos(
        self, pos: QPoint | QMouseEvent, noteWidth: float = 4.0, noSnap: bool = False
    ) -> float:
        """カーソル位置をノーツの中心に置くためのレーンを求める"""
        rawLane = self.getLaneFromXPoint(pos.x()) - noteWidth / 2
        lane = rawLane if noSnap else self.snapLane(rawLane)
        maxLane = Const.LANE_COUNT + self._laneExtension() - noteWidth
        return max(self._minLane(), min(maxLane, lane))

    def placeNoteWithResize(
        self,
        pos: QPoint | QMouseEvent,
        flag: NoteFlag,
        flick: FlickType,
        noSnap: bool = False,
    ):
        """ノーツを配置し、そのままドラッグで幅を変更できるよう右エッジを掴む"""
        if isinstance(pos, QMouseEvent):
            pos = pos.pos()
        noteWidth = 4.0
        lane = self.laneFromPos(pos, noteWidth, noSnap)

        beat = self.getBeatFromYPoint(pos.y())
        beat = beat if noSnap else self.snapBeat(beat)

        newId = self.editing.nextNoteId
        self.editing.pushAction(
            NoteAction(
                type="note_place",
                data=Note(
                    id=newId,
                    beat=beat,
                    lane=lane,
                    width=4.0,
                    curveType=CurveType.linear,
                    flickType=flick,
                    flag=flag,
                    layer=self.editing.activeLayerId,
                    skyNote=0,
                ),
            )
        )
        self.editing.nextNoteId += 1

        # 右エッジを掴んだ状態にして、ドラッグで幅変更可能にする
        self.startResize(newId, "right", QRect(), pos)
        self.update()

    def placeSkyNote(self, pos: QPoint | QMouseEvent, noSnap: bool = False):
        """スカイノーツを配置（ノーツと同一idのSkyNoteも作成）"""
        if isinstance(pos, QMouseEvent):
            pos = pos.pos()
        noteWidth = 4.0
        lane = self.laneFromPos(pos, noteWidth, noSnap)

        beat = self.getBeatFromYPoint(pos.y())
        beat = beat if noSnap else self.snapBeat(beat)

        newId = self.editing.nextNoteId

        # 浮動点は初期1つ（ノーツの中央＝カーソル位置）
        floatings = [
            SkyNoteFloating(beat=beat, lane=lane + noteWidth / 2, positionY=0.0)
        ]
        skyNote = SkyNote(id=newId, floatings=floatings)

        note = Note(
            id=newId,
            beat=beat,
            lane=lane,
            width=4.0,
            curveType=CurveType.linear,
            flickType=FlickType.none,
            flag=NoteFlag.none,
            layer=self.editing.activeLayerId,
            skyNote=newId,  # ノーツidとスカイノーツidを一致させる
        )

        self.editing.pushAction(
            NoteAction(type="note_place", data=note, skyNote=skyNote)
        )
        self.editing.nextNoteId += 1
        self.update()

    def _buildSkyNote(self, note: Note) -> SkyNote:
        """ノーツ用のSkyNoteを作成（初期knotはノーツ群の中央）

        スカイノーツは常にアンカーノーツ（通常ノーツは自身、ロングノーツは
        始点）のidで識別する。
        """
        anchorBeat, anchorLane = self._skyAnchor(note)
        anchor = self._skyAnchorNote(note)

        return SkyNote(
            id=anchor.id,
            floatings=[
                SkyNoteFloating(beat=anchorBeat, lane=anchorLane, positionY=0.0)
            ],
        )

    def _longNoteContaining(self, note: Note) -> LongNote | None:
        """noteが属するロングノーツを返す（steps所属で判定）"""
        return next(
            (ln for ln in self.editing.chart.longNotes if note.id in ln.steps),
            None,
        )

    def _isSkyNote(self, note: Note) -> bool:
        return self.editing.skyNoteOf(note) is not None

    def _longNoteOf(self, note: Note) -> LongNote | None:
        # スカイノーツはロングノーツ本体に紐づくため、どのステップを選択して
        # いても（始点・終点・コネクター）所属するロングノーツを返す
        return self._longNoteContaining(note)

    @staticmethod
    def _swapNoteGeometry(a: Note, b: Note):
        """2ノーツの beat/lane/width を入れ替える（曲線種別はそのまま）。"""
        a.beat, b.beat = b.beat, a.beat
        a.lane, b.lane = b.lane, a.lane
        a.width, b.width = b.width, a.width

    def _ensureLongNoteStepsInRange(self, longNote: LongNote) -> bool:
        """中継点が常に始点〜終点の間に収まるよう補正する（MMW4CC相当）。

        始点が終点より後ろに来た場合は始点と終点を、始点が最初の中継点より
        後ろに来た場合は始点と最初の中継点を、終点が最後の中継点より前に
        来た場合は終点と最後の中継点を入れ替える。入れ替えたら True。
        """
        steps = longNote.steps
        if len(steps) < 2:
            return False
        byId = {n.id: n for n in self.editing.chart.notes}
        startId, endId = steps[0], steps[-1]
        start = byId.get(startId)
        end = byId.get(endId)
        if start is None or end is None:
            return False

        changed = False
        midIds = steps[1:-1]

        # 1) 始点が終点より後ろに来たら始点と終点を入れ替える
        if start.beat > end.beat:
            self._swapNoteGeometry(start, end)
            changed = True

        # 2) 中間点（コネクター）を beat 順に整列する
        midIds.sort(key=lambda i: byId[i].beat)

        # 3) 始点が最初の中継点より後ろ／終点が最後の中継点より前なら入れ替える
        if midIds:
            firstMid = byId[midIds[0]]
            if start.beat > firstMid.beat:
                self._swapNoteGeometry(start, firstMid)
                changed = True
                midIds.sort(key=lambda i: byId[i].beat)
            lastMid = byId[midIds[-1]]
            if end.beat < lastMid.beat:
                self._swapNoteGeometry(end, lastMid)
                changed = True
                midIds.sort(key=lambda i: byId[i].beat)

        # 始点・中間点・終点の順で steps を再構成する
        longNote.steps[:] = [startId] + midIds + [endId]
        return changed

    def _correctLongNoteStepsAfterDrag(self):
        """ドラッグ終了後、影響を受けたロングノーツのステップ範囲を補正する。"""
        changed = False
        for longNote in self.editing.chart.longNotes:
            if any(stepId in self.draggingNoteIds for stepId in longNote.steps) and (
                self._ensureLongNoteStepsInRange(longNote)
            ):
                changed = True
        if changed:
            self.editing.chart.notes.sort(key=lambda n: n.beat)

    def _clampSkyKnotsAfterDrag(self):
        """アンカーノーツのドラッグで本体がknotより前に来たらknotをクランプする。"""
        seen: set[int] = set()
        changed = False
        for note in self.editing.chart.notes:
            if note.id not in self.draggingNoteIds:
                continue
            skyNote = self.editing.skyNoteOf(note)
            if skyNote is None or skyNote.id in seen:
                continue
            seen.add(skyNote.id)
            backBeat = self._skyBodyBackBeat(note)
            noteChanged = False
            for floating in skyNote.floatings:
                if floating.beat > backBeat:
                    floating.beat = backBeat
                    noteChanged = True
            if noteChanged:
                skyNote.floatings.sort(key=lambda f: f.beat)
                changed = True
        if changed:
            self.skyKnotsChanged.emit()

    def attachSkyNoteToSelection(self):
        """選択ノーツにスカイノーツを付ける（通常/ロングで同じ規則）"""
        for note in list(self.editing.selectedNotes):
            # ロングノーツは本体にスカイノーツが付くため、note.skyNote ではなく
            # 所属ロングノーツの状態で判定する
            if self._isSkyNote(note):
                continue
            skyNote = self._buildSkyNote(note)
            longNote = self._longNoteOf(note)
            self.editing.pushAction(
                SkyNoteAction(
                    type="sky_place", data=skyNote, note=note, longNote=longNote
                )
            )
        self.noteSelectionChanged.emit()
        self.skyKnotsChanged.emit()
        self.update()

    def detachSkyNoteFromSelection(self):
        """選択ノーツからスカイノーツを外す（通常/ロングで同じ規則）"""
        for note in list(self.editing.selectedNotes):
            skyNote = self.editing.skyNoteOf(note)
            if skyNote is None:
                continue
            longNote = self._longNoteOf(note)
            self.editing.pushAction(
                SkyNoteAction(
                    type="sky_remove", data=skyNote, note=note, longNote=longNote
                )
            )
        self.noteSelectionChanged.emit()
        self.skyKnotsChanged.emit()
        self.update()

    def _currentBeatSafe(self) -> float:
        try:
            return self.getBeatFromTime(self.smoothTime)
        except ValueError:
            return 0.0

    def _beatSnapStep(self) -> float:
        """現在のスナップ設定での1区切りの拍数"""
        changes = sorted(self._changes(), key=lambda c: c.beat)
        beat = self._currentBeatSafe()
        active = changes[0] if changes else None
        for change in changes:
            if change.beat <= beat + 1e-9:
                active = change
            else:
                break
        if active is None:
            return 1.0 / max(1, self.snap)
        beatStep = 4 / active.timeSignature.minor  # 1拍の長さ
        measureStep = active.timeSignature.major * beatStep  # 1小節の長さ
        return measureStep / max(1, self.snap)

    def _skyAnchorNote(self, note: Note) -> Note:
        """スカイノーツのアンカーノーツ（通常は自身、ロングは始点）"""
        longNote = self._longNoteContaining(note)
        if longNote is not None and longNote.steps:
            return next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[0]),
                note,
            )
        return note

    def _skyAnchor(self, note: Note) -> tuple[float, float]:
        """スカイノーツの基準位置(beat, lane)＝ノーツ（群）の中央"""
        longNote = self._longNoteContaining(note)
        if longNote is not None and len(longNote.steps) >= 2:
            start = next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[0]),
                None,
            )
            end = next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[-1]),
                None,
            )
            if start is not None and end is not None:
                startLane = start.lane + start.width / 2
                endLane = end.lane + end.width / 2
                return (start.beat + end.beat) / 2, (startLane + endLane) / 2
        anchor = self._skyAnchorNote(note)
        return anchor.beat, anchor.lane + anchor.width / 2

    def _skyBodyBackBeat(self, note: Note) -> float:
        """スカイノーツの本体最後端のbeat（knotはこれより後ろに置けない）。

        通常ノーツは自身のbeat、ロングノーツは終点のbeatが上限になる。
        """
        longNote = self._longNoteContaining(note)
        if longNote is not None and len(longNote.steps) >= 2:
            end = next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[-1]),
                None,
            )
            if end is not None:
                return end.beat
        return note.beat

    def addKnot(self):
        """選択スカイノーツにknotを追加（中央レーン・次のビートスナップ位置）"""
        note, skyNote = self.editing.selectedSkyNote()
        if skyNote is None:
            return

        anchorBeat, anchorLane = self._skyAnchor(note)
        step = self._beatSnapStep()
        # knotは本体最後端より後ろ（大きいbeat）には置けない
        backBeat = self._skyBodyBackBeat(note)

        if skyNote.floatings:
            # 既存のどのknotとも被らない「次のスナップ位置」へ進める
            beat = max(f.beat for f in skyNote.floatings) + step
            beat = self.snapBeat(beat)
            beat = min(beat, backBeat)
            # 上限クランプ後に既存knotと被る位置なら追加しない
            if any(abs(f.beat - beat) < 1e-6 for f in skyNote.floatings):
                return
        else:
            beat = self.snapBeat(anchorBeat)
            beat = min(beat, backBeat)

        lane = max(self._minLane(), min(self._maxLane(), anchorLane))
        skyNote.floatings.append(SkyNoteFloating(beat=beat, lane=lane, positionY=0.0))
        skyNote.floatings.sort(key=lambda f: f.beat)
        self.editing.selectedKnotIndex = next(
            (
                i
                for i, f in enumerate(skyNote.floatings)
                if abs(f.beat - beat) < 1e-6 and abs(f.lane - lane) < 1e-6
            ),
            len(skyNote.floatings) - 1,
        )
        self.skyKnotsChanged.emit()
        self.update()

    def removeKnot(self, index: int):
        """選択スカイノーツのknotを削除（最低1点は残す）"""
        _note, skyNote = self.editing.selectedSkyNote()
        if skyNote is None or len(skyNote.floatings) <= 1:
            return
        if 0 <= index < len(skyNote.floatings):
            skyNote.floatings.pop(index)
            if self.editing.selectedKnotIndex is not None:
                if self.editing.selectedKnotIndex >= len(skyNote.floatings):
                    self.editing.selectedKnotIndex = len(skyNote.floatings) - 1
                elif self.editing.selectedKnotIndex > index:
                    self.editing.selectedKnotIndex -= 1
        self.skyKnotsChanged.emit()
        self.update()

    def removeSelectedKnot(self):
        idx = self.editing.selectedKnotIndex
        if idx is not None:
            self.removeKnot(idx)

    def setSkyKnotCurve(
        self,
        index: int,
        laneCurve: CurveType | None,
        positionCurve: CurveType | None,
    ):
        """選択スカイノーツのknotの補間曲線を更新（lane/Y 個別、None=自動）"""
        _note, skyNote = self.editing.selectedSkyNote()
        if skyNote is None or not (0 <= index < len(skyNote.floatings)):
            return
        floating = skyNote.floatings[index]
        floating.laneCurveType = laneCurve
        floating.positionYCurveType = positionCurve
        self.skyKnotsChanged.emit()
        self.update()

    def drawRubber(self, painter: QPainter):
        if self.rubberRect is None:
            return
        painter.save()
        painter.setPen(QPen(QColor("#4af"), 1, Qt.PenStyle.DashLine))
        painter.setBrush(QColor(74, 170, 255, 60))
        painter.drawRect(self.rubberRect)
        painter.restore()

    def drawSkyCurve(self, painter: QPainter):
        """選択スカイノーツの lane カーブを曲線として描画（拍→lane）"""
        _note, skyNote = self.editing.selectedSkyNote()
        if skyNote is None or len(skyNote.floatings) < 2:
            return

        ordered = sorted(skyNote.floatings, key=lambda f: f.beat)
        path = QPainterPath()
        first = True
        for a, b in itertools.pairwise(ordered):
            if b.beat == a.beat:
                continue
            easeFunc = self._getEaseFunction(a.laneCurveType or CurveType.linear)
            # セグメントを分割して曲線を近似（拍方向は等間隔）
            steps = 24
            for i in range(steps + 1):
                t = i / steps
                lane = a.lane + (b.lane - a.lane) * easeFunc(t)
                beat = a.beat + (b.beat - a.beat) * t
                x = self.getXPointFromLane(lane)
                y = self.getYPointFromBeat(beat)
                if first:
                    path.moveTo(x, y)
                    first = False
                else:
                    path.lineTo(x, y)

        if first:
            return

        painter.save()
        painter.setPen(QPen(QColor("#0ff"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.restore()

    def drawKnotHandles(self, painter: QPainter):
        """選択スカイノーツのknotをハンドルとして描画"""
        self.knotRects.clear()
        note, skyNote = self.editing.selectedSkyNote()
        if skyNote is None or note is None:
            return
        size = 8
        # knot同士をbeat順で線で繋ぐ
        ordered = sorted(skyNote.floatings, key=lambda f: f.beat)
        if len(ordered) >= 2:
            painter.setPen(QPen(QColor("#0ff"), 1, Qt.PenStyle.DashLine))
            path = QPainterPath()
            first = True
            for f in ordered:
                px = self.getXPointFromLane(f.lane)
                py = self.getYPointFromBeat(f.beat)
                if first:
                    path.moveTo(px, py)
                    first = False
                else:
                    path.lineTo(px, py)
            painter.drawPath(path)

        for i, f in enumerate(skyNote.floatings):
            x = round(self.getXPointFromLane(f.lane))
            y = round(self.getYPointFromBeat(f.beat))
            rect = QRect(x - size // 2, y - size // 2, size, size)
            self.knotRects.append((i, rect))
            painter.setPen(QPen(QColor("#0ff"), 1))
            painter.setBrush(QColor(0, 255, 255, 120))
            painter.drawRect(rect)

    def startDrag(self, noteId: int, pos: QPoint):
        """ドラッグ開始"""
        # 対象ノーツを取得
        note = next((n for n in self.editing.chart.notes if n.id == noteId), None)
        if note is None:
            return

        # 現在選択中のノーツをドラッグ対象にする（クリックしたノーツが選択に含まれている前提）
        self.draggingNoteIds = {n.id for n in self.editing.selectedNotes}

        self.dragStartPos = pos
        self.dragStartBeats = {n.id: n.beat for n in self.editing.selectedNotes}
        self.dragStartLanes = {n.id: n.lane for n in self.editing.selectedNotes}

    def startResize(self, noteId: int, edge: str, rect: QRect, mousePos: QPoint):
        """リサイズ開始"""
        note = next((n for n in self.editing.chart.notes if n.id == noteId), None)
        if note is None:
            return

        self.resizingNoteId = noteId
        self.resizeEdge = edge  # 'left' or 'right'
        self.resizeStartWidth = note.width
        self.resizeStartLane = note.lane
        self.resizeStartX = mousePos.x()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        if Const.DEBUG_HITBOX:
            print(
                f"[DEBUG] mouseMoveEvent: pos={event.pos()}, resizing={self.resizingNoteId}, edge={self.resizeEdge}, dragging={self.draggingNoteIds}"
            )

        # 長押し中に動いたらキャンセル
        if (
            self.longPressPos is not None
            and (event.pos() - self.longPressPos).manhattanLength() > 10
        ):
            self.longPressTimer.stop()
            self.longPressPos = None

        # モバイル: 空白ドラッグのスクロール
        if self._touchScrollPressGlobal is not None:
            globalPos = event.globalPosition().toPoint()
            if not self._touchScrollActive:
                delta = globalPos - self._touchScrollPressGlobal
                if (
                    abs(delta.x()) < self._touchScrollThreshold
                    and abs(delta.y()) < self._touchScrollThreshold
                ):
                    return
                # しきい値を超えたらタップ操作をキャンセルしてスクロール開始
                self._touchScrollActive = True
                self._touchScrollPending = None
                self.longPressTimer.stop()
                self.longPressPos = None
                self.clearHoverPreview()

            now = self._touchScrollClock.elapsed()
            dt = now - self._touchScrollLastTime
            if dt >= 8:
                dx = globalPos.x() - self._touchScrollLastGlobal.x()
                dy = globalPos.y() - self._touchScrollLastGlobal.y()
                self._touchScrollVelX = 0.6 * self._touchScrollVelX + 0.4 * dx / dt
                self._touchScrollVelY = 0.6 * self._touchScrollVelY + 0.4 * dy / dt
                self._touchScrollLastGlobal = globalPos
                self._touchScrollLastTime = now

            delta = globalPos - self._touchScrollPressGlobal
            vbar = self.scrollArea.verticalScrollBar()
            hbar = self.scrollArea.horizontalScrollBar()
            vbar.setValue(self._touchScrollStartV - delta.y())
            hbar.setValue(self._touchScrollStartH - delta.x())
            return

        # knotのドラッグ（beat=縦, lane=横）
        if self.draggingKnotIndex is not None:
            note, skyNote = self.editing.selectedSkyNote()
            if skyNote is None or not (
                0 <= self.draggingKnotIndex < len(skyNote.floatings)
            ):
                self.draggingKnotIndex = None
            else:
                knot = skyNote.floatings[self.draggingKnotIndex]
                noSnap = self.forceNoSnap or bool(
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                )
                rawBeat = self.getBeatFromYPoint(event.pos().y())
                knot.beat = rawBeat if noSnap else self.snapBeat(rawBeat)
                # knotは本体最後端より後ろ（大きいbeat）には置けない
                backBeat = self._skyBodyBackBeat(note)
                knot.beat = min(knot.beat, backBeat)
                rawLane = self.getLaneFromXPoint(event.pos().x())
                lane = rawLane if noSnap else self.snapLane(rawLane)
                knot.lane = max(self._minLane(), min(self._maxLane(), lane))
                self.skyKnotsChanged.emit()
                self.update()
                return

        # ドラッグ選択（ラバーバンド）
        if self.rubberStart is not None:
            self.rubberRect = QRect(self.rubberStart, event.pos()).normalized()
            # 自動パハン用にビューポート座標を保存（スクロールで不変の基準）
            bar = self.scrollArea.verticalScrollBar()
            self.autoPanViewportPos = QPoint(
                event.pos().x(), event.pos().y() - bar.value()
            )
            if not self.autoPanTimer.isActive():
                self.autoPanTimer.start()
            self.update()
            return

        # リサイズ処理（全モード）
        if self.resizingNoteId is not None and self.resizeEdge is not None:
            note = next(
                (n for n in self.editing.chart.notes if n.id == self.resizingNoteId),
                None,
            )
            if note is None:
                self.cancelResize()
                return

            # マウス位置から新しい幅を計算
            currentX = event.pos().x()
            deltaX = currentX - self.resizeStartX
            noSnap = self.forceNoSnap or bool(
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            )

            if self.resizeEdge == "left":
                # 左端を動かす: lane変更 + width変更（元の位置を基準に計算）
                newX = self.resizeStartX + deltaX
                rawLane = self.getLaneFromXPoint(newX)
                newLane = rawLane if noSnap else self.snapLane(rawLane)
                newLane = max(self._minLane(), min(self._maxLane(), newLane))
                widthChange = self.resizeStartLane - newLane
                newWidth = self.resizeStartWidth + widthChange
                if Const.DEBUG_HITBOX:
                    print(
                        f"[DEBUG] LEFT resize: newX={newX}, newLane={newLane}, startLane={self.resizeStartLane}, widthChange={widthChange}, newWidth={newWidth}"
                    )
                if newWidth >= 1:
                    note.lane = newLane
                    note.width = newWidth
            else:  # 'right'
                # 右端を動かす: widthのみ変更
                newRightX = self.resizeStartX + deltaX
                rawRightLane = self.getLaneFromXPoint(newRightX)
                newRightLane = rawRightLane if noSnap else self.snapLane(rawRightLane)
                newRightLane = max(
                    note.lane,
                    min(Const.LANE_COUNT + self._laneExtension(), newRightLane),
                )
                newWidth = newRightLane - note.lane
                if Const.DEBUG_HITBOX:
                    print(
                        f"[DEBUG] RIGHT resize: newRightX={newRightX}, newRightLane={newRightLane}, newWidth={newWidth}"
                    )
                if newWidth >= 1:
                    note.width = newWidth

            self.update()
            return

        # 貼り付けモード: カーソル位置に合わせてオフセット更新
        if self.pasteData is not None:
            self._updatePasteOffset(
                event.pos(),
                self.forceNoSnap
                or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier),
            )
            return

        # リサイズ/ドラッグしていない場合はホバープレビュー更新＆カーソル変更
        if self.resizingNoteId is None and (
            not self.draggingNoteIds or self.dragStartPos is None
        ):
            self.updateHoverPreview(event.pos(), event.modifiers())
            self.updateCursor(event.pos())
            return

        # 通常のドラッグ処理（全モード）
        if self.draggingNoteIds and self.dragStartPos is not None:
            # クリックとドラッグを区別する小さな閾値
            if not self.dragMoved:
                dx = event.pos().x() - self.dragStartPos.x()
                dy = event.pos().y() - self.dragStartPos.y()
                if abs(dx) < 3 and abs(dy) < 3:
                    return
                self.dragMoved = True

            # Y方向の移動 → beat変更
            deltaBeat = self.getBeatFromYPoint(
                event.pos().y()
            ) - self.getBeatFromYPoint(self.dragStartPos.y())

            # X方向の移動 → lane変更
            deltaLane = self.getLaneFromXPoint(
                event.pos().x()
            ) - self.getLaneFromXPoint(self.dragStartPos.x())

            # 基準ノーツ（最小ID）をグリッドに吸着させ、その差分を全ノーツへ適用
            refId = min(self.draggingNoteIds)
            if self.forceNoSnap or (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            ):
                # Shift押下（またはタッチのスナップ無視）はスナップ無視
                snappedDeltaBeat = deltaBeat
                snappedDeltaLane = deltaLane
            else:
                refNewBeat = self.dragStartBeats[refId] + deltaBeat
                snappedDeltaBeat = (
                    self.snapBeat(refNewBeat) - self.dragStartBeats[refId]
                )
                refNewLane = self.dragStartLanes[refId] + deltaLane
                snappedDeltaLane = (
                    self.snapLane(refNewLane) - self.dragStartLanes[refId]
                )

            # 全選択ノーツを移動
            for note in self.editing.chart.notes:
                if note.id in self.draggingNoteIds:
                    note.beat = self.dragStartBeats[note.id] + snappedDeltaBeat
                    newLane = self.dragStartLanes[note.id] + snappedDeltaLane
                    # 幅分を考慮して右端がレーンをはみ出さないようにクランプ
                    maxLane = (
                        Const.LANE_COUNT + self._laneExtension() - max(1, note.width)
                    )
                    note.lane = max(
                        0,
                        min(
                            maxLane,
                            newLane,
                        ),
                    )

            self.editing.chart.notes.sort(key=lambda n: n.beat)
            self.update()
            return

    def updateHoverPreview(self, pos: QPoint, modifiers=None):
        """マウス位置に基づいてホバープレビュー位置を更新"""
        mode = self.editing.editMode
        # ノーツ系はカーソルがノーツの中心に来るようにする（配置時と同じ規則）
        if mode in (
            EditMode.TAP_NOTE,
            EditMode.TRACE_NOTE,
            EditMode.FLICK_NOTE,
            EditMode.SKY_NOTE,
            EditMode.LONG_NOTE,
            EditMode.LONG_NOTE_CONNECTOR,
        ):
            lane = self.laneFromPos(pos, 4.0)
        else:
            lane = self.snapLane(self.getLaneFromXPoint(pos.x()))
            lane = max(self._minLane(), min(self._maxLane(), lane))

        if self._minLane() <= lane <= self._maxLane():
            beat = self.getBeatFromYPoint(pos.y())
            beat = self.snapBeat(beat)

            if mode in (
                EditMode.TAP_NOTE,
                EditMode.TRACE_NOTE,
                EditMode.FLICK_NOTE,
                EditMode.SKY_NOTE,
                EditMode.EVENT,
            ):
                self.hoverLane = lane
                self.hoverBeat = beat
                if mode == EditMode.EVENT:
                    self.hoverEventBeat = beat
                else:
                    self.hoverEventBeat = None
                self.hoverLongNoteStart = None
            elif mode in (EditMode.LONG_NOTE, EditMode.LONG_NOTE_CONNECTOR):
                self.hoverLane = lane
                self.hoverBeat = beat
                # 始点が設定済みなら終点プレビュー用
                if hasattr(self, "_longNoteStartBeat"):
                    self.hoverLongNoteStart = (
                        self._longNoteStartBeat,
                        self._longNoteStartLane,
                    )
                else:
                    self.hoverLongNoteStart = None
            else:
                self.clearHoverPreview()
                return
        else:
            self.clearHoverPreview()
            return

        self.update()

    def clearHoverPreview(self):
        self.hoverLane = None
        self.hoverBeat = None
        self.hoverEventBeat = None
        self.hoverLongNoteStart = None
        self.update()

    def updateCursor(self, pos: QPoint):
        """マウス位置に応じてカーソルを変更"""
        edgeThreshold = 5
        for noteId, rect in self.noteRects:
            hitRect = rect.adjusted(-8, -Const.NOTE_HEIGHT, 8, Const.NOTE_HEIGHT)
            if hitRect.contains(pos):
                if (
                    abs(pos.x() - rect.left()) <= edgeThreshold
                    or abs(pos.x() - rect.right()) <= edgeThreshold
                ):
                    self.setCursor(Qt.CursorShape.SizeHorCursor)
                    return
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                return

        self.setCursor(Qt.CursorShape.ArrowCursor)

    def cancelResize(self):
        self.resizingNoteId = None
        self.resizeEdge = None
        self.resizeStartWidth = 0
        self.resizeStartLane = 0.0
        self.resizeStartX = 0.0

    def _autoPanStep(self):
        """ドラッグ選択中、カーソルがビューポート端に寄ったらスクロールする。"""
        if self.rubberStart is None or self.autoPanViewportPos is None:
            self.autoPanTimer.stop()
            return

        bar = self.scrollArea.verticalScrollBar()
        viewport = self.scrollArea.viewport()
        pos = self.autoPanViewportPos

        delta = 0
        if pos.y() < self.autoPanEdge:
            delta = -self.autoPanSpeed
        elif viewport.height() - pos.y() < self.autoPanEdge:
            delta = self.autoPanSpeed
        if delta == 0:
            return

        old = bar.value()
        bar.setValue(max(bar.minimum(), min(bar.maximum(), old + delta)))
        scrollDelta = bar.value() - old
        if scrollDelta == 0:
            return

        # スクロールで内容が動いた分、ラバーバンド終端（ウィジェット座標）を
        #  cursor に追従させて選択範囲を伸ばす
        end = self.rubberRect.bottomRight()
        end.setY(end.y() + scrollDelta)
        self.rubberRect = QRect(self.rubberStart, end).normalized()
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if Const.DEBUG_HITBOX:
            print(
                f"[DEBUG] mouseReleaseEvent: pos={event.pos()}, resizing={self.resizingNoteId}, dragging={self.draggingNoteIds}"
            )
        if event.button() == Qt.MouseButton.LeftButton:
            if self.longPressTimer.isActive():
                self.longPressTimer.stop()
            self.longPressPos = None
            # 貼り付けモード: ドラッグを離したらその位置に確定配置
            # （モバイルは confirmPasteOnRelease=False なのでボタンで確定）
            if self.pasteData is not None:
                if self.pasteDragging:
                    self.pasteDragging = False
                    self._updatePasteOffset(
                        event.pos(),
                        self.forceNoSnap
                        or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier),
                    )
                    if self.confirmPasteOnRelease:
                        self.confirmPaste()
                return
            # モバイル: 空白ドラッグのスクロール確定／タップ操作
            if self._touchScrollPressGlobal is not None:
                pending = self._touchScrollPending
                wasScrolling = self._touchScrollActive
                self._resetTouchScroll()
                if wasScrolling:
                    # 指を止めてから離した場合は慣性を付けない
                    idle = self._touchScrollClock.elapsed() - self._touchScrollLastTime
                    if (
                        idle < 100
                        and max(abs(self._touchScrollVelX), abs(self._touchScrollVelY))
                        > 0.05
                    ):
                        self._touchScrollFlingTimer.start()
                elif pending is not None:
                    pending(event.pos())
                    # タップ配置で開始したリサイズ状態は解除しておく
                    if self.resizingNoteId is not None:
                        self.cancelResize()
                self.update()
                return
            if self.rubberStart is not None:
                # ドラッグ選択の確定（動いていなければシーク）
                if self.rubberRect is None:
                    self.seekTo(self.getTimeFromYPoint(event.pos().y()))
                else:
                    rect = self.rubberRect
                    rectById = {id: nr for id, nr in self.noteRects}
                    self.editing.selectedNotes = [
                        n
                        for n in self.editing.chart.notes
                        if n.id in rectById and rect.intersects(rectById[n.id])
                    ]
                    self.noteSelectionChanged.emit()
                self.rubberStart = None
                self.rubberRect = None
                self.autoPanTimer.stop()
                self.autoPanViewportPos = None
                self.update()
                return
            if self.draggingKnotIndex is not None:
                self.draggingKnotIndex = None
                self.update()
                return
            if self.resizingNoteId is not None:
                self.cancelResize()
            elif self.draggingNoteIds:
                # ドラッグ無しでトレースノーツをクリック → トレースフリック化
                if self.pressConvertFlick and not self.dragMoved:
                    note = next(
                        (
                            n
                            for n in self.editing.chart.notes
                            if n.id == self.pressNoteId
                        ),
                        None,
                    )
                    if (
                        note
                        and note.flag == NoteFlag.trace
                        and note.flickType == FlickType.none
                    ):
                        note.flickType = FlickType.up
                # ドラッグでロングノーツのステップが範囲外に出たら補正（MMW相当）
                if self.dragMoved:
                    self._correctLongNoteStepsAfterDrag()
                    self._clampSkyKnotsAfterDrag()
                self.draggingNoteIds.clear()
                self.dragStartPos = None
                self.dragStartBeats.clear()
                self.dragStartLanes.clear()
            self.pressNoteId = None
            self.pressConvertFlick = False
            self.dragMoved = False
            self.update()

    def _showNoteSelector(self, pos: QPoint, hitIds: list[int]) -> int | None:
        """重なったノーツの選択ポップアップ。選択された id を返す（取消は None）。"""
        menu = QMenu(self)
        for id in hitIds:
            note = next((n for n in self.editing.chart.notes if n.id == id), None)
            if note is None:
                continue
            label = self._noteSelectorLabel(note)
            action = menu.addAction(label)
            action.setData(id)
        if menu.isEmpty():
            return None
        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen is None:
            return None
        return chosen.data()

    @staticmethod
    def _noteSelectorLabel(note: Note) -> str:
        parts = [f"beat {note.beat:.2f}", f"lane {note.lane:g}"]
        if note.flag == NoteFlag.trace:
            parts.append("トレース")
        if note.flickType != FlickType.none:
            parts.append("フリック")
        return " / ".join(parts)

    def deleteNoteAt(self, pos: QPoint):
        """指定位置のノーツを削除"""
        hitMargin = 8
        for id, rect in self.noteRects:
            hitRect = rect.adjusted(-hitMargin, -hitMargin, hitMargin, hitMargin)
            if hitRect.contains(pos):
                note = next((n for n in self.editing.chart.notes if n.id == id), None)
                if note:
                    self._removeNote(note)
                return

    # --- 編集操作（メニュー/コンテキストメニュー共用） ---
    def _removeNote(self, note: Note):
        """ノーツを削除（スカイノーツも同時）"""
        longNote = self._longNoteContaining(note)
        if longNote is not None:
            # ロングノーツは一部だけ消すと不整合になるため本体ごと削除する
            stepNotes = [
                step
                for step in (
                    next(
                        (n for n in self.editing.chart.notes if n.id == stepId),
                        None,
                    )
                    for stepId in longNote.steps
                )
                if step is not None
            ]
            skyNote = self.editing.longNoteSkyNote(longNote)
            self.editing.pushAction(
                LongNoteAction(
                    type="long_note_remove",
                    data=longNote,
                    notes=stepNotes,
                    skyNote=skyNote,
                )
            )
            return

        skyNote = next(
            (s for s in self.editing.chart.skyNotes if s.id == note.id), None
        )
        if skyNote is not None:
            self.editing.pushAction(
                SkyNoteAction(type="sky_remove", data=skyNote, note=note)
            )
        self.editing.pushAction(NoteAction(type="note_remove", data=note))

    def deleteSelectedNotes(self):
        removedLongNotes = set()
        for note in list(self.editing.selectedNotes):
            longNote = self._longNoteContaining(note)
            if longNote is not None:
                # 同じロングノーツの重複選択では一度だけ削除する
                if longNote.id in removedLongNotes:
                    continue
                removedLongNotes.add(longNote.id)
            self._removeNote(note)
        self.editing.selectedNotes.clear()
        self.noteSelectionChanged.emit()
        self.onChartChanged()

    def _canSplitSelection(self) -> bool:
        """選択が「ロングノーツの中継点1つ」なら切断可能（MMWのSplit Hold条件）。"""
        if len(self.editing.selectedNotes) != 1:
            return False
        note = self.editing.selectedNotes[0]
        longNote = self._longNoteContaining(note)
        if longNote is None or len(longNote.steps) < 3:
            return False
        # 始点・終点以外（中継点）でのみ分割できる
        pos = longNote.steps.index(note.id)
        return 0 < pos < len(longNote.steps) - 1

    def splitSelectedLongNote(self):
        """選択中の中継点でロングノーツを2つに切断する（MMW4CCの「切断」相当）。

        中継点ノーツを消費し、その位置に「前半の終点」「後半の始点」の2ノーツを
        新設する。後半のステップは新設したロングノーツへ移す。
        """
        if not self._canSplitSelection():
            return
        note = self.editing.selectedNotes[0]
        newNotes = self.editing.splitLongNoteAt(note)
        if not newNotes:
            return

        # 選択は新設した2ノーツへ（MMW準拠）
        self.editing.selectedNotes = newNotes
        self.noteSelectionChanged.emit()
        self.onChartChanged()

    def _canConnectSelection(self) -> bool:
        """選択が「前半の終点＋後半の始点」の2つなら連結可能（MMWのConnect条件）。"""
        if len(self.editing.selectedNotes) != 2:
            return False
        note1, note2 = self.editing.selectedNotes
        return self.editing.canConnectNotes(note1, note2)

    def connectSelectedLongNotes(self):
        """選択中の2つのロングノーツを連結して1つにする（MMW4CCの「連結」相当）。

        前半の終点ノーツと後半の始点ノーツを消費し、同じ位置に2つの中継点
        ノーツを新設する。後半のステップは前半のロングノーツへ移す。
        """
        if not self._canConnectSelection():
            return
        note1, note2 = self.editing.selectedNotes
        newNotes = self.editing.connectLongNotes(note1, note2)
        if not newNotes:
            return

        # 選択は新設した2ノーツへ（MMW準拠）
        self.editing.selectedNotes = newNotes
        self.noteSelectionChanged.emit()
        self.onChartChanged()

    def selectAllNotes(self):
        self.editing.selectedNotes = list(self.editing.chart.notes)
        self.noteSelectionChanged.emit()
        self.update()

    def applyModeToSelection(self, mode: EditMode):
        """選択ノーツにモードの種類を適用（スカイの解除/付与含む）"""
        if not self.editing.selectedNotes:
            return
        if mode == EditMode.SKY_NOTE:
            self.attachSkyNoteToSelection()
            return
        if mode in (EditMode.TAP_NOTE, EditMode.TRACE_NOTE, EditMode.FLICK_NOTE):
            # スカイノーツなら解除
            self.detachSkyNoteFromSelection()
            for note in self.editing.selectedNotes:
                if mode == EditMode.TAP_NOTE:
                    note.flag = NoteFlag.none
                    note.flickType = FlickType.none
                elif mode == EditMode.TRACE_NOTE:
                    note.flag = NoteFlag.trace
                    note.flickType = FlickType.none
                elif mode == EditMode.FLICK_NOTE:
                    note.flickType = FlickType.up
        self.noteSelectionChanged.emit()
        self.onChartChanged()

    def copySelectedNotes(self):
        self.clipboard = [
            {
                "beat": n.beat,
                "lane": n.lane,
                "width": n.width,
                "curveType": n.curveType,
                "flickType": n.flickType,
                "flag": n.flag,
                "layer": n.layer,
            }
            for n in self.editing.selectedNotes
            if n.flag != NoteFlag.longNote
        ]
        self.clipboardChanged.emit()

    def pasteNotes(self):
        if not self.clipboard:
            return
        minBeat = min(item["beat"] for item in self.clipboard)
        notes = [{**item, "beat": item["beat"] - minBeat} for item in self.clipboard]
        self._beginPaste(notes)

    def _beginPaste(self, notes: list[dict]):
        """貼り付けモードに入る（MMW4UC風: カーソルで位置を決めて確定）。"""
        if not notes:
            return
        # カーソルをノーツ群の中央に合わせるための基準レーン
        left = min(item["lane"] for item in notes)
        right = max(item["lane"] + max(1, item["width"]) for item in notes)
        self.pasteData = [dict(item) for item in notes]
        self.pasteAnchorBeat = 0.0
        self.pasteAnchorLane = (left + right) / 2.0
        self.pasteOffsetBeat = self._currentBeatSafe()
        self.pasteOffsetLane = 0.0
        # プレビュー位置を現在のカーソル（無ければ再生位置）に合わせる
        self.hoverBeat = self.snapBeat(self.pasteOffsetBeat)
        self.hoverLane = max(
            self._minLane(), min(self._maxLane(), round(self.pasteAnchorLane))
        )
        self.clearHoverPreviewKeepPaste()
        self.pasteModeChanged.emit(True)
        self.update()

    def clearHoverPreviewKeepPaste(self):
        """通常のホバープレビューを消す（貼り付けモードは維持）。"""
        self.hoverEventBeat = None
        self.hoverLongNoteStart = None
        self.update()

    def _updatePasteOffset(self, pos: QPoint, noSnap: bool = False):
        """カーソル位置から貼り付けオフセット（beat/lane）を更新する。"""
        if self.pasteData is None:
            return
        rawBeat = self.getBeatFromYPoint(pos.y())
        beat = rawBeat if noSnap else self.snapBeat(rawBeat)
        rawLane = self.getLaneFromXPoint(pos.x())
        lane = rawLane if noSnap else self.snapLane(rawLane)
        self.pasteOffsetBeat = beat - self.pasteAnchorBeat
        self.pasteOffsetLane = lane - self.pasteAnchorLane
        self.hoverBeat = beat
        self.hoverLane = max(self._minLane(), min(self._maxLane(), lane))
        self.update()

    def confirmPaste(self):
        """貼り付けモードの内容を現在のオフセット位置に確定配置する。"""
        if not self.pasteData:
            return
        newIds = []
        for item in self.pasteData:
            newId = self.editing.nextNoteId
            self.editing.nextNoteId += 1
            lane = item["lane"] + self.pasteOffsetLane
            maxLane = Const.LANE_COUNT + self._laneExtension() - max(1, item["width"])
            lane = max(0, min(maxLane, lane))
            note = Note(
                id=newId,
                beat=item["beat"] + self.pasteOffsetBeat,
                lane=lane,
                width=item["width"],
                curveType=item["curveType"],
                flickType=item["flickType"],
                flag=item["flag"],
                layer=self.editing.activeLayerId,
                skyNote=0,
            )
            self.editing.pushAction(NoteAction(type="note_place", data=note))
            newIds.append(newId)
        self.editing.selectedNotes = [
            n for n in self.editing.chart.notes if n.id in newIds
        ]
        self.pasteData = None
        self.pasteDragging = False
        self.noteSelectionChanged.emit()
        self.onChartChanged()
        self.pasteModeChanged.emit(False)

    def cancelPaste(self):
        """貼り付けモードをキャンセルする。"""
        if self.pasteData is None:
            return
        self.pasteData = None
        self.pasteDragging = False
        self.clearHoverPreview()
        self.pasteModeChanged.emit(False)
        self.update()

    def collectPresetNotes(self) -> list[dict]:
        """選択ノーツをプリセット用（先頭からの相対 beat）の dict 列で返す。

        enum は JSON 保存のため名前文字列へ変換する（apply 時に復元）。
        """
        selected = [
            n for n in self.editing.selectedNotes if n.flag != NoteFlag.longNote
        ]
        if not selected:
            return []
        minBeat = min(n.beat for n in selected)
        return [
            {
                "beat": n.beat - minBeat,
                "lane": n.lane,
                "width": n.width,
                "curveType": n.curveType.name,
                "flickType": n.flickType.name,
                "flag": n.flag.name,
            }
            for n in selected
        ]

    def applyPresetNotes(self, notes: list[dict]):
        """プリセットのノーツを貼り付けモードで配置する（カーソルで確定）。"""
        if not notes:
            return
        # enum 名文字列を実体へ戻す
        restored = [
            {
                "beat": item["beat"],
                "lane": item["lane"],
                "width": item["width"],
                "curveType": CurveType[item["curveType"]],
                "flickType": FlickType[item["flickType"]],
                "flag": NoteFlag[item["flag"]],
            }
            for item in notes
        ]
        self._beginPaste(restored)

    def undo(self):
        self.editing.undo()
        self._afterHistoryChange()

    def redo(self):
        self.editing.redo()
        self._afterHistoryChange()

    def _afterHistoryChange(self):
        self.editing.selectedNotes = [
            n for n in self.editing.selectedNotes if n in self.editing.chart.notes
        ]
        self.noteSelectionChanged.emit()
        self.onChartChanged()

    def deleteEventAt(self, pos: QPoint):
        """イベント（小節線・BPM/拍子/速度変更）を削除（beat0は不可）"""
        changes = self._changes()
        for idx, rect in self.eventRects:
            if rect.contains(pos):
                change = sorted(
                    enumerate(changes),
                    key=lambda c: c[1].beat,
                )[idx][1]
                if abs(change.beat) < 1e-6:
                    return  # 初期のbeat0イベントは削除不可
                changes.remove(change)
                self.onChartChanged()
                return

    def contextMenuEvent(self, event):
        self.showContextMenu(event.pos(), event.globalPos())

    def selectNoteAt(self, pos: QPoint):
        """指定位置のノーツを選択（コンテクストメニュー用）"""
        hitMargin = 8
        for id, rect in self.noteRects:
            hitRect = rect.adjusted(
                -hitMargin, -Const.NOTE_HEIGHT, hitMargin, Const.NOTE_HEIGHT
            )
            if hitRect.contains(pos):
                note = next((n for n in self.editing.chart.notes if n.id == id), None)
                if note and note not in self.editing.selectedNotes:
                    self.editing.selectedNotes = [note]
                    self.noteSelectionChanged.emit()
                    self.update()
                return

    def showContextMenu(self, localPos: QPoint, globalPos: QPoint):
        # 右クリック位置に選択できるノーツがあれば選択してから開く
        self.selectNoteAt(localPos)
        menu = QMenu(self)
        menu.addAction("元に戻す", self.undo)
        menu.addAction("やり直し", self.redo)
        menu.addSeparator()

        hasSelection = bool(self.editing.selectedNotes)
        hasClipboard = bool(self.clipboard)

        copyAction = menu.addAction("コピー", self.copySelectedNotes)
        copyAction.setEnabled(hasSelection)
        pasteAction = menu.addAction("ペースト", self.pasteNotes)
        pasteAction.setEnabled(hasClipboard)
        selectAllAction = menu.addAction("全て選択", self.selectAllNotes)
        selectAllAction.setEnabled(bool(self.editing.chart.notes))

        # 切断/連結は可能なときだけ表示し、上下に区切り線を入れる
        canSplit = self._canSplitSelection()
        canConnect = self._canConnectSelection()
        if canSplit or canConnect:
            menu.addSeparator()
            if canSplit:
                splitAction = menu.addAction("切断")
                splitAction.triggered.connect(self.splitSelectedLongNote)
            if canConnect:
                connectAction = menu.addAction("連結")
                connectAction.triggered.connect(self.connectSelectedLongNotes)
            menu.addSeparator()

        # イベント矩形の上なら「削除」でイベント削除、それ以外はノーツ削除
        onEvent = any(rect.contains(localPos) for _, rect in self.eventRects)
        deleteAction = menu.addAction("削除")
        if onEvent:
            deleteAction.setEnabled(True)
            deleteAction.triggered.connect(lambda: self.deleteEventAt(localPos))
        else:
            deleteAction.setEnabled(hasSelection)
            deleteAction.triggered.connect(self.deleteSelectedNotes)

        menu.exec(globalPos)

    def editGlobalChange(self, index: int):
        """グローバルチェンジ（BPM/拍子/速度）を編集するダイアログを表示"""
        # ソート済みリストでのインデックスを元のリストのインデックスに変換
        changes = self._changes()
        if index < 0 or index >= len(changes):
            return

        sorted_changes = sorted(
            enumerate(changes),
            key=lambda c: c[1].beat,
        )
        original_idx = sorted_changes[index][0]
        change: Change = changes[original_idx]

        dialog = QDialog(self)
        dialog.setWindowTitle(f"イベント編集 (beat={change.beat})")
        dialog.setModal(True)
        layout = QFormLayout(dialog)

        bpmSpin = QDoubleSpinBox()
        bpmSpin.setRange(1.0, 999.0)
        bpmSpin.setDecimals(3)
        bpmSpin.setValue(change.bpm)
        layout.addRow("BPM", bpmSpin)

        # 拍子を「分子/分母」形式で表示（難易度と同じスタイル）
        tsMajorSpin = QSpinBox()
        tsMajorSpin.setRange(1, 16)
        tsMajorSpin.setValue(change.timeSignature.major)

        tsMinorSpin = QSpinBox()
        tsMinorSpin.setRange(1, 16)
        tsMinorSpin.setValue(change.timeSignature.minor)

        tsLayout = QHBoxLayout()
        tsLayout.addWidget(tsMajorSpin)
        tsLayout.addWidget(QLabel("/"))
        tsLayout.addWidget(tsMinorSpin)
        tsLayout.addStretch()

        layout.addRow("拍子", tsLayout)

        speedSpin = QDoubleSpinBox()
        speedSpin.setRange(0.01, 10.0)
        speedSpin.setDecimals(3)
        speedSpin.setSingleStep(0.01)
        speedSpin.setValue(change.speedRate)
        layout.addRow("Speed Rate", speedSpin)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            # 変更を適用
            change.bpm = bpmSpin.value()
            change.timeSignature.major = tsMajorSpin.value()
            change.timeSignature.minor = tsMinorSpin.value()
            change.speedRate = speedSpin.value()
            self.update()

    def editGlobalChangeAtBeat(self, beat: float):
        """指定ビートのグローバルチェンジを編集"""
        for i, change in enumerate(self._changes()):
            if abs(change.beat - beat) < 0.001:
                self.editGlobalChange(i)
                return

    def placeLongNote(
        self, startBeat: float, endBeat: float, startLane: float, endLane: float
    ):
        """ロングノーツを配置（始点・終点のみ、間は描画で繋ぐ）"""
        # 開始ノーツ作成
        startNote = Note(
            id=self.editing.nextNoteId,
            beat=startBeat,
            lane=startLane,
            width=4.0,
            curveType=CurveType.linear,
            flickType=FlickType.none,
            flag=NoteFlag.longNote,
            layer=self.editing.activeLayerId,
            skyNote=0,
        )
        startId = self.editing.nextNoteId
        self.editing.chart.notes.append(startNote)
        self.editing.nextNoteId += 1

        # 終了ノーツ作成
        endNote = Note(
            id=self.editing.nextNoteId,
            beat=endBeat,
            lane=endLane,
            width=4.0,
            curveType=CurveType.linear,
            flickType=FlickType.none,
            flag=NoteFlag.longNote,
            layer=self.editing.activeLayerId,
            skyNote=0,
        )
        endId = self.editing.nextNoteId
        self.editing.chart.notes.append(endNote)
        self.editing.nextNoteId += 1

        # LongNote 作成（始点・終点のノーツIDのみ保持）
        longNote = LongNote(
            id=self.editing.nextNoteId,
            skyNote=0,
            steps=[startId, endId],
        )
        self.editing.chart.longNotes.append(longNote)
        self.editing.nextNoteId += 1

        self.editing.chart.notes.sort(key=lambda n: n.beat)
        self.update()

    def placeEvent(self, beat: float):
        """新しいイベント（小節線・BPM/拍子/速度変更）を配置"""
        changes = self._changes()
        # 直前のChangeをコピーしてデフォルト値とする
        prevChange = None
        for change in sorted(changes, key=lambda c: c.beat):
            if change.beat <= beat:
                prevChange = change
            else:
                break

        if prevChange is None:
            prevChange = Change(
                beat=0.0,
                bpm=120.0,
                timeSignature=FixedInteger(major=4, minor=4),
                speedRate=1.0,
            )

        newChange = Change(
            beat=beat,
            bpm=prevChange.bpm,
            timeSignature=FixedInteger(
                major=prevChange.timeSignature.major,
                minor=prevChange.timeSignature.minor,
            ),
            speedRate=prevChange.speedRate,
        )
        changes.append(newChange)
        changes.sort(key=lambda c: c.beat)
        self.update()

    def _resolveConnectorBeat(
        self, startBeat: float, endBeat: float, rawBeat: float, noSnap: bool
    ) -> float | None:
        """中間点のbeatを確定する。始点と終点の間に収まらなければ None。

        スナップ有効時: グリッドに丸めた結果が「始点 < beat < 終点」の範囲に
        無ければ（＝始点・終点が同一スナップ区間内）置けない。
        スナップ無視時: スナップせず生値をそのまま使い、始点・終点以外なら
        どこにでも置ける（端点ちょうどは不可）。
        """
        insertBeat = rawBeat if noSnap else self.snapBeat(rawBeat)
        if not (startBeat + 1e-6 < insertBeat < endBeat - 1e-6):
            return None
        return insertBeat

    def addLongNoteConnector(self, pos: QPoint, noSnap: bool = False):
        """ロングノーツの台形クリックで支点（コネクター）を追加"""
        # クリック位置の beat/lane を計算（カーソルがノーツ中心に来るように）
        lane = math.floor(self.laneFromPos(pos, 4.0, noSnap))
        if not (self._minLane() <= lane <= self._maxLane()):
            return

        beat = self.getBeatFromYPoint(pos.y())
        beat = self.snapBeat(beat)

        # どのロングノーツの台形がクリックされたか判定
        for longNote in self.editing.chart.longNotes:
            if len(longNote.steps) < 2:
                continue

            startNote = next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[0]), None
            )
            endNote = next(
                (n for n in self.editing.chart.notes if n.id == longNote.steps[-1]),
                None,
            )
            if not startNote or not endNote:
                continue

            # 始点・終点の座標
            startX = (
                self.getXPointFromLane(startNote.lane)
                + startNote.width * self.laneWidth / 2
            )
            startY = self.getYPointFromBeat(startNote.beat)
            endX = (
                self.getXPointFromLane(endNote.lane)
                + endNote.width * self.laneWidth / 2
            )
            endY = self.getYPointFromBeat(endNote.beat)

            # 台形の4頂点
            startHalfW = startNote.width * self.laneWidth / 2
            endHalfW = endNote.width * self.laneWidth / 2
            points = [
                QPointF(startX - startHalfW, startY),
                QPointF(startX + startHalfW, startY),
                QPointF(endX + endHalfW, endY),
                QPointF(endX - endHalfW, endY),
            ]

            # クリック位置が台形内か判定
            polygon = QPolygonF(points)
            qpf = QPointF(pos.x(), pos.y())
            if not polygon.containsPoint(qpf, Qt.FillRule.OddEvenFill):
                continue

            # クリック位置の beat/lane を計算（台形内での相対位置から補間）
            # Y座標から beat を求める（台形の上下方向）
            t = (pos.y() - startY) / (endY - startY) if endY != startY else 0
            t = max(0.0, min(1.0, t))
            rawInsertBeat = startNote.beat + t * (endNote.beat - startNote.beat)
            insertBeat = self._resolveConnectorBeat(
                startNote.beat, endNote.beat, rawInsertBeat, noSnap
            )
            if insertBeat is None:
                # 始点・終点が同一スナップ区間内だと中間点を置けない
                continue

            # X座標から lane を求める（台形の左右方向）
            # 上下で線形補間
            leftX = startX - startHalfW + t * (endX - endHalfW - (startX - startHalfW))
            rightX = startX + startHalfW + t * (endX + endHalfW - (startX + startHalfW))
            laneRatio = (pos.x() - leftX) / (rightX - leftX) if rightX != leftX else 0.5
            laneRatio = max(0.0, min(1.0, laneRatio))
            rawInsertLane = startNote.lane + laneRatio * (endNote.lane - startNote.lane)
            insertLane = rawInsertLane if noSnap else self.snapLane(rawInsertLane)
            insertLane = max(self._minLane(), min(self._maxLane(), insertLane))

            # 既に同じ位置にノーツがあるかチェック
            existing = next(
                (
                    n
                    for n in self.editing.chart.notes
                    if abs(n.beat - insertBeat) < 0.001 and n.lane == insertLane
                ),
                None,
            )
            if existing:
                return

            # 新しい支点ノーツを作成
            newNote = Note(
                id=self.editing.nextNoteId,
                beat=insertBeat,
                lane=insertLane,
                width=4.0,
                curveType=CurveType.linear,
                flickType=FlickType.none,
                flag=NoteFlag.longNote,
                layer=self.editing.activeLayerId,
                skyNote=0,
            )
            newNoteId = self.editing.nextNoteId
            self.editing.chart.notes.append(newNote)
            self.editing.nextNoteId += 1

            # LongNote の steps に挿入（beat順でソート）
            # beat順でソートし直す
            allStepNotes = [
                (n.beat, n.id)
                for n in self.editing.chart.notes
                if n.id in longNote.steps
            ]
            allStepNotes.append((insertBeat, newNoteId))
            allStepNotes.sort(key=lambda x: x[0])
            longNote.steps = [note_id for _, note_id in allStepNotes]

            self.editing.chart.notes.sort(key=lambda n: n.beat)
            self.update()
            break

    def getXPointFromLane(self, lane: float) -> float:
        if not self.parentWidget():
            raise SystemError()

        ext = self._laneExtension()
        origin = self._laneOrigin()

        return origin + (lane + ext) * self.laneWidth

    def drawWaveform(self, painter: QPainter, center: float, rect: QRect):
        peaks = self.waveformPeaks

        if not peaks:
            return

        laneWidth = self.laneWidth * self._effectiveLaneCount()
        laneCenter = center + laneWidth / 2
        maxHalfWidth = laneWidth / 2 - 2

        top = max(0, rect.top())
        bottom = min(self.height() - 1, rect.bottom())

        leftPoints: list[QPointF] = []
        rightPoints: list[QPointF] = []

        offset = self.getOffsetSeconds()
        for y in range(top, bottom + 1):
            # 音声時間 = タイムライン時間 - オフセット（MMW準拠）。
            # オフセットより前（音声が始まる前）は無音として波形を描かない。
            audioTime = self.getTimeFromYPoint(y + 0.5) - offset
            if audioTime < 0:
                continue
            index = int(audioTime / Const.WAVEFORM_BUCKET_SECONDS)

            if not 0 <= index < len(peaks):
                continue

            halfWidth = min(peaks[index] * self.waveformGain, 1.0) * maxHalfWidth

            leftPoints.append(QPointF(laneCenter - halfWidth, y + 0.5))
            rightPoints.append(QPointF(laneCenter + halfWidth, y + 0.5))

        if len(leftPoints) < 2:
            return

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(64, 156, 255, 90))
        painter.drawPolygon(QPolygonF(leftPoints + rightPoints[::-1]))

    def drawLane(self, painter: QPainter, center: float):
        ext = self._laneExtension()
        division = max(1, self.laneDivision)
        # 基本16レーンあたりの区切り幅に合わせ、拡張分も同じ密度で線を引く
        step = Const.LANE_COUNT / division
        lane = math.ceil(self._minLane() / step) * step
        while lane <= Const.LANE_COUNT + ext + 1e-6:
            isOdd = round(lane / step) % 2 != 0
            if isOdd:
                painter.setPen(QPen(QColor("#888"), 1))
            else:
                painter.setPen(QPen(QColor("#ddd"), 1))
            point = round(center + (lane + ext) * self.laneWidth)
            painter.drawLine(point, 0, point, self.height())
            lane += step

    def drawBeatLine(self, painter: QPainter):
        visibleRect = self.visibleRegion().boundingRect()

        if not visibleRect.isEmpty():
            visibleBeatStart = self.getBeatFromYPoint(visibleRect.bottom())
            visibleBeatEnd = self.getBeatFromYPoint(visibleRect.top())

            changes = sorted(
                self._changes(),
                key=lambda c: c.beat,
            )

            for i, change in enumerate(changes):
                ts = change.timeSignature

                # 1拍（拍子の分母に相当する音符）の長さ
                beatStep = 4 / ts.minor

                # 1小節の長さ
                measureStep = ts.major * beatStep

                # 次のChangeまでを描画区間とする
                segmentStart = max(change.beat, visibleBeatStart)
                segmentEnd = (
                    min(changes[i + 1].beat, visibleBeatEnd)
                    if i + 1 < len(changes)
                    else visibleBeatEnd
                )

                if segmentStart > segmentEnd:
                    continue

                # スナップは「小節内の区切り数」。1区切り = 小節長 / snap
                subStep = measureStep / self.snap

                first = math.ceil((segmentStart - change.beat) / subStep)
                last = math.floor((segmentEnd - change.beat) / subStep)

                leftX = round(self.getXPointFromLane(self._minLane()))
                rightX = round(self.getXPointFromLane(self._maxLane() + 1))

                for n in range(first, last + 1):
                    beat = change.beat + n * subStep
                    y = round(self.getYPointFromBeat(beat))

                    if n % self.snap == 0:
                        # 小節線
                        painter.setPen(QPen(QColor("#ddd"), 2))
                    elif (n * ts.major) % self.snap == 0:
                        # 拍線
                        painter.setPen(QPen(QColor("#888"), 1))
                    else:
                        # スナップの補助線（薄い灰色）
                        painter.setPen(QPen(QColor("#3a3a3a"), 1))

                    painter.drawLine(leftX, y, rightX, y)

    def drawMeasureLabels(self, painter: QPainter, center: float):
        """左側に小節番号と拍番号を表示する"""
        visibleRect = self.visibleRegion().boundingRect()
        if visibleRect.isEmpty():
            return

        visStart = self.getBeatFromYPoint(visibleRect.bottom())
        visEnd = self.getBeatFromYPoint(visibleRect.top())

        changes = sorted(self._changes(), key=lambda c: c.beat)
        if not changes:
            return

        # ラベルはレーンの2つ分左（lane -2）付近に表示
        labelRight = round(center) - 2 * self.laneWidth
        if labelRight <= 4:
            return
        # 小節番号は拍番号のすぐ左に右寄せ
        measureRight = labelRight - 18

        painter.save()
        font = painter.font()
        font.setPointSize(8)
        painter.setFont(font)

        baseMeasure = 0
        for i, change in enumerate(changes):
            ts = change.timeSignature
            beatStep = 4 / ts.minor
            measureStep = ts.major * beatStep
            segStart = change.beat
            segEnd = changes[i + 1].beat if i + 1 < len(changes) else visEnd

            s = max(segStart, visStart)
            e = min(segEnd, visEnd)
            if s <= e:
                # 小節番号（左側）
                firstM = math.ceil((s - segStart) / measureStep - 1e-9)
                lastM = math.floor((e - segStart) / measureStep + 1e-9)
                for k in range(firstM, lastM + 1):
                    y = round(self.getYPointFromBeat(segStart + k * measureStep))
                    painter.setPen(QColor("#ddd"))
                    painter.drawText(
                        QRect(0, y - 7, measureRight, 14),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        str(baseMeasure + k + 1),
                    )

                # 拍番号（右側・小節線含む全ての拍）
                firstB = math.ceil((s - segStart) / beatStep - 1e-9)
                lastB = math.floor((e - segStart) / beatStep + 1e-9)
                for n in range(firstB, lastB + 1):
                    beatInMeasure = n % ts.major
                    y = round(self.getYPointFromBeat(segStart + n * beatStep))
                    painter.setPen(QColor("#888"))
                    painter.drawText(
                        QRect(0, y - 6, labelRight, 12),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        str(beatInMeasure + 1),
                    )

            # 次セグメントのために小節数を加算（最終セグメント以外）
            if i + 1 < len(changes):
                baseMeasure += max(0, round((segEnd - segStart) / measureStep))

        painter.restore()

    def drawNotes(self, painter: QPainter):
        self.noteRects.clear()
        if not self.tapNotePixMap.isNull():
            selectedIds = {n.id for n in self.editing.selectedNotes}
            skyNoteIds = {s.id for s in self.editing.chart.skyNotes}
            # スカイノーツ付きロングノーツの全ステップID（始点・終点・コネクター）
            longSkyNoteIds: set[int] = set()
            for ln in self.editing.chart.longNotes:
                if self.editing.longNoteSkyNote(ln) is not None:
                    longSkyNoteIds.update(ln.steps)

            layersById = {layer.id: layer for layer in self.editing.chart.layers}

            for note in sorted(
                self.editing.chart.notes,
                key=lambda c: c.beat,
            ):
                layer = layersById.get(note.layer)
                # 非表示レイヤーは描画しない
                if layer is not None and layer.hidden:
                    continue
                # ロック中は描画するが選択不可（当たり判定に含めない）
                interactive = layer is None or not layer.locked

                isSelected = note.id in selectedIds
                isSkyNote = note.id in skyNoteIds
                isConnector = False

                # レイヤー別の表示制御
                isActiveLayer = note.layer == self.editing.activeLayerId
                if not isActiveLayer and not self.showOtherLayers:
                    continue
                painter.save()
                if not isActiveLayer:
                    painter.setOpacity(0.3)

                match note.flag:
                    case NoteFlag.none | NoteFlag.trace | NoteFlag.longNote:
                        noteWidth = max(1, note.width) * self.laneWidth
                        rect = QRect(
                            round(self.getXPointFromLane(note.lane)),
                            round(
                                self.getYPointFromBeat(note.beat)
                                - Const.NOTE_HEIGHT / 2
                            ),
                            round(noteWidth),
                            Const.NOTE_HEIGHT,
                        )
                        if interactive:
                            self.noteRects.append(
                                (
                                    note.id,
                                    rect,
                                )
                            )

                        # 選択時のハイライト（背後に光る枠）
                        if isSelected:
                            painter.save()
                            painter.setPen(QPen(QColor("#ff0"), 2))
                            painter.setBrush(QColor(255, 255, 0, 40))
                            # ノーツより少し大きい矩形でハイライト
                            highlightRect = rect.adjusted(-3, -3, 3, 3)
                            painter.drawRect(highlightRect)
                            painter.restore()

                        # 適切なピクセルマップを選択
                        if isSkyNote:
                            # スカイノーツはフリックも同じテクスチャ
                            if note.flag == NoteFlag.trace:
                                pixmap = (
                                    self.skyTraceNotePixMap
                                    if not self.skyTraceNotePixMap.isNull()
                                    else self.skyNotePixMap
                                )
                            else:
                                pixmap = (
                                    self.skyNotePixMap
                                    if not self.skyNotePixMap.isNull()
                                    else self.tapNotePixMap
                                )
                        elif note.flickType != FlickType.none:
                            if note.flag == NoteFlag.trace:
                                pixmap = (
                                    self.flickTraceNotePixMap
                                    if not self.flickTraceNotePixMap.isNull()
                                    else self.flickNotePixMap
                                )
                            else:
                                pixmap = (
                                    self.flickNotePixMap
                                    if not self.flickNotePixMap.isNull()
                                    else self.tapNotePixMap
                                )
                        elif note.flag == NoteFlag.none:
                            pixmap = self.tapNotePixMap
                        elif note.flag == NoteFlag.trace:
                            pixmap = self.traceNotePixMap
                        else:  # NoteFlag.longNote
                            # ロングノーツの始点・終点以外はコネクター用テクスチャを使用
                            isLongNoteEndpoint = False
                            isConnector = False
                            for ln in self.editing.chart.longNotes:
                                if note.id in ln.steps:
                                    if (
                                        note.id == ln.steps[0]
                                        or note.id == ln.steps[-1]
                                    ):
                                        isLongNoteEndpoint = True
                                    else:
                                        isConnector = True
                                    break
                            if isConnector:
                                pixmap = (
                                    self.longNoteConnectorPixMap
                                    if not self.longNoteConnectorPixMap.isNull()
                                    else self.longNotePixMap
                                )
                            else:
                                pixmap = (
                                    self.longNotePixMap
                                    if not self.longNotePixMap.isNull()
                                    else self.tapNotePixMap
                                )

                            # スカイノーツ付きロングノーツはスカイのテクスチャ
                            if note.id in longSkyNoteIds:
                                fallback = pixmap
                                if note.flag == NoteFlag.trace:
                                    pixmap = (
                                        self.skyTraceNotePixMap
                                        if not self.skyTraceNotePixMap.isNull()
                                        else fallback
                                    )
                                else:
                                    pixmap = (
                                        self.skyNotePixMap
                                        if not self.skyNotePixMap.isNull()
                                        else fallback
                                    )
                            # 始点/終点のトレースはトレーステクスチャ（台形は不変）
                            elif (
                                isLongNoteEndpoint
                                and note.flag == NoteFlag.trace
                                and not self.traceNotePixMap.isNull()
                            ):
                                pixmap = self.traceNotePixMap

                        if isConnector and note.longNoteStep == LongNoteStepType.hidden:
                            # 不可視: エディタでは薄く描画する（選択・編集できるように）
                            if not self.longNoteConnectorPixMap.isNull():
                                size = Const.NOTE_HEIGHT * 2
                                c = rect.center()
                                target = QRect(
                                    round(c.x() - size / 2),
                                    round(c.y() - size / 2),
                                    size,
                                    size,
                                )
                                painter.save()
                                painter.setOpacity(0.25)
                                painter.drawPixmap(target, self.longNoteConnectorPixMap)
                                painter.restore()
                        elif (
                            isConnector
                            and note.id not in longSkyNoteIds
                            and not self.longNoteConnectorPixMap.isNull()
                        ):
                            # 中間点（コネクター）は小さく描画（MMWのtick相当）
                            size = Const.NOTE_HEIGHT * 2
                            c = rect.center()
                            target = QRect(
                                round(c.x() - size / 2),
                                round(c.y() - size / 2),
                                size,
                                size,
                            )
                            painter.drawPixmap(target, self.longNoteConnectorPixMap)
                        else:
                            painter.drawPixmap(
                                rect,
                                pixmap,
                            )

                        # フリックノーツは方向矢印を重ねて描画（スカイノーツは除く）
                        if note.flickType != FlickType.none and not isSkyNote:
                            self.drawFlickArrow(painter, rect, note.flickType)

                        # デバッグ: 当たり判定を薄く表示
                        if Const.DEBUG_HITBOX:
                            hitMargin = 8
                            hitRect = rect.adjusted(
                                -hitMargin, -hitMargin, hitMargin, hitMargin
                            )
                            painter.setPen(QPen(QColor(255, 0, 0), 2))
                            painter.setBrush(Qt.BrushStyle.NoBrush)
                            painter.drawRect(hitRect)
                            # エッジ判定範囲（塗りつぶし）
                            edgeThreshold = 5
                            leftEdge = rect.adjusted(-edgeThreshold, 0, 0, 0)
                            rightEdge = rect.adjusted(0, 0, edgeThreshold, 0)
                            painter.setPen(Qt.PenStyle.NoPen)
                            painter.setBrush(QColor(0, 255, 0, 128))
                            painter.drawRect(leftEdge)
                            painter.drawRect(rightEdge)

                painter.restore()

        # ロングノーツ描画
        if not self.longNotePixMap.isNull():
            activeLayerId = self.editing.activeLayerId
            layersById = {layer.id: layer for layer in self.editing.chart.layers}
            for longNote in self.editing.chart.longNotes:
                startNote = next(
                    (
                        n
                        for n in self.editing.chart.notes
                        if n.id == (longNote.steps[0] if longNote.steps else -1)
                    ),
                    None,
                )
                # 非表示レイヤーのロングノーツは描画しない
                layer = layersById.get(startNote.layer) if startNote else None
                if layer is not None and layer.hidden:
                    continue
                # ステップのノーツが無い場合はアクティブ扱い
                isActiveLayer = startNote is None or startNote.layer == activeLayerId
                if not isActiveLayer and not self.showOtherLayers:
                    continue
                self.drawLongNote(painter, longNote, dim=1.0 if isActiveLayer else 0.3)

    def drawFlickArrow(self, painter: QPainter, rect: QRect, flickType: FlickType):
        """フリックノーツの方向矢印をノーツから離して大きく描画"""
        if self.flickNoteArrowPixMap.isNull():
            return

        angle = {
            FlickType.up: 0,
            FlickType.right: 45,
            FlickType.down: 180,
            FlickType.left: 315,
        }.get(flickType, 0)

        size = self.laneWidth * 2
        offset = self.laneWidth * 1.5
        center = rect.center()

        painter.save()
        # 位置はupと同じ（ノーツの真上）で、向きだけ変える
        painter.translate(center.x(), center.y() - offset)
        painter.rotate(angle)
        target = QRect(round(-size / 2), round(-size / 2), size, size)
        painter.drawPixmap(target, self.flickNoteArrowPixMap)
        painter.restore()

    def drawLongNote(self, painter: QPainter, longNote: LongNote, dim: float = 1.0):
        """ロングノーツを描画（MMW方式: 中間点=セグメントごとにテクスチャを貼る）。

        1枚のテクスチャをロングノーツ全体に引き伸ばすのではなく、隣り合う
        ステップ間ごとにテクスチャを貼ることで、中間点付近が引き伸ばされない。
        """
        if len(longNote.steps) < 2:
            return

        stepNotes = []
        for noteId in longNote.steps:
            note = next((n for n in self.editing.chart.notes if n.id == noteId), None)
            if note:
                stepNotes.append(note)
        if len(stepNotes) < 2:
            return

        stepPoints = []
        for note in stepNotes:
            x = self.getXPointFromLane(note.lane) + note.width * self.laneWidth / 2
            y = self.getYPointFromBeat(note.beat)
            halfW = note.width * self.laneWidth / 2
            stepPoints.append((x, y, halfW))

        # 無視(skip)の中間点は除外（始点・終点は常に残す）
        effNotes = []
        effPoints = []
        last = len(stepNotes) - 1
        for idx, (note, pt) in enumerate(zip(stepNotes, stepPoints)):
            if note.longNoteStep == LongNoteStepType.skip and idx not in (0, last):
                continue
            effNotes.append(note)
            effPoints.append(pt)
        if len(effNotes) < 2:
            return

        quads = self._longNoteQuads(effNotes, effPoints)
        if not quads:
            return
        outline = self._longNoteOutline(quads)

        # スカイノーツ付きロングノーツはスカイのテクスチャ
        brushPixmap = self.longNotePixMap
        if self.editing.longNoteSkyNote(longNote) is not None:
            if (
                effNotes[0].flag == NoteFlag.trace
                and not self.skyTraceNotePixMap.isNull()
            ):
                brushPixmap = self.skyTraceNotePixMap
            elif not self.skyNotePixMap.isNull():
                brushPixmap = self.skyNotePixMap

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(0.5 * dim)
        if not brushPixmap.isNull():
            # セグメント（中間点）ごとにテクスチャを貼る（引き伸ばさない）
            for p1, p2, p3, p4 in quads:
                self._drawTexturedQuad(painter, brushPixmap, p1, p2, p3, p4)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(64, 156, 255, 128))
            painter.drawPath(outline)
        painter.restore()

        # 選択ハイライト（全体の輪郭）
        isSelected = longNote.id in {n.id for n in self.editing.selectedNotes}
        if isSelected:
            painter.save()
            painter.setPen(QPen(QColor("#ff0"), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(outline)
            painter.restore()

    def _longNoteQuads(self, stepNotes: list, stepPoints: list) -> list:
        """隣接ステップ間を曲線分割し、画面座標の四角形リストを返す。

        各四角形は (左上, 右上, 右下, 左下) の順（始点側→終点側）。
        """
        quads = []
        for i in range(len(stepPoints) - 1):
            x0, y0, w0 = stepPoints[i]
            x1, y1, w1 = stepPoints[i + 1]

            curveType = stepNotes[i].curveType
            easeFunc = self._getEaseFunction(curveType)
            if curveType == CurveType.linear:
                steps = 1
            else:
                steps = max(8, min(25, int(abs(y1 - y0) / 12)))

            for s in range(steps):
                t1 = s / steps
                t2 = (s + 1) / steps
                yA = y0 + (y1 - y0) * t1
                yB = y0 + (y1 - y0) * t2
                cxA = x0 + (x1 - x0) * easeFunc(t1)
                cxB = x0 + (x1 - x0) * easeFunc(t2)
                wA = w0 + (w1 - w0) * t1
                wB = w0 + (w1 - w0) * t2
                quads.append(
                    (
                        QPointF(cxA - wA, yA),
                        QPointF(cxA + wA, yA),
                        QPointF(cxB + wB, yB),
                        QPointF(cxB - wB, yB),
                    )
                )
        return quads

    @staticmethod
    def _longNoteOutline(quads: list) -> QPainterPath:
        """四角形リストからロングノーツ全体の輪郭パスを作る。"""
        path = QPainterPath()
        if not quads:
            return path
        # 左辺（始点→終点）
        path.moveTo(quads[0][0])
        for p1, _p2, _p3, _p4 in quads[1:]:
            path.lineTo(p1)
        path.lineTo(quads[-1][3])
        # 終点の右端へ
        path.lineTo(quads[-1][2])
        # 右辺（終点→始点）
        for _p1, p2, _p3, _p4 in reversed(quads[:-1]):
            path.lineTo(p2)
        path.closeSubpath()
        return path

    @staticmethod
    def _drawTexturedQuad(
        painter: QPainter,
        pixmap: QPixmap,
        p1: QPointF,
        p2: QPointF,
        p3: QPointF,
        p4: QPointF,
    ):
        """p1=左上, p2=右上, p3=右下, p4=左下 の四角にテクスチャを貼る。"""
        # 単位正方形 (0,0)-(1,1) を四角へ写すアフィン変換
        transform = QTransform(
            p2.x() - p1.x(),
            p2.y() - p1.y(),
            p4.x() - p1.x(),
            p4.y() - p1.y(),
            p1.x(),
            p1.y(),
        )
        painter.save()
        painter.setTransform(transform)
        painter.drawPixmap(
            QRectF(0.0, 0.0, 1.0, 1.0),
            pixmap,
            QRectF(0.0, 0.0, pixmap.width(), pixmap.height()),
        )
        painter.restore()

    def _getEaseFunction(self, curveType: CurveType):
        """曲線タイプに応じたイージング関数を返す（MikuMikuWorld方式）"""
        if curveType == CurveType.linear:
            return lambda t: t
        elif curveType == CurveType.easeIn:
            return lambda t: t * t
        elif curveType == CurveType.easeOut:
            return lambda t: 1 - (1 - t) * (1 - t)
        elif curveType == CurveType.easeInOut:
            # 前半: easeIn(0, 0.5, t*2), 後半: easeOut(0.5, 1, t*2-1)
            return lambda t: (
                self._easeIn(0.0, 0.5, t * 2)
                if t < 0.5
                else self._easeOut(0.5, 1.0, t * 2 - 1)
            )
        elif curveType == CurveType.easeOutIn:
            # 前半: easeOut(0, 0.5, t*2), 後半: easeIn(0.5, 1, t*2-1)
            return lambda t: (
                self._easeOut(0.0, 0.5, t * 2)
                if t < 0.5
                else self._easeIn(0.5, 1.0, t * 2 - 1)
            )
        else:
            return lambda t: 0

    def _lerp(self, start: float, end: float, percentage: float) -> float:
        return start + percentage * (end - start)

    def _easeIn(self, start: float, end: float, ratio: float) -> float:
        return self._lerp(start, end, ratio * ratio)

    def _easeOut(self, start: float, end: float, ratio: float) -> float:
        return self._lerp(start, end, 1 - (1 - ratio) * (1 - ratio))

    def drawSeek(self, painter: QPainter, center: float):
        y = round(self.getYPointFromTime(self.smoothTime))
        leftX = round(center)
        rightX = round(center + self.laneWidth * self._effectiveLaneCount())

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # 赤い線（lane0から右端まで）
        painter.setPen(QPen(QColor("#f00"), 1))
        painter.drawLine(leftX, y, rightX, y)

        # 左端に三角マーカー（右向き）
        size = 6
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f00"))
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(leftX, y),
                    QPointF(leftX - size, y - size),
                    QPointF(leftX - size, y + size),
                ]
            )
        )
        painter.restore()

    def drawEvents(self, painter: QPainter):
        self.eventRects.clear()
        visibleRect = self.visibleRegion().boundingRect()
        # イベントは拡張レーンを含めた右端の外側に表示する
        eventLane = Const.LANE_COUNT + self._laneExtension()

        if not visibleRect.isEmpty():
            # visibleBeatStart = self.getBeatFromYPoint(visibleRect.bottom())
            # visibleBeatEnd = self.getBeatFromYPoint(visibleRect.top())

            for i, change in enumerate(
                sorted(
                    self._changes(),
                    key=lambda c: c.beat,
                )
            ):
                y = round(self.getYPointFromBeat(change.beat))
                if not visibleRect.top() <= y <= visibleRect.bottom():
                    continue

                painter.setPen(
                    QPen(
                        QColor("#ddd"),
                    )
                )

                painter.drawLine(
                    round(self.getXPointFromLane(eventLane)),
                    y,
                    round(self.getXPointFromLane(eventLane + 2)),
                    y,
                )

                text = f"{change.bpm}BPM, {change.timeSignature.major}/{change.timeSignature.minor}, x{change.speedRate}"
                metrics = QFontMetrics(painter.font())

                padding = 4
                rectWidth = metrics.horizontalAdvance(text) + padding * 2
                rectHeight = metrics.height() + padding * 2

                rect = QRect(
                    round(self.getXPointFromLane(eventLane + 2)),
                    round(y - rectHeight / 2),
                    rectWidth,
                    rectHeight,
                )
                self.eventRects.append(
                    (
                        i,
                        rect,
                    )
                )

                painter.setPen(QColor("#ff2277"))
                painter.setBrush(QColor("#ff2277"))
                painter.drawRect(rect)

                painter.setPen(QColor("#fff"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def paintEvent(self, event: QPaintEvent):
        if not (parent := self.parentWidget()) or not (parent.size()):
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 背景を黒で塗りつぶす
        painter.fillRect(self.rect(), QColor("#000"))

        center = self._laneOrigin()
        self.drawWaveform(painter, center, event.rect())
        self.drawLane(painter, center)
        self.drawBeatLine(painter)
        self.drawMeasureLabels(painter, center)
        self.drawNotes(painter)
        self.drawSkyCurve(painter)
        self.drawKnotHandles(painter)
        self.drawRubber(painter)
        self.drawHoverPreview(painter, center)
        self.drawPastePreview(painter, center)
        self.drawSeek(painter, center)

        self.drawEvents(painter)

        painter.end()

    def drawHoverPreview(self, painter: QPainter, center: float):
        """ホバープレビューを描画（半透明のノーツ/イベント/ロングノーツプレビュー）"""
        if self.pasteData is not None:
            return  # 貼り付けモード中は drawPastePreview が描画
        if self.hoverLane is None or self.hoverBeat is None:
            return

        # プレビュー用の半透明設定
        painter.save()
        painter.setOpacity(0.4)

        mode = self.editing.editMode

        if mode in (
            EditMode.TAP_NOTE,
            EditMode.TRACE_NOTE,
            EditMode.FLICK_NOTE,
            EditMode.SKY_NOTE,
        ):
            # 通常ノーツプレビュー
            if mode == EditMode.TAP_NOTE:
                pixmap = self.tapNotePixMap
            elif mode == EditMode.TRACE_NOTE:
                pixmap = self.traceNotePixMap
            elif mode == EditMode.FLICK_NOTE:
                pixmap = (
                    self.flickNotePixMap
                    if not self.flickNotePixMap.isNull()
                    else self.tapNotePixMap
                )
            else:  # EditMode.SKY_NOTE
                pixmap = (
                    self.skyNotePixMap
                    if not self.skyNotePixMap.isNull()
                    else self.tapNotePixMap
                )
            rect = QRect(
                round(self.getXPointFromLane(self.hoverLane)),
                round(self.getYPointFromBeat(self.hoverBeat) - Const.NOTE_HEIGHT / 2),
                round(4 * self.laneWidth),
                Const.NOTE_HEIGHT,
            )
            painter.drawPixmap(rect, pixmap)

            if mode == EditMode.FLICK_NOTE:
                self.drawFlickArrow(painter, rect, FlickType.up)

        elif mode == EditMode.EVENT:
            # イベントプレビュー（点線）
            eventLane = Const.LANE_COUNT + self._laneExtension()
            y = round(self.getYPointFromBeat(self.hoverBeat))
            painter.setPen(QPen(QColor("#ff0"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(
                round(self.getXPointFromLane(eventLane)),
                y,
                round(self.getXPointFromLane(eventLane + 2)),
                y,
            )
            # テキスト
            prevChange = None
            for change in sorted(self._changes(), key=lambda c: c.beat):
                if change.beat <= self.hoverBeat:
                    prevChange = change
                else:
                    break
            if prevChange:
                text = f"{prevChange.bpm}BPM, {prevChange.timeSignature.major}/{prevChange.timeSignature.minor}, x{prevChange.speedRate}"
            else:
                text = "120BPM, 4/4, x1.0"
            metrics = QFontMetrics(painter.font())
            padding = 4
            rectWidth = metrics.horizontalAdvance(text) + padding * 2
            rectHeight = metrics.height() + padding * 2
            rect = QRect(
                round(self.getXPointFromLane(eventLane + 2)),
                round(y - rectHeight / 2),
                rectWidth,
                rectHeight,
            )
            painter.setPen(QColor("#ff0"))
            painter.setBrush(QColor("#ff0"))
            painter.drawRect(rect)
            painter.setPen(QColor("#000"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

        elif mode in (EditMode.LONG_NOTE, EditMode.LONG_NOTE_CONNECTOR):
            # ロングノーツプレビュー（通常ノーツと同じ幅=4で描画）
            previewWidth = 4 * self.laneWidth
            halfPreviewWidth = previewWidth / 2
            if mode == EditMode.LONG_NOTE_CONNECTOR:
                # コネクタープレビュー（マウス位置に小さなコネクターマーカー）
                size = Const.NOTE_HEIGHT * 2
                cx = self.getXPointFromLane(self.hoverLane) + halfPreviewWidth
                cy = self.getYPointFromBeat(self.hoverBeat)
                target = QRect(round(cx - size / 2), round(cy - size / 2), size, size)
                pixmap = (
                    self.longNoteConnectorPixMap
                    if not self.longNoteConnectorPixMap.isNull()
                    else self.longNotePixMap
                )
                painter.drawPixmap(target, pixmap)
            elif hasattr(self, "_longNoteStartBeat"):
                startBeat = self._longNoteStartBeat
                startLane = self._longNoteStartLane
                endBeat = self.hoverBeat
                endLane = self.hoverLane

                # 始点ノーツ（半透明）
                startRect = QRect(
                    round(self.getXPointFromLane(startLane)),
                    round(self.getYPointFromBeat(startBeat) - Const.NOTE_HEIGHT / 2),
                    round(previewWidth),
                    Const.NOTE_HEIGHT,
                )
                painter.drawPixmap(
                    startRect,
                    self.longNotePixMap
                    if not self.longNotePixMap.isNull()
                    else self.tapNotePixMap,
                )

                # 終点ノーツ（半透明）
                endRect = QRect(
                    round(self.getXPointFromLane(endLane)),
                    round(self.getYPointFromBeat(endBeat) - Const.NOTE_HEIGHT / 2),
                    round(previewWidth),
                    Const.NOTE_HEIGHT,
                )
                painter.drawPixmap(
                    endRect,
                    self.longNotePixMap
                    if not self.longNotePixMap.isNull()
                    else self.tapNotePixMap,
                )

                # 台形プレビュー（半透明・テクスチャ）
                startX = self.getXPointFromLane(startLane) + halfPreviewWidth
                startY = self.getYPointFromBeat(startBeat)
                endX = self.getXPointFromLane(endLane) + halfPreviewWidth
                endY = self.getYPointFromBeat(endBeat)

                points = [
                    QPointF(startX - halfPreviewWidth, startY),
                    QPointF(startX + halfPreviewWidth, startY),
                    QPointF(endX + halfPreviewWidth, endY),
                    QPointF(endX - halfPreviewWidth, endY),
                ]

                if not self.longNotePixMap.isNull():
                    # セグメント単位でテクスチャを貼る（本体描画と同じ方式）
                    self._drawTexturedQuad(
                        painter,
                        self.longNotePixMap,
                        points[0],
                        points[1],
                        points[2],
                        points[3],
                    )
                else:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(64, 156, 255, 64))
                    painter.drawPolygon(QPolygonF(points))
            else:
                # 始点プレビューのみ
                rect = QRect(
                    round(self.getXPointFromLane(self.hoverLane)),
                    round(
                        self.getYPointFromBeat(self.hoverBeat) - Const.NOTE_HEIGHT / 2
                    ),
                    round(previewWidth),
                    Const.NOTE_HEIGHT,
                )
                painter.drawPixmap(
                    rect,
                    self.longNotePixMap
                    if not self.longNotePixMap.isNull()
                    else self.tapNotePixMap,
                )

        painter.restore()

    def drawPastePreview(self, painter: QPainter, center: float):
        """貼り付けモードのプレビュー（カーソル位置に半透明ノーツ）。"""
        if self.pasteData is None or self.hoverBeat is None:
            return
        painter.save()
        painter.setOpacity(0.5)
        for item in self.pasteData:
            beat = item["beat"] + self.pasteOffsetBeat
            lane = item["lane"] + self.pasteOffsetLane
            maxLane = Const.LANE_COUNT + self._laneExtension() - max(1, item["width"])
            lane = max(0, min(maxLane, lane))
            noteWidth = max(1, item["width"]) * self.laneWidth
            rect = QRect(
                round(self.getXPointFromLane(lane)),
                round(self.getYPointFromBeat(beat) - Const.NOTE_HEIGHT / 2),
                round(noteWidth),
                Const.NOTE_HEIGHT,
            )
            pixmap = self._pasteItemPixmap(item)
            painter.drawPixmap(rect, pixmap)
            # 選択予定を示す枠
            painter.setPen(QPen(QColor("#ff0"), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect.adjusted(-1, -1, 1, 1))
        painter.restore()

    def _pasteItemPixmap(self, item: dict) -> QPixmap:
        """貼り付けプレビュー用テクスチャを選ぶ。"""
        flag = item["flag"]
        flick = item["flickType"]
        if flick != FlickType.none:
            if flag == NoteFlag.trace:
                return (
                    self.flickTraceNotePixMap
                    if not self.flickTraceNotePixMap.isNull()
                    else self.flickNotePixMap
                )
            return (
                self.flickNotePixMap
                if not self.flickNotePixMap.isNull()
                else self.tapNotePixMap
            )
        if flag == NoteFlag.trace:
            return self.traceNotePixMap
        return self.tapNotePixMap
