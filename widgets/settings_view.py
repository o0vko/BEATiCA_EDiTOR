from typing import Any

from PySide6.QtCore import QSettings, Signal
from PySide6.QtMultimedia import QAudioDevice, QMediaDevices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
)

from objects.audio_engine import AudioEngine

# 設定の永続化キー
SETTINGS_ORG = "BEATiCA"
SETTINGS_APP = "EDiTOR"

# バッファサイズのプリセット（ミリ秒）。小さいほど低遅延＝高精度。
BUFFER_MS_OPTIONS = [10, 20, 30, 50, 80, 120, 200]
DEFAULT_BUFFER_MS = 50.0

# プロジェクト保存時に譜面画像を埋め込むか（既定でオン）
DEFAULT_EMBED_PROJECT_IMAGE = True


class SettingsDialog(QDialog):
    """音声出力（スピーカー）と低遅延モードを設定するダイアログ"""

    autosaveIntervalChanged = Signal(int)
    iconSizeChanged = Signal(str)
    toolbarPosChanged = Signal(str)

    def __init__(self, audio: AudioEngine, parent=None):
        super().__init__(parent)
        self.audio = audio

        self.setWindowTitle("設定")
        self.setModal(True)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        # 出力デバイス（スピーカー）
        self.deviceCombo = QComboBox()
        self.devices: list[QAudioDevice] = list(QMediaDevices.audioOutputs())
        if not self.devices:
            self.deviceCombo.addItem("利用可能な出力デバイスがありません")
            self.deviceCombo.setEnabled(False)
        else:
            for device in self.devices:
                self.deviceCombo.addItem(device.description(), device)
            self._selectCurrentDevice()
        form.addRow(QLabel("出力デバイス (スピーカー)"), self.deviceCombo)

        # バッファサイズ（低遅延＝高精度 / 大＝安定）。即時反映。
        self.bufferCombo = QComboBox()
        for ms in BUFFER_MS_OPTIONS:
            self.bufferCombo.addItem(f"{ms} ms", ms)
        self._selectCurrentBuffer()
        self.bufferCombo.activated.connect(self.onBufferChanged)
        form.addRow(QLabel("バッファサイズ (小=高精度/大=安定)"), self.bufferCombo)

        # オートセーブ間隔（秒、0で無効）
        self.autosaveSpin = QSpinBox()
        self.autosaveSpin.setRange(0, 3600)
        self.autosaveSpin.setValue(
            int(
                str(
                    QSettings(SETTINGS_ORG, SETTINGS_APP).value(
                        "autosave/intervalSec", 60
                    )
                )
            )
        )
        self.autosaveSpin.valueChanged.connect(self.onAutosaveIntervalChanged)
        form.addRow(QLabel("オートセーブ間隔 (秒, 0=無効)"), self.autosaveSpin)

        # プロジェクト保存時に譜面画像を埋め込む（Discord等のプレビュー用）
        self.embedImageCheck = QCheckBox("譜面画像を埋め込む")
        self.embedImageCheck.setToolTip(
            "オンにすると .beaproj / .beaprojx が譜面画像付きで保存されます。\n"
            "ファイルはPNGとしても開け、Discordでは画像としてプレビューされます。"
        )
        raw_embed = QSettings(SETTINGS_ORG, SETTINGS_APP).value(
            "project/embedImage", DEFAULT_EMBED_PROJECT_IMAGE
        )
        if isinstance(raw_embed, str):
            embed_enabled = raw_embed.lower() in ("1", "true", "yes", "on")
        else:
            embed_enabled = bool(raw_embed)
        self.embedImageCheck.setChecked(embed_enabled)
        form.addRow(QLabel("プロジェクト画像"), self.embedImageCheck)

        # アイコンサイズ（小/中/大）
        self.iconSizeCombo = QComboBox()
        self.iconSizeCombo.addItem("小", "small")
        self.iconSizeCombo.addItem("中 (PC版デフォルト)", "medium")
        self.iconSizeCombo.addItem("大 (スマホ版デフォルト)", "large")
        currentIconSize = str(
            QSettings(SETTINGS_ORG, SETTINGS_APP).value("ui/iconSize", "medium")
        )
        idx = self.iconSizeCombo.findData(currentIconSize)
        if idx >= 0:
            self.iconSizeCombo.setCurrentIndex(idx)
        self.iconSizeCombo.activated.connect(self.onIconSizeChanged)
        form.addRow(QLabel("アイコンサイズ"), self.iconSizeCombo)

        # UIタイプ（自動/PC/スマホ）。変更は次回起動時に反映。
        self.uiTypeCombo = QComboBox()
        self.uiTypeCombo.addItem("自動 (画面幅で判定)", "auto")
        self.uiTypeCombo.addItem("PC", "pc")
        self.uiTypeCombo.addItem("スマホ", "mobile")
        currentUiType = str(
            QSettings(SETTINGS_ORG, SETTINGS_APP).value("ui/type", "auto")
        )
        uiTypeIndex = self.uiTypeCombo.findData(currentUiType)
        if uiTypeIndex >= 0:
            self.uiTypeCombo.setCurrentIndex(uiTypeIndex)
        form.addRow(QLabel("UIタイプ (次回起動から)"), self.uiTypeCombo)

        # スマホUIでの詳細の表示方法（タブ/スプリッタ）。次回起動から反映。
        self.mobileDetailsCombo = QComboBox()
        self.mobileDetailsCombo.addItem("タブ (タイムライン/正面図/詳細)", "tab")
        self.mobileDetailsCombo.addItem("スプリッタ (詳細を右に分割)", "splitter")
        currentMobileDetails = str(
            QSettings(SETTINGS_ORG, SETTINGS_APP).value("ui/mobileDetails", "tab")
        )
        mobileDetailsIndex = self.mobileDetailsCombo.findData(currentMobileDetails)
        if mobileDetailsIndex >= 0:
            self.mobileDetailsCombo.setCurrentIndex(mobileDetailsIndex)
        form.addRow(QLabel("スマホUIの詳細 (次回起動から)"), self.mobileDetailsCombo)

        # ツールバーの位置（上/下）。即時反映。既定は上。
        self.toolbarPosCombo = QComboBox()
        self.toolbarPosCombo.addItem("上 (デフォルト)", "top")
        self.toolbarPosCombo.addItem("下", "bottom")
        currentToolbarPos = str(
            QSettings(SETTINGS_ORG, SETTINGS_APP).value("ui/toolbarPos", "top")
        )
        toolbarPosIndex = self.toolbarPosCombo.findData(currentToolbarPos)
        if toolbarPosIndex >= 0:
            self.toolbarPosCombo.setCurrentIndex(toolbarPosIndex)
        self.toolbarPosCombo.activated.connect(self.onToolbarPosChanged)
        form.addRow(QLabel("ツールバー位置"), self.toolbarPosCombo)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _currentDevice(self) -> QAudioDevice:
        return self.audio.audioDevice()

    def onAutosaveIntervalChanged(self, value: int):
        QSettings(SETTINGS_ORG, SETTINGS_APP).setValue("autosave/intervalSec", value)
        self.autosaveIntervalChanged.emit(value)

    def onIconSizeChanged(self, index: int):
        key = self.iconSizeCombo.itemData(index)
        QSettings(SETTINGS_ORG, SETTINGS_APP).setValue("ui/iconSize", key)
        self.iconSizeChanged.emit(key)

    def onToolbarPosChanged(self, index: int):
        key = self.toolbarPosCombo.itemData(index)
        QSettings(SETTINGS_ORG, SETTINGS_APP).setValue("ui/toolbarPos", key)
        self.toolbarPosChanged.emit(key)

    def _selectCurrentDevice(self):
        current = self._currentDevice()
        index = next(
            (i for i, d in enumerate(self.devices) if d.id() == current.id()),
            0,
        )
        self.deviceCombo.setCurrentIndex(index)

    def _selectCurrentBuffer(self):
        current = self.audio.bufferMs()
        index = min(
            range(len(BUFFER_MS_OPTIONS)),
            key=lambda i: abs(BUFFER_MS_OPTIONS[i] - current),
        )
        self.bufferCombo.setCurrentIndex(index)

    def onBufferChanged(self, index: int):
        ms = float(self.bufferCombo.itemData(index))
        self.audio.setBufferMs(ms)
        QSettings(SETTINGS_ORG, SETTINGS_APP).setValue("audio/bufferMs", ms)

    def apply(self):
        """選択内容を実際の出力へ適用して保存"""
        if self.devices:
            device = self.deviceCombo.currentData()
            if isinstance(device, QAudioDevice):
                self.audio.setAudioDevice(device)

        self.audio.setBufferMs(float(self.bufferCombo.currentData()))

        self.save()

    def save(self):
        settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
        if self.devices:
            settings.setValue(
                "audio/deviceId", bytes(self.deviceCombo.currentData().id())
            )
        settings.setValue("audio/bufferMs", float(self.bufferCombo.currentData()))
        settings.setValue("ui/type", str(self.uiTypeCombo.currentData()))
        settings.setValue(
            "ui/mobileDetails", str(self.mobileDetailsCombo.currentData())
        )
        settings.setValue(
            "project/embedImage", self.embedImageCheck.isChecked()
        )

    def accept(self):
        self.apply()
        super().accept()


