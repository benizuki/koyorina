# setup — 配備に必要なファイル

Koyorinaをk3sへ配備するHelmチャート、GCEの基盤定義、ノードへ置くプロファイルをまとめています。
実際の配備手順は、まず[ルートREADME](../README.md)のデプロイ章を参照してください。

- [オンプレミスサーバ k3s への配備](../docs/deployment/onprem-k3s.md)
- [GCE への配備](../docs/deployment/gce.md)
- [秘密情報の設定](../docs/deployment/secrets.md)

## 構成

```text
setup/
├── environments/        イメージのビルド・push用の設定値（dev.env / prod.env）
├── helm/                配備の唯一の経路
│   ├── koyorina/          Helmチャート（管理アプリ・生成・プレビュー・公開基盤・DB・入口）
│   ├── koyorina-values.*.yaml.example   環境ごとのvaluesの見本（オンプレ・GCE）
│   ├── koyorina-secrets.yaml.example    Secretの見本（kubectl applyで投入）
│   ├── pin.py             push済みdigestをチャートの既定値へ反映（make pin）
│   ├── preview-package-proxy.yaml  依存取得プロキシのSecretの見本
│   └── package.sh         チャートをgitタグ由来の版でパッケージ
├── node/                各ノードへ手で置くファイル
│   ├── seccomp/           Codex用Bubblewrapのseccompプロファイル
│   └── apparmor/          同AppArmorプロファイル（Debian系のみ）
├── publication/         公開基盤の追加・検証スクリプト
├── storage/             StorageClassの実PVC検証スクリプト
├── conventions/         生成規約の同期
└── gcp/terraform/       GCE、Cloud SQL、Artifact Registryなどの基盤
```

配備は`helm upgrade --install`（`make deploy`）だけで行います。チャートの外で、
次のものを前提として用意します。

| 前提 | 置き場・手順 |
|---|---|
| k3s（必要ならCilium） | [オンプレ手順の1-2・1-3](../docs/deployment/onprem-k3s.md)、[GCE手順の2](../docs/deployment/gce.md) |
| ノードのseccomp/AppArmorプロファイル | `setup/node/`を各ノードへ置く |
| StorageClass（local-path以外の場合） | [ストレージ構成](../docs/deployment/storage.md) |
| 入口（MetalLB・NGINX Gateway Fabric・cert-manager、またはTraefik） | チャートの`gateway`/`ingress`がこれを使う |
| Secret | `koyorina-secrets.yaml.example`をコピーして`kubectl apply --server-side` |
| 内部Registryのノード側Pull設定（公開基盤を使う場合） | [公開機能の配備手順](../docs/deployment/publication.md) |

DBマイグレーションと初期管理者の登録は、管理アプリPodのinitContainerが起動のたびに行います。
クラスタ内PostgreSQLは`postgresql.enabled: true`でチャートに含められます（GCEはCloud SQL）。

## アプリイメージのベース

標準の管理アプリ、生成エージェント、プレビューランタイム、公開アプリは
Alpineベースです。Pythonは`python:3.14-alpine`、Nodeは`node:24-alpine`を使います。
生成エージェントにはCodexと、Claude SDKの版に合わせたClaude CLIを導入します。
SDKを更新するときは`Dockerfile.agent`のClaude CLIも合わせて検証してください。

プレビューの依存キャッシュはlibcの種類・版も含めて判定し、Debianから切り替えた
初回はPythonとNodeの依存を導入し直します。公開済みアプリは再ビルド・再公開で
新しいベースに切り替わります。独自のネイティブ依存を追加する場合は、musl向けの
配布物があるか、必要なライブラリがイメージに含まれるか確認してください。

## 設定値の置き場

