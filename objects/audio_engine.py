"""QAudioSink ベースのサンプル正確な音声再生エンジン。

QMediaPlayer は再生位置の更新が粗く、内部クロックと組み合わせると
ドリフトが発生する。本エンジンは QAudioDecoder で PCM をデコードし、
QAudioSink に流し込むことで ``processedUSecs()``（実際に出力された
マイクロ秒）から位置を取得する。これにより音源と常時同期し、
ドリフトが蓄積しない。

Android / iOS でも QtMultimedia 経由で動作する（追加のネイティブ
ライブラリ不要）。
"""

from PySide6.QtCore import QIODevice, QObject, QUrl, Signal
from PySide6.QtMultimedia import (
    QAudioDecoder,
    QAudioDevice,
    QAudioFormat,
    QAudioSink,
    QMediaDevices,
)


class _PcmDevice(QIODevice):
    """QAudioSink に食わせる、バイト列を先頭から順に返すだけのデバイス。"""

    def __init__(self, data: bytes, offset: int = 0, parent=None):
        super().__init__(parent)
        self._data = data
        self._pos = offset
        self.open(QIODevice.OpenModeFlag.ReadOnly)

    def readData(self, maxSize: int) -> bytes:
        if self._pos >= len(self._data):
            return b""
        chunk = self._data[self._pos : self._pos + maxSize]
        self._pos += len(chunk)
        return chunk

    def writeData(self, _data: bytes) -> int:
        return 0

    def bytesAvailable(self) -> int:
        return len(self._data) - self._pos

    def isSequential(self) -> bool:
        return True

    def size(self) -> int:
        return len(self._data)

    def pos(self) -> int:
        return self._pos

    def seek(self, pos: int) -> bool:
        self._pos = max(0, min(len(self._data), pos))
        return True


