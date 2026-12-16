"""生成用とプレビュー用の Pod で共通のプロキシ除外設定。"""

DEFAULT_NO_PROXY = (
    "localhost", "127.0.0.1", "::1", ".svc", ".cluster.local", "kubernetes.default",
    "169.254.169.254", "metadata.google.internal",
)


def no_proxy_environment(additional: str) -> list[dict[str, str]]:
    extra = [item.strip() for item in additional.split(",") if item.strip()]
    value = ",".join(dict.fromkeys((*DEFAULT_NO_PROXY, *extra)))
    return [{"name": name, "value": value} for name in ("NO_PROXY", "no_proxy")]
