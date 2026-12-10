import enum
from dataclasses import dataclass, field
from pathlib import Path

from objects.note import Change, Layer, LongNote, Note, NoteFlag, SkyNote
from objects.types import FixedInteger


class Difficulty(enum.Enum):
    NORMAL = 0  # 2本指易
    HARD = 1  # 2本指難
    MASTER = 2  # 多指
    STELLAR = 3  # 多指・高難易度
    LUNAR = 4  # 譜面レギュレーション完全無視


@dataclass(kw_only=True)
class Chart:
    version: int = 1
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

    旧形式（イベントが chart.globalChanges に存在した）からの移行は、
    読み込み側（serialize）で先頭レイヤーへ取り込んだ後にここへ来る。
    """
    if not chart.layers:
        chart.layers.append(Layer(id=0, name="Default", skyNote=0, changes=[]))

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


def normalizeLongNotes(chart: Chart) -> None:
    """ロングノーツの steps を beat 昇順に直し、スカイノーツの紐付けを正規化する。

    スカイノーツは「ロングノーツの始点ノーツのid」だけで識別する。終点や
    中継点に付いているスカイノーツ（旧データや編集操作の名残）は始点へ
    統合し、余分な SkyNote は取り除く。これにより、
    「終点ノーツが通常ノーツとして描画される」「始点〜終点までスカイが
    出ない」といった不整合をデータ側で防ぐ。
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
        # （始点のid / LongNote.skyNote / 終点・中継点に付いたもの）。
        # LongNote.skyNote の 0 は「無し」を表す番兵なので候補にしない
        # （ノーツ/スカイノーツのidに 0 が実在し得るため）。
        # 他ロングノーツのアンカーidのスカイノーツも横取りしない。
        candidates: list[SkyNote] = []
        seen: set[int] = set()
        skyIds = [anchorId, *steps[1:]]
        if longNote.skyNote:
            skyIds.append(longNote.skyNote)
        for skyId in skyIds:
            skyNote = skyById.get(skyId)
            if skyNote is None or skyNote.id in seen:
                continue
            if skyNote.id != anchorId and skyNote.id in anchors:
                continue
            candidates.append(skyNote)
            seen.add(skyNote.id)

        if not candidates:
            longNote.skyNote = 0
            for stepId in steps:
                notesById[stepId].skyNote = 0
            continue

        # アンカーのスカイノーツを優先し、始点以外に付いていたスカイノーツは
        # 取り除く（終点・中継点に別のスカイノーツが残っていると、通常
        # ノーツとして描画されたり、knotが二重に見えたりするため）。
        keep = candidates[0]
        keep.id = anchorId
        dropIds = {sky.id for sky in candidates if sky is not keep}
        chart.skyNotes[:] = [
            sky for sky in chart.skyNotes if sky.id not in dropIds
        ]

        longNote.skyNote = anchorId
        # スカイノーツの識別子はアンカーノーツのidに揃える（通常ノーツと同じ規則）
        notesById[anchorId].skyNote = anchorId
        for stepId in steps[1:]:
            notesById[stepId].skyNote = 0

