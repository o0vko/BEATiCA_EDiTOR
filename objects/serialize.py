"""譜面の読み込み・保存を一箇所にまとめたモジュール（JSON/PNG/ZIP）。"""

import binascii
import io
import json
import os
import shutil
import struct
import zipfile
from pathlib import Path, PurePosixPath

from objects.chart import (
    PROJECT_VERSION,
    Chart,
    Difficulty,
    ensureLayers,
    isValidChartId,
    normalizeLongNotes,
)
from objects.note import (
    SKY_CURVE_AUTO_VALUE,
    Change,
    CurveType,
    FlickType,
    Layer,
    LongNote,
    LongNoteStepType,
    Note,
    NoteFlag,
    SkyNote,
    SkyNoteFloating,
)
from objects.types import FixedInteger

# --- 本番バイナリ(.bea)のバージョン ---
# 1: 現行形式。文字列長前置、レイヤーごとの changes、longNoteStep、
#    NoteFlag.hidden、スカイノーツの knot 曲線を含む。
#    Note.skyNote / LongNote.skyNote / Layer.skyNote は持たない
#    （スカイノーツは SkyNote.id = アンカーノーツIDで識別する）。
BEA_SIGNATURE = b"BEATiCA"
BEA_VERSION = 1

# --- バンドル(.beaprojx) ---
# 譜面JSONとBGMをZIPでまとめた、音源込みで持ち運べる形式。
# zipfile（Python標準ライブラリ）だけを使うので全デバイスで動く。
BUNDLE_FORMAT = "beaprojx"
BUNDLE_VERSION = 1
BUNDLE_MANIFEST_ENTRY = "manifest.json"
BUNDLE_PROJECT_ENTRY = "project.beaproj"

# zlib が無い環境でも ZIP を作れるようにする（音声は常に無圧縮）
try:
    import zlib  # noqa: F401

    BUNDLE_JSON_COMPRESSION = zipfile.ZIP_DEFLATED
except ImportError:  # pragma: no cover
    BUNDLE_JSON_COMPRESSION = zipfile.ZIP_STORED


# --- 画像付きプロジェクト（PNGコンテナ） ---
# .beaproj / .beaprojx を、譜面画像として有効なPNGに埋め込む。
# Discord等はこのファイルを画像としてプレビューでき、エディタは
# 独自チャンクから譜面データを取り出す。
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EMBED_PROJECT_CHUNK = b"beAt"
EMBED_BUNDLE_CHUNK = b"beZP"


def _pngChunk(chunk_type: bytes, payload: bytes) -> bytes:
    """PNGチャンク（長さ + タイプ + データ + CRC32）を組み立てる。"""
    body = chunk_type + payload
    return (
        len(payload).to_bytes(4, "big")
        + body
        + (binascii.crc32(body) & 0xFFFFFFFF).to_bytes(4, "big")
    )


def embedPngChunk(image_png: bytes, chunk_type: bytes, payload: bytes) -> bytes:
    """有効なPNGのIEND直前に独自チャンクを挿入して返す。"""
    if not image_png.startswith(PNG_SIGNATURE):
        raise ValueError("PNG画像ではありません")
    iend = image_png.rfind(b"IEND")
    if iend < 4:
        raise ValueError("PNGのIENDが見つかりません")
    # IENDチャンクの長さフィールド（IENDの4バイト前）に挿入する
    insert_at = iend - 4
    return (
        image_png[:insert_at]
        + _pngChunk(chunk_type, payload)
        + image_png[insert_at:]
    )


def readPngChunk(data: bytes, chunk_type: bytes) -> bytes | None:
    """PNGコンテナから指定タイプのチャンクを取り出す（無ければNone）。"""
    if not data.startswith(PNG_SIGNATURE):
        return None
    pos = len(PNG_SIGNATURE)
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        current_type = data[pos + 4 : pos + 8]
        payload_start = pos + 8
        payload_end = payload_start + length
        if payload_end + 4 > len(data):
            break
        if current_type == chunk_type:
            return data[payload_start:payload_end]
        pos = payload_end + 4
        if current_type == b"IEND":
            break
    return None


def isPngProject(data: bytes) -> bool:
    return data.startswith(PNG_SIGNATURE)


class BeaVersionError(ValueError):
    """読み込めないバージョンの .bea ファイル"""


def _fixed(d: dict) -> FixedInteger:
    return FixedInteger(major=d["major"], minor=d["minor"])


