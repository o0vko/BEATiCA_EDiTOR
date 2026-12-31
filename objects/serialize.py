"""譜面の読み込み・保存を一箇所にまとめたモジュール（JSON/ZIP/BEA）。"""

import io
import json
import os
import shutil
import struct
import zipfile
from pathlib import Path, PurePosixPath

from etc import diagnostics
from objects.chart import (
    BEA_FORMAT_VERSION,
    PROJECT_VERSION,
    Chart,
    Difficulty,
    enforceLongNoteConnectionOrder,
    enforceSkyKnotBeats,
    ensureConnectionIds,
    ensureLayers,
    isValidChartId,
    validateChart,
)
from objects.note import (
    SKY_CURVE_AUTO_VALUE,
    Change,
    Connection,
    ConnectionRole,
    ConnectorType,
    CurveType,
    EndpointType,
    FlickType,
    Layer,
    LongNote,
    Note,
    NoteFlag,
    SkyAnchorKind,
    SkyNote,
    SkyNoteFloating,
)
from objects.types import FixedInteger

# --- 本番バイナリ(.bea)のバージョン ---
# 1: 旧形式（notesにロングのステップを含み、LongNote.stepsがノーツID参照）
# 2: 現行形式。通常ノーツのみをnotesに置き、LongNoteがconnectionsを所有する。
BEA_SIGNATURE = b"BEATiCA"
BEA_VERSION = BEA_FORMAT_VERSION

# --- バンドル(.beaprojx) ---
# 譜面JSONとBGMをZIPでまとめた、音源込みで持ち運べる形式。
BUNDLE_FORMAT = "beaprojx"
BUNDLE_VERSION = 2
BUNDLE_MANIFEST_ENTRY = "manifest.json"
BUNDLE_PROJECT_ENTRY = "project.beaproj"

# zlib が無い環境でも ZIP を作れるようにする（音声は常に無圧縮）
try:
    import zlib  # noqa: F401

    BUNDLE_JSON_COMPRESSION = zipfile.ZIP_DEFLATED
except ImportError:  # pragma: no cover
    BUNDLE_JSON_COMPRESSION = zipfile.ZIP_STORED


# --- 旧画像付きプロジェクト（PNGコンテナ）の読み込み互換 ---
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EMBED_PROJECT_CHUNK = b"beAt"
EMBED_BUNDLE_CHUNK = b"beZP"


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


def _fixedDict(v: FixedInteger) -> dict:
    return {"major": v.major, "minor": v.minor}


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


def _curveNameOrNull(value) -> CurveType | None:
    """旧データ(欠損)は None=自動として扱う"""
    if not value:
        return None
    try:
        return CurveType[value]
    except KeyError:
        return None


def _logMigration(message: str) -> None:
    diagnostics.log(f"[migrate] {message}\n")


def _floatingsToDict(floatings: list[SkyNoteFloating]) -> list[dict]:
    return [
        {
            "beat": f.beat,
            "lane": f.lane,
            "positionY": f.positionY,
            "laneCurveType": f.laneCurveType.name if f.laneCurveType else None,
            "positionYCurveType": (
                f.positionYCurveType.name if f.positionYCurveType else None
            ),
        }
        for f in floatings
    ]


def _floatingsFromDict(items: list[dict]) -> list[SkyNoteFloating]:
    return [
        SkyNoteFloating(
            beat=f["beat"],
            lane=f["lane"],
            positionY=f["positionY"],
            laneCurveType=_curveNameOrNull(f.get("laneCurveType")),
            positionYCurveType=_curveNameOrNull(
                f.get("positionYCurveType")
            ),
        )
        for f in items
    ]


# ---------------------------------------------------------------------------
# プロジェクトJSON（現行 v3）
# ---------------------------------------------------------------------------


