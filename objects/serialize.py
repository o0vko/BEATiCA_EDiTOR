"""譜面の読み込み・保存を一箇所にまとめたモジュール（JSON形式）。"""

import json
import os
import shutil
import struct
import zipfile
from pathlib import Path, PurePosixPath

from objects.chart import Chart, Difficulty, ensureLayers, normalizeLongNotes
from objects.note import (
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
# 1: 初期（読み込み不可。id の長さを持たないため）
# 2: id の長さを前置、スカイノーツの knot に lane/positionY それぞれの
#    curveType を追加。イベントは globalChanges に保持。
# 3: globalChanges セクションを廃止。イベントは各レイヤー(既定は Default=id0)
#    の changes に保持。v2 以前は読み込み時に先頭レイヤーへ移行する。
# 4: ノーツにロングノーツ中間点の種別(longNoteStep: normal/hidden/skip)を追加。
# 5: ロングノーツ始点/終点の「なし」タイプ(NoteFlag.hidden)を追加。
BEA_SIGNATURE = b"BEATiCA"
BEA_VERSION = 5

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


class BeaVersionError(ValueError):
    """読み込めないバージョンの .bea ファイル"""


def _fixed(d: dict) -> FixedInteger:
    return FixedInteger(major=d["major"], minor=d["minor"])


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
                "skyNote": n.skyNote,
                "longNoteStep": n.longNoteStep.name,
            }
            for n in chart.notes
        ],
        "longNotes": [
            {"id": ln.id, "skyNote": ln.skyNote, "steps": list(ln.steps)}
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
                "skyNote": layer.skyNote,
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
            skyNote=layer["skyNote"],
            changes=[_changeFromDict(c) for c in layer["changes"]],
        )
        for layer in d.get("layers", [])
    ]

    # 旧形式（イベントが globalChanges に存在）からの移行。
    # 先頭レイヤーが空の場合はその changes へ取り込む。
    legacy_changes = d.get("globalChanges")
    if legacy_changes:
        if not layers:
            layers.append(Layer(id=0, skyNote=0, changes=[]))
        if not layers[0].changes:
            layers[0].changes = [_changeFromDict(c) for c in legacy_changes]

    chart = Chart(
        version=d.get("version", 1),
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
                skyNote=n["skyNote"],
                longNoteStep=LongNoteStepType[n.get("longNoteStep", "normal")],
            )
            for n in d.get("notes", [])
        ],
        longNotes=[
            LongNote(id=ln["id"], skyNote=ln["skyNote"], steps=list(ln["steps"]))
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
    with open(path, "w", encoding="utf-8") as f:
        json.dump(chartToDict(chart), f, ensure_ascii=False, indent=2)


def loadChart(path: Path) -> Chart:
    with open(path, "r", encoding="utf-8") as f:
        return chartFromDict(json.load(f))


# --- プロジェクトファイル（.beaproj: JSON, BGMパス保持） ---
def saveProject(chart: Chart, path: Path, bgm_path: str | None = None):
    d = chartToDict(chart)
    d["bgm"] = bgm_path or ""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


def loadProject(path: Path) -> tuple[Chart, str]:
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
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
    chart: Chart, path: Path, bgm_path: str | None = None
) -> None:
    """譜面JSONとBGMをZIPでまとめた .beaprojx を書き出す。

    音声は再圧縮せず ZIP_STORED で格納する（mp3/ogg等は既に圧縮済みで、
    モバイルでの保存時間を増やさないため）。
    """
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
    manifest = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "project": BUNDLE_PROJECT_ENTRY,
        "audio": audio_entry,
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
            zf.writestr(
                BUNDLE_MANIFEST_ENTRY,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode(
                    "utf-8"
                ),
                compress_type=BUNDLE_JSON_COMPRESSION,
            )
            zf.writestr(
                BUNDLE_PROJECT_ENTRY,
                json.dumps(d, ensure_ascii=False, indent=2).encode("utf-8"),
                compress_type=BUNDLE_JSON_COMPRESSION,
            )
            if audio_path is not None and audio_entry:
                zf.write(
                    audio_path,
                    arcname=audio_entry,
                    compress_type=zipfile.ZIP_STORED,
                )
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def loadProjectBundle(path: Path, extract_dir: Path) -> tuple[Chart, str]:
    """ZIPの .beaprojx を読み込み、(譜面, 展開したBGMパス) を返す。

    BGMは extract_dir に展開する。extract_dir は呼び出し側で一意な
    ディレクトリを用意すること。
    """
    try:
        with zipfile.ZipFile(path, "r") as zf:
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
    data = value.encode("utf-8")
    f.write(len(data).to_bytes(4, "little"))
    f.write(data)


def _readStr(f) -> str:
    (size,) = struct.unpack("<I", f.read(4))
    return f.read(size).decode("utf-8")


def _writeCurve(f, curve: CurveType) -> None:
    f.write(curve.value.to_bytes(4, "little"))


def _readCurve(f) -> CurveType:
    (value,) = struct.unpack("<I", f.read(4))
    try:
        return CurveType(value)
    except ValueError:
        return CurveType.linear


