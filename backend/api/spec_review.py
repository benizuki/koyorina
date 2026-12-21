"""Project-scoped specification review. A proposal never changes the approved spec."""
import asyncio
import json
import logging
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.api.codex import claude_options
from backend.api.generation import current_code, latest_local_bundle
from backend.api.projects import RevisionInput, archive_spec, mark_spec_edited, output, working, editable
from backend.api.tenant_llm import default_provider, generation_settings, require_provider
from backend.core import codex_models, gemini_client
from backend.domain.generation import GEMINI_THINKING_LEVELS, REASONING_EFFORTS, Provider, gemini_options
from backend.core.auth import actor, get_db
from backend.core.db import Audit, GenerationJob, Project, SpecVersion, TenantMigration
from backend.core.generation_client import controller
from backend.domain import source_specification, spec_review
from backend.domain.projects import project_tables

router = APIRouter(prefix="/api/projects/{project_id}/spec")


def check(db, project, revision):
    if revision != project.revision or project.status not in {"draft", "approved"}:
        raise HTTPException(409, "仕様が更新されています。画面を読み直してください。")
    if db.scalar(select(GenerationJob.id).where(GenerationJob.project_id == project.id,
            GenerationJob.status.in_(["starting", "generating"]))) or db.scalar(
            select(TenantMigration.id).where(TenantMigration.project_id == project.id,
                                              TenantMigration.status == "copying")):
        raise HTTPException(409, "生成またはテナント移行の完了後に操作してください。")


def commit(db, user, project, action):
    mark_spec_edited(project)
    db.add(Audit(actor_id=user.id, action=action, resource_id=project.id))
    db.commit()
    return output(project, user=user, db=db)


def review_providers(settings, user):
    enabled = {
        "gemini": gemini_client.available_in(settings),
        "codex": settings.codex_enabled and user.codex_enabled,
        "claude": settings.claude_enabled,
        "openai_compatible": settings.openai_compatible_enabled,
    }
    return [name for name, available in enabled.items() if available]


def check_provider(request, db, tenant, user, provider):
    require_provider(db, tenant, provider, user, request.app.state.settings)
    settings = generation_settings(request, tenant, db=db)
    if provider not in review_providers(settings, user):
        raise HTTPException(403, "このAIは利用できません。テナントのAI設定を確認してください。")
    return settings


@router.get("")
def state(project_id: UUID, request: Request, db: Session = Depends(get_db)):
    user = actor(request, db)
    project = editable(db, project_id, user, lock=False)
    versions = db.execute(select(SpecVersion.revision, SpecVersion.spec_revision, SpecVersion.saved_at)
        .where(SpecVersion.project_id == project.id).order_by(SpecVersion.revision.desc()))
    review = project.spec_review
    return {"versions": list(versions.mappings()), "analysis": analysis_view(project),
            "providers": review_providers(generation_settings(request, project.tenant_id, db=db), user),
            "default_provider": default_provider(db, project.tenant_id) or "gemini",
            "review": review if review and review["tenant"] == project.tenant_id and
            review["revision"] == project.revision else None}


@router.get("/versions/{revision}")
def version(project_id: UUID, revision: int, request: Request, db: Session = Depends(get_db)):
    project = editable(db, project_id, actor(request, db), lock=False)
    return lookup(db, project, revision)


def lookup(db, project, revision):
    row = db.get(SpecVersion, (project.id, revision))
    if not row:
        raise HTTPException(404, "指定された仕様が見つかりません。")
    return row.snapshot


@router.post("/versions/{version_id}/restore")
def restore(project_id: UUID, version_id: int, payload: RevisionInput, request: Request,
            db: Session = Depends(get_db)):
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    snapshot = lookup(db, project, version_id)
    archive_spec(db, project)
    for key, value in snapshot.items():
        setattr(project, key, value)
    return commit(db, user, project, "spec.restored")


class Document(RevisionInput):
    markdown: str = Field(max_length=30000)


@router.put("/document")
def save_document(project_id: UUID, payload: Document, request: Request, db: Session = Depends(get_db)):
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    if '\x00' in payload.markdown:
        raise HTTPException(422, "使用できない文字が含まれています。")
    archive_spec(db, project)
    project.spec_markdown = payload.markdown
    return commit(db, user, project, "spec.document_saved")


async def sources(request, project_id, tenant):
    uid, current_tenant, artifact = await run_in_threadpool(latest_local_bundle, request, project_id)
    if current_tenant != tenant:
        raise HTTPException(409, "テナントが変更されました。")
    return await current_code(request.app.state.settings, uid, tenant, project_id, artifact)


