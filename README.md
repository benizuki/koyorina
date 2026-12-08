# Koyorina — AIアプリ開発を体験するためのアプリ

Koyorinaは、AIを使ったWebアプリ開発を体験するためのアプリケーションです。
対話形式で仕様を作り、CodexやVertex AI Geminiなどの生成エンジンにコードを生成させ、
生成したアプリをKubernetes上で確認できます。ITやAIに馴染みのない人が、仕様作成から
コード生成、アプリ実行までを体験できることを目的にしています。

現在は学習・検証向けの開発中ソフトウェアです。外部公開や本番運用を前提とした安全性、
可用性、運用手順は保証していません。まずはlocalhostまたは閉じた検証環境で利用してください。

## AIを使ったアプリ作成で体験できること

- AIとの対話からWebアプリの仕様を作る方法
- 作成されたアプリの実行と動作確認

[実際の画面でアプリ生成の流れを見る](docs/app-generation-flow.html)

動作確認には、製造・バックオフィス向けの[サンプルデータ](sample-test-data/README.md)を
利用できます。CSV、TSV、Excel、帳票PDFを収録しています。

## ログイン画面と表示名を変更する

システム管理者は「システム設定 → ログイン画像」からダークテーマ・ライトテーマの画像と、両テーマで使うワードマーク（brand-wordmark.png）のPNGを個別に保存できます。「初期画像に戻す」で同梱画像に戻せます。

表示名は起動時の環境変数 `APP_DISPLAY_NAME` で指定します。Composeでは `.env` に `APP_DISPLAY_NAME=社内アプリ工房` を追加して `docker compose up -d app` を実行します。Helmではvaluesの `appDisplayName` に表示名を設定してアップグレードします。空の場合はビルド時の表示名（既定はKoyorina）を使います。

## 別環境でプロジェクトの開発を続ける

1. 移行元のプロジェクト一覧で「ZIPをエクスポート」を選びます。生成中は完了を待ってください。
2. 移行先の一覧で「ZIPをインポート」を開き、開発権限のあるテナントとZIPを選びます。
3. 新しく作成されたプロジェクトで仕様を確認・承認し、コード生成を開始します。取り込んだソースが最初の作業場所になります。

ZIPの対象は現在の仕様とファイルタブで扱うソースです。チャット履歴、添付資料、実行データ、公開設定、共同開発者、環境変数は移行対象外です。
ソースを取り込むには、移行先でHelmの `localCodexEnabled: true` またはComposeの `LOCAL_CODEX_ENABLED=true` を設定して反映します。この設定はローカルCodex成果物の登録も有効にします。仕様だけのZIPは既定設定で取り込めます。

## まず試す（Docker Compose）

k3sを用意しなくても、Docker（Docker Desktop等）だけで、仕様作成 → コード生成 →
生成アプリのプレビューと公開まで一通り試せます。

```sh
docker compose up -d --build
```

初回はイメージのビルドに数分かかります。終わったら **http://localhost:8080** を開きます
（`127.0.0.1` ではなく `localhost`）。ログインは不要です。8080番が使用中なら
`.env` に `COMPOSE_APP_PORT=8081` を設定し、`http://localhost:8081` を開いてください。

生成AIは画面の「マスター管理 → システム設定 → 生成AIの設定」で選び、APIキーもそこで
入れます（本番構成と同じ画面）。保存すると、生成中でなければ数秒でエージェントが
新しい設定で起動し直します。

- **Codex**: 画面の「Codexへログイン」から本人のChatGPTアカウントに接続します。管理画面の「生成AIの設定 → Codex」で、各自のChatGPT認証の代わりに運営の共通APIキー（OpenAI）を全員で使う設定にもできます
- **Gemini**: Gemini API（Google AI StudioのAPIキー）
- **Ollama等のOpenAI互換API / Claude**: 接続先・モデル・APIキー。ホストのOllamaは
  `http://host.docker.internal:11434/v1`

止めるときは `docker compose down`（データは残ります）。ログは
`docker compose logs -f app codex-controller agent`。`make compose-up` / `compose-down` /
`compose-logs` も同じことをします（`compose-down` は起動中のプレビューも片付けます）。