def writeBinary(chart: Chart, path: Path) -> None:
    """バージョン付きで .bea を書き出す（読み込み側は version で分岐する）"""
    # エクスポートも正規化された状態で書き出す
    normalizeLongNotes(chart)
    with open(path, "wb") as f:
        f.write(BEA_SIGNATURE)
        f.write(BEA_VERSION.to_bytes(4, "little"))

        _writeStr(f, chart.id)
        f.write(chart.difficultyType.value.to_bytes(4, "little"))
        f.write(chart.difficulty.major.to_bytes(4, "little"))
        f.write(chart.difficulty.minor.to_bytes(4, "little"))
        f.write(struct.pack("<f", chart.offset))

        f.write(len(chart.notes).to_bytes(4, "little"))
        for note in chart.notes:
            f.writelines(note.toBytes())

        f.write(len(chart.longNotes).to_bytes(4, "little"))
        for longNote in chart.longNotes:
            f.writelines(longNote.toBytes())

        f.write(len(chart.skyNotes).to_bytes(4, "little"))
        for skyNote in chart.skyNotes:
            f.writelines(skyNote.toBytes())

        f.write(len(chart.layers).to_bytes(4, "little"))
        for layer in chart.layers:
            f.writelines(layer.toBytes())


def readBinary(path: Path) -> Chart:
    """バージョンを見て読み込み分岐する .bea ローダー"""
    with open(path, "rb") as f:
        signature = f.read(len(BEA_SIGNATURE))
        if signature != BEA_SIGNATURE:
            raise BeaVersionError(f"{path.name}: 対応する譜面ファイルではありません")
        (version,) = struct.unpack("<I", f.read(4))

        if version > BEA_VERSION:
            raise BeaVersionError(
                f"{path.name}: 新しいバージョン(v{version})の譜面です。"
                f"このアプリ(v{BEA_VERSION})では開けません"
            )
        if version < 2:
            raise BeaVersionError(
                f"{path.name}: バージョン1の譜面は読み込めません。"
                "再エクスポートしてください"
            )

        chart_id = _readStr(f)
        (difficulty_type,) = struct.unpack("<I", f.read(4))
        major, minor = struct.unpack("<II", f.read(8))
        (offset,) = struct.unpack("<f", f.read(4))

        (note_count,) = struct.unpack("<I", f.read(4))
        notes = []
        for _ in range(note_count):
            note_id, beat, lane, width = struct.unpack("<Ifff", f.read(16))
            curve_raw, flick_raw, flag_raw, layer, sky_note = struct.unpack(
                "<IIIiI", f.read(20)
            )
            if version >= 4:
                (step_raw,) = struct.unpack("<I", f.read(4))
            else:
                step_raw = 0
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
                    skyNote=sky_note,
                    longNoteStep=_longNoteStepFromValue(step_raw),
                )
            )

        (long_count,) = struct.unpack("<I", f.read(4))
        long_notes = []
        for _ in range(long_count):
            long_id, sky_note, step_count = struct.unpack("<III", f.read(12))
            steps = list(struct.unpack(f"<{step_count}I", f.read(4 * step_count)))
            long_notes.append(LongNote(id=long_id, skyNote=sky_note, steps=steps))

        (sky_count,) = struct.unpack("<I", f.read(4))
        sky_notes = []
        for _ in range(sky_count):
            sky_id, floating_count = struct.unpack("<II", f.read(8))
            floatings = []
            for _ in range(floating_count):
                beat, lane, position_y = struct.unpack("<fff", f.read(12))
                lane_curve, position_curve = struct.unpack("<II", f.read(8))
                floatings.append(
                    SkyNoteFloating(
                        beat=beat,
                        lane=lane,
                        positionY=position_y,
                        laneCurveType=_curveFromValue(lane_curve),
                        positionYCurveType=_curveFromValue(position_curve),
                    )
                )
            sky_notes.append(SkyNote(id=sky_id, floatings=floatings))

        (layer_count,) = struct.unpack("<I", f.read(4))
        layers = []
        for _ in range(layer_count):
            layer_id, layer_sky = struct.unpack("<II", f.read(8))
            (change_count,) = struct.unpack("<I", f.read(4))
            changes = [_readChange(f) for _ in range(change_count)]
            layers.append(Layer(id=layer_id, skyNote=layer_sky, changes=changes))

        # v2 以前は末尾に globalChanges セクションがある。読み込んで先頭
        # レイヤー（Default）へ移行する（v3 以降はセクション自体が無い）。
        legacy_changes = []
        if version <= 2:
            (global_count,) = struct.unpack("<I", f.read(4))
            legacy_changes = [_readChange(f) for _ in range(global_count)]

    try:
        difficulty = Difficulty(difficulty_type)
    except ValueError as e:
        raise BeaVersionError(f"{path.name}: 未知の難易度タイプです") from e

    if legacy_changes:
        if not layers:
            layers.append(Layer(id=0, skyNote=0, changes=[]))
        if not layers[0].changes:
            layers[0].changes = legacy_changes

    chart = Chart(
        version=version,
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
    beat, bpm, major, minor, speed = struct.unpack("<ffIIf", f.read(20))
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
