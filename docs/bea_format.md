# `.bea` バイナリ形式仕様

BEATiCA EDiTOR が読み書きする本番用譜面ファイル（`.bea`）の仕様です。

- 対応バージョン: **5**
- シグネチャ: `BEATiCA`
- バイトオーダー: **リトルエンディアン**
- 実装: `objects/serialize.py`（`writeBinary` / `readBinary`）、`objects/note.py`

> `.bea` は本番用のバイナリ形式です。BGM パスやエディタ専用の情報は含みません。
> エディタの保存形式は `.beaproj`（JSON）および `.beaprojx`（ZIP バンドル）です。

---

## 1. 基本データ型

| 型 | 説明 |
| --- | --- |
| `uint32` | 符号なし 32bit 整数（リトルエンディアン） |
| `int32` | 符号付き 32bit 整数（リトルエンディアン） |
| `float32` | IEEE 754 単精度浮動小数（リトルエンディアン） |
| `string` | `uint32` のバイト長 + UTF-8 バイト列（NUL 終端なし） |

- 文字列はバージョン 2 以降で長さ前置です（バージョン 1 は文字列長を持たないため読み込めません）。
- 配列は基本的に `uint32` の要素数 + 要素の連続です。
- チェックサム、圧縮、ファイル全体の長さフィールドはありません。

---

## 2. ファイルレイアウト

ファイルは次の順序で並びます。すべて可変長です。

| 順序 | セクション | 内容 |
| --- | --- | --- |
| 1 | ヘッダー | シグネチャ、バージョン、譜面メタデータ |
| 2 | ノーツ | 通常ノーツ / ロングノーツのステップ / ダメージノーツなど |
| 3 | ロングノーツ | ステップ ID の並び |
| 4 | スカイノーツ | スカイノーツの制御点（knot） |
| 5 | レイヤー | レイヤーごとの BPM / 拍子 / ハイスピード変化 |
| 6 | `globalChanges` | **バージョン 2 のみ**。レイヤー化前のイベント列 |

### 2.1 ヘッダー

| オフセット | サイズ | 型 | フィールド | 説明 |
| --- | ---: | --- | --- | --- |
| 0 | 7 | bytes | `signature` | 常に `BEATiCA` |
| 7 | 4 | `uint32` | `version` | 形式バージョン（現在は `5`） |
| 11 | 4 | `uint32` | `idLength` | 譜面 ID の UTF-8 バイト長 |
| 15 | `idLength` | UTF-8 | `id` | 譜面 ID |
| 可変 | 4 | `uint32` | `difficultyType` | 難易度タイプ（後述） |
| 可変 | 4 | `uint32` | `difficultyMajor` | 難易度の major |
| 可変 | 4 | `uint32` | `difficultyMinor` | 難易度の minor |
| 可変 | 4 | `float32` | `offset` | 音源オフセット（ミリ秒） |

### 2.2 ノーツセクション

`uint32` のノーツ数に続いて、各ノーツが並びます。

#### バージョン 4 以降（1 ノーツ 40 バイト）

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `uint32` | `id` | ノーツ ID |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | 左端レーン |
| 4 | `float32` | `width` | 幅（レーン数） |
| 4 | `uint32` | `curveType` | ロングノーツの曲線タイプ |
| 4 | `uint32` | `flickType` | フリック方向 |
| 4 | `uint32` | `flag` | ノーツ種別フラグ |
| 4 | `int32` | `layer` | 所属レイヤー ID（書き込みは 0 以上） |
| 4 | `uint32` | `skyNote` | 紐づくスカイノーツ ID（0 = なし） |
| 4 | `uint32` | `longNoteStep` | ロング中間点の種類（後述） |

#### バージョン 2〜3（1 ノーツ 36 バイト）

`longNoteStep` がありません。読み込み時は `normal` として扱われます。

### 2.3 ロングノーツセクション

`uint32` のロングノーツ数に続いて、各ロングノーツが並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `uint32` | `id` | ロングノーツ ID |
| 4 | `uint32` | `skyNote` | 紐づくスカイノーツ ID（0 = なし） |
| 4 | `uint32` | `stepCount` | ステップ数 |
| `4 * stepCount` | `uint32[]` | `steps` | ステップのノーツ ID（始点〜終点） |

