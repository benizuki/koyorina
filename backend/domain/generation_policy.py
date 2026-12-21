"""Generation policy, local release checks and stage-level cost accounting."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Mode = Literal["auto", "fast", "standard", "quality"]
Rule = Literal["credential", "forward_auth", "raw_html", "data_scope", "sensitive_logging", "external_data"]


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Security(PolicyModel):
    flags: list[Rule] = Field(max_length=6)


# High-confidence material only. Never expose or persist matching lines.
CREDENTIAL = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----\s+[A-Za-z0-9+/]{32}"
                        r"|\bAIza[0-9A-Za-z_-]{35}\b|\bsk-(?:proj-)?[A-Za-z0-9_-]{40,}")


def inspect(bundle):
    flags = set()
    backend = []
    for file in bundle.files:
        if CREDENTIAL.search(file.content):
            flags.add("credential")
        if file.path.startswith("backend/") and file.path.endswith(".py") and "/tests/" not in file.path:
            backend.append(file.content.lower())
        if file.path.endswith((".vue", ".ts", ".js")) and re.search(r"\bv-html\s*=|\.innerHTML\s*=", file.content):
            flags.add("raw_html")
    source = "\n".join(backend)
    if "app_forward_secret" not in source or "x-forge-auth" not in source:
        flags.add("forward_auth")
    return Security(flags=sorted(flags))


class Rate(PolicyModel):
    input: float = Field(ge=0, le=1e9)
    output: float = Field(ge=0, le=1e9)
    # 再利用された入力の単価。未設定なら通常の入力単価で数える（実際より高めに出る）。
    cached: float | None = Field(default=None, ge=0, le=1e9, exclude_if=lambda v: v is None)

    def cost(self, counts):
        """input_tokens はキャッシュ分を含む。その分だけを別の単価で数える。"""
        cached = min(counts.get("cached_tokens", 0), counts["input_tokens"])
        discounted = self.input if self.cached is None else self.cached
        return (self.input * (counts["input_tokens"] - cached) + discounted * cached
                + self.output * counts["output_tokens"]) / 1e6


class Pricing(PolicyModel):
    rates: dict[str, Rate] = Field(max_length=16)
    budget: float = Field(default=0, ge=0, le=1e9)


class Execution(PolicyModel):
    mode: Mode = "standard"
    approval: Literal["waiting", "approved", "expired", "unavailable", "cancelled"] | None = None
    repair: Literal["applied", "failed", "skipped"] | None = None
    costs: dict[Literal["selection", "coding", "planning", "testing", "ai_review", "security_ai"], float] = Field(default_factory=dict)
    budget: float = 0
    limited: bool = False
    unknown: bool = False

    def account(self, pricing, roles, stages, usage=None):
        if not pricing:
            return False
        self.budget = pricing.budget
        for key, role in roles.items():
            if not role or (key != "coding" and key not in stages):
                continue
            if key == "coding" and usage is None:
                continue
            counts = usage if key == "coding" else stages[key]["usage"]
            rate = pricing.rates.get(role.provider + ":" + role.model)
            if not rate or not counts or not {"input_tokens", "output_tokens"} <= counts.keys():
                self.unknown = True
                continue
            self.costs[key] = rate.cost(counts)
        self.limited = bool(self.budget and (self.unknown or sum(self.costs.values()) >= self.budget))
        return self.limited


def resolve_mode(mode, spec, instruction):
    if mode != "auto":
        return mode
    # Prefer the larger configuration when the scope isn't clear.
    if len(spec.tables) > 1 or len(spec.requirements) >= 5 or len(spec.generation_prompt) > 1200:
        return "quality"
    if instruction and len(instruction) <= 100 and re.search("色|余白|フォント|見出し|文言", instruction):
        return "fast"
    return "standard"