def _validateChartId(chart_id: str) -> None:
    """保存時に譜面IDを検証する。"""
    if not isValidChartId(chart_id):
        raise ValueError(
            "譜面IDは英数字と _ - の1〜64文字にしてください（. は不可）"
        )


def _requireU8(value: int, name: str) -> None:
    if not 0 <= value <= 0xFF:
        raise ValueError(f"{name} は 0〜255 の範囲にしてください（値: {value}）")


def _requireU16(value: int, name: str) -> None:
    if not 0 <= value <= 0xFFFF:
        raise ValueError(
            f"{name} は 0〜65535 の範囲にしてください（値: {value}）"
        )


def _requireI16(value: int, name: str) -> None:
    if not -0x8000 <= value <= 0x7FFF:
        raise ValueError(
            f"{name} は -32768〜32767 の範囲にしてください（値: {value}）"
        )


def _validateBinaryLimits(chart: Chart) -> None:
    """v1 の縮小フィールドに収まるか検証する。"""
    _requireU8(chart.difficulty.major, "難易度 major")
    _requireU8(chart.difficulty.minor, "難易度 minor")

    _requireU16(len(chart.notes), "ノーツ数")
    for note in chart.notes:
        _requireU16(note.id, "ノーツID")
        _requireI16(note.layer, "ノーツのレイヤーID")

    _requireU16(len(chart.longNotes), "ロングノーツ数")
    for longNote in chart.longNotes:
        _requireU16(longNote.id, "ロングノーツID")
        _requireU16(len(longNote.steps), "ロングノーツのステップ数")
        for step in longNote.steps:
            _requireU16(step, "ロングノーツのステップID")

    _requireU16(len(chart.skyNotes), "スカイノーツ数")
    for skyNote in chart.skyNotes:
        _requireU16(skyNote.id, "スカイノーツID")
        _requireU16(len(skyNote.floatings), "knot数")

    _requireU16(len(chart.layers), "レイヤー数")
    for layer in chart.layers:
        _requireU16(layer.id, "レイヤーID")
        _requireU16(len(layer.changes), "変化数")
        for change in layer.changes:
            _requireU8(
                change.timeSignature.major, "拍子の分子"
            )
            _requireU8(
                change.timeSignature.minor, "拍子の分母"
            )


def _curveNameOrNull(value) -> CurveType | None:
    """旧データ(欠損)は None=自動として扱う"""
    if not value:
        return None
    try:
        return CurveType[value]
    except KeyError:
        return None


def _fixedDict(v: FixedInteger) -> dict:
    return {"major": v.major, "minor": v.minor}


def chartToDict(chart: Chart) -> dict:
    # 保存データも常に正規化された状態で書き出す（旧データの不整合を掃除）
    normalizeLongNotes(chart)
    return {
        "version": chart.version,
        "formatVersion": chart.formatVersion,
        "id": chart.id,
        "difficultyType": chart.difficultyType.name,
        "difficulty": _fixedDict(chart.difficulty),
        "offset": chart.offset,
        "laneExtension": chart.laneExtension,
        "notes": [
            {
                "id": n.id,
                "beat": n.beat,
                "lane": n.lane,
                "width": n.width,
                "curveType": n.curveType.name,
                "flickType": n.flickType.name,
                "flag": n.flag.name,
                "layer": n.layer,
                "longNoteStep": n.longNoteStep.name,
            }
            for n in chart.notes
        ],
        "longNotes": [
            {"id": ln.id, "steps": list(ln.steps)}
            for ln in chart.longNotes
        ],
        "skyNotes": [
            {
                "id": s.id,
                "floatings": [
                    {
                        "beat": f.beat,
                        "lane": f.lane,
                        "positionY": f.positionY,
                        "laneCurveType": (
                            f.laneCurveType.name if f.laneCurveType else None
                        ),
                        "positionYCurveType": (
                            f.positionYCurveType.name if f.positionYCurveType else None
                        ),
                    }
                    for f in s.floatings
                ],
            }
            for s in chart.skyNotes
        ],
        "layers": [
            {
                "id": layer.id,
                "name": layer.name,
                "hidden": layer.hidden,
                "locked": layer.locked,
                "changes": [
                    {
                        "beat": c.beat,
                        "bpm": c.bpm,
                        "timeSignature": _fixedDict(c.timeSignature),
                        "speedRate": c.speedRate,
                    }
                    for c in layer.changes
                ],
            }
            for layer in chart.layers
        ],
    }


