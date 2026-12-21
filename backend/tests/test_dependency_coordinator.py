import asyncio

from backend.domain.preview import dependency_digest
from backend.worker.dependency_coordinator import DependencyCoordinator


class Progress:
    def __init__(self):
        self.events = []

    def record(self, *args, **kwargs):
        self.events.append((args, kwargs))


def coordinator(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return DependencyCoordinator(workspace, tmp_path / "cache", tmp_path / "marker",
                                 object(), Progress())


def test_same_manifest_is_a_noop(tmp_path, monkeypatch):
    from backend.domain.toolchain import platform_stamp
    item = coordinator(tmp_path)
    item.marker.write_text(f"{dependency_digest(item.workspace)} {platform_stamp()}", encoding="utf-8")
    called = False

    async def install(*args, **kwargs):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr("backend.worker.dependency_coordinator.toolchain_runner.install", install)
    result = asyncio.run(item.install())
    assert result["status"] == "unchanged"
    assert not called


def test_same_failure_twice_stops_without_a_third_install(tmp_path, monkeypatch):
    item = coordinator(tmp_path)
    calls = 0

    async def install(*args, **kwargs):
        nonlocal calls
        calls += 1
        return ["package download failed"]

    monkeypatch.setattr("backend.worker.dependency_coordinator.toolchain_runner.install", install)
    assert asyncio.run(item.install())["status"] == "failed"
    assert asyncio.run(item.install())["status"] == "stopped"
    assert asyncio.run(item.install())["status"] == "stopped"
    assert calls == 2


def test_a_job_never_installs_more_than_three_times(tmp_path, monkeypatch):
    item = coordinator(tmp_path)
    outcomes = iter((["first"], ["second"], ["third"], []))
    calls = 0

    async def install(*args, **kwargs):
        nonlocal calls
        calls += 1
        return next(outcomes)

    monkeypatch.setattr("backend.worker.dependency_coordinator.toolchain_runner.install", install)
    for _ in range(3):
        assert asyncio.run(item.install())["status"] == "failed"
    assert asyncio.run(item.install())["status"] == "stopped"
    assert calls == 3


# ---- 実行環境が変わったとき ---------------------------------------------------------------

def installed_tree(item):
    (item.workspace / "frontend" / "node_modules" / ".bin").mkdir(parents=True)
    (item.workspace / "frontend" / "node_modules" / "left-over").write_text("old", encoding="utf-8")
    (item.workspace / ".venv").mkdir()
    (item.workspace / "frontend" / "package.json").write_text("{}", encoding="utf-8")


def fake_install(monkeypatch, calls):
    async def install(*args, **kwargs):
        calls.append(1)
        return []
    monkeypatch.setattr("backend.worker.dependency_coordinator.toolchain_runner.install", install)


def test_an_unchanged_manifest_and_environment_is_reused(tmp_path, monkeypatch):
    from backend.domain.toolchain import platform_stamp
    item, calls = coordinator(tmp_path), []
    installed_tree(item)
    item.marker.write_text(f"{dependency_digest(item.workspace)} {platform_stamp()}", encoding="utf-8")
    fake_install(monkeypatch, calls)
    assert asyncio.run(item.install())["status"] == "unchanged" and not calls
    assert (item.workspace / "frontend" / "node_modules" / "left-over").exists()


def test_a_changed_environment_wipes_the_old_install_even_when_the_manifest_is_the_same(tmp_path, monkeypatch):
    """ベースイメージを替えた後に、古い node_modules を使い続けない（Rollupのネイティブ部品が足りなくなる）。"""
    item, calls = coordinator(tmp_path), []
    installed_tree(item)
    item.marker.write_text(f"{dependency_digest(item.workspace)} 0000000000000000", encoding="utf-8")
    seen = []
    async def install(*args, **kwargs):
        seen.append((item.workspace / "frontend" / "node_modules").exists())
        return []
    monkeypatch.setattr("backend.worker.dependency_coordinator.toolchain_runner.install", install)
    result = asyncio.run(item.install())
    assert result["status"] == "installed" and seen == [False]  # 入れ直す前に消えている
    assert not (item.workspace / ".venv").exists()
    assert any("実行環境が前回と変わった" in str(event) for event in item.progress.events)


def test_a_legacy_marker_without_an_environment_is_treated_as_a_changed_environment(tmp_path, monkeypatch):
    item, calls = coordinator(tmp_path), []
    installed_tree(item)
    item.marker.write_text(dependency_digest(item.workspace), encoding="utf-8")  # 以前の形式
    fake_install(monkeypatch, calls)
    assert asyncio.run(item.install())["status"] == "installed" and calls == [1]
    assert not (item.workspace / "frontend" / "node_modules" / "left-over").exists()


def test_a_changed_manifest_alone_keeps_the_install_for_an_incremental_update(tmp_path, monkeypatch):
    from backend.domain.toolchain import platform_stamp
    item, calls = coordinator(tmp_path), []
    installed_tree(item)
    item.marker.write_text(f"stale-digest {platform_stamp()}", encoding="utf-8")
    fake_install(monkeypatch, calls)
    assert asyncio.run(item.install())["status"] == "installed"
    assert (item.workspace / "frontend" / "node_modules" / "left-over").exists()  # 全部は消さない


def test_wiping_never_follows_a_symlink_out_of_the_workspace(tmp_path):
    from backend.worker.dependency_coordinator import wipe_installed
    outside = tmp_path / "other-app"
    (outside / "keep").mkdir(parents=True)
    workspace = tmp_path / "workspace"
    (workspace / "frontend").mkdir(parents=True)
    (workspace / "frontend" / "node_modules").symlink_to(outside)
    wipe_installed(workspace)
    assert not (workspace / "frontend" / "node_modules").exists() and (outside / "keep").exists()


def test_reset_discards_the_install_and_the_marker(tmp_path):
    item = coordinator(tmp_path)
    installed_tree(item)
    item.marker.write_text("anything", encoding="utf-8")
    item.reset()
    assert not item.marker.exists() and not (item.workspace / "frontend" / "node_modules").exists()


def test_native_binding_failures_are_told_apart_from_application_errors():
    from backend.domain.toolchain import split_native_binding
    native = ["Error: Cannot find module '@rollup/rollup-linux-x64-musl'", "Failed to load native binding",
              "You installed esbuild for another platform", "Error loading shared library libc.so.6",
              "Cannot find module '@swc/core-linux-x64-gnu'"]
    real = ["src/App.vue(9,1): error TS1005", "Cannot find module './components/Missing.vue'",
            "ModuleNotFoundError: No module named 'pandas'"]
    found, rest = split_native_binding(native + real)
    assert found == native and rest == real


def test_the_platform_fingerprint_names_cpu_and_libc():
    from backend.domain.toolchain import platform_fingerprint, platform_stamp
    parts = platform_fingerprint().split("|")
    assert parts[1] in {"musl", "glibc"} and parts[0] and len(platform_stamp()) == 16


def test_installs_made_before_test_dependencies_were_included_are_refreshed(tmp_path, monkeypatch):
    """宣言が同じでも、試験用の部品を入れていない頃の記録は使わない。消して作り直しはしない。"""
    from backend.domain.toolchain import platform_stamp
    item = coordinator(tmp_path)
    (item.workspace / "pyproject.toml").write_text(
        "[project]\nname = 'app'\n[dependency-groups]\ndev = ['pytest']\n", encoding="utf-8")
    kept = item.workspace / ".venv/keep"
    kept.parent.mkdir()
    kept.touch()
    item.marker.write_text(f"{dependency_digest(item.workspace)} {platform_stamp()}", encoding="utf-8")
    calls = []

    async def install(*args, **kwargs):
        calls.append(1)
        return []

    monkeypatch.setattr("backend.worker.dependency_coordinator.toolchain_runner.install", install)
    assert not item.ready()
    assert asyncio.run(item.install())["status"] == "installed"
    assert item.ready() and kept.exists()
    assert asyncio.run(item.install())["status"] == "unchanged" and calls == [1]
