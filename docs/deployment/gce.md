# GCE への配備

GCPのリソース（VM・Cloud SQL・Artifact Registry・ロードバランサ）はTerraformで作る。
Koyorinaのワークロードは、Helmチャート [`setup/helm/koyorina`](../../setup/helm/koyorina) だけで配備する。
VMへのk3sの導入とノードの設定は、チャートの外で一度だけ手で行う。

作業端末には `gcloud`、`terraform`、`kubectl`、`helm`（v3.8以降）、`openssl` を用意する。

## 1. Terraform でGCPリソースを作る

```sh
cd setup/gcp/terraform
cp terraform.tfvars.example terraform.tfvars
cp backend.hcl.example backend.hcl
# project_id, domain を書き換える。Filestoreを使うなら enable_filestore = true
# backend.hclのbucketを、実際に作成するGCSバケット名へ書き換える

# state保存用バケットを初回だけ作成する
TFSTATE_BUCKET=your-unique-koyorina-tfstate-bucket
GCP_PROJECT=your-gcp-project-id
GCP_REGION=asia-northeast1
gcloud storage buckets create "gs://${TFSTATE_BUCKET}" \
  --project="${GCP_PROJECT}" --location="${GCP_REGION}" --uniform-bucket-level-access
gcloud storage buckets update "gs://${TFSTATE_BUCKET}" --versioning

terraform init -backend-config=backend.hcl
terraform plan -out=plan.tfplan   # 費用と公開範囲を確認する
terraform apply plan.tfplan
```

- DNSのAレコードを `entrance_ip` 出力の値へ向ける。`<domain>` と `*.<domain>` の両方が要る。
  `*.<domain>` は生成アプリ用で、プレビュー・公開版は管理画面と別オリジンのサブドメインで配信する。
- 証明書は、`dns_authorization_record` 出力のCNAMEを追加した後に発行される。

以後の手順では、次の出力値を使う。

```sh
terraform output -raw server_name            # 例: koyorina-server
terraform output -json agent_names           # 例: ["koyorina-agent-1"]
terraform output -raw server_internal_ip
terraform output -raw platform_registry
terraform output -raw apps_registry
```

## 2. VMへk3sを導入する（チャート外の前提）

VMには外部IPが無いため、IAP経由のSSHで入る。

```sh
gcloud compute ssh koyorina-server --zone=<zone> --project=<project> --tunnel-through-iap
```

### サーバ

```sh
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.37.0+k3s1 sh -s - server \
  --tls-san <domain> --node-label workload=koyorina-server --write-kubeconfig-mode 0600
sudo cat /var/lib/rancher/k3s/server/node-token   # agentの参加トークン
```

