"""本体が足す環境変数が、実行環境の制御役まで通ること。

本体の側と制御役の側をそれぞれ試験していても、間の受け渡しが食い違うと起動できない。
Googleドライブ連携を有効にしたテナントで、プレビューがすべて422で断られたことがある。
"""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr, ValidationError

from backend.core import preview_backend
from backend.domain import google_drive, preview_env
from backend.domain.preview import PLATFORM_ADDED, runtime_environment
from backend.tests.test_google_drive_settings import TENANT_ON, saved
from backend.worker.preview_controller import LaunchInput
from backend.worker.publication_controller import PublishInput

URL = "http://koyorina.koyorina.svc"


def preview(environment, secret=None):
    return LaunchInput(app_origin="https://a.test", forward_secret="x" * 40, extra_env=environment,
                       secret_env=secret or {})


def published(environment):
    return PublishInput(tenant_id=uuid4(), build_id=uuid4(), image="r/i@sha256:" + "a" * 64,
                        app_origin="https://a.test", forward_secret="x" * 40, environment=environment)


@pytest.mark.parametrize("accept", [preview, published])
def test_what_koyorina_adds_for_google_drive_is_accepted_by_both_controllers(accept):
    added = google_drive.environment(saved(), TENANT_ON, URL)
    assert set(added) <= set(PLATFORM_ADDED) and added == {"KOYORINA_INTERNAL_URL": URL}
    accept({**added, "FEATURE_FLAG": "on"})
    accept(google_drive.environment(saved(), TENANT_ON, "https://koyorina.example.com:8443/"))


@pytest.mark.parametrize("accept", [preview, published])
def test_every_value_the_platform_may_add_passes_the_controllers(accept):
    """PLATFORM_ADDED に名前を足したとき、制御役が断るままにならない。"""
    accept({name: URL for name in PLATFORM_ADDED})


@pytest.mark.parametrize("accept", [preview, published])
@pytest.mark.parametrize("value", ["", "koyorina", "file:///etc/passwd", "http://user:pass@host", "http://h/path",
                                   "http://h\nX: 1", "javascript:alert(1)"])
def test_a_platform_value_of_an_unexpected_shape_is_refused(accept, value):
    with pytest.raises(ValidationError):
        accept({"KOYORINA_INTERNAL_URL": value})


@pytest.mark.parametrize("accept", [preview, published])
def test_the_other_reserved_names_are_still_refused(accept):
    for name in ("DATABASE_URL", "APP_FORWARD_SECRET", "APP_BASE_PATH", "UV_DEFAULT_INDEX"):
        with pytest.raises(ValidationError):
            accept({name: "x"})


def test_a_person_still_cannot_set_a_platform_value_from_the_screen():
    for name in PLATFORM_ADDED:
        with pytest.raises(preview_env.InvalidEnvironment, match="Koyorinaが設定する"):
            preview_env.parse([{"name": name, "value": URL}])
        assert preview_env.as_environment([{"name": name, "value": URL}]) == {}
    with pytest.raises(ValidationError):
        preview({}, secret={"KOYORINA_INTERNAL_URL": URL})   # 秘密として紛れ込ませることもできない


def test_platform_values_do_not_use_up_the_persons_own_limit():
    full = {f"NAME_{i}": "v" for i in range(preview_env.MAX_ENTRIES)}
    for accept in (preview, published):
        accept({**full, "KOYORINA_INTERNAL_URL": URL})
        with pytest.raises(ValidationError):
            accept({**full, "ONE_MORE": "v"})


def test_the_value_reaches_the_application():
    environment = runtime_environment(uuid4(), "https://a.test", "s", "f", "", "",
                                      extra={"KOYORINA_INTERNAL_URL": URL})
    assert environment["KOYORINA_INTERNAL_URL"] == URL


def call(monkeypatch, status, body=None):
    async def request(self, method, url, **kwargs):
        return httpx.Response(status, json=body or {}, request=httpx.Request(method, url))
    monkeypatch.setattr(preview_backend.httpx.AsyncClient, "request", request)
    backend = preview_backend.ControllerBackend(SimpleNamespace(
        preview_controller_url="http://c.test", preview_controller_token=SecretStr("t")))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(backend.call("PUT", uuid4(), uuid4()))
    return caught.value


def test_a_rejected_request_is_not_called_still_preparing(monkeypatch, caplog):
    """待っても直らないものを「準備中」と言わない。応答に入りうる秘密は、画面にもログにも出さない。"""
    with caplog.at_level("WARNING", logger="koyorina.preview"):
        error = call(monkeypatch, 422, {"detail": [{"input": {"GEMINI_API_KEY": "leaked-secret"}}]})
    assert error.status_code == 502 and "準備中" not in error.detail and "422" in error.detail
    assert "leaked-secret" not in error.detail + caplog.text and "status=422" in caplog.text
    assert call(monkeypatch, 503).status_code == 503 and "準備中" in call(monkeypatch, 503).detail
    assert call(monkeypatch, 409).status_code == 409
