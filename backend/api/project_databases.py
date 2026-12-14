from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr
from psycopg import Error as PostgresError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.masters import administrator
from backend.api.projects import editable, working
from backend.api.publication import operational
from backend.core.auth import actor, get_db
from backend.core.db import AppPublication, Audit, DatabaseSelection, PostgresInstance, Project, ProjectDatabase
from backend.core.project_databases import probe_connection, provision
from backend.core.secret_box import open_, seal, SecretBoxUnavailable
from backend.domain.runtime_database import endpoint, ServiceDestination

router = APIRouter(prefix="/api")
Environment = Literal["preview", "published"]


CertificateHost = Annotated[str, Field(pattern=r"^(?:[a-zA-Z0-9]([a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?)?$")]

class ConnectionInput(BaseModel):
    tls_enabled: bool = True
    tls_prefer: bool = False
    host: CertificateHost | None = None
    address: str = Field(min_length=1, max_length=253)
    port: int = Field(default=5432, ge=1, le=65535)
    admin_user: str = Field(min_length=1, max_length=63)
    password: SecretStr = Field(min_length=1, max_length=1024)


class InstanceInput(ConnectionInput):
    name: str = Field(min_length=1, max_length=80)
    environment: Environment


class ProbeCredentials(BaseModel):
    tls_enabled: bool | None = None
    tls_prefer: bool | None = None
    address: str | None = Field(default=None, min_length=1, max_length=253)
    host: CertificateHost | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    admin_user: str = Field(min_length=1, max_length=63)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=1024)


class InstanceCredentials(ProbeCredentials):
    name: str = Field(min_length=1, max_length=80)


class Choice(BaseModel):
    instance_id: UUID | None


class Apply(BaseModel):
    prepared_id: UUID | None
    active_id: UUID | None


def secret_key(request):
    return request.app.state.settings.tenant_secret_key.get_secret_value()


def encrypt(request, value):
    try:
        return seal(secret_key(request), value)
    except SecretBoxUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


def instance_view(row):
    return {field: getattr(row, field) for field in ("id", "name", "environment", "host", "address", "port",
                                                      "admin_user", "tls_enabled", "tls_prefer")}


@router.get("/system/postgres-instances")
def instances(request: Request, db: Session = Depends(get_db)):
    administrator(request, db)
    return [instance_view(row) for row in db.scalars(select(PostgresInstance).order_by(PostgresInstance.name))]


def validate_address(address, port, host):
    try:
        target = endpoint(address, port)
    except ValueError:
        raise HTTPException(422, "接続先には許可されたIPv4または Service名.名前空間.svc を指定してください。") from None
    if isinstance(target, ServiceDestination) and host and host.lower() != address:
        raise HTTPException(422, "Service接続では証明書のホスト名にService名を使用します。")


def edited_endpoint(row, payload):
    address = str(payload.address or row.address)
    port = payload.port or row.port
    host = row.host if row.host != row.address else None
    if "host" in payload.model_fields_set:
        host = payload.host
    host = (host or address).lower()
    validate_address(address, port, host)
    if (host, address, port) != (row.host, row.address, row.port) and not payload.password:
        raise HTTPException(422, "接続先を変更する場合はパスワードを入力してください。")
    return host, address, port


def edited_tls(row, payload):
    enabled = row.tls_enabled if payload.tls_enabled is None else payload.tls_enabled
    prefer = row.tls_prefer if payload.tls_prefer is None else payload.tls_prefer
    return enabled, enabled and prefer


def check_connection(host, address, port, user, password, tls_enabled, tls_prefer):
    try:
        probe_connection(host, address, port, user, password, tls_enabled, tls_prefer)
    except PostgresError:
        raise HTTPException(502, "接続できませんでした。接続先・ポート、TLS設定、ユーザー名とパスワードを確認してください。") from None
    return {"ok": True}


