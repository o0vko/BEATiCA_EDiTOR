# `.bea` バイナリ形式仕様（v1）

BEATiCA EDiTOR が読み書きする本番用譜面ファイル（`.bea`）の仕様です。

- 対応バージョン: **1**
- シグネチャ: `BEATiCA`
- バイトオーダー: **リトルエンディアン**
- 実装: `objects/serialize.py`（`writeBinary` / `readBinary`）、`objects/note.py`

> `.bea` は本番用のバイナリ形式です。BGM パスやエディタ専用の情報は含みません。
> エディタの保存形式は `.beaproj`（JSON）および `.beaprojx`（ZIP バンドル）で、
> どちらも直接開いて上書き保存できます。
> ロングノーツとスカイノーツの詳細は [sky_notes.md](sky_notes.md) を参照してください。

---

## 1. 基本データ型

| 型 | サイズ | 説明 |
| --- | ---: | --- |
| `uint8` | 1 | 符号なし 8bit 整数 |
| `uint16` | 2 | 符号なし 16bit 整数（リトルエンディアン） |
| `float32` | 4 | IEEE 754 単精度浮動小数（リトルエンディアン） |
| `string` | 可変 | `uint8` のバイト長 + ASCII バイト列（NUL 終端なし） |

- 配列は `uint16` の要素数 + 要素の連続です。
- チェックサム、圧縮、ファイル全体の長さフィールドはありません。
- 文字列は譜面 ID のみです。ASCII `[A-Za-z0-9_-]+`（1〜64 文字）に制限します。

---

## 2. ファイルレイアウト

| 順序 | セクション | 内容 |
| --- | --- | --- |
| 1 | ヘッダー | シグネチャ、バージョン、譜面メタデータ |
| 2 | ノーツ | 通常ノーツ / ロングノーツのステップ / ダメージノーツなど |
| 3 | ロングノーツ | ステップ ID の並び |
| 4 | スカイノーツ | スカイノーツの制御点（knot） |
| 5 | レイヤー | レイヤーごとの BPM / 拍子 / ハイスピード変化 |

`globalChanges` セクションはありません。イベントは各レイヤーの `changes` に保存します。

### 2.1 ヘッダー

| オフセット | サイズ | 型 | フィールド | 説明 |
| --- | ---: | --- | --- | --- |
| 0 | 7 | bytes | `signature` | 常に `BEATiCA` |
| 7 | 2 | `uint16` | `version` | 形式バージョン（常に `1`） |
| 9 | 1 | `uint8` | `idLength` | 譜面 ID の ASCII バイト長（1〜64） |
| 10 | `idLength` | ASCII | `id` | 譜面 ID（`[A-Za-z0-9_-]+`） |
| 可変 | 1 | `uint8` | `difficultyType` | 難易度タイプ（後述） |
| 可変 | 1 | `uint8` | `difficultyMajor` | 難易度の major（0〜255） |
| 可変 | 1 | `uint8` | `difficultyMinor` | 難易度の minor（0〜255） |
| 可変 | 4 | `float32` | `offset` | 音源オフセット（ミリ秒） |

- `id` は `.beaproj` でも同じ制限です。
- 空文字、`.`、その他の文字は使用できません。
- この範囲ではバイト長 = 文字数になります。

### 2.2 ノーツセクション

`uint16` のノーツ数に続いて、各ノーツ（1 ノーツ 20 バイト）が並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 2 | `uint16` | `id` | ノーツ ID（0〜65535） |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | 左端レーン |
| 4 | `float32` | `width` | 幅（レーン数） |
| 1 | `uint8` | `curveType` | ロングノーツの曲線タイプ（0〜4） |
| 1 | `uint8` | `flickType` | フリック方向（0〜4） |
| 1 | `uint8` | `flag` | ノーツ種別フラグ（0〜4） |
| 2 | `uint16` | `layer` | 所属レイヤー ID |
| 1 | `uint8` | `longNoteStep` | ロング中間点の種類（0〜2） |

ノーツに `skyNote` フィールドはありません。スカイノーツとの紐付けは
`SkyNote.id == ノーツ ID` で表現します。

### 2.3 ロングノーツセクション

`uint16` のロングノーツ数に続いて、各ロングノーツが並びます。

| サイズ | 型 | フィールド | 説明 |
| --- | --- | --- | --- |
| 2 | `uint16` | `id` | ロングノーツ ID |
| 2 | `uint16` | `stepCount` | ステップ数 |
| `2 * stepCount` | `uint16[]` | `steps` | ステップのノーツ ID（始点〜終点） |

ロングノーツに `skyNote` フィールドはありません。スカイノーツとの紐付けは
`SkyNote.id == steps[0]`（始点ノーツ ID）で表現します。

### 2.4 スカイノーツセクション

`uint16` のスカイノーツ数に続いて、各スカイノーツが並びます。

