# `.bea` バイナリ形式仕様（v2） / プロジェクト形式（v3）

BEATiCA EDiTOR が読み書きする本番用譜面ファイル（`.bea`）と、
エディタのプロジェクトファイル（`.beaproj` / `.beaprojx`）の仕様です。

- 対応 `.bea` バージョン: **2**（v1 は読み込み時に v2 へ移行）
- `.beaproj` バージョン: **3**（v1 / v2 は読み込み時に v3 へ移行）
- シグネチャ: `BEATiCA`
- バイトオーダー: **リトルエンディアン**
- 実装: `objects/note.py`、`objects/chart.py`、`objects/serialize.py`

> v2 の最大の変更点は、**ロングノーツが接続点（Connection）を所有する**ことです。
> ロングノーツのステップを通常ノーツ一覧に入れて ID 参照する v1 の構造は廃止しました。
> 通常ノーツ（`notes`）とロングノーツ（`longNotes`）は別のエンティティです。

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

## 2. ファイルレイアウト（.bea v2）

| 順序 | セクション | 内容 |
| --- | --- | --- |
| 1 | ヘッダー | シグネチャ、バージョン、譜面メタデータ |
| 2 | 通常ノーツ | 通常ノーツのみ（ロング接続点は含まない） |
| 3 | ロングノーツ | 接続点（始点・中間点・終点）を所有 |
| 4 | スカイノーツ | アンカー参照と制御点（knot） |
| 5 | レイヤー | レイヤーごとの BPM / 拍子 / ハイスピード変化 |

`globalChanges` セクションはありません。イベントは各レイヤーの `changes` に保存します。

### 2.1 ヘッダー

v1 と同じ構造で、`version` は `2` です。

| オフセット | サイズ | 型 | フィールド | 説明 |
| --- | ---: | --- | --- | --- |
| 0 | 7 | bytes | `signature` | 常に `BEATiCA` |
| 7 | 2 | `uint16` | `version` | 形式バージョン（`2`） |
| 9 | 1 | `uint8` | `idLength` | 譜面 ID の ASCII バイト長（1〜64） |
| 10 | `idLength` | ASCII | `id` | 譜面 ID |
| 可変 | 1 | `uint8` | `difficultyType` | 難易度タイプ |
| 可変 | 1 | `uint8` | `difficultyMajor` | 難易度 major（0〜255） |
| 可変 | 1 | `uint8` | `difficultyMinor` | 難易度 minor（0〜255） |
| 可変 | 4 | `float32` | `offset` | 音源オフセット（ミリ秒） |

### 2.2 通常ノーツセクション

`uint16` の件数に続いて、各通常ノーツ（**19 バイト**）が並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 2 | `uint16` | `id` | 通常ノーツ ID |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | 左端レーン |
| 4 | `float32` | `width` | 幅（レーン数） |
| 1 | `uint8` | `curveType` | 曲線タイプ（0〜4） |
| 1 | `uint8` | `flickType` | フリック方向（0〜4） |
| 1 | `uint8` | `flag` | ノーツ種別（0=none, 1=trace, 2=damage） |
| 2 | `uint16` | `layer` | 所属レイヤー ID |

v1 の `longNoteStep` フィールドは通常ノーツから削除されました。

### 2.3 ロングノーツセクション

`uint16` のロングノーツ数に続いて、各ロングノーツが並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 2 | `uint16` | `id` | ロングノーツ ID |
| 2 | `uint16` | `layer` | 所属レイヤー ID（全接続点で共通） |
| 2 | `uint16` | `connectionCount` | 接続点数（2以上） |
| `16 * connectionCount` | Connection[] | `connections` | 始点〜中間点〜終点の接続点列 |

各接続点（`Connection`）は **16 バイト**です。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | 左端レーン |
| 4 | `float32` | `width` | 幅（レーン数） |
| 1 | `uint8` | `curveType` | この接続点から次への区間の曲線タイプ（0〜4） |
| 1 | `uint8` | `role` | 0=start, 1=connector, 2=end |
| 1 | `uint8` | `subtype` | endpoint なら `endpointType`、connector なら `connectorType` |
| 1 | `uint8` | `flickType` | フリック方向（endpoint のみ 0〜4、connector は 0 固定） |

- `connections[0]` は必ず `start`、末尾は必ず `end`、間は `connector` のみです。
- 終点（`end`）の `curveType` は描画に使われません。
- `endpointType`（start / end のみ意味を持つ）:
  - 0=`normal`：通常判定・端点表示
  - 1=`trace`：トレース端点
  - 2=`none`：判定なし・端点キャップ非表示（旧 `hidden` 相当）
