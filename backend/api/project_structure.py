"""Project-wide learning diagrams. Preserve the last good snapshot while rebuilding."""
import asyncio
import logging
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import Field, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.api.projects import RevisionInput, editable, working
from backend.api.spec_review import check, check_provider, model_choices, review_providers, sources, validate_analysis_choice
from backend.api.tenant_llm import default_provider, generation_settings, require_provider
from backend.core.auth import actor, get_db
from backend.core.db import Audit, Project
from backend.core.generation_client import controller
from backend.domain import flow_analysis, source_specification
from backend.domain.generation import Provider
from backend.domain.source_flow import MAX_FLOWS, STRUCTURE_VERSION, source_flow
from backend.domain.spec_review import fingerprint

router = APIRouter(prefix="/api/projects/{project_id}/structure")
BATCH_LIMIT = source_specification.SOURCE_ANALYSIS_TIMEOUT + 65


class StructureRequest(RevisionInput):
    feature: int | None = Field(default=None, ge=0, lt=MAX_FLOWS)
    effort: str = Field(default="", max_length=20)
    provider: Provider
    model: str = Field(default="", max_length=100)
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def current_job(project):
    job = project.structure_job
    if not job or job["tenant"] != project.tenant_id:
        return None
    if job["status"] == "running" and time.time() - job["updated"] > BATCH_LIMIT + 90:
        return dict(job, status="failed", error="解析が中断されました。もう一度解析してください。")
    return job


@router.get("")
def status(project_id: UUID, request: Request, db: Session = Depends(get_db)):
    user = actor(request, db)
    project = editable(db, project_id, user, lock=False)
    tenant = project.tenant_id
    providers = []
    for provider in review_providers(generation_settings(request, tenant, db=db), user):
        try:
            require_provider(db, tenant, provider, user, request.app.state.settings)
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
        else:
            providers.append(provider)
    return dict(job=current_job(project), providers=providers, preferred=default_provider(db, tenant))


@router.post("", status_code=202)
def start(project_id: UUID, payload: StructureRequest, request: Request,
          tasks: BackgroundTasks, db: Session = Depends(get_db)):
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    check_provider(request, db, project.tenant_id, user, payload.provider)
    existing = current_job(project)
    if existing and existing["status"] == "running":
        raise HTTPException(409, "このプロジェクトの構造を解析中です。")
    job = dict(id=str(uuid4()), tenant=project.tenant_id, status="running", provider=payload.provider,
               model=payload.model, effort=payload.effort, feature=payload.feature, completed=0, total=0, updated=time.time())
    project.structure_job = job
    db.commit()
    tasks.add_task(run, request, project_id, payload, job)
    return job


def progress(request, project_id, job, *, structure=None, **values):
    with request.app.state.sessions.begin() as db:
        project = db.get(Project, str(project_id), with_for_update=True)
        current = current_job(project) if project else None
        if not current or current["id"] != job["id"] or current["status"] != "running":
            raise HTTPException(409, "解析対象が変わりました。")
        if "error" not in values:
            user = actor(request, db)
            editable(db, project_id, user, lock=False)
            check_provider(request, db, project.tenant_id, user, job["provider"])
            if structure is not None:
                project.source_structure = structure
                db.add(Audit(actor_id=user.id, action="project.structure_analyzed", resource_id=project.id))
        project.structure_job = {**current, **values, "updated": time.time()}


