#!/bin/sh
# 本番へ反映する。管理アプリ・プレビュー・生成の3か所へまとめて当てる。
#
# 1か所ずつ当てていると、必ずどこかが古いまま残る。実際、プレビューの
# コントローラだけ数版古いイメージで動き、直したはずの不具合が再現した。
#
# 使い方: setup/manifest/apply.sh [agentのイメージ]
#         ENV=prod setup/manifest/apply.sh [agentのイメージ]
#         ENV=gce [IMAGE_TAG=latest] setup/manifest/apply.sh   （DEPLOY_TARGET=gce の環境）
# agentを省略すると、いまクラスタに入っているものを引き継ぐ。
# ENVを省略するとdev。ドメインとイメージの置き場は setup/environments/ を見る。
# GCEでは、Artifact Registryの IMAGE_TAG（既定 latest）のイメージで配備し直して再起動する。
set -eu

cd "$(dirname "$0")/../.."

# 配備用Pythonはこのプロジェクトの環境を使う。呼び出し元で有効な
# 別プロジェクトのvenvは引き継がない（呼び出し元のシェルには影響しない）。
unset VIRTUAL_ENV

ENV="${ENV:-dev}"
# 当てる先はKUBE_CONTEXTで選ぶ。別の環境へ持っていくとき、ここを見落とすと
# 手元のクラスタへ本番の設定を当ててしまう。既定は開発。
KUBECTL="kubectl --context ${KUBE_CONTEXT:-default}"

# GCE（DEPLOY_TARGET=gce）は、手元のkubectlからAPIへ届かない（IAP経由のSSHだけ）。
# サーバVMへ入り、Ansible（roles/gce-deploy）が置いた配備スクリプトをそのまま呼び直す。
# イメージは imageTag だけを IMAGE_TAG（既定 latest）へ差し替えた values で当てる。
# 配備スクリプトが配備の瞬間にdigestへ解決するので、同じタグで押し直した中身にも追従する。
# Chartや配備スクリプト自体を変えたときは、platform.yml を流してサーバ側を更新すること
# （ここはサーバに置いてある版を使う）。
DEPLOY_TARGET="$(uv run python setup/environments/load.py "$ENV" | sed -n 's/^DEPLOY_TARGET=//p')"
if [ "${DEPLOY_TARGET:-onprem}" = gce ]; then
  PROJECT="$(uv run python setup/environments/load.py "$ENV" --value GCP_PROJECT)"
  ZONE="$(uv run python setup/environments/load.py "$ENV" --value GCE_ZONE)"
  SERVER="$(uv run python setup/environments/load.py "$ENV" --value SERVER_NODE)"
  APP_NAME="$(uv run python setup/environments/load.py "$ENV" --value APP_NAME)"
  IMAGE_TAG="${IMAGE_TAG:-latest}"
  case "$IMAGE_TAG" in
    *[!A-Za-z0-9._-]*|'') printf 'IMAGE_TAG が不正です: %s\n' "$IMAGE_TAG" >&2; exit 2 ;;
  esac
  printf 'env:     %s\ntarget:  gce\nproject: %s\nserver:  %s (%s)\ntag:     %s\n' \
    "$ENV" "$PROJECT" "$SERVER" "$ZONE" "$IMAGE_TAG"

  # sudoのsecure_pathには/usr/local/bin（k3s・helm）が無いため、PATHを明示する。
  gcloud compute ssh "$SERVER" --project "$PROJECT" --zone "$ZONE" --tunnel-through-iap \
    --command "sudo env PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin IMAGE_TAG=$IMAGE_TAG APP_NAME=$APP_NAME sh -s" <<'REMOTE'
