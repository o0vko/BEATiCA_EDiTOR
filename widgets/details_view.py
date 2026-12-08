from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QScroller,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from etc import constants as Const
from objects import presets as Presets
from objects.chart import Difficulty
from objects.edit import EditingChart
from objects.note import CurveType, FlickType, LongNoteStepType, NoteFlag


class DetailsViewWidget(QWidget):
    chartChanged = Signal()
    zoomChanged = Signal(float)
    horizontalZoomChanged = Signal(float)
    snapChanged = Signal(int)
    laneDivisionChanged = Signal(int)
    attachSkyNoteRequested = Signal()
    detachSkyNoteRequested = Signal()
    addKnotRequested = Signal()
    removeKnotRequested = Signal()
    # 選択中knotの補間曲線（lane用とpositionY用）を変更。None は「自動」
    skyKnotCurveChanged = Signal(int, object, object)
    # 他レイヤーのノーツ表示モード変更（True=すべて薄く表示, False=選択のみ）
    otherLayerModeChanged = Signal(bool)
    # 指定小節へ移動（1始まりの通し番号）
    gotoMeasureRequested = Signal(int)
    # タイムライン速度変更
    speedChanged = Signal(float)
    # ハイスピード補完（現在イベント→次イベント）
    interpolateHiSpeedRequested = Signal()
    # 選択ノーツをプリセットに登録（プリセット名）
    savePresetRequested = Signal(str)
    # プリセットを現在の位置に配置（notes は相対 beat の dict 列）
    applyPresetRequested = Signal(object)

    def __init__(self, editing: EditingChart):
        super().__init__()
        self.editing: EditingChart = editing

        layout = QVBoxLayout()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.tabs = QTabWidget()
        # タブが溢れたら横スクロール（スマホで4タブが入りきらない対策）
        tabBar = self.tabs.tabBar()
        if hasattr(tabBar, "setUsesScrollButtons"):
            tabBar.setUsesScrollButtons(True)

        # 譜面プロパティタブ
        self.setupChartTab()
        self.tabs.addTab(self.chartTab, "譜面プロパティ")

        # ノーツプロパティタブ
        self.setupNoteTab()
        self.tabs.addTab(self.noteTab, "ノーツプロパティ")

        # 表示設定タブ
        self.setupViewTab()
        self.tabs.addTab(self.viewTab, "表示設定")

        # レイヤータブ
        self.setupLayerTab()
        self.tabs.addTab(self.layerTab, "レイヤー")

        # プリセットタブ
        self.setupPresetTab()
        self.tabs.addTab(self.presetTab, "プリセット")

        layout.addWidget(self.tabs)
        self.setLayout(layout)

        self.refreshLayerList()
        self.refreshChartInfo()

    def enableTouchScrolling(self):
        """モバイル: 各タブのスクロール領域をスワイプでスクロール可能にする。"""
        for area in self.findChildren(QScrollArea):
            if area.property("beaticaTouchScroll"):
                continue
            area.setProperty("beaticaTouchScroll", True)
            try:
                QScroller.grabGesture(
                    area.viewport(), QScroller.ScrollerGestureType.TouchGesture
                )
            except (OSError, RuntimeError):
                # プラットフォームによっては QScroller が使えない/失敗する。
                # その場合は通常のタッチスクロールにフォールバックする。
                pass

    @staticmethod
    def _scrollable(layout) -> QScrollArea:
        """タブ内容をスクロール可能にする。

        スカイノーツの knot 一覧が現れると縦に伸び、スクロール出来ないと
        ウィジェットからはみ出す（タブ切替で再レイアウトされるまで直らない）。
        """
        content = QWidget()
        content.setLayout(layout)
        area = QScrollArea()
        area.setWidget(content)
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        return area

    def setupViewTab(self):
        layout = QVBoxLayout()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # ズーム（入力で直接指定）
        zoomLabel = QLabel("ズーム (縦方向)")
        self.zoomSpin = QDoubleSpinBox()
        self.zoomSpin.setRange(Const.ZOOM_MIN, Const.ZOOM_MAX)
        self.zoomSpin.setDecimals(2)
        self.zoomSpin.setSingleStep(0.1)
        self.zoomSpin.setValue(1.0)
        self.zoomSpin.valueChanged.connect(self.onZoomChanged)
        layout.addWidget(zoomLabel)
        layout.addWidget(self.zoomSpin)

        # 横方向ズーム（レーン幅）
        hZoomLabel = QLabel("ズーム (横方向)")
        self.horizontalZoomSpin = QDoubleSpinBox()
        self.horizontalZoomSpin.setRange(Const.ZOOM_MIN, Const.ZOOM_MAX)
        self.horizontalZoomSpin.setDecimals(2)
        self.horizontalZoomSpin.setSingleStep(0.1)
        self.horizontalZoomSpin.setValue(1.0)
        self.horizontalZoomSpin.valueChanged.connect(self.onHorizontalZoomChanged)
        layout.addWidget(hZoomLabel)
        layout.addWidget(self.horizontalZoomSpin)

        # スナップ
        snapLabel = QLabel("スナップ (小節内の区切り数)")
        self.snapCombo = QComboBox()
        for snap in Const.SNAP_OPTIONS:
            self.snapCombo.addItem(f"1/{snap}", snap)
        self.snapCombo.activated.connect(self.onSnapComboActivated)
        layout.addWidget(snapLabel)
        layout.addWidget(self.snapCombo)

        # レーン区切り
        laneLabel = QLabel("レーン区切り")
        self.laneDivisionCombo = QComboBox()
        for division in Const.LANE_DIVISIONS:
            self.laneDivisionCombo.addItem(str(division), division)
        self.laneDivisionCombo.activated.connect(self.onLaneDivisionActivated)
        layout.addWidget(laneLabel)
        layout.addWidget(self.laneDivisionCombo)

        # 小節へ移動
        gotoLabel = QLabel("小節へ移動")
        gotoRow = QHBoxLayout()
        self.gotoMeasureSpin = QSpinBox()
        self.gotoMeasureSpin.setRange(1, 9999)
        self.gotoMeasureSpin.setValue(1)
        self.gotoMeasureButton = QPushButton("移動")
        self.gotoMeasureButton.clicked.connect(self.onGotoMeasureClicked)
        gotoRow.addWidget(self.gotoMeasureSpin)
        gotoRow.addWidget(self.gotoMeasureButton)
        layout.addWidget(gotoLabel)
        layout.addLayout(gotoRow)

        # タイムライン速度
        speedLabel = QLabel("タイムライン速度")
        self.speedCombo = QComboBox()
        for speed in (0.25, 0.5, 0.75, 1.0):
            self.speedCombo.addItem(f"{int(speed * 100)}%", speed)
        # 既定は 100%（1.0）。先頭の 25% が選ばれないようにする。
        default_speed_index = self.speedCombo.findData(1.0)
        if default_speed_index >= 0:
            self.speedCombo.setCurrentIndex(default_speed_index)
        self.speedCombo.activated.connect(self.onSpeedComboActivated)
        layout.addWidget(speedLabel)
        layout.addWidget(self.speedCombo)

        self.viewTab = self._scrollable(layout)

    def onGotoMeasureClicked(self):
        self.gotoMeasureRequested.emit(self.gotoMeasureSpin.value())

    def onSpeedComboActivated(self, index: int):
        self.speedChanged.emit(self.speedCombo.itemData(index))

    def onZoomChanged(self, value: float):
        self.zoomChanged.emit(value)

    def onHorizontalZoomChanged(self, value: float):
        self.horizontalZoomChanged.emit(value)

    def onSnapComboActivated(self, index: int):
        self.snapChanged.emit(self.snapCombo.itemData(index))

    def onLaneDivisionActivated(self, index: int):
        self.laneDivisionChanged.emit(self.laneDivisionCombo.itemData(index))

    def updateViewSettings(
        self, zoom: float, hzoom: float, snap: int, laneDivision: int
    ):
        """ホイール等での変更を入力欄/コンボへ反映（再帰防止）"""
        self.zoomSpin.blockSignals(True)
        self.zoomSpin.setValue(zoom)
        self.zoomSpin.blockSignals(False)
        self.horizontalZoomSpin.blockSignals(True)
        self.horizontalZoomSpin.setValue(hzoom)
        self.horizontalZoomSpin.blockSignals(False)
        for combo, value in (
            (self.snapCombo, snap),
            (self.laneDivisionCombo, laneDivision),
        ):
            index = combo.findData(value)
            if index >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(False)

    def setupLayerTab(self):
        layout = QVBoxLayout()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 他レイヤーのノーツ表示モード
        otherLabel = QLabel("他レイヤーのノーツ")
        self.otherLayerModeCombo = QComboBox()
        # True: すべて表示（薄く） / False: 選択レイヤーのみ
        self.otherLayerModeCombo.addItem("すべて表示（薄く）", True)
        self.otherLayerModeCombo.addItem("選択レイヤーのみ", False)
        self.otherLayerModeCombo.activated.connect(self.onOtherLayerModeChanged)
        layout.addWidget(otherLabel)
        layout.addWidget(self.otherLayerModeCombo)

        # レイヤー一覧（クリックで選択）
        layout.addWidget(QLabel("レイヤー（クリックで選択）"))
        self.layerList = QListWidget()
        self.layerList.itemSelectionChanged.connect(self.onLayerSelectionChanged)
        layout.addWidget(self.layerList)

        # 名前変更
        nameRow = QHBoxLayout()
        self.layerNameEdit = QLineEdit()
        self.layerNameEdit.setPlaceholderText("レイヤー名")
        self.layerNameEdit.editingFinished.connect(self.onLayerRename)
        self.renameLayerButton = QPushButton("名前を変更")
        self.renameLayerButton.clicked.connect(self.onLayerRename)
        nameRow.addWidget(self.layerNameEdit)
        nameRow.addWidget(self.renameLayerButton)
        layout.addLayout(nameRow)

        # 追加・削除
        buttonRow = QHBoxLayout()
        self.addLayerButton = QPushButton("追加")
        self.addLayerButton.clicked.connect(self.onAddLayer)
        self.removeLayerButton = QPushButton("削除")
        self.removeLayerButton.clicked.connect(self.onRemoveLayer)
        buttonRow.addWidget(self.addLayerButton)
        buttonRow.addWidget(self.removeLayerButton)
        layout.addLayout(buttonRow)

        # 表示・ロック
        stateRow = QHBoxLayout()
        self.toggleHiddenButton = QPushButton("表示中")
        self.toggleHiddenButton.clicked.connect(self.onToggleLayerHidden)
        self.toggleLockedButton = QPushButton("ロック無し")
        self.toggleLockedButton.clicked.connect(self.onToggleLayerLocked)
        stateRow.addWidget(self.toggleHiddenButton)
        stateRow.addWidget(self.toggleLockedButton)
        layout.addLayout(stateRow)

        # ハイスピード補完
        self.interpolateHiSpeedButton = QPushButton("ハイスピード補完")
        self.interpolateHiSpeedButton.clicked.connect(
            self.interpolateHiSpeedRequested.emit
        )
        layout.addWidget(self.interpolateHiSpeedButton)

        self.layerTab = self._scrollable(layout)

    # --- レイヤー操作 ---
    def refreshLayerList(self):
        """レイヤー一覧をチャートの状態で更新し、アクティブを選択する"""
        self.layerList.blockSignals(True)
        self.layerList.clear()
        for layer in self.editing.chart.layers:
            label = layer.name or (
                "Default" if layer.id == 0 else f"レイヤー{layer.id}"
            )
            flags = []
            if layer.hidden:
                flags.append("非表示")
            if layer.locked:
                flags.append("ロック")
            suffix = f"  [{'/'.join(flags)}]" if flags else ""
            self.layerList.addItem(f"{label}  (id={layer.id}){suffix}")
        for i, layer in enumerate(self.editing.chart.layers):
            if layer.id == self.editing.activeLayerId:
                self.layerList.setCurrentRow(i)
                break
        self.layerList.blockSignals(False)
        self._refreshLayerControls()

    def _selectedLayer(self):
        row = self.layerList.currentRow()
        layers = self.editing.chart.layers
        if 0 <= row < len(layers):
            return layers[row]
        return None

    def _refreshLayerControls(self):
        layer = self._selectedLayer()
        has = layer is not None
        self.layerNameEdit.setEnabled(has)
        self.renameLayerButton.setEnabled(has)
        self.removeLayerButton.setEnabled(has and len(self.editing.chart.layers) > 1)
        self.toggleHiddenButton.setEnabled(has)
        self.toggleLockedButton.setEnabled(has)
        if has:
            self.layerNameEdit.blockSignals(True)
            self.layerNameEdit.setText(layer.name)
            self.layerNameEdit.blockSignals(False)
            self.toggleHiddenButton.setText("非表示中" if layer.hidden else "表示中")
            self.toggleLockedButton.setText(
                "ロック中" if layer.locked else "ロック無し"
            )

    def onToggleLayerHidden(self):
        layer = self._selectedLayer()
        if layer is None:
            return
        layer.hidden = not layer.hidden
        self.refreshLayerList()
        self.chartChanged.emit()

    def onToggleLayerLocked(self):
        layer = self._selectedLayer()
        if layer is None:
            return
        layer.locked = not layer.locked
        self.refreshLayerList()
        self.chartChanged.emit()

    def onLayerSelectionChanged(self):
        layer = self._selectedLayer()
        if layer is not None:
            self.editing.setActiveLayer(layer.id)
        self._refreshLayerControls()
        self.chartChanged.emit()

    def onAddLayer(self):
        self.editing.addLayer()
        self.refreshLayerList()
        self.chartChanged.emit()

    def onRemoveLayer(self):
        layer = self._selectedLayer()
        if layer is None:
            return
        if self.editing.removeLayer(layer.id):
            self.refreshLayerList()
            self.chartChanged.emit()

    def onLayerRename(self):
        layer = self._selectedLayer()
        if layer is None:
            return
        name = self.layerNameEdit.text().strip()
        if not name:
            name = "Default" if layer.id == 0 else f"レイヤー{layer.id}"
        self.editing.renameLayer(layer.id, name)
        self.refreshLayerList()
        self.chartChanged.emit()

    def onOtherLayerModeChanged(self, index: int):
        show = bool(self.otherLayerModeCombo.itemData(index))
        self.otherLayerModeChanged.emit(show)

    def setupPresetTab(self):
        layout = QVBoxLayout()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        layout.addWidget(QLabel("選択ノーツをパターンとして保存・再利用します"))

        # 登録
        nameRow = QHBoxLayout()
        self.presetNameEdit = QLineEdit()
        self.presetNameEdit.setPlaceholderText("プリセット名")
        nameRow.addWidget(self.presetNameEdit)
        self.savePresetButton = QPushButton("登録")
        self.savePresetButton.clicked.connect(self.onSavePreset)
        nameRow.addWidget(self.savePresetButton)
        layout.addLayout(nameRow)

        # 一覧
        layout.addWidget(QLabel("プリセット一覧（クリックで選択）"))
        self.presetList = QListWidget()
        self.presetList.itemDoubleClicked.connect(self.onApplyPreset)
        layout.addWidget(self.presetList)

        # 配置・削除
        buttonRow = QHBoxLayout()
        self.applyPresetButton = QPushButton("現在の位置に配置")
        self.applyPresetButton.clicked.connect(self.onApplyPreset)
        self.removePresetButton = QPushButton("削除")
        self.removePresetButton.clicked.connect(self.onRemovePreset)
        buttonRow.addWidget(self.applyPresetButton)
        buttonRow.addWidget(self.removePresetButton)
        layout.addLayout(buttonRow)

        self.presetTab = self._scrollable(layout)
        self.refreshPresetList()

    def refreshPresetList(self):
        self.presetList.clear()
        for preset in Presets.loadPresets():
            label = preset.get("name") or "(無題)"
            count = len(preset.get("notes", []))
            self.presetList.addItem(f"{label}  ({count}ノーツ)")

    def _selectedPresetIndex(self) -> int:
        return self.presetList.currentRow()

    def onSavePreset(self):
        name = self.presetNameEdit.text().strip()
        if not name:
            name = f"プリセット{len(Presets.loadPresets()) + 1}"
        self.savePresetRequested.emit(name)
        self.presetNameEdit.clear()
        self.refreshPresetList()

    def onApplyPreset(self, *args):
        index = self._selectedPresetIndex()
        presets = Presets.loadPresets()
        if 0 <= index < len(presets):
            self.applyPresetRequested.emit(presets[index]["notes"])

    def onRemovePreset(self):
        index = self._selectedPresetIndex()
        if index >= 0:
            Presets.removePreset(index)
            self.refreshPresetList()

    def setupChartTab(self):
        layout = QVBoxLayout()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        songIdLabel = QLabel("楽曲ID")
        self.songId = QLineEdit(text=self.editing.chart.id)
        self.songId.textChanged.connect(lambda v: setattr(self.editing.chart, "id", v))

        difficultyTypeLabel = QLabel("難易度タイプ")
        self.difficultyType = QComboBox()
        for difficulty in Difficulty:
            self.difficultyType.addItem(difficulty.name.capitalize(), difficulty.value)
        self.difficultyType.activated.connect(
            lambda i: setattr(
                self.editing.chart, "difficultyType", tuple(Difficulty)[i]
            )
        )

        difficultyLabel = QLabel("難易度")
        self.difficulty = QHBoxLayout()

        self.difficultyMajor = QSpinBox()
        self.difficultyMajor.setRange(0, 999)
        self.difficultyMajor.setValue(self.editing.chart.difficulty.major)
        self.difficultyMinor = QSpinBox()
        self.difficultyMinor.setRange(1, 999)
        self.difficultyMinor.setValue(self.editing.chart.difficulty.minor)

        self.difficultyMajor.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.difficultyMinor.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )

        self.difficultyMajor.valueChanged.connect(
            lambda v: setattr(self.editing.chart.difficulty, "major", v)
        )
        self.difficultyMinor.valueChanged.connect(
            lambda v: setattr(self.editing.chart.difficulty, "minor", v)
        )

        self.difficulty.addWidget(self.difficultyMajor)
        self.difficulty.addWidget(QLabel("."))
        self.difficulty.addWidget(self.difficultyMinor)

        offsetLabel = QLabel("オフセット (ms)")
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-60000.0, 60000.0)
        self.offset.setDecimals(1)
        self.offset.setSingleStep(1.0)
        self.offset.setValue(self.editing.chart.offset)
        self.offset.setToolTip("音源の先頭から0拍目までの時間")
        self.offset.valueChanged.connect(self.onOffsetChanged)

        layout.addWidget(songIdLabel)
        layout.addWidget(self.songId)
        layout.addWidget(difficultyTypeLabel)
        layout.addWidget(self.difficultyType)
        layout.addWidget(difficultyLabel)
        layout.addLayout(self.difficulty)
        layout.addWidget(offsetLabel)
        layout.addWidget(self.offset)

        # 拡張レーン（両端に追加するレーン数。0で既定16レーン）
        laneExtLabel = QLabel("拡張レーン (両端に追加)")
        self.laneExtension = QSpinBox()
        self.laneExtension.setRange(0, 64)
        self.laneExtension.setValue(self.editing.chart.laneExtension)
        self.laneExtension.setToolTip(
            "両端に追加するレーン数。1で左右に1レーンずつ増える。"
            "プロジェクトにのみ保存され、.bea には出力されない"
        )
        self.laneExtension.valueChanged.connect(self.onLaneExtensionChanged)
        layout.addWidget(laneExtLabel)
        layout.addWidget(self.laneExtension)

        self.chartTab = self._scrollable(layout)

    def refreshChartInfo(self):
        """譜面プロパティ欄を現在のチャート内容で更新する（読込時・起動時に呼ぶ）"""
        chart = self.editing.chart
        for widget, value in (
            (self.songId, chart.id),
            (self.difficultyMajor, chart.difficulty.major),
            (self.difficultyMinor, chart.difficulty.minor),
            (self.offset, chart.offset),
            (self.laneExtension, chart.laneExtension),
        ):
            widget.blockSignals(True)
            if isinstance(widget, QLineEdit):
                widget.setText(value)
            else:
                widget.setValue(value)
            widget.blockSignals(False)

        self.difficultyType.blockSignals(True)
        index = next(
            (i for i, d in enumerate(Difficulty) if d == chart.difficultyType), 0
        )
        self.difficultyType.setCurrentIndex(index)
        self.difficultyType.blockSignals(False)

    def setupNoteTab(self):
        layout = QVBoxLayout()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 選択ノーツ情報
        self.noteInfoLabel = QLabel("ノーツを選択してください")
        layout.addWidget(self.noteInfoLabel)

        # beat
        self.beatLabel = QLabel("拍 (beat)")
        beatLabel = self.beatLabel
        self.beatSpin = QDoubleSpinBox()
        self.beatSpin.setRange(-9999.0, 9999.0)
        self.beatSpin.setDecimals(3)
        self.beatSpin.setSingleStep(0.25)
        self.beatSpin.valueChanged.connect(self.onBeatChanged)
        layout.addWidget(beatLabel)
        layout.addWidget(self.beatSpin)

        # lane
        self.laneLabel = QLabel("レーン (lane)")
        laneLabel = self.laneLabel
        self.laneSpin = QDoubleSpinBox()
        self.laneSpin.setRange(0.0, Const.LANE_COUNT - 1)
        self.laneSpin.setDecimals(2)
        self.laneSpin.setSingleStep(0.1)
        self.laneSpin.valueChanged.connect(self.onLaneChanged)
        layout.addWidget(laneLabel)
        layout.addWidget(self.laneSpin)

        # width
        self.widthLabel = QLabel("幅 (width)")
        widthLabel = self.widthLabel
        self.widthSpin = QDoubleSpinBox()
        self.widthSpin.setRange(1.0, Const.LANE_COUNT)
        self.widthSpin.setDecimals(2)
        self.widthSpin.setSingleStep(0.1)
        self.widthSpin.valueChanged.connect(self.onWidthChanged)
        layout.addWidget(widthLabel)
        layout.addWidget(self.widthSpin)

        # 所属レイヤー（選択ノーツのレイヤーを変更）
        self.noteLayerLabel = QLabel("所属レイヤー")
        self.noteLayerCombo = QComboBox()
        self.noteLayerCombo.activated.connect(self.onNoteLayerChanged)
        layout.addWidget(self.noteLayerLabel)
        layout.addWidget(self.noteLayerCombo)

        # トレース
        self.traceCheck = QCheckBox("トレース")
        self.traceCheck.toggled.connect(self.onTraceChanged)
        layout.addWidget(self.traceCheck)

        # フリックの方向
        self.flickTypeLabel = QLabel("フリックの方向")
        flickTypeLabel = self.flickTypeLabel
        self.flickTypeCombo = QComboBox()
        for flick in FlickType:
            self.flickTypeCombo.addItem(flick.name, flick)
        self.flickTypeCombo.activated.connect(self.onFlickTypeChanged)
        layout.addWidget(flickTypeLabel)
        layout.addWidget(self.flickTypeCombo)

        # ロングノーツ曲線種類
        self.curveTypeLabel = QLabel("ロングノーツ曲線種類")
        curveTypeLabel = self.curveTypeLabel
        self.curveTypeCombo = QComboBox()
        for curve in CurveType:
            self.curveTypeCombo.addItem(curve.name, curve)
        self.curveTypeCombo.activated.connect(self.onCurveTypeChanged)
        layout.addWidget(curveTypeLabel)
        layout.addWidget(self.curveTypeCombo)

        # 中間点の種類（通常/不可視/無視）
        self.stepTypeLabel = QLabel("中間点の種類")
        self.stepTypeCombo = QComboBox()
        self.stepTypeCombo.addItem("通常", LongNoteStepType.normal)
        self.stepTypeCombo.addItem("不可視", LongNoteStepType.hidden)
        self.stepTypeCombo.addItem("無視", LongNoteStepType.skip)
        self.stepTypeCombo.activated.connect(self.onStepTypeChanged)
        layout.addWidget(self.stepTypeLabel)
        layout.addWidget(self.stepTypeCombo)

        # スカイノーツの付与/解除
        self.attachSkyButton = QPushButton("スカイノーツを付ける")
        self.attachSkyButton.clicked.connect(self.attachSkyNoteRequested.emit)
        layout.addWidget(self.attachSkyButton)

        self.detachSkyButton = QPushButton("スカイノーツを外す")
        self.detachSkyButton.clicked.connect(self.detachSkyNoteRequested.emit)
        layout.addWidget(self.detachSkyButton)

        # スカイノーツのknot（制御点）一覧
        self.knotLabel = QLabel("スカイノーツ制御点 (knot)")
        layout.addWidget(self.knotLabel)
        self.knotList = QListWidget()
        self.knotList.itemSelectionChanged.connect(self.onKnotSelectionChanged)
        layout.addWidget(self.knotList)

        # knot から次の knot への補間曲線（lane と positionY を個別に指定）
        self.knotLaneCurveLabel = QLabel("スカイ曲線 (lane)")
        self.knotLaneCurveCombo = QComboBox()
        self._fillKnotCurveCombo(self.knotLaneCurveCombo)
        self.knotLaneCurveCombo.activated.connect(self.onKnotCurveChanged)
        layout.addWidget(self.knotLaneCurveLabel)
        layout.addWidget(self.knotLaneCurveCombo)

        self.knotPositionCurveLabel = QLabel("スカイ曲線 (Y)")
        self.knotPositionCurveCombo = QComboBox()
        self._fillKnotCurveCombo(self.knotPositionCurveCombo)
        self.knotPositionCurveCombo.activated.connect(self.onKnotCurveChanged)
        layout.addWidget(self.knotPositionCurveLabel)
        layout.addWidget(self.knotPositionCurveCombo)

        knotButtonRow = QHBoxLayout()
        self.addKnotButton = QPushButton("追加")
        self.addKnotButton.clicked.connect(self.addKnotRequested.emit)
        self.removeKnotButton = QPushButton("削除")
        self.removeKnotButton.clicked.connect(self.onRemoveKnotClicked)
        knotButtonRow.addWidget(self.addKnotButton)
        knotButtonRow.addWidget(self.removeKnotButton)
        layout.addLayout(knotButtonRow)

        self.noteTab = self._scrollable(layout)

        # 非スカイ時に幅が半分にならないよう横方向はExpandedに固定
        for w in (
            self.beatSpin,
            self.laneSpin,
            self.widthSpin,
            self.noteLayerCombo,
            self.flickTypeCombo,
            self.curveTypeCombo,
            self.stepTypeCombo,
            self.knotList,
        ):
            w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def onRemoveKnotClicked(self):
        row = self.knotList.currentRow()
        if row >= 0:
            self.removeKnotRequested.emit()

    @staticmethod
    def _fillKnotCurveCombo(combo: QComboBox):
        """先頭に「自動（ノーツに追従）」= None を置く"""
        combo.addItem("自動 (ノーツに追従)", None)
        for curve in CurveType:
            combo.addItem(curve.name, curve)

    def onKnotSelectionChanged(self):
        row = self.knotList.currentRow()
        self.editing.selectedKnotIndex = row if row >= 0 else None
        self.refreshKnotCurveControls()

    def onKnotCurveChanged(self, index: int):
        row = self.editing.selectedKnotIndex
        if row is None or row < 0:
            return
        laneCurve = self.knotLaneCurveCombo.itemData(index)
        positionCurve = self.knotPositionCurveCombo.itemData(index)
        self.skyKnotCurveChanged.emit(row, laneCurve, positionCurve)

    def refreshKnotCurveControls(self):
        """選択中knotの補間曲線コンボを現在値に合わせる"""
        _note, skyNote = self.editing.selectedSkyNote()
        row = self.editing.selectedKnotIndex
        floatings = skyNote.floatings if skyNote is not None else []
        enabled = bool(floatings) and row is not None and 0 <= row < len(floatings)
        for combo in (self.knotLaneCurveCombo, self.knotPositionCurveCombo):
            combo.setEnabled(enabled)
        if not enabled:
            return
        floating = floatings[row]
        for combo, curve in (
            (self.knotLaneCurveCombo, floating.laneCurveType),
            (self.knotPositionCurveCombo, floating.positionYCurveType),
        ):
            combo.blockSignals(True)
            # None(自動)は先頭項目、それ以外は名前で選択
            index = 0 if curve is None else combo.findData(curve)
            combo.setCurrentIndex(max(index, 0))
            combo.blockSignals(False)

    def refreshKnotList(self):
        """選択スカイノーツのknot一覧を更新"""
        self.knotList.blockSignals(True)
        self.knotList.clear()
        _note, skyNote = self.editing.selectedSkyNote()
        if skyNote is not None:
            for i, f in enumerate(skyNote.floatings):
                lane_curve = f.laneCurveType.name if f.laneCurveType else "auto"
                position_curve = (
                    f.positionYCurveType.name if f.positionYCurveType else "auto"
                )
                self.knotList.addItem(
                    f"#{i}  beat={f.beat:.3f}  lane={f.lane:.2f}  Y={f.positionY:.2f}"
                    f"  [{lane_curve}/{position_curve}]"
                )
            idx = self.editing.selectedKnotIndex
            if idx is not None and 0 <= idx < self.knotList.count():
                self.knotList.setCurrentRow(idx)
        self.knotList.blockSignals(False)
        self.refreshKnotCurveControls()

    def onBeatChanged(self, value: float):
        for note in self.editing.selectedNotes:
            note.beat = value
        self.editing.chart.notes.sort(key=lambda n: n.beat)
        self.chartChanged.emit()

    def onLaneChanged(self, value: float):
        for note in self.editing.selectedNotes:
            note.lane = value
        self.chartChanged.emit()

    def onWidthChanged(self, value: float):
        for note in self.editing.selectedNotes:
            note.width = value
        self.chartChanged.emit()

    def _refreshNoteLayerCombo(self, first=None):
        """所属レイヤーコンボを現在のレイヤー一覧で更新し、first のレイヤーを選択"""
        self.noteLayerCombo.blockSignals(True)
        self.noteLayerCombo.clear()
        for layer in self.editing.chart.layers:
            label = layer.name or (
                "Default" if layer.id == 0 else f"レイヤー{layer.id}"
            )
            self.noteLayerCombo.addItem(label, layer.id)
        if first is not None:
            index = self.noteLayerCombo.findData(first.layer)
            if index >= 0:
                self.noteLayerCombo.setCurrentIndex(index)
        self.noteLayerCombo.blockSignals(False)

    def onNoteLayerChanged(self, index: int):
        layer_id = self.noteLayerCombo.itemData(index)
        if layer_id is None:
            return
        for note in self.editing.selectedNotes:
            note.layer = layer_id
        self.chartChanged.emit()

    def _containingLongNote(self, note):
        return next(
            (ln for ln in self.editing.chart.longNotes if note.id in ln.steps),
            None,
        )

    def _noteHasSky(self, note) -> bool:
        """通常/ロングノーツ alike で「アンカーノーツのid」により判定"""
        return self.editing.skyNoteOf(note) is not None

    def _canOwnSkyNote(self, note) -> bool:
        """そのノーツ自身がスカイノーツを持てるか。

        ロングノーツは始点だけがスカイノーツを持てる（終点・中継点に
        別途スカイノーツを付けることはできない）。通常ノーツは常に可。
        """
        ln = self._containingLongNote(note)
        if ln is None or not ln.steps:
            return True
        return note.id == ln.steps[0]

    def _isConnector(self, note) -> bool:
        ln = self._containingLongNote(note)
        if ln is None or len(ln.steps) < 2:
            return False
        return note.id != ln.steps[0] and note.id != ln.steps[-1]

    def onTraceChanged(self, checked: bool):
        for note in self.editing.selectedNotes:
            # 中継点（コネクター）はトレース非対応
            if self._isConnector(note):
                continue
            note.flag = NoteFlag.trace if checked else NoteFlag.none
        self.chartChanged.emit()

    def onFlickTypeChanged(self, index: int):
        flick = self.flickTypeCombo.itemData(index)
        for note in self.editing.selectedNotes:
            note.flickType = flick
        self.chartChanged.emit()

    def onOffsetChanged(self, value: float):
        self.editing.chart.offset = value
        self.chartChanged.emit()

    def onLaneExtensionChanged(self, value: int):
        self.editing.chart.laneExtension = int(value)
        self.chartChanged.emit()

    def onCurveTypeChanged(self, index: int):
        curve = self.curveTypeCombo.itemData(index)
        # 選択中のロングノーツのステップ（始点・中間点）のcurveTypeを変更。
        # 各ステップのcurveTypeは「そのステップから次ステップへの区間」に適用される
        # （MMWのdrawHoldCurveがstart.easeを使うのと同じ）。
        for note in self.editing.selectedNotes:
            if self._containingLongNote(note) is not None:
                note.curveType = curve
        self.chartChanged.emit()

    def onStepTypeChanged(self, index: int):
        step_type = self.stepTypeCombo.itemData(index)
        # 選択中のロングノーツ中間点（コネクター）の種類を変更
        for note in self.editing.selectedNotes:
            if self._isConnector(note):
                note.longNoteStep = step_type
        self.chartChanged.emit()

    def updateNoteInfo(self):
        """選択ノーツの情報を更新"""
        selected = self.editing.selectedNotes
        if not selected:
            self.noteInfoLabel.setText("ノーツを選択してください")
            self._refreshNoteLayerCombo(None)
            self.setEnabledNoteControls(False)
            self.setNoteControlsVisible(False)
            return

        self.setEnabledNoteControls(True)
        self.setNoteControlsVisible(True)

        # 先頭ノーツの値を表示（シグナルを止めて再帰を防ぐ）
        first = selected[0]
        self._refreshNoteLayerCombo(first)
        for widget, value in (
            (self.beatSpin, first.beat),
            (self.laneSpin, first.lane),
            (self.widthSpin, first.width),
        ):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)

        self.traceCheck.blockSignals(True)
        self.traceCheck.setChecked(first.flag == NoteFlag.trace)
        self.traceCheck.blockSignals(False)

        self.flickTypeCombo.blockSignals(True)
        self.flickTypeCombo.setCurrentText(first.flickType.name)
        self.flickTypeCombo.blockSignals(False)

        # スカイノーツの付与/解除ボタンの有効/無効。
        # ロングノーツは始点でのみスカイノーツを扱う（終点・中継点に
        # 別途スカイノーツを付けることはできない）。
        canEditSky = all(self._canOwnSkyNote(n) for n in selected)
        anySky = any(self._noteHasSky(n) for n in selected)
        allSky = all(self._noteHasSky(n) for n in selected)
        self.attachSkyButton.setEnabled(canEditSky and not allSky)
        self.detachSkyButton.setEnabled(anySky)

        # knot一覧の更新とボタン制御（スカイノーツ時のみ表示）
        _, skyNote = self.editing.selectedSkyNote()
        # ロングノーツの終点・中継点ではスカイ関連の設定を一切出さない
        hasSky = skyNote is not None and canEditSky
        # 「付ける」はスカイノーツ時・スカイを持てないノーツでは非表示
        self.attachSkyButton.setVisible(canEditSky and not hasSky)
        # 「外す」はスカイを持っているときだけ
        self.detachSkyButton.setVisible(hasSky)
        self.knotLabel.setVisible(hasSky)
        self.knotList.setVisible(hasSky)
        self.knotLaneCurveLabel.setVisible(hasSky)
        self.knotLaneCurveCombo.setVisible(hasSky)
        self.knotPositionCurveLabel.setVisible(hasSky)
        self.knotPositionCurveCombo.setVisible(hasSky)
        self.addKnotButton.setVisible(hasSky)
        self.removeKnotButton.setVisible(hasSky)
        self.addKnotButton.setEnabled(hasSky)
        self.removeKnotButton.setEnabled(hasSky and len(skyNote.floatings) > 1)
        self.refreshKnotList()

        # ロングノーツが選択されているか確認（steps所属で判定）
        longNotes = [n for n in selected if self._containingLongNote(n) is not None]
        # 中継点（コネクター）ではトレースチェックを非表示
        self.traceCheck.setVisible(not self._isConnector(first))
        showCurve = bool(longNotes) or hasSky
        self.curveTypeLabel.setVisible(showCurve)
        self.curveTypeCombo.setVisible(showCurve)
        if longNotes:
            self.noteInfoLabel.setText(
                f"選択中: {len(selected)}ノーツ (ロングノーツ: {len(longNotes)})"
            )
            self.curveTypeCombo.setEnabled(True)
            self.curveTypeCombo.blockSignals(True)
            self.curveTypeCombo.setCurrentText(longNotes[0].curveType.name)
            self.curveTypeCombo.blockSignals(False)
        else:
            self.noteInfoLabel.setText(f"選択中: {len(selected)}ノーツ")
            self.curveTypeCombo.setEnabled(hasSky)

        # 中間点の種類（コネクター選択時のみ表示）
        connectors = [n for n in selected if self._isConnector(n)]
        showStepType = bool(connectors)
        self.stepTypeLabel.setVisible(showStepType)
        self.stepTypeCombo.setVisible(showStepType)
        if connectors:
            self.stepTypeCombo.blockSignals(True)
            index = self.stepTypeCombo.findData(connectors[0].longNoteStep)
            self.stepTypeCombo.setCurrentIndex(max(index, 0))
            self.stepTypeCombo.blockSignals(False)

    def setNoteControlsVisible(self, visible: bool):
        for w in (
            self.beatLabel,
            self.beatSpin,
            self.laneLabel,
            self.laneSpin,
            self.widthLabel,
            self.widthSpin,
            self.noteLayerLabel,
            self.noteLayerCombo,
            self.traceCheck,
            self.flickTypeLabel,
            self.flickTypeCombo,
            self.curveTypeLabel,
            self.curveTypeCombo,
            self.stepTypeLabel,
            self.stepTypeCombo,
            self.attachSkyButton,
            self.detachSkyButton,
            self.knotLabel,
            self.knotList,
            self.knotLaneCurveLabel,
            self.knotLaneCurveCombo,
            self.knotPositionCurveLabel,
            self.knotPositionCurveCombo,
            self.addKnotButton,
            self.removeKnotButton,
        ):
            w.setVisible(visible)

    def setEnabledNoteControls(self, enabled: bool):
        for widget in (
            self.beatSpin,
            self.laneSpin,
            self.widthSpin,
            self.traceCheck,
            self.flickTypeCombo,
            self.attachSkyButton,
            self.detachSkyButton,
            self.knotList,
            self.addKnotButton,
            self.removeKnotButton,
        ):
            widget.setEnabled(enabled)
        self.curveTypeCombo.setEnabled(
            enabled
            and any(n.flag == NoteFlag.longNote for n in self.editing.selectedNotes)
        )
