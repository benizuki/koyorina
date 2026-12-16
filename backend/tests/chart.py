"""テストからHelmチャート（setup/helm/koyorina）を描画する。

配備はHelmチャートだけで行う。テンプレートの文字列ではなく、実際にクラスタへ
当たるものを確かめるため、`helm template` の出力を読む。helmが無い環境では飛ばす。
"""
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "setup/helm/koyorina"
RELEASE = "koyorina"

# 例示用の値。実ドメイン・実IPは書かない。
DOMAIN = "forge.example.com"
DIGEST = "sha256:" + "b" * 64
PUBLICATION = (
    ("publication.enabled", "true"),
    ("publication.buildkitImage", "moby/buildkit@" + DIGEST),
    ("publication.helperImage", "python@" + DIGEST),
    ("publication.kubernetesApiCidr", "192.0.2.11/32"),
    ("publication.registryCidr", "192.0.2.40/32"),
    ("publication.internalRegistry.enabled", "true"),
    ("publication.internalRegistry.loadBalancerIP", "192.0.2.40"),
    ("appRegistryKind", "private"),
    ("appRegistryHost", "registry.example.com:30500"),
)


def helm():
    binary = shutil.which("helm")
    if not binary:
        pytest.skip("helm が無い")
    return binary


@lru_cache(maxsize=None)
def _render(settings, files, show_only):
    command = [helm(), "template", RELEASE, str(CHART), "--namespace", RELEASE,
               "--set", f"domain={DOMAIN}"]
    for path in files:
        command += ["-f", str(ROOT / path)]
    for key, value in settings:
        command += ["--set", f"{key}={value}"]
    if show_only:
        command += ["--show-only", f"templates/{show_only}"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return tuple(document for document in yaml.safe_load_all(result.stdout) if document)


def render(settings=(), files=(), show_only=None):
    """描画したドキュメントの一覧。settingsは (キー, 値) の組。"""
    return list(_render(tuple(settings), tuple(files), show_only))


def find(documents, kind, name=None, namespace=None):
    """kind（と名前・namespace）で1つだけ取り出す。"""
    matches = [d for d in documents if d["kind"] == kind
               and (name is None or d["metadata"]["name"] == name)
               and (namespace is None or d["metadata"].get("namespace") == namespace)]
    assert len(matches) == 1, (kind, name, [d["metadata"]["name"] for d in matches])
    return matches[0]


def failure(settings=(), files=()):
    """描画に失敗するはずの組み合わせのエラーメッセージ。"""
    try:
        render(settings, files)
    except RuntimeError as error:
        return str(error)
    raise AssertionError("描画が失敗しなかった")