def _changeFromDict(c: dict) -> Change:
    return Change(
        beat=c["beat"],
        bpm=c["bpm"],
        timeSignature=_fixed(c["timeSignature"]),
        speedRate=c["speedRate"],
    )


def chartFromDict(d: dict) -> Chart:
    layers = [
        Layer(
            id=layer["id"],
            name=layer.get("name", ""),
            hidden=layer.get("hidden", False),
            locked=layer.get("locked", False),
            changes=[_changeFromDict(c) for c in layer["changes"]],
        )
        for layer in d.get("layers", [])
    ]

    # 旧形式（イベントが globalChanges に存在）からの移行。
    # 先頭レイヤーが空の場合はその changes へ取り込む。
    legacy_changes = d.get("globalChanges")
    if legacy_changes:
        if not layers:
            layers.append(Layer(id=0, changes=[]))
        if not layers[0].changes:
            layers[0].changes = [_changeFromDict(c) for c in legacy_changes]

    chart = Chart(
        # 旧プロジェクト(v1)を開いた場合も、保存時は新しいプロジェクト版に
        # 揃える（プロジェクトファイルの version を 1 のまま残さない）。
        version=max(int(d.get("version", 1)), PROJECT_VERSION),
        formatVersion=int(d.get("formatVersion", BEA_VERSION)),
        id=d["id"],
        difficultyType=Difficulty[d["difficultyType"]],
        difficulty=_fixed(d["difficulty"]),
        offset=d["offset"],
        laneExtension=int(d.get("laneExtension", 0)),
        notes=[
            Note(
                id=n["id"],
                beat=n["beat"],
                lane=n["lane"],
                width=n["width"],
                curveType=CurveType[n["curveType"]],
                flickType=FlickType[n["flickType"]],
                flag=NoteFlag[n["flag"]],
                layer=n["layer"],
                longNoteStep=LongNoteStepType[n.get("longNoteStep", "normal")],
            )
            for n in d.get("notes", [])
        ],
        longNotes=[
            LongNote(id=ln["id"], steps=list(ln["steps"]))
            for ln in d.get("longNotes", [])
        ],
        skyNotes=[
            SkyNote(
                id=s["id"],
                floatings=[
                    SkyNoteFloating(
                        beat=f["beat"],
                        lane=f["lane"],
                        positionY=f["positionY"],
                        laneCurveType=_curveNameOrNull(f.get("laneCurveType")),
                        positionYCurveType=_curveNameOrNull(
                            f.get("positionYCurveType")
                        ),
                    )
                    for f in s["floatings"]
                ],
            )
            for s in d.get("skyNotes", [])
        ],
        layers=layers,
    )
    ensureLayers(chart)
    normalizeLongNotes(chart)
    return chart


def saveChart(chart: Chart, path: Path):
    _validateChartId(chart.id)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(chartToDict(chart), f, ensure_ascii=False, indent=2)


def loadChart(path: Path) -> Chart:
    with open(path, "r", encoding="utf-8") as f:
        return chartFromDict(json.load(f))


# --- プロジェクトファイル（.beaproj: JSON, BGMパス保持） ---
def saveProject(
    chart: Chart,
    path: Path,
    bgm_path: str | None = None,
    image_png: bytes | None = None,
):
    _validateChartId(chart.id)
    d = chartToDict(chart)
    d["bgm"] = bgm_path or ""
    payload = json.dumps(d, ensure_ascii=False, indent=2).encode("utf-8")
    if image_png is not None:
        # 画像付き: PNGとして有効なファイルに譜面JSONを埋め込む
        path.write_bytes(
            embedPngChunk(image_png, EMBED_PROJECT_CHUNK, payload)
        )
        return
    with open(path, "w", encoding="utf-8") as f:
        f.write(payload.decode("utf-8"))


def loadProject(path: Path) -> tuple[Chart, str]:
    data = path.read_bytes()
    if isPngProject(data):
        project_data = readPngChunk(data, EMBED_PROJECT_CHUNK)
        if project_data is None:
            raise ValueError(
                "画像付きプロジェクトに譜面データが含まれていません"
            )
        d = json.loads(project_data.decode("utf-8"))
    else:
        d = json.loads(data.decode("utf-8"))
    bgm = d.get("bgm", "") or ""
    return chartFromDict(d), bgm


