"""Per-project additions to the runtime namespace's existing egress policy."""
from ipaddress import IPv4Network
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator


class Destination(BaseModel):
    cidr: IPv4Network
    port: int = Field(ge=1, le=65535)

    @field_validator("cidr")
    @classmethod
    def exclude_special_ranges(cls, value):
        for reserved in ("0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "224.0.0.0/4", "240.0.0.0/4"):
            if value.overlaps(IPv4Network(reserved)):
                raise ValueError("リンクローカルなどの特殊用途アドレスは指定できません。")
        return value


class EgressSettings(BaseModel):
    destinations: list[Destination] = Field(max_length=128)


async def project_policy(kube, project_id: UUID, labels, settings: EgressSettings | None = None):
    name = f"app-egress-{project_id}"
    args = {"resource": "networkpolicies", "name": name, "group": "apis/networking.k8s.io/v1"}
    if settings is None:
        policy = await kube("GET", **args)
        rules = policy["spec"].get("egress", []) if policy else []
        return {"destinations": [{"cidr": rule["to"][0]["ipBlock"]["cidr"], "port": rule["ports"][0]["port"]}
                                 for rule in rules]}
    rules = [{"to": [{"ipBlock": {"cidr": str(dest.cidr)}}],
              "ports": [{"protocol": "TCP", "port": dest.port}]} for dest in settings.destinations]
    await write_policy(kube, name, labels, rules)
    return settings.model_dump(mode="json")


async def write_policy(kube, name, labels, rules):
    args = {"resource": "networkpolicies", "name": name, "group": "apis/networking.k8s.io/v1"}
    if rules:
        result = await kube("PATCH", **args, body={
            "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": name},
            "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Egress"], "egress": rules}})
        if result is None:
            raise HTTPException(503, "通信先を反映できませんでした。")
    else:
        await kube("DELETE", **args)
