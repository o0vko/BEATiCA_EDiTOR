"""スマホの写真アルバムへ画像を保存する。

Android: MediaStore（pyjnius）
iOS:     Xcodeプロジェクトに注入した BEATICASavePNGToAlbum（Photos framework）

デスクトップやネイティブブリッジが無い環境では False を返し、呼び出し側が
通常のファイル保存へフォールバックする。
"""

from __future__ import annotations

import os
import sys
from contextlib import suppress

IS_ANDROID = "ANDROID_PRIVATE" in os.environ or hasattr(
    sys, "getandroidapkpath"
)
IS_IOS = sys.platform == "ios"


def saveImageToGallery(png: bytes, filename: str) -> bool:
    """PNGバイト列を端末の写真アルバムへ保存する。成功したら True。"""
    if IS_ANDROID:
        return _saveAndroid(png, filename)
    if IS_IOS:
        return _saveIOS(png)
    return False


def _saveAndroid(png: bytes, filename: str) -> bool:
    try:
        from jnius import autoclass, cast
    except Exception:  # noqa: BLE001
        return False

    try:
        try:
            from android import mActivity as activity
        except Exception:  # noqa: BLE001
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            activity = PythonActivity.mActivity
        if activity is None:
            return False

        context = cast(
            "android.content.Context", activity.getApplicationContext()
        )
        ContentValues = autoclass("android.content.ContentValues")
        MediaStore = autoclass("android.provider.MediaStore")
        BuildVersion = autoclass("android.os.Build$VERSION")
        Integer = autoclass("java.lang.Integer")
        sdk = int(BuildVersion.SDK_INT)

        resolver = context.getContentResolver()
        values = ContentValues()
        values.put(MediaStore.Images.Media.DISPLAY_NAME, filename)
        values.put(MediaStore.Images.Media.MIME_TYPE, "image/png")
        if sdk >= 29:
            # Android 10+ は Scoped Storage。Pictures 配下に入れる。
            values.put(
                MediaStore.Images.Media.RELATIVE_PATH, "Pictures/BEATiCA"
            )
            values.put(
                MediaStore.Images.Media.IS_PENDING, Integer(1)
            )

        uri = resolver.insert(
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values
        )
        if uri is None:
            return False

        stream = None
        try:
            stream = resolver.openOutputStream(uri)
            if stream is None:
                raise OSError("openOutputStream returned null")
            stream.write(png)
            stream.flush()
        except Exception:  # noqa: BLE001
            if stream is not None:
                with suppress(Exception):
                    stream.close()
            resolver.delete(uri, None, None)
            return False
        finally:
            if stream is not None:
                with suppress(Exception):
                    stream.close()

        if sdk >= 29:
            values.clear()
            values.put(
                MediaStore.Images.Media.IS_PENDING, Integer(0)
            )
            resolver.update(uri, values, None, None)
        return True
    except Exception:  # noqa: BLE001
        return False


def _saveIOS(png: bytes) -> bool:
    try:
        import ctypes

        process = ctypes.CDLL(None)
        save = process.BEATICASavePNGToAlbum
    except Exception:  # noqa: BLE001
        return False

    save.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    save.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(png)
    try:
        return bool(save(ctypes.cast(buffer, ctypes.c_void_p), len(png)))
    except Exception:  # noqa: BLE001
        return False
