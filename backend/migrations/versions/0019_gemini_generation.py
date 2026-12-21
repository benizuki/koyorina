"""Retire the separate Google agent configuration without copying credentials."""
from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"


def upgrade():
    db = op.get_bind()
    system = sa.table("system_settings", sa.column("key", sa.String), sa.column("value", sa.JSON))
    tenants = sa.table("tenant_llm_settings", sa.column("tenant_id", sa.String),
                       sa.column("kind", sa.String), sa.column("value", sa.JSON))
    jobs = sa.table("generation_jobs", sa.column("source_type", sa.String))
    # Never replace an existing Gemini backend, key, or tenant disablement.
    db.execute(system.delete().where(system.c.key == "antigravity"))
    db.execute(tenants.delete().where(tenants.c.kind == "antigravity"))
    db.execute(tenants.update().where(
        tenants.c.kind == "default_provider", tenants.c.value["provider"].as_string() == "antigravity"
    ).values(value={"provider": "gemini"}))
    # Keep the original provider and usage on historical jobs.
    db.execute(jobs.update().where(jobs.c.source_type == "managed_antigravity")
               .values(source_type="managed_gemini"))
    key = system.c.key == "generation_roles"
    config = db.scalar(sa.select(system.c.value).where(key))
    roles = (config or {}).get("roles") or {}
    changed = False
    for name in ("coder", "fast_coder", "quality_coder"):
        role = roles.get(name)
        if role and role.get("provider") == "antigravity":
            role["provider"] = "gemini"
            changed = True
    if changed:
        rates = (roles.get("pricing") or {}).get("rates", {})
        for name in list(rates):
            if name.startswith("antigravity:"):
                rates.setdefault("gemini:" + name.split(":", 1)[1], rates.pop(name))
        db.execute(system.update().where(key).values(value=config))


def downgrade():
    # Gemini is also supported by the earlier version. Removed secrets cannot be restored.
    pass