### 2.4 スカイノーツセクション

`uint32` のスカイノーツ数に続いて、各スカイノーツが並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `uint32` | `id` | スカイノーツ ID（アンカーノーツの ID） |
| 4 | `uint32` | `floatingCount` | 制御点（knot）数 |
| 可変 | - | `floatings[]` | 各制御点（1 点 20 バイト） |

各制御点（`SkyNoteFloating`）:

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | レーン |
| 4 | `float32` | `positionY` | 高さ（エディタ上は 5.0 で 1） |
| 4 | `uint32` | `laneCurveType` | lane 補間の曲線タイプ |
| 4 | `uint32` | `positionYCurveType` | positionY 補間の曲線タイプ |

- エディタ上の「自動」曲線（`None`）は、書き出し時に `linear` として保存されます。
- `SkyNote.id` は通常ノーツではそのノーツ ID、ロングノーツでは始点ノーツ ID と一致します。

### 2.5 レイヤーセクション

`uint32` のレイヤー数に続いて、各レイヤーが並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `uint32` | `id` | レイヤー ID |
| 4 | `uint32` | `skyNote` | 予約領域（通常は 0） |
| 4 | `uint32` | `changeCount` | BPM / 拍子 / ハイスピード変化の数 |
| 可変 | - | `changes[]` | 各変化（1 件 20 バイト） |

各変化（`Change`）:

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `float32` | `beat` | 変化開始の拍 |
| 4 | `float32` | `bpm` | BPM |
| 4 | `uint32` | `timeSignatureMajor` | 拍子の分子 |
| 4 | `uint32` | `timeSignatureMinor` | 拍子の分母 |
| 4 | `float32` | `speedRate` | ハイスピード倍率 |

- レイヤー名、表示/非表示、ロック状態は `.bea` には保存されません。
- 読み込み時にレイヤーが 0 個の場合は `Default` レイヤーが補われます。

### 2.6 `globalChanges`（バージョン 2 のみ）

バージョン 2 以前のファイルは、レイヤーセクションの後に `globalChanges` セクションを持ちます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `uint32` | `changeCount` | 変化の数 |
| 可変 | - | `changes[]` | 各変化（1 件 20 バイト、形式は上記と同じ） |

読み込み時は、先頭レイヤーの `changes` が空なら `globalChanges` がそこへ移されます。
バージョン 3 以降ではこのセクション自体が存在しません。

---

## 3. 列挙値

### 3.1 `difficultyType`

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `NORMAL` | 2 本指・易 |
| 1 | `HARD` | 2 本指・難 |
| 2 | `MASTER` | 多指 |
| 3 | `STELLAR` | 多指・高難易度 |
| 4 | `LUNAR` | 譜面レギュレーション完全無視 |

- 読み込み時に未知の値だった場合はエラーになります。
- 現行仕様では `3 = STELLAR` / `4 = LUNAR` です。旧エディタで `4 = STELLAR` として書き出したファイルは、現行仕様では `LUNAR` として読み込まれます。

### 3.2 `curveType`

| 値 | 名前 |
| ---: | --- |
| 0 | `linear` |
| 1 | `easeIn` |
| 2 | `easeOut` |
| 3 | `easeInOut` |
| 4 | `easeOutIn` |

### 3.3 `flickType`

| 値 | 名前 |
| ---: | --- |
| 0 | `none` |
| 1 | `up` |
| 2 | `down` |
| 3 | `left` |
| 4 | `right` |

### 3.4 `flag`（NoteFlag）

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `none` | 通常ノーツ |
| 1 | `trace` | トレース |
| 2 | `damage` | ダメージノーツ |
| 3 | `longNote` | ロングノーツの始点/終点、または中間点 |
| 4 | `hidden` | ロング始点/終点タイプ「なし」（判定なし） |

- `longNote` はロングノーツのステップに付きます。
- ロングノーツの始点/終点は `longNote` / `trace` / `hidden` のいずれかです。
- 中間点は正規化により `longNote` に統一されます。

### 3.5 `longNoteStep`（LongNoteStepType）

