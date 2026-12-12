"""Project-scoped specification review. A proposal never changes the approved spec."""
import json
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.api.codex import claude_options
from backend.api.generation import current_code, latest_local_bundle
from backend.api.projects import RevisionInput, archive_spec, mark_spec_edited, output, working, editable
from backend.api.tenant_llm import default_provider, generation_settings, require_provider
from backend.core import gemini_client
from backend.domain.generation import Provider, gemini_options
from backend.core.auth import actor, get_db
from backend.core.db import Audit, GenerationJob, SpecVersion, TenantMigration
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
        "antigravity": settings.antigravity_enabled,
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
    return {"versions": list(versions.mappings()),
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


async def model_choices(settings, uid, tenant, provider):
    # 解析では生成画面の経路識別用プレフィックスを付けず、実際のモデル名を送る。
    if provider == "codex":
        listed = await controller(settings, uid, "GET", "/models", tenant_id=tenant)
        return {"models": [item["id"] for item in listed.get("models", []) if item["provider"] == "codex"],
                "default": "", "preparing": listed.get("status") == "preparing"}
    if provider == "gemini":
        default = settings.vertex_model
        choices = [item["id"] for item in gemini_options(settings.gemini_models)]
    elif provider == "claude":
        default = settings.claude_model
        choices = [item["id"] for item in claude_options(default, settings.claude_backend)]
    else:
        default = settings.antigravity_model if provider == "antigravity" else settings.openai_compatible_model
        choices = []
    return {"models": list(dict.fromkeys(name for name in [default, *choices] if name)),
            "default": default, "preparing": False}


@router.get("/models")
async def models(project_id: UUID, provider: Provider, request: Request, db: Session = Depends(get_db)):
    user = actor(request, db)
    uid = user.id
    tenant = editable(db, project_id, user, lock=False).tenant_id
    settings = check_provider(request, db, tenant, user, provider)
    db.rollback()
    return await model_choices(settings, uid, tenant, provider)


class AnalyzeInput(RevisionInput):
    model: str = Field(default="", max_length=100)
    provider: Provider | None = None


@router.post("/analyze")
async def analyze(project_id: UUID, payload: AnalyzeInput, request: Request, db: Session = Depends(get_db)):
    user = actor(request, db)
    project = working(db, project_id, user)
    check(db, project, payload.revision)
    settings = request.app.state.settings
    uid, tenant = user.id, project.tenant_id
    provider = payload.provider or default_provider(db, tenant) or "gemini"
    effective = check_provider(request, db, tenant, user, provider)
    existing = dict(purpose=project.purpose, prompt=project.generation_prompt, markdown=project.spec_markdown,
                    prompt_mode=(project.creation_profile or {}).get("mode") == "prompt",
                    tables=project_tables(project), requirements=project.requirements)
    db.rollback()
    if payload.model:
        choices = await model_choices(effective, uid, tenant, provider)
        if choices["preparing"]:
            raise HTTPException(503, "モデル一覧を準備しています。少し待ってから再度解析してください。")
        if payload.model not in choices["models"]:
            raise HTTPException(422, "選択したAIではこのモデルを利用できません。モデルを選び直してください。")
    entries = await sources(request, project_id, tenant)
    data, paths, shortened = await run_in_threadpool(source_specification.analysis_files, entries)
    if not paths:
        raise HTTPException(422, "解析対象のソースがありません。先にアプリを生成してください。")
    context = json.loads(data.context)
    context["existing"] = source_specification.redact_source(json.dumps(existing, ensure_ascii=False, indent=1))
    try:
        body = source_specification.SourceAnalysisInput(review=True, provider=provider, model=payload.model,
            context=json.dumps(context, ensure_ascii=False))
    except ValidationError:
        raise HTTPException(413, "解析対象が大きすぎます。") from None
    answer = await controller(settings, uid, "POST", f"/projects/{project_id}/analyze-sources",
        body.model_dump(), tenant_id=tenant, timeout=source_specification.SOURCE_ANALYSIS_TIMEOUT + 65)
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
    changes, notes = spec_review.changes(project, result, paths, shortened)
    review = dict(id=str(uuid4()), tenant=tenant, revision=project.revision, provider=provider,
                  model=payload.model or answer.get("model") or None,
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
        raise HTTPException(422, "選択した変更を反映できません。" + exc.errors()[0]["msg"]) from None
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