set -eu
SETUP=/opt/koyorina-setup
KUBECTL="k3s kubectl"
VALUES="$(mktemp)"
RBAC="$(mktemp)"
trap 'rm -f "$VALUES" "$RBAC"' EXIT
PUBLICATION_DEPLOYMENT="$($KUBECTL -n "$APP_NAME-build" get deployment "$APP_NAME-publish-controller" --ignore-not-found -o name)"
if [ -n "$PUBLICATION_DEPLOYMENT" ]; then
  helm template "$APP_NAME" "$SETUP/helm/koyorina" --set publication.rbacOnly=true --show-only templates/publication.yaml > "$RBAC"
fi

# 元のvaluesは書き換えない。imageTagだけを差し替えた写しを当てる。
if grep -q '^imageTag:' "$SETUP/helm/koyorina-values.gce.yaml"; then
  sed "s/^imageTag:.*/imageTag: $IMAGE_TAG/" "$SETUP/helm/koyorina-values.gce.yaml" > "$VALUES"
else
  { cat "$SETUP/helm/koyorina-values.gce.yaml"; printf 'imageTag: %s\n' "$IMAGE_TAG"; } > "$VALUES"
fi

# 引数はroles/gce-deployと同じ。値はサーバのansible.env（group_varsから生成）が既定になる。
# 保存先は初回配備で確認済みなので --storage-verified を渡す（RWXでは使われない）。
python3 "$SETUP/gcp/k8s/deploy-app-gce.py" deploy --environment ansible --values "$VALUES"
python3 "$SETUP/gcp/k8s/deploy-generation-gce.py" deploy --environment ansible --values "$VALUES" --storage-verified
python3 "$SETUP/gcp/k8s/deploy-preview-gce.py" deploy --environment ansible --values "$VALUES" --storage-verified

# 公開基盤もオンプレの単独実行と同じく、管理アプリと同じイメージへ揃える。
APP="$($KUBECTL -n "$APP_NAME" get deployment "$APP_NAME" -o jsonpath='{.spec.template.spec.containers[0].image}')"
if [ -n "$PUBLICATION_DEPLOYMENT" ]; then
  $KUBECTL apply -f "$RBAC"
  $KUBECTL -n "$APP_NAME-build" set image "$PUBLICATION_DEPLOYMENT" "controller=$APP"
  $KUBECTL -n "$APP_NAME-build" rollout status "$PUBLICATION_DEPLOYMENT" --timeout=300s
fi
REGISTRY_NODE_DAEMONSET="$($KUBECTL -n "$APP_NAME-build" get daemonset registry-node --ignore-not-found -o name)"
if [ -n "$REGISTRY_NODE_DAEMONSET" ]; then
  $KUBECTL -n "$APP_NAME-build" set image "$REGISTRY_NODE_DAEMONSET" "registry-node=$APP"
  $KUBECTL -n "$APP_NAME-build" rollout status "$REGISTRY_NODE_DAEMONSET" --timeout=300s
fi

# digestが前と同じでもConfigMap・Secretの変更を拾わせるため、オンプレと同じく再起動する。
$KUBECTL -n "$APP_NAME" rollout restart "deployment/$APP_NAME"
$KUBECTL -n "$APP_NAME-preview" rollout restart "deployment/$APP_NAME-preview-controller"
$KUBECTL -n "$APP_NAME-codex" rollout restart "deployment/$APP_NAME-codex-controller"

$KUBECTL -n "$APP_NAME" rollout status "deploy/$APP_NAME" --timeout=300s
$KUBECTL -n "$APP_NAME-preview" rollout status "deploy/$APP_NAME-preview-controller" --timeout=300s
$KUBECTL -n "$APP_NAME-codex" rollout status "deploy/$APP_NAME-codex-controller" --timeout=300s
REMOTE
  exit 0
fi

# マニフェストはテンプレート。環境の値で埋めたものを当てる。
# 当てたものを残すため、消さずに名前を出す。何を当てたか後から確かめられる。
RENDERED="$(mktemp -d)"
uv run python setup/manifest/render.py --all --out "$RENDERED" --environment "$ENV" >/dev/null