# --- バンドル（.beaprojx: ZIPに譜面JSON+BGM） ---
def _isSafeBundleEntry(name: str) -> bool:
    """ZIP内パスとして安全か（絶対パス・親ディレクトリ参照を禁止）"""
    if not name or "\\" in name:
        return False
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        return False
    # Windowsドライブレター対策
    return not (path.parts and ":" in path.parts[0])


def _safeBundleBasename(name: str) -> str:
    """ZIP内の音声名から、展開先に使えるファイル名を作る"""
    base = PurePosixPath(name).name.replace("\\", "_")
    base = "".join(
        char if char not in '\\/:*?"<>|' else "_" for char in base
    ).strip()
    base = base.rstrip(". ")
    if base in ("", ".", ".."):
        return "audio.bin"
    return base


def saveProjectBundle(
    chart: Chart,
    path: Path,
    bgm_path: str | None = None,
    image_png: bytes | None = None,
) -> None:
    """譜面JSONとBGMをZIPでまとめた .beaprojx を書き出す。

    音声は再圧縮せず ZIP_STORED で格納する（mp3/ogg等は既に圧縮済みで、
    モバイルでの保存時間を増やさないため）。
    image_png を指定すると、PNG画像にZIP全体を埋め込んだ
    「画像付きバンドル」として保存する。
    """
    _validateChartId(chart.id)
    audio_path: Path | None = None
    audio_entry = ""
    if bgm_path:
        audio_path = Path(bgm_path)
        if not audio_path.is_file():
            raise FileNotFoundError(f"音声ファイルが見つかりません: {bgm_path}")
        raw_name = str(bgm_path).replace("\\", "/").rsplit("/", 1)[-1]
        name = raw_name or "audio"
        if not Path(name).suffix:
            name += audio_path.suffix or ".bin"
        audio_entry = f"audio/{name}"

    d = chartToDict(chart)
    d["bgm"] = audio_entry
    project_payload = json.dumps(d, ensure_ascii=False, indent=2).encode("utf-8")
    manifest = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "project": BUNDLE_PROJECT_ENTRY,
        "audio": audio_entry,
    }

    def writeEntries(zf: zipfile.ZipFile) -> None:
        zf.writestr(
            BUNDLE_MANIFEST_ENTRY,
            json.dumps(manifest, ensure_ascii=False, indent=2).encode(
                "utf-8"
            ),
            compress_type=BUNDLE_JSON_COMPRESSION,
        )
        zf.writestr(
            BUNDLE_PROJECT_ENTRY,
            project_payload,
            compress_type=BUNDLE_JSON_COMPRESSION,
        )
        if audio_path is not None and audio_entry:
            zf.write(
                audio_path,
                arcname=audio_entry,
                compress_type=zipfile.ZIP_STORED,
            )

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        if image_png is None:
            with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
                writeEntries(zf)
        else:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", allowZip64=True) as zf:
                writeEntries(zf)
            tmp.write_bytes(
                embedPngChunk(
                    image_png, EMBED_BUNDLE_CHUNK, buffer.getvalue()
                )
            )
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def loadProjectBundle(path: Path, extract_dir: Path) -> tuple[Chart, str]:
    """ZIPの .beaprojx を読み込み、(譜面, 展開したBGMパス) を返す。

    画像付きバンドル（PNGコンテナ）の場合は、埋め込まれたZIPを
    メモリ上で読み込む。BGMは extract_dir に展開する。extract_dir は
    呼び出し側で一意なディレクトリを用意すること。
    """
    with open(path, "rb") as f:
        signature = f.read(len(PNG_SIGNATURE))
    if signature == PNG_SIGNATURE:
        raw = path.read_bytes()
        bundle_data = readPngChunk(raw, EMBED_BUNDLE_CHUNK)
        if bundle_data is None:
            raise ValueError(
                "画像付きバンドルに音声・譜面データが含まれていません"
            )
        source: Path | io.BytesIO = io.BytesIO(bundle_data)
    else:
        source = path

    try:
        with zipfile.ZipFile(source, "r") as zf:
            try:
                manifest_data = zf.read(BUNDLE_MANIFEST_ENTRY)
            except KeyError:
                manifest: dict = {}
            else:
                if len(manifest_data) > 8 * 1024 * 1024:
                    raise ValueError("beaprojx の manifest が大きすぎます")
                manifest = json.loads(manifest_data.decode("utf-8"))

            if manifest.get("format") not in (None, BUNDLE_FORMAT):
                raise ValueError("beaprojx 形式ではありません")
            version = int(manifest.get("version", 0) or 0)
            if version > BUNDLE_VERSION:
                raise ValueError(
                    f"新しいバージョン(v{version})のbeaprojxです"
                )

            project_entry = str(
                manifest.get("project") or BUNDLE_PROJECT_ENTRY
            )
            if not _isSafeBundleEntry(project_entry):
                raise ValueError("beaprojx の譜面パスが不正です")
            try:
                project_data = zf.read(project_entry)
            except KeyError as e:
                raise ValueError(
                    "beaprojx に譜面ファイルが含まれていません"
                ) from e
            if len(project_data) > 256 * 1024 * 1024:
                raise ValueError("beaprojx の譜面データが大きすぎます")
            d = json.loads(project_data.decode("utf-8"))
            chart = chartFromDict(d)

            audio_entry = str(manifest.get("audio") or d.get("bgm") or "")
            audio_path = ""
            if audio_entry:
                if not _isSafeBundleEntry(audio_entry):
                    raise ValueError("beaprojx の音声パスが不正です")
                try:
                    info = zf.getinfo(audio_entry)
                except KeyError as e:
                    raise ValueError(
                        "beaprojx に音声ファイルが含まれていません"
                    ) from e
                extract_dir.mkdir(parents=True, exist_ok=True)
                out_path = extract_dir / _safeBundleBasename(audio_entry)
                with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                audio_path = str(out_path)
            return chart, audio_path
    except zipfile.BadZipFile as e:
        raise ValueError("beaprojx ファイルが壊れています") from e