class AudioEngine(QObject):
    """QMediaPlayer 互換のサブセットを持つ音声エンジン。"""

    # 再生状態が変化した（True=再生中, False=停止/一時停止）
    playbackStateChanged = Signal(bool)
    # 再生時間が変化した（ミリ秒）
    durationChanged = Signal(int)
    # 音源が変化した
    sourceChanged = Signal(object)  # QUrl
    # 再生位置が変化した（ミリ秒）
    positionChanged = Signal(int)

    # デコード/出力に使う固定フォーマット（互換性重視）
    _SAMPLE_RATE = 44100
    _CHANNELS = 2
    _LOW_LATENCY_BUFFER = 4096
    _DEFAULT_BUFFER = 16384

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source = QUrl()
        self._pcm = b""
        self._raw_pcm = b""  # オフセット適用前のデコード済みPCM
        self._offset_ms = 0  # オフセット（ms）。大きいほど音源が遅れて始まる
        self._fmt: QAudioFormat | None = None
        self._sink: QAudioSink | None = None
        self._device: _PcmDevice | None = None
        self._decoder: QAudioDecoder | None = None
        self._base_ms = 0  # 現在の start セッション開始位置（ms）
        self._playing = False
        self._duration_ms = 0
        self._volume = 1.0
        self._low_latency = False
        self._speed = 1.0  # 再生速度（タイムライン速度）。1.0で等速
        # 起動直後（QApplication 初期化直後）に音声デバイスを取得すると
        # プラットフォームによっては失敗・クラッシュすることがあるため、
        # 取得に失敗しても起動を継続できるようにする。
        try:
            self._audio_device = QMediaDevices.defaultAudioOutput()
        except BaseException:  # noqa: BLE001
            self._audio_device = QAudioDevice()

    # --- デバイス / 音量 / 低遅延 ---
    def audioDevice(self) -> QAudioDevice:
        return self._audio_device

    def setAudioDevice(self, device: QAudioDevice) -> None:
        if self._audio_device.id() == device.id():
            return
        self._audio_device = device
        # フォーマットが変わり得るので、音源があれば再デコードする
        if not self._source.isEmpty():
            self._decode(self._source)

    def setVolume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))
        if self._sink is not None:
            self._sink.setVolume(self._volume)

    def volume(self) -> float:
        return self._volume

    def setLowLatency(self, low: bool) -> None:
        self._low_latency = bool(low)

    def lowLatency(self) -> bool:
        return self._low_latency

    def setSpeed(self, speed: float) -> None:
        """再生速度を設定（0.25〜2.0）。ピッチは変わる（エディタ用途の簡易実装）。"""
        speed = max(0.25, min(2.0, float(speed)))
        if abs(speed - self._speed) < 1e-6:
            return
        self._speed = speed
        if self._sink is not None:
            was_playing = self._playing
            pos = self.position()
            self._sink.stop()
            self._device = None
            self._playing = False
            self._base_ms = pos
            if was_playing:
                self.play()

    def speed(self) -> float:
        return self._speed

    # --- 音源 ---
    def source(self) -> QUrl:
        return self._source

    def setSource(self, url: QUrl) -> None:
        self._source = url
        self.sourceChanged.emit(url)
        self._decode(url)

    def hasSource(self) -> bool:
        return not self._source.isEmpty()

    def _decode(self, url: QUrl) -> None:
        """音源を PCM へデコードする（非同期）。"""
        self.stop()
        self._pcm = b""
        self._raw_pcm = b""
        self._duration_ms = 0
        self.durationChanged.emit(0)

        if url.isEmpty():
            return

        fmt = self._pick_format()
        decoder = QAudioDecoder(self)
        decoder.setAudioFormat(fmt)
        decoder.setSource(url)
        self._decoder = decoder

        chunks: list[bytes] = []

        def on_buffer():
            buf = decoder.read()
            if buf.isValid():
                chunks.append(bytes(buf.constData()))

        def on_finished():
            self._raw_pcm = b"".join(chunks)
            self._fmt = decoder.audioFormat()
            self._apply_offset()

        def on_error():
            self._raw_pcm = b""
            self._pcm = b""
            self._duration_ms = 0
            self.durationChanged.emit(0)

        decoder.bufferReady.connect(on_buffer)
        decoder.finished.connect(on_finished)
        decoder.error.connect(on_error)
        decoder.start()

    def setOffset(self, ms: float) -> None:
        """オフセット（ms）を設定。大きいほど音源が遅れて始まる（MMW準拠）。

        正のオフセットは先頭に無音を付加、負のオフセットは先頭を削ることで、
        再生位置（＝タイムラインの拍位置）と音源を一致させる。
        """
        ms = round(ms)
        if ms == self._offset_ms:
            return
        self._offset_ms = ms
        if not self._raw_pcm:
            return
        was_playing = self._playing
        pos = self.position()
        if self._sink is not None:
            self._sink.stop()
        self._device = None
        self._playing = False
        self._apply_offset()
        self._base_ms = max(0, min(self._duration_ms, pos))
        if was_playing:
            self.play()

    def _apply_offset(self) -> None:
        """生PCMへオフセットを適用（無音付加/トリム）して再生用PCMを作る。"""
        fmt = self._fmt
        raw = self._raw_pcm
        if fmt is None or not raw:
            self._pcm = b""
            self._duration_ms = 0
            self.durationChanged.emit(0)
            return

        off = self._offset_ms
        if off > 0:
            pad = fmt.bytesForDuration(int(off * 1000))
            self._pcm = b"\x00" * pad + raw
        elif off < 0:
            trim = fmt.bytesForDuration(int(-off * 1000))
            self._pcm = raw[trim:]
        else:
            self._pcm = raw

        self._duration_ms = int(fmt.durationForBytes(len(self._pcm)) / 1000)
        self.durationChanged.emit(self._duration_ms)

    def _pick_format(self) -> QAudioFormat:
        """入出力に使うフォーマットを決める（デバイスが対応するものを優先）。"""
        fmt = QAudioFormat()
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        fmt.setSampleRate(self._SAMPLE_RATE)
        fmt.setChannelCount(self._CHANNELS)
        if not self._audio_device.isFormatSupported(fmt):
            fmt = self._audio_device.preferredFormat()
        return fmt

    # --- 再生制御 ---
    def isPlaying(self) -> bool:
        return self._playing

    def play(self) -> None:
        if self._playing or not self._pcm or self._fmt is None:
            return
        if self._sink is None:
            self._sink = QAudioSink(self._audio_device, self._output_format(), self)
            self._sink.setVolume(self._volume)
        self._sink.setBufferSize(
            self._LOW_LATENCY_BUFFER if self._low_latency else self._DEFAULT_BUFFER
        )
        self._device = _PcmDevice(self._pcm, self._ms_to_byte(self._base_ms))
        self._sink.start(self._device)
        self._playing = True
        self.playbackStateChanged.emit(True)

    def pause(self) -> None:
        if not self._playing:
            return
        self._base_ms = self.position()
        if self._sink is not None:
            self._sink.stop()
        self._device = None
        self._playing = False
        self.playbackStateChanged.emit(False)

    def stop(self) -> None:
        if self._sink is not None:
            self._sink.stop()
        self._device = None
        self._playing = False
        self._base_ms = 0

    def setPosition(self, ms: float) -> None:
        ms = max(0.0, min(float(self._duration_ms), float(ms)))
        was_playing = self._playing
        if self._sink is not None:
            self._sink.stop()
        self._device = None
        self._base_ms = int(ms)
        if was_playing:
            self.play()

    def position(self) -> int:
        """現在の再生位置（ms）。再生中は出力済み時間から算出（サンプル正確）。"""
        if self._playing and self._sink is not None:
            return int(self._base_ms + self._sink.processedUSecs() / 1000 * self._speed)
        return int(self._base_ms)

    def duration(self) -> int:
        return self._duration_ms

    # --- 内部 ---
    def _output_format(self) -> QAudioFormat:
        """速度を反映した出力フォーマット（サンプルレートを speed 倍）。"""
        fmt = QAudioFormat(self._fmt)
        fmt.setSampleRate(round(self._fmt.sampleRate() * self._speed))
        return fmt

    def _ms_to_byte(self, ms: float) -> int:
        if self._fmt is None:
            return 0
        return int(self._fmt.bytesForDuration(int(ms * 1000)))
