import enum
import re
from dataclasses import dataclass, field
from pathlib import Path

from objects.note import Change, Layer, LongNote, Note, NoteFlag, SkyNote
from objects.types import FixedInteger

# エディタのプロジェクト形式バージョン（.beaproj の "version"）。
# 本番バイナリ（.bea）の形式バージョンとは別。
PROJECT_VERSION = 2

# 譜面IDに使える文字。空文字は不可。
# `.` はファイル名・パスで扱いが面倒なので禁止する。
CHART_ID_PATTERN = r"[A-Za-z0-9_-]+"
CHART_ID_MAX_LENGTH = 64
_CHART_ID_RE = re.compile(CHART_ID_PATTERN)


def isValidChartId(value: str) -> bool:
    """譜面IDが [A-Za-z0-9_-]{1,64} を満たすか。"""
    return (
        1 <= len(value) <= CHART_ID_MAX_LENGTH
        and _CHART_ID_RE.fullmatch(value) is not None
    )


class Difficulty(enum.Enum):
    NORMAL = 0  # 2本指易
    HARD = 1  # 2本指難
    MASTER = 2  # 多指
    STELLAR = 3  # 多指・高難易度
    LUNAR = 4  # 譜面レギュレーション完全無視


@dataclass(kw_only=True)
class Chart:
    # プロジェクト形式（.beaproj）のバージョン。
    version: int = PROJECT_VERSION
    # 本番バイナリ（.bea）の形式バージョン。プロジェクト内に保存する。
    formatVersion: int = 1
    id: str
    difficultyType: Difficulty
    difficulty: FixedInteger
    offset: float
    notes: list[Note] = field(default_factory=list)
    longNotes: list[LongNote] = field(default_factory=list)
    skyNotes: list[SkyNote] = field(default_factory=list)
    layers: list[Layer] = field(default_factory=list)
    # 拡張レーン: 両端に追加するレーン数（0で既定の16レーン）。
    # エディタ専用で .beaproj にのみ保存し、.bea には出力しない。
    laneExtension: int = 0

    def export(self, path: Path):
        # 読み込み側が version で分岐できるよう、書き込みも serialize に集約する
        from objects.serialize import writeBinary

        writeBinary(self, path)


def ensureLayers(chart: Chart) -> None:
    """レイヤーが無い/空の譜面を、レイヤー基準のデータに正規化する。

    - レイヤーが 1 つも無い場合は先頭に Default レイヤーを作る。
    - 名前が空のレイヤーにはデフォルト名を割り当てる。
    - 空の changes のレイヤーには先頭にデフォルト変化を補う
      （空だと時間計算・描画が破綻するため）。
    """
    if not chart.layers:
        chart.layers.append(Layer(id=0, name="Default", changes=[]))

    for layer in chart.layers:
        if not layer.name:
            layer.name = "Default" if layer.id == 0 else f"レイヤー{layer.id}"
        # 空のレイヤーは描画/時間計算が破綻するため、先頭にデフォルト変化を補う
        if not layer.changes:
            layer.changes.append(
                Change(
                    beat=0.0,
                    bpm=120.0,
                    timeSignature=FixedInteger(major=4, minor=4),
                    speedRate=1.0,
                )
            )


def normalizeSkyNotes(chart: Chart) -> None:
    """スカイノーツのknotを拍順に並べる（重複は残す）。"""
    for skyNote in chart.skyNotes:
        skyNote.floatings.sort(key=lambda floating: floating.beat)


def normalizeLongNotes(chart: Chart) -> None:
    """ロングノーツの steps を beat 昇順に直し、スカイノーツの紐付けを正規化する。

    スカイノーツは「アンカーノーツのid」だけで識別する。ロングノーツの
    アンカーは始点(steps[0])。終点や中継点に付いているスカイノーツ
    （旧データや編集操作の名残）は始点へ統合し、余分な SkyNote は取り除く。
    これにより、「終点ノーツが通常ノーツとして描画される」「始点〜終点まで
    スカイが出ない」といった不整合をデータ側で防ぐ。

    本バージョンでは Note.skyNote / LongNote.skyNote を持たないため、
    紐付けは SkyNote.id とノーツIDの一致だけで表現する。
    """
    notesById = {note.id: note for note in chart.notes}
    # 他のロングノーツのアンカーが使っているスカイノーツid（横取り防止）
    anchors = {
        ln.steps[0]
        for ln in chart.longNotes
        if ln.steps and ln.steps[0] in notesById
    }

    for longNote in chart.longNotes:
        # 重複を除き、beat 昇順に並べ直す（同時刻は元の順序を維持）
        steps = list(dict.fromkeys(step for step in longNote.steps if step in notesById))
        steps.sort(key=lambda stepId: notesById[stepId].beat)
        longNote.steps[:] = steps
        if not steps:
            continue

        # 始点/終点は normal/trace/hidden の3種類。
        # 中間点はコネクターなので longNote に統一する。
        lastIndex = len(steps) - 1
        for index, stepId in enumerate(steps):
            note = notesById[stepId]
            if index == 0 or index == lastIndex:
                if note.flag not in (
                    NoteFlag.longNote,
                    NoteFlag.trace,
                    NoteFlag.hidden,
                ):
                    note.flag = NoteFlag.longNote
            else:
                note.flag = NoteFlag.longNote

        anchorId = steps[0]
        skyById = {sky.id: sky for sky in chart.skyNotes}

        # このロングノーツに紐づくスカイノーツを集める
        # （始点/終点/中継点のidと一致するもの）。
        # 他ロングノーツのアンカーidのスカイノーツは横取りしない。
        candidates: list[SkyNote] = []
        seen: set[int] = set()
        for stepId in steps:
            skyNote = skyById.get(stepId)
            if skyNote is None or skyNote.id in seen:
                continue
            if skyNote.id != anchorId and skyNote.id in anchors:
                continue
            candidates.append(skyNote)
            seen.add(skyNote.id)

        if not candidates:
            continue

        # アンカーのスカイノーツを優先し、始点以外に付いていたスカイノーツは
        # 取り除く（終点・中継点に別のスカイノーツが残っていると、通常
        # ノーツとして描画されたり、knotが二重に見えたりするため）。
        keep = next(
            (skyNote for skyNote in candidates if skyNote.id == anchorId),
            candidates[0],
        )
        dropIds = {skyNote.id for skyNote in candidates if skyNote is not keep}
        keep.id = anchorId
        chart.skyNotes[:] = [
            skyNote for skyNote in chart.skyNotes if skyNote.id not in dropIds
        ]

    normalizeSkyNotes(chart)
