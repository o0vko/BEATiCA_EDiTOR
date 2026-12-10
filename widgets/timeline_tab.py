from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from etc import constants as Const
from objects import presets as Presets
from objects.audio_engine import AudioEngine
from objects.edit import EditingChart
from widgets.chart_view import ChartViewWidget
from widgets.details_view import DetailsViewWidget
from widgets.front_view import FrontViewWidget


class TimelineTab(QWidget):
    """タイムライン1つ分のワークスペース。

    モバイル: 「タイムライン / 正面図 / 詳細」の内側タブを持つ。
    PC: タイムラインと正面図の縦スプリッタ＋詳細の横スプリッタを持つ。
    タイムライン・正面図・詳細はそれぞれこのタブ専用のインスタンスなので、
    外側タブを切り替えると表示・選択状態もタブごとに切り替わる。
    """

    # 詳細ビュー経由で譜面が変更された（他タブの表示更新用）
    chartChanged = Signal()

    def __init__(
        self,
        editing: EditingChart,
        player: AudioEngine,
        uiType: str,
        mobileDetailsMode: str = "tab",
        parent=None,
    ):
        super().__init__(parent)
        self.editing: EditingChart = editing
        self.player: AudioEngine = player
        self.uiType = uiType
        self.mobileDetailsMode = mobileDetailsMode
        self._active = False
        self._innerTimelineIndex = 0
        self._innerFrontIndex = 0
        self._innerDetailsIndex = 0

        # --- タイムライン ---
        self.scrollArea = QScrollArea()
        self.canvas = ChartViewWidget(editing, self.scrollArea, player)
        # モバイルは離しても確定せず、フローティングのボタンで確定/キャンセル
        self.canvas.confirmPasteOnRelease = uiType != "mobile"
        # モバイル: タイムラインの空白ドラッグでスクロールできるようにする
        self.canvas.touchScrollEnabled = uiType == "mobile"
        self.scrollArea.setWidget(self.canvas)
        self.scrollArea.setWidgetResizable(False)

        # --- 正面図 ---
        self.frontViewArea = QScrollArea()
        self.frontView = FrontViewWidget(editing, self.canvas)
        self.frontViewArea.setWidget(self.frontView)
        self.frontViewArea.setWidgetResizable(True)
        # 非表示中は再描画タイマーを止める（setActive / 表示状態で制御）
        self.frontView.timer.stop()

        # --- 詳細 ---
        self.detailsView = DetailsViewWidget(editing)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.innerTabs: QTabWidget | None = None
        if uiType == "mobile" and mobileDetailsMode == "tab":
            self._buildInnerTabs(layout)
        elif uiType == "mobile":
            # スマホのスプリッタ: タイムライン/正面図はタブ、詳細は右側スプリッタ
            self._buildMobileSplitter(layout)
        else:
            # PC
            self._buildSplitters(layout)
        if uiType == "mobile":
            # 詳細内のスクロール領域をスワイプで動かせるようにする
            self.detailsView.enableTouchScrolling()

        # 詳細 → このタブのキャンバス
        self.detailsView.chartChanged.connect(self._onChartChanged)
        self.detailsView.zoomChanged.connect(self.canvas.setZoomFactor)
        self.detailsView.horizontalZoomChanged.connect(self.canvas.setHorizontalZoom)
        self.detailsView.snapChanged.connect(self.canvas.setSnapValue)
        self.detailsView.laneDivisionChanged.connect(self.canvas.setLaneDivision)
        self.detailsView.attachSkyNoteRequested.connect(
            self.canvas.attachSkyNoteToSelection
        )
        self.detailsView.detachSkyNoteRequested.connect(
            self.canvas.detachSkyNoteFromSelection
        )
        self.detailsView.addKnotRequested.connect(self.canvas.addKnot)
        self.detailsView.removeKnotRequested.connect(self.canvas.removeSelectedKnot)
        self.detailsView.skyKnotCurveChanged.connect(self.canvas.setSkyKnotCurve)
        self.detailsView.skyKnotPositionChanged.connect(
            self.canvas.setSkyKnotPosition
        )
        self.detailsView.otherLayerModeChanged.connect(self.canvas.setOtherLayerMode)
        self.detailsView.gotoMeasureRequested.connect(self.canvas.goToMeasure)
        self.detailsView.goToBeatRequested.connect(self._goToBeat)
        self.detailsView.speedChanged.connect(self.canvas.setPlaybackSpeed)
        self.detailsView.interpolateHiSpeedRequested.connect(
            self.canvas.interpolateHiSpeed
        )
        self.detailsView.savePresetRequested.connect(self._savePreset)
        self.detailsView.applyPresetRequested.connect(self.canvas.applyPresetNotes)

        # このキャンバス → 詳細
        self.canvas.viewSettingsChanged.connect(self.detailsView.updateViewSettings)
        self.canvas.noteSelectionChanged.connect(self.detailsView.updateNoteInfo)
        self.canvas.skyKnotsChanged.connect(self.detailsView.refreshKnotList)
        self.canvas.skyKnotsChanged.connect(self.frontView.update)
        self.canvas.chartEdited.connect(self.detailsView.refreshStatistics)
        self.canvas.historyChanged.connect(self.detailsView.updateNoteInfo)
        self.canvas.historyChanged.connect(self.detailsView.refreshChartInfo)
        self.canvas.historyChanged.connect(self.detailsView.refreshLayerList)
        self.canvas.historyChanged.connect(self.detailsView.refreshStatistics)

        # 初期表示設定を詳細へ反映
        self.canvas.emitViewSettings()
        self.detailsView.updateNoteInfo()

        # 既に音源が読み込まれている場合、新規タブにも波形を表示する
        if player.hasSource():
            self.canvas.onSourceChanged(player.source())

    # --- レイアウト ---
    def _buildInnerTabs(self, layout: QVBoxLayout):
        """モバイル: タイムライン/正面図/詳細の入れ子タブ。"""
        self.innerTabs = QTabWidget()
        self._innerTimelineIndex = self.innerTabs.addTab(
            self.scrollArea, "タイムライン"
        )
        self._innerFrontIndex = self.innerTabs.addTab(self.frontViewArea, "正面図")
        self._innerDetailsIndex = self.innerTabs.addTab(self.detailsView, "詳細")
        layout.addWidget(self.innerTabs)
        # 内側タブ切替でタイムライン幅・正面図タイマーを更新
        self.innerTabs.currentChanged.connect(self._onInnerTabChanged)

    def _buildMobileSplitter(self, layout: QVBoxLayout):
        """モバイル: タイムライン/正面図はタブ、詳細は右側のスプリッタ。"""
        self.innerTabs = QTabWidget()
        self._innerTimelineIndex = self.innerTabs.addTab(
            self.scrollArea, "タイムライン"
        )
        self._innerFrontIndex = self.innerTabs.addTab(self.frontViewArea, "正面図")
        self._innerDetailsIndex = None
        self.innerTabs.currentChanged.connect(self._onInnerTabChanged)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.innerTabs)
        splitter.addWidget(self.detailsView)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes(
            [int(Const.WINDOW_WIDTH * 0.6), int(Const.WINDOW_WIDTH * 0.4)]
        )
        layout.addWidget(splitter)

    def _buildSplitters(self, layout: QVBoxLayout):
        """PC: タイムライン＋正面図の縦スプリッタと詳細の横スプリッタ。"""
        verticalSplitter = QSplitter(Qt.Orientation.Vertical)
        verticalSplitter.addWidget(self.scrollArea)
        verticalSplitter.addWidget(self.frontViewArea)
        verticalSplitter.splitterMoved.connect(self.canvas.onResized)
        verticalSplitter.setStretchFactor(0, 3)
        verticalSplitter.setStretchFactor(1, 1)
        verticalSplitter.setSizes(
            [int(Const.WINDOW_HEIGHT * 0.6), int(Const.WINDOW_HEIGHT * 0.4)]
        )

        horizontalSplitter = QSplitter(Qt.Orientation.Horizontal)
        horizontalSplitter.addWidget(verticalSplitter)
        horizontalSplitter.addWidget(self.detailsView)
        horizontalSplitter.setStretchFactor(0, 3)
        horizontalSplitter.setStretchFactor(1, 1)
        horizontalSplitter.setSizes(
            [int(Const.WINDOW_WIDTH * 0.75), int(Const.WINDOW_WIDTH * 0.25)]
        )
        layout.addWidget(horizontalSplitter)

    # --- アクティブ制御 ---
    def setActive(self, active: bool):
        """外側タブとして表示中かどうかを設定する。"""
        self._active = bool(active)
        self._updateFrontTimer()

    def _onInnerTabChanged(self, index: int):
        self._updateFrontTimer()
        if index == self._innerTimelineIndex:
            self.canvas.syncWidth()
        elif index == self._innerFrontIndex:
            self.frontView.update()

    def _updateFrontTimer(self):
        if self.innerTabs is not None:
            on_front = self.innerTabs.currentIndex() == self._innerFrontIndex
        else:
            on_front = not self.frontViewArea.isHidden()
        if self._active and on_front:
            self.frontView.timer.start()
            self.frontView.update()
        else:
            self.frontView.timer.stop()

    # --- PC: 表示オンオフ ---
    def _viewWidget(self, kind: str):
        return {
            "timeline": self.scrollArea,
            "front": self.frontViewArea,
            "details": self.detailsView,
        }[kind]

    def setViewVisible(self, kind: str, visible: bool):
        widget = self._viewWidget(kind)
        widget.setVisible(visible)
        if kind == "timeline":
            self.canvas.syncWidth()
            self.canvas.update()
        elif kind == "front":
            self._updateFrontTimer()

    def isViewVisible(self, kind: str) -> bool:
        return not self._viewWidget(kind).isHidden()

    def _goToBeat(self, beat: float):
        """統計タブの重なり警告から、その拍へ移動する。"""
        # モバイルのタブ表示では詳細タブが隠れているので、先にタイムラインへ
        # 戻しておく（ビューポートのサイズを確定させてからスクロールする）。
        if self.innerTabs is not None and self._innerDetailsIndex is not None:
            self.innerTabs.setCurrentIndex(self._innerTimelineIndex)
        self.canvas.goToBeat(beat)

    def _onChartChanged(self):
        self.canvas.onChartChanged()
        self.chartChanged.emit()

    def _savePreset(self, name: str):
        notes = self.canvas.collectPresetNotes()
        if notes:
            Presets.addPreset(name, notes)