def applySavedAudioSettings(audio: AudioEngine):
    """保存済みの音声設定を読み込んで適用する（起動時に呼ぶ）"""
    settings = QSettings(SETTINGS_ORG, SETTINGS_APP)

    # バッファサイズ（ミリ秒）。未保存なら旧 lowLatency 設定から推定。
    raw_buffer = settings.value("audio/bufferMs", None)
    if raw_buffer is None:
        raw_low_latency = settings.value("audio/lowLatency", False)
        if isinstance(raw_low_latency, str):
            low_latency = raw_low_latency.lower() in ("1", "true", "yes")
        else:
            low_latency = bool(raw_low_latency)
        buffer_ms = 20.0 if low_latency else DEFAULT_BUFFER_MS
    else:
        try:
            buffer_ms = float(raw_buffer)
        except (TypeError, ValueError):
            buffer_ms = DEFAULT_BUFFER_MS
    audio.setBufferMs(buffer_ms)

    # 出力デバイス
    deviceId = settings.value("audio/deviceId", None)
    if deviceId is not None:
        deviceIdAny: Any = deviceId
        if isinstance(deviceIdAny, str):
            deviceIdBytes = deviceIdAny.encode("latin-1", errors="ignore")
        elif isinstance(deviceIdAny, (bytes, bytearray)):
            deviceIdBytes = bytes(deviceIdAny)
        else:
            dataAttr = getattr(deviceIdAny, "data", None)
            deviceIdBytes = bytes(dataAttr()) if callable(dataAttr) else b""
        target = next(
            (
                d
                for d in QMediaDevices.audioOutputs()
                if bytes(d.id().data()) == deviceIdBytes
            ),
            None,
        )
        if target is not None:
            audio.setAudioDevice(target)
