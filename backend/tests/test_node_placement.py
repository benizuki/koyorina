"""ノード配置（taint・pull secret・AppArmor）に応じた生成・プレビューPodの形。

GCE専用の配備スクリプトは廃止したが、ここで確かめる形はコントローラ自身が作るもので、
Helmで配備した環境（オンプレ・GCE）でも同じように効く。
"""
from uuid import uuid4

from backend.worker.controller import ControllerSettings, resources
from backend.worker.preview_controller import ControllerSettings as PreviewSettings, manifests

IMAGE = "region-docker.pkg.dev/test-project/repo/koyorina-preview-runtime@sha256:" + "a" * 64


def test_generation_worker_isolation_with_pull_secret_and_taint():
    config = ControllerSettings(token="x" * 40, vertex_project="test-project",
        image_registry="asia-northeast1-docker.pkg.dev/test-project/koyorina",
        agent_image="asia-northeast1-docker.pkg.dev/test-project/koyorina/koyorina-agent@sha256:" + "a" * 64,
        image_pull_secret="koyorina-generation-pull", agent_toleration=True)
    pod = resources(uuid4(), config, "codex", tenant=str(uuid4()))["pods"]["spec"]
    assert not pod["automountServiceAccountToken"]
    assert pod["tolerations"][0]["value"] == "koyorina-agent"
    assert pod["imagePullSecrets"] == [{"name": "koyorina-generation-pull"}]
    env = {e["name"]: e for e in pod["containers"][0]["env"]}
    # トークンファイル方式は廃止。WIF を設定するまでは鍵ファイルを探し、無くても Pod は起動する。
    assert "APP_FORGE_VERTEX_TOKEN_FILE" not in env
    assert env["GOOGLE_APPLICATION_CREDENTIALS"]["value"] == "/run/vertex/key.json"
    vertex = next(v for v in pod["volumes"] if v["name"] == "vertex")
    assert vertex["secret"] == {"secretName": "koyorina-vertex", "optional": True}



def test_preview_runtime_uses_pull_secret_and_taint_without_mounting_credentials():
    settings = PreviewSettings(token="x"*40, image_registry="region-docker.pkg.dev/test-project/repo",
        runtime_image=IMAGE, node="agent", image_pull_secret="koyorina-preview-pull", agent_toleration=True)
    pod = manifests("49913f18-b465-42da-9c21-e1f0a2dd103e", settings, {}, "now")["deployments"]["spec"]["template"]["spec"]
    assert pod["imagePullSecrets"] == [{"name": "koyorina-preview-pull"}]
    assert pod["tolerations"] == [
        {"key": "workload", "operator": "Equal", "value": "koyorina-agent", "effect": "NoSchedule"}]
    assert pod["automountServiceAccountToken"] is False
    assert all("secret" not in v for v in pod["volumes"])
    assert pod["containers"][0]["env"] == []
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "agent"}



def test_the_apparmor_profile_is_only_set_when_a_node_has_one():
    """AppArmorが無いノードで指定すると、逆にPodが起動しない。

    開発・本番とも既定はRocky Linux（AppArmor無し）。Ubuntu系ノード
    （containerd既定がmountを拒む）へ切り替えたときだけ明示で渡す。
    同じコードで両方を扱うため、空なら付けない。
    """
    base = dict(token="x" * 40,
                agent_image="registry.example.com/koyorina-agent@sha256:" + "a" * 64)
    without = resources(uuid4(), ControllerSettings(**base), "codex")
    assert "appArmorProfile" not in without["pods"]["spec"]["securityContext"]

    with_profile = resources(uuid4(), ControllerSettings(
        **base, apparmor_profile="koyorina-codex-bwrap"), "codex")
    security = with_profile["pods"]["spec"]["securityContext"]
    assert security["appArmorProfile"] == {"type": "Localhost",
                                           "localhostProfile": "koyorina-codex-bwrap"}
    # restricted は Unconfined を禁じる。名前で指す形でなければ通らない。
    assert security["appArmorProfile"]["type"] != "Unconfined"
    # seccomp は別物。片方で代用できない（拒否は EPERM と EACCES で分かれる）。
    assert security["seccompProfile"]["type"] == "Localhost"