| 値 | 置き場 |
|---|---|
| ドメイン・ストレージ・ノード配置・入口・公開基盤など配備の設定 | Helmのvalues（`setup/helm/koyorina-values.<名前>.yaml`。コミットしない） |
| 3イメージのdigest | `setup/helm/koyorina/values.yaml`の`images.*.digest`（`make pin`が更新） |
| イメージのpush先・アプリ名 | `setup/environments/<環境>.env`（Makefileが読む。コミットしない） |
| DB接続URL・セッション鍵・OAuth・controller間トークン | Kubernetes Secret（`setup/helm/koyorina-secrets.yaml.example`） |
| 生成AIの接続方式・APIキー | 配備後に画面（システム設定 → 生成AIの設定） |

`setup/environments/<環境>.env`は、まず見本をコピーして作ります。

```sh
cp setup/environments/example.env setup/environments/dev.env
python3 setup/environments/load.py dev
```

valuesは、Chartの既定値（`setup/helm/koyorina/values.yaml`）との差分だけを書きます。
主なキーは次のとおりです。全体は`values.yaml`のコメントを参照してください。

| キー | 用途 |
|---|---|
| `domain` | 公開ドメイン。OAuthのOrigin、証明書、ヘルスチェックの名前。生成アプリは`*.domain`で配信するので、DNSは両方を向ける |
| `registry` / `imageTag` / `images.*.digest` | Koyorina本体のイメージ。`imageTag`（例: `v1.0.1`）を指定するとdigestより優先する |
| `gateway.*` / `ingress.*` | 公開の入口（オンプレはGateway、GCEはTraefik Ingress） |
| `postgresql.*` | クラスタ内PostgreSQL |
| `nodeSelector` / `agentToleration` / `serverNodeSelector` | 生成・プレビューと管理アプリの配置 |
| `storageClass` / `storageAccessMode` | `local-path`（RWO）やNFS/Ceph（RWX） |
| `apparmorProfile` | ノードへ読み込んだAppArmorプロファイル名（Debian系のみ） |
| `geminiApiBackend` / `vertexProject` / `vertexAuth` | 生成AIの既定の接続方式 |
| `preview.*` | プレビューPodのCPU・メモリと依存取得のプロキシ |
| `networkPolicyMode` | `legacy`、またはCilium導入後の`cilium` |
| `publication.*` | 生成アプリのビルド・公開基盤 |

値の展開結果は、クラスタへ接続せずに確認できます。

```sh
make helm-template VALUES=setup/helm/koyorina-values.onprem.yaml
make helm-lint VALUES=setup/helm/koyorina-values.onprem.yaml
```

再リリースでは既存DBを引き継がず、`backend/migrations/versions/0001_initial.py`が
現在のスキーマをまとめて作ります。既存DBを残す場合は、このスカッシュ済み履歴を
そのまま適用せず、別途データ移行計画を立ててください。

## よく使うコマンド

```sh
make build-push && make pin          # イメージを作ってdigestをチャートへ反映
make deploy VALUES=setup/helm/koyorina-values.onprem.yaml
make build-push TAG=v1.0.1           # digestの代わりにタグで配備する場合
make deploy VALUES=setup/helm/koyorina-values.onprem.yaml IMAGE_TAG=v1.0.1
kubectl -n koyorina logs deploy/koyorina -c migrate   # マイグレーションの結果
```

`make deploy`は、管理アプリ・生成controller・プレビューcontroller・公開基盤を
1つのHelmリリースとしてまとめて更新します。

## 公開基盤（生成アプリのビルド・公開）

既定は無効です。valuesの`publication.enabled: true`と、`appRegistryKind`・`appRegistryHost`で有効にします。
内部Registryを使う場合は`publication.internalRegistry.*`も指定します。以下は内部RegistryをHTTPで使う例です。

```yaml
appRegistryKind: private
appRegistryHost: registry.internal.example.com:30500
publication:
  enabled: true
  registryHttp: true            # HTTP＋パスワード認証。TLSならfalse
  buildkitImage: moby/buildkit@sha256:...   # resolve_images.py で解決
  helperImage: python@sha256:...
  kubernetesApiCidr: 192.0.2.11/32          # resolve_api_cidr.py で解決
  registryCidr: 192.0.2.40/32
  internalRegistry:
    enabled: true
    serviceType: LoadBalancer
    loadBalancerIP: 192.0.2.40
    loadBalancerClass: metallb.io/l2
    servicePort: 30500
    storageClass: local-path    # CephFSなら cephfs と accessMode: ReadWriteMany
    accessMode: ReadWriteOnce
    storageSize: 50Gi
```

