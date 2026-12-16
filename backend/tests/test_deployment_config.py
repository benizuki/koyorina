import importlib.util
from pathlib import Path
import re
import subprocess
import yaml

from backend.tests.chart import find, render

ROOT = Path(__file__).resolve().parents[2]
CHART_VALUES = yaml.safe_load((ROOT / "setup/helm/koyorina/values.yaml").read_text())


def test_agent_settings_live_in_the_chart_not_only_in_the_cluster():
    """設定はチャートが持つ。適用のたびにVertexの設定が消えると、Gemini経路が落ちる。"""
    configmap = find(render(), "ConfigMap", "koyorina-codex-controller")
    assert configmap["data"]["CONTROLLER_VERTEX_PROJECT"] == CHART_VALUES["vertexProject"]
    assert configmap["data"]["CONTROLLER_VERTEX_LOCATION"] == "global"
    assert configmap["data"]["CONTROLLER_GEMINI_API_BACKEND"] == CHART_VALUES["geminiApiBackend"]
    # envFromのConfigMapだけが変わった場合も、常駐Podへ新しい値を取り込む。
    for name in ("koyorina", "koyorina-codex-controller"):
        deployment = find(render(), "Deployment", name)
        assert "koyorina/config-sha256" in deployment["spec"]["template"]["metadata"]["annotations"]
    changed = find(render((("vertexProject", "another-project"),)), "Deployment", "koyorina-codex-controller")
    assert (changed["spec"]["template"]["metadata"]["annotations"]
            != find(render(), "Deployment", "koyorina-codex-controller")["spec"]["template"]["metadata"]["annotations"])


def test_codex_preflight_checks_run_only_against_a_cluster():
    """監査CAやCiliumポリシーが無いまま入れると、生成Podが動かない。

    確認はクラスタへ接続しているとき（helm upgrade/install）だけ行う。
    helm template（接続なし）では飛ばし、描画だけは通す。
    """
    template = (ROOT / "setup/helm/koyorina/templates/codex-controller-configmap.yaml").read_text()
    assert '(lookup "v1" "Namespace" "" "kube-system")' in template
    assert "監査CA ConfigMap" in template
    for name in ("generation-agent-audited-egress", "codex-auth-audited-egress"):
        assert name in template
    render((("networkPolicyMode", "cilium"), ("auditCaConfigMap", "audit-ca")))


def test_the_agent_image_is_pinned_in_the_chart_too():
    """agentはチャートに書いてある値で当てる。

    以前はクラスタにいま入っているものを引き継いでいたため、引数を書かない限り
    agentだけ何度applyしても更新されなかった。エラーは出ず、古い版が動き続ける。
    """
    configmap = find(render(), "ConfigMap", "koyorina-codex-controller")
    assert re.fullmatch(r"[^\s]+/koyorina-agent@sha256:[0-9a-f]{64}",
                        configmap["data"]["CONTROLLER_AGENT_IMAGE"])
    # 差し替えは本体と同じ道具で行う。
    assert "$(APP_NAME)-agent" in (ROOT / "Makefile").read_text()


def test_documents_point_only_to_the_helm_deployment():
    """削除した配備経路（Ansible・生マニフェスト・GCE専用スクリプト）へ案内しない。"""
    removed = ("setup/ansible", "setup/manifest", "setup/gcp/k8s", "apply.sh",
               "ansible-playbook", "bootstrap-gce", "deploy-app-gce")
    documents = (ROOT / "setup/README.md", ROOT / "README.md", ROOT / "docker/README.md",
                 *(ROOT / "docs").rglob("*.md"), *(ROOT / "contrib").rglob("*.md"))
    for document in documents:
        text = document.read_text()
        for word in removed:
            assert word not in text, (document, word)
    procedure = (ROOT / "docs/deployment/onprem-k3s.md").read_text()
    assert "make deploy" in procedure and "kubectl apply --server-side" in procedure


def test_pushing_without_repinning_is_called_out():
    """digestを差し替えないまま当てると、成功したように見えて何も変わらない。

    黙って通ると原因に辿り着けないので、道具と注意書きの両方を用意しておく。
    """
    assert (ROOT / "setup/helm/pin.py").is_file()
    makefile = (ROOT / "Makefile").read_text()
    assert "\npin:" in makefile and "setup/helm/pin.py" in makefile
    assert "\ndeploy:" in makefile and "helm upgrade --install" in makefile
    # 注意書きは make help（配備の流れの説明）に置く。
    assert "make build-push && make pin && make deploy" in makefile