def chartToDict(chart: Chart) -> dict:
    validateChart(chart)
    return {
        "version": PROJECT_VERSION,
        "formatVersion": BEA_FORMAT_VERSION,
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
            }
            for n in chart.notes
        ],
        "longNotes": [
            {
                "id": ln.id,
                "layer": ln.layer,
                "connections": [
                    (
                        {
                            "type": "connector",
                            "beat": c.beat,
                            "lane": c.lane,
                            "width": c.width,
                            "curveType": c.curveType.name,
                            "connectorType": c.connectorType.name,
                        }
                        if c.isConnector
                        else {
                            "type": c.role.name,
                            "beat": c.beat,
                            "lane": c.lane,
                            "width": c.width,
                            "curveType": c.curveType.name,
                            "endpointType": c.endpointType.name,
                            "flickType": c.flickType.name,
                        }
                    )
                    for c in ln.connections
                ],
            }
            for ln in chart.longNotes
        ],
        "skyNotes": [
            {
                "anchorKind": s.anchorKind.name,
                "anchorId": s.anchorId,
                "floatings": _floatingsToDict(s.floatings),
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


def _connectionFromDict(c: dict) -> Connection:
    role_name = c["type"]
    try:
        role = ConnectionRole[role_name]
    except KeyError as e:
        raise ValueError(f"不正な接続点タイプです: {role_name}") from e
    curve = CurveType[c["curveType"]]
    if role == ConnectionRole.connector:
        try:
            connector_type = ConnectorType[c["connectorType"]]
        except KeyError as e:
            raise ValueError(
                f"不正なコネクター種別です: {c.get('connectorType')}"
            ) from e
        return Connection(
            role=role,
            beat=c["beat"],
            lane=c["lane"],
            width=c["width"],
            curveType=curve,
            connectorType=connector_type,
        )
    try:
        endpoint_type = EndpointType[c["endpointType"]]
    except KeyError as e:
        raise ValueError(
            f"不正な端点タイプです: {c.get('endpointType')}"
        ) from e
    return Connection(
        role=role,
        beat=c["beat"],
        lane=c["lane"],
        width=c["width"],
        curveType=curve,
        endpointType=endpoint_type,
        flickType=FlickType[c["flickType"]],
    )


def chartFromDict(d: dict) -> Chart:
    version = int(d.get("version", 1) or 1)
    if version > PROJECT_VERSION:
        raise ValueError(
            f"新しいプロジェクトバージョン(v{version})です。"
            f"このアプリは v{PROJECT_VERSION} まで対応しています"
        )
    if version < PROJECT_VERSION:
        return _migrateLegacyChart(d)

    format_version = int(d.get("formatVersion", BEA_FORMAT_VERSION))
    if format_version > BEA_FORMAT_VERSION:
        raise ValueError(
            f"新しい譜面形式(v{format_version})には対応していません"
        )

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

    notes = [
        Note(
            id=n["id"],
            beat=n["beat"],
            lane=n["lane"],
            width=n["width"],
            curveType=CurveType[n["curveType"]],
            flickType=FlickType[n["flickType"]],
            flag=NoteFlag[n["flag"]],
            layer=n["layer"],
        )
        for n in d.get("notes", [])
    ]

    long_notes: list[LongNote] = []
    for ln in d.get("longNotes", []):
        connections = [
            _connectionFromDict(c) for c in ln.get("connections", [])
        ]
        long_notes.append(
            LongNote(
                id=ln["id"],
                layer=ln["layer"],
                connections=connections,
            )
        )

    sky_notes = [
        SkyNote(
            anchorKind=SkyAnchorKind[s["anchorKind"]],
            anchorId=s["anchorId"],
            floatings=_floatingsFromDict(s.get("floatings", [])),
        )
        for s in d.get("skyNotes", [])
    ]

    chart = Chart(
        version=PROJECT_VERSION,
        formatVersion=BEA_FORMAT_VERSION,
        id=d["id"],
        difficultyType=Difficulty[d["difficultyType"]],
        difficulty=_fixed(d["difficulty"]),
        offset=d["offset"],
        laneExtension=int(d.get("laneExtension", 0)),
        notes=notes,
        longNotes=long_notes,
        skyNotes=sky_notes,
        layers=layers,
    )
    ensureLayers(chart)
    ensureConnectionIds(chart)
    validateChart(chart)
    return chart


# ---------------------------------------------------------------------------
# 旧プロジェクト(v1/v2)・旧bea v1 → 現行モデルへの移行
# ---------------------------------------------------------------------------

_OLD_ENDPOINT_MAP = {
    "longNote": EndpointType.normal,
    "trace": EndpointType.trace,
    "hidden": EndpointType.none,
}
_OLD_CONNECTOR_MAP = {
    "normal": ConnectorType.normal,
    "hidden": ConnectorType.invisible,
    "skip": ConnectorType.ignored,
}


def _migrateLegacyChart(d: dict) -> Chart:
    """旧形式（notesにロングステップを含む形式）の dict を現行Chartへ移行する。"""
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
    legacy_changes = d.get("globalChanges")
    if legacy_changes:
        if not layers:
            layers.append(Layer(id=0, changes=[]))
        if not layers[0].changes:
            layers[0].changes = [
                _changeFromDict(c) for c in legacy_changes
            ]

    old_notes: dict[int, dict] = {}
    for raw in d.get("notes", []):
        note_id = int(raw["id"])
        if note_id in old_notes:
            raise ValueError(f"旧形式のノーツIDが重複しています: {note_id}")
        old_notes[note_id] = {
            "id": note_id,
            "beat": raw["beat"],
            "lane": raw["lane"],
            "width": raw["width"],
            "curveType": raw["curveType"],
            "flickType": raw["flickType"],
            "flag": raw.get("flag", "none"),
            "layer": raw["layer"],
            "longNoteStep": raw.get("longNoteStep", "normal"),
        }

    old_long_notes = d.get("longNotes", [])
    seen_long_ids: set[int] = set()
    for raw in old_long_notes:
        ln_id = int(raw["id"])
        if ln_id in seen_long_ids:
            raise ValueError(
                f"旧形式のロングノーツIDが重複しています: {ln_id}"
            )
        seen_long_ids.add(ln_id)

    consumed_ids: set[int] = set()
    old_step_owners: dict[int, set[int]] = {}
    migrated_long_notes: list[LongNote] = []

    for raw in old_long_notes:
        ln_id = int(raw["id"])
        raw_steps = list(raw.get("steps", []))
        unique_steps: list[int] = []
        seen_steps: set[int] = set()
        for step_id in raw_steps:
            step_id = int(step_id)
            if step_id in seen_steps:
                _logMigration(
                    f"ロングノーツ{ln_id}: 重複ステップID {step_id} を削除"
                )
                continue
            seen_steps.add(step_id)
            if step_id not in old_notes:
                _logMigration(
                    f"ロングノーツ{ln_id}: 存在しないステップID {step_id} を削除"
                )
                continue
            unique_steps.append(step_id)

        unique_steps.sort(key=lambda step_id: old_notes[step_id]["beat"])

        if len(unique_steps) == 0:
            _logMigration(
                f"ロングノーツ{ln_id}: 有効な接続点がないため破棄"
            )
            continue
        if len(unique_steps) == 1:
            _logMigration(
                f"ロングノーツ{ln_id}: 1接点のみのため通常ノーツへ降格"
            )
            continue

        first_record = old_notes[unique_steps[0]]
        layer = int(first_record["layer"])
        if any(
            int(old_notes[step_id]["layer"]) != layer
            for step_id in unique_steps[1:]
        ):
            _logMigration(
                f"ロングノーツ{ln_id}: ステップ間のレイヤー差を始点レイヤー"
                f"({layer})へ統一"
            )

        connections: list[Connection] = []
        last_index = len(unique_steps) - 1
        for index, step_id in enumerate(unique_steps):
            record = old_notes[step_id]
            old_flag = record["flag"]
            if index == 0:
                role = ConnectionRole.start
            elif index == last_index:
                role = ConnectionRole.end
            else:
                role = ConnectionRole.connector

            if role == ConnectionRole.connector:
                connector_type = _OLD_CONNECTOR_MAP.get(
                    record["longNoteStep"], ConnectorType.normal
                )
                if record["flickType"] != "none":
                    _logMigration(
                        f"ロングノーツ{ln_id}: コネクター{step_id}の"
                        "フリック設定を破棄"
                    )
                connections.append(
                    Connection(
                        role=role,
                        beat=record["beat"],
                        lane=record["lane"],
                        width=record["width"],
                        curveType=CurveType[record["curveType"]],
                        connectorType=connector_type,
                    )
                )
            else:
                endpoint_type = _OLD_ENDPOINT_MAP.get(
                    old_flag, EndpointType.normal
                )
                connections.append(
                    Connection(
                        role=role,
                        beat=record["beat"],
                        lane=record["lane"],
                        width=record["width"],
                        curveType=CurveType[record["curveType"]],
                        endpointType=endpoint_type,
                        flickType=FlickType[record["flickType"]],
                    )
                )
            consumed_ids.add(step_id)
            old_step_owners.setdefault(step_id, set()).add(ln_id)

        long_note = LongNote(id=ln_id, layer=layer, connections=connections)
        if enforceLongNoteConnectionOrder(long_note):
            _logMigration(
                f"ロングノーツ{ln_id}: 拍順・0長制約を補正"
            )
        migrated_long_notes.append(long_note)

    normal_notes: list[Note] = []
    for note_id, record in old_notes.items():
        if note_id in consumed_ids:
            continue
        old_flag = record["flag"]
        if old_flag in ("none", "trace", "damage"):
            flag = NoteFlag[old_flag]
        else:
            _logMigration(
                f"ノーツ{note_id}: 孤立した旧フラグ {old_flag} を none に変換"
            )
            flag = NoteFlag.none
        normal_notes.append(
            Note(
                id=note_id,
                beat=record["beat"],
                lane=record["lane"],
                width=record["width"],
                curveType=CurveType[record["curveType"]],
                flickType=FlickType[record["flickType"]],
                flag=flag,
                layer=int(record["layer"]),
            )
        )

    normal_ids = {note.id for note in normal_notes}

    sky_notes: list[SkyNote] = []
    seen_sky_keys: set[tuple[SkyAnchorKind, int]] = set()
    for raw in d.get("skyNotes", []):
        old_anchor_id = int(raw["id"])
        anchor: tuple[SkyAnchorKind, int] | None = None
        if old_anchor_id in old_step_owners:
            owners = old_step_owners[old_anchor_id]
            if len(owners) != 1:
                raise ValueError(
                    f"スカイノーツのアンカー id={old_anchor_id} が"
                    "複数のロングノーツに共有されており特定できません"
                )
            long_id = next(iter(owners))
            anchor = (SkyAnchorKind.long, long_id)
        elif old_anchor_id in normal_ids:
            anchor = (SkyAnchorKind.note, old_anchor_id)
        else:
            _logMigration(
                f"スカイノーツ id={old_anchor_id}: アンカーが見つからないため破棄"
            )
            continue

        if anchor in seen_sky_keys:
            _logMigration(
                f"スカイノーツ アンカー{anchor[0].name}({anchor[1]}):"
                "重複を破棄"
            )
            continue
        seen_sky_keys.add(anchor)
        floatings = _floatingsFromDict(raw.get("floatings", []))
        enforceSkyKnotBeats(floatings)
        sky_notes.append(
            SkyNote(
                anchorKind=anchor[0],
                anchorId=anchor[1],
                floatings=floatings,
            )
        )

    chart = Chart(
        version=PROJECT_VERSION,
        formatVersion=BEA_FORMAT_VERSION,
        id=d["id"],
        difficultyType=Difficulty[d["difficultyType"]],
        difficulty=_fixed(d["difficulty"]),
        offset=d["offset"],
        laneExtension=int(d.get("laneExtension", 0)),
        notes=normal_notes,
        longNotes=migrated_long_notes,
        skyNotes=sky_notes,
        layers=layers,
    )
    ensureLayers(chart)
    ensureConnectionIds(chart)
    validateChart(chart)
    return chart


# ---------------------------------------------------------------------------
# プロジェクトファイル（.beaproj / .beaprojx）
# ---------------------------------------------------------------------------


def saveChart(chart: Chart, path: Path):
    _validateChartId(chart.id)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(chartToDict(chart), f, ensure_ascii=False, indent=2)


def loadChart(path: Path) -> Chart:
    with open(path, "r", encoding="utf-8") as f:
        return chartFromDict(json.load(f))


def saveProject(
    chart: Chart,
    path: Path,
    bgm_path: str | None = None,
):
    _validateChartId(chart.id)
    d = chartToDict(chart)
    d["bgm"] = bgm_path or ""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)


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


def _isSafeBundleEntry(name: str) -> bool:
    """ZIP内パスとして安全か（絶対パス・親ディレクトリ参照を禁止）"""
    if not name or "\\" in name:
        return False
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        return False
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
) -> None:
    """譜面JSONとBGMをZIPでまとめた .beaprojx を書き出す。"""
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
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
            writeEntries(zf)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def loadProjectBundle(path: Path, extract_dir: Path) -> tuple[Chart, str]:
    """ZIPの .beaprojx を読み込み、(譜面, 展開したBGMパス) を返す。"""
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
    except (KeyError, json.JSONDecodeError) as e:
        raise ValueError(f"beaprojx の譜面データが不正です: {e}") from e


