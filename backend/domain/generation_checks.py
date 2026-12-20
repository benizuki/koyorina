"""Persist only known states. Do not store process output in the job record."""
from pydantic import ValidationError

from backend.domain.acceptance import Result as AcceptanceResult
from backend.domain.generation_review import Review
from backend.domain.multi_model import PlanningResult, Report, SecurityReport, SelectionReport
from backend.domain.generation_policy import Execution, Security

KEYS = ("sources", "dependencies", "types", "build", "tests", "api", "sqlite", "postgres", "browser")
STATES = ("passed", "failed", "unavailable", "skipped", "not_applicable")


def initial(database: bool) -> dict[str, str]:
    checks = dict.fromkeys(KEYS, "skipped")
    if not database:
        checks.update(sqlite="not_applicable", postgres="not_applicable")
    return checks


def normalized(raw) -> dict | None:
    if not isinstance(raw, dict) or not raw:
        return None
    checks = initial(True)
    for key in KEYS:
        state = raw.get(key)
        if key == "browser" and state == "simulated":
            checks[key] = state
        elif state in STATES and (state != "not_applicable" or key in ("sqlite", "postgres")):
            checks[key] = state
    for key, schema in (("selection", SelectionReport), ("planning", PlanningResult), ("testing", AcceptanceResult),
                        ("ai_review", Report), ("review", Review), ("security_ai", SecurityReport),
                        ("security", Security), ("execution", Execution)):
        if key in raw:
            try:
                checks[key] = schema.model_validate(raw[key]).model_dump()
            except ValidationError:
                pass  # Preserve independent test results if an optional result is invalid.
    return checks
