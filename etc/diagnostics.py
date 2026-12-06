"""未捕捉例外をファイルに残すための診断用フック。

iOS では Python の未捕捉例外でプロセスが終了してもクラッシュレポートが
残らない。書込可能なディレクトリへ traceback を書き出すことで、実機で
何が起きたかを後から確認できるようにする（iOS 以外では何もしない）。

LiveContainer / サイドロ−ド環境では ``Path.home()/Documents`` が書込
不可のことがあるため、複数の候補を順に試す。どこにも書けない場合は
stderr（Xcode / デバイスログ）へ出力する。
"""

import faulthandler
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

_fault_file = None
_LOG_PATH: Path | None = None


def _candidate_paths() -> list[Path]:
    """ログ出力先の候補（書込可能なものを上から順に試す）。"""
    home = Path.home()
    candidates = [
        home / "Documents" / "beatica.log",
        home / "beatica.log",
        home / "Library" / "beatica.log",
    ]
    try:
        candidates.append(Path(tempfile.gettempdir()) / "beatica.log")
    except OSError:
        pass
    return candidates


def _select_log_path() -> Path | None:
    if sys.platform != "ios":
        return None
    for path in _candidate_paths():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 実書き込みで可能か確認する
            with path.open("a", encoding="utf-8") as f:
                f.write("")
            return path
        except OSError:
            continue
    return None


_LOG_PATH = _select_log_path()


def logPath() -> Path | None:
    """現在使用しているログファイルのパス（iOS 以外は None）。"""
    return _LOG_PATH


def _append(text: str) -> None:
    if _LOG_PATH is None:
        # ファイルに書けない環境では stderr に逃がす
        try:
            sys.stderr.write(text)
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        return
    try:
        # 無限に膨らまないよう、512KB を超えたら作り直す
        if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > 512 * 1024:
            _LOG_PATH.unlink()
        with _LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def log(text: str) -> None:
    """任意のメッセージをログへ残す（iOS 以外では何もしない）"""
    _append(text)


def install() -> None:
    """iOS のときだけ excepthook / faulthandler をファイル出力に差し替える。"""
    global _fault_file
    if _LOG_PATH is None:
        # ファイル出力はできないが、stderr 用の faulthandler は有効化する
        try:
            faulthandler.enable(all_threads=True)
        except (OSError, RuntimeError):
            pass
    else:
        _append(
            f"\n=== BEATiCA EDiTOR start "
            f"{datetime.now().isoformat(timespec='seconds')} "
            f"(log: {_LOG_PATH}) ===\n"
        )
        try:
            _fault_file = _LOG_PATH.open("a", encoding="utf-8")
            faulthandler.enable(_fault_file, all_threads=True)
        except OSError:
            _fault_file = None

    previous = sys.excepthook

    def hook(exc_type, exc_value, exc_tb):
        _append(
            "\n[uncaught] "
            + datetime.now().isoformat(timespec="seconds")
            + "\n"
            + "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        )
        previous(exc_type, exc_value, exc_tb)

    sys.excepthook = hook