# --- 本番バイナリ（.bea: BGMパス無し） ---
def saveBinary(chart: Chart, path: Path):
    chart.export(path)


def _writeStr(f, value: str) -> None:
    data = value.encode("ascii")
    f.write(len(data).to_bytes(1, "little"))
    f.write(data)


def _readStr(f) -> str:
    (size,) = struct.unpack("<B", f.read(1))
    return f.read(size).decode("ascii")


def _writeCurve(f, curve: CurveType) -> None:
    f.write(curve.value.to_bytes(4, "little"))


def _readCurve(f) -> CurveType:
    (value,) = struct.unpack("<I", f.read(4))
    try:
        return CurveType(value)
    except ValueError:
        return CurveType.linear


def writeBinary(chart: Chart, path: Path) -> None:
    """v1 の .bea を書き出す。"""
    _validateChartId(chart.id)
    # エクスポートも正規化された状態で書き出す
    normalizeLongNotes(chart)
    _validateBinaryLimits(chart)
    with open(path, "wb") as f:
        f.write(BEA_SIGNATURE)
        f.write(BEA_VERSION.to_bytes(2, "little"))

        _writeStr(f, chart.id)
        f.write(chart.difficultyType.value.to_bytes(1, "little"))
        f.write(chart.difficulty.major.to_bytes(1, "little"))
        f.write(chart.difficulty.minor.to_bytes(1, "little"))
        f.write(struct.pack("<f", chart.offset))

        f.write(len(chart.notes).to_bytes(2, "little"))
        for note in chart.notes:
            f.writelines(note.toBytes())

        f.write(len(chart.longNotes).to_bytes(2, "little"))
        for longNote in chart.longNotes:
            f.writelines(longNote.toBytes())

        f.write(len(chart.skyNotes).to_bytes(2, "little"))
        for skyNote in chart.skyNotes:
            f.writelines(skyNote.toBytes())

        f.write(len(chart.layers).to_bytes(2, "little"))
        for layer in chart.layers:
            f.writelines(layer.toBytes())