@router.get("/fingerprint")
async def fingerprint(project_id: UUID, request: Request, db: Session = Depends(get_db)):
    tenant = editable(db, project_id, actor(request, db), lock=False).tenant_id
    db.rollback()
    entries = await sources(request, project_id, tenant)
    return {"hash": spec_review.fingerprint(entries)}


async def model_choices(sessions, settings, uid, tenant, provider):
    # 解析では生成画面の経路識別用プレフィックスを付けず、実際のモデル名を送る。
    if provider == "codex":
        listed = await codex_models.listing(sessions, uid, tenant, controller(
            settings, uid, "GET", "/models", tenant_id=tenant))
        options = [item for item in listed["models"] if item["provider"] == "codex"]
        return {"models": [item["id"] for item in options],
                "efforts": {item["id"]: [e for e in item.get("efforts", []) if e in REASONING_EFFORTS]
                            for item in options},
                "default": "", "preparing": listed["status"] == "preparing" and not listed["cached"]}
    efforts = {}
    if provider == "gemini":
        default = settings.vertex_model
        choices = [item["id"] for item in gemini_options(settings.gemini_models)]
    elif provider == "claude":
        default = settings.claude_model
        efforts = {item["id"]: item["efforts"] for item in claude_options(default, settings.claude_backend)}
        choices = list(efforts)
    else:
        default = settings.openai_compatible_model
        choices = []
    names = list(dict.fromkeys(name for name in [default, *choices] if name))
    if provider == "gemini":
        efforts = {name: list(GEMINI_THINKING_LEVELS.get(name.rsplit("/", 1)[-1], ())) for name in names}
    return {"models": names, "efforts": efforts, "default": default, "preparing": False}


def validate_analysis_choice(choices, model, effort):
    if choices["preparing"]:
        raise HTTPException(503, "モデル一覧を準備しています。少し待ってから再度解析してください。")
    if model not in choices["models"]:
        raise HTTPException(422, "選択したAIではこのモデルを利用できません。モデルを選び直してください。")
    if effort and effort not in choices.get("efforts", {}).get(model, []):
        raise HTTPException(422, "このモデルでは指定した思考レベルを利用できません。")


@router.get("/models")
async def models(project_id: UUID, provider: Provider, request: Request, db: Session = Depends(get_db)):
    user = actor(request, db)
    uid = user.id
    tenant = editable(db, project_id, user, lock=False).tenant_id
    settings = check_provider(request, db, tenant, user, provider)
    db.rollback()
    return await model_choices(request.app.state.sessions, settings, uid, tenant, provider)


class AnalyzeInput(RevisionInput):
    effort: str = Field(default="", max_length=20)
    model: str = Field(default="", max_length=100)
    provider: Provider | None = None


# Includes model discovery, source collection and worker startup.
ANALYSIS_LIMIT = source_specification.SPEC_REVIEW_TIMEOUT + 210


def analysis_view(project):
    job = project.spec_analysis
    if not job or job["tenant"] != project.tenant_id or job["revision"] != project.revision:
        return None
    elapsed = max(0, int(time.time() - job["started"]))
    if job["status"] == "running" and elapsed > ANALYSIS_LIMIT:
        return dict(job, status="failed", error="解析が中断されました。もう一度解析してください。")
    return dict(job, elapsed=elapsed)


@router.get("/analysis")
def analysis_status(project_id: UUID, request: Request, db: Session = Depends(get_db)):
    project = editable(db, project_id, actor(request, db), lock=False)
    job = analysis_view(project)
    if not job:
        raise HTTPException(409, "仕様が更新されました。画面を読み直してください。")
    if job["status"] == "done":
        review = project.spec_review
        if not review or review["id"] != job["id"] or review["tenant"] != project.tenant_id:
            raise HTTPException(409, "解析結果が更新されました。画面を読み直してください。")
        return dict(job, review=review)
    return job


@router.post("/analysis", status_code=202)
def start_analysis(project_id: UUID, payload: AnalyzeInput, request: Request,
                   tasks: BackgroundTasks, db: Session = Depends(get_db)):
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    provider = payload.provider or default_provider(db, project.tenant_id) or "gemini"
    check_provider(request, db, project.tenant_id, user, provider)
    current = analysis_view(project)
    if current and current["status"] == "running":
        raise HTTPException(409, "このプロジェクトは解析中です。完了までお待ちください。")
    job = dict(id=str(uuid4()), revision=project.revision, tenant=project.tenant_id,
               provider=provider, model=payload.model, effort=payload.effort, status="running", stage="model", started=time.time())
    project.spec_analysis = job
    db.commit()
    tasks.add_task(run_analysis, request, project_id, payload, job)
    return job


