from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, JSON, UniqueConstraint, create_engine, false, true
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def now():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Department(Base):
    """所属組織のマスター。部門・課・チームを階層で持つ。

    公開アプリの利用許可は上位の組織に付ければ配下へ届く（domain/departments.py）。
    同じ名前は同じ階層の中でだけ重複させない。別の部門の下に同名の課があってよい。"""
    __tablename__ = "departments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(80))
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("departments.id"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="division")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class Tenant(Base):
    """Physical isolation boundary for a group company or strictly separated organization."""
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(80), unique=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class SystemSetting(Base):
    """画面から変えるシステム全体の設定。秘密は暗号化した値だけをJSONへ保存する。"""
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class TenantLlmSetting(Base):
    """テナントの生成AI（生成に使う Gemini・Antigravity・OpenAI互換・Claude）。

    値の形はシステム設定（SystemSetting）と同じ。キーは暗号化して入る。
    行が無い種類はシステムの既定を使う。{"disabled": true} はそのテナントでは使わせない。
    """
    __tablename__ = "tenant_llm_settings"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class TenantAiSettings(Base):
    """テナントの生成アプリが使うGeminiの接続先。アプリ側の環境変数で上書きできる既定値。

    APIキーは暗号化して持つ（core/secret_box）。Vertex AI はWorkload Identity連携で
    認証するので、鍵もトークンも保存しない。WIFの識別子は秘密ではない。
    """
    __tablename__ = "tenant_ai_settings"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"),
                                           primary_key=True)
    use_system: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    backend: Mapped[str] = mapped_column(String(20), default="none")
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    gcp_project: Mapped[str] = mapped_column(String(64), default="")
    location: Mapped[str] = mapped_column(String(64), default="")
    model: Mapped[str] = mapped_column(String(100), default="")
    thinking_level: Mapped[str] = mapped_column(String(20), default="")
    wif_project_number: Mapped[str] = mapped_column(String(20), default="")
    wif_pool_id: Mapped[str] = mapped_column(String(64), default="")
    wif_provider_id: Mapped[str] = mapped_column(String(64), default="")
    wif_service_account: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class TenantGoogleDriveSetting(Base):
    """テナントのアプリでGoogleドライブ連携を使えるか。OAuthクライアントはシステム共通（docs/google-drive-broker.md）。"""
    __tablename__ = "tenant_google_drive_settings"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # テナント自身のOAuthクライアント。組織が自分のGCPプロジェクトで作る（同意画面は「内部」）。
    # 使わないときは空。クライアントは テナント自身 → システム共通 の順に使う。
    own_client: Mapped[bool] = mapped_column(Boolean, default=False)
    client_id: Mapped[str] = mapped_column(String(120), default="")
    client_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    picker_api_key: Mapped[str] = mapped_column(String(120), default="")
    project_number: Mapped[str] = mapped_column(String(20), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class GoogleDriveGrant(Base):
    """利用者がGoogleドライブ連携に同意した記録。リフレッシュトークンは暗号化して持つ。

    アクセストークンは保存しない（使うたびに交換する）。利用者×OAuthクライアントで1行
    （テナントごとにクライアントが違っても、別のテナントの同意を上書きしない）。
    仕様は docs/google-drive-broker.md。
    """
    __tablename__ = "google_drive_grants"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    refresh_token_encrypted: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(String(500))
    # Googleアカウントの識別子（permissionId）。メールアドレスは持たない。
    google_subject: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # Google側で取り消された、またはスコープが足りなくなった。再同意が要る。
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GoogleDriveSelection(Base):
    """アプリがGoogleドライブから受けた選択。アプリへ渡すのはidだけで、ファイルIDは持たせない。

    drive.file はOAuthクライアント単位で効くため、他のアプリが選んだファイルに届かないよう、
    アプリが読めるのは自分のプロジェクト・自分の利用者の、期限内で取り消されていない行だけにする。
    """
    __tablename__ = "google_drive_selections"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # preview / published
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(300))
    mime_type: Mapped[str] = mapped_column(String(150))
    is_folder: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserTenant(Base):
    """利用者はいくつのテナントにも属せる。身元はグループで1つなので、行を足すだけでよい。"""
    __tablename__ = "user_tenants"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"),
                                         primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"),
                                           primary_key=True, index=True)
    # Legacy primary role. New authorization uses UserTenantRole.
    role: Mapped[str] = mapped_column(String(20), default="user", server_default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class UserTenantRole(Base):
    """Independent roles assigned within one tenant."""
    __tablename__ = "user_tenant_roles"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), primary_key=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(80), default="")
    # 同じメールアドレスの別アカウントを弾くための照合先。初回ログインで記録する。
    google_subject: Mapped[str | None] = mapped_column(String(64), nullable=True)
    department_id: Mapped[str | None] = mapped_column(ForeignKey("departments.id"), nullable=True, index=True)
    # システムロール。admin=全テナントを管理 / member=テナントごとのロール（UserTenant.role）に従う
    role: Mapped[str] = mapped_column(String(20), default="member")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # 本人のChatGPT枠を使うCodexだけを利用者単位で停止できる。Geminiは引き続き利用できる。
    codex_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class Project(Base):
    __tablename__ = "projects"
    app_slug: Mapped[str | None] = mapped_column(String(32), nullable=True)
    app_suffix: Mapped[str | None] = mapped_column(String(6), unique=True, index=True, nullable=True)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    # The schema makes this NOT NULL. The default keeps direct ORM construction (imports and
    # fixtures) in the same deterministic legacy tenant; API creation still validates membership.
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False, index=True,
                                            default="00000000-0000-4000-8000-000000000001")
    name: Mapped[str] = mapped_column(String(80))
    purpose: Mapped[str] = mapped_column(Text)
    audience: Mapped[str] = mapped_column(String(30))
    fields: Mapped[list] = mapped_column(JSON)
    # 複数の帳票・業務テーブル・マスター。fieldsは先頭の業務テーブルとの互換用に残す。
    tables: Mapped[list | None] = mapped_column(JSON, nullable=True)
    requirements: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 仕様から作った初期文を利用者が直した場合、その依頼文を生成まで保持する。
    generation_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 作成時に選んだ業務区分・可視化目的と、サンプルデータの列割り当て。
    creation_profile: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="draft")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    spec_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    approved_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spec_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_structure: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)
    structure_job: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)
    spec_analysis: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)
    spec_review: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)
    # プレビューへ渡す利用者指定の環境変数。[{name, value, secret}]
    preview_env: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class SpecVersion(Base):
    __tablename__ = "spec_versions"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    spec_revision: Mapped[int] = mapped_column(Integer)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    snapshot: Mapped[dict] = mapped_column(JSON)


