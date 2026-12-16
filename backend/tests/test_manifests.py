"""Helmチャートが描画するもの。当てる前に、崩れていないかをここで見る。

配備はHelmチャート（setup/helm/koyorina）だけで行う。`helm template` の結果を読み、
実際にクラスタへ当たる形で確かめる。
"""
import importlib.util
from pathlib import Path

from backend.tests.chart import DOMAIN, ROOT, failure, find, render

DATABASE = (("postgresql.enabled", "true"),)
GATEWAY = (("gateway.enabled", "true"), ("gateway.loadBalancerIP", "192.0.2.10"))


def test_app_is_production_and_probes_match_the_published_host():
    documents = render()
    config = find(documents, "ConfigMap", "koyorina-config")
    assert config["data"]["APP_ENV"] == "production"

    deployment = find(documents, "Deployment", "koyorina", "koyorina")
    app = deployment["spec"]["template"]["spec"]["containers"][0]
    # 版はdigestで固定する。タグだと、同じ名前で中身が変わる。
    assert "@sha256:" in app["image"]
    assert app["securityContext"]["readOnlyRootFilesystem"] is True
    assert app["securityContext"]["capabilities"]["drop"] == ["ALL"]
    # 健全性の確認も公開している名前で行う。名前が違うとTrustedHostに弾かれる。
    for probe in ("readinessProbe", "livenessProbe", "startupProbe"):
        assert app[probe]["httpGet"]["httpHeaders"] == [{"name": "Host", "value": DOMAIN}]

    service = find(documents, "Service", "koyorina", "koyorina")
    assert service["spec"].get("type", "ClusterIP") == "ClusterIP"


def test_migration_runs_before_the_app_with_the_same_image_and_settings():
    """DBを先に更新し、成功した場合だけ新しいアプリを起動する。

    Helmのフックにすると、チャート内のPostgreSQLより先に走って待ち合わせが崩れる。
    initContainerなら、DBが立ち上がるまで再試行しながら待てる。
    """
    deployment = find(render(), "Deployment", "koyorina", "koyorina")
    spec = deployment["spec"]["template"]["spec"]
    migrate = next(c for c in spec["initContainers"] if c["name"] == "migrate")
    app = spec["containers"][0]
    assert migrate["image"] == app["image"]
    assert migrate["envFrom"] == app["envFrom"]
    assert migrate["securityContext"] == app["securityContext"]
    script = " ".join(migrate["command"] + migrate.get("args", []))
    assert "python -m alembic upgrade head" in script
    # 初期管理者の登録はマイグレーションの後。テーブルが無いと登録できない。
    assert script.index("alembic upgrade head") < script.index("python -m backend.bootstrap")

    disabled = find(render((("migration.enabled", "false"),)), "Deployment", "koyorina", "koyorina")
    assert "initContainers" not in disabled["spec"]["template"]["spec"]


def test_secrets_are_not_part_of_the_chart():
    """秘密はHelmのリリース履歴へ残さない。運用者が kubectl apply --server-side で入れる。"""
    for settings in ((), DATABASE + GATEWAY):
        assert not [d for d in render(settings) if d["kind"] == "Secret"]
    example = (ROOT / "setup/helm/koyorina-secrets.yaml.example").read_text()
    assert "kubectl apply --server-side" in example
    names = {"koyorina-runtime", "koyorina-tenant-secrets", "koyorina-codex-client",
             "koyorina-preview-client", "postgres-admin", "forge-db-login"}
    assert all(f"name: {name}" in example for name in names)


def test_database_retains_claims_and_has_no_external_port():
    assert not [d for d in render() if d["kind"] == "StatefulSet"]  # 既定は外部DB
    documents = render(DATABASE)
    service = find(documents, "Service", "postgres")
    assert service["spec"].get("type", "ClusterIP") == "ClusterIP"

    stateful = find(documents, "StatefulSet", "postgres")
    # 消しても保存領域は残す。取り違えて消したときに、業務データを失わないため。
    assert stateful["spec"]["persistentVolumeClaimRetentionPolicy"] == {
        "whenDeleted": "Retain", "whenScaled": "Retain"}
    container = stateful["spec"]["template"]["spec"]["containers"][0]
    # パスワードは環境変数へ展開せず、ファイルで渡す。
    names = {item["name"] for item in container["env"]}
    assert "POSTGRES_PASSWORD" not in names and "POSTGRES_PASSWORD_FILE" in names

    # 繋げるのは管理アプリと、印を付けたPodだけ。
    policy = find(documents, "NetworkPolicy", "postgres-ingress")
    allowed = policy["spec"]["ingress"][0]["from"]
    assert {"podSelector": {"matchLabels": {"app": "koyorina"}}} in allowed


