# 秘密情報の扱い

APIキー、サービスアカウント鍵、DB接続URL、セッション鍵などの認証情報は
リポジトリへコミットしない。ドメイン、レジストリ、GCPプロジェクトIDは秘密では
ないが、環境固有の値なので公開用の設定ファイルには実値を残さない。

## 設定値を置く場所

| 値 | 設定・保存先 |
|---|---|
| ドメイン、レジストリ | Helmのvalues（`setup/helm/koyorina-values.*.yaml`）。イメージのpush先は`setup/environments/<環境>.env`にも書く |
| GCPプロジェクトID | GCEは`terraform.tfvars`とHelmのvaluesの`vertexProject`。オンプレでVertex AIを使う場合は配備後にGUIで設定する |
| DB接続URL、セッション鍵、Google OAuthクライアントID、初期管理者メール、controller間トークン | `setup/helm/koyorina-secrets.yaml.example`をコピーして値を埋め、`kubectl apply --server-side`で投入する |
| 生成AIのAPIキー | 配備後に「マスター管理 → システム設定 → 生成AIの設定」で登録する |
| Vertex AI認証 | GUIからWorkload Identity連携を設定する。長期のサービスアカウント鍵は不要 |
| `terraform.tfvars` | `terraform.tfvars.example`をコピーして作る。Git管理対象外 |

`koyorina-values.*.yaml`、`koyorina-secrets*.yaml`、`*.env`、`terraform.tfvars`は
[`.gitignore`](../../.gitignore)で除外している。公開前には`git status
--ignored`も確認し、フォルダ全体をZIPで公開しない。

## 生成AIのAPIキー

Gemini、Antigravity、OpenAI互換API、Claudeの設定はGUIから登録する。APIキーは
`TENANT_SECRET_KEY`で暗号化してPostgreSQLへ保存し、APIの応答や監査ログには値を
返さない。生成エージェントで必要なキーはcontrollerが専用のKubernetes Secretへ
同期し、PodへSecret参照として渡す。

`koyorina-gemini-api` Secret（キー`GEMINI_API_KEY`）は、GUI設定前からGemini
Developer APIを使う従来の環境変数経路でのみ使用する。通常の新規配備では設定せず、
GUIから登録する。

テナント別の生成AI設定も同じ暗号化鍵でDBへ保存する。Vertex AIを選んだ場合は
Workload Identity連携の識別情報だけを保存し、サービスアカウント鍵やアクセストークンは
保存しない。

## `TENANT_SECRET_KEY`

`TENANT_SECRET_KEY`を失うと、DBに保存済みのAPIキーを復号できなくなり、利用者による
再登録が必要になる。DBのバックアップと同じ期間、同じ鍵を保持する。

| 環境 | 正本と復旧方法 |
|---|---|
| GCE | Secret Managerの`koyorina-tenant-secret-key`に保存した値を正本とし、`koyorina-tenant-secrets` Secretへ同じ値を投入する |
| オンプレ | 初回配備時に運用者が生成して`koyorina-tenant-secrets` Secretへ投入する。DBを残してクラスタを作り直す場合に備え、安全な場所へバックアップする |

オンプレで値をバックアップ・復元するときは、画面やログへ値を貼らず、アクセス権を
限定した秘密管理基盤を使用する。

## Kubernetes Secret

HelmチャートはSecretを作らない。値をHelmのリリース履歴（`sh.helm.release.v1.*` Secret）へ
残さないためである。DB接続情報、セッション鍵、OAuth設定、controller間の認証トークンは、
運用者が[`setup/helm/koyorina-secrets.yaml.example`](../../setup/helm/koyorina-secrets.yaml.example)
をコピーして値を埋め、Secretごとに投入する。

```sh
kubectl apply --server-side -f setup/helm/koyorina-secrets.yaml
```

秘密を含むマニフェストへ、クライアント側の`kubectl apply`（`--server-side`なし）を使わない。
`kubectl.kubernetes.io/last-applied-configuration`アノテーションへ、投入内容が複製されるためである。
`--server-side`はこのアノテーションを残さない。`kubectl create`も使える。
投入に使ったファイルは、適用後に安全な場所へ移すか消す。
一度使い始めた値（特に`TENANT_SECRET_KEY`とcontroller間トークン）は、変えるときに両側をそろえる。
Secretを変えてもPodは自動で再起動しないため、`kubectl rollout restart`で再起動する。

Kubernetes Secretの値は暗号化ではなくbase64エンコードで保存される。Secretの参照権限、
etcdとバックアップの保護、`kubectl get secret -o yaml`を実行できる運用者の範囲を制限する。

## Vertex AI

標準構成はGUIから設定するWorkload Identity連携で、長期鍵をクラスタへ保存しない。
GCEの管理アプリは、GUI設定を保存するまでの環境既定としてノードのサービスアカウント
（ADC）を使用できる。

`koyorina-vertex` Secretへサービスアカウント鍵を入れる経路は、既存環境の互換用である。
新規構築ではWorkload Identity連携を使用する。以前の`koyorina-vertex-token`を定期更新する
`token-file`方式は廃止している。

## 漏洩した場合

秘密をコミット、ログ出力、画面共有してしまった場合は、ファイルやGit履歴から削除する
だけでは不十分である。該当するAPIキー、サービスアカウント鍵、セッション鍵、DB資格情報を
失効またはローテーションし、利用履歴を確認する。
