# 生成アプリのビルド・Push・公開

開発者はKoyorinaの「公開」で生成版をビルド・Pushし、成功した版を公開登録する。
登録だけでは起動せず、公開登録したアプリだけが「公開アプリ運用」に表示される。
運用管理者は同画面で起動・停止、公開登録済みの版への切り替えと個人・部門への利用許可を管理する。
新規ビルドのイメージにはビルドUUIDタグに加え、生成版ごとの`rev1`、`rev2`などのタグを付ける。
同じ生成版を再ビルドすると`revN`タグは最新のビルドを指す。公開アプリの起動には引き続きdigestを使用する。
公開環境変数も同画面で設定し、保存済みの値は次の起動・版の適用時に注入する。
同画面の「実行リソース」ではアプリ単位のCPU要求量・上限、メモリ要求量・上限、
公開データPVC容量を設定できる。保存した値は次の起動・版の適用時に反映する。
既存PVCは縮小できず、拡張にはStorageClassの`allowVolumeExpansion`が必要。
GCEのPD CSIでは10Gi以上を指定する。既存PVCのStorageClassは変更しない。
利用者は「利用できるアプリ」から開く。生成やビルドの成功だけでは
公開版を変えない。公開中は常時起動する。Docker Composeでは単一ホスト用の
ローカルRegistryとDocker実行環境で公開機能を試せる。容量制限や可用性などは
Kubernetes版と異なるため、詳細は[README](../../README.md#まず試すdocker-compose)を参照する。

## 配備の前提

1. 本体イメージを再ビルドし、管理アプリと公開controllerへ同じdigestを設定する。
2. 管理DBへ `python -m alembic upgrade head` を実行する（公開・リソース設定・テナントロールの追加revisionは0002に統合）。
   既存のDB移行手順を使い、移行を先に完了させる。
3. Kubernetes 1.30以上、ノードのユーザー名前空間、rootless BuildKitを実行できる
   seccomp/AppArmor設定を確認する。ビルドnamespaceは緩和するが、公開namespaceはrestricted。
   管理アプリにはビルド・公開namespaceの状態とログの読み取り権限のみ追加する。
   ビルドPodにDocker socketやhostPathは渡さない。
4. SQLite用はオンプレでCeph RBD、GCEでPD CSIの単一Pod用ブロックPVCを使う。
   新規PVCは`ReadWriteOncePod`、既存local-path PVCは削除まで現行のまま維持する。
   イメージの更新は単一レプリカのRecreate方式で、一時停止を伴う。
5. Registryの保存容量、テナント別キャッシュ容量、公開データのバックアップを確保する。
   公開データはアプリごとのPVC、ビルドキャッシュはテナントごとのPVCに保持する。

まず `setup/publication/values.private.example.yaml` または `values.artifact.example.yaml` を
ローカルのvaluesファイルへコピーし、実際の値に置き換える。インフラ用のBuildKit・Python
イメージもdigestで指定する。BuildKitはrootlessの版、Python helperは3.14の版を使う。

## 内部Registry（自前で用意する）

チャートはRegistryを作らない。オンプレでArtifact Registryを使わない場合は、次の条件を満たす
Registryを別に用意し、`appRegistryKind: private` と `appRegistryHost`（ホスト名:ポート）を指定する。
HarborやDistribution（`registry:3`）の公式の配備方法を使えばよい。

- Docker Registry HTTP API v2を話す。
- Basic認証で、Push・Pullできる利用者が1つある（生成アプリのリポジトリを作れる権限）。
- マニフェストの削除を受け付ける（Distributionなら `REGISTRY_STORAGE_DELETE_ENABLED=true`）。
  古いビルドのイメージを、公開コントローラーがこのAPIで消すため。
- 削除後の領域を回収するガベージコレクションを、Registry側で定期的に動かす
  （Harborはスケジュール機能、Distributionは `registry garbage-collect` を定期実行する）。
  公開コントローラーはGCを行わない。
- ホスト名は、Podと全ノードのcontainerdの両方から名前解決できる。クラスタのService名（`.svc`）は不可。
- ビルドPodと全ノードから届くIPを `publication.registryCidr` に書く（NetworkPolicyで許可する範囲）。
- HTTPSが既定。証明書のSANはホスト名に合わせ、私設CAならそのCAファイルを用意する。
  HTTPで使う場合は `publication.registryHttp: true` にする。通信が暗号化されないため、接続元を基盤に限定する。

Basic認証だけのRegistryは利用者別の細かなリポジトリ権限を持たないため、
ノードに厳密なPull専用権限が必要なら認証サービス付きのRegistry（Harborなど）を使用する。

`<release>-build` と `<release>-published` には `registry-push`（kubernetes.io/dockerconfigjson）を、
`<release>-build` には私設CAの場合だけ `registry-ca`（ca.crt）を作る。どちらも後述の `configure.py` が作る。
Push資格情報は管理アプリへ渡さない。

各ノードの `/etc/rancher/k3s/registries.yaml` にHTTPまたはHTTPS endpointと認証を設定する。
HTTPSの場合のみCAを設定する。HTTPでは通信が暗号化されないため、接続元を基盤に限定する。
この設定はチャートの外で、各ノードに手で行う。既存の `mirrors`・`configs` は残し、Registryの
ホスト:ポートの項目だけを追加する。パスワードを含むため、ファイルは `0600` にする。
反映にはk3s/k3s-agentの再起動が要るため、メンテナンス時間に実行する。

```yaml
mirrors:
  "registry.internal.example:30500":
    endpoint: ["http://registry.internal.example:30500"]   # TLSならhttps
configs:
  "registry.internal.example:30500":
    auth: {username: koyorina-builder, password: "<パスワード>"}
    # TLSの場合: tls: {ca_file: /etc/rancher/k3s/publication/ca.crt}
```

## システム設定で保存先を切り替える

管理者の「システム設定」→「生成アプリのイメージ保存先」で、内部RegistryとArtifact Registryを選ぶ。
保存した設定は次のビルドから適用する。各ビルドに保存先・WIF設定を固定して記録するため、
設定変更・コントローラー再起動後も旧版の公開・切り戻しに以前の保存先を使う。
既存イメージのコピーや削除は行わない。過去版を使う間は以前のARリポジトリとWIF/IAMを維持する。
内部Registryそのものは自前で用意し、接続先・HTTP/TLSはHelmのvalues、認証はノード側の設定で指定する。画面から接続先を変更しない。

## Artifact Registry（オンプレ・GCE共通）

実行場所にかかわらずARを選べる。リポジトリの指定は `REGION-docker.pkg.dev/PROJECT/REPOSITORY`。
画面でWIFプールのプロジェクト番号・プールID・OIDCプロバイダーIDを指定する。
Push用・Pull用のGoogle Cloudサービスアカウントは個別に任意指定できる。
空欄なら各Kubernetes ServiceAccountのSubjectへリポジトリ権限を直接付与する。
指定した側だけサービスアカウントをなりすまし、鍵ファイルは使用しない。

「WIFの設定手順」からクラスタのJWKSを取得し、画面のコマンドでGCPのAPI・リポジトリ・
プール・プロバイダー・IAMを設定する。既存リソースはcreateせず確認・更新する。
なりすまし先を指定する場合、そのサービスアカウントはGCPに事前作成する。
プロバイダーはクラスタ発行の公開鍵を使い、以下の2つのsubjectだけを信頼する。

- Push: `system:serviceaccount:<release>-build:publication-controller`
- Pull: `system:serviceaccount:<release>-build:publication-puller`

直接アクセスでは、生成アプリ用リポジトリだけにPushのSubjectへ `roles/artifactregistry.repoAdmin`（古いビルドのイメージの削除を含む）、
PullのSubjectへ `roles/artifactregistry.reader` を付与する。なりすまし方式では、指定したGCPサービスアカウントに
対応するSubjectからの `roles/iam.workloadIdentityUser` を付与し、リポジトリ権限はそのサービスアカウントへ付与する。
オンプレのOIDC URLをインターネット公開する必要はない。署名鍵の更新時はGCPのJWKSも更新する。

コントローラーは名前を限定したTokenRequestでOIDCトークンを取得し、WIFで短期access tokenへ交換する。
ビルドPodにはPush用の短期Secretだけを渡し、ビルド終了時に削除する。
公開PodのimagePullSecretsにはPull用トークンを設定し、稼働中・更新中・復旧候補について30分ごとに更新する。
ノードにGCP鍵や固定access tokenを配る必要はない。ノードからARへHTTPSで到達できることは必要。

「接続確認」は両方のWIF認証・リポジトリアクセス・Push/PullのIAM権限を確認する。
実際のBuild→Push→ノードPull→公開は別途スモークテストで確認する。
脆弱性検査はGCPで有効化した場合だけ画面で「有効化済み」を選ぶ。

## イメージの保持と削除

ビルドのたびにイメージが増えるため、公開コントローラーが保持ルールに沿って古いものを消す。
ビルドが成功したときと、プロジェクトを削除したときに判定する。

- 残す: 公開中のビルド、実行中のビルド、成功したビルドの新しい`PUBLICATION_KEEP_BUILDS`件（既定5）、
  失敗・中止したビルドの新しい同件数
- 消す: それ以外のイメージとビルド履歴（誰がいつビルドしたかは監査ログに残る）
- 同じ中身のビルドは同じダイジェストになる。残すビルドと同じダイジェストのイメージは消さない
- 同じプロジェクトでビルドが動いている間は消さない（push中のイメージを消さないため）

内部Registryでは、マニフェストの削除を受け付けるよう設定しておく。削除はマニフェストを外すだけなので、
領域を空けるガベージコレクションはRegistry側で定期的に動かす（公開コントローラーは行わない）。

Artifact Registryは同じAPIで消す。Push用の身元に`artifactregistry.versions.delete`が要る
（`roles/artifactregistry.repoAdmin`）。無い場合はビルドと公開は動くが、古いイメージが溜まり続ける。
「接続確認」で不足を知らせる。既存のリポジトリには次で付与する。

```sh
gcloud artifacts repositories add-iam-policy-binding <リポジトリ> --project=<プロジェクトID> --location=<リージョン> \
  --role=roles/artifactregistry.repoAdmin --member=<Push用のmember>
```

タグの無いもの（上書きされたビルドキャッシュ）は、GCEではTerraformのクリーンアップポリシーで
7日後に消す。件数や古さだけで消すポリシーは使わない（公開中のイメージまで消えるため）。

## 有効化

既存のHelm配備に追加する場合は、次の順で行う。

1. `publication.*`・`appRegistryKind`・`appRegistryHost` を本体のvalues（`setup/helm/koyorina-values.*.yaml`）へ書き、
   `make deploy` を実行する。公開基盤のnamespaceとワークロードは、Helmリリースの一部として作られる。
   Secretがそろうまで、公開コントローラーは起動を待つ。
2. 同じvaluesファイルを渡して `configure.py` を実行する。このスクリプトは、次のものを作る。
   - Registryの認証用Secret（Push用・私設CAの場合はCA）
   - 公開コントローラーと管理アプリの間のサービス間認証鍵
   - ノードのPull接続方式の初期値

```sh
make deploy VALUES=setup/helm/koyorina-values.onprem.yaml
python3 setup/publication/configure.py --context YOUR_CONTEXT --release koyorina \
  --values setup/helm/koyorina-values.onprem.yaml --render-only
python3 setup/publication/configure.py --context YOUR_CONTEXT --release koyorina \
  --values setup/helm/koyorina-values.onprem.yaml \
  --registry-credentials /secure/path/registry-credentials.json   # 内部Registryの場合
```

`registry-credentials.json` には `username`・`password` と、私設CAのTLSの場合は `ca_file`
（実ファイルの絶対パス）を書く。サービス間認証鍵は既存値を保持してペアを作り、不一致なら上書きせず停止する。
作業端末には `helm`・`kubectl` と、PythonとPyYAMLが要る。
今後の `make deploy` にも、必ず同じvaluesを渡す。値を渡さないと、公開基盤が既定値（無効）へ戻る。

BuildKit・Python helperのイメージは、digestで指定する。次のコマンドでタグをdigestへ解決できる
（Docker不要）。

```sh
python3 setup/publication/resolve_images.py --buildkit moby/buildkit:v0.35.1-rootless --helper python:3.14-slim
```

`publication.kubernetesApiCidr` は、次のコマンドでkubeconfigのAPI接続先から求められる。

```sh
python3 setup/publication/resolve_api_cidr.py "$(kubectl config view --minify -o 'jsonpath={.clusters[0].cluster.server}')"
```

アプリ側の設定は `PUBLICATION_ENABLED`、`PUBLICATION_CONTROLLER_URL`、
`PUBLICATION_CONTROLLER_TOKEN` と既存の `APP_REGISTRY_KIND` / `APP_REGISTRY_HOST`。
同時ビルド数・実行時間は `publication.maxBuilds` / `publication.buildTimeout` を変更し、
controllerを再配備する。既定は1件・20分。同一テナントのキャッシュは1ビルドだけが書く。

## 公開コントローラーの単独更新

公開基盤の設定を本体のvaluesに含めておくと、`make deploy` が公開コントローラーと `registry-node` も
管理アプリと同じイメージへ揃えます。ServiceAccount と RBAC は
`setup/helm/koyorina/templates/_publication-rbac.tpl` から生成されます。公開先の NetworkPolicy を管理する権限と、
クラスタ全体の Service と StorageClass を個別に取得する権限を含みます。
通信ルール自体や Registry の設定はこの手順では変更しません。

実行端末には Helm が必要です。

## 配備検証

既存のテナントロールは移行時に従来の権限へ展開する。管理者は管理者・開発者・運用管理者・利用者、
開発者は開発者・運用管理者・利用者、利用者は利用者となる。移行後はロールを独立に編集できる。
運用管理者ロールを持つ利用者は担当テナントの公開アプリを一元管理できる。テナント管理者は
既存メンバーのロールを変更でき、所属の追加・削除はシステム管理者が行う。
利用者ロールに加え、公開アプリごとの個人・部門の許可が必要。権限変更は次のアクセスから反映する。

```sh
python3 setup/publication/preflight.py --context YOUR_CONTEXT --release koyorina \
  --registry-kind private --registry-host registry.internal.example:30500 \
  --node user@node-1 --node user@node-2 \
  --pull-image registry.internal.example:30500/known-image@sha256:ACTUAL_DIGEST
```

preflightはStorageClass・ユーザー名前空間・全対象ノードのcontainerd Pullを確認する。
`--pull-image` はノードのイメージキャッシュを書き込むが、アプリやDBは変更しない。
対象ノードまたはPull試験を省略した場合は、検証完了として扱わない。
Rootless BuildKitが実際に動くことは、続いて専用テストアプリでビルド・Pushして確認する。

両Registryについて、以下を実環境で確認する:

- ビルド→Push→公開登録→運用画面でdigest固定の起動→許可された利用者のアクセス。
- 個人許可、部門許可、別テナント、利用許可解除、部門変更・無効ユーザー。
- ビルド失敗・Push失敗・中止、controller再起動、起動失敗時の直前イメージへの復旧。
- 公開環境へのレコード保存後、再起動・更新・公開停止・再公開でデータが保持されること。
- ビルド中のソース編集が成果物へ混ざらないこと、プレビューのDBや秘密が混ざらないこと。

## 初期版の運用境界

公開データは初回公開時に空で始まり、プレビューから移行しない。公開環境変数も別に保存する。
秘密は管理DBで暗号化し、Kubernetes Secret経由で実行時に注入する。
保存した環境変数は次の公開操作で反映する。

DBスキーマ変更の自動承認・移行は行わない。互換性を確認した版を公開する。
イメージの切り戻しでデータやスキーマは戻らない。DBのバックアップ・移行は運用者が行う。
公開前後のデータ互換性を確認してから更新する。

公開停止はDeploymentを停止し、PVC・イメージ・履歴を保持する。
公開アプリを停止し、実行中のビルドがなければテナント移行できる。公開データのPVCと
イメージ・ビルド履歴は保持し、ビルドと公開の記録を移動先テナントへ紐付け直す。
利用者・部門の許可は移動時に解除するため、移動先の運用管理者が再設定する。
保持対象があるプロジェクトの削除は、孤立した公開Podやデータを作らないため拒否する。
開発履歴のリセットは公開成果物に影響しない。
イメージ・キャッシュの自動削除やGCは初期版では行わないため、容量を定期確認する。

WIFの方式は [Google Cloudの自己管理Kubernetes向け手順](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-kubernetes) に従う。
アップロードしたJWKSを使うため、オンプレクラスタのOIDC discoveryを外部公開しない。

## Podの状態と起動失敗の確認

管理者の「接続・公開環境」で、公開基盤が有効な場合は `<release>-build` と
`<release>-published` のPod・Service・DeploymentとPodログを確認できる。
状態には `ImagePullBackOff` や `CrashLoopBackOff`、配置できない理由を表示する。
公開時の起動確認が失敗した場合は、Pod削除前の失敗理由を公開状態へ保存する。

内部Registryの「HTTPで接続する」は、接続テストと公開時に全ノードのPull設定へ反映する。
`registry-node` DaemonSetがHelmのvaluesで指定したホスト:ポート専用の`hosts.toml`を同期し、
containerdが次のPullから使用する。k3sの再起動は不要。k3sが生成するディレクトリとは別の、
containerdが優先する`ホスト_ポート_`ディレクトリを使用し、ノード再起動後も設定を保持する。
CAなど既存設定を保持し、HTTPS指定時は証明書検証を省略しない。
同期Podには専用ディレクトリの書き込みとcontainerd設定・元のRegistry設定の読み取りだけを与え、
Docker/CRIソケット、ホストのルート、ホストネットワークは渡さない。

初回は新しい本体イメージで `make deploy` を再実行する。
公開処理は全ノードの反映報告を確認してからDeploymentを作成し、未配備・反映失敗時は
具体的な案内を返す。接続先を変更する場合は、Helmのvaluesとノード側の設定も更新する。
再適用では、画面で選んだ接続方式を保持する。
ユーザー名・パスワードは実行Podの`imagePullSecrets`で渡し、同期Podには渡さない。

HTTP/HTTPSのエラーが残る場合は、`registry-node`の状態と公開Podの失敗理由を確認する。
kubeletのHTTPSエラーはHTTPでの失敗後の再試行結果である場合があるため、
ノードの`/var/lib/rancher/k3s/agent/containerd/containerd.log`でも最初の失敗を確認する。

## 公開タブのビルド詳細

公開タブの「ビルドログ」「Dockerfile」を切り替えて、直近のビルドの詳細を確認できる。
ビルドを開始するとそのログを自動表示し、実行中は5秒ごとに更新する。
ログには末尾追従・コピー・手動更新を設ける。利用許可は「公開アプリ運用」で「人」「部門」の2列に表示する。
新規ビルドでは使用する管理Dockerfileをビルド要求時に固定し、ビルドPod削除後も保持する。
BuildKitはビルドごとにベースイメージの最新版を解決し、最終ステージのAPT更新を実行する。
修正済みのDebianパッケージを取り込み、`ca-certificates`と`libsqlite3-0`を実行環境に入れる。
この更新はビルド時間を増やす。公開中のイメージは自動更新されないため、新しい版をビルド・デプロイする。
保存のない過去ビルドでは、現在のDockerfileを使用済みの内容として表示しない。

### 生成アプリのデータベース

既定の SQLite は従来と同じパスを使う。PostgreSQL を使うときは、システム設定の「PostgreSQL」に開発用と本番用の別々のインスタンスを登録する。管理アプリから両方のインスタンスに到達できること、各実行環境から対応するインスタンスに到達できることが前提となる。TLS の証明書は登録したホスト名に一致し、管理アプリと生成アプリの OS が発行元を信頼している必要がある。接続には登録した IPv4 とポートを使用する。

登録するユーザーにはメンテナンス DB（`postgres`）への接続、`CREATEDB` と `CREATEROLE` の権限が必要。管理用パスワードとアプリ用の資格情報は管理 DB に暗号化して保存する。管理 DB のバックアップとともに `TENANT_SECRET_KEY` を保管する。

1. プレビューはプロジェクトの「実行管理」、本番は「公開」または「公開アプリ運用」で接続先を選ぶ。
2. 識別名（例 `quality-management`）が未設定の場合は、開発画面上部の「基本情報」で登録する。「接続先を準備」を押してDB名を予約すると、識別名は変更できなくなる。作成した DB 名とインスタンス名が表示される。ここで既存アプリの接続先は切り替わらない。
3. データを引き継ぐ場合は、旧 DB のバックアップを取得し、アプリのスキーマに合わせて用意した移行先へコピーして件数・内容を確認する。SQLite のプレビューは Pod 再作成前にエクスポートする。移行中の追記を防ぐため書き込みを止める。
4. 公開アプリは停止し、対象を確認して「接続先を切り替える」を押す。次回起動時にアプリ専用ユーザーの `DATABASE_URL` が渡る。Kubernetes ではその Pod 用に宛先 IPv4・TCP ポート限定の NetworkPolicy も反映する。既存の公開イメージで psycopg を同梱していない場合は、新しいビルド基盤で再ビルドしてから起動する。

切り替え前の PostgreSQL データベースは保持する。同じインスタンスを選び直すと元の DB 名を使う。プロジェクト削除後に不要になった外部 DB とロールの廃止は、保持期間とバックアップを確認した上でインスタンス管理者が行う。