- `connectorType`（connector のみ意味を持つ）:
  - 0=`normal`：通常の可視中継点（形状・曲線に影響）
  - 1=`invisible`：不可視の中継点（形状・曲線には影響するが点・判定なし）
  - 2=`ignored`：無視する中継点（形状・曲線から除外し前後を直接つなぐ）
- 接続点は接続点 ID を持ちません。編集時の選択用 ID はアプリ実行時の一時的なもので、ファイルには保存されません。

### 2.4 スカイノーツセクション

`uint16` のスカイノーツ数に続いて、各スカイノーツが並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 1 | `uint8` | `anchorKind` | 0=通常ノーツ, 1=ロングノーツ |
| 2 | `uint16` | `anchorId` | アンカー ID（通常ノーツ ID またはロングノーツ ID） |
| 2 | `uint16` | `floatingCount` | 制御点（knot）数 |
| 可変 | - | `floatings[]` | 各制御点（1 点 14 バイト） |

`anchorKind` ごとに ID 空間は別です（通常ノーツ ID とロングノーツ ID は重複して構いません）。
同じ `(anchorKind, anchorId)` に複数のスカイノーツは置けません。

各制御点（`SkyNoteFloating`）は v1 と同じ 14 バイトです。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 4 | `float32` | `beat` | 拍 |
| 4 | `float32` | `lane` | レーン（絶対座標） |
| 4 | `float32` | `positionY` | 高さ（エディタ上は 5.0 で 1） |
| 1 | `uint8` | `laneCurveType` | lane 補間の曲線タイプ（0〜5） |
| 1 | `uint8` | `positionYCurveType` | positionY 補間の曲線タイプ（0〜5） |

- `5 = auto` は「自動」を表します。`.beaproj` では `null` として保存します。

### 2.5 レイヤーセクション

v1 と同じです。

`uint16` のレイヤー数に続いて、各レイヤーが並びます。

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
| 2 | `uint16` | `id` | レイヤー ID |
| 2 | `uint16` | `changeCount` | BPM / 拍子 / ハイスピード変化の数 |
| 可変 | - | `changes[]` | 各変化（1 件 14 バイト） |

各変化（`Change`）:

| サイズ | 型 | フィールド | 説明 |
| ---: | --- | --- | --- |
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

| 値 | 名前 |
| ---: | --- |
| 0 | `NORMAL` |
| 1 | `HARD` |
| 2 | `MASTER` |
| 3 | `STELLAR` |
| 4 | `LUNAR` |

### 3.2 `curveType`（ノーツ・接続点）

| 値 | 名前 |
| ---: | --- |
| 0 | `linear` |
| 1 | `easeIn` |
| 2 | `easeOut` |
| 3 | `easeInOut` |
| 4 | `easeOutIn` |

### 3.3 knot の曲線タイプ

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `linear` | 直線 |
| 1 | `easeIn` | イーズイン |
| 2 | `easeOut` | イーズアウト |
| 3 | `easeInOut` | イーズインアウト |
| 4 | `easeOutIn` | イーズアウトイン |
| 5 | `auto` | 自動（ノーツ / ロング区間の `curveType` に追従） |

### 3.4 `flickType`

| 値 | 名前 |
| ---: | --- |
| 0 | `none` |
| 1 | `up` |
| 2 | `down` |
| 3 | `left` |
| 4 | `right` |

### 3.5 `flag`（通常ノーツの NoteFlag）

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `none` | 通常ノーツ |
| 1 | `trace` | トレース |
| 2 | `damage` | ダメージノーツ |

v1 にあった `longNote` / `hidden` フラグは廃止されました。
ロングの端点タイプは `endpointType`、中間点の種類は `connectorType` で表します。

### 3.6 `role`（接続点の役割）

| 値 | 名前 |
| ---: | --- |
| 0 | `start` |
| 1 | `connector` |
| 2 | `end` |

### 3.7 `endpointType`（start / end の subtype）

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `normal` | 通常の判定・表示 |
| 1 | `trace` | トレース判定 |
| 2 | `none` | 判定なし・端点キャップ非表示 |

### 3.8 `connectorType`（connector の subtype）