# ---------------------------------------------------------------------------
# 本番バイナリ（.bea）
# ---------------------------------------------------------------------------


def saveBinary(chart: Chart, path: Path):
    chart.export(path)


def _writeStr(f, value: str) -> None:
    data = value.encode("ascii")
    f.write(len(data).to_bytes(1, "little"))
    f.write(data)


def _readStr(f) -> str:
    (size,) = struct.unpack("<B", f.read(1))
    return f.read(size).decode("ascii")


def _prepareBinaryData(chart: Chart):
    """書き出し用のID振り直しと配列を用意する（chartは変更しない）。"""
    validateChart(chart)

    ordered_notes = sorted(chart.notes, key=lambda note: note.beat)
    note_id_map = {note.id: index for index, note in enumerate(ordered_notes)}

    ordered_long_notes = sorted(
        chart.longNotes, key=lambda longNote: (longNote.start.beat, longNote.id)
    )
    long_id_map = {
        longNote.id: index
        for index, longNote in enumerate(ordered_long_notes)
    }

    mapped_sky_notes: list[tuple[SkyNote, int]] = []
    for sky_note in chart.skyNotes:
        if sky_note.anchorKind == SkyAnchorKind.note:
            mapped_id = note_id_map.get(sky_note.anchorId)
            if mapped_id is None:
                raise ValueError(
                    f"スカイノーツのアンカーノーツが見つかりません: "
                    f"id={sky_note.anchorId}"
                )
        else:
            mapped_id = long_id_map.get(sky_note.anchorId)
            if mapped_id is None:
                raise ValueError(
                    f"スカイノーツのアンカーロングノーツが見つかりません: "
                    f"id={sky_note.anchorId}"
                )
        mapped_sky_notes.append((sky_note, mapped_id))

    _validateBinaryLimits(
        chart,
        ordered_notes,
        ordered_long_notes,
        mapped_sky_notes,
    )
    return ordered_notes, ordered_long_notes, mapped_sky_notes