Compose版でも、生成版を「公開」タブからビルド・Pushして公開アプリ運用画面で起動できます。
ローカルRegistryは `127.0.0.1:5000` だけに公開し、イメージと公開データはそれぞれ
`registry-data`、Dockerの名前付きボリュームに保存します。`docker compose down` では保持され、
公開アプリの削除ではそのアプリのデータボリュームを消します。`docker compose down -v` は
Registryと公開記録のボリュームを消しますが、個別アプリのデータボリュームは残るため、
先に公開アプリ運用から削除してください。Compose版は単一ホストの
お試し構成で、公開アプリ用のCPU・メモリ上限は適用しますが、ストレージ容量はDockerの
名前付きボリュームに上限を設定しません。

変えたい設定があれば `compose.env.example` を `.env` にコピーして書きます（省略可）。
Linuxでは `DOCKER_SOCKET_GID` に `stat -c %g /var/run/docker.sock` の値を入れてください
（プレビューの起動に使います。Docker Desktopは不要）。

内部の鍵（サービス間の認証鍵、APIキーを暗号化する鍵）は初回起動時に作られ、Dockerの
ボリュームに置かれます。**`docker compose down -v` でボリュームごと消すと、保存した
APIキーは開けなくなります**（DBも消えるので、作り直しと同じです）。

k3s版との違い:

- **1人用・ログインなし・localhostのみ**です。他の人に公開しないでください
- テナントの移行・容量計測・Vertex AI（ADC/Workload Identity）は使えません
- 生成は常駐のエージェント1つで行います（k3s版は利用者・テナントごとに分離）
- プレビューを起動するため、管理アプリにDockerのソケットを渡しています。
  これはホストのroot相当の権限です。信頼できない環境では動かさないでください

## プレビューの依存取得にプロキシを使う

Compose版は `.env` に `PREVIEW_PACKAGE_PROXY=http://proxy.example.com:3128` を設定し、`docker compose up -d app` で反映します。プロキシにはプレビューコンテナから到達できるアドレスを指定します。

Helm版はプレビュー名前空間（既定 `koyorina-preview`）にSecretを作り、`url` キーにプロキシURLを保存します。認証が必要な場合はパッケージ取得用の資格情報を使ってください。プロキシ側ではプレビューから接続できる宛先を制限してください。依存パッケージのインストールスクリプトもこのプロキシを利用できます。

```yaml
preview:
  packageProxy:
    secretName: preview-package-proxy
    egressCidrs: ["192.0.2.25/32"]  # プロキシの実IPに置き換える
    port: 3128
    noProxy: ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", ".internal.example.com"]
```

`noProxy` は Preview の `NO_PROXY` と `no_proxy` に追加する宛先です。ループバックは自動で除外されます。CIDR の解釈は通信クライアントに依存するため、社内レジストリを名前で参照する場合は、そのホスト名またはドメイン接尾辞も指定してください。直接接続する宛先には NetworkPolicy でも通信が許可されている必要があります。

`egressCidrs` と `port` はプレビューPodのNetworkPolicyに追加する通信先です。既に到達できる場合は `secretName` だけで設定できます。Helmを更新した後、プレビューを再起動すると、次に必要なPython・npmパッケージの取得から適用されます。導入済みの依存はキャッシュを再利用します。

## デプロイ

デプロイ作業は、特記があるものを除いてローカルPCから実行します。必要な設定値と
実行コマンドは、配備先ごとの手順にまとめています。

| 配備先 | 手順 |
|---|---|
| オンプレミスのk3s | [オンプレミスサーバ k3s への配備](docs/deployment/onprem-k3s.md) |
| Google Compute Engine | [GCE への配備](docs/deployment/gce.md) |

Ansibleのファイル構成や設定項目は[Ansibleの解説](setup/ansible/README.md)、
ストレージ方式の選び方は[ストレージ構成](docs/deployment/storage.md)を参照してください。

秘密情報と認証情報の扱いは[Secretの管理](docs/deployment/secrets.md)を参照してください。

生成アプリのビルド・Pushと利用者への公開は[公開機能の配備手順](docs/deployment/publication.md)を参照してください。

## 免責事項

本ソフトウェアは学習・検証を目的として、現状のまま提供されます。正確性、完全性、
安全性、可用性、特定目的への適合性を保証しません。本ソフトウェアおよび生成されたコードの
利用、変更、公開は利用者自身の責任で行ってください。

適用法令で認められる範囲において、開発者およびコントリビューターは、本ソフトウェアの
利用または利用不能によって生じた損害について責任を負いません。外部の生成AIやクラウドを
利用する場合は、各サービスの利用規約、データの取り扱い、料金を利用者が確認してください。

## ライセンス

[Apache License 2.0](LICENSE)
