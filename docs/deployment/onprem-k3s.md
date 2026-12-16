# オンプレミスサーバ k3s への配備

Koyorinaのワークロードは、Helmチャート [`setup/helm/koyorina`](../../setup/helm/koyorina) だけで配備する。
k3s・ストレージ・入口（Gateway）など、クラスタ側の基盤はチャートに含めない。
基盤は「1. クラスタを用意する」の手順で先に用意しておく。

3台程度のマシン（サーバ1台 + エージェント数台）を想定する。OSは Ubuntu 等の
Debian系、または Rocky Linux 等のRHEL系。RHEL系にはAppArmorが無いため、AppArmorの
設定は飛ばし、valuesの `apparmorProfile` も空のままにする。

作業端末（ローカルPC）には `kubectl`、`helm`（v3.8以降）、`docker buildx`、`openssl` を用意する。

## 1. クラスタを用意する（チャート外の前提）

### 1-1. OSパッケージ

全ノードに `curl` を入れる。NFSを使う場合は `nfs-common`（Debian系）または
`nfs-utils`（RHEL系）も入れる。さらに、NFSv3のロックに必要な `rpc-statd` を常駐させる。
これを省くと、NFSのPVCが `rpc.statd is not running` で失敗する。

```sh
# Debian系の例
sudo apt-get install -y curl nfs-common apparmor-utils
sudo ln -sf /usr/lib/systemd/system/rpc-statd.service \
  /etc/systemd/system/multi-user.target.wants/rpc-statd.service
sudo systemctl start rpc-statd
```

### 1-2. k3s

k3sの公式手順で導入する。CNIにCiliumを使う場合は、サーバの導入時に内蔵Flannelと
ネットワークポリシー制御を無効にしておく。

```sh
# サーバ（例: k3s-server-1）
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.37.0+k3s1 sh -s - server \
  --tls-san koyorina.example.com \
  --flannel-backend=none --disable-network-policy \
  --node-label workload=koyorina-server \
  --write-kubeconfig-mode 0600
sudo cat /var/lib/rancher/k3s/server/node-token   # agentの参加トークン

# エージェント（各台）
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.37.0+k3s1 \
  K3S_URL=https://192.0.2.11:6443 K3S_TOKEN=<参加トークン> sh -s - agent \
  --node-label workload=koyorina-agent
```

作業端末へ `/etc/rancher/k3s/k3s.yaml` を写す。`server:` の `127.0.0.1` はサーバのIPに
書き換えてから、`kubectl get nodes` で全ノードがReadyであることを確かめる。

agentノードを生成・プレビュー専用にしたい場合は、`--node-taint workload=koyorina-agent:NoSchedule`
も付ける。その場合は、valuesで `agentToleration: true` にする。

### 1-3. Cilium（任意）

Flannelを無効にした場合は、Cilium CLIでCiliumとHubbleを導入する。

```sh
cilium install --version 1.20.2 \
  --set kubeProxyReplacement=false --set operator.replicas=1 \
  --set hubble.enabled=true --set hubble.relay.enabled=true --set hubble.ui.enabled=true \
  --set k8sServiceHost=192.0.2.11 --set k8sServicePort=6443
cilium status --wait
```

既存のFlannelクラスタをそのまま使う場合は、何もしなくてよい。
生成Pod向けの通信監査（Hubbleの出力・Collector・画面用reader）は、
[`contrib/observability`](../../contrib/observability/README.md) の手順で別に設定する。

### 1-4. seccomp・AppArmorプロファイル（全ノード）

生成ワーカーのCodex Bubblewrapは、専用のseccompプロファイルをノード上のファイルとして
参照する。生成・プレビューPodが載りうる全ノードへ置く。

```sh
sudo install -d -m 0755 /var/lib/kubelet/seccomp/koyorina
sudo install -m 0644 setup/node/seccomp/codex-bwrap-amd64-v2.json \
  /var/lib/kubelet/seccomp/koyorina/codex-bwrap-amd64-v2.json
```

Debian系（AppArmorあり）では、mountを許すプロファイルも読み込む。
読み込んだ場合は、valuesで `apparmorProfile: koyorina-codex-bwrap` を指定する。