def _validateBinaryLimits(
    chart: Chart,
    ordered_notes: list[Note],
    ordered_long_notes: list[LongNote],
    mapped_sky_notes: list[tuple[SkyNote, int]],
) -> None:
    _requireU8(chart.difficulty.major, "難易度 major")
    _requireU8(chart.difficulty.minor, "難易度 minor")

    _requireU16(len(ordered_notes), "ノーツ数")
    for note in ordered_notes:
        _requireU16(note.layer, "ノーツのレイヤーID")

    _requireU16(len(ordered_long_notes), "ロングノーツ数")
    for longNote in ordered_long_notes:
        _requireU16(longNote.layer, "ロングノーツのレイヤーID")
        _requireU16(len(longNote.connections), "ロングノーツの接続点数")

    _requireU16(len(mapped_sky_notes), "スカイノーツ数")
    for sky_note, mapped_id in mapped_sky_notes:
        _requireU16(mapped_id, "スカイノーツのアンカーID")
        _requireU16(len(sky_note.floatings), "knot数")

    _requireU16(len(chart.layers), "レイヤー数")
    for layer in chart.layers:
        _requireU16(layer.id, "レイヤーID")
        _requireU16(len(layer.changes), "変化数")
        for change in layer.changes:
            _requireU8(change.timeSignature.major, "拍子の分子")
            _requireU8(change.timeSignature.minor, "拍子の分母")


