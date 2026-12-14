"""Validate the managed PostgreSQL URL before granting a runtime Pod egress."""
import re
from dataclasses import dataclass
from ipaddress import IPv4Address

from fastapi import HTTPException
from sqlalchemy.engine import make_url
from backend.domain.app_egress import Destination, write_policy


def transport_options(tls_enabled, tls_prefer=False):
    if tls_enabled and tls_prefer:
        return {"sslmode": "prefer"}
    if tls_enabled:
        return {"sslmode": "verify-full", "sslrootcert": "system"}
    return {"sslmode": "disable"}


DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
SERVICE_NAME = re.compile(rf"({DNS_LABEL})\.({DNS_LABEL})\.svc")


@dataclass(frozen=True)
class ServiceDestination:
    name: str
    namespace: str
    port: int


def endpoint(address, port):
    if not 1 <= port <= 65535:
        raise ValueError("TCPポートが範囲外です。")
    match = SERVICE_NAME.fullmatch(address)
    if match:
        return ServiceDestination(*match.groups(), port)
    return Destination(cidr=f"{IPv4Address(address)}/32", port=port)


def destination(value):
    try:
        url = make_url(value)
        options = dict(url.query)
        address = options.pop("hostaddr", None)
        if (url.drivername != "postgresql+psycopg" or not all((url.host, url.username, url.password, url.database))
                or options not in (transport_options(True), transport_options(True, True),
                                   transport_options(False))):
            raise ValueError
        if address is not None:
            address = str(IPv4Address(address))
        elif not SERVICE_NAME.fullmatch(url.host):
            raise ValueError
        return endpoint(address or url.host, 5432 if url.port is None else url.port)
    except Exception:
        raise ValueError("PostgreSQL の接続設定が不正です。") from None


async def configure_network(kube, project_id, labels, url=None):
    rules = []
    if url:
        target = destination(url)
        port = target.port
        if isinstance(target, ServiceDestination):
            service = await kube("GET", "services", target.name, namespace=target.namespace)
            spec = (service or {}).get("spec", {})
            selector = spec.get("selector")
            service_port = next((p for p in spec.get("ports", []) if p["port"] == port
                                 and p.get("protocol", "TCP") == "TCP"), None)
            if not selector or not service_port or spec.get("type") == "ExternalName":
                raise HTTPException(422, "DBのService、Podセレクター、TCPポートを確認してください。")
            port = service_port.get("targetPort", port)
            peer = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": target.namespace}},
                    "podSelector": {"matchLabels": selector}}
        else:
            peer = {"ipBlock": {"cidr": str(target.cidr)}}
        rules.append({"to": [peer], "ports": [{"protocol": "TCP", "port": port}]})
    await write_policy(kube, f"app-database-{project_id}", labels, rules)
