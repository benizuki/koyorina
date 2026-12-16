"""Googleドライブ連携の配備側の前提。生成アプリのバックエンドからKoyorina本体の内部APIへ届くこと、
届くのはその内部APIだけであること。"""

import yaml
from fastapi.testclient import TestClient

from backend.config.settings import Settings
from backend.main import create_app
from backend.tests.chart import ROOT, PUBLICATION, find, render

INTERNAL = "koyorina.koyorina.svc"


def reaches_the_app(policy):
    """生成アプリのPodから、Koyorina本体のPodの8080番へ出られるか。"""
    for rule in policy["spec"].get("egress", []):
        for target in rule.get("to", []):
            selector = (target.get("podSelector") or {}).get("matchLabels", {})
            namespace = (target.get("namespaceSelector") or {}).get("matchLabels", {})
            if (selector.get("app") and namespace.get("kubernetes.io/metadata.name")
                    and {"protocol": "TCP", "port": 8080} in rule.get("ports", [])):
                return selector["app"], namespace["kubernetes.io/metadata.name"]
    return None


def test_preview_apps_can_reach_the_koyorina_app_but_still_not_the_metadata_server():
    policy = find(render(), "NetworkPolicy", "koyorina-preview-apps")
    assert reaches_the_app(policy) == ("koyorina", "koyorina")
    wide = [t["ipBlock"] for rule in policy["spec"]["egress"] for t in rule.get("to", []) if "ipBlock" in t]
    assert wide and all("169.254.0.0/16" in block["except"] for block in wide)


def test_published_apps_can_reach_the_koyorina_app_too():
    policy = find(render(PUBLICATION), "NetworkPolicy", "published-applications")
    assert reaches_the_app(policy) == ("koyorina", "koyorina")
    wide = [t["ipBlock"] for rule in policy["spec"]["egress"] for t in rule.get("to", []) if "ipBlock" in t]
    assert wide and all("169.254.0.0/16" in block["except"] for block in wide)


def test_the_internal_url_is_passed_to_the_koyorina_app():
    config = find(render(), "ConfigMap", "koyorina-config")
    assert config["data"]["KOYORINA_INTERNAL_URL"] == INTERNAL.join(("http://", ""))  # 既定はクラスタ内のService
    assert "koyorinaInternalUrl" in yaml.safe_load((ROOT / "setup/helm/koyorina/values.yaml").read_text())


def application(url=f"http://{INTERNAL}"):
    settings = Settings(_env_file=None, app_env="production", app_origin="https://forge.test",
                        database_url="postgresql+psycopg://u:p@127.0.0.1:1/none", koyorina_internal_url=url,
                        app_session_secret="test-only-session-key-32-characters-long",
                        google_oauth_client_id="test-client")
    return create_app(settings)


def test_the_cluster_internal_name_serves_only_the_internal_drive_api():
    with TestClient(application(), base_url=f"http://{INTERNAL}") as inside:
        # 管理画面・通常のAPI・ヘルスチェックは返さない（生成アプリが叩ける面を最小にする）。
        for path in ("/", "/api/config", "/api/me", "/healthz", "/api/google/picker.js", "/auth/google"):
            assert inside.get(path).status_code == 404, path
        # 内部APIには届く（認証が無いので401であって、404ではない）。
        assert inside.get("/internal/google/selections").status_code == 401
        assert inside.post("/internal/google/picker-sessions").status_code == 401
    with TestClient(application(), base_url="https://forge.test") as outside:
        assert outside.get("/api/config").status_code == 200  # 公開のホストは今までどおり


def test_only_the_dialog_page_tells_google_its_origin_and_never_its_url():
    """APIキーのウェブサイト制限は呼び出し元で判定される。伝えないと、正しいキーでもダイアログが開かない。"""
    with TestClient(application(""), base_url="https://forge.test") as client:
        assert client.get("/api/google/picker?token=x").headers["referrer-policy"] == "strict-origin"
        for path in ("/api/config", "/api/google/picker.js", "/api/google/confirm?token=x"):
            assert client.get(path).headers["referrer-policy"] == "no-referrer", path


def test_without_an_internal_url_nothing_changes():
    with TestClient(application(""), base_url="https://forge.test") as client:
        assert client.get("/api/config").status_code == 200
    with TestClient(application(""), base_url=f"http://{INTERNAL}") as client:
        assert client.get("/api/config").status_code == 400  # 許可していないホストは従来どおり拒否