REGISTRY="$(uv run python setup/environments/load.py "$ENV" --value REGISTRY)"
DOMAIN="$(uv run python setup/environments/load.py "$ENV" --value DOMAIN)"
APP_NAME="$(uv run python setup/environments/load.py "$ENV" --value APP_NAME)"
GEMINI_API_BACKEND="$(uv run python setup/environments/load.py "$ENV" --value GEMINI_API_BACKEND)"
APP="$(grep -m1 -o "$(printf '%s' "$REGISTRY" | sed 's/\./\\./g')/$(printf '%s' "$APP_NAME" | sed 's/\./\\./g')@sha256:[0-9a-f]\{64\}" \
  "$RENDERED/app.yaml")"
# agentもマニフェストが持つ。以前はクラスタにいま入っているものを引き継いでいたため、
# 何度当てても agent だけ古いままだった（引数を書かない限り更新されなかった）。
AGENT="${1:-$(grep -m1 -o "$(printf '%s' "$REGISTRY" | sed 's/\./\\./g')/$(printf '%s' "$APP_NAME" | sed 's/\./\\./g')-agent@sha256:[0-9a-f]\{64\}" \
  "$RENDERED/codex-controller.yaml")}"

printf 'env:     %s\ncontext: %s\ndomain:  %s\napp:     %s\nagent:   %s\nfiles:   %s\n' \
  "$ENV" "${KUBE_CONTEXT:-default}" "$DOMAIN" "$APP" "$AGENT" "$RENDERED"

# 当てるのはマニフェストに書いてあるdigest。pushしたあと make pin を忘れると、
# 前と同じイメージを当て直すだけで、成功したように見えて何も変わらない。
# 黙って進むと原因に気づけないので、違っていたらここで知らせる。
TAG="$(git rev-parse --short=12 HEAD 2>/dev/null || true)"
if [ -n "$TAG" ]; then
  PUSHED="$(docker buildx imagetools inspect "$REGISTRY/$APP_NAME:$TAG" \
    --format '{{.Manifest.Digest}}' 2>/dev/null || true)"
  case "$APP" in
    *"$PUSHED") ;;
    *) printf '\n注意: push済みの %s は %s です。\n      これを当てるなら make pin を実行してから、もう一度このスクリプトを動かしてください。\n\n' \
         "$TAG" "$PUSHED" ;;
  esac
fi

if [ "${PUBLICATION_MANAGED_BY_ANSIBLE:-}" != 1 ]; then
  PUBLICATION_DEPLOYMENT="$($KUBECTL -n "$APP_NAME-build" get deployment "$APP_NAME-publish-controller" --ignore-not-found -o name)"
  if [ -n "$PUBLICATION_DEPLOYMENT" ]; then
    helm template "$APP_NAME" "setup/helm/koyorina" --set publication.rbacOnly=true --show-only templates/publication.yaml > "$RENDERED/publication-rbac.yaml"
  fi
fi

# app.yamlにはpreview/codex namespaceのRoleもあるため、先に各namespaceと
# サービス間トークンを用意する。新規クラスタでも途中まで適用されない順序にする。
$KUBECTL apply -f "$RENDERED/namespace.yaml"

# configure-preview.py が preview.yaml を適用し、Controllerと管理アプリの
# サービス間トークンも同時に用意する。
uv run python setup/manifest/configure-preview.py --environment "$ENV"

# yamlなどの依存はプロジェクトの環境にある。素のpython3では動かない。
uv run python setup/manifest/configure-codex.py --app-image "$APP" --agent-image "$AGENT" \
  --environment "$ENV"

# Developer APIを使う場合は、codex namespaceを作った後、アプリを起動する前に
# APIキーを両namespaceへ保存する。未指定なら既存Secretをそのまま使う。
if [ -n "${GEMINI_API_KEY:-}" ]; then
  uv run python setup/manifest/configure-gemini-api-key.py --environment "$ENV"