def writeBinary(chart: Chart, path: Path) -> None:
    """v2 の .bea を書き出す。"""
    _validateChartId(chart.id)
    (
        ordered_notes,
        ordered_long_notes,
        mapped_sky_notes,
    ) = _prepareBinaryData(chart)
    with open(path, "wb") as f:
        f.write(BEA_SIGNATURE)
        f.write(BEA_VERSION.to_bytes(2, "little"))

        _writeStr(f, chart.id)
        f.write(chart.difficultyType.value.to_bytes(1, "little"))
        f.write(chart.difficulty.major.to_bytes(1, "little"))
        f.write(chart.difficulty.minor.to_bytes(1, "little"))
        f.write(struct.pack("<f", chart.offset))

        f.write(len(ordered_notes).to_bytes(2, "little"))
        f.writelines(
            struct.pack(
                "<HfffBBBH",
                new_id,
                note.beat,
                note.lane,
                note.width,
                note.curveType.value,
                note.flickType.value,
                note.flag.value,
                note.layer,
            )
            for new_id, note in enumerate(ordered_notes)
        )

        f.write(len(ordered_long_notes).to_bytes(2, "little"))
        for new_long_id, longNote in enumerate(ordered_long_notes):
            f.write(
                struct.pack(
                    "<HHH",
                    new_long_id,
                    longNote.layer,
                    len(longNote.connections),
                )
            )
            f.writelines(
                connection.toBytes() for connection in longNote.connections
            )

        f.write(len(mapped_sky_notes).to_bytes(2, "little"))
        for sky_note, mapped_id in mapped_sky_notes:
            f.write(
                struct.pack(
                    "<BHH",
                    sky_note.anchorKind.value,
                    mapped_id,
                    len(sky_note.floatings),
                )
            )
            for floating in sky_note.floatings:
                f.writelines(floating.toBytes())

        f.write(len(chart.layers).to_bytes(2, "little"))
        for layer in chart.layers:
            f.writelines(layer.toBytes())


