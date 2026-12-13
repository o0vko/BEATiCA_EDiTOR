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

from etc import diagnostics

IS_ANDROID = "ANDROID_PRIVATE" in os.environ or hasattr(
    sys, "getandroidapkpath"
)
IS_IOS = sys.platform == "ios"


def _log(text: str) -> None:
    diagnostics.log(text)


def saveImageToGallery(png: bytes, filename: str) -> bool:
    """PNGバイト列を端末の写真アルバムへ保存する。成功したら True。"""
    _log(f"[gallery] save requested platform={'ios' if IS_IOS else 'android' if IS_ANDROID else 'desktop'}\n")
    if IS_ANDROID:
        result = _saveAndroid(png, filename)
    elif IS_IOS:
        result = _saveIOS(png)
    else:
        result = False
    _log(f"[gallery] result={result}\n")
    return result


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


def _loadIOSSaveFunction():
    """Resolve the injected Objective-C function from the app executable."""
    import ctypes

    errors: list[str] = []
    candidates: list[str | None] = [None]
    executable = getattr(sys, "executable", "")
    if executable:
        candidates.append(executable)

    for candidate in candidates:
        label = "main" if candidate is None else candidate
        try:
            process = ctypes.CDLL(candidate) if candidate else ctypes.CDLL(None)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{label}: CDLL failed: {e}")
            continue
        try:
            save = process.BEATICASavePNGToAlbum
        except AttributeError as e:
            errors.append(f"{label}: symbol missing: {e}")
            continue
        _log(f"[gallery] iOS bridge found via {label}\n")
        return save

    for error in errors:
        _log(f"[gallery] {error}\n")
    return None


def _saveIOS(png: bytes) -> bool:
    save = _loadIOSSaveFunction()
    if save is None:
        return False

    import ctypes

    save.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    save.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(png)
    try:
        result = int(save(ctypes.cast(buffer, ctypes.c_void_p), len(png)))
        _log(f"[gallery] BEATICASavePNGToAlbum returned {result}\n")
        return bool(result)
    except Exception as e:  # noqa: BLE001
        _log(f"[gallery] BEATICASavePNGToAlbum call failed: {e}\n")
        return False
