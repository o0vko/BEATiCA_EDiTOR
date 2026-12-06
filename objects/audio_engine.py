"""QAudioSink ベースのサンプル正確な音声再生エンジン。

QMediaPlayer は再生位置の更新が粗く、内部クロックと組み合わせると
ドリフトが発生する。本エンジンは QAudioDecoder で PCM をデコードし、
QAudioSink に流し込むことで ``processedUSecs()``（実際に出力された
マイクロ秒）から位置を取得する。これにより音源と常時同期し、
ドリフトが蓄積しない。

ただし iOS / macOS の AVFoundation バックエンドでは QAudioDecoder が
mp3 等をデコードできない（``FormatError: Unsupported Source Format``）
という既知の制約がある。そのため、デコードに失敗した場合は
QMediaPlayer（AVFoundation 経由で mp3 を再生可能）へフォールバックする。
"""

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QUrl, Signal
from PySide6.QtMultimedia import (
    QAudioDecoder,
    QAudioDevice,
    QAudioFormat,
    QAudioOutput,
    QAudioSink,
    QMediaDevices,
    QMediaPlayer,
)


class AudioEngine(QObject):
    """QMediaPlayer 互換のサブセットを持つ音声エンジン。"""

    # 再生状態が変化する（True=再生中, False=停止/一時停止）
    playbackStateChanged = Signal(bool)
    # 再生時間が変化する（ミリ秒）
    durationChanged = Signal(int)
    # 音源が変化する
    sourceChanged = Signal(object)  # QUrl
    # 再生位置が変化する（ミリ秒）
    positionChanged = Signal(int)

    # デコード/出力に使う固定フォーマット（互換性重視）
    _SAMPLE_RATE = 44100
    _CHANNELS = 2
    # バッファサイズ（ミリ秒）。小さいほど低遅延＝高精度だが、
    # アンダーラン（プチプチ）しやすい。ユーザー設定で選択する。
    _DEFAULT_BUFFER_MS = 50.0
    _MIN_BUFFER_MS = 5.0
    _MAX_BUFFER_MS = 500.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._source = QUrl()
        self._pcm = b""
        self._raw_pcm = b""  # オフセット適用前のデコード済みPCM
        self._offset_ms = 0  # オフセット（ms）。大きいほど音源が遅れて始まる
        self._fmt: QAudioFormat | None = None
        self._sink: QAudioSink | None = None
        self._device: QBuffer | None = None
        self._decoder: QAudioDecoder | None = None
        self._base_ms = 0  # 現在の start セッション開始位置（ms）
        self._playing = False
        self._duration_ms = 0
        self._volume = 1.0
        self._buffer_ms = self._DEFAULT_BUFFER_MS
        self._speed = 1.0  # 再生速度（タイムライン速度）。1.0で等速

        # QMediaPlayer フォールバック用（iOS 等で QAudioDecoder が使えない場合）
        self._player: QMediaPlayer | None = None
        self._output: QAudioOutput | None = None
        self._fallback = False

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
        if self._output is not None:
            self._output.setVolume(self._volume)

    def volume(self) -> float:
        return self._volume

    def setBufferMs(self, ms: float) -> None:
        """バッファサイズをミリ秒で設定（低遅延＝高精度 / 大＝安定）。"""
        self._buffer_ms = max(self._MIN_BUFFER_MS, min(self._MAX_BUFFER_MS, float(ms)))

    def bufferMs(self) -> float:
        return self._buffer_ms

    # 後方互換: 低遅延モードはバッファサイズのプリセットとして扱う
    def setLowLatency(self, low: bool) -> None:
        self.setBufferMs(20.0 if low else self._DEFAULT_BUFFER_MS)

    def lowLatency(self) -> bool:
        return self._buffer_ms <= 20.0

    def setSpeed(self, speed: float) -> None:
        """再生速度を設定（0.25〜2.0）。ピッチは変わる（エディタ用途の簡易実装）。"""
        speed = max(0.25, min(2.0, float(speed)))
        if abs(speed - self._speed) < 1e-6:
            return
        self._speed = speed
        if self._fallback:
            if self._player is not None:
                self._player.setPlaybackRate(self._speed)
            return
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
        """音源を PCM へデコードする（非同期）。失敗時は QMediaPlayer へ切替。"""
        self.stop()
        self._pcm = b""
        self._raw_pcm = b""
        self._duration_ms = 0
        self.durationChanged.emit(0)

        if url.isEmpty():
            return

        # QAudioDecoder がプラットフォーム的に非対応なら最初からフォールバック
        try:
            supported = QAudioDecoder.isSupported()
        except BaseException:  # noqa: BLE001
            supported = False
        if not supported:
            self._decodeFallback(url)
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
            # iOS / macOS の AVFoundation では mp3 等が FormatError になる。
            # CoreAudio で PCM へデコードして QAudioSink 再生を維持する。
            self._decoder = None
            self._decodeFallback(url)

        decoder.bufferReady.connect(on_buffer)
        decoder.finished.connect(on_finished)
        decoder.error.connect(on_error)
        decoder.start()

    def _decodeFallback(self, url: QUrl) -> None:
        """QAudioDecoder が使えない環境のフォールバック。

        まず CoreAudio (ExtAudioFile) で PCM へ高速デコードし、成功すれば
        従来通り QAudioSink でサンプル正確に再生する。失敗した場合のみ
        QMediaPlayer 再生に切り替える。
        """
        from objects.audio_decode import decode_to_pcm

        pcm = None
        if not url.isEmpty() and url.isLocalFile():
            pcm = decode_to_pcm(url.toLocalFile(), self._SAMPLE_RATE, self._CHANNELS)

        if pcm is not None:
            data, rate, channels = pcm
            self._raw_pcm = data
            fmt = QAudioFormat()
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            fmt.setSampleRate(rate)
            fmt.setChannelCount(channels)
            self._fmt = fmt
            self._apply_offset()
            return

        self._startFallback(url)

    def _startFallback(self, url: QUrl) -> None:
        """QMediaPlayer を使った再生に切り替える（mp3 等）。"""
        self._fallback = True
        self._pcm = b""
        self._raw_pcm = b""
        self._fmt = None
        if self._player is None:
            self._player = QMediaPlayer(self)
            self._output = QAudioOutput(self)
            self._output.setVolume(self._volume)
            self._player.setAudioOutput(self._output)
            self._player.playbackStateChanged.connect(self._onPlayerStateChanged)
            self._player.durationChanged.connect(self._onPlayerDurationChanged)
            self._player.positionChanged.connect(self._onPlayerPositionChanged)
            self._player.errorOccurred.connect(self._onPlayerError)
        self._player.setSource(url)
        self._player.setPlaybackRate(self._speed)

    def _onPlayerStateChanged(self, state):
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        if playing != self._playing:
            self._playing = playing
            self.playbackStateChanged.emit(playing)

    def _onPlayerDurationChanged(self, duration: int):
        self._duration_ms = int(duration)
        self.durationChanged.emit(self._duration_ms)

    def _onPlayerPositionChanged(self, position: int):
        self.positionChanged.emit(int(position))

    def _onPlayerError(self, _error, error_string: str):
        from etc import diagnostics

        diagnostics.log(f"[AudioEngine] QMediaPlayer error: {_error} {error_string}\n")

    def setOffset(self, ms: float) -> None:
        """オフセット（ms）を設定。大きいほど音源が遅れて始まる（MMW準拠）。

        正のオフセットは先頭に無音を付加、負のオフセットは先頭を削ることで、
        再生位置（＝タイムラインの拍位置）と音源を一致させる。
        """
        ms = round(ms)
        if ms == self._offset_ms:
            return
        self._offset_ms = ms
        if self._fallback:
            # QMediaPlayer は直接オフセットを持たないため、位置補正は再生開始時に行う
            return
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

    def _releaseDevice(self) -> None:
        if self._device is not None:
            self._device.close()
            self._device.deleteLater()
            self._device = None

    def play(self) -> None:
        if self._playing or not self.hasSource():
            return
        if self._fallback:
            if self._player is not None:
                self._player.play()
            return
        if not self._pcm or self._fmt is None:
            return
        fmt = self._output_format()
        if self._sink is None:
            self._sink = QAudioSink(self._audio_device, fmt, self)
            self._sink.setVolume(self._volume)
        # バッファサイズ（ミリ秒）をバイト数へ換算して設定する。
        bytes_per_frame = max(1, fmt.bytesPerFrame())
        buffer_bytes = int(
            fmt.sampleRate() * bytes_per_frame * self._buffer_ms / 1000.0
        )
        self._sink.setBufferSize(max(1024, buffer_bytes))
        # C++ 実装の QBuffer を使う（Python の QIODevice は音声スレッドで
        # GIL 競合を起こしアンダーラン＝プチプチ音の原因になる）。
        buffer = QBuffer(self)
        buffer.setData(QByteArray(self._pcm))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        buffer.seek(self._ms_to_byte(self._base_ms))
        self._device = buffer
        self._sink.start(buffer)
        self._playing = True
        self.playbackStateChanged.emit(True)

    def pause(self) -> None:
        if not self._playing:
            return
        if self._fallback:
            if self._player is not None:
                self._player.pause()
            return
        self._base_ms = self.position()
        if self._sink is not None:
            self._sink.stop()
        self._releaseDevice()
        self._playing = False
        self.playbackStateChanged.emit(False)

    def stop(self) -> None:
        if self._fallback:
            if self._player is not None:
                self._player.stop()
            self._playing = False
            self._base_ms = 0
            return
        if self._sink is not None:
            self._sink.stop()
        self._releaseDevice()
        self._playing = False
        self._base_ms = 0

    def setPosition(self, ms: float) -> None:
        if self._fallback:
            if self._player is not None:
                self._player.setPosition(int(ms))
            return
        ms = max(0.0, min(float(self._duration_ms), float(ms)))
        was_playing = self._playing
        if self._sink is not None:
            self._sink.stop()
        self._releaseDevice()
        self._base_ms = int(ms)
        if was_playing:
            self.play()

    def position(self) -> int:
        """現在の再生位置（ms）。再生中は出力済み時間から算出（サンプル正確）。"""
        if self._fallback:
            if self._player is not None:
                return int(self._player.position())
            return 0
        if self._playing and self._sink is not None:
            return int(self._base_ms + self._sink.processedUSecs() / 1000 * self._speed)
        return int(self._base_ms)

    def duration(self) -> int:
        if self._fallback:
            if self._player is not None:
                return int(self._player.duration())
            return 0
        return self._duration_ms

    # --- 内部 ---
    def _output_format(self) -> QAudioFormat:
        """速度を反映した出力フォーマット（サンプルレートを speed 倍）。"""
        fmt = QAudioFormat(self._fmt)
        fmt.setSampleRate(round(self._fmt.sampleRate() * self._speed))
        return fmt

    def _ms_to_byte(self, ms: int) -> int:
        if self._fmt is None:
            return 0
        return int(self._fmt.bytesForDuration(int(ms * 1000)))