| サイズ | 型 | フィールド | 説明 |
| --- | --- | --- | --- |
| 2 | `uint16` | `id` | アンカーノーツの ID |
| 2 | `uint16` | `floatingCount` | 制御点（knot）数 |
| 可変 | - | `floatings[]` | 各制御点（1 点 14 バイト） |

各制御点（`SkyNoteFloating`）:

| サイズ | 型 | フィールド | 説明 |
| --- | --- | --- | --- |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | レーン（絶対座標） |
| 4 | `float32` | `positionY` | 高さ（エディタ上は 5.0 で 1） |
| 1 | `uint8` | `laneCurveType` | lane 補間の曲線タイプ（0〜5） |
| 1 | `uint8` | `positionYCurveType` | positionY 補間の曲線タイプ（0〜5） |

- `5 = auto` は「自動」を表します。`.bea` でも自動情報を保持します。
- `.beaproj`（JSON）では「自動」は `null` として保存されます。
- `SkyNote.id` は通常ノーツではそのノーツ ID、ロングノーツでは始点ノーツ ID と一致します。
- knot を置ける範囲・表示規則・分割/連結時の扱いは [sky_notes.md](sky_notes.md) を参照してください。

### 2.5 レイヤーセクション

`uint16` のレイヤー数に続いて、各レイヤーが並びます。

| サイズ | 型 | フィールド | 説明 |
| --- | --- | --- | --- |
| 2 | `uint16` | `id` | レイヤー ID |
| 2 | `uint16` | `changeCount` | BPM / 拍子 / ハイスピード変化の数 |
| 可変 | - | `changes[]` | 各変化（1 件 14 バイト） |

各変化（`Change`）:

| サイズ | 型 | フィールド | 説明 |
| --- | --- | --- | --- |
| 4 | `float32` | `beat` | 変化開始の拍 |
| 4 | `float32` | `bpm` | BPM |
| 1 | `uint8` | `timeSignatureMajor` | 拍子の分子（1〜255） |
| 1 | `uint8` | `timeSignatureMinor` | 拍子の分母（1〜255） |
| 4 | `float32` | `speedRate` | ハイスピード倍率 |

- レイヤー名、表示/非表示、ロック状態は `.bea` には保存されません。
- 読み込み時にレイヤーが 0 個の場合は `Default` レイヤーが補われます。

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

### 3.2 `curveType`（ノーツ本体）

| 値 | 名前 |
| ---: | --- |
| 0 | `linear` |
| 1 | `easeIn` |
| 2 | `easeOut` |
| 3 | `easeInOut` |
| 4 | `easeOutIn` |

### 3.3 knot の `laneCurveType` / `positionYCurveType`

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `linear` | 直線 |
| 1 | `easeIn` | イーズイン |
| 2 | `easeOut` | イーズアウト |
| 3 | `easeInOut` | イーズインアウト |
| 4 | `easeOutIn` | イーズアウトイン |
| 5 | `auto` | 自動（ノーツ / ロング区間の `curveType` に追従） |

- `5` はノーツ本体の `curveType` では使いません。ノーツ側で `5` を読んだ場合は
  `linear` にフォールバックします。

### 3.4 `flickType`

| 値 | 名前 |
| ---: | --- |
| 0 | `none` |
| 1 | `up` |
| 2 | `down` |
| 3 | `left` |
| 4 | `right` |

### 3.5 `flag`（NoteFlag）

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `none` | 通常ノーツ |
| 1 | `trace` | トレース |
| 2 | `damage` | ダメージノーツ |
| 3 | `longNote` | ロングノーツの始点/終点、または中間点 |
| 4 | `hidden` | ロング始点/終点タイプ「なし」（判定なし） |

### 3.6 `longNoteStep`（LongNoteStepType）

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `normal` | 通常の中間点 |
| 1 | `hidden` | 不可視（この中間点から次への本体を描画しない） |
| 2 | `skip` | 無視（前後の中間点を直接つなぐ） |

---

## 4. バージョンと互換性

- 書き出しは常にバージョン **1** です。
- 読み込みはバージョン **1** のみ対応します。
- 旧 v1（文字列長を持たない初期形式）、および旧 v2〜v5 は読み込めません。
  必要に応じて現行形式で再エクスポートしてください。

---

## 5. 正規化・制約

### 5.1 ロングノーツ

書き出し時・読み込み時に `normalizeLongNotes()` が適用されます。

- `steps` はノーツ ID の重複を除去し、拍順に並べ替えます。
- 始点（`steps[0]`）と終点（`steps[-1]`）の `flag` は `longNote` / `trace` / `hidden` に正規化されます。
- 中間点の `flag` は `longNote` に統一されます。
- スカイノーツはロングノーツの始点 ID に集約されます。終点・中間点に付いていた余分なスカイノーツは取り除かれます。

### 5.2 スカイノーツ

- knot は `normalizeSkyNotes()` で拍順に並べ替えられます。
- 同じ拍の knot は削除されません（レギュレーションで警告）。
- knot が 0 個のスカイノーツは削除されません（レギュレーションで警告）。

