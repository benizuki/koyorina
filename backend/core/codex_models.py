"""Codexのモデル一覧を覚えておく。

一覧は本人の認証を持つPodの中でしか取れず、Podは使わないと止まる。前回取れた一覧を
保存しておき、起動を待つ間も選べるようにする。使えるモデルは契約で変わるので、
共通APIキーは設定ごと、各自のChatGPTは本人ごとに分ける。
"""
import hashlib

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from backend.core.db import SystemSetting, TenantLlmSetting
from backend.domain import system_llm

PREFIX = "codex_models:"


def individual_key(user_id) -> str:
    return f"{PREFIX}user:{user_id}"


def _scope(db, user_id, tenant_id) -> tuple[str, str]:
    """(保存先, 共通キーの目印)。キーを入れ替えると目印が変わり、以前の一覧は使われない。"""
    row = db.get(TenantLlmSetting, (str(tenant_id), system_llm.CODEX)) if tenant_id else None
    owner = f"tenant:{tenant_id}" if row else "system"
    row = row or db.get(SystemSetting, system_llm.CODEX)
    value = row.value if row else {}
    if value.get("enabled") and value.get("api_key_encrypted"):
        # 目印は暗号化した値から作る。キーそのものは扱わない。
        return PREFIX + owner, hashlib.sha256(value["api_key_encrypted"].encode()).hexdigest()[:16]
    return individual_key(user_id), ""


def _load(sessions, user_id, tenant_id) -> list[dict]:
    with sessions() as db:
        key, mark = _scope(db, user_id, tenant_id)
        row = db.get(SystemSetting, key)
        return row.value["models"] if row and row.value.get("mark") == mark else []


def _save(sessions, user_id, tenant_id, models) -> None:
    with sessions() as db:
        key, mark = _scope(db, user_id, tenant_id)
        value = {"mark": mark, "models": models}
        row = db.get(SystemSetting, key)
        if row and row.value == value:
            return
        row = row or SystemSetting(key=key)
        row.value = value
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()  # 同時に開いた別の画面が、先に同じ一覧を保存した。


def forget_individual(db, user_id) -> None:
    if row := db.get(SystemSetting, individual_key(user_id)):
        db.delete(row)


async def listing(sessions, user_id, tenant_id, request) -> dict:
    """request（Podへの問い合わせ）の結果。起動中や一時的な失敗なら、覚えている一覧を添える。

    status はそのまま返す。preparing なら画面は取り直し、最新の一覧に置き換わる。
    未接続や利用できない設定のときは、以前の一覧を出さない。
    """
    try:
        result = await request
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        models = await run_in_threadpool(_load, sessions, user_id, tenant_id)
        if not models:
            raise
        return {"models": models, "status": "unavailable", "cached": True}
    models, status = result.get("models", []), result.get("status") or "ready"
    if status == "ready" and models:
        await run_in_threadpool(_save, sessions, user_id, tenant_id, models)
    elif status == "preparing":
        if models := await run_in_threadpool(_load, sessions, user_id, tenant_id):
            return {"models": models, "status": status, "cached": True}
    return {"models": models, "status": status, "cached": False}
