"""イメージのビルドと補助スクリプトが使う値が、1か所に集まっていること。

配備の設定（ドメイン・ストレージ・入口など）はHelmのvaluesが持つ。
setup/environments/<環境>.env が持つのは、Makefileがイメージをpushする先と、
contrib/observability のテンプレートが使う値だけ。同じ値をあちこちへ書き写すと、
片方だけ直した状態が必ず生まれる。
"""
import importlib.util
import re
import subprocess
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "setup/helm/koyorina"

_spec = importlib.util.spec_from_file_location(
    "forge_environments", ROOT / "setup/environments/load.py")
environments = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(environments)

NAMES = environments.names()
EXAMPLE = environments.values("example")
IDENTIFYING = {"DOMAIN", "REGISTRY", "IMAGE_ROOT", "GCP_PROJECT", "METALLB_IP", "VERTEX_API_HOST"}


def test_the_example_environment_is_the_template_for_every_other():
    """example.env はコピーして使う見本。dev/prod はGit管理外で、無くてもよい。"""
    assert "example" in NAMES
    assert environments.DEFAULT == "dev"
    assert set(EXAMPLE) == {"APP_NAME", "REGISTRY", "IMAGE_ROOT", "ENVIRONMENT", "GCP_PROJECT",
                            "VERTEX_API_HOST", "AUDIT_LOG_EXPORTER", "AUDIT_SPLUNK_INDEX",
                            "AUDIT_GCP_LOG_NAME"}


@pytest.mark.parametrize("name", NAMES)
def test_every_environment_defines_the_example_keys(name):
    """見本にある鍵が欠けると、Makefileやテンプレートで埋め残しが出る。"""
    assert set(EXAMPLE) <= set(environments.values(name))


@pytest.mark.parametrize("name", NAMES)
def test_the_values_used_by_the_build_are_filled_in(name):
    """Makefileが使う値は、どの環境でも空にできない。"""
    values = environments.values(name)
    for key in ("APP_NAME", "REGISTRY", "IMAGE_ROOT"):
        assert values[key], f"{name}.env の {key}"


def test_the_gce_ingress_takes_its_host_from_the_chart_domain():
    """公開の入口だけ手で書き換える運用に戻すと、そこだけ古いドメインを指し続ける。

    GCEのIngressはHelm Chart(setup/helm/koyorina)が持つ。hostはvaluesのdomainから
    作り、どの環境のドメインも直書きしない。"""
    text = (ROOT / "setup/helm/koyorina/templates/ingress.yaml").read_text()
    assert '{{- range list .Values.domain (printf "*.%s" .Values.domain) }}' in text
    assert "host: {{ . | quote }}" in text
    assert re.search(r"host: [\"']?[a-z0-9-]+\.[a-z]", text) is None, "ドメインが直接書かれている"


def test_no_environment_specific_value_is_written_into_the_chart():
    """書き写しが1つでも残っていると、そこだけ古い環境を指し続ける。"""
    texts = {path: path.read_text() for path in sorted(CHART.rglob("*.yaml")) + sorted(CHART.rglob("*.tpl"))}
    for name in NAMES:
        if name == "example":
            continue  # 見本の値（registry.example.com 等）はチャートの既定値と同じでよい。
        for key, value in environments.values(name).items():
            # 守りたいのは、書き写すと環境を取り違える値（ドメイン・置き場・プロジェクト・IP）。
            # ノード名などの一般的な値は、見本のコメントにも現れうるので見ない。
            if key not in IDENTIFYING or not value or "example" in value:
                continue
            for path, text in texts.items():
                assert value not in text, f"{path.name} に {name}.env の {key} が直接書かれている"


def test_the_makefile_takes_the_registry_from_the_environment():
    """push先を書き写すと、ENVを切り替えても古い置き場へ出てしまう。"""
    makefile = (ROOT / "Makefile").read_text()
    assert "setup/environments/load.py" in makefile
    for name in NAMES:
        expected = environments.values(name)["IMAGE_ROOT"]
        if not expected:
            continue
        listing = subprocess.run(["make", "images", f"ENV={name}"], cwd=ROOT,
                                 capture_output=True, text=True, check=True).stdout
        assert listing.strip()
        for line in listing.strip().splitlines():
            assert line.startswith(expected + "/"), line


def test_terraform_requires_project_and_domain_with_no_company_default():
    """OSS化により project_id/domain は必須変数。自社固有の既定値を持たせない。"""
    variables = (ROOT / "setup/gcp/terraform/variables.tf").read_text()
    for name in ("project_id", "domain"):
        block = re.search(r'variable "%s" \{(.+?)\n\}' % name, variables, re.S)
        assert block, f"{name}変数が見つからない"
        assert "default" not in block[1], f"{name}に既定値が残っている"


def test_the_renderer_refuses_a_value_it_does_not_know():
    with pytest.raises(SystemExit):
        environments.render("host: ${NOT_DEFINED_ANYWHERE}", "dev")


def test_reading_an_empty_value_stops_instead_of_deploying_nothing(monkeypatch):
    """空のまま配備すると、名前の無いホストや置き場を指しに行く。"""
    monkeypatch.setattr(environments, "values", lambda _name: {"IMAGE_ROOT": ""})
    with pytest.raises(SystemExit):
        environments.required("dev", "IMAGE_ROOT")
