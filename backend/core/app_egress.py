"""Forward only fixed project-scoped operations to Kubernetes controllers."""
from fastapi import HTTPException

from backend.config.settings import COMPOSE_PUBLICATION_CONTROLLER
from backend.core import publication_client
from backend.core.preview_backend import ControllerBackend


def environments(settings):
    result = []
    if settings.preview_enabled and settings.preview_backend == "controller":
        result.append("preview")
    if settings.publication_enabled and settings.publication_controller_url != COMPOSE_PUBLICATION_CONTROLLER:
        result.append("published")
    return result


async def configure(settings, project, environment, payload=None):
    if environment not in environments(settings):
        raise HTTPException(409, "この環境では Kubernetes の通信先を設定できません。")
    method = "GET" if payload is None else "PUT"
    if environment == "preview":
        return await ControllerBackend(settings).call(method, project.id, project.tenant_id, "/egress", body=payload)
    result = await publication_client.call(settings, method, f"/projects/{project.id}/egress", payload)
    if result is None:
        raise HTTPException(503, "公開コントローラーを管理アプリと同じ版へ更新してください。")
    return result