ロングノーツ中間点の種類です。始点/終点では通常 `normal` が書かれます。

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `normal` | 通常の中間点 |
| 1 | `hidden` | 不可視（この中間点から次への本体を描画しない） |
| 2 | `skip` | 無視（前後の中間点を直接つなぐ） |

---

## 4. バージョン履歴と互換性

| バージョン | 変更内容 |
| ---: | --- |
| 1 | 初期形式。文字列長を持たないため、現行実装では読み込み不可。 |
| 2 | 文字列の長さ前置、スカイノーツ制御点の lane/positionY 曲線タイプ追加。イベントは `globalChanges`。 |
| 3 | `globalChanges` を廃止し、各レイヤーの `changes` へ移行。 |
| 4 | ノーツに `longNoteStep`（4 バイト）を追加。 |
| 5 | ロング始点/終点タイプ「なし」(`NoteFlag.hidden`) を追加。レイアウト変更なし。 |

- 書き出しは常にバージョン **5** です。古いバージョンを読み込んで保存し直しても v5 になります。
- 読み込みはバージョン **2〜5** をサポートします。
- バージョン 1 と、未来のバージョン（6 以上）はエラーになります。
- 未知の列挙値は一部フォールバックされます。
  - `curveType` → `linear`
  - `flickType` → `none`
  - `flag` → `none`
  - `longNoteStep` → `normal`

---

## 5. 正規化・制約

### 5.1 ロングノーツ

書き出し時・読み込み時に `normalizeLongNotes()` が適用されます。

- `steps` はノーツ ID の重複を除去し、拍順に並べ替えます。
- 始点（`steps[0]`）と終点（`steps[-1]`）の `flag` は `longNote` / `trace` / `hidden` に正規化されます。
- 中間点の `flag` は `longNote` に統一されます。
- スカイノーツはロングノーツの始点 ID に集約されます。終点・中間点に付いていた余分なスカイノーツは取り除かれます。

### 5.2 レイヤー

読み込み時に `ensureLayers()` が適用されます。

- レイヤーが 0 個なら `Default`（ID 0）を追加。
- 名前が空のレイヤーには `Default` または `レイヤー<id>` を設定（エディタ内部のみ）。
- `changes` が空のレイヤーには、先頭に 120 BPM / 4/4 / x1.0 の変化を補完。

### 5.3 保存されない情報

以下は `.bea` には含まれません。`.beaproj`（JSON）側にのみ保存されます。

- BGM のパス
- レイヤー名 / 表示・非表示 / ロック状態
- 拡張レーン数（`laneExtension`）
- エディタの `Chart.version`（JSON のメタデータ。`.bea` の `version` は形式バージョン）
- UI の表示設定、選択状態、Undo/Redo 履歴

---

## 6. 参考実装

- 書き出し: `objects/serialize.py` の `writeBinary()`
- 読み込み: `objects/serialize.py` の `readBinary()`
- 各構造体のバイト列: `objects/note.py` の `toBytes()`
- バージョン定数: `objects/serialize.py` の `BEA_SIGNATURE` / `BEA_VERSION`

### 書き出しの擬似コード

```python
write(b"BEATiCA")
write_u32(5)

write_string(chart.id)
write_u32(chart.difficultyType.value)
write_u32(chart.difficulty.major)
write_u32(chart.difficulty.minor)
write_f32(chart.offset)

write_u32(len(chart.notes))
for note in chart.notes:
    write_note(note)

write_u32(len(chart.longNotes))
for long_note in chart.longNotes:
    write_long_note(long_note)

write_u32(len(chart.skyNotes))
for sky_note in chart.skyNotes:
    write_sky_note(sky_note)

write_u32(len(chart.layers))
for layer in chart.layers:
    write_layer(layer)
```

---

## 7. 補足

- ファイル末尾の `globalChanges` はバージョン 2 のみです。バージョン 3 以降のファイルにこのセクションを付けてはいけません。
- 読み込み側は明示的なファイル長チェックを行わないため、破損・切り詰めファイルでは `struct` の例外が発生します。
- `LongNote.skyNote` と `Note.skyNote` の `0` は「スカイノーツなし」を表します。ただしノーツ ID に `0` が存在し得るため、ID 0 の扱いには注意が必要です。
- 難易度 `difficultyType` のみ、未知の値で即エラーになります。その他の列挙値は既定値へフォールバックします。