| 値 | 名前 | 説明 |
| ---: | --- | --- |
| 0 | `normal` | 通常の可視中継点（形状・曲線に影響） |
| 1 | `invisible` | 不可視の中継点（形状・曲線には影響するが、表示・判定なし） |
| 2 | `ignored` | 無視する中継点（形状・曲線から除外し、前後の中間点を直接つなぐ） |

> 旧 `hidden` は形状に影響する不可視制御点、旧 `skip` は形状から除外する無視点です。
> 名前の混乱を避けるため、v2 では `invisible` / `ignored` としました。

---

## 4. バージョンと互換性

- 書き出しは常に `.bea` v2、`.beaproj` v3 です。
- 読み込みは `.bea` v1 / v2、`.beaproj` v1 / v2 / v3 に対応します。
- `.bea` v1 および旧プロジェクトは読み込み時に v2 / v3 の構造へ移行されます。
- 旧 v1 のうち文字列長を持たないさらに古い初期形式、および旧 v2〜v5 は読み込めません。

---

## 5. 検証・制約

書き出し時・読み込み時に `validateChart()` が適用されます。

### 5.1 通常ノーツ

- 通常ノーツ ID は一意な 0 以上の整数。
- `flag` は `none / trace / damage` のみ。

### 5.2 ロングノーツ

- 接続点は **2 点以上**必要。0 ステップ・1 ステップのロングノーツは不正。
- `connections[0]` は `start`、末尾は `end`、中間はすべて `connector`。
- `layer` は LongNote 単位で 1 つ（ロング内は同一レイヤー）。
- 通常のロングノーツ:
  - `start.beat < connector.beat < end.beat`
  - 中間点同士も同拍不可（厳密に増加）
- **0 長ロングノーツ**（許可）:
  - 接続点は `start` と `end` の 2 点のみ（コネクターなし）
  - `start.beat == end.beat`
  - `start.lane == end.lane` かつ `start.width == end.width`
  - 判定・操作は通常のロングノーツと同じ（始点押し→即離し）
- `connector` の `flickType` は常に `none`。
- `connector` に `endpointType` は持たせない。`start/end` に `connectorType` は持たせない。
- ロングノーツ ID は一意な 0 以上の整数。

### 5.3 スカイノーツ

- `anchorKind` は `note` または `long`。
- 参照先の通常ノーツ / ロングノーツが存在すること。
- 同じ `(anchorKind, anchorId)` のスカイノーツが重複しないこと。
- knot の拍順・同拍重複・位置範囲は従来どおりレギュレーションで警告します。

### 5.4 ノーツ ID（書き出し時）

`.bea` の書き出し時:

- 通常ノーツは拍順に並べ直し、ID を 0 始まりの連番へ振り直します。
- ロングノーツは開始拍順に並べ直し、ID を 0 始まりの連番へ振り直します。
- スカイノーツの `anchorId` も対応表で付け替えます。
- 未対応のアンカーが 1 つでもあればエラーになります。
- この振り直しは書き出しデータのみに適用され、プロジェクトの ID は変更されません。

---

## 6. エディタのプロジェクトファイル（.beaproj v3）

`.beaproj`（JSON）は `.beaprojx`（ZIP）にも同じ構造で保存されます。

| フィールド | 値 | 説明 |
| --- | ---: | --- |
| `version` | 3 | プロジェクト形式のバージョン |
| `formatVersion` | 2 | 対応する `.bea` 形式のバージョン |

### 6.1 通常ノーツ

```json
{
  "id": 10,
  "beat": 1.0,
  "lane": 2.0,
  "width": 1.5,
  "curveType": "linear",
  "flickType": "none",
  "flag": "none",
  "layer": 0
}
```

### 6.2 ロングノーツ

```json
{
  "id": 3,
  "layer": 0,
  "connections": [
    {
      "type": "start",
      "beat": 1.0,
      "lane": 2.0,
      "width": 1.0,
      "curveType": "linear",
      "endpointType": "normal",
      "flickType": "none"
    },
    {
      "type": "connector",
      "beat": 2.0,
      "lane": 3.0,
      "width": 1.0,
      "curveType": "easeIn",
      "connectorType": "normal"
    },
    {
      "type": "end",
      "beat": 3.0,
      "lane": 4.0,
      "width": 1.0,
      "curveType": "linear",
      "endpointType": "normal",
      "flickType": "up"
    }
  ]
}
```

- `type` は `start / connector / end`。
- connector は `connectorType` を持ち、`endpointType` / `flickType` を持ちません。
- start / end は `endpointType` / `flickType` を持ち、`connectorType` を持ちません。

