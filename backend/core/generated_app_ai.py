"""Resolve the Gemini settings used by generated applications."""
from types import SimpleNamespace

from backend.core.db import SystemSetting, TenantAiSettings
from backend.domain import system_gemini


def system_default(db):
    row = db.get(SystemSetting, system_gemini.KEY)
    value = system_gemini.stored(row.value if row else None)
    if not value["share_with_apps"]:
        return None
    if value["backend"] == "vertex" and value["wif_enabled"]:
        return SimpleNamespace(**value)
    if value["backend"] == "gemini_api" and value["api_key_encrypted"]:
        return SimpleNamespace(**value)
    return None


def effective(db, tenant_id):
    row = db.get(TenantAiSettings, str(tenant_id))
    return system_default(db) if row and row.use_system else row