```sh
sudo install -m 0644 setup/node/apparmor/koyorina-codex-bwrap /etc/apparmor.d/koyorina-codex-bwrap
sudo apparmor_parser -r -W /etc/apparmor.d/koyorina-codex-bwrap
```

プロファイルの内容と検証方法は [`setup/node/seccomp/README.md`](../../setup/node/seccomp/README.md) にある。
ノードを追加したときも、同じファイルを置く。

### 1-5. ストレージ

既定は、k3s内蔵の `local-path`（ノード固定のRWO）。この場合は追加の作業は不要。
NFSやCephでRWXを使う場合は、[ストレージ構成](storage.md)の手順でStorageClassを用意する。

### 1-6. 公開の入口

既定の構成では、MetalLB・NGINX Gateway Fabric・cert-manager（DNS-01のClusterIssuer）を
導入しておき、valuesの `gateway` で入口を作る。
DNSは `<domain>` と `*.<domain>` の両方を、MetalLBで割り当てるIPへ向ける。
生成アプリは `*.<domain>` で配信する。
k3s同梱のTraefikで受ける場合は、代わりに `ingress.enabled: true` を使う。

## 2. イメージをビルド・pushする

```sh
cp setup/environments/example.env setup/environments/dev.env
# dev.env の REGISTRY を実際の値に書き換える

make build-push
make pin    # push済みのdigestを setup/helm/koyorina/values.yaml へ反映する
```

## 3. valuesとSecretを用意する

```sh
cp setup/helm/koyorina-values.onprem.yaml.example setup/helm/koyorina-values.onprem.yaml
cp setup/helm/koyorina-secrets.yaml.example setup/helm/koyorina-secrets.yaml
chmod 600 setup/helm/koyorina-secrets.yaml
```

`koyorina-values.onprem.yaml` には、Chartの既定値との差分だけを書く。主な項目は次のとおり。

| キー | 設定内容 |
|---|---|
| `domain` | 公開するドメイン。例: `koyorina.example.com` |
| `registry` | 手順2でpushしたレジストリ |
| `imageTag` | 共通タグで配備する場合のタグ。空なら `make pin` のdigestを使う |
| `gateway.loadBalancerIP` | MetalLBから割り当てる未使用IP |
| `postgresql.enabled` | クラスタ内PostgreSQLを使う場合は `true` |
| `nodeSelector` | local-pathの場合、生成・プレビューを置くagentノード（`kubernetes.io/hostname`） |
| `storageClass` / `storageAccessMode` | 作業領域のStorageClassとアクセス方式 |
| `apparmorProfile` | 手順1-4でAppArmorプロファイルを読み込んだ場合だけ `koyorina-codex-bwrap` |

`koyorina-secrets.yaml` は、ファイル冒頭の説明に従って値を埋める。必須の値は次のとおり。

- DBの接続URL
- セッション鍵
- Google OAuthクライアントID
- 初期管理者のメールアドレス
- controller間のトークン

Geminiの接続方式・APIキー・Vertex AIのプロジェクトは、配備後に画面で設定する
（マスター管理 → システム設定 → 生成AIの設定 → Gemini）。

## 4. 配備する

```sh
# 初回は、Secretを入れるnamespaceをHelmに作らせるため、Podの準備を待たずに終える。
make deploy VALUES=setup/helm/koyorina-values.onprem.yaml DEPLOY_WAIT=
# 同じこと: helm upgrade --install koyorina setup/helm/koyorina \
#   --namespace koyorina --create-namespace -f setup/helm/koyorina-values.onprem.yaml

kubectl apply --server-side -f setup/helm/koyorina-secrets.yaml
```

