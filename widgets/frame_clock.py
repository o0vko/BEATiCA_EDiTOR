"""画面のリフレッシュ周期（vsync相当）に合わせて再描画を促すタイマー。

``QTimer`` に 16ms のような固定値を渡すと、60Hz 画面の実際の周期
(16.667ms) と位相がずれ、定期的に「1フレーム飛ばし／2倍進み」が起きる。
これはスクロールやスカイ曲線のカクつきとして見える。

Qt Widgets には厳密な vsync 通知が無いため、ここでは画面の
``refreshRate()`` から周期を求め、次フレームの絶対時刻を自己補正しながら
コールバックを呼ぶ。モニタ移動やリフレッシュレート変更にも追従する。
"""

from collections.abc import Callable

from PySide6.QtCore import QElapsedTimer, QObject, Qt, QTimer
from PySide6.QtWidgets import QWidget


class FrameClock(QObject):
    """画面のリフレッシュ周期でコールバックを呼び続ける。"""

    # 画面のリフレッシュレートが取得できない場合の周期（60Hz）
    DEFAULT_RATE = 60.0
    # 極端な値で暴走しないようクランプする
    MIN_RATE = 30.0
    MAX_RATE = 240.0

    def __init__(
        self,
        widget: QWidget,
        callback: Callable[[], None] | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent if parent is not None else widget)
        self._widget = widget
        self._callback = callback
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._onTimeout)
        self._clock = QElapsedTimer()
        self._clock.start()
        self._interval = 1000.0 / self.DEFAULT_RATE
        self._nextFrame = 0.0
        self._running = False

    # --- 制御 ---
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._interval = self._screenInterval()
        now = self._now()
        self._nextFrame = now + self._interval
        self._schedule()

    def stop(self) -> None:
        self._running = False
        self._timer.stop()

    def isActive(self) -> bool:
        return self._running

    # --- 内部 ---
    def _now(self) -> float:
        return self._clock.nsecsElapsed() / 1_000_000.0

    def _screenInterval(self) -> float:
        rate = 0.0
        try:
            screen = self._widget.screen()
            if screen is not None:
                rate = float(screen.refreshRate())
        except (AttributeError, RuntimeError):
            rate = 0.0
        if rate <= 0.0:
            rate = self.DEFAULT_RATE
        rate = max(self.MIN_RATE, min(self.MAX_RATE, rate))
        return 1000.0 / rate

    def _schedule(self) -> None:
        delay = self._nextFrame - self._now()
        # QTimer は 1ms 未満を受け付けない。次フレームが既に過ぎている場合も
        # 1ms 後に発火し、_onTimeout 側で位相をリセットする。
        self._timer.start(max(1, round(delay)))

    def _onTimeout(self) -> None:
        if not self._running:
            return
        try:
            if self._callback is not None:
                self._callback()
            else:
                self._widget.update()
        finally:
            self._advance()

    def _advance(self) -> None:
        if not self._running:
            return
        # モニタ移動やリフレッシュレート変更に毎フレーム追従
        self._interval = self._screenInterval()
        now = self._now()
        self._nextFrame += self._interval
        if self._nextFrame <= now:
            # 描画やイベントループが詰まって予定時刻を過ぎた場合は、
            # 遅れを取り戻そうとせず次の周期からやり直す（早送り防止）。
            self._nextFrame = now + self._interval
        self._schedule()