def _readChange(f) -> Change:
    beat, bpm, major, minor, speed = struct.unpack("<ffBBf", f.read(14))
    return Change(
        beat=beat,
        bpm=bpm,
        timeSignature=FixedInteger(major=major, minor=minor),
        speedRate=speed,
    )


def readBinary(path: Path) -> Chart:
    """v1（移行）または v2 の .bea を読み込む。"""
    with open(path, "rb") as f:
        signature = f.read(len(BEA_SIGNATURE))
        if signature != BEA_SIGNATURE:
            raise BeaVersionError(f"{path.name}: 対応する譜面ファイルではありません")
        (version,) = struct.unpack("<H", f.read(2))
        if version == 1:
            return _readBinaryV1(f, path.name)
        if version == 2:
            return _readBinaryV2(f, path.name)
        raise BeaVersionError(
            f"{path.name}: 対応していない譜面バージョン(v{version})です。"
            f"このアプリは v1/v2 に対応しています"
        )


def _readEnum(cls, value: int, name: str):
    try:
        return cls(value)
    except ValueError as e:
        raise ValueError(f"不正な{name}値です: {value}") from e


def _readBinaryV2(f, filename: str) -> Chart:
    chart_id = _readStr(f)
    (difficulty_type,) = struct.unpack("<B", f.read(1))
    try:
        difficulty = Difficulty(difficulty_type)
    except ValueError as e:
        raise BeaVersionError(f"{filename}: 未知の難易度タイプです") from e
    major, minor = struct.unpack("<BB", f.read(2))
    (offset,) = struct.unpack("<f", f.read(4))

    (note_count,) = struct.unpack("<H", f.read(2))
    notes: list[Note] = []
    for _ in range(note_count):
        (
            note_id,
            beat,
            lane,
            width,
            curve_raw,
            flick_raw,
            flag_raw,
            layer,
        ) = struct.unpack("<HfffBBBH", f.read(19))
        notes.append(
            Note(
                id=note_id,
                beat=beat,
                lane=lane,
                width=width,
                curveType=_readEnum(CurveType, curve_raw, "curveType"),
                flickType=_readEnum(FlickType, flick_raw, "flickType"),
                flag=_readEnum(NoteFlag, flag_raw, "note flag"),
                layer=layer,
            )
        )

    (long_count,) = struct.unpack("<H", f.read(2))
    long_notes: list[LongNote] = []
    for _ in range(long_count):
        long_id, layer, connection_count = struct.unpack("<HHH", f.read(6))
        connections: list[Connection] = []
        for _conn_index in range(connection_count):
            (
                beat,
                lane,
                width,
                curve_raw,
                role_raw,
                subtype_raw,
                flick_raw,
            ) = struct.unpack("<fffBBBB", f.read(16))
            role = _readEnum(ConnectionRole, role_raw, "接続点ロール")
            curve = _readEnum(CurveType, curve_raw, "curveType")
            if role == ConnectionRole.connector:
                connector_type = _readEnum(
                    ConnectorType, subtype_raw, "connectorType"
                )
                if flick_raw != 0:
                    raise ValueError("コネクターにフリック値があります")
                connections.append(
                    Connection(
                        role=role,
                        beat=beat,
                        lane=lane,
                        width=width,
                        curveType=curve,
                        connectorType=connector_type,
                    )
                )
            else:
                endpoint_type = _readEnum(
                    EndpointType, subtype_raw, "endpointType"
                )
                flick_type = _readEnum(
                    FlickType, flick_raw, "flickType"
                )
                connections.append(
                    Connection(
                        role=role,
                        beat=beat,
                        lane=lane,
                        width=width,
                        curveType=curve,
                        endpointType=endpoint_type,
                        flickType=flick_type,
                    )
                )
        long_notes.append(
            LongNote(id=long_id, layer=layer, connections=connections)
        )

    (sky_count,) = struct.unpack("<H", f.read(2))
    sky_notes: list[SkyNote] = []
    for _ in range(sky_count):
        kind_raw, anchor_id, floating_count = struct.unpack(
            "<BHH", f.read(5)
        )
        anchor_kind = _readEnum(SkyAnchorKind, kind_raw, "スカイアンカー種別")
        floatings: list[SkyNoteFloating] = []
        for _floating_index in range(floating_count):
            beat, lane, position_y = struct.unpack("<fff", f.read(12))
            lane_curve_raw, position_curve_raw = struct.unpack(
                "<BB", f.read(2)
            )
            floatings.append(
                SkyNoteFloating(
                    beat=beat,
                    lane=lane,
                    positionY=position_y,
                    laneCurveType=_skyCurveFromValue(lane_curve_raw),
                    positionYCurveType=_skyCurveFromValue(
                        position_curve_raw
                    ),
                )
            )
        sky_notes.append(
            SkyNote(
                anchorKind=anchor_kind,
                anchorId=anchor_id,
                floatings=floatings,
            )
        )

    (layer_count,) = struct.unpack("<H", f.read(2))
    layers: list[Layer] = []
    for _ in range(layer_count):
        layer_id, change_count = struct.unpack("<HH", f.read(4))
        changes = [_readChange(f) for _ in range(change_count)]
        layers.append(Layer(id=layer_id, changes=changes))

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
    ensureConnectionIds(chart)
    validateChart(chart)
    return chart