@router.post("/system/postgres-instances/test")
def probe_new(payload: ConnectionInput, request: Request, db: Session = Depends(get_db)):
    administrator(request, db)
    validate_address(payload.address, payload.port, payload.host)
    return check_connection(payload.host or str(payload.address), payload.address, payload.port,
                            payload.admin_user, payload.password.get_secret_value(),
                            payload.tls_enabled, payload.tls_enabled and payload.tls_prefer)


@router.post("/system/postgres-instances/{instance_id}/test")
def probe_saved(instance_id: UUID, payload: ProbeCredentials, request: Request, db: Session = Depends(get_db)):
    administrator(request, db)
    row = db.get(PostgresInstance, str(instance_id))
    if row is None:
        raise HTTPException(404, "インスタンスが見つかりません。")
    host, address, port = edited_endpoint(row, payload)
    try:
        password = payload.password.get_secret_value() if payload.password else open_(secret_key(request), row.password_encrypted)
    except SecretBoxUnavailable as exc:
        raise HTTPException(503, str(exc)) from None
    return check_connection(host, address, port, payload.admin_user, password, *edited_tls(row, payload))


@router.post("/system/postgres-instances", status_code=201)
def register(payload: InstanceInput, request: Request, db: Session = Depends(get_db)):
    admin = administrator(request, db)
    validate_address(payload.address, payload.port, payload.host)
    row = PostgresInstance(name=payload.name, environment=payload.environment, host=(payload.host or str(payload.address)).lower(),
                           address=str(payload.address), port=payload.port, admin_user=payload.admin_user, tls_enabled=payload.tls_enabled,
                           tls_prefer=payload.tls_enabled and payload.tls_prefer,
                           password_encrypted=encrypt(request, payload.password.get_secret_value()))
    db.add(row)
    try:
        db.flush()
        db.add(Audit(actor_id=admin.id, action="postgres.registered", resource_id=row.id))
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "この接続先はすでに登録されています。開発用と本番用は別のインスタンスを指定してください。") from None
    return instance_view(row)


@router.patch("/system/postgres-instances/{instance_id}")
def update_instance(instance_id: UUID, payload: InstanceCredentials, request: Request, db: Session = Depends(get_db)):
    admin = administrator(request, db)
    row = db.get(PostgresInstance, str(instance_id), with_for_update=True)
    if not row:
        raise HTTPException(404, "インスタンスが見つかりません。")
    row.host, row.address, row.port = edited_endpoint(row, payload)
    row.tls_enabled, row.tls_prefer = edited_tls(row, payload)
    row.name, row.admin_user = payload.name, payload.admin_user
    if payload.password:
        row.password_encrypted = encrypt(request, payload.password.get_secret_value())
    db.add(Audit(actor_id=admin.id, resource_id=row.id, action="postgres.updated"))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "この接続先はすでに登録されています。") from None
    return instance_view(row)


def project_access(db, request, project_id, environment, write=False):
    if environment == "published":
        if write:
            db.get(Project, str(project_id), with_for_update=True)
        return operational(db, request, project_id, mutation=write)
    user = actor(request, db)
    project = working(db, project_id, user) if write else editable(db, project_id, user, lock=False)
    return project, user


def view(db, project_id, environment):
    choices = list(db.scalars(select(PostgresInstance).where(PostgresInstance.environment == environment)
                              .order_by(PostgresInstance.name)))
    assigned = {row.instance_id: row for row in db.scalars(select(ProjectDatabase).where(
        ProjectDatabase.project_id == project_id))}
    selection = db.get(DatabaseSelection, (project_id, environment))
    return {"app_slug": db.get(Project, project_id).app_slug, "instances": [{"id": i.id, "name": i.name, "database": assigned[i.id].name if i.id in assigned else None,
                           "target_id": assigned[i.id].id if i.id in assigned else None} for i in choices],
            "active_id": selection.active_id if selection else None,
            "prepared_id": selection.prepared_id if selection else None, "pending": bool(selection and selection.pending)}