def readBinary(path: Path) -> Chart:
    """v1 の .bea を読み込む。

    旧 v2〜v5 はサポートしない。v1 は文字列長前置・レイヤーごとの changes・
    longNoteStep・NoteFlag.hidden・スカイknot曲線を含む現行レイアウト。
    """
    with open(path, "rb") as f:
        signature = f.read(len(BEA_SIGNATURE))
        if signature != BEA_SIGNATURE:
            raise BeaVersionError(f"{path.name}: 対応する譜面ファイルではありません")
        (version,) = struct.unpack("<H", f.read(2))
        if version != BEA_VERSION:
            raise BeaVersionError(
                f"{path.name}: 対応していない譜面バージョン(v{version})です。"
                f"このアプリは v{BEA_VERSION} のみ対応しています"
            )

        chart_id = _readStr(f)
        (difficulty_type,) = struct.unpack("<B", f.read(1))
        major, minor = struct.unpack("<BB", f.read(2))
        (offset,) = struct.unpack("<f", f.read(4))

        (note_count,) = struct.unpack("<H", f.read(2))
        notes = []
        for _ in range(note_count):
            note_id, beat, lane, width = struct.unpack("<Hfff", f.read(14))
            curve_raw, flick_raw, flag_raw, layer = struct.unpack(
                "<BBBh", f.read(5)
            )
            (step_raw,) = struct.unpack("<B", f.read(1))
            notes.append(
                Note(
                    id=note_id,
                    beat=beat,
                    lane=lane,
                    width=width,
                    curveType=_curveFromValue(curve_raw),
                    flickType=_flickFromValue(flick_raw),
                    flag=_flagFromValue(flag_raw),
                    layer=layer,
                    longNoteStep=_longNoteStepFromValue(step_raw),
                )
            )

        (long_count,) = struct.unpack("<H", f.read(2))
        long_notes = []
        for _ in range(long_count):
            long_id, step_count = struct.unpack("<HH", f.read(4))
            steps = list(struct.unpack(f"<{step_count}H", f.read(2 * step_count)))
            long_notes.append(LongNote(id=long_id, steps=steps))

        (sky_count,) = struct.unpack("<H", f.read(2))
        sky_notes = []
        for _ in range(sky_count):
            sky_id, floating_count = struct.unpack("<HH", f.read(4))
            floatings = []
            for _ in range(floating_count):
                beat, lane, position_y = struct.unpack("<fff", f.read(12))
                lane_curve, position_curve = struct.unpack("<BB", f.read(2))
                floatings.append(
                    SkyNoteFloating(
                        beat=beat,
                        lane=lane,
                        positionY=position_y,
                        laneCurveType=_skyCurveFromValue(lane_curve),
                        positionYCurveType=_skyCurveFromValue(position_curve),
                    )
                )
            sky_notes.append(SkyNote(id=sky_id, floatings=floatings))

        (layer_count,) = struct.unpack("<H", f.read(2))
        layers = []
        for _ in range(layer_count):
            layer_id, change_count = struct.unpack("<HH", f.read(4))
            changes = [_readChange(f) for _ in range(change_count)]
            layers.append(Layer(id=layer_id, changes=changes))

    try:
        difficulty = Difficulty(difficulty_type)
    except ValueError as e:
        raise BeaVersionError(f"{path.name}: 未知の難易度タイプです") from e

    chart = Chart(
        version=PROJECT_VERSION,
        formatVersion=BEA_VERSION,
        id=chart_id,
        difficultyType=difficulty,
        difficulty=FixedInteger(major=major, minor=minor),
        offset=offset,
        notes=notes,
        longNotes=long_notes,
        skyNotes=sky_notes,
        layers=layers,
    )
    ensureLayers(chart)
    normalizeLongNotes(chart)
    return chart


def _readChange(f) -> Change:
    beat, bpm, major, minor, speed = struct.unpack("<ffBBf", f.read(14))
    return Change(
        beat=beat,
        bpm=bpm,
        timeSignature=FixedInteger(major=major, minor=minor),
        speedRate=speed,
    )


def _curveFromValue(value: int) -> CurveType:
    try:
        return CurveType(value)
    except ValueError:
        return CurveType.linear


def _skyCurveFromValue(value: int) -> CurveType | None:
    """knot の曲線値を読む。5 は「自動」(None) を表す。"""
    if value == SKY_CURVE_AUTO_VALUE:
        return None
    return _curveFromValue(value)


def _flickFromValue(value: int) -> FlickType:
    try:
        return FlickType(value)
    except ValueError:
        return FlickType.none


def _flagFromValue(value: int) -> NoteFlag:
    try:
        return NoteFlag(value)
    except ValueError:
        return NoteFlag.none


def _longNoteStepFromValue(value: int) -> LongNoteStepType:
    try:
        return LongNoteStepType(value)
    except ValueError:
        return LongNoteStepType.normal


def loadBinary(path: Path) -> Chart:
    return readBinary(path)