def update_progress(request, project_id, job, **values):
    with request.app.state.sessions.begin() as db:
        project = db.get(Project, str(project_id), with_for_update=True)
        current = analysis_view(project) if project else None
        if not current or current["id"] != job["id"] or current["status"] != "running":
            raise HTTPException(409, "解析対象が変更されました。")
        project.spec_analysis = {**project.spec_analysis, **values}


async def run_analysis(request, project_id, payload, job):
    try:
        async with asyncio.timeout(ANALYSIS_LIMIT):
            with request.app.state.sessions() as db:
                await perform_analysis(project_id, payload, request, db, job)
        return
    except HTTPException as exc:
        message = exc.detail if isinstance(exc.detail, str) else "解析に失敗しました。"
    except TimeoutError:
        message = "仕様書の解析がタイムアウトしました。もう一度解析してください。"
    except Exception as exc:
        # Exception messages may include source text or a model response.
        logging.getLogger(__name__).error("spec_analysis_failed project_id=%s exception=%s",
                                          project_id, type(exc).__name__)
        message = "仕様書の解析に失敗しました。管理者にサーバーログの確認を依頼してください。"
    try:
        await run_in_threadpool(update_progress, request, project_id, job, status="failed", error=message)
    except HTTPException:
        pass  # The project or analysis has been replaced.


@router.post("/analyze")
async def analyze(project_id: UUID, payload: AnalyzeInput, request: Request, db: Session = Depends(get_db)):
    return await perform_analysis(project_id, payload, request, db)


async def perform_analysis(project_id, payload, request, db, job=None):
    async def progress(stage, **values):
        if job:
            await run_in_threadpool(update_progress, request, project_id, job, stage=stage, **values)

    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    settings = request.app.state.settings
    uid, tenant = user.id, project.tenant_id
    provider = payload.provider or default_provider(db, tenant) or "gemini"
    current = analysis_view(project)
    if job:
        if (not current or current["id"] != job["id"] or current["status"] != "running"
                or provider != job["provider"]):
            raise HTTPException(409, "解析対象または既定AIが変更されました。")
    elif current and current["status"] == "running":
        raise HTTPException(409, "解析中です。")
    effective = check_provider(request, db, tenant, user, provider)
    existing = dict(purpose=project.purpose, prompt=project.generation_prompt, markdown=project.spec_markdown,
                    prompt_mode=(project.creation_profile or {}).get("mode") == "prompt",
                    tables=project_tables(project), requirements=project.requirements)
    db.rollback()
    if payload.model or payload.effort:
        choices = await model_choices(request.app.state.sessions, effective, uid, tenant, provider)
        validate_analysis_choice(choices, payload.model, payload.effort)
    await progress("sources")
    entries = await sources(request, project_id, tenant)
    await progress("prepare")
    try:
        data, paths, shortened = await run_in_threadpool(source_specification.analysis_files, entries)
    except ValidationError:
        raise HTTPException(413, "解析対象が大きすぎます。") from None
    if not paths:
        raise HTTPException(422, "解析対象のソースがありません。先にアプリを生成してください。")
    context = json.loads(data.context)
    context["existing"] = source_specification.redact_source(json.dumps(existing, ensure_ascii=False, indent=1))
    try:
        body = source_specification.SourceAnalysisInput(review=True, provider=provider, model=payload.model, effort=payload.effort,
            context=json.dumps(context, ensure_ascii=False))
    except ValidationError:
        raise HTTPException(413, "解析対象が大きすぎます。") from None
    await progress("ai", files=len(paths))
    answer = await controller(settings, uid, "POST", f"/projects/{project_id}/analyze-sources",
        body.model_dump(), tenant_id=tenant, timeout=source_specification.SPEC_REVIEW_TIMEOUT + 65)
    await progress("compare")
    try:
        result = spec_review.ReviewResult.model_validate(answer)
    except ValidationError:
        raise HTTPException(502, "AIの回答を読み取れません。生成環境のバージョンを確認してください。") from None
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    if project.tenant_id != tenant or (payload.provider is None and (default_provider(db, tenant) or "gemini") != provider):
        raise HTTPException(409, "テナントまたは既定AIが変更されました。")
    check_provider(request, db, tenant, user, provider)
    current = analysis_view(project)
    if job:
        if not current or current["id"] != job["id"] or current["status"] != "running":
            raise HTTPException(409, "解析対象が変更されました。")
        project.spec_analysis = dict(project.spec_analysis, status="done")
    elif current and current["status"] == "running":
        raise HTTPException(409, "別の解析が開始されました。")
    else:
        project.spec_analysis = None
    changes, notes = spec_review.changes(project, result, paths, shortened)
    review = dict(id=job["id"] if job else str(uuid4()), tenant=tenant, revision=project.revision, provider=provider,
                  model=payload.model or answer.get("model") or None, effort=payload.effort,
                  hash=spec_review.fingerprint(entries), changes=changes, notes=notes,
                  status="pending" if changes else "checked")
    project.spec_review = review
    db.add(Audit(actor_id=user.id, action="spec.analyzed", resource_id=project.id))
    db.commit()
    return review


