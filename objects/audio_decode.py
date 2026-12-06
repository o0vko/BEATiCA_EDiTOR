"""iOS で mp3 等の圧縮音声を PCM へ高速デコードする。

iOS / macOS の QtMultimedia は AVFoundation バックエンドを使い、
``QAudioDecoder`` が mp3 をデコードできない（``FormatError``）という
既知の制約がある。そこで CoreAudio の ``ExtAudioFile`` を ctypes で
直接呼び、mp3 等を Int16 PCM へ変換する。

これにより ``QAudioSink`` によるサンプル正確な再生と、波形表示が可能に
なる（QMediaPlayer の粗い位置情報に依存しない）。

iOS 以外では常に ``None`` を返し、呼び出し側は従来の経路にフォールバック
する。どんな失敗時も例外を送出せず ``None`` を返す。
"""

import ctypes
import sys

IS_IOS = sys.platform == "ios"

# CoreAudio / CoreFoundation 定数
_KAudioFormatLinearPCM = 0x6C70636D  # 'lpcm'
_KAudioFormatFlagIsSignedInteger = 0x4
_KAudioFormatFlagIsPacked = 0x8
_KExtAudioFileProperty_ClientDataFormat = 0x63666D74  # 'cfmt'


class _AudioStreamBasicDescription(ctypes.Structure):
    _fields_ = [
        ("mSampleRate", ctypes.c_double),
        ("mFormatID", ctypes.c_uint32),
        ("mFormatFlags", ctypes.c_uint32),
        ("mBytesPerPacket", ctypes.c_uint32),
        ("mFramesPerPacket", ctypes.c_uint32),
        ("mBytesPerFrame", ctypes.c_uint32),
        ("mChannelsPerFrame", ctypes.c_uint32),
        ("mBitsPerChannel", ctypes.c_uint32),
        ("mReserved", ctypes.c_uint32),
    ]


class _AudioBuffer(ctypes.Structure):
    _fields_ = [
        ("mNumberChannels", ctypes.c_uint32),
        ("mDataByteSize", ctypes.c_uint32),
        ("mData", ctypes.c_void_p),
    ]


class _AudioBufferList(ctypes.Structure):
    _fields_ = [
        ("mNumberBuffers", ctypes.c_uint32),
        ("mBuffers", _AudioBuffer * 1),
    ]


def _load():
    cf = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    at = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")

    cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
    cf.CFURLCreateFromFileSystemRepresentation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int32,
        ctypes.c_int32,
    ]
    cf.CFRelease.restype = None
    cf.CFRelease.argtypes = [ctypes.c_void_p]

    at.ExtAudioFileOpenURL.restype = ctypes.c_int32
    at.ExtAudioFileOpenURL.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    at.ExtAudioFileSetProperty.restype = ctypes.c_int32
    at.ExtAudioFileSetProperty.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    at.ExtAudioFileRead.restype = ctypes.c_int32
    at.ExtAudioFileRead.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(_AudioBufferList),
    ]
    at.ExtAudioFileDispose.restype = ctypes.c_int32
    at.ExtAudioFileDispose.argtypes = [ctypes.c_void_p]

    return cf, at


def decode_to_pcm(
    path: str, sample_rate: int = 44100, channels: int = 2
) -> tuple[bytes, int, int] | None:
    """mp3/wav 等を (pcm_bytes, sample_rate, channels) で返す。

    失敗した場合は ``None``。iOS 以外では常に ``None``。
    """
    if not IS_IOS:
        return None
    try:
        return _decode(path, sample_rate, channels)
    except Exception:  # noqa: BLE001
        return None


def _decode(
    path: str, sample_rate: int, channels: int
) -> tuple[bytes, int, int] | None:
    cf, at = _load()

    raw = path.encode("utf-8")
    url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)
    if not url:
        return None

    ref = ctypes.c_void_p()
    status = at.ExtAudioFileOpenURL(url, ctypes.byref(ref))
    cf.CFRelease(url)
    if status != 0 or not ref:
        return None

    try:
        bytes_per_frame = 2 * channels
        asbd = _AudioStreamBasicDescription()
        asbd.mSampleRate = float(sample_rate)
        asbd.mFormatID = _KAudioFormatLinearPCM
        asbd.mFormatFlags = _KAudioFormatFlagIsSignedInteger | _KAudioFormatFlagIsPacked
        asbd.mBytesPerPacket = bytes_per_frame
        asbd.mFramesPerPacket = 1
        asbd.mBytesPerFrame = bytes_per_frame
        asbd.mChannelsPerFrame = channels
        asbd.mBitsPerChannel = 16
        asbd.mReserved = 0

        status = at.ExtAudioFileSetProperty(
            ref,
            _KExtAudioFileProperty_ClientDataFormat,
            ctypes.sizeof(_AudioStreamBasicDescription),
            ctypes.byref(asbd),
        )
        if status != 0:
            return None

        out = bytearray()
        frames_per_read = 8192
        capacity = frames_per_read * bytes_per_frame
        buf = ctypes.create_string_buffer(capacity)

        while True:
            frames = ctypes.c_uint32(frames_per_read)
            blist = _AudioBufferList()
            blist.mNumberBuffers = 1
            blist.mBuffers[0].mNumberChannels = channels
            blist.mBuffers[0].mDataByteSize = capacity
            blist.mBuffers[0].mData = ctypes.cast(buf, ctypes.c_void_p)

            status = at.ExtAudioFileRead(ref, ctypes.byref(frames), ctypes.byref(blist))
            if status != 0:
                return None
            if frames.value == 0:
                break
            out += buf.raw[: frames.value * bytes_per_frame]

        if not out:
            return None
        return (bytes(out), sample_rate, channels)
    finally:
        at.ExtAudioFileDispose(ref)
