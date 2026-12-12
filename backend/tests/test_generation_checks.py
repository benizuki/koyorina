import asyncio
from types import SimpleNamespace

import pytest

from backend.domain.generation_checks import initial, normalized
from backend.domain.toolchain import argv_for
from backend.worker import toolchain_runner


def test_only_final_check_states_are_stored():
    assert normalized(None) is None
    clean = normalized({"api": "passed", "postgres": "not_applicable", "types": "not_applicable",
                        "browser": "private", "output": "private"})
    assert clean["api"] == "passed" and clean["postgres"] == "not_applicable"
    assert clean["types"] == clean["browser"] == "skipped"
    assert "private" not in str(clean)


@pytest.mark.parametrize("database", [True, False])
def test_probe_isolation_and_applicable_checks(database, tmp_path, monkeypatch):
    modes = []
    async def run(workspace, step, environment, timeout):
        args = argv_for(workspace, step)
        assert "--unshare-net" in args and "--unshare-pid" in args
        assert args[args.index(str(tmp_path.resolve())) - 1] == "--ro-bind"
        assert set(environment) == {"PATH"}
        modes.append(step.argv[-1])
        return 0, ""

    monkeypatch.setattr(toolchain_runner, "_run", run)
    checks = initial(database)
    checks["build"] = "passed"
    progress = SimpleNamespace(record=lambda *args, **kwargs: None)
    assert not asyncio.run(toolchain_runner.runtime_checks(tmp_path, checks, progress))
    assert modes == (["sqlite", "postgres", "browser"] if database else ["api", "browser"])
    assert checks["api"] == checks["browser"] == "passed"
    assert checks["sqlite"] == checks["postgres"] == ("passed" if database else "not_applicable")


@pytest.mark.parametrize("code,api,sqlite,browser,repair", [
    (2, "failed", "skipped", "skipped", True),
    (3, "passed", "failed", "passed", True),
    (75, "unavailable", "unavailable", "skipped", False),
])
def test_unavailable_probes_do_not_trigger_repairs(code, api, sqlite, browser, repair, tmp_path, monkeypatch):
    async def run(workspace, step, environment, timeout):
        if step.argv[-1] == "postgres":
            return 1, "private infrastructure diagnostic"
        if step.argv[-1] == "browser":
            return 0, ""
        return code, ""

    monkeypatch.setattr(toolchain_runner, "_run", run)
    checks = initial(True)
    checks["build"] = "passed"
    progress = SimpleNamespace(record=lambda *args, **kwargs: None)
    problems = asyncio.run(toolchain_runner.runtime_checks(tmp_path, checks, progress))
    assert bool(problems) == repair
    assert (checks["api"], checks["sqlite"], checks["browser"]) == (api, sqlite, browser)
    assert checks["postgres"] == "unavailable"
    assert "private" not in str(problems)


@pytest.mark.parametrize("browser,dom,expected", [(75, 0, "simulated"), (75, 75, "unavailable"), (1, None, "failed")])
def test_dom_fallback_only_when_browser_unavailable(browser, dom, expected, tmp_path, monkeypatch):
    modes = []

    async def run(workspace, step, environment, timeout):
        mode = step.argv[-1]
        modes.append(mode)
        args = argv_for(workspace, step)
        assert "--unshare-net" in args and "--unshare-pid" in args
        assert ("--proc" in args) == (mode == "browser")
        return {"api": 0, "browser": browser, "dom": dom}[mode], ""

    monkeypatch.setattr(toolchain_runner, "_run", run)
    checks = initial(False)
    checks["build"] = "passed"
    progress = SimpleNamespace(record=lambda *args, **kwargs: None)
    problems = asyncio.run(toolchain_runner.runtime_checks(tmp_path, checks, progress))
    assert bool(problems) == (expected == "failed")
    assert normalized(checks)["browser"] == expected
    assert ("dom" in modes) == (dom is not None)