def test_publication_is_separate_and_does_not_reuse_an_existing_certificate():
    documents = render(GATEWAY)
    proxy = find(documents, "NginxProxy")
    assert proxy["spec"]["kubernetes"]["service"]["loadBalancerClass"] == "metallb.io/l2"
    assert proxy["spec"]["kubernetes"]["service"]["loadBalancerIP"] == "192.0.2.10"

    certificate = find(documents, "Certificate")
    gateway = find(documents, "Gateway")
    listener = gateway["spec"]["listeners"][0]
    assert listener["hostname"] == DOMAIN
    # 証明書はこのGateway専用。他で使っているSecretを指さない。
    assert certificate["spec"]["secretName"] == "koyorina-tls"
    assert listener["tls"]["certificateRefs"][0]["name"] == "koyorina-tls"

    route = find(documents, "HTTPRoute")
    # 生成アプリは管理画面と別オリジン（<id>.DOMAIN / <id>-dev.DOMAIN）で配信する。
    wildcard = "*." + DOMAIN
    assert certificate["spec"]["dnsNames"] == [DOMAIN, wildcard]
    assert [item["hostname"] for item in gateway["spec"]["listeners"]] == [DOMAIN, wildcard]
    assert route["spec"]["hostnames"] == [DOMAIN, wildcard]
    assert {ref["sectionName"] for ref in route["spec"]["parentRefs"]} == {"https", "https-apps"}

    # 入口のIPを書き忘れると、MetalLBが別のIPを配ってDNSとずれる。描画の時点で止める。
    assert "loadBalancerIP" in failure((("gateway.enabled", "true"),))


def test_every_built_image_is_pinned_where_make_pin_can_reach_it():
    """押し込んだのに古いまま動く、を二度と起こさない。

    イメージはdigestで固定しているので、pushしただけでは何も変わらない。
    チャートの既定値（values.yaml の images.*.digest）を差し替えて初めて当たる。
    Makefileが作るイメージと、pinが差し替えられる場所を突き合わせる。
    """
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    services = next(line.split(":=")[1].split() for line in makefile.splitlines()
                    if line.startswith("ALL_SERVICES"))
    assert set(services) == {"app", "agent", "preview-runtime"}, (
        "サービスが増えた。ここと pin.py へ足すこと。")
    assert "setup/helm/pin.py" in makefile

    spec = importlib.util.spec_from_file_location("koyorina_pin", ROOT / "setup/helm/pin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(module.REPOSITORIES) == set(services)
    values = (ROOT / "setup/helm/koyorina/values.yaml").read_text()
    for service in services:
        assert module.current(service, values).startswith("sha256:"), service

    # 3つとも描画結果のどこかでdigest付きで使われる。
    documents = render(DATABASE)
    text = str(documents)
    assert "/koyorina@sha256:" in text
    assert "/koyorina-agent@sha256:" in text
    assert "/koyorina-preview-runtime@sha256:" in text


def test_publication_controller_follows_the_app_image():
    """公開コントローラーを置き去りにしない。指定が無ければ管理アプリと同じ版で動く。"""
    from backend.tests.chart import PUBLICATION
    documents = render(PUBLICATION)
    app = find(documents, "Deployment", "koyorina", "koyorina")
    image = app["spec"]["template"]["spec"]["containers"][0]["image"]
    controllers = [d for d in documents if d["kind"] in ("Deployment", "DaemonSet")
                   and d["metadata"]["name"] != "registry"]
    names = {d["metadata"]["name"] for d in controllers}
    assert {"koyorina-publish-controller", "registry-node", "koyorina-codex-controller",
            "koyorina-preview-controller"} <= names
    for controller in controllers:
        images = {c["image"] for c in controller["spec"]["template"]["spec"]["containers"]}
        assert images == {image}, controller["metadata"]["name"]
