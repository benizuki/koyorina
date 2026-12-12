from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from backend.api import masters
from backend.core.auth import get_db
from backend.domain.app_egress import EgressSettings
from backend.tests.test_preview_controller import controller_settings
from backend.worker import preview_controller, publication_controller


@pytest.mark.parametrize("environment", ["preview", "published"])
def test_controller_scopes_and_revokes_policy(environment, tmp_path):
    project, tenant = uuid4(), uuid4()
    if environment == "preview":
        settings = controller_settings(tmp_path)
        app = preview_controller.create_controller(settings)
        controller = app.state.provisioner
        path = f"/tenants/{tenant}/projects/{project}/egress"
        selector = {"app.kubernetes.io/name": f"preview-{project.hex}", "app.kubernetes.io/part-of": settings.preview_label}
    else:
        settings = publication_controller.ControllerSettings(token="x"*40, registry_host="registry.example.com",
            buildkit_image="buildkit:test", helper_image="helper:test", registry_secret="registry")
        app = publication_controller.create_controller(settings)
        controller = app.state.controller
        path = f"/projects/{project}/egress"
        selector = {"koyorina-published": f"published-{project}"}
    controller.kube = AsyncMock(return_value={})
    client = TestClient(app)
    payload = {"destinations": [{"cidr": "10.20.30.40", "port": 443}]}
    assert client.put(path, json=payload).status_code == 401
    client.headers["Authorization"] = "Bearer " + settings.token.get_secret_value()
    result = client.put(path, json=payload)
    assert result.json() == {"destinations": [{"cidr": "10.20.30.40/32", "port": 443}]}
    kwargs = controller.kube.await_args.kwargs
    assert kwargs["name"] == f"app-egress-{project}"
    assert kwargs["group"] == "apis/networking.k8s.io/v1"
    assert kwargs.get("runtime", False) == (environment == "published")
    policy = kwargs["body"]
    assert policy["spec"] == {"policyTypes": ["Egress"], "podSelector": {"matchLabels": selector},
        "egress": [{"to": [{"ipBlock": {"cidr": "10.20.30.40/32"}}], "ports": [{"protocol": "TCP", "port": 443}]}]}
    controller.kube.return_value = policy
    assert client.get(path).json() == result.json()
    assert client.put(path, json={"destinations": []}).status_code == 200
    assert controller.kube.await_args.args == ("DELETE",)
    assert controller.kube.await_args.kwargs["name"] == kwargs["name"]


@pytest.mark.parametrize("cidr,port", [("10.0.0.1/24", 443), ("169.254.169.254", 80), ("0.0.0.0/0", 443),
                                       ("10.0.0.1", 65536), ("10.0.0.1", 0)])
def test_reject_invalid_destinations(cidr, port):
    with pytest.raises(ValidationError):
        EgressSettings(destinations=[{"cidr": cidr, "port": port}])


def test_system_admin_required_for_egress(monkeypatch):
    app = FastAPI()
    app.include_router(masters.router)
    db = Mock()
    app.dependency_overrides[get_db] = lambda: db
    user = SimpleNamespace(id=str(uuid4()), role="member")
    monkeypatch.setattr(masters, "actor", lambda request, db: user)
    configure = AsyncMock(return_value={"destinations": []})
    monkeypatch.setattr(masters.app_egress, "configure", configure)
    app.state.settings = Mock()
    client = TestClient(app)
    path = f"/api/system/app-egress/{uuid4()}/preview"
    assert client.get("/api/system/app-egress").status_code == 403
    assert client.get(path).status_code == 403
    assert client.put(path, json={"destinations": []}).status_code == 403
    configure.assert_not_awaited()
    user.role = "admin"
    assert client.put(path, json={"destinations": []}).status_code == 200
    configure.assert_awaited_once()
    db.commit.assert_called_once()