def test_preview_runtime_installs_google_requests_transport_for_every_app():
    """生成物の依存一覧に漏れがあっても、標準のGoogle認証は起動できる。"""
    path = ROOT / "docker/preview-runtime/entrypoint.sh"
    script = path.read_text()
    subprocess.run(["sh", "-n", str(path)], check=True)
    standard = script.index('"google-auth[requests]"')
    # 生成アプリはuvプロジェクト。依存は pyproject.toml から入れる。
    generated = script.index("uv pip install --quiet -r pyproject.toml")
    assert standard < generated
    # 以前の規約で作られたアプリ（pyproject.toml が無い）も起動できる。
    assert script.index("uv pip install --quiet -r backend/requirements.txt") > generated
    # 既存PVCの古いvenvも一度だけ作り直し、修正済み依存を確実に反映する。
    assert "preview-python-v4" in script


def test_preview_health_check_does_not_create_a_false_root_404_log():
    """画面の入口と生存確認をAPI専用バックエンドへ投げず、偽の404を残さない。"""
    source = (ROOT / "docker/preview-runtime/front.py").read_text()
    assert "asyncio.open_connection" in source
    assert 'UPSTREAM + "/"' not in source
    assert 'index.is_file() and frontend_path' in source
    assert 'not (DIST / "index.html").is_file()' in source


def test_preview_finishes_the_first_frontend_build_before_starting_servers():
    script = (ROOT / "docker/preview-runtime/entrypoint.sh").read_text()
    initial = script.index('node_modules/.bin/vite build --base')
    backend = script.index('uvicorn "$APP"')
    frontend = script.index('uvicorn front:app')
    assert initial < backend < frontend


