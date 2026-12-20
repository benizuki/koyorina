"""Project rows must be locked by the caller before assigning names."""
from secrets import token_hex

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.core.db import Project, ProjectDatabase
from backend.domain.purpose_draft import AppSlug as AppSlug


def name_locked(db, project):
    return bool(project.app_slug and db.scalar(select(ProjectDatabase.id).where(
        ProjectDatabase.project_id == project.id).limit(1)))


def assign_name(db, project, slug):
    if project.app_slug != slug and name_locked(db, project):
        raise HTTPException(409, "PostgreSQLのDB名を予約済みのため、アプリ識別名は変更できません。")
    if project.app_suffix:
        project.app_slug = slug
        return
    suffix = project.id[:6]
    for _ in range(5):
        try:
            with db.begin_nested():
                project.app_slug = slug
                project.app_suffix = suffix
            return
        except IntegrityError:
            if not db.scalar(select(Project.id).where(Project.app_suffix == suffix)):
                raise
            suffix = token_hex(3)
    raise HTTPException(409, "識別IDが重複しました。もう一度保存してください。")


def image_name(project):
    return f"{project.app_slug}-{project.app_suffix}" if project.app_slug else None
