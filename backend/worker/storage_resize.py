"""Expand only an existing, tenant-specific Kubernetes claim."""
from fastapi import HTTPException
from backend.domain.tenant_storage import quantity_bytes, storage_class_names


async def expand_claim(kube, claim, change, fixed_classes):
    resource = "persistentvolumeclaims"
    pvc = await kube("GET", resource, claim)
    if not pvc:
        raise HTTPException(409, "保存領域を再計測してください。")
    spec = pvc["spec"]
    current = quantity_bytes(spec["resources"]["requests"]["storage"])
    if (spec.get("storageClassName") != change.storage_class
            or change.storage_class in storage_class_names(fixed_classes)
            or current != change.current_bytes or change.size_gib * 1024**3 <= current):
        raise HTTPException(409, "保存領域の設定を確認してください。")
    updated = await kube("PATCH", resource, claim, body={
        "metadata": {"resourceVersion": pvc["metadata"]["resourceVersion"]},
        "spec": {"resources": {"requests": {"storage": f"{change.size_gib}Gi"}}}})
    if not updated:
        raise HTTPException(409, "保存領域を再計測してください。")
    return {"requested_bytes": quantity_bytes(updated["spec"]["resources"]["requests"]["storage"])}