class ProjectCollaborator(Base):
    """アプリを一緒に触る人。削除だけは持たないので、役割の列は置かない。"""
    __tablename__ = "project_collaborators"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"),
                                            primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"),
                                         primary_key=True, index=True)
    added_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ProjectSession(Base):
    """いま開発している人。アプリごとに1人だけ持てる。"""
    __tablename__ = "project_sessions"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"),
                                            primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LoginSession(Base):
    """Koyorina本体へのログイン1回分。本体のログアウトで取り消し、生成アプリ側のCookieも道連れにする。

    本体のセッションCookieは署名付きでサーバー側に状態を持たない。生成アプリ側のCookieは
    このIDを含み、要求ごとに取り消されていないかを確かめる。
    """
    __tablename__ = "login_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AppHandoff(Base):
    """生成アプリ側ホストへ本人を引き渡す一時トークン。1回使えば消える。

    トークンそのものは保存せず、SHA-256だけを持つ（DBを読めてもトークンは作れない）。
    """
    __tablename__ = "app_handoffs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    login_session_id: Mapped[str] = mapped_column(ForeignKey("login_sessions.id", ondelete="CASCADE"))
    project_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(20))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Audit(Base):
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 何をしたか。操作の種類だけでは足りないものにだけ入れる（実行したコマンドなど）。
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportSession(Base):
    """Short-lived, reason-bound platform administrator access to one tenant."""
    __tablename__ = "support_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    permission: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TenantMigration(Base):
    """Auditable project move between isolated tenant storage claims."""
    __tablename__ = "tenant_migrations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    source_tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    target_tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_retained_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class StorageUsageSnapshot(Base):
    """Last trusted measurement of one tenant's isolated storage claim."""
    __tablename__ = "storage_usage_snapshots"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"),
                                           primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    claim_name: Mapped[str] = mapped_column(String(253))
    storage_class: Mapped[str | None] = mapped_column(String(253), nullable=True)
    budget_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    requested_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    capacity_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    available_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(20), default="not_measured")
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    # 同じ目的の依頼をまとめる開発チャット。作業コードはプロジェクト内で共通。
    chat_id: Mapped[str] = mapped_column(String(36), default=lambda: str(uuid4()), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    specification: Mapped[dict] = mapped_column(JSON)
    # 空なら承認済み仕様からの初回生成、値があれば既存コードへの変更依頼。
    instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    # この依頼に添えた資料の名前。次の依頼へ持ち越さないよう、ここに記録して切り離す。
    attachments: Mapped[list | None] = mapped_column(JSON, nullable=True)
    source_type: Mapped[str] = mapped_column(String(30), default="managed_codex")
    artifact: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="starting")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 生成AIの最後の報告（伏せ字済み）と、見送った機能。チャットの返事として出す。
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_steps: Mapped[list | None] = mapped_column(JSON, nullable=True)
    checks: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    provider: Mapped[str | None] = mapped_column(String(20), nullable=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    effort: Mapped[str | None] = mapped_column(String(20), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


def database(url: str):
    # 画面の資産取得ごとに所有者確認が走るため、短時間の集中に耐える余裕を持たせる。
    # 接続待ちで詰まらせないよう待ち時間も区切る。
    engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=10, pool_timeout=10)
    return engine, sessionmaker(engine, expire_on_commit=False)


class AppBuild(Base):
    __tablename__ = 'app_builds'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey('tenants.id'))
    generation_id: Mapped[str] = mapped_column(String(36))  # survives generation history reset
    revision: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    source_hash: Mapped[str] = mapped_column(String(64))
    registry_kind: Mapped[str] = mapped_column(String(20))
    image: Mapped[str] = mapped_column(String(500))
    digest: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default='queued')
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class AppPublication(Base):
    __tablename__ = 'app_publications'
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), primary_key=True)
    build_id: Mapped[str | None] = mapped_column(ForeignKey('app_builds.id'), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default='stopped')
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    environment: Mapped[list] = mapped_column(JSON, default=list)
    resources: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class PublicationGrant(Base):
    __tablename__ = 'publication_grants'
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    subject_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class PublicationEvent(Base):
    __tablename__ = 'publication_events'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey('projects.id'), index=True)
    build_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    action: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PostgresInstance(Base):
    __tablename__ = "postgres_instances"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(80))
    environment: Mapped[str] = mapped_column(String(12))
    host: Mapped[str] = mapped_column(String(253))
    address: Mapped[str] = mapped_column(String(253))
    port: Mapped[int] = mapped_column(Integer)
    tls_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    tls_prefer: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    admin_user: Mapped[str] = mapped_column(String(63))
    password_encrypted: Mapped[str] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("address", "port"), UniqueConstraint("host", "port"))


class ProjectDatabase(Base):
    """A prepared database remains available when switching back to an earlier target."""
    __tablename__ = "project_databases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    instance_id: Mapped[str] = mapped_column(ForeignKey("postgres_instances.id"))
    name: Mapped[str] = mapped_column(String(63))
    password_encrypted: Mapped[str] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("project_id", "instance_id"), UniqueConstraint("instance_id", "name"))


class DatabaseSelection(Base):
    __tablename__ = "project_database_selections"
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    environment: Mapped[str] = mapped_column(String(12), primary_key=True)
    active_id: Mapped[str | None] = mapped_column(ForeignKey("project_databases.id", ondelete="CASCADE"))
    prepared_id: Mapped[str | None] = mapped_column(ForeignKey("project_databases.id", ondelete="CASCADE"))
    pending: Mapped[bool] = mapped_column(Boolean, default=False)
