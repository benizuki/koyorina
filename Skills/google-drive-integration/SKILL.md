---
name: google-drive-integration
description: Google ドライブにあるファイルやフォルダを読み込んで処理するアプリを作るときに必ず参照するスキル。「Google Drive から読み込む」「ドライブのフォルダのファイルを集計する」「共有リンクのスプレッドシートを取り込む」「共有フォルダを指定して処理する」のように、Drive・Docs・スプレッドシート・共有リンクの読み取りが要件に出たら使う。Koyorina が Google への同意（OAuth）・トークン・取得を仲介するので、アプリは Google の資格情報を持たない。サービスアカウント・APIキー・アプリ独自の OAuth・「管理者が共有フォルダを登録する」方式は作らない。仕様 JSON の google_drive.available が true のときだけ組み込む。
---

# Google ドライブから読み込む

利用者が**自分の Google アカウントで開けるファイル・フォルダ**を、アプリが読み取れるようにする仕組み。
読み取り専用で、書き込み・共有の変更・削除はできない。

## 先に守ること

- **アプリは Google の資格情報を一切持たない。** サービスアカウント、APIキー、アプリ独自の OAuth
  クライアント、Google ログイン、`google-api-python-client`、`google-auth-oauthlib` は使わない。
  「管理者が共有フォルダをアプリ用の接続権限へ共有する」画面も作らない。
- 同意（Google の許可画面）・トークンの保管と更新・Drive の呼び出しは、すべて Koyorina が行う。
  アプリは Koyorina の内部API（`KOYORINA_INTERNAL_URL`）へ頼むだけ。
- 仕様 JSON の `google_drive.available` が **true のときだけ**組み込む。無い、または false のときは
  組み込まず、他の機能を作り、`NEXT:` 行で「テナントで Google ドライブ連携を有効にする必要がある」と伝える。
  その場合の代替は、ファイルのアップロード。迂回路（資格情報の持ち込み）は作らない。
- `KOYORINA_INTERNAL_URL` が無いとき（連携が使えないテナント）は、この機能だけを止め、
  「管理者に有効化を依頼してください」と分かるようにする。アプリの起動は止めない。

## 仕組み

```
利用者のブラウザ ── アプリの画面 ── アプリのバックエンド ──(委任ヘッダー)──▶ Koyorina ──▶ Google
                      │ popup                                                   ▲
                      └──────────────── 同意は Koyorina のポップアップ ─────────┘
```

1. 利用者が、ファイルやフォルダの**共有リンクまたはID**を貼る。
2. バックエンドが Koyorina へ渡すと（`request_selection`）、**確認画面のURL**が返る。この時点では何も読めず、
   ファイルの有無や名前も分からない。
3. 画面がそのURLをポップアップで開く。Koyorina が、**その利用者自身が開けるか**を確かめて名前を見せ、
   利用者が「許可する」を押すと指定が成立する。同意がまだなら、先に Google の同意へ案内する。
4. アプリが読めるのは、**許可されたもの（フォルダなら配下も）だけ**。利用者の Drive 全体ではない。
   確認画面を省く方法は無い。バックエンドだけで指定を済ませる作りにしない。

アプリに届くのは、指定の `id`・名前・種類と、フォルダ配下の `ref`（署名付きの不透明な参照）だけ。
Drive のファイルIDも、Google のトークンも届かない。

## 使うもの（`assets/` からそのまま置く）

| 置き場 | ファイル | 役割 |
|---|---|---|
| `backend/core/` | `koyorina_drive.py` | Koyorina の内部API のクライアント（`DriveClient`） |
| `backend/api/` | `drive_api.py` | 画面向けの薄いルーター（`main.py` で `include_router` する） |
| `backend/tests/` | `test_koyorina_drive.py` | クライアントの試験（通信は `httpx.MockTransport`） |
| `frontend/src/composables/` | `useDriveFiles.ts` | 画面側の呼び出し・同意のポップアップ |
| `frontend/src/components/` | `DriveFileSelector.vue` | 共有リンクの入力・指定の一覧・フォルダの中を見る部品 |

1. `pyproject.toml` の `dependencies` に **`httpx`** を足す。
2. 上のファイルをアプリへコピーし、`backend/main.py` に `app.include_router(drive_router)` を足す。
3. 画面の `DriveFileSelector` を置く。`choose` イベントが `{ selection, item? }` を返す
   （フォルダ配下のファイルを選んだときは `item` が付く）。**fetch は composable の中だけ**に書く。
4. 読み込んだファイルの処理（CSVの集計など）は `domain/` に書き、`DriveClient` は `api/` から呼ぶ。

## 内容の読み方

`DriveClient` の `read()`（20MBまでをまとめて読む）と、`stream()`（大きなものを流して読む）がある。

```python
drive = DriveClient(request.headers.get(GRANT_HEADER))
raw = drive.read(selection_id)                 # 指定したファイルそのもの
raw = drive.read(selection_id, ref=item_ref)   # フォルダ配下のファイル
```

- **Google 形式は書き出す形式を選ぶ。** ドキュメント: `text` / `pdf` / `docx`、スプレッドシート: `csv` / `xlsx`、
  スライド: `pdf` / `pptx`。指定しないと、ドキュメントは `text`、スプレッドシートは `xlsx`、スライドは `pdf`。
  CSV に書き出せるのは先頭のシートだけ。複数シートが要るなら `xlsx` にして `openpyxl` で読む。
- フォルダは `children()` で直下を取る。さらに下のフォルダは、返ってきた `ref` を渡して降りる（8階層まで）。
  一覧は最大100件ずつで、`next_page_token` があれば続きを取る。
- フォルダそのものの内容は取れない（`read` は 422）。

## 上限とエラー

| 状況 | 状態 | アプリがすること |
|---|---|---|
| 同意が取り消された | 409 かつ `needs_consent` | 「接続し直す」ボタンを出し、押されたら `connect()` で同意のポップアップを開く |
| ファイルが大きい（50MB超） | 413 | 「ファイルが大きすぎます」と伝える |
| 開けない・共有が外れた・削除された | 404 | 「選び直してください」と伝える |
| 同時に読みすぎ（利用者あたり3つ） | 429 | 少し待って、やり直してもらう |
| テナントで連携が無効 | 409／環境変数なし | 機能を止め、管理者への依頼を案内する |

エラーの文面は日本語で返ってくるので、そのまま利用者に見せてよい（ファイル名や内容は入っていない）。

## 守ること

- **ファイルの名前・内容・共有リンクをログへ出さない。** 件数・処理時間・エラー分類だけにする。
- `X-Forge-Drive-Grant` は、受けた要求のヘッダーから取り、**保存しない・ログへ出さない**。
  別の要求や、バックグラウンド処理に持ち越さない（その利用者の操作中だけ有効）。
- 取り込んだ内容を DB に残すのは、要件が必要とするときだけ。残すなら、元のファイルの名前ではなく、
  確認済みの値だけにする。
- フォルダの中身を勝手に全部読まない。利用者が選んだファイル、または要件が決めた種類（例: `.csv`）に絞る。

## 試験の書き方

`assets/backend/tests/test_koyorina_drive.py` の形に倣い、通信を `httpx.MockTransport` で差し替える。
実際の Koyorina や Google へは接続しない。確かめること:
委任ヘッダーと合言葉を付けて呼ぶ／同意切れで `needs_consent` が立つ／大きいファイルを断る／
連携が無効なテナントで機能だけが止まる。