### 5.3 レイヤー

読み込み時に `ensureLayers()` が適用されます。

- レイヤーが 0 個なら `Default`（ID 0）を追加。
- 名前が空のレイヤーには `Default` または `レイヤー<id>` を設定（エディタ内部のみ）。
- `changes` が空のレイヤーには、先頭に 120 BPM / 4/4 / x1.0 の変化を補完。

### 5.4 ノーツ ID（書き出し時）

`.bea` の書き出し時、ノーツは拍順に並べ直され、`Note.id` は 0 始まりの
連番（0〜ノーツ数-1）に振り直されます。削除などで生じた欠番は出力されません。

- `LongNote.steps` のノーツ ID も新しい ID へ付け替えられます。
- `SkyNote.id`（アンカーノーツの ID）も新しい ID へ付け替えられます。
- この振り直しは書き出しデータのみに適用され、編集中のプロジェクトの
  ノーツ ID は変更されません。

---

## 6. エディタのプロジェクトファイル

`.beaproj`（JSON）は `.bea` とは別のバージョンを持ちます。

| フィールド | 値 | 説明 |
| --- | ---: | --- |
| `version` | 2 | プロジェクト形式のバージョン |
| `formatVersion` | 1 | この譜面データが対応する `.bea` 形式のバージョン |

- 新規プロジェクトは `version: 2` で保存されます。
- 旧プロジェクト（`version: 1`）を読み込んだ場合も、保存時は `version: 2` になります。
- `id` は `.bea` と同じ `[A-Za-z0-9_-]+`（1〜64 文字）に制限します。
- `.beaproj` にも `Note.skyNote` / `LongNote.skyNote` / `Layer.skyNote` は保存しません。
  旧プロジェクトにこれらのフィールドがある場合は無視されます。

---

## 7. サイズ上限

| 項目 | 上限 |
| --- | ---: |
| 譜面 ID 長 | 64 文字 |
| ノーツ数 / ロングノーツ数 / スカイノーツ数 / レイヤー数 | 65535 |
| ノーツ ID / ロングノーツ ID / スカイノーツ ID / レイヤー ID | 65535 |
| ロングノーツのステップ数 | 65535 |
| スカイノーツの knot 数 | 65535 |
| レイヤーの変化数 | 65535 |
| ノーツのレイヤー ID | 65535 |
| 難易度 major / minor | 255 |
| 拍子の分子 / 分母 | 255 |

書き出し時に範囲外の値がある場合は `ValueError` になります。

---

## 8. 参考実装

- 書き出し: `objects/serialize.py` の `writeBinary()`
- 読み込み: `objects/serialize.py` の `readBinary()`
- 各構造体のバイト列: `objects/note.py` の `toBytes()`
- バージョン定数: `objects/serialize.py` の `BEA_SIGNATURE` / `BEA_VERSION`、
  `objects/chart.py` の `PROJECT_VERSION`

### 書き出しの擬似コード

```python
write(b"BEATiCA")
write_u16(1)

write_string_ascii(chart.id)  # uint8 length + ASCII
write_u8(chart.difficultyType.value)
write_u8(chart.difficulty.major)
write_u8(chart.difficulty.minor)
write_f32(chart.offset)

write_u16(len(chart.notes))
for note in chart.notes:
    write_note(note)  # 20 bytes

write_u16(len(chart.longNotes))
for long_note in chart.longNotes:
    write_long_note(long_note)  # id + stepCount + steps

write_u16(len(chart.skyNotes))
for sky_note in chart.skyNotes:
    write_sky_note(sky_note)  # id + floatingCount + knots

write_u16(len(chart.layers))
for layer in chart.layers:
    write_layer(layer)  # id + changeCount + changes
```

### C# などで読むときの注意

- シグネチャは 7 バイトの ASCII です。`ReadChars(7).ToString()` ではなく、
  `Encoding.ASCII.GetString(reader.ReadBytes(7))` で比較してください。
- `version` は `ReadUInt16()`、`idLength` は `ReadByte()` です。
- ID は `ReadBytes(idLength)` + `Encoding.ASCII` で読みます。
  `^[A-Za-z0-9_-]{1,64}$` で検証してください。
- `difficultyType` と `difficultyMajor` / `difficultyMinor` は `ReadByte()` です。
- ノーツの `layer` は `ReadUInt16()` です。
- 列挙値（`curveType` / `flickType` / `flag` / `longNoteStep` / knot 曲線）は
  `ReadByte()` です。
- knot の曲線値 `5` は `null`（自動）へ変換してください。
  - `0..4` → `CurveType`
  - `5` → `null`
- 各セクションの件数、ID、ステップ数、knot 数、変化数は `ReadUInt16()` です。
- 配列は「要素数 + 要素」です。`Append` ではなく、読み込んだ数だけ
  インデックスへ代入するか `List<T>` を使ってください。
- `.NET` の `BinaryReader` はリトルエンディアンなので、そのまま読めます。
