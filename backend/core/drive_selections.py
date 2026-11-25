"""アプリがGoogleドライブから受けた選択の保存・取得・取り消し。仕様は docs/google-drive-broker.md §5.2。

アプリが読めるのは、自分のプロジェクト・自分の利用者の、期限内で取り消されていない行だけ。
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update

from backend.core.db import GoogleDriveSelection, now

LIFETIME = timedelta(days=30)
FOLDER = "application/vnd.google-apps.folder"
MAX_PER_SELECTION = 50


def output(row: GoogleDriveSelection) -> dict:
    """アプリへ返す形。DriveのファイルIDは含めない。"""
    return {"id": row.id, "name": row.name, "mime_type": row.mime_type, "is_folder": row.is_folder,
            "created_at": row.created_at.isoformat(), "expires_at": row.expires_at.isoformat()}


def create(db, user_id: str, project_id: str, kind: str, files: list[dict]) -> list[GoogleDriveSelection]:
    """検証済みのファイル情報から選択を作る。同じファイルを選び直したら期限を延ばす。"""
    result = []
    for item in files[:MAX_PER_SELECTION]:
        row = db.scalar(select(GoogleDriveSelection).where(
            GoogleDriveSelection.project_id == str(project_id), GoogleDriveSelection.kind == kind,
            GoogleDriveSelection.user_id == str(user_id), GoogleDriveSelection.file_id == item["id"],
            GoogleDriveSelection.deleted_at.is_(None)))
        row = row or GoogleDriveSelection(project_id=str(project_id), kind=kind, user_id=str(user_id),
                                          file_id=item["id"])
        row.name, row.mime_type = item["name"][:300], item["mime_type"][:150]
        row.is_folder = item["mime_type"] == FOLDER
        row.expires_at = now() + LIFETIME
        db.add(row)
        result.append(row)
    db.flush()
    return result


def active_query(user_id, project_id, kind):
    return select(GoogleDriveSelection).where(
        GoogleDriveSelection.project_id == str(project_id), GoogleDriveSelection.kind == kind,
        GoogleDriveSelection.user_id == str(user_id), GoogleDriveSelection.deleted_at.is_(None),
        GoogleDriveSelection.expires_at > now())


def active(db, user_id, project_id, kind) -> list[GoogleDriveSelection]:
    return list(db.scalars(active_query(user_id, project_id, kind).order_by(GoogleDriveSelection.created_at)))


def get_active(db, selection_id, user_id, project_id, kind) -> GoogleDriveSelection | None:
    return db.scalar(active_query(user_id, project_id, kind).where(GoogleDriveSelection.id == str(selection_id)))


def revoke(db, row: GoogleDriveSelection) -> None:
    row.deleted_at = now()


def revoke_for_users(db, user_ids) -> int:
    """利用者の連携を解除したとき、その人の選択をすべて取り消す。"""
    ids = [str(i) for i in user_ids]
    return db.execute(update(GoogleDriveSelection).where(
        GoogleDriveSelection.user_id.in_(ids), GoogleDriveSelection.deleted_at.is_(None)
    ).values(deleted_at=now())).rowcount


def revoke_for_project(db, project_id, kind: str | None = None) -> int:
    """アプリの削除・公開停止のとき。kind を省くと、プレビューも公開版も取り消す。"""
    query = update(GoogleDriveSelection).where(GoogleDriveSelection.project_id == str(project_id),
                                               GoogleDriveSelection.deleted_at.is_(None))
    if kind:
        query = query.where(GoogleDriveSelection.kind == kind)
    return db.execute(query.values(deleted_at=now())).rowcount