def test_setup_folder_holds_everything_we_deploy():
    """配備に要るものはsetup配下にまとめる。散らばると、当て忘れが起きる。

    配備の経路はHelmチャートだけ。ノードへ置くプロファイルは setup/node に置く。
    """
    for path in ("setup/README.md", "setup/helm/koyorina/Chart.yaml",
                 "setup/helm/koyorina/values.yaml", "setup/helm/pin.py",
                 "setup/helm/koyorina-secrets.yaml.example",
                 "setup/helm/koyorina-values.onprem.yaml.example",
                 "setup/helm/koyorina-values.gce.yaml.example",
                 "setup/node/seccomp/codex-bwrap-amd64-v2.json",
                 "setup/gcp/terraform/main.tf", "setup/gcp/terraform/cluster.tf"):
        assert (ROOT / path).is_file(), path
    for path in ("deploy", "setup/gcp/terraform/startup", "setup/manifest", "setup/gcp/k8s"):
        assert not (ROOT / path).exists(), path
    # setup/ansible は運用者の手元の設定（Git管理外）だけが残りうる。履歴には入れない。
    tracked = subprocess.run(["git", "ls-files", "setup/ansible"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout
    assert tracked == ""


def test_the_app_reads_the_cluster_but_cannot_change_it():
    """状態表示のために与えるのは読み取りだけ。作成・削除を与えない。"""
    documents = render()
    roles = [d for d in documents if d["kind"] == "Role" and d["metadata"]["name"] == "koyorina-viewer"]
    assert roles, "読み取り用のRoleが無い"
    assert any(any("pods/log" in rule["resources"] for rule in role["rules"]) for role in roles)
    for role in roles:
        for rule in role["rules"]:
            if rule["resources"] == ["serviceaccounts/token"]:
                # 例外は1つだけ：WIFのために、自分自身のトークンを audience 付きで発行する。
                # 相手は名前で自分に限る。ほかのServiceAccountのトークンは作れない。
                assert rule["verbs"] == ["create"] and rule["resourceNames"] == ["koyorina-viewer"], rule
                continue
            assert set(rule["verbs"]) <= {"get", "list"}, rule
    deployment = find(documents, "Deployment", "koyorina", "koyorina")
    assert deployment["spec"]["template"]["spec"]["serviceAccountName"] == "koyorina-viewer"


def test_generated_application_images_stay_inside_the_cluster():
    """クラスタ内レジストリは外へ出さない。"""
    from backend.tests.chart import PUBLICATION
    documents = render(PUBLICATION)
    policy = find(documents, "NetworkPolicy", "registry-no-egress", "koyorina-registry")
    assert policy["spec"]["podSelector"] == {}
    assert "Egress" in policy["spec"]["policyTypes"]
    assert not policy["spec"].get("egress")  # 外へは出さない


def test_application_image_registry_is_configurable():
    """イメージの置き場は設定で選ぶ。本番はArtifact Registryで脆弱性検査を付ける。"""
    from backend.domain import app_images
    gce = yaml.safe_load((ROOT / "setup/helm/koyorina-values.gce.yaml.example").read_text())
    assert gce["appRegistryKind"] == "artifact"
    app_images.validate("artifact", gce["appRegistryHost"])
    assert app_images.describe("artifact", gce["appRegistryHost"], scanning_enabled=True)["vulnerability_scanning"] is True
    config = find(render(files=("setup/helm/koyorina-values.gce.yaml.example",)), "ConfigMap", "koyorina-config")
    assert config["data"]["APP_REGISTRY_KIND"] == "artifact"
    assert config["data"]["APP_REGISTRY_HOST"] == gce["appRegistryHost"]

    # オンプレは初期状態では未設定。内部Registryを選ぶと公開基盤の値が反映される。
    onprem = find(render(files=("setup/helm/koyorina-values.onprem.yaml.example",)), "ConfigMap", "koyorina-config")
    assert onprem["data"]["APP_REGISTRY_KIND"] == "unconfigured"
    assert onprem["data"]["APP_REGISTRY_HOST"] == ""
    private = yaml.safe_load((ROOT / "setup/publication/values.private.example.yaml").read_text())
    assert private["appRegistryKind"] == "private"
    app_images.validate("private", private["appRegistryHost"])

    # 生成アプリのイメージ置き場と、本体の置き場を取り違えない。
    terraform = (ROOT / "setup/gcp/terraform/registry.tf").read_text()
    assert "containerscanning" in (ROOT / "setup/gcp/terraform/main.tf").read_text()
    assert "koyorina-builder" not in terraform  # 名前は var.name から組み立てる
    # Push側は古いビルドのイメージも消す（保持ルールは公開コントローラーが決める）。
    assert 'role       = "roles/artifactregistry.repoAdmin"' in terraform
    assert 'tag_state  = "UNTAGGED"' in terraform


def test_production_database_is_managed_and_not_reachable_from_outside():
    """本番のDBはCloud SQL。公開IPを持たせず、バックアップと復旧を効かせる。"""
    database = (ROOT / "setup/gcp/terraform/database.tf").read_text()
    assert "ipv4_enabled                                  = false" in database
    assert "deletion_protection = true" in database
    assert "point_in_time_recovery_enabled = true" in database
    assert 'ssl_mode                                      = "ENCRYPTED_ONLY"' in database
    # 接続URLはSecret Managerへ入れる。マニフェストにも出力にも平文を置かない。
    assert "google_secret_manager_secret" in database
    outputs = (ROOT / "setup/gcp/terraform/outputs.tf").read_text()
    assert "random_password" not in outputs and "secret_data" not in outputs


def test_generation_nodes_get_the_reviewed_seccomp_profile():
    """生成ノードには、手元で検証したものと同じプロファイルを置く。

    kubeletはノードのファイルしか読まない。配置はチャートの外の手作業で、
    手順書がそのファイルと置き場所を正しく指していることを、ここで縛る。
    """
    cluster = (ROOT / "setup/gcp/terraform/cluster.tf").read_text()
    assert "startup-script" not in cluster
    from backend.worker.controller import AGENT_SECCOMP_PROFILE
    profile = AGENT_SECCOMP_PROFILE.split("/", 1)[1]
    assert (ROOT / "setup/node/seccomp" / profile).is_file()
    for document in ("docs/deployment/onprem-k3s.md", "docs/deployment/gce.md"):
        text = (ROOT / document).read_text()
        assert "/var/lib/kubelet/seccomp/koyorina" in text, document
        assert "setup/node/seccomp" in text, document
    assert "setup/node/apparmor" in (ROOT / "docs/deployment/onprem-k3s.md").read_text()


def test_agent_uses_codex_no_proc_fallback_for_restricted_pods():
    """restricted Podではprocだけ省略し、他のbwrap隔離は維持する。"""
    wrapper = (ROOT / "docker/agent/codex-bwrap-no-proc").read_text()
    dockerfile = (ROOT / "docker/agent/Dockerfile").read_text()
    assert 'os.execv("/usr/bin/bwrap"' in wrapper
    assert 'args[index] == "--proc"' in wrapper
    # python:*-slim のPythonは /usr/local/bin にだけある。/usr/bin/python3 を指すと
    # 入口そのものが起動できず（no such file or directory）、Codexの閉じ込めが全滅する。
    assert "FROM python:" in dockerfile and wrapper.startswith("#!/usr/local/bin/python3\n")
    assert "COPY docker/agent/codex-bwrap-no-proc /usr/local/bin/bwrap" in dockerfile
    assert "chmod 0555 /usr/local/bin/bwrap" in dockerfile


def test_no_virtual_machine_is_reachable_from_the_internet():
    """入口はロードバランサだけ。VMに外部IPを付けず、直接の口も開けない。"""
    terraform = (ROOT / "setup/gcp/terraform/cluster.tf").read_text()
    assert "access_config" not in terraform
    # LBの通り道とヘルスチェック、保守用のIAPだけを通す。
    assert 'source_ranges = [var.proxy_subnet_cidr, "35.191.0.0/16", "130.211.0.0/22"]' in terraform
    assert 'source_ranges = ["35.235.240.0/20"]' in terraform


def test_the_load_balancer_is_protected_and_terminates_tls():
    """守りはLBの手前で効かせる。平文(80番)は受けない(リダイレクトも持たない。管理を
    減らすため、意図的にport 80のリスナー自体を持たない設計にした)。"""
    balancer = (ROOT / "setup/gcp/terraform/loadbalancer.tf").read_text()
    assert "google_compute_region_target_https_proxy" in balancer
    assert "google_compute_forwarding_rule" in balancer
    assert '"80"' not in balancer
    assert "security_policy = var.cloud_armor_enabled" in balancer
    # 証明書は取得も更新も任せる。手で入れ替える運用にしない。
    assert "google_certificate_manager_certificate" in balancer

    armor = (ROOT / "setup/gcp/terraform/cloud-armor.tf").read_text()
    # ヘルスチェックは国の制限より先に通す。順番を崩すとLBが不健全と判断する。
    assert armor.index("35.191.0.0/16") < armor.index("origin.region_code != 'JP'")
    for rule in ("sqli-v422-stable", "xss-v422-stable", "rce-v422-stable",
                 "protocolattack-v422-stable", "sessionfixation-v422-stable"):
        assert rule in armor
    assert "rate_based_ban" in armor and 'exceed_action    = "deny(429)"' in armor
    # 誤検知で使えなくなる方が困る。まず記録から始める。
    variables = (ROOT / "setup/gcp/terraform/variables.tf").read_text()
    assert 'variable "cloud_armor_waf_preview"' in variables


def test_every_setting_has_a_place_in_the_example_file():
    """設定は1か所にまとめる。変数を足して書き忘れると、既定のまま適用される。"""
    import re
    terraform = ROOT / "setup/gcp/terraform"
    declared = set(re.findall(r'variable "([a-z_]+)"', (terraform / "variables.tf").read_text()))
    example = (terraform / "terraform.tfvars.example").read_text()
    written = set(re.findall(r"^([a-z_]+)\s*=", example, re.M))
    assert declared == written, declared ^ written
    # 実物は履歴に入れない。実環境のIP範囲を書くため。
    assert "**/terraform.tfvars" in (ROOT / ".gitignore").read_text()


def test_agents_can_be_scaled_and_the_workspace_disk_has_one_home():
    """台数は0からnまで。作業領域のディスクは1台にしか付かない（RWO、Filestore無効時）。"""
    variables = (ROOT / "setup/gcp/terraform/variables.tf").read_text()
    assert "var.agent_count >= 0 && var.agent_count <= 8" in variables
    cluster = (ROOT / "setup/gcp/terraform/cluster.tf").read_text()
    assert "count        = var.agent_count" in cluster
    # 1台目にだけ付ける。k3sの導入・ノードラベルの付与は手順書（docs/deployment/gce.md）で行う
    # （Terraformはenable_filestoreでディスクの有無を切り替えるだけ）。
    assert 'count = var.enable_filestore ? 0 : 1' in cluster
    assert "google_compute_disk.workspaces[0].id" in cluster


def test_filestore_is_a_single_instance_and_off_by_default():
    """FilestoreはPVCやテナントの数に関わらず常に1つだけ。既定は無効。"""
    variables = (ROOT / "setup/gcp/terraform/variables.tf").read_text()
    assert 'variable "enable_filestore"' in variables
    assert 'default     = false' in variables.split('variable "enable_filestore"')[1].split("\n\n")[0]
    filestore = (ROOT / "setup/gcp/terraform/filestore.tf").read_text()
    # インスタンス定義は1つだけ（テナント数などに連動するfor_each/count>1が無い）。
    assert filestore.count('resource "google_filestore_instance"') == 1
    assert "count    = var.enable_filestore ? 1 : 0" in filestore
    assert "for_each" not in filestore


def test_the_chart_stays_at_the_minimum_we_apply():
    """当てるものだけを置く。一度きりのJobや当て済みのパッチを残さない。"""
    documents = render()
    assert not [d for d in documents if d["kind"] in ("Job", "CronJob")]
    # 移行は版ごとにJobを作らない。どこまで当たったかはDBが持つ。
    deployment = find(documents, "Deployment", "koyorina", "koyorina")
    names = [c["name"] for c in deployment["spec"]["template"]["spec"]["initContainers"]]
    assert names == ["migrate"]


def test_no_terraform_state_is_kept_in_the_repository():
    """stateは置かない。手元にしか無い状態を作ると、他の人が触れなくなる。"""
    assert not list(ROOT.rglob("terraform.tfstate*"))
    assert not list(ROOT.rglob("*.tfplan"))
    # 新しいスタックはGCSに置く。
    assert 'backend "gcs"' in (ROOT / "setup/gcp/terraform/backend.tf").read_text()


def test_generated_applications_cannot_reach_the_metadata_server():
    """メタデータサーバに触れると、生成アプリがVMの身元でトークンを取れてしまう。

    オンプレでは当たらないが、GCEでは当たる。塞いだまま動くことを、ここで縛る。
    """
    for namespace in ("koyorina-preview", "koyorina-codex"):
        policies = [d for d in render() if d["kind"] == "NetworkPolicy"
                    and d["metadata"]["namespace"] == namespace]
        wide = [rule for policy in policies for entry in policy["spec"].get("egress", [])
                for destination in entry.get("to", [])
                for rule in [destination.get("ipBlock")] if rule and rule["cidr"] == "0.0.0.0/0"]
        assert wide, namespace
        for rule in wide:
            assert "169.254.0.0/16" in rule["except"], (namespace, rule)


def test_the_storage_budget_fits_the_shared_workspace_everywhere():
    """枠が共有作業場所より小さいと、生成Podが一つも作れない。

    prepare() はPVCを先に作る。ここで拒まれるとServiceもPodも作られず、
    「実行環境へ届かない」としか出ない。本番だけ上限を上げ忘れており、
    実際にPodが復帰しなくなった。環境ごとに手で揃える形にしない。
    """
    from backend.worker.controller import ControllerSettings

    def gigabytes(value):
        assert value.endswith("Gi"), f"Gi 以外の単位は想定していない: {value}"
        return int(value[:-2])

    wanted = gigabytes(ControllerSettings.model_fields["workspaces_size"].default)
    quotas = {
        "既定": find(render(), "ResourceQuota")["spec"]["hard"],
        "GCE": find(render(files=("setup/helm/koyorina-values.gce.yaml.example",)), "ResourceQuota")["spec"]["hard"],
        "オンプレ": find(render(files=("setup/helm/koyorina-values.onprem.yaml.example",)), "ResourceQuota")["spec"]["hard"],
    }
    for name, hard in quotas.items():
        # 共有ぶんに加えて、利用者ごとのPVC（2Gi）が並ぶ。ぴったりでは足りない。
        assert gigabytes(hard["requests.storage"]) >= wanted + 4, (
            f"{name}の requests.storage が共有作業場所（{wanted}Gi）に対して小さい")
        assert int(hard["persistentvolumeclaims"]) >= 4, f"{name}のPVC本数が少なすぎる"
        # 生成Podは依存の導入と vite build / vue-tsc をこのなかで走らせる。
        # 上限の合計がPod数×Podの上限に届いていないと、数人が同時に使った時点で
        # Podが作られなくなる（作業場所PVCで同じ形の事故が起きている）。
        limit = gigabytes(pod_memory_limit())
        assert gigabytes(hard["limits.memory"]) >= int(hard["pods"]) * limit, (
            f"{name}の limits.memory が Pod {hard['pods']}個ぶん（各{limit}Gi）に足りない")


def pod_memory_limit():
    from uuid import uuid4
    from backend.worker.controller import ControllerSettings, resources
    settings = ControllerSettings(token="x" * 40,
        agent_image="registry.example.com/koyorina-agent@sha256:" + "a" * 64)
    pod = resources(uuid4(), settings, "codex")["pods"]
    return pod["spec"]["containers"][0]["resources"]["limits"]["memory"]


# 有効にすると、利用者やネットワークへ機能が開かれる設定。既定値に任せると、
# その環境で何が開いているのかを設定ファイルから読み取れなくなる。
EXPOSURE_SETTINGS = (
    ("gateway", "enabled"), ("ingress", "enabled"), ("codex", "enabled"),
    ("previewShellEnabled",), ("localCodexEnabled",), ("auditLogRequestContent",),
    ("publication", "enabled"), ("publication", "internalRegistry", "enabled"),
    ("publication", "registryHttp"), ("appNetworkPolicy", "enabled"),
)


def test_example_values_state_every_setting_that_opens_something():
    """見本のvaluesは、公開に関わる設定をすべて明示する（コピーした実ファイルにも残る）。"""
    for name in ("koyorina-values.onprem.yaml.example", "koyorina-values.gce.yaml.example"):
        values = yaml.safe_load((ROOT / "setup/helm" / name).read_text())
        for path in EXPOSURE_SETTINGS:
            node = values
            for key in path:
                assert isinstance(node, dict) and key in node, (name, ".".join(path))
                node = node[key]
            assert isinstance(node, bool), (name, ".".join(path), node)
        # 入口はどちらか一方だけ。
        assert values["gateway"]["enabled"] != values["ingress"]["enabled"], name


def test_only_the_entrance_and_generated_apps_can_reach_the_app():
    """管理アプリへは、公開の入口と生成アプリ（内部API）だけがつなげる。"""
    def sources(settings=(), files=()):
        policy = find(render(settings, files), "NetworkPolicy", "koyorina-ingress")
        assert policy["spec"]["podSelector"] == {"matchLabels": {"app": "koyorina"}}
        assert policy["spec"]["policyTypes"] == ["Ingress"]
        (rule,) = policy["spec"]["ingress"]
        assert rule["ports"] == [{"protocol": "TCP", "port": 8080}]
        return rule["from"]

    preview = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "koyorina-preview"}},
               "podSelector": {"matchLabels": {"app.kubernetes.io/part-of": "koyorina-preview"}}}
    published = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "koyorina-published"}}}
    gateway = {"podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "koyorina"}}}
    traefik = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
               "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}}}

    assert sources() == [preview]
    assert sources(files=("setup/helm/koyorina-values.onprem.yaml.example",)) == [gateway, preview]
    assert sources(files=("setup/helm/koyorina-values.gce.yaml.example",)) == [traefik, preview]
    from backend.tests.chart import PUBLICATION
    assert published in sources(PUBLICATION)
    # 生成Pod・各controllerは管理アプリへつながない（つなぐ必要が無い）。
    everything = str(sources(PUBLICATION + (("gateway.enabled", "true"), ("gateway.loadBalancerIP", "192.0.2.10"))))
    assert "koyorina-codex" not in everything and "koyorina-build" not in everything
    assert not [d for d in render((("appNetworkPolicy.enabled", "false"),))
                if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "koyorina-ingress"]
