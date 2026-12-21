"""One policy boundary for model-requested dependency installation.

Models never choose a command, package, path, or registry.  They can only ask the
coordinator to validate the manifests in the current project and reconcile them.
"""
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from backend.domain.preview import dependency_digest
from backend.domain.toolchain import STALE_INSTALLS, platform_stamp, test_dependency_options
from backend.worker import toolchain_runner


def wipe_installed(workspace: Path) -> None:
    """導入の結果だけを消す。シンボリックリンクは辿らず、リンクそのものだけを外す。"""
    for relative in STALE_INSTALLS:
        path = workspace / relative
        if path.is_symlink():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=True)


def declared_state(workspace: Path) -> str:
    """導入の記録に使う、宣言の中身。試験用の依存も入れた導入かどうかを区別する。

    以前は試験用の依存を入れていなかった。宣言が同じでも、その記録のままでは使えない。
    """
    return dependency_digest(workspace) + ("+tests" if test_dependency_options(workspace) else "")


@dataclass
class DependencyCoordinator:
    workspace: Path
    cache: Path
    marker: Path
    source: object
    progress: object
    max_attempts: int = 3
    attempts: int = 0
    failures: list[str] = field(default_factory=list)

    def reset(self) -> None:
        """入れた部品を捨てて、次の install で最初から入れ直させる。"""
        wipe_installed(self.workspace)
        if self.marker.is_file():
            self.marker.unlink()

    def ready(self) -> bool:
        """今の宣言どおりの部品が、この環境向けに入っているか。導入はしない。"""
        return (self.marker.is_file() and self.marker.read_text(encoding="utf-8").strip()
                == f"{declared_state(self.workspace)} {platform_stamp()}")

    async def install(self) -> dict:
        digest = declared_state(self.workspace)
        # 記録は「宣言の中身 + 入れた環境」。宣言が同じでも、環境が変わったら使えない。
        stamp = f"{digest} {platform_stamp()}"
        installed = self.marker.read_text(encoding="utf-8").strip() if self.marker.is_file() else ""
        if installed == stamp:
            self.progress.record("status", "部品は前回と同じ構成なので、そのまま使います。")
            return {"status": "unchanged", "digest": digest, "problems": []}
        # 記録があるのに環境の部分が違う（旧形式の記録も同じ扱い）。以前の部品は別の環境向け。
        environment_changed = bool(installed) and installed.partition(" ")[2] != platform_stamp()
        if len(self.failures) >= 2 and self.failures[-1] == self.failures[-2]:
            return {"status": "stopped", "digest": digest,
                    "problems": ["同じ依存導入エラーが続いたため停止しました。"],
                    "latched": True}
        if self.attempts >= self.max_attempts:
            return {"status": "stopped", "digest": digest,
                    "problems": ["このジョブでの依存導入回数が上限に達しました。"],
                    "latched": True}
        self.attempts += 1
        if environment_changed:
            wipe_installed(self.workspace)
            self.progress.record("status", "実行環境が前回と変わったため、部品を入れ直します。")
        problems = await toolchain_runner.install(
            self.workspace, self.source, cache=self.cache,
            report=lambda message, failed=False: self.progress.record(
                "command", message, key="install", state="failed" if failed else "running"))
        signature = "\n".join(problems)
        if problems:
            self.failures.append(signature)
            self.progress.record("command", "一部の部品が取得できませんでした。",
                                 key="install", state="failed")
            repeated = len(self.failures) >= 2 and self.failures[-1] == self.failures[-2]
            return {"status": "stopped" if repeated else "failed", "digest": digest,
                    "problems": problems, "retryable": not repeated, "latched": False}
        self.marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.marker.write_text(stamp, encoding="utf-8")
        self.progress.record("command", "部品がそろいました。", key="install", state="done")
        return {"status": "installed", "digest": digest, "problems": []}