elif [ "$GEMINI_API_BACKEND" = developer ] && \
     ! $KUBECTL -n "$APP_NAME" get secret "$APP_NAME-gemini-api" >/dev/null 2>&1; then
  # 配備は止めない。キーは画面（システム設定 → 生成AI設定 → Gemini）でも入れられる。
  printf '%s\n' '注意: Gemini API のキーが未登録です。配備後に画面（システム設定 → 生成AI設定 → Gemini）で設定してください。' >&2
fi

# 新しいアプリは新しいDB列を前提にする。先に切り替えると、ログイン直後の
# 一覧取得が500になり、画面に接続エラーが残る。毎回一意なJobで未適用分だけを
# 実行し、完了を確認してからDeploymentを更新する。
MIGRATION_JOB="$($KUBECTL create -f "$RENDERED/migrate.yaml" -o name)"
if ! $KUBECTL -n "$APP_NAME" wait --for=condition=complete "$MIGRATION_JOB" --timeout=180s; then
  $KUBECTL -n "$APP_NAME" logs "$MIGRATION_JOB" --all-containers=true || true
  printf '%s\n' 'DBマイグレーションに失敗したため、アプリの更新を中止しました。' >&2
  exit 1
fi

$KUBECTL apply -f "$RENDERED/app.yaml"

# Ansibleはこの後に公開基盤を再構成する。前回の保存先指定が不正でも
# 管理アプリを先に起動できるよう、一時的に保存先未設定へ戻す。
# 公開コントローラーとregistry-nodeの更新・起動確認も後続ロールが行う。
if [ "${PUBLICATION_MANAGED_BY_ANSIBLE:-}" = 1 ]; then
  $KUBECTL -n "$APP_NAME" set env "deployment/$APP_NAME" \
    APP_REGISTRY_KIND=unconfigured APP_REGISTRY_HOST=
else
  # 単独実行時は既存の公開基盤も管理アプリと同じ版に揃える。
  if [ -n "$PUBLICATION_DEPLOYMENT" ]; then
    $KUBECTL apply -f "$RENDERED/publication-rbac.yaml"
    $KUBECTL -n "$APP_NAME-build" set image "$PUBLICATION_DEPLOYMENT" "controller=$APP"
    $KUBECTL -n "$APP_NAME-build" rollout status "$PUBLICATION_DEPLOYMENT" --timeout=300s
  fi

  REGISTRY_NODE_DAEMONSET="$($KUBECTL -n "$APP_NAME-build" get daemonset registry-node --ignore-not-found -o name)"
  if [ -n "$REGISTRY_NODE_DAEMONSET" ]; then
    $KUBECTL -n "$APP_NAME-build" set image "$REGISTRY_NODE_DAEMONSET" "registry-node=$APP"
    $KUBECTL -n "$APP_NAME-build" rollout status "$REGISTRY_NODE_DAEMONSET" --timeout=300s
  fi
fi

# ConfigMapやSecretの内容だけが変わってもDeploymentのPod templateは変わらないため、
# 既存Podは古い環境変数を持ったままになる。3つの常駐Deploymentを明示的に再起動し、
# 過去の起動失敗で残ったProgressDeadlineExceededも新しい世代へ更新する。
$KUBECTL -n "$APP_NAME" rollout restart "deployment/$APP_NAME"
$KUBECTL -n "$APP_NAME-preview" rollout restart "deployment/$APP_NAME-preview-controller"
$KUBECTL -n "$APP_NAME-codex" rollout restart "deployment/$APP_NAME-codex-controller"

$KUBECTL -n "$APP_NAME" rollout status "deploy/$APP_NAME" --timeout=300s
$KUBECTL -n "$APP_NAME-preview" rollout status "deploy/$APP_NAME-preview-controller" --timeout=300s
$KUBECTL -n "$APP_NAME-codex" rollout status "deploy/$APP_NAME-codex-controller" --timeout=300s
