from uuid import UUID

import psycopg
from psycopg import sql
from sqlalchemy import URL

from backend.core.db import DatabaseSelection, PostgresInstance, ProjectDatabase
from backend.core.secret_box import open_
from backend.domain.runtime_database import SERVICE_NAME, transport_options


def app_role(target):
    return "app_" + UUID(target.id).hex


def address_options(address):
    return {} if SERVICE_NAME.fullmatch(str(address)) else {"hostaddr": str(address)}


def connection_params(host, address, port, user, password, tls_enabled=True, tls_prefer=False):
    return dict(host=host, **address_options(address), port=port, dbname="postgres",
                user=user, password=password,
                **transport_options(tls_enabled, tls_prefer), connect_timeout=5,
                options="-c statement_timeout=30000 -c lock_timeout=5000")


def probe_connection(host, address, port, user, password, tls_enabled=True, tls_prefer=False):
    params = connection_params(host, address, port, user, password, tls_enabled, tls_prefer)
    with psycopg.connect(**params, autocommit=True) as conn:
        conn.execute("SELECT 1").fetchone()


def runtime_url(db, project_id, environment, key):
    selected = db.get(DatabaseSelection, (str(project_id), environment))
    if not selected or not selected.active_id:
        return None
    target = db.get(ProjectDatabase, selected.active_id)
    instance = db.get(PostgresInstance, target.instance_id)
    if target.project_id != str(project_id) or instance.environment != environment:
        raise RuntimeError("データベースの割り当てが一致しません。")
    return URL.create("postgresql+psycopg", username=app_role(target), password=open_(key, target.password_encrypted),
                      host=instance.host, port=instance.port, database=target.name,
                      query={**address_options(instance.address),
                             **transport_options(instance.tls_enabled, instance.tls_prefer)}
                      ).render_as_string(hide_password=False)


def provision(instance, target, key):
    """The credential and resource ID are committed locally before retryable external DDL."""
    role = app_role(target)
    role_id, db_id = sql.Identifier(role), sql.Identifier(target.name)
    marker = "koyorina:" + target.id
    params = connection_params(instance.host, instance.address, instance.port, instance.admin_user,
                               open_(key, instance.password_encrypted), instance.tls_enabled, instance.tls_prefer)
    password = open_(key, target.password_encrypted)
    with psycopg.connect(**params, autocommit=True) as conn:
        with conn.transaction():
            existing = conn.execute("SELECT shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=%s",
                                    (role,)).fetchone()
            if existing and existing[0] != marker:
                raise ValueError("同名の既存ロールがあります。")
            if not existing:
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}")
                             .format(role_id, sql.Literal(password)))
                conn.execute(sql.SQL("GRANT {} TO {}").format(role_id, sql.Identifier(instance.admin_user)))
                conn.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(role_id, sql.Literal(marker)))
        owner = conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=%s",
                             (target.name,)).fetchone()
        if owner and owner[0] != role:
            raise ValueError("同名の既存データベースがあります。")
        if not owner:
            # Keep the DB closed until PUBLIC's default CONNECT privilege is removed.
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER {} ALLOW_CONNECTIONS false").format(db_id, role_id))
        with conn.transaction():
            conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db_id))
            conn.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(db_id))
    with psycopg.connect(**(params | {"dbname": target.name, "user": role, "password": password})) as app:
        app.execute("SELECT 1")
