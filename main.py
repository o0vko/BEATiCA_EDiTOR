import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from etc import diagnostics

# 重い import より前に、iOS の未捕捉例外をログへ残す
diagnostics.install()

import PySide6
from PySide6.QtCore import QFile, QFileInfo, QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QIcon,
    QKeyEvent,
    QPalette,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from etc import constants as Const
from objects import presets as Presets
from objects.audio_engine import AudioEngine
from objects.chart import Chart, Difficulty, isValidChartId
from objects.edit import EditingChart, EditMode
from objects.note import Change, Layer
from objects.serialize import (
    loadBinary,
    loadProject,
    loadProjectBundle,
    saveBinary,
    saveProject,
    saveProjectBundle,
)
from objects.types import FixedInteger
from widgets.file_dialogs import FileDialogController
from widgets.settings_view import SettingsDialog, applySavedAudioSettings
from widgets.timeline_tab import TimelineTab

ICON_SIZES = {"small": 20, "medium": 32, "large": 48}

# 最近開いた譜面（MMW4CC/MMW4UCと同じく最大10件、新しい順）
RECENT_PROJECTS_KEY = "recent/projects"
MAX_RECENT_PROJECTS = 10

# エディタのプロジェクト形式。.beaprojx も .beaproj と同じく
# 「開いてそのまま上書き保存できるプロジェクト」として扱う。
PROJECT_SUFFIXES = (".beaproj", ".beaprojx")
PROJECT_FILTER = "BEATiCA Project (*.beaproj *.beaprojx)"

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
        # 最近開いた譜面（ファイルメニューに表示する）
        self.recentMenu: QMenu | None = None
        self.recentProjectPaths: list[str] = []
        # 終了時の保存確認用（初期状態は保存済み扱い）
        self._savedFingerprint = self._chartFingerprint()
        # 非同期ファイルダイアログ
        self._pendingFileAction: str | None = None
        self._saveAsBundle = False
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

        saveProjectAction = QAction("保存", self)
        saveProjectAction.setShortcut("Ctrl+S")
        saveProjectAction.triggered.connect(self.saveProject)
        fileMenu.addAction(saveProjectAction)

        saveProjectAsAction = QAction("名前をつけて保存 (.beaproj)", self)
        saveProjectAsAction.setShortcut("Ctrl+Shift+S")
        saveProjectAsAction.triggered.connect(self.saveProjectAs)
        fileMenu.addAction(saveProjectAsAction)

        saveProjectBundleAsAction = QAction(
            "名前をつけて保存 (.beaprojx)", self
        )
        saveProjectBundleAsAction.triggered.connect(self.saveProjectBundleAs)
        fileMenu.addAction(saveProjectBundleAsAction)

        loadProjectAction = QAction(
            "プロジェクトを開く (.beaproj / .beaprojx)", self
        )
        loadProjectAction.setShortcut("Ctrl+O")
        loadProjectAction.triggered.connect(self.loadProject)
        fileMenu.addAction(loadProjectAction)

        fileMenu.addSeparator()
        self.recentMenu = fileMenu.addMenu("最近開いた譜面")
        self.recentProjectPaths = self._readRecentProjects()
        self._refreshRecentMenu()
        fileMenu.addSeparator()

        importMenu = fileMenu.addMenu("インポート")
        importBeaAction = QAction("BEATiCA譜面 (.bea)", self)
        importBeaAction.triggered.connect(self.importBinary)
        importMenu.addAction(importBeaAction)
        importBundleAction = QAction(
            "BEATiCAバンドル (.beaprojx) を開く", self
        )
        importBundleAction.triggered.connect(self.importBundle)
        importMenu.addAction(importBundleAction)

        exportMenu = fileMenu.addMenu("エクスポート")
        exportBeaAction = QAction("BEATiCA譜面 (.bea)", self)
        exportBeaAction.triggered.connect(self.exportBinary)
        exportMenu.addAction(exportBeaAction)
        exportBundleAction = QAction("BEATiCAバンドル (.beaprojx)", self)
        exportBundleAction.triggered.connect(self.exportBundle)
        exportMenu.addAction(exportBundleAction)
        exportChartImageAction = QAction("譜面画像 (.png)", self)
        exportChartImageAction.triggered.connect(self.exportChartImage)
        exportMenu.addAction(exportChartImageAction)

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
        editMenu.addAction(self.undoAction)
        editMenu.addAction(self.redoAction)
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
        # （各タイムラインタブ生成時にキャンバスごとに接続する）

        # 表示
        viewMenu = QMenu("表示", self)
        menubar.addMenu(viewMenu)
        self._viewMenuActions: dict[object, QAction] = {}
        if self._mobileTabMode or self._mobileSplitterMode:
            # モバイル: 内側タブの切替
            viewActionGroup = QActionGroup(self)
            viewActionGroup.setExclusive(True)
            if self._mobileTabMode:
                # 3タブ: タイムライン / 詳細（正面図はメニューに含めない）
                tab_items = ((0, "タイムライン"), (2, "詳細"))
            else:
                # スプリッタ: タイムライン / 正面図（詳細は右側で常時表示）
                tab_items = ((0, "タイムライン"), (1, "正面図"))
            for index, label in tab_items:
                action = QAction(label, self)
                action.setCheckable(True)
                action.triggered.connect(
                    lambda checked, i=index: (
                        self._selectInnerTab(i) if checked else None
                    )
                )
                viewActionGroup.addAction(action)
                viewMenu.addAction(action)
                self._viewMenuActions[index] = action
        else:
            # PC: アクティブタブ内のウィジェット表示オンオフ
            for kind, label in (
                ("timeline", "チャート"),
                ("front", "正面図"),
                ("details", "詳細"),
            ):
                action = QAction(label, self)
                action.setCheckable(True)
                action.setChecked(True)
                action.triggered.connect(
                    lambda checked, k=kind: self._setViewVisible(k, checked)
                )
                viewMenu.addAction(action)
                self._viewMenuActions[kind] = action
        self._syncViewMenu()

        self.updateEditActions()

    def settingsAction(self):
        dialog = SettingsDialog(self.player, self)
        dialog.autosaveIntervalChanged.connect(self.onAutosaveIntervalChanged)
        dialog.iconSizeChanged.connect(lambda _key: self.applyIconSize())
        dialog.toolbarPosChanged.connect(self.onToolbarPosChanged)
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
            self.saveProject()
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

        data_dir = writableDataDir()

        # 既にローカル実ファイルとして読めるならそのまま。
        # ただし iOS のドキュメントピッカーが返すセキュリティスコープ付きURLは
        # ダイアログ終了後にアクセス権が失効するため、アプリのデータフォルダ
        # （imports/ 等）に実体をコピーしないと後から読めない（波形も出ない）。
        # そのため iOS では「既にアプリ内」の場合のみ shortcuts を許可する。
        try:
            candidate = Path(path)
            if candidate.is_file():
                if not IS_IOS:
                    return path
                # アプリの書き込み可能ディレクトリ配下ならそのまま
                resolved = candidate.resolve()
                base = data_dir.resolve()
                if resolved == base or base in resolved.parents:
                    return path
        except OSError:
            pass

        src = QFile(path)
        if not src.open(QFile.OpenModeFlag.ReadOnly):
            return path  # 開けなければ呼び出し側のエラー処理に任せる

        import_dir = data_dir / "imports"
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

    def _startSaveProject(self, bundle: bool = False):
        self._pendingFileAction = "saveProject"
        self._saveAsBundle = bundle
        base = writableDataDir()
        suffix = ".beaprojx" if bundle else ".beaproj"
        if self.currentProjectPath:
            suggested = str(self.currentProjectPath.with_suffix(suffix))
        else:
            suggested = str(base / f"untitled{suffix}")
        name_filter = (
            "BEATiCA Project Bundle (*.beaprojx)"
            if bundle
            else "BEATiCA Project (*.beaproj)"
        )
        self.fileDialogs.saveFile(
            self,
            "プロジェクトを保存",
            name_filter,
            suggested,
            directory=str(base),
            defaultSuffix=suffix,
        )

    def _startLoadProject(self):
        self._pendingFileAction = "loadProject"
        self.fileDialogs.openFile(
            self,
            "プロジェクトを開く",
            PROJECT_FILTER,
            directory=str(writableDataDir()),
        )

    def _startImportBinary(self):
        self._pendingFileAction = "importBinary"
        self.fileDialogs.openFile(
            self,
            "BEATiCA譜面をインポート",
            "BEATiCA Chart (*.bea)",
            directory=str(writableDataDir()),
        )

    def _startImportBundle(self):
        self._pendingFileAction = "importBundle"
        self.fileDialogs.openFile(
            self,
            "BEATiCAバンドルを開く",
            "BEATiCA Bundle (*.beaprojx)",
            directory=str(writableDataDir()),
        )

    def _startExportBinary(self):
        self._pendingFileAction = "exportBinary"
        self.fileDialogs.saveFile(
            self,
            "BEATiCA譜面をエクスポート",
            "BEATiCA Chart (*.bea)",
            str(writableDataDir() / "chart.bea"),
            directory=str(writableDataDir()),
            defaultSuffix="bea",
        )

    def _startExportBundle(self):
        self._pendingFileAction = "exportBundle"
        base = writableDataDir()
        if self.currentProjectPath is not None:
            suggested = str(self.currentProjectPath.with_suffix(".beaprojx"))
        else:
            suggested = str(base / "untitled.beaprojx")
        self.fileDialogs.saveFile(
            self,
            "BEATiCAバンドルをエクスポート",
            "BEATiCA Bundle (*.beaprojx)",
            suggested,
            directory=str(base),
            defaultSuffix="beaprojx",
        )

    def importAudio(self):
        self._startOpenAudio()

    def importBinary(self):
        self._startImportBinary()

    def importBundle(self):
        self._startImportBundle()

    def _importBinaryFile(self, path: str):
        """譜面バイナリ(.bea)を読み込む（音声は現在のものを維持）。"""
        local = self._ensureLocalFile(path)
        chart = loadBinary(Path(local))
        self.editing.loadChart(chart)
        # .beaはプロジェクトファイルではないので、保存先は未設定にする
        self.currentProjectPath = None
        self._refreshAllTimelineViews()
        for tab in self.timelineTabs:
            tab.canvas.seekToChartStart()
        # インポート直後の状態を保存済み基準にする（編集後は終了確認が出る）
        self.markSaved()

    def _importBundleFile(self, path: str):
        """音声込みバンドル(.beaprojx)をプロジェクトとして開く。

        以前の「インポート」メニューとの互換用。.beaprojx は保存先を持つ
        プロジェクトとして扱うため、読み込み後に保存すると同じ .beaprojx に
        上書きされる。
        """
        self._loadProjectFile(path)

    def _exportBundleTo(self, path: Path) -> bool:
        try:
            saveProjectBundle(self.editing.chart, path, self.bgmPath)
        except Exception as e:  # noqa: BLE001
            diagnostics.log(
                f"[saveProjectBundle failed] path={path}\n"
                + traceback.format_exc()
            )
            QMessageBox.warning(
                self,
                "エクスポートに失敗しました",
                "バンドルを書き込めませんでした。\n\n"
                f"{path}\n\n{e}",
            )
            return False
        return True

    def _startExportChartImage(self):
        self._pendingFileAction = "exportChartImage"
        base = writableDataDir()
        chart_id = self.editing.chart.id or "chart"
        self.fileDialogs.saveFile(
            self,
            "譜面画像を保存",
            "PNG画像 (*.png)",
            str(base / f"{chart_id}.png"),
            directory=str(base),
            defaultSuffix="png",
        )

    def _exportChartImageTo(self, path: Path) -> bool:
        try:
            from widgets.chart_image import renderChartImagePng

            png = renderChartImagePng(
                self.editing.chart, self.editing.activeLayerId
            )
            path.write_bytes(png)
        except Exception as e:  # noqa: BLE001
            diagnostics.log(
                f"[exportChartImage failed] path={path}\n"
                + traceback.format_exc()
            )
            QMessageBox.warning(
                self,
                "譜面画像を書き出せませんでした",
                "画像を生成できませんでした。\n\n"
                f"{path}\n\n{e}",
            )
            return False
        return True

    def _chartImageFilename(self) -> str:
        chart_id = self.editing.chart.id or "chart"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"{chart_id}_{stamp}.png"

    def _saveChartImageToGallery(self) -> bool:
        """スマホの写真アルバムへ直接保存する。失敗したら False。"""
        try:
            from objects.mobile_gallery import saveImageToGallery
            from widgets.chart_image import renderChartImagePng

            png = renderChartImagePng(
                self.editing.chart, self.editing.activeLayerId
            )
            if saveImageToGallery(png, self._chartImageFilename()):
                QMessageBox.information(
                    self,
                    "譜面画像",
                    "写真アルバムへの保存を開始しました。"
                    if IS_IOS
                    else "写真アルバムに保存しました。",
                )
                return True
            QMessageBox.warning(
                self,
                "譜面画像",
                "アルバムに保存できませんでした。\n"
                "ファイルとして保存します。",
            )
        except Exception as e:  # noqa: BLE001
            diagnostics.log(
                "[saveChartImageToGallery failed]\n"
                + traceback.format_exc()
            )
            QMessageBox.warning(
                self,
                "譜面画像",
                "アルバムに保存できませんでした。\n"
                "ファイルとして保存します。\n\n"
                f"{e}",
            )
        return False

    def exportChartImage(self):
        if (IS_ANDROID or IS_IOS) and self._saveChartImageToGallery():
            return
        self._startExportChartImage()

    def exportBundle(self):
        self._startExportBundle()

    def _saveProjectTo(self, path: Path) -> bool:
        """指定パスへ保存し、保存済み状態にする。失敗したら False を返す。

        `.beaprojx` は音声を同梱する ZIP バンドル、`.beaproj` は音声パスを
        持つ JSON プロジェクトとして保存する。
        """
        try:
            if path.suffix.lower() == ".beaprojx":
                saveProjectBundle(self.editing.chart, path, self.bgmPath)
            else:
                saveProject(self.editing.chart, path, self.bgmPath)
        except Exception as e:  # noqa: BLE001
            diagnostics.log(
                f"[saveProject failed] path={path}\n" + traceback.format_exc()
            )
            self._closeAfterSave = False
            QMessageBox.warning(
                self,
                "保存に失敗しました",
                f"プロジェクトを書き込めませんでした。\n\n{path}\n\n{e}",
            )
            return False
        self.currentProjectPath = path
        self.markSaved()
        self._rememberRecentProject(path)
        return True

    def _closeAfterSaveIfNeeded(self):
        if not self._closeAfterSave:
            return
        self._closeAfterSave = False
        # closeEvent から直接 close() するとネストするため次ループで閉じる
        QTimer.singleShot(0, self.close)

    def saveProject(self):
        """保存: ファイル済みなら上書き、未保存なら「名前をつけて保存」。"""
        if self.currentProjectPath is not None:
            if self._saveProjectTo(self.currentProjectPath):
                self._closeAfterSaveIfNeeded()
            return
        self.saveProjectAs()

    def saveProjectAs(self):
        """「名前をつけて保存 (.beaproj)」: JSONプロジェクトとして保存。"""
        self._startSaveProject(bundle=False)

    def saveProjectBundleAs(self):
        """「名前をつけて保存 (.beaprojx)」: 音声込みバンドルとして保存。"""
        self._startSaveProject(bundle=True)

    def loadProject(self):
        self._startLoadProject()

    # --- 最近開いた譜面 ---
    @staticmethod
    def _recentPathKey(path: str | Path) -> str:
        try:
            return os.path.normcase(os.path.abspath(os.fspath(path)))
        except (OSError, TypeError):
            return str(path)

    def _readRecentProjects(self) -> list[str]:
        raw = QSettings("BEATiCA", "EDiTOR").value(
            RECENT_PROJECTS_KEY, ""
        )
        paths: list[str] = []
        if isinstance(raw, (list, tuple)):
            paths = [str(path) for path in raw]
        elif raw:
            try:
                data = json.loads(str(raw))
            except (TypeError, ValueError):
                data = []
            if isinstance(data, list):
                paths = [str(path) for path in data if path]

        result: list[str] = []
        seen: set[str] = set()
        for path in paths:
            if not path:
                continue
            key = self._recentPathKey(path)
            if key in seen:
                continue
            seen.add(key)
            result.append(path)
        return result[:MAX_RECENT_PROJECTS]

    def _writeRecentProjects(self):
        settings = QSettings("BEATiCA", "EDiTOR")
        settings.setValue(
            RECENT_PROJECTS_KEY,
            json.dumps(self.recentProjectPaths, ensure_ascii=False),
        )
        settings.sync()

    def _rememberRecentProject(self, path: str | Path):
        text = str(path)
        if not text:
            return
        key = self._recentPathKey(text)
        self.recentProjectPaths = [
            entry
            for entry in self.recentProjectPaths
            if self._recentPathKey(entry) != key
        ]
        self.recentProjectPaths.insert(0, text)
        del self.recentProjectPaths[MAX_RECENT_PROJECTS:]
        self._writeRecentProjects()
        self._refreshRecentMenu()

    def _removeRecentProject(self, path: str):
        key = self._recentPathKey(path)
        self.recentProjectPaths = [
            entry
            for entry in self.recentProjectPaths
            if self._recentPathKey(entry) != key
        ]
        self._writeRecentProjects()
        self._refreshRecentMenu()

    def _clearRecentProjects(self):
        self.recentProjectPaths = []
        self._writeRecentProjects()
        self._refreshRecentMenu()

    def _refreshRecentMenu(self):
        menu = self.recentMenu
        if menu is None:
            return
        # メニュー項目のtriggered中にclear()でアクションを即時削除すると
        # 送信元が消えるため、removeAction + deleteLater で入れ替える。
        for action in menu.actions():
            menu.removeAction(action)
            action.deleteLater()

        if not self.recentProjectPaths:
            emptyAction = menu.addAction("（履歴なし）")
            emptyAction.setEnabled(False)
        else:
            for path in self.recentProjectPaths:
                # "&" はメニューのニーモニックになるのでエスケープする
                action = menu.addAction(path.replace("&", "&&"))
                action.setToolTip(path)
                action.triggered.connect(
                    lambda checked=False, p=path: self._loadRecentProject(p)
                )
        menu.addSeparator()
        clearAction = menu.addAction("履歴をクリア")
        clearAction.setEnabled(bool(self.recentProjectPaths))
        if self.recentProjectPaths:
            clearAction.triggered.connect(self._clearRecentProjects)

    def _loadProjectBundleAt(self, local: str) -> tuple[Chart, str]:
        """ローカルの .beaprojx を読み込み、音声を imports/ に展開する。"""
        import_dir = writableDataDir() / "imports"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        extract_dir = import_dir / f"{stamp}_{Path(local).stem}"
        return loadProjectBundle(Path(local), extract_dir)

    def _loadProjectFile(self, path: str | Path):
        """プロジェクト（.beaproj / .beaprojx）を読み込み、履歴へ登録する。"""
        local = self._ensureLocalFile(str(path))
        local_path = Path(local)
        if local_path.suffix.lower() == ".beaprojx":
            chart, bgm = self._loadProjectBundleAt(local)
            local_bgm = bgm
        else:
            chart, bgm = loadProject(local_path)
            local_bgm = self._ensureLocalFile(bgm) if bgm else ""
        self.editing.loadChart(chart)
        self.currentProjectPath = local_path
        if local_bgm:
            self.bgmPath = local_bgm
            self.player.setSource(QUrl.fromLocalFile(local_bgm))
        else:
            self.bgmPath = None
            self.player.setSource(QUrl())
        self._refreshAllTimelineViews()
        # 読み込み後は1小節の1拍目（スナップ位置）へ移動する
        for tab in self.timelineTabs:
            tab.canvas.seekToChartStart()
        self.markSaved()
        self._rememberRecentProject(self.currentProjectPath)

    def _loadRecentProject(self, path: str):
        if not Path(path).is_file():
            answer = QMessageBox.question(
                self,
                "ファイルが見つかりません",
                "最近開いた譜面が見つかりません。\n\n"
                f"{path}\n\n"
                "最近開いた譜面のリストから削除しますか？",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._removeRecentProject(path)
            return

        try:
            self._loadProjectFile(path)
        except Exception as e:  # noqa: BLE001
            diagnostics.log(
                f"[recent project load failed] path={path}\n"
                + traceback.format_exc()
            )
            QMessageBox.warning(
                self,
                "ファイル操作に失敗しました",
                "プロジェクトを読み込めませんでした。\n\n"
                f"{path}\n\n{e}",
            )

    def exportBinary(self):
        self._startExportBinary()

    def _onFileRejected(self):
        self._pendingFileAction = None
        self._saveAsBundle = False
        if self._closeAfterSave:
            # 保存されなかったので終了は中止
            self._closeAfterSave = False

    @staticmethod
    def _projectPathWithSuffix(path: str | Path, suffix: str) -> Path:
        """保存先にプロジェクト拡張子を付ける（既存の別拡張子は置換）。"""
        target = Path(path)
        current = target.suffix.lower()
        if current == suffix:
            return target
        if current in PROJECT_SUFFIXES:
            return target.with_suffix(suffix)
        return target.with_name(target.name + suffix)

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
                suffix = ".beaprojx" if self._saveAsBundle else ".beaproj"
                self._saveAsBundle = False
                target = self._projectPathWithSuffix(path, suffix)
                if self._saveProjectTo(target):
                    self._closeAfterSaveIfNeeded()
            elif action == "loadProject":
                self._loadProjectFile(path)
            elif action == "importBinary":
                self._importBinaryFile(path)
            elif action == "importBundle":
                self._importBundleFile(path)
            elif action == "exportBinary":
                target = path if path.lower().endswith(".bea") else f"{path}.bea"
                saveBinary(self.editing.chart, Path(target))
            elif action == "exportBundle":
                target = (
                    path
                    if path.lower().endswith(".beaprojx")
                    else f"{path}.beaprojx"
                )
                self._exportBundleTo(Path(target))
            elif action == "exportChartImage":
                target = (
                    path if path.lower().endswith(".png") else f"{path}.png"
                )
                self._exportChartImageTo(Path(target))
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
        # 譜面IDが未入力・不正な間はオートセーブしない
        if not isValidChartId(self.editing.chart.id):
            return
        folder = writableDataDir() / "autosaves"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # オートセーブは本番形式 (.bea) で保存する。
        # .bea は音声やエディタ専用情報を含まないため、復元時は
        # 「インポート > BEATiCA譜面」から開く。
        saveBinary(self.editing.chart, folder / f"autosave_{stamp}.bea")

    def _addToolBar(self, bar):
        """ツールバーを設定位置（上/下）に追加する。

        既定は下部（スマホ向け）。設定 ``ui/toolbarPos`` が ``top`` なら上部。
        """
        area = self._toolbarArea()
        self.addToolBar(area, bar)

    def _toolbarArea(self) -> Qt.ToolBarArea:
        pos = str(QSettings("BEATiCA", "EDiTOR").value("ui/toolbarPos", "top"))
        # 既定は上。"bottom" のときのみ下。
        if pos == "bottom":
            return Qt.ToolBarArea.BottomToolBarArea
        return Qt.ToolBarArea.TopToolBarArea

    def onToolbarPosChanged(self, key: str):
        """ツールバーの上下を即時反映する。"""
        area = (
            Qt.ToolBarArea.BottomToolBarArea
            if key == "bottom"
            else Qt.ToolBarArea.TopToolBarArea
        )
        for name in ("toolbar", "touchBar", "playbackBar"):
            bar = getattr(self, name, None)
            if bar is not None:
                self.addToolBar(area, bar)

    def setupToolbar(self):
        toolbar = QToolBar("メインツールバー", self)
        self.toolbar = toolbar
        self._addToolBar(toolbar)

        # Undo / Redo（メニュー・メインツールバー・タッチバーで共有）
        self.undoAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "undo.png")),
            "元に戻す",
            self,
        )
        self.undoAction.setShortcut("Ctrl+Z")
        self.undoAction.setToolTip("元に戻す (Ctrl+Z)")
        self.undoAction.setEnabled(False)
        self.undoAction.triggered.connect(self._undo)
        toolbar.addAction(self.undoAction)

        self.redoAction = QAction(
            QIcon(Const.assetPath("images", "icons", "toolbar", "redo.png")),
            "やり直し",
            self,
        )
        self.redoAction.setShortcut("Ctrl+Y")
        self.redoAction.setToolTip("やり直し (Ctrl+Y)")
        self.redoAction.setEnabled(False)
        self.redoAction.triggered.connect(self._redo)
        toolbar.addAction(self.redoAction)

        toolbar.addSeparator()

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
                QIcon(Const.assetPath("images", "icons", "damage_note.png")),
                "ダメージノーツを配置",
                EditMode.DAMAGE_NOTE,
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

        touchBar.addAction(self.undoAction)
        touchBar.addAction(self.redoAction)
        self.touchUndoAction = self.undoAction
        self.touchRedoAction = self.redoAction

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

        # 再生位置（MMW4CC/MMW4UCと同じ 分:秒:センチ秒 表示）
        self.playbackTimeLabel = QLabel("00:00:00")
        timeFont = QFont("Monospace")
        timeFont.setStyleHint(QFont.StyleHint.Monospace)
        self.playbackTimeLabel.setFont(timeFont)
        self.playbackTimeLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.playbackTimeLabel.setToolTip("再生位置 (分:秒:センチ秒)")
        self.playbackTimeLabel.setMinimumWidth(
            self.playbackTimeLabel.fontMetrics().horizontalAdvance("00:00:00")
            + 16
        )
        playbackBar.addWidget(self.playbackTimeLabel)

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
        self._updatePlaybackTimeLabel()

    def onSnapIgnoreToggled(self, checked: bool):
        self.chartAreaCanvas.forceNoSnap = checked

    def onPlaybackStateChanged(self, playing: bool):
        iconName = "pause" if playing else "play_pause"
        self.playPauseAction.setIcon(
            QIcon(Const.assetPath("images", "icons", "toolbar", f"{iconName}.png"))
        )

    @staticmethod
    def _formatPlaybackTime(seconds: float) -> str:
        """秒を MMW4CC/MMW4UC 風の 分:秒:センチ秒 へ変換する。"""
        totalCs = max(0, int(seconds * 100))
        minutes, remainder = divmod(totalCs, 6000)
        secs, cs = divmod(remainder, 100)
        return f"{minutes:02d}:{secs:02d}:{cs:02d}"

    def _updatePlaybackTimeLabel(self):
        label = getattr(self, "playbackTimeLabel", None)
        if label is None:
            return
        canvas = getattr(self, "chartAreaCanvas", None)
        seconds = canvas.smoothTime if canvas is not None else 0.0
        label.setText(self._formatPlaybackTime(seconds))

    def _onPlaybackAdvanced(self, tab: TimelineTab):
        if tab is getattr(self, "_activeTimelineTab", None):
            self._updatePlaybackTimeLabel()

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
        # ノーツ選択中は種類を適用（タップ/トレース/フリック/ダメージ/スカイ）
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
        self.selectAllAction.setEnabled(
            bool(cv.editing.chart.notes or cv.editing.chart.longNotes)
        )
        # Undo/Redoは履歴の有無で有効化（空popを防ぐ）
        if hasattr(self, "undoAction"):
            self.undoAction.setEnabled(cv.editing.canUndo())
            self.redoAction.setEnabled(cv.editing.canRedo())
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
        self.mobileDetailsMode = str(
            QSettings("BEATiCA", "EDiTOR").value("ui/mobileDetails", "tab")
        )
        # スマホの詳細表示: タブ（3タブ）かスプリッタ（タイムライン/正面図はタブ＋詳細）か
        self._mobileTabMode = (
            self.uiType == "mobile" and self.mobileDetailsMode == "tab"
        )
        self._mobileSplitterMode = (
            self.uiType == "mobile" and self.mobileDetailsMode == "splitter"
        )

        # タイムラインタブ: 各タブがタイムライン/正面図/詳細の内側タブを持つ
        self.timelineTabs: list[TimelineTab] = []
        self.timelineTabWidget = QTabWidget()
        self.timelineTabWidget.setTabsClosable(True)
        # タブが溢れたらタブバー左右のスクロールボタンで移動できるようにする
        tabBar = self.timelineTabWidget.tabBar()
        if hasattr(tabBar, "setUsesScrollButtons"):
            tabBar.setUsesScrollButtons(True)
        self.timelineTabWidget.tabCloseRequested.connect(self._closeTimelineTab)
        self.timelineTabWidget.currentChanged.connect(self._onTimelineTabChanged)

        self._addTimelineTab()
        self._arrangeTabs()
        self._onTimelineTabChanged(0)

    def _createTimelineTab(self) -> TimelineTab:
        tab = TimelineTab(
            self.editing, self.player, self.uiType, self.mobileDetailsMode
        )
        tab.chartChanged.connect(lambda t=tab: self._onTimelineChartChanged(t))
        # グローバルなツールバー/オーバーレイ状態はアクティブタブに追従
        tab.canvas.noteSelectionChanged.connect(self._updateEditActionsSafe)
        tab.canvas.noteSelectionChanged.connect(self._onNoteSelectionChangedForOverlay)
        tab.canvas.clipboardChanged.connect(self._updateEditActionsSafe)
        tab.canvas.playbackStateChanged.connect(self.onPlaybackStateChanged)
        tab.canvas.playbackAdvanced.connect(
            lambda t=tab: self._onPlaybackAdvanced(t)
        )
        tab.canvas.chartEdited.connect(self._updateEditActionsSafe)
        tab.canvas.pasteModeChanged.connect(self._onPasteModeChanged)
        if tab.innerTabs is not None:
            tab.innerTabs.currentChanged.connect(
                lambda _i, t=tab: self._onTimelineInnerTabChanged(t)
            )
        return tab

    def _addTimelineTab(self):
        """新しいタイムラインタブ（タイムライン/正面図/詳細）を追加する。"""
        previous = getattr(self, "_activeTimelineTab", None)
        tab = self._createTimelineTab()
        if previous is not None and self.uiType != "mobile":
            # PC はスプリッタ表示のオンオフを現在のタブに合わせる
            for kind in ("timeline", "front", "details"):
                tab.setViewVisible(kind, previous.isViewVisible(kind))
        self.timelineTabs.append(tab)
        index = self.timelineTabWidget.addTab(tab, "")
        self._updateTimelineTabTitles()
        self.timelineTabWidget.setCurrentIndex(index)

    def _updateTimelineTabTitles(self):
        for i in range(self.timelineTabWidget.count()):
            title = "チャート" if i == 0 else f"タイムライン {i + 1}"
            self.timelineTabWidget.setTabText(i, title)

    def _closeTimelineTab(self, index: int):
        """外側タイムラインタブを閉じる（最後の1つは閉じない）。"""
        if self.timelineTabWidget.count() <= 1:
            return
        tab = self.timelineTabWidget.widget(index)
        if tab is None:
            return
        self.timelineTabWidget.blockSignals(True)
        self.timelineTabWidget.removeTab(index)
        if tab in self.timelineTabs:
            self.timelineTabs.remove(tab)
        self.timelineTabWidget.blockSignals(False)
        tab.deleteLater()
        self._updateTimelineTabTitles()
        self._onTimelineTabChanged(self.timelineTabWidget.currentIndex())

    def _onTimelineTabChanged(self, index: int):
        """外側タブ切替でアクティブなキャンバス/詳細/正面図を更新。"""
        tabs = getattr(self, "timelineTabs", [])
        if not (0 <= index < len(tabs)):
            return
        tab = tabs[index]
        self._activeTimelineTab = tab
        self.chartAreaCanvas = tab.canvas
        self.chartScrollArea = tab.scrollArea
        self.detailsView = tab.detailsView
        self.frontViewScrollArea = tab.frontViewArea
        for i, other in enumerate(tabs):
            other.setActive(i == index)
        tab.detailsView.updateNoteInfo()
        tab.detailsView.refreshPresetList()
        tab.canvas.emitViewSettings()
        tab.canvas.onChartChanged()
        tab.canvas.syncWidth()
        self._syncViewMenu()
        self._updateEditActionsSafe()
        self._onNoteSelectionChangedForOverlay()
        self._onPasteModeChanged(tab.canvas.pasteData is not None)
        self._updatePlaybackTimeLabel()
        QTimer.singleShot(0, tab.canvas.syncWidth)

    def _onTimelineInnerTabChanged(self, tab: TimelineTab):
        if tab.innerTabs is None:
            return
        if getattr(self, "_activeTimelineTab", None) is not tab:
            return
        self._syncViewMenu()
        if tab.innerTabs.currentIndex() == 0:
            QTimer.singleShot(0, tab.canvas.syncWidth)
        elif tab.innerTabs.currentIndex() == 1:
            tab.frontView.update()
        else:
            # 表示設定タブを開いたときにアクティブキャンバスの値を反映
            tab.canvas.emitViewSettings()
            tab.detailsView.refreshPresetList()

    def _onTimelineChartChanged(self, source_tab: TimelineTab):
        """1つの詳細ビューからの譜面変更を全タイムラインタブへ反映する。"""
        for tab in self.timelineTabs:
            tab.canvas.onChartChanged()
            if tab is not source_tab:
                tab.detailsView.updateNoteInfo()
                tab.detailsView.refreshLayerList()
                tab.detailsView.refreshChartInfo()

    def _refreshAllTimelineViews(self):
        """読込等で譜面全体が変わったときに全タブの表示を更新する。"""
        for tab in self.timelineTabs:
            tab.canvas.onChartChanged()
            tab.detailsView.updateNoteInfo()
            tab.detailsView.refreshLayerList()
            tab.detailsView.refreshChartInfo()

    def _updateEditActionsSafe(self):
        # setupWidget はツールバー/メニューより前に走るため、未生成なら何もしない
        if hasattr(self, "copyAction"):
            self.updateEditActions()

    def _syncViewMenu(self):
        actions = getattr(self, "_viewMenuActions", None)
        tab = getattr(self, "_activeTimelineTab", None)
        if not actions or tab is None:
            return
        if self.uiType == "mobile":
            if tab.innerTabs is None:
                return
            action = actions.get(tab.innerTabs.currentIndex())
            if action is not None and not action.isChecked():
                action.setChecked(True)
        else:
            for kind, action in actions.items():
                visible = tab.isViewVisible(kind)
                if action.isChecked() != visible:
                    action.setChecked(visible)

    def _selectInnerTab(self, index: int):
        tab = getattr(self, "_activeTimelineTab", None)
        if tab is None or tab.innerTabs is None:
            return
        if 0 <= index < tab.innerTabs.count():
            tab.innerTabs.setCurrentIndex(index)

    def _setViewVisible(self, kind: str, visible: bool):
        """PC: アクティブタブのウィジェット表示を切り替える（全タブに適用）。"""
        for tab in self.timelineTabs:
            tab.setViewVisible(kind, visible)
        QTimer.singleShot(0, self.chartAreaCanvas.syncWidth)
        self.chartAreaCanvas.update()

    def _arrangeTabs(self):
        """外側タイムラインタブ＋追加ボタン（PC/スマホ共通）。"""
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.addWidget(self.timelineTabWidget)
        self.setCentralWidget(root)

        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.setSpacing(4)
        addTabButton = QPushButton("＋")
        addTabButton.setFixedSize(32, 28)
        addTabButton.setToolTip("タイムラインを追加")
        addTabButton.clicked.connect(lambda: self._addTimelineTab())
        corner_layout.addWidget(addTabButton)
        self.timelineTabWidget.setCornerWidget(corner, Qt.Corner.TopRightCorner)

        if self.uiType == "mobile":
            self._setupFloatingActions(root)

    def _setupFloatingActions(self, root: QWidget):
        """選択中のフローティングアクション（スマホ・下部中央）。"""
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

    def _onNoteSelectionChangedForOverlay(self):
        """スマホ版: ノーツ選択でフローティングアクションを表示（選択解除で非表示）。"""
        if getattr(self, "uiType", "pc") != "mobile":
            return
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
        # floatingActions は中央ウィジェットの子なので、メニューバー／ツールバーを
        # 含むウィンドウ全体ではなく、親ウィジェットの内側に配置する。
        parent = floating.parentWidget() or self
        hint = floating.sizeHint()
        x = max(0, (parent.width() - hint.width()) // 2)
        y = max(0, parent.height() - hint.height() - 8)
        floating.setGeometry(x, y, hint.width(), hint.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.chartAreaCanvas.syncWidth()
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

    try:
        window = MainWindow()
    except BaseException:
        import traceback as _tb

        detail = "".join(_tb.format_exception(*sys.exc_info()))
        diagnostics.log("\n[startup failed]\n" + detail)
        try:
            from PySide6.QtWidgets import QMessageBox

            box = QMessageBox()
            box.setIcon(QMessageBox.Icon.Critical)
            box.setWindowTitle("BEATiCA EDiTOR 起動エラー")
            box.setText("起動時にエラーが発生しました。")
            box.setDetailedText(detail)
            box.exec()
        except (OSError, RuntimeError):
            pass
        raise

    window.show()
    sys.exit(app.exec())
