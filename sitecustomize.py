"""Python 起動直後に自動実行される早期診断フック（iOS のみ）。

``pyside6-ios-deploy`` はプロジェクト直下の ``.py`` をバンドルするため、
このファイルは ``main.py`` より前に読み込まれる。LiveContainer 等の
サイドロ−ド環境で ``main.py`` が起動する前に落ちる場合の切り分けに使う。

・書込可能なログ先へ ``python start`` を残す
・faulthandler を早期に有効化する
・どんな例外でも握り潰して起動を妨げない
"""

import sys


def _early_log() -> None:
    if sys.platform != "ios":
        return
    import faulthandler
    import tempfile
    from pathlib import Path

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

    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write("\n=== python start (sitecustomize) ===\n")
            try:
                faulthandler.enable(path.open("a", encoding="utf-8"), all_threads=True)
            except OSError:
                pass
            return
        except OSError:
            continue
    try:
        faulthandler.enable(all_threads=True)
    except (OSError, RuntimeError):
        pass


try:
    _early_log()
except (OSError, RuntimeError, ValueError):
    pass