@router.get("/projects/{project_id}/databases/{environment}")
def read(project_id: UUID, environment: Environment, request: Request, db: Session = Depends(get_db)):
    project, _ = project_access(db, request, project_id, environment)
    return view(db, project.id, environment)


def reserve_database(db, project_id, instance_id, prefix, password_encrypted):
    # 同時作成も含め、同じインスタンスで名前が重複した場合だけ採番し直す。
    for _ in range(5):
        identity = uuid4()
        name = f"{prefix}_{identity.hex[:6]}"
        target = ProjectDatabase(id=str(identity), project_id=project_id, instance_id=instance_id,
                                 name=name, password_encrypted=password_encrypted)
        try:
            with db.begin_nested():
                db.add(target)
            return target
        except IntegrityError:
            if not db.scalar(select(ProjectDatabase.id).where(
                    ProjectDatabase.instance_id == instance_id, ProjectDatabase.name == name)):
                raise
    raise HTTPException(409, "DB名が重複しました。もう一度接続先を準備してください。")


@router.put("/projects/{project_id}/databases/{environment}")
def prepare(project_id: UUID, environment: Environment, payload: Choice, request: Request, db: Session = Depends(get_db)):
    project, user = project_access(db, request, project_id, environment, True)
    target = None
    if payload.instance_id:
        instance = db.get(PostgresInstance, str(payload.instance_id))
        if not instance or instance.environment != environment:
            raise HTTPException(422, "この環境に登録されたインスタンスを選択してください。")
        target = db.scalar(select(ProjectDatabase).where(ProjectDatabase.project_id == project.id,
                                                         ProjectDatabase.instance_id == instance.id))
        if target is None:
            if not project.app_slug:
                raise HTTPException(422, "プロジェクトの「公開」タブでアプリ識別名を設定してください。")
            suffix = "dev" if environment == "preview" else "prod"
            target = reserve_database(db, project.id, instance.id, f"{project.app_slug}_{suffix}",
                                      encrypt(request, token_urlsafe(36)))
            db.commit()
            project, user = project_access(db, request, project_id, environment, True)
        try:
            provision(instance, target, secret_key(request))
        except (PostgresError, ValueError, SecretBoxUnavailable):
            raise HTTPException(409, "DBを準備できません。接続先・TLS証明書・DBとロールの作成権限を確認してください。") from None
    selection = db.get(DatabaseSelection, (project.id, environment))
    if not selection:
        selection = DatabaseSelection(project_id=project.id, environment=environment)
        db.add(selection)
    selection.prepared_id = target.id if target else None
    selection.pending = selection.active_id != selection.prepared_id
    db.add(Audit(actor_id=user.id, resource_id=project.id, action="database.prepared",
                 detail=f"{environment} {target.name if target else 'SQLite'}"))
    db.commit()
    return view(db, str(project_id), environment)


@router.post("/projects/{project_id}/databases/{environment}/apply")
def apply(project_id: UUID, environment: Environment, payload: Apply, request: Request, db: Session = Depends(get_db)):
    project, user = project_access(db, request, project_id, environment, True)
    selection = db.get(DatabaseSelection, (project.id, environment))
    if (not selection or not selection.pending or str(selection.prepared_id) != str(payload.prepared_id)
            or str(selection.active_id) != str(payload.active_id)):
        raise HTTPException(409, "準備した接続先が変わりました。再読み込みしてください。")
    if environment == "published":
        publication = db.get(AppPublication, project.id, with_for_update=True)
        if publication and publication.status != "stopped":
            raise HTTPException(409, "公開アプリを停止してから接続先を切り替えてください。")
    selection.active_id = selection.prepared_id
    selection.pending = False
    db.add(Audit(actor_id=user.id, action="database.switched", resource_id=project.id,
                 detail=f"{environment} {selection.active_id or 'SQLite'}"))
    db.commit()
    return view(db, project.id, environment)