CiliumをCNIにする場合は、上の導入に `--flannel-backend=none --disable-network-policy` を加える。
そのうえで、[オンプレの手順1-3](onprem-k3s.md#1-3-cilium任意)と同じ `cilium install` を実行する。

### エージェント（各台）

```sh
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.37.0+k3s1 \
  K3S_URL=https://<server_internal_ip>:6443 K3S_TOKEN=<参加トークン> sh -s - agent \
  --node-label workload=koyorina-agent \
  --node-taint workload=koyorina-agent:NoSchedule
```

`publish_join_token = true` にした場合は、参加トークンをSecret Managerの
`<name>-k3s-join-token` から読んでよい。

### 作業領域のディスク（local-pathの場合、1台目のagentだけ）

`enable_filestore = false`（既定）では、1台目のagentに作業領域のディスクが付く。
これを初回だけフォーマットし、local-pathの保存先へマウントする。

```sh
DISK=/dev/disk/by-id/google-persistent-disk-1
sudo blkid "$DISK" || sudo mkfs.ext4 -m 0 -E lazy_itable_init=0,lazy_journal_init=0,discard "$DISK"
sudo install -d -m 0755 /var/lib/rancher/k3s/storage
echo "$DISK /var/lib/rancher/k3s/storage ext4 discard,defaults,nofail 0 2" | sudo tee -a /etc/fstab
sudo mount /var/lib/rancher/k3s/storage
```

Filestoreを使う場合は、この手順の代わりに[ストレージ構成](storage.md)のNFS手順でStorageClassを作る。
`filestore_ip` と `filestore_share` の出力値を使う。

### seccompプロファイル（全ノード）

既定のRocky LinuxにはAppArmorが無い。そのため、置くのはseccompプロファイルだけでよい。
リポジトリの `setup/node/seccomp/codex-bwrap-amd64-v2.json` を各VMへ転送し
（例: `gcloud compute scp --tunnel-through-iap`）、次の場所へ置く。

```sh
sudo install -d -m 0755 /var/lib/kubelet/seccomp/koyorina
sudo install -m 0644 codex-bwrap-amd64-v2.json /var/lib/kubelet/seccomp/koyorina/codex-bwrap-amd64-v2.json
```

### イメージ取得の認証

Artifact Registryのイメージは、ノードのサービスアカウントで取得する。
kubeletのイメージ認証プラグインを、k3sの `--image-credential-provider-bin-dir` と
`--image-credential-provider-config` で各ノードに設定する。プラグインはGoogle公式の
`auth-provider-gcp`、対象は `*.pkg.dev`。
設定できない場合は、取得用のimagePullSecretを手で作り、valuesの
`appImagePullSecret`・`generationImagePullSecret`・`previewImagePullSecret` で指定する。
その場合は、Secretの期限切れに注意する。

### 作業端末からkubectlで接続する

サーバの `/etc/rancher/k3s/k3s.yaml` を作業端末へ写す。そのうえで、IAP経由のポート転送で
APIへ接続する。

```sh
gcloud compute start-iap-tunnel koyorina-server 6443 --local-host-port=localhost:6443 \
  --zone=<zone> --project=<project> &
kubectl --kubeconfig ./k3s-gce.yaml get nodes
```

写した `k3s-gce.yaml` の `server:` は、`https://127.0.0.1:6443` のままでよい。

## 3. イメージをビルド・pushする

```sh
gcloud builds submit . --project=<project> --region=<region> --config=cloudbuild.yaml \
  --substitutions=_TAG=v0.1.0-alpha
```

- `_TAG` を省くと、ビルドIDがタグになる。手順4の `imageTag` と同じ値にする。
- 詳細は [`cloud-build.md`](./cloud-build.md) を参照。push先のリポジトリ名 `_REPOSITORY` は、
  Terraformが作ったArtifact Registryの名前（既定は `var.name` と同じ）と揃える。

## 4. valuesとSecretを用意する

```sh
cp setup/helm/koyorina-values.gce.yaml.example setup/helm/koyorina-values.gce.yaml
cp setup/helm/koyorina-secrets.yaml.example setup/helm/koyorina-secrets.yaml
chmod 600 setup/helm/koyorina-secrets.yaml
```

valuesは、ファイル内のコメントに沿って埋める。主な項目は次のとおり。

- `domain`
- `registry`（`platform_registry`）
- `imageTag`（手順3の `_TAG`）
- `serverNodeSelector`（`server_name`）
- `nodeSelector`（`agent_names` の1台目）
- `vertexProject`
- `appRegistryHost`（`apps_registry`）

Secretは次のように埋める。

- **`koyorina-runtime` の `DATABASE_URL`**: Terraformが作った接続URLを、Secret Managerから取り出して使う。末尾に `?sslmode=require` を付ける（平文接続にしない）。

  ```sh
  gcloud secrets versions access latest --project=<project> --secret=koyorina-database-url
  ```

- **`GOOGLE_OAUTH_CLIENT_ID` / `BOOTSTRAP_ADMIN_EMAIL`**: OAuthクライアントIDと初期管理者のメールアドレス。OAuthの承認済みJavaScript生成元には `https://<domain>` を登録する。
- **`koyorina-tenant-secrets` の `TENANT_SECRET_KEY`**: クラスタを作り直しても同じ値を使えるよう、Terraformが作った置き場 `koyorina-tenant-secret-key` にも保存しておく。

  ```sh
  openssl rand -hex 32 | gcloud secrets versions add koyorina-tenant-secret-key \
    --project=<project> --data-file=-
  gcloud secrets versions access latest --project=<project> --secret=koyorina-tenant-secret-key
  ```

- **`postgres-admin` / `forge-db-login`**: Cloud SQLでは使わない。ファイルから削除する。

## 5. 配備する

```sh
export KUBECONFIG=./k3s-gce.yaml
# 初回は、Secretを入れるnamespaceをHelmに作らせるため、Podの準備を待たずに終える。
make deploy VALUES=setup/helm/koyorina-values.gce.yaml DEPLOY_WAIT=
kubectl apply --server-side -f setup/helm/koyorina-secrets.yaml
```

2回目からの `make deploy` は、すべてのPodが準備できるまで待ち（既定10分）、
マイグレーションの失敗などで間に合わなければエラーで終わる。

初回は、Secretを適用するまでPodが待つ。管理アプリのPodは、起動前にinitContainer `migrate` で
Cloud SQLへマイグレーションを当て、初期管理者を登録する。

- Geminiを使うためのAPIキー、またはVertex AIの認証は、配備後に画面で設定する
  （マスター管理 → システム設定 → 生成AIの設定 → Gemini）。
  Vertex AIでは、Workload Identity連携を設定する。画面の「GCP側の設定手順」に、
  クラスタの発行元・公開鍵（jwks.json）とgcloudのコマンドが出る。
- 画面から登録したAPIキーは、`TENANT_SECRET_KEY` で暗号化してCloud SQLに保存する。
  この鍵を消したり入れ替えたりすると、保存済みのAPIキーは再登録が必要になる。

## 6. 確認

```sh
kubectl -n koyorina get pods -o wide
kubectl -n koyorina logs deploy/koyorina -c migrate
kubectl -n koyorina-codex get deployment,pod,svc,pvc -o wide
kubectl -n koyorina-preview get deployment,pod,svc,pvc -o wide
```

## 7. 公開を確認する

Traefik Ingressは、Helmチャートの一部として作られる（`koyorina-values.gce.yaml` の
`ingress.enabled: true`）。hostは `domain` から作られる。

サーバVMで:

```sh
curl -fsS -H 'Host: <domain>' http://<serverの内部IP>/healthz
```

- `{"status":"ok"}` が返れば、Traefikからアプリまで通っている。
- LBのヘルスチェックが `HEALTHY` になったら、公開ドメインのAレコードをLBのIPへ向ける。
- Certificate ManagerのDNS認証用CNAMEを登録し、証明書が `ACTIVE` になるのを待つ。

## 更新

```sh
gcloud builds submit . --config=cloudbuild.yaml --substitutions=_TAG=<新しいタグ> ...
# koyorina-values.gce.yaml の imageTag を新しいタグにする
make deploy VALUES=setup/helm/koyorina-values.gce.yaml
```

同じタグで押し直した中身は、Podを作り直したときに取得される（タグ指定では `imagePullPolicy: Always`）。
確実に固定したい場合は、`imageTag` を空にし、`images.*.digest` にdigestを書く。

## トラブルシューティング

**プレビュー実行中に `OOMKilled` になる、または初回ビルドが `Reached heap limit` で止まる。**
VM・コンテナ・Node.jsの3段のメモリ上限が関係する。

既定値は次のとおり。

- agent VM: `e2-standard-2`（2 vCPU・8 GiB）
- プレビューPod: memory requestが2Gi、limitが3Gi
- Node.jsの `--max-old-space-size`: 2048MiB

ヒープ以外の領域やPython側にもメモリが要るため、ヒープとコンテナ上限を同じ値にしない。
VM自体のメモリが足りない場合は、`terraform.tfvars` の `agent_machine_type` を上げてから
`terraform apply` を行う。

**`bwrap: Failed to make / slave: Permission denied`。**
ノードへのseccompプロファイルの配置漏れを疑う。Rocky Linuxなら、SELinuxのAVC拒否も疑う
（`dmesg | grep avc`）。