初回は、Secretを適用するまでPodが `CreateContainerConfigError` で待つ。適用後は自動で起動する。
2回目からの `make deploy` は、すべてのPodが準備できるまで待つ（[更新](#更新)）。
管理アプリのPodは、起動前にinitContainer `migrate` でDBマイグレーションを当て、初期管理者を登録する。
PostgreSQLの起動が済むまでは、5秒おきに再試行する。
`koyorina-secrets.yaml` は、適用後に安全な場所へ移すか消す。

## 5. 確認する

```sh
kubectl -n koyorina get pods
kubectl -n koyorina logs deploy/koyorina -c migrate    # migration: OK と初期管理者の登録
kubectl -n koyorina-codex get pods
kubectl -n koyorina-preview get pods

curl -sI https://<domain>/healthz
```

## 更新

```sh
make build-push && make pin
make deploy VALUES=setup/helm/koyorina-values.onprem.yaml
```

digestの代わりに、バージョンのタグで配備することもできる。
3イメージに同じタグを付けてpushし、`IMAGE_TAG` で渡す（valuesの `imageTag: v1.0.1` でもよい）。

```sh
make build-push TAG=v1.0.1
make deploy VALUES=setup/helm/koyorina-values.onprem.yaml IMAGE_TAG=v1.0.1
```

タグは版ごとに新しく付け、同じタグを上書きpushしない。生成・プレビューのPodは、
イメージ名が変わったときだけ新しい版へ入れ替わる。上書きすると、古い中身のまま残る。

Chartが、管理アプリ・生成controller・プレビューcontrollerを1つのリリースとしてまとめて更新する。
マイグレーションは、新しい管理アプリPodの起動前に流れる。失敗した場合は新しいPodが起動せず、
旧Podが動き続ける。原因は `kubectl -n koyorina logs <新しいPod> -c migrate` で確認する。

`make deploy` は `--wait` で、すべてのPodが準備できるまで待つ（既定10分、`DEPLOY_TIMEOUT=15m` で変更）。
マイグレーションの失敗などで間に合わなければ、エラーで終わり、リリースは `failed` になる。
`helm rollback` はDBのスキーマを戻さないので、原因を直して `make deploy` をやり直す。

Secretだけを変えた場合は、Podが自動では再起動しない。
`kubectl -n koyorina rollout restart deployment/koyorina` などで再起動する。

## 旧配備（Ansible・kubectl apply）からの移行

以前の手順（Ansible、または生マニフェストの `kubectl apply`）で動いているクラスタは、
リソースがHelmの管理下にない。そのまま `make deploy` を実行すると、所有情報の無い既存リソースを
Helmが上書きしないため失敗する。次の順で取り込む。データ・PVC・Secretはそのまま引き継がれる。

1. valuesを作る。稼働中の設定と食い違わないよう、ConfigMapやDeploymentの環境変数と突き合わせる。
   特にクラスタ内PostgreSQLは、`postgresql.storageClass` を稼働中のPVCと同じにする。
   StatefulSetのPVCテンプレートは、あとから変更できない。
   必要なSecret（[3.](#3-valuesとsecretを用意する)）が既にそろっていれば、作り直さなくてよい。

2. 差分を確認する（サーバ側のドライランで、何も変更しない）。

   ```sh
   helm template koyorina setup/helm/koyorina -n koyorina -f setup/helm/koyorina-values.onprem.yaml > /tmp/koyorina-rendered.yaml
   kubectl diff -f /tmp/koyorina-rendered.yaml
   ```

3. 既存リソースにHelmの所有情報を付ける。変わるのはラベルとアノテーションだけで、Podは再起動しない。
   まだ無いリソースは `NotFound` と表示されるが、そのまま続けてよい（`make deploy` が作る）。

   ```sh
   kubectl label -f /tmp/koyorina-rendered.yaml --overwrite app.kubernetes.io/managed-by=Helm
   kubectl annotate -f /tmp/koyorina-rendered.yaml --overwrite \
     meta.helm.sh/release-name=koyorina meta.helm.sh/release-namespace=koyorina
   ```

4. 初回だけ `--force-conflicts` を付けて配備する。Helm 4 はサーバ側適用を使うため、
   以前の `kubectl apply` が持つ項目の所有と衝突する。このオプションで、所有をHelmへ移す。
   2回目以降の `make deploy` には不要。

   ```sh
   helm upgrade --install koyorina setup/helm/koyorina --namespace koyorina \
     -f setup/helm/koyorina-values.onprem.yaml --force-conflicts
   ```

   付けずに実行すると、`conflict with "kubectl-client-side-apply"` で止まる。止まるまでに一部のリソース
   （管理アプリのDeploymentなど）は更新されていることがあるが、上のコマンドで再実行すれば揃う。

5. [5.](#5-確認する) の手順で確認する。旧手順のマイグレーションJob（`koyorina-migrate-*`）や、
   valuesで無効にした機能のリソース（例: 内部Registry）はリリースの外に残る。不要なら手で削除する。