### 6.3 スカイノーツ

```json
{
  "anchorKind": "long",
  "anchorId": 3,
  "floatings": [
    {
      "beat": 1.0,
      "lane": 2.5,
      "positionY": 0.0,
      "laneCurveType": null,
      "positionYCurveType": null
    }
  ]
}
```

- ロングに付くスカイノーツは始点ノーツではなく **LongNote ID** を参照します。
- 通常ノーツに付く場合は `anchorKind: "note"` と通常ノーツ ID です。
- `null` の曲線は「自動」です。

### 6.4 その他

- `notes` / `longNotes` / `skyNotes` / `layers` / `difficulty` / `difficultyType` / `offset` / `id` / `laneExtension` を持ちます。
- `bgm` は `.beaproj` / `.beaprojx` のみのフィールドです。
- `.beaprojx` の manifest version は `2` です。v1 バンドルも読み込めます。

---

## 7. 旧形式（v1 / 旧プロジェクト）からの移行

読み込み時に以下を自動変換します。

| 旧データ | 新データ |
| --- | --- |
| 端点 `NoteFlag.longNote` | `endpointType: "normal"` |
| 端点 `NoteFlag.trace` | `endpointType: "trace"` |
| 端点 `NoteFlag.hidden` | `endpointType: "none"` |
| connector `longNoteStep.normal` | `connectorType: "normal"` |
| connector `longNoteStep.hidden` | `connectorType: "invisible"` |
| connector `longNoteStep.skip` | `connectorType: "ignored"` |
| ロングノーツのステップだった `notes` 要素 | `LongNote.connections` へ移動し `notes` から除去 |
| `SkyNote.id` がロング始点だったもの | `anchorKind: "long"`, `anchorId: LongNote.id` |
| `SkyNote.id` が通常ノーツだったもの | `anchorKind: "note"`, 同じ ID |

移行時の規則:

- 旧ステップ間でレイヤーが異なる場合は始点レイヤーへ統一し、警告を記録。
- connector の旧 `flag` / `flickType` は破棄。端点の旧 `longNoteStep` は破棄。
- 0 接点のロングノーツは破棄、1 接点のみのロングノーツは通常ノーツへ降格し、警告を記録。
- 同一ノーツが複数ロングノーツに所属していた場合は、各ロングノーツへ接続点を複製して所属を解消し、警告を記録。
- ノーツ ID / ロングノーツ ID の重複は明示エラー。
- 共有ステップに対するスカイノーツのアンカーなど、一意に解決できない参照は明示エラー。
- 存在しないステップ ID、孤立スカイ、重複スカイは警告を記録して除去。
- 旧 `steps` の並びが拍順でない場合は、始点・終点の役割を拍順に基づいて移行します。
- 旧データの移行後も `validateChart()` を通らないデータはエラーになります。

---

## 8. サイズ上限

| 項目 | 上限 |
| --- | ---: |
| 譜面 ID 長 | 64 文字 |
| 通常ノーツ数 / ロングノーツ数 / スカイノーツ数 / レイヤー数 | 65535 |
| 通常ノーツ ID / ロングノーツ ID / レイヤー ID | 65535 |
| ロングノーツの接続点数 | 65535 |
| スカイノーツの knot 数 | 65535 |
| レイヤーの変化数 | 65535 |
| 難易度 major / minor | 255 |
| 拍子の分子 / 分母 | 255 |

書き出し時に範囲外の値がある場合は `ValueError` になります。

---

## 9. 参考実装

- 書き出し: `objects/serialize.py` の `writeBinary()`
- 読み込み: `objects/serialize.py` の `readBinary()`
- 各構造体のバイト列: `objects/note.py` の `toBytes()`
- 検証: `objects/chart.py` の `validateChart()`
- 移行: `objects/serialize.py` の `_migrateLegacyChart()` / `_readBinaryV1()`

### C# などで読むときの注意

- シグネチャは 7 バイトの ASCII、`version` は `ReadUInt16()` です。
- v2 の通常ノーツは 19 バイト固定です。
- v2 の接続点は 16 バイト固定です。`role` が 1 のとき `subtype` は `connectorType`、
  0/2 のときは `endpointType` として読んでください。
- `connector` の `flickType` は必ず 0 です。
- スカイノーツの `anchorKind` は `uint8`、`anchorId` は `uint16` です。
- `anchorKind=0` は通常ノーツ ID、`anchorKind=1` はロングノーツ ID を指します。
