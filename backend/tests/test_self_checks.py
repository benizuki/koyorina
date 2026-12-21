"""生成途中の検査。最後の検査の導入回数や結果に影響させない。"""
import asyncio
import pytest
from backend.domain.generation_progress import Progress
from backend.worker import self_checks, toolchain_runner
from backend.worker.dependency_coordinator import DependencyCoordinator


@pytest.fixture
def tool(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "pyproject.toml").write_text("[project]\nname = 'app'\n")
    progress = Progress(tmp_path, "job")
    coordinator = DependencyCoordinator(workspace, tmp_path / "cache", tmp_path / "marker", {}, progress)
    state = {"problems": [], "sandbox": "", "verified": 0, "now": 0.0, "seconds": 1.0}

    async def install(*args, **kwargs):
        return []

    async def sandbox(*args):
        return state["sandbox"]

    async def verify(workspace, report, cache):
        state["verified"] += 1
        state["now"] += state["seconds"]
        report("アプリの試験が完了しました。", check="tests")
        return list(state["problems"])

    monkeypatch.setattr(toolchain_runner, "install", install)
    monkeypatch.setattr(toolchain_runner, "sandbox_problem", sandbox)
    monkeypatch.setattr(toolchain_runner, "verify", verify)
    run = self_checks.check_tool(workspace, tmp_path / "cache", coordinator, progress, clock=lambda: state["now"])
    return run, state, coordinator, progress


def test_checks_wait_for_an_explicit_install(tool):
    run, state, coordinator, progress = tool

    async def go():
        assert (await run())["status"] == "not_ready"
        assert coordinator.attempts == state["verified"] == 0
        await coordinator.install()
        before = dict(progress.checks or {})
        result = await run()
        assert result["status"] == "passed" and result["executed"] == ["アプリの試験（pytest）"]
        # 動かしていない検査まで「通った」と受け取らせない。
        assert result["skipped"] == ["画面の型検査", "画面のビルド"] and "実行していません" in result["note"]
        assert dict(progress.checks or {}) == before
        (coordinator.workspace / "pyproject.toml").write_text("[project]\nname = 'app'\ndependencies = ['x']\n")
        assert (await run())["status"] == "not_ready"
        assert coordinator.attempts == 1
    asyncio.run(go())


@pytest.mark.parametrize("seconds, allowed", [(1.0, self_checks.MAX_RUNS), (self_checks.MAX_SECONDS / 2, 2)])
def test_checks_stop_at_the_limits(tool, seconds, allowed):
    run, state, coordinator, _ = tool
    state.update(seconds=seconds, problems=["$ pytest\n(終了コード 1)\nassert 1 == 2"])

    async def go():
        await coordinator.install()
        results = [await run() for _ in range(allowed + 2)]
        assert [item["status"] for item in results] == ["failed"] * allowed + ["unavailable"] * 2
        assert results[0]["problems"] == state["problems"] and state["verified"] == allowed
    asyncio.run(go())


@pytest.mark.parametrize("change, verified", [({"sandbox": "使えません"}, 0),
                                              ({"problems": ["Cannot find module '@rollup/rollup-linux-x64-musl'"]}, 1)])
def test_environment_failures_are_not_reported_as_application_bugs(tool, change, verified):
    run, state, coordinator, _ = tool
    state.update(change)

    async def go():
        await coordinator.install()
        for _ in range(2):
            result = await run()
            assert result["status"] == "unavailable" and "problems" not in result
        assert state["verified"] == verified
    asyncio.run(go())