class Selection(RevisionInput):
    review_id: UUID
    selected: list[int] = Field(min_length=1, max_length=60)


def pending(project, payload):
    review = project.spec_review
    if (not review or review["id"] != str(payload.review_id) or review["tenant"] != project.tenant_id
            or review["revision"] != project.revision or review["status"] != "pending"):
        raise HTTPException(409, "候補が変わりました。もう一度解析してください。")
    return review


@router.post("/apply")
async def apply(project_id: UUID, payload: Selection, request: Request, db: Session = Depends(get_db)):
    project = working(db, project_id, actor(request, db))
    check(db, project, payload.revision)
    review = pending(project, payload)
    db.rollback()
    entries = await sources(request, project_id, review["tenant"])
    if spec_review.fingerprint(entries) != review["hash"]:
        raise HTTPException(409, "解析後にコードが変わりました。もう一度解析してください。")
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    review = pending(project, payload)
    changes = review["changes"]
    indices = sorted(set(payload.selected))
    if indices[0] < 0 or indices[-1] >= len(changes):
        raise HTTPException(422, "候補の選択が正しくありません。")
    try:
        spec = spec_review.revised_spec(project, [changes[i] for i in indices])
    except ValidationError as exc:
        error = exc.errors()[0]
        message = error["msg"].removeprefix("Value error, ")
        if not error["loc"] and (project.creation_profile or {}).get("mode") != "prompt" and any(
            changes[i]["kind"] == "table" and (changes[i]["before"] or {}).get("kind") == "record"
            and (changes[i]["after"] or {}).get("kind") != "record" for i in indices
        ):
            message += "帳票・業務テーブルの削除や種別変更を選択から外して再度お試しください。"
        raise HTTPException(422, "選択した変更を反映できません。" + message) from None
    archive_spec(db, project)
    keys = {changes[i]["kind"] for i in indices}
    updates = spec.model_dump()
    if "table" in keys:
        keys.update({"fields", "tables"})
    if "requirement" in keys:
        keys.add("requirements")
    if "generation_prompt" in keys and (project.creation_profile or {}).get("mode") == "prompt":
        keys.add("purpose")
    for key in keys - {"table", "requirement"}:
        setattr(project, key, updates[key])
    project.spec_review = {**review, "revision": project.revision + 1, "changes": [],
                           "status": "applied" if len(indices) == len(changes) else "partial"}
    return commit(db, user, project, "spec.code_applied")


class FlowRequest(RevisionInput):
    feature: int = Field(ge=0, lt=150)
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/flow")
async def analyze_flow(project_id: UUID, payload: FlowRequest, request: Request, db: Session = Depends(get_db)):
    from backend.domain import flow_analysis
    from backend.domain.source_flow import source_flow

    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    uid, tenant = user.id, project.tenant_id
    provider = default_provider(db, tenant) or "gemini"
    check_provider(request, db, tenant, user, provider)
    db.rollback()
    entries = await sources(request, project_id, tenant)
    snapshot = await run_in_threadpool(source_flow, entries)
    if snapshot["hash"] != payload.hash or payload.feature >= len(snapshot["flows"]):
        raise HTTPException(409, "コードが変わりました。処理の流れを更新してください。")
    try:
        context, evidence = await run_in_threadpool(flow_analysis.prepare, snapshot, payload.feature)
        body = source_specification.SourceAnalysisInput(flow=True, provider=provider, context=context)
    except ValueError:
        raise HTTPException(422, "この機能には解析できる画面側のコードがありません。") from None
    answer = await controller(request.app.state.settings, uid, "POST", f"/projects/{project_id}/analyze-sources",
                              body.model_dump(), tenant_id=tenant, timeout=source_specification.SOURCE_ANALYSIS_TIMEOUT + 65)
    try:
        result = flow_analysis.organize(snapshot, payload.feature, evidence, flow_analysis.FlowAnswer.model_validate(answer))
    except ValueError:
        raise HTTPException(502, "AIの回答をコードと照合できませんでした。元の図を表示しています。") from None
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    if project.tenant_id != tenant or (default_provider(db, tenant) or "gemini") != provider:
        raise HTTPException(409, "テナントまたは既定AIが変更されました。")
    check_provider(request, db, tenant, user, provider)
    db.add(Audit(actor_id=user.id, action="project.flow_analyzed", resource_id=project.id))
    db.commit()
    return {"flow": result, "provider": provider}