_OLD_NOTE_FLAG_NAMES = {
    0: "none",
    1: "trace",
    2: "damage",
    3: "longNote",
    4: "hidden",
}
_OLD_STEP_NAMES = {0: "normal", 1: "hidden", 2: "skip"}
_OLD_CURVE_NAMES = {
    0: "linear",
    1: "easeIn",
    2: "easeOut",
    3: "easeInOut",
    4: "easeOutIn",
}
_OLD_FLICK_NAMES = {
    0: "none",
    1: "up",
    2: "down",
    3: "left",
    4: "right",
}


def _readBinaryV1(f, filename: str) -> Chart:
    """旧v1バイナリを旧プロジェクトdict相当へ変換し、マイグレーションする。"""
    chart_id = _readStr(f)
    (difficulty_type,) = struct.unpack("<B", f.read(1))
    try:
        difficulty = Difficulty(difficulty_type)
    except ValueError as e:
        raise BeaVersionError(f"{filename}: 未知の難易度タイプです") from e
    major, minor = struct.unpack("<BB", f.read(2))
    (offset,) = struct.unpack("<f", f.read(4))

    (note_count,) = struct.unpack("<H", f.read(2))
    legacy_notes = []
    for _ in range(note_count):
        note_id, beat, lane, width = struct.unpack("<Hfff", f.read(14))
        curve_raw, flick_raw, flag_raw, layer = struct.unpack(
            "<BBBH", f.read(5)
        )
        (step_raw,) = struct.unpack("<B", f.read(1))
        legacy_notes.append(
            {
                "id": note_id,
                "beat": beat,
                "lane": lane,
                "width": width,
                "curveType": _OLD_CURVE_NAMES.get(curve_raw, "linear"),
                "flickType": _OLD_FLICK_NAMES.get(flick_raw, "none"),
                "flag": _OLD_NOTE_FLAG_NAMES.get(flag_raw, "none"),
                "layer": layer,
                "longNoteStep": _OLD_STEP_NAMES.get(step_raw, "normal"),
            }
        )

    (long_count,) = struct.unpack("<H", f.read(2))
    legacy_long_notes = []
    for _ in range(long_count):
        long_id, step_count = struct.unpack("<HH", f.read(4))
        steps = list(struct.unpack(f"<{step_count}H", f.read(2 * step_count)))
        legacy_long_notes.append({"id": long_id, "steps": steps})

    (sky_count,) = struct.unpack("<H", f.read(2))
    legacy_sky_notes = []
    for _ in range(sky_count):
        sky_id, floating_count = struct.unpack("<HH", f.read(4))
        floatings = []
        for _floating_index in range(floating_count):
            beat, lane, position_y = struct.unpack("<fff", f.read(12))
            lane_curve, position_curve = struct.unpack("<BB", f.read(2))
            floatings.append(
                {
                    "beat": beat,
                    "lane": lane,
                    "positionY": position_y,
                    "laneCurveType": (
                        None
                        if lane_curve == SKY_CURVE_AUTO_VALUE
                        else _OLD_CURVE_NAMES.get(lane_curve, "linear")
                    ),
                    "positionYCurveType": (
                        None
                        if position_curve == SKY_CURVE_AUTO_VALUE
                        else _OLD_CURVE_NAMES.get(position_curve, "linear")
                    ),
                }
            )
        legacy_sky_notes.append({"id": sky_id, "floatings": floatings})

    (layer_count,) = struct.unpack("<H", f.read(2))
    legacy_layers = []
    for _ in range(layer_count):
        layer_id, change_count = struct.unpack("<HH", f.read(4))
        changes = []
        for _change_index in range(change_count):
            change = _readChange(f)
            changes.append(
                {
                    "beat": change.beat,
                    "bpm": change.bpm,
                    "timeSignature": _fixedDict(change.timeSignature),
                    "speedRate": change.speedRate,
                }
            )
        legacy_layers.append({"id": layer_id, "changes": changes})

    legacy_dict = {
        "version": 2,
        "formatVersion": 1,
        "id": chart_id,
        "difficultyType": difficulty.name,
        "difficulty": {"major": major, "minor": minor},
        "offset": offset,
        "notes": legacy_notes,
        "longNotes": legacy_long_notes,
        "skyNotes": legacy_sky_notes,
        "layers": legacy_layers,
    }
    return _migrateLegacyChart(legacy_dict)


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


def loadBinary(path: Path) -> Chart:
    return readBinary(path)