async def run(request, project_id, payload, job):
    try:
        with request.app.state.sessions() as db:
            user = actor(request, db)
            uid = user.id
            tenant = job["tenant"]
            project = editable(db, project_id, user, lock=False)
            saved = project.source_structure
            prior = {}
            if (saved and saved["tenant"] == tenant and saved["version"] == STRUCTURE_VERSION
                    and saved["snapshot"]["hash"] == payload.hash):
                prior = saved["analyses"]
            effective = check_provider(request, db, tenant, user, payload.provider)
        if payload.model or payload.effort:
            choices = await model_choices(request.app.state.sessions, effective, uid, tenant, payload.provider)
            validate_analysis_choice(choices, payload.model, payload.effort)
        entries = await sources(request, project_id, tenant)
        snapshot = await run_in_threadpool(source_flow, entries)
        if snapshot["hash"] != payload.hash:
            raise HTTPException(409, "コードが変更されました。図を更新してから解析してください。")
        batches = await run_in_threadpool(lambda: list(flow_analysis.structure_batches(snapshot, payload.feature, prior)))
        if not batches:
            raise HTTPException(422, "解析できる画面の関数やAPIがありません。")
        results = {}
        model = payload.model
        for n, (context, evidence) in enumerate(batches):
            await run_in_threadpool(progress, request, project_id, job, completed=n, total=len(batches))
            body = source_specification.SourceAnalysisInput(structure=True, provider=payload.provider,
                                                            model=payload.model, effort=payload.effort, context=context)
            answer = await controller(request.app.state.settings, uid, "POST", f"/projects/{project_id}/analyze-sources",
                                      body.model_dump(), tenant_id=tenant, timeout=BATCH_LIMIT)
            model = answer.get("model") or model
            parsed = flow_analysis.StructureAnswer.model_validate(answer)
            results.update(flow_analysis.organize_batch(snapshot, evidence, parsed))
        stamp = dict(provider=payload.provider, model=model, effort=payload.effort, saved=time.time())
        if payload.feature is not None:
            key = str(payload.feature)
            if key not in results:
                raise HTTPException(502, "対象機能の解析結果をコードと照合できませんでした。")
            results = {k: dict(v, individual=stamp) for k, v in results.items()
                       if k == key or v.get("link", {}).get("receive") is not None}
            if (prior.get(key, {}).get("link", {}).get("receive") is not None
                    and results[key].get("link", {}).get("receive") is None):
                raise HTTPException(422, "前回の接続を確認できなかったため、以前の結果を保持しました。")
            results = {**prior, **results}
        elif results:
            # Individual evidence takes precedence on the same source snapshot.
            for key, old in prior.items():
                if not old.get("individual"):
                    continue
                new = results.get(key, {})
                if (old.get("link", {}).get("receive") is None
                        and new.get("link", {}).get("receive") is not None):
                    # Keep the detailed explanation alongside the newly found connection.
                    new["individual"] = old["individual"]
                    new["summary"] = old["summary"]
                    new["title"] = old["title"]
                else:
                    results[key] = old
        if not results:
            raise HTTPException(502, "AIの回答とコードの対応を確認できませんでした。")
        latest = await sources(request, project_id, tenant)
        if await run_in_threadpool(fingerprint, latest) != payload.hash:
            raise HTTPException(409, "解析中にコードが変わったため、結果を保存しませんでした。")
        # Source text stays in its original store. Rehydrate only after a hash match.
        paths = list(snapshot.pop("sources"))
        structure = dict(version=STRUCTURE_VERSION, tenant=tenant, **stamp,
                         feature=payload.feature, paths=paths, snapshot=snapshot, analyses=results)
        await run_in_threadpool(progress, request, project_id, job, structure=structure, status="done",
                                completed=len(batches), model=model)
        return
    except HTTPException as exc:
        message = exc.detail if isinstance(exc.detail, str) else "解析に失敗しました。"
    except ValidationError:
        message = "構造データの形式を確認できません。生成環境のバージョンを確認してください。"
    except (TimeoutError, asyncio.CancelledError):
        message = "構造解析が中断されました。もう一度解析してください。"
    except Exception as exc:
        logging.getLogger(__name__).error("structure_analysis_failed project=%s exception=%s", project_id, type(exc).__name__)
        message = "構造を解析できませんでした。AI設定と接続状況を確認してください。"
    try:
        await run_in_threadpool(progress, request, project_id, job, status="failed", error=message)
    except HTTPException:
        pass
