"""Tenant-scoped identity mounted into generated application Pods."""
import json
import re

from pydantic import BaseModel, Field, model_validator

from backend.domain.tenant_ai import CREDENTIAL_DIR, TOKEN_FILE
from backend.domain.tenant_storage import tenant_hash


WIF_AUDIENCE = re.compile(r"https://iam\.googleapis\.com/projects/\d{6,20}/locations/global/"
                          r"workloadIdentityPools/[a-z0-9-]{4,32}/providers/[a-z0-9-]{4,32}")


class WorkloadIdentity(BaseModel):
    """テナントのVertex AI。Kubernetesのトークンを、GCPのWorkload Identity連携で交換させる。"""
    audience: str = Field(max_length=300)
    config: str = Field(max_length=4096)

    @model_validator(mode="after")
    def trusted_shape(self):
        # 設定ファイルは秘密ではないが、読ませるトークンの場所と交換先はここで固定する。
        # 別の場所のファイルや別の交換先を指させない。
        if not WIF_AUDIENCE.fullmatch(self.audience):
            raise ValueError("Workload Identity の audience が不正です。")
        try:
            config = json.loads(self.config)
        except ValueError:
            raise ValueError("Workload Identity の設定が不正です。") from None
        if not isinstance(config, dict):
            raise ValueError("Workload Identity の設定が不正です。")
        source = config.get("credential_source")
        if (config.get("type") != "external_account"
                or config.get("token_url") != "https://sts.googleapis.com/v1/token"
                or not isinstance(source, dict)
                or source.get("file") != f"{CREDENTIAL_DIR}/{TOKEN_FILE}"
                or "//" + self.audience.removeprefix("https://") != config.get("audience")):
            raise ValueError("Workload Identity の設定が不正です。")
        return self


def credential_volume(wif: "WorkloadIdentity", config_source: dict) -> dict:
    """Kubernetes API のトークンは載せない（automount=false）。載せるのは audience を
    テナントのWIFプロバイダーに限ったトークンだけで、GCPのSTSでしか使えない。
    期限はKubernetesが自動で延ばす。"""
    return {"name": "gcp", "projected": {"defaultMode": 0o444, "sources": [
        {"serviceAccountToken": {"audience": wif.audience, "expirationSeconds": 3600, "path": TOKEN_FILE}},
        config_source]}}


GCP_MOUNT = {"name": "gcp", "mountPath": CREDENTIAL_DIR, "readOnly": True}


def tenant_service_account(tenant_id, environment="preview") -> str:
    """テナントのプレビューが名乗る身元。GCP側はこの名前（subject）を信頼する。"""
    return f"{environment}-tenant-{tenant_hash(tenant_id, 16)}"
