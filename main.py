import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from etc import diagnostics

# 重い import より前に、iOS の未捕捉例外をログへ残す
diagnostics.install()

import PySide6
from PySide6.QtCore import QFile, QFileInfo, QPoint, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QKeyEvent, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from etc import constants as Const
from objects import presets as Presets
from objects.audio_engine import AudioEngine
from objects.chart import Chart, Difficulty
from objects.edit import EditingChart, EditMode
from objects.note import Change, Layer
from objects.serialize import loadProject, saveBinary, saveProject
from objects.types import FixedInteger
from widgets.chart_view import ChartViewWidget
from widgets.details_view import DetailsViewWidget
from widgets.file_dialogs import FileDialogController
from widgets.front_view import FrontViewWidget
from widgets.settings_view import SettingsDialog, applySavedAudioSettings

ICON_SIZES = {"small": 20, "medium": 32, "large": 48}

# p4a sets ANDROID_PRIVATE (and getandroidapkpath) inside the APK.
IS_ANDROID = "ANDROID_PRIVATE" in os.environ or hasattr(sys, "getandroidapkpath")
# PySide6 の iOS ビルドでは sys.platform が "ios" になる
IS_IOS = sys.platform == "ios"


def _isWritable(path: Path) -> bool:
    """ディレクトリに実際に書き込めるか（存在確認ではなく実書き込みで判定）"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".beatica_write_test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def writableDataDir() -> Path:
    """書き込み可能なアプリデータ目录（iOS/Android のサンドボックス / LiveContainer 対応）"""
    if IS_IOS:
        # LiveContainer 等のサイドロ−ド環境では、QStandardPaths が実体と
        # ズレた（書き込み不可能な）Data/Application/... を返すことがある。
        # Files アプリから見える実ホーム (Path.home()) を優先する。
        home = Path.home()
        if _isWritable(home):
            return home
    if IS_ANDROID or IS_IOS:
        from PySide6.QtCore import QStandardPaths

        location = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppDataLocation
        )
        if location and _isWritable(Path(location)):
            return Path(location)
    return Const.ASSETS_PATH.parent


class MainWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.editing: EditingChart = EditingChart(
            chart=Chart(
                id="new_chart",
                difficultyType=Difficulty.NORMAL,
                difficulty=FixedInteger(major=1, minor=0),
                offset=0,
                layers=[
                    Layer(
                        id=0,
                        name="Default",
                        changes=[
                            Change(
                                beat=0.0,
                                bpm=120,
                                speedRate=1.0,
                                timeSignature=FixedInteger(major=4, minor=4),
                            )
                        ],
                        skyNote=0,
                    )
                ],
            )
        )

        self.player = AudioEngine(self)
        self.player.setVolume(1.0)

        # 保存済みの音声設定（出力デバイス・低遅延モード）を適用
        applySavedAudioSettings(self.player)

        self.setWindowTitle("BEATiCA EDiTOR")
        self.resize(Const.WINDOW_WIDTH, Const.WINDOW_HEIGHT)

        # 現在のプロジェクト情報
        self.bgmPath: str | None = None
        self.currentProjectPath: Path | None = None
        # 終了時の保存確認用（初期状態は保存済み扱い）
        self._savedFingerprint = self._chartFingerprint()
        # 非同期ファイルダイアログ
        self._pendingFileAction: str | None = None
        self._closeAfterSave = False
        self.fileDialogs = FileDialogController(self)
        self.fileDialogs.chosen.connect(self._onFileChosen)
        self.fileDialogs.rejected.connect(self._onFileRejected)

        self.setupWidget()
        self.setupToolbar()
        self.setupMenubar()
        self.setupAutosave()

    def setupMenubar(self):
        menubar = self.menuBar()
        if IS_ANDROID:
            # Qt for Android keeps the menu bar hidden (it expects a native
            # menu button), so ask for the widget form to get a visible bar.
            menubar.setNativeMenuBar(False)

        # ファイル
        fileMenu = QMenu("ファイル", self)
        menubar.addMenu(fileMenu)

        saveProjectAction = QAction("プロジェクトを保存 (.beaproj)", self)
        saveProjectAction.setShortcut("Ctrl+S")
        saveProjectAction.triggered.connect(self.saveProject)
        fileMenu.addAction(saveProjectAction)

        loadProjectAction = QAction("プロジェクトを開く (.beaproj)", self)
        loadProjectAction.setShortcut("Ctrl+O")
        loadProjectAction.triggered.connect(self.loadProject)
        fileMenu.addAction(loadProjectAction)

        exportAction = QAction("本番書き出し (.bea)", self)
        exportAction.triggered.connect(self.exportBinary)
        fileMenu.addAction(exportAction)

        fileMenu.addSeparator()

        importAudioAction = QAction("音声ファイルをインポート", self)
        importAudioAction.triggered.connect(self.importAudio)
        fileMenu.addAction(importAudioAction)

        fileMenu.addSeparator()

        exitAction = QAction("終了", self)
        # 終了時も保存確認ダイアログを通す
        exitAction.triggered.connect(self.close)
        fileMenu.addAction(exitAction)

        # 編集
        editMenu = QMenu("編集", self)
        menubar.addMenu(editMenu)
        editMenu.addAction("元に戻す\tCtrl+Z", self._undo)
        editMenu.addAction("やり直し\tCtrl+Y", self._redo)
        editMenu.addSeparator()
        self.copyAction = editMenu.addAction("コピー\tCtrl+C", self._copy)
        self.pasteAction = editMenu.addAction("ペースト\tCtrl+V", self._paste)
        self.selectAllAction = editMenu.addAction("全て選択\tCtrl+A", self._selectAll)
        self.deleteAction = editMenu.addAction("削除\tDelete", self._delete)

        editMenu.addSeparator()
        settingsAction = QAction("設定...", self)
        settingsAction.triggered.connect(self.settingsAction)
        editMenu.addAction(settingsAction)

        # 選択/クリップボード/モードに応じて有効・無効を更新
        self.chartAreaCanvas.noteSelectionChanged.connect(self.updateEditActions)
        self.chartAreaCanvas.clipboardChanged.connect(self.updateEditActions)

        # 表示（ウィンドウのオンオフ）
        viewMenu = QMenu("表示", self)
        menubar.addMenu(viewMenu)
        self.chartToggle = QAction("チャート", self)
        self.chartToggle.setCheckable(True)
        self.chartToggle.setChecked(True)
        self.chartToggle.toggled.connect(
            lambda v: self.onViewToggled(self.chartScrollArea, v)
        )
        viewMenu.addAction(self.chartToggle)
        self.frontToggle = QAction("正面図", self)
        self.frontToggle.setCheckable(True)
        self.frontToggle.setChecked(True)
        self.frontToggle.toggled.connect(
            lambda v: self.onViewToggled(self.frontViewScrollArea, v)
        )
        viewMenu.addAction(self.frontToggle)
        self.detailsToggle = QAction("詳細", self)
        self.detailsToggle.setCheckable(True)
        self.detailsToggle.setChecked(True)
        self.detailsToggle.toggled.connect(
            lambda v: self.onViewToggled(self.detailsView, v)
        )
        viewMenu.addAction(self.detailsToggle)

        self.updateEditActions()

    def onViewToggled(self, widget, visible: bool):
        widget.setVisible(visible)
        # レイアウト確定後に再描画・幅再計算
        QTimer.singleShot(0, self.chartAreaCanvas.syncWidth)
        QTimer.singleShot(0, self.chartAreaCanvas.update)

    def settingsAction(self):
        dialog = SettingsDialog(self.player, self)
        dialog.autosaveIntervalChanged.connect(self.onAutosaveIntervalChanged)
        dialog.iconSizeChanged.connect(lambda _key: self.applyIconSize())
        dialog.exec()

    def onAutosaveIntervalChanged(self, seconds: int):
        self.autosaveTimer.stop()
        if seconds > 0:
            self.autosaveTimer.start(seconds * 1000)

    # --- ファイル操作 ---
    def _chartFingerprint(self) -> str:
        """譜面内容の指紋（保存確認の dirty 判定に使う）"""
        import hashlib
        import json

        from objects.serialize import chartToDict

        payload = json.dumps(
            chartToDict(self.editing.chart), sort_keys=True, ensure_ascii=False
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()

    def markSaved(self):
        self._savedFingerprint = self._chartFingerprint()

    def isDirty(self) -> bool:
        return self._savedFingerprint != self._chartFingerprint()

    def closeEvent(self, event):
        """終了時に未保存なら確認する"""
        if not self.isDirty():
            event.accept()
            self._finishOnAndroid()
            return

        box = QMessageBox(self)
        box.setWindowTitle("保存確認")
        box.setText("変更が保存されていません。保存しますか？")
        saveButton = box.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("破棄", QMessageBox.ButtonRole.DestructiveRole)
        cancelButton = box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(saveButton)
        box.exec()

        clicked = box.clickedButton()
        if clicked is cancelButton or clicked is None:
            event.ignore()
            return
        if clicked is saveButton:
            # 保存ダイアログは非同期なので、選択後に改めて close() する
            self._closeAfterSave = True
            self._startSaveProject()
            event.ignore()
            return
        event.accept()
        self._finishOnAndroid()

    def _finishOnAndroid(self):
        """Android では close() だけではプロセスが終了しないため明示的に終了する"""
        if IS_ANDROID:
            QApplication.quit()

    def _ensureLocalFile(self, path: str) -> str:
        """選択パスを「ローカル実体パス」へ正規化して返す。

        iOS のドキュメントピッカー（セキュリティスコープ付きURL）や Android の
        content:// など、そのままでは読めない/後から消える可能性があるパスは、
        アプリの書き込み可能ディレクトリ（imports/）へコピーして実体を作る。
        これにより「アプリのフォルダに手動で置く」必要が無くなり、再生も可能になる。
        """
        # file:// URL はローカルパスへ変換してから扱う
        if path.startswith("file://"):
            local = QUrl(path).toLocalFile()
            if local:
                path = local

        # 既にローカル実ファイルとして読めるならそのまま
        if Path(path).is_file():
            return path

        src = QFile(path)
        if not src.open(QFile.OpenModeFlag.ReadOnly):
            return path  # 開けなければ呼び出し側のエラー処理に任せる

        import_dir = writableDataDir() / "imports"
        import_dir.mkdir(parents=True, exist_ok=True)
        name = QFileInfo(path).fileName() or "import.bin"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = import_dir / f"{stamp}_{name}"
        dst = QFile(str(target))
        if not dst.open(QFile.OpenModeFlag.WriteOnly):
            src.close()
            return path
        dst.write(src.readAll())
        dst.close()
        src.close()
        return str(target)

    def _startOpenAudio(self):
        self._pendingFileAction = "importAudio"
        self.fileDialogs.openFile(
            self,
            "音声ファイルを開く",
            "音声ファイル (*.wav *.ogg *.mp3)",
            directory=str(writableDataDir()),
        )

    def _startSaveProject(self):
        self._pendingFileAction = "saveProject"
        base = writableDataDir()
        suggested = (
            str(self.currentProjectPath)
            if self.currentProjectPath
            else str(base / "untitled.beaproj")
        )
        self.fileDialogs.saveFile(
            self,
            "プロジェクトを保存",
            "BEATiCA Project (*.beaproj)",
            suggested,
            directory=str(base),
        )

    def _startLoadProject(self):
        self._pendingFileAction = "loadProject"
        self.fileDialogs.openFile(
            self,
            "プロジェクトを開く",
            "BEATiCA Project (*.beaproj)",
            directory=str(writableDataDir()),
        )

    def _startExportBinary(self):
        self._pendingFileAction = "exportBinary"
        self.fileDialogs.saveFile(
            self,
            "本番書き出し",
            "BEATiCA Chart (*.bea)",
            str(writableDataDir() / "chart.bea"),
            directory=str(writableDataDir()),
        )

    def importAudio(self):
        self._startOpenAudio()

    def saveProject(self):
        self._startSaveProject()

    def loadProject(self):
        self._startLoadProject()

    def exportBinary(self):
        self._startExportBinary()

    def _onFileRejected(self):
        self._pendingFileAction = None
        if self._closeAfterSave:
            # 保存されなかったので終了は中止
            self._closeAfterSave = False

    def _onFileChosen(self, path: str):
        action = self._pendingFileAction
        self._pendingFileAction = None
        if not path:
            self._onFileRejected()
            return

        try:
            if action == "importAudio":
                # iOS のピッカーや content:// は直接読めないことがあるため、
                # アプリのデータフォルダへ実体をコピーしてから再生する。
                local = self._ensureLocalFile(path)
                if not Path(local).is_file():
                    raise FileNotFoundError(path)
                self.bgmPath = local
                self.player.setSource(QUrl.fromLocalFile(local))
                self.chartAreaCanvas.syncWidth()
            elif action == "saveProject":
                target = path if path.endswith(".beaproj") else f"{path}.beaproj"
                saveProject(self.editing.chart, Path(target), self.bgmPath)
                self.currentProjectPath = Path(target)
                self.markSaved()
                if self._closeAfterSave:
                    self._closeAfterSave = False
                    self.close()
            elif action == "loadProject":
                local = self._ensureLocalFile(path)
                chart, bgm = loadProject(Path(local))
                self.editing.loadChart(chart)
                self.currentProjectPath = Path(local)
                if bgm:
                    local_bgm = self._ensureLocalFile(bgm)
                    self.bgmPath = local_bgm
                    self.player.setSource(QUrl.fromLocalFile(local_bgm))
                else:
                    self.bgmPath = None
                self.chartAreaCanvas.onChartChanged()
                self.detailsView.updateNoteInfo()
                self.detailsView.refreshLayerList()
                self.detailsView.refreshChartInfo()
                self.markSaved()
            elif action == "exportBinary":
                target = path if path.endswith(".bea") else f"{path}.bea"
                saveBinary(self.editing.chart, Path(target))
        except Exception as e:  # noqa: BLE001
            diagnostics.log(
                f"[file action failed] action={action} path={path}\n"
                + traceback.format_exc()
            )
            QMessageBox.warning(
                self,
                "ファイル操作に失敗しました",
                "ファイルを読み書きできませんでした。\n"
                "選択したファイルをアプリのデータフォルダにコピーできない"
                "場合があります。\n\n"
                f"{e}",
            )

    # --- オートセーブ ---
    def setupAutosave(self):
        settings = QSettings("BEATiCA", "EDiTOR")
        interval = int(str(settings.value("autosave/intervalSec", 60)))
        self.autosaveTimer = QTimer(self)
        self.autosaveTimer.timeout.connect(self.autosave)
        if interval > 0:
            self.autosaveTimer.start(interval * 1000)

    def autosave(self):
        folder = writableDataDir() / "autosaves"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        saveProject(
            self.editing.chart, folder / f"autosave_{stamp}.beaproj", self.bgmPath
        )

    def _addToolBar(self, bar):
        """スマホ版は下部、PC版は既定（上部）にツールバーを追加。"""
        if getattr(self, "uiType", "pc") == "mobile":
            self.addToolBar(Qt.ToolBarArea.BottomToolBarArea, bar)
        else:
            self.addToolBar(bar)

    def setupToolbar(self):
        toolbar = QToolBar("メインツールバー", self)
        self.toolbar = toolbar
        self._addToolBar(toolbar)

        actionGroup = QActionGroup(self)
        actionGroup.setExclusive(True)

        actions = [
            (
                QIcon(Const.assetPath("images", "icons", "toolbar", "select.png")),
                "選択",
                EditMode.SELECT,
            ),
            (
                QIcon(Const.assetPath("images", "icons", "tap_note.png")),
                "タップノーツを配置",
                EditMode.TAP_NOTE,
            ),
            (
                QIcon(Const.assetPath("images", "icons", "trace_note.png")),
                "トレースノーツを配置",
                EditMode.TRACE_NOTE,
            ),
            (
                QIcon(Const.assetPath("images", "icons", "long_note.png")),
                "ロングノーツを配置",
                EditMode.LONG_NOTE,
            ),
            (
                QIcon(Const.assetPath("images", "icons", "long_note_connector.png")),
                "ロングノーツコネクターを配置",
                EditMode.LONG_NOTE_CONNECTOR,
            ),
            (
                QIcon(Const.assetPath("images", "icons", "flick_note.png")),
                "フリックノーツを配置",
                EditMode.FLICK_NOTE,
            ),
            (
                QIcon(Const.assetPath("images", "icons", "sky_note.png")),
                "スカイノーツを配置",
                EditMode.SKY_NOTE,
            ),
            (
                QIcon(),
                "EVENT",
                EditMode.EVENT,
            ),
        ]

        for icon, tooltip, mode in actions:
            action = QAction(icon, tooltip, self)
            action.setToolTip(tooltip)
            action.setCheckable(True)

            if mode == EditMode.SELECT:
                action.setChecked(True)

            action.triggered.connect(
                lambda checked, mode=mode: (
                    self.onModeSelected(mode) if checked else None
                )
            )

            actionGroup.addAction(action)
            toolbar.addAction(action)

        # タッチ操作バー（スマホ横画面向け: 修飾キー・右クリック不要）
        touchBar = QToolBar("タッチ操作", self)
        self.touchBar = touchBar
        self._addToolBar(touchBar)

        touchUndoAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "undo.png")),
            "元に戻す",
            self,
        )
        touchUndoAction.setToolTip("元に戻す")
        touchUndoAction.triggered.connect(self._undo)
        touchBar.addAction(touchUndoAction)
        self.touchUndoAction = touchUndoAction

        touchRedoAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "redo.png")),
            "やり直し",
            self,
        )
        touchRedoAction.setToolTip("やり直し")
        touchRedoAction.triggered.connect(self._redo)
        touchBar.addAction(touchRedoAction)
        self.touchRedoAction = touchRedoAction

        touchBar.addSeparator()

        zoomInAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "zoom_in.png")),
            "ズーム+",
            self,
        )
        zoomInAction.setToolTip("ズーム+")
        zoomInAction.triggered.connect(lambda: self.chartAreaCanvas.zoomBy(1))
        touchBar.addAction(zoomInAction)

        zoomOutAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "zoom_out.png")),
            "ズーム−",
            self,
        )
        zoomOutAction.setToolTip("ズーム−")
        zoomOutAction.triggered.connect(lambda: self.chartAreaCanvas.zoomBy(-1))
        touchBar.addAction(zoomOutAction)

        self.snapIgnoreAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "snap_ignore.png")),
            "スナップ無視",
            self,
        )
        self.snapIgnoreAction.setToolTip("スナップ無視")
        self.snapIgnoreAction.setCheckable(True)
        self.snapIgnoreAction.toggled.connect(self.onSnapIgnoreToggled)
        touchBar.addAction(self.snapIgnoreAction)

        touchCopyAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "copy.png")),
            "コピー",
            self,
        )
        touchCopyAction.setToolTip("コピー")
        touchCopyAction.triggered.connect(self._copy)
        touchBar.addAction(touchCopyAction)
        self.touchCopyAction = touchCopyAction

        touchPasteAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "paste.png")),
            "ペースト",
            self,
        )
        touchPasteAction.setToolTip("ペースト")
        touchPasteAction.triggered.connect(self._paste)
        touchBar.addAction(touchPasteAction)
        self.touchPasteAction = touchPasteAction

        touchDeleteAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "delete.png")),
            "削除",
            self,
        )
        touchDeleteAction.setToolTip("削除")
        touchDeleteAction.triggered.connect(self._delete)
        touchBar.addAction(touchDeleteAction)
        self.touchDeleteAction = touchDeleteAction

        # 再生・シーク操作バー
        playbackBar = QToolBar("再生操作", self)
        self.playbackBar = playbackBar
        self._addToolBar(playbackBar)

        stepBackAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "step_back.png")),
            "1ビートスナップ戻す",
            self,
        )
        stepBackAction.setToolTip("1ビートスナップ戻す")
        stepBackAction.triggered.connect(self._stepBack)
        playbackBar.addAction(stepBackAction)
        self.stepBackAction = stepBackAction

        stopAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "stop.png")),
            "停止",
            self,
        )
        stopAction.setToolTip("停止")
        stopAction.triggered.connect(self._stop)
        playbackBar.addAction(stopAction)
        self.stopAction = stopAction

        self.playPauseAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "play_pause.png")),
            "再生/一時停止",
            self,
        )
        self.playPauseAction.setToolTip("再生/一時停止")
        self.playPauseAction.triggered.connect(self._togglePlay)
        playbackBar.addAction(self.playPauseAction)

        stepForwardAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "step_forward.png")),
            "1ビートスナップ進める",
            self,
        )
        stepForwardAction.setToolTip("1ビートスナップ進める")
        stepForwardAction.triggered.connect(self._stepForward)
        playbackBar.addAction(stepForwardAction)
        self.stepForwardAction = stepForwardAction

        self.applyIconSize()

    def onSnapIgnoreToggled(self, checked: bool):
        self.chartAreaCanvas.forceNoSnap = checked

    def onPlaybackStateChanged(self, playing: bool):
        iconName = "pause" if playing else "play_pause"
        self.playPauseAction.setIcon(
            QIcon(Const.assetPath("images", "icons", "toolbar", f"{iconName}.png"))
        )

    def applyIconSize(self):
        key = str(QSettings("BEATiCA", "EDiTOR").value("ui/iconSize", "medium"))
        size = ICON_SIZES.get(key, 32)
        if getattr(self, "toolbar", None) is not None:
            self.toolbar.setIconSize(QSize(size, size))
        if getattr(self, "touchBar", None) is not None:
            self.touchBar.setIconSize(QSize(size, size))
        if getattr(self, "playbackBar", None) is not None:
            self.playbackBar.setIconSize(QSize(size, size))

    def onModeSelected(self, mode: EditMode):
        self.editing.editMode = mode
        # ノーツ選択中は種類を適用（タップ/トレース/フリック/スカイ）
        self.chartAreaCanvas.applyModeToSelection(mode)
        self.updateEditActions()

    def updateEditActions(self):
        cv = self.chartAreaCanvas
        hasSel = bool(cv.editing.selectedNotes)
        hasClip = bool(cv.clipboard)
        pasteable = cv.editing.editMode not in (
            EditMode.EVENT,
            EditMode.LONG_NOTE_CONNECTOR,
        )
        self.copyAction.setEnabled(hasSel)
        self.deleteAction.setEnabled(hasSel)
        self.pasteAction.setEnabled(hasClip and pasteable)
        self.selectAllAction.setEnabled(bool(cv.editing.chart.notes))
        # タッチ操作バーも同様に更新
        self.touchCopyAction.setEnabled(hasSel)
        self.touchDeleteAction.setEnabled(hasSel)
        self.touchPasteAction.setEnabled(hasClip and pasteable)

    # --- アクティブタブのキャンバスへ動的ディスパッチ（複数タイムライン対応） ---
    def _undo(self):
        self.chartAreaCanvas.undo()

    def _redo(self):
        self.chartAreaCanvas.redo()

    def _copy(self):
        self.chartAreaCanvas.copySelectedNotes()

    def _paste(self):
        self.chartAreaCanvas.pasteNotes()

    def _selectAll(self):
        self.chartAreaCanvas.selectAllNotes()

    def _delete(self):
        self.chartAreaCanvas.deleteSelectedNotes()

    def _stepBack(self):
        self.chartAreaCanvas.stepBeatBack()

    def _stepForward(self):
        self.chartAreaCanvas.stepBeatForward()

    def _stop(self):
        self.chartAreaCanvas.stop()

    def _togglePlay(self):
        self.chartAreaCanvas.togglePlay()

    def _savePreset(self, name: str):
        notes = self.chartAreaCanvas.collectPresetNotes()
        if not notes:
            return
        Presets.addPreset(name, notes)

    def _resolveUiType(self) -> str:
        """UIタイプを解決する（設定: auto/pc/mobile。autoは画面幅で判定）。"""
        value = str(QSettings("BEATiCA", "EDiTOR").value("ui/type", "auto"))
        if value in ("pc", "mobile"):
            return value
        screen = QApplication.primaryScreen()
        width = screen.geometry().width() if screen is not None else Const.WINDOW_WIDTH
        return "mobile" if width < 1100 else "pc"

    def setupWidget(self):
        self.uiType = self._resolveUiType()

        # --- 共通ウィジェット（PC/スマホ共通） ---
        self.chartCanvases: list[ChartViewWidget] = []
        self.chartScrollAreas: list[QScrollArea] = []

        # 楽曲情報編集（詳細）
        self.detailsView = DetailsViewWidget(self.editing)

        # 最初のタイムライン（プライマリ）
        self.chartScrollArea, self.chartAreaCanvas = self._createChartCanvas()

        # 詳細 → アクティブなキャンバスへ動的ディスパッチ（複数タイムライン対応）
        self.detailsView.chartChanged.connect(
            lambda: self.chartAreaCanvas.onChartChanged()
        )
        self.detailsView.zoomChanged.connect(
            lambda v: self.chartAreaCanvas.setZoomFactor(v)
        )
        self.detailsView.snapChanged.connect(
            lambda v: self.chartAreaCanvas.setSnapValue(v)
        )
        self.detailsView.laneDivisionChanged.connect(
            lambda v: self.chartAreaCanvas.setLaneDivision(v)
        )
        self.detailsView.attachSkyNoteRequested.connect(
            lambda: self.chartAreaCanvas.attachSkyNoteToSelection()
        )
        self.detailsView.detachSkyNoteRequested.connect(
            lambda: self.chartAreaCanvas.detachSkyNoteFromSelection()
        )
        self.detailsView.addKnotRequested.connect(
            lambda: self.chartAreaCanvas.addKnot()
        )
        self.detailsView.removeKnotRequested.connect(
            lambda: self.chartAreaCanvas.removeSelectedKnot()
        )
        self.detailsView.skyKnotCurveChanged.connect(
            lambda i, lane_curve, pos_curve: self.chartAreaCanvas.setSkyKnotCurve(
                i, lane_curve, pos_curve
            )
        )
        self.detailsView.otherLayerModeChanged.connect(
            lambda v: self.chartAreaCanvas.setOtherLayerMode(v)
        )
        self.detailsView.gotoMeasureRequested.connect(
            lambda m: self.chartAreaCanvas.goToMeasure(m)
        )
        self.detailsView.speedChanged.connect(
            lambda s: self.chartAreaCanvas.setPlaybackSpeed(s)
        )
        self.detailsView.interpolateHiSpeedRequested.connect(
            lambda: self.chartAreaCanvas.interpolateHiSpeed()
        )
        self.detailsView.savePresetRequested.connect(self._savePreset)
        self.detailsView.applyPresetRequested.connect(
            lambda notes: self.chartAreaCanvas.applyPresetNotes(notes)
        )

        # 正面図
        self.frontViewScrollArea = QScrollArea()
        frontViewCanvas = FrontViewWidget(self.editing, self.chartAreaCanvas)
        self.frontViewScrollArea.setWidget(frontViewCanvas)
        self.frontViewScrollArea.setWidgetResizable(True)

        # 初期の表示設定を反映
        self.chartAreaCanvas.emitViewSettings()
        # 初期はノーツ未選択の状態を表示
        self.detailsView.updateNoteInfo()

        if self.uiType == "mobile":
            self._arrangeMobile()
        else:
            self._arrangePc()

    def _createChartCanvas(self):
        """チャートキャンバス＋スクロール領域を生成し、共通シグナルを配線する。"""
        scrollArea = QScrollArea()
        canvas = ChartViewWidget(self.editing, scrollArea, self.player)
        # モバイルは離しても確定せず、フローティングのボタンで確定/キャンセル
        canvas.confirmPasteOnRelease = self.uiType != "mobile"
        scrollArea.setWidget(canvas)
        scrollArea.setWidgetResizable(False)
        # キャンバスごとのシグナル（全タイムライン共通のスロットへ）
        canvas.viewSettingsChanged.connect(self.onViewSettingsChanged)
        canvas.noteSelectionChanged.connect(self.detailsView.updateNoteInfo)
        canvas.noteSelectionChanged.connect(self._onNoteSelectionChangedForOverlay)
        canvas.playbackStateChanged.connect(self.onPlaybackStateChanged)
        canvas.skyKnotsChanged.connect(self.detailsView.refreshKnotList)
        canvas.clipboardChanged.connect(self.updateEditActions)
        canvas.pasteModeChanged.connect(self._onPasteModeChanged)
        self.chartCanvases.append(canvas)
        self.chartScrollAreas.append(scrollArea)
        return scrollArea, canvas

    def _addTimelineTab(self):
        """新しいタイムライン（チャートビュー）をタブとして追加する。"""
        scrollArea, _canvas = self._createChartCanvas()
        # 正面図タブの前（= タイムラインタブの末尾）に挿入する
        insertAt = len(self.chartCanvases) - 1
        index = self.mobileTabs.insertTab(
            insertAt, scrollArea, f"タイムライン {len(self.chartCanvases)}"
        )
        self.mobileTabs.setCurrentIndex(index)
        self._onMobileTabChanged(index)

    def _arrangePc(self):
        """PC版レイアウト（従来のまま）。"""
        verticalSplitter = QSplitter(Qt.Orientation.Vertical)
        verticalSplitter.addWidget(self.chartScrollArea)
        verticalSplitter.addWidget(self.frontViewScrollArea)
        verticalSplitter.splitterMoved.connect(self.chartAreaCanvas.onResized)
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
        self.setCentralWidget(horizontalSplitter)

    def _arrangeMobile(self):
        """スマホ版レイアウト（複数タイムラインのタブ＋詳細オーバーレイ）。"""
        # タイムライン（チャート）タブ＋正面図タブ
        self.mobileTabs = QTabWidget()
        for i, scrollArea in enumerate(self.chartScrollAreas):
            title = "チャート" if i == 0 else f"タイムライン {i + 1}"
            self.mobileTabs.addTab(scrollArea, title)
        self.mobileTabs.addTab(self.frontViewScrollArea, "正面図")
        self.mobileTabs.currentChanged.connect(self._onMobileTabChanged)

        # タブ一覧グリッド（Chrome風）＋タイムライン追加ボタン
        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.setSpacing(4)
        addTabButton = QPushButton("＋")
        addTabButton.setFixedSize(32, 28)
        addTabButton.clicked.connect(self._addTimelineTab)
        corner_layout.addWidget(addTabButton)
        self._tabGridButton = QPushButton("▦")
        self._tabGridButton.setFixedSize(32, 28)
        self._tabGridButton.clicked.connect(self._showTabGrid)
        corner_layout.addWidget(self._tabGridButton)
        self.mobileTabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)

        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.addWidget(self.mobileTabs)
        self.setCentralWidget(root)

        # 詳細オーバーレイ（選択で自動表示・Xで閉じる）
        self.detailsOverlay = QFrame(root)
        self.detailsOverlay.setStyleSheet("QFrame { background-color: #2b2b2b; }")
        overlay_layout = QVBoxLayout(self.detailsOverlay)
        overlay_layout.setContentsMargins(0, 0, 0, 0)
        overlay_layout.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(8, 4, 8, 4)
        header.addWidget(QLabel("詳細"))
        header.addStretch()
        closeButton = QPushButton("×")
        closeButton.setFixedSize(32, 28)
        closeButton.clicked.connect(self._closeDetailsOverlay)
        header.addWidget(closeButton)
        overlay_layout.addLayout(header)

        overlay_layout.addWidget(self.detailsView)
        self.detailsOverlay.hide()

        # 選択中のフローティングアクション（スマホ・下部中央）
        self.floatingActions = QFrame(root)
        self.floatingActions.setStyleSheet("QFrame { background-color: #3a3a3a; }")
        fa_layout = QHBoxLayout(self.floatingActions)
        fa_layout.setContentsMargins(8, 4, 8, 4)
        fa_copy = QPushButton("コピー")
        fa_copy.clicked.connect(self._copy)
        fa_delete = QPushButton("削除")
        fa_delete.clicked.connect(self._delete)
        fa_layout.addWidget(fa_copy)
        fa_layout.addWidget(fa_delete)
        # 貼り付けモード中の確定/キャンセル
        self.pasteConfirmButton = QPushButton("確定")
        self.pasteConfirmButton.clicked.connect(
            lambda: self.chartAreaCanvas.confirmPaste()
        )
        self.pasteCancelButton = QPushButton("キャンセル")
        self.pasteCancelButton.clicked.connect(
            lambda: self.chartAreaCanvas.cancelPaste()
        )
        self.pasteConfirmButton.hide()
        self.pasteCancelButton.hide()
        fa_layout.addWidget(self.pasteConfirmButton)
        fa_layout.addWidget(self.pasteCancelButton)
        self.floatingActions.hide()

    def _onPasteModeChanged(self, pasting: bool):
        """貼り付けモードの出入りでフローティングのボタンを切替（スマホ）。"""
        confirm = getattr(self, "pasteConfirmButton", None)
        cancel = getattr(self, "pasteCancelButton", None)
        if confirm is None or cancel is None:
            return
        confirm.setVisible(pasting)
        cancel.setVisible(pasting)
        floating = getattr(self, "floatingActions", None)
        if floating is not None:
            if pasting:
                floating.show()
                floating.raise_()
                self._positionFloatingActions()
            elif not self.editing.selectedNotes:
                floating.hide()

    def _closeDetailsOverlay(self):
        overlay = getattr(self, "detailsOverlay", None)
        if overlay is not None:
            overlay.hide()

    def _onNoteSelectionChangedForOverlay(self):
        """スマホ版: ノーツ選択で詳細オーバーレイを自動表示（選択解除で非表示）。"""
        if getattr(self, "uiType", "pc") != "mobile":
            return
        overlay = getattr(self, "detailsOverlay", None)
        if overlay is None:
            return
        if self.editing.selectedNotes:
            width = int(self.width() * 0.7)
            overlay.setGeometry(self.width() - width, 0, width, self.height())
            overlay.show()
            overlay.raise_()
        else:
            overlay.hide()

        # フローティングアクションの表示切替
        floating = getattr(self, "floatingActions", None)
        if floating is not None:
            if self.editing.selectedNotes:
                floating.show()
                floating.raise_()
                self._positionFloatingActions()
            else:
                floating.hide()

    def _positionFloatingActions(self):
        floating = getattr(self, "floatingActions", None)
        if floating is None or not floating.isVisible():
            return
        hint = floating.sizeHint()
        x = max(0, (self.width() - hint.width()) // 2)
        y = max(0, self.height() - hint.height() - 8)
        floating.setGeometry(x, y, hint.width(), hint.height())

    def _showTabGrid(self):
        """タブ一覧をグリッドで表示（Chromeのタブ切替風）。"""
        tabs = self.mobileTabs
        old = getattr(self, "_tabGrid", None)
        if old is not None:
            old.close()
            self._tabGrid = None
            return

        grid = QFrame(self.mobileTabs)
        grid.setStyleSheet("QFrame { background-color: #2b2b2b; }")
        gl = QGridLayout(grid)
        gl.setContentsMargins(8, 8, 8, 8)
        gl.setSpacing(6)
        for i in range(tabs.count()):
            button = QPushButton(tabs.tabText(i))
            button.setMinimumSize(120, 48)
            button.clicked.connect(lambda _=False, idx=i: self._selectTab(idx))
            gl.addWidget(button, i // 3, i % 3)

        self._tabGrid = grid
        grid.move(
            self._tabGridButton.mapTo(
                self.mobileTabs, QPoint(0, self._tabGridButton.height())
            )
        )
        grid.show()
        grid.raise_()

    def _selectTab(self, index: int):
        self.mobileTabs.setCurrentIndex(index)
        grid = getattr(self, "_tabGrid", None)
        if grid is not None:
            grid.close()
            self._tabGrid = None

    def _onMobileTabChanged(self, index: int):
        """タブ切替でアクティブなタイムライン（キャンバス）を更新。"""
        canvases = getattr(self, "chartCanvases", [])
        if 0 <= index < len(canvases):
            self.chartAreaCanvas = canvases[index]
            self.updateEditActions()
            self.chartAreaCanvas.syncWidth()

    def onViewSettingsChanged(self, zoom: float, snap: int, laneDivision: int):
        # ホイール等での変更を表示設定コンボへ反映（タイトル表示は廃止）
        self.detailsView.updateViewSettings(zoom, snap, laneDivision)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.chartAreaCanvas.syncWidth()
        # スマホ版の詳細オーバーレイを中央の右70%に配置
        overlay = getattr(self, "detailsOverlay", None)
        if overlay is not None and overlay.isVisible():
            width = int(self.width() * 0.7)
            overlay.setGeometry(self.width() - width, 0, width, self.height())
            overlay.raise_()
        self._positionFloatingActions()

    def keyPressEvent(self, event: QKeyEvent):
        # Android の戻るキーでアプリを終了（保存確認を挟む）
        if event.key() == Qt.Key.Key_Back:
            self.close()
            return

        if event.key() == Qt.Key.Key_Space:
            self.chartAreaCanvas.togglePlay()
            return

        # 貼り付けモード中の Esc はキャンセル
        if (
            event.key() == Qt.Key.Key_Escape
            and self.chartAreaCanvas.pasteData is not None
        ):
            self.chartAreaCanvas.cancelPaste()
            return

        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        key = event.key()

        if ctrl and key == Qt.Key.Key_Z:
            self.chartAreaCanvas.undo()
        elif ctrl and key == Qt.Key.Key_Y:
            self.chartAreaCanvas.redo()
        elif ctrl and key == Qt.Key.Key_A:
            self.chartAreaCanvas.selectAllNotes()
        elif ctrl and key == Qt.Key.Key_C:
            self.chartAreaCanvas.copySelectedNotes()
        elif ctrl and key == Qt.Key.Key_V:
            self.chartAreaCanvas.pasteNotes()
        elif key == Qt.Key.Key_Delete:
            self.chartAreaCanvas.deleteSelectedNotes()


if __name__ == "__main__":
    # Android のみ Qt のプラグインパスを明示する（iOS はアプリバンドルから解決）
    if IS_ANDROID:
        dirname = os.path.dirname(PySide6.__file__)
        plugin_path = os.path.join(dirname, "plugins", "platforms")
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = plugin_path

    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(53, 53, 53))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.Base, QColor(35, 35, 35))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(53, 53, 53))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(25, 25, 25))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.Text, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.Button, QColor(53, 53, 53))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(255, 0, 0))
    palette.setColor(QPalette.ColorRole.Link, QColor(42, 130, 218))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(42, 130, 218))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(35, 35, 35))
    app.setPalette(palette)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())