`make deploy`の後に`setup/publication/configure.py`を実行し、Registryの認証用Secret、
サービス間認証鍵、Registry名のCoreDNSレコードを用意します。
各ノードの`/etc/rancher/k3s/registries.yaml`へのPull認証の追加は、チャートの外で行います。
手順の詳細と、Artifact Registryを使う場合の設定は[公開機能の配備手順](../docs/deployment/publication.md)にあります。

保存先は、管理者の「システム設定」→「生成アプリのイメージ保存先」で切り替えます。
内部Registryの接続先・ユーザー名・パスワード・HTTP使用も、同じ画面で設定できます。
接続先を空欄にすると、Helmのvaluesの`appRegistryHost`を使います。
Registry側の認証設定、ノードのDNS、RegistryサーバーのTLS、通信許可、PVCは、
Helmのvaluesとノード側の設定で管理します。
画面の「HTTPで接続する」は、接続テスト・公開時に全ノードのPull設定へ反映します（`registry-node`）。

## ストレージ

| 方式 | 用途 | valuesの指定 |
|---|---|---|
| `local-path` | 追加のストレージがない場合 | 既定。`nodeSelector`で生成・プレビューを1台へ固定 |
| NFS/Filestore | RWXで複数ノードに分散する場合 | csi-driver-nfsとStorageClassを先に作り、`storageClass`・`storageAccessMode: ReadWriteMany` |
| 既存StorageClass | Cephなどを別途用意済みの場合 | そのStorageClass名を指定 |

GCEでFilestoreを使うときは、Terraformの`enable_filestore = true`とvaluesを揃えます。
ストレージ方式は、初回構築前に決めてください。

## ネットワークとセキュリティ

新規にk3sを作る場合は、内蔵のFlannelを無効にしてCiliumとHubbleを導入できます
（[オンプレ手順の1-3](../docs/deployment/onprem-k3s.md)）。
既存のFlannelクラスタは、そのまま使えます。ネットワークポリシーやHubble監査の参考実装は
[`contrib/observability`](../contrib/observability/README.md)にあります。

生成ワーカーのCodex Bubblewrapには、専用のseccompプロファイルが必要です。内容と検証方法は
[node/seccomp/README.md](node/seccomp/README.md)を参照してください。

## GCE Terraformの主なパラメータ

`setup/gcp/terraform/terraform.tfvars.example`をコピーして設定します。実際の値は
`terraform.tfvars`にだけ書き、コミットしません。

stateを保存するGCSバケット名は`backend.hcl`へ設定し、次のコマンドで初期化します。

```sh
cd setup/gcp/terraform

cp backend.hcl.example backend.hcl

# backend.hclのbucketを実際に作成したGCSバケット名へ変更
terraform init -backend-config=backend.hcl
```

| パラメータ | 意味 |
|---|---|
| `project_id` | GCPプロジェクト（必須） |
| `region` / `zone` | リソースを置く場所 |
| `domain` | 公開ドメイン。Helmのvaluesの`domain`と一致させる |
| `server_machine_type` | k3sサーバと管理アプリのVMサイズ |
| `agent_machine_type` / `agent_count` | 生成・プレビュー用VMのサイズと台数 |
| `workspace_disk_gb` | 生成物とプレビューの作業領域 |
| `enable_filestore` | Filestoreを作りRWXにするか |
| `database_tier` / `database_high_availability` | Cloud SQLのサイズと冗長化 |
| `allowed_source_ranges` | LBへ接続できる送信元の制限 |
| `cloud_armor_waf_preview` | WAFを記録だけにする期間の設定 |

すべてのTerraform変数は[variables.tf](gcp/terraform/variables.tf)で確認できます。
費用や公開範囲を`terraform plan`で確認してから`apply`してください。
