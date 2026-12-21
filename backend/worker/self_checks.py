"""生成の途中で、モデルが自分のコードを確かめるための道具。

渡すのは基盤が決めた固定の検査だけで、任意のコマンドは受け取らない。閉じ込め
（通信なし、/data と資格情報は見えない）も最後の自動検査と同じものを使う。
ここで通っても合格にはしない。合否は、生成が終わってから基盤が検査して決める。
"""
import time
from pathlib import Path

from backend.domain.toolchain import split_native_binding
from backend.worker import toolchain_runner
from backend.worker.dependency_coordinator import DependencyCoordinator

# 検査の時間も1回の生成の制限時間に入る。使い切らせないよう、回数と合計時間で止める。
MAX_RUNS = 6
MAX_SECONDS = 300
KEY = "self-checks"
CHECKS = {"types": "画面の型検査", "build": "画面のビルド", "tests": "アプリの試験（pytest）"}
STOP = "これ以上 run_checks を呼ばずに作業を終えてください。Koyorina が最後に検査します。"


def check_tool(workspace: Path, cache: Path, coordinator: DependencyCoordinator, progress,
               clock=time.monotonic):
    runs, spent, unavailable = 0, 0.0, False

    executed = []

    def report(message, failed=False, check=None):
        if check:
            executed.append(check)
        # 最後の自動検査の結果（progress.checks）には書かない。
        progress.record("command", f"作成途中の確認: {message}", key=KEY,
                        state="failed" if failed else "done" if check else "running")

    async def run() -> dict:
        nonlocal runs, spent, unavailable
        if unavailable or runs >= MAX_RUNS or spent >= MAX_SECONDS:
            return {"status": "unavailable", "reason": STOP}
        # 導入の回数は最後の検査と共有している。ここから暗黙に使わない。
        if not coordinator.ready():
            return {"status": "not_ready",
                    "reason": "依存が未導入か、宣言が変わっています。app_forge_install_dependencies を先に呼んでください。"
                              "導入が stopped を返した場合は、run_checks を使わずに作業を終えてください。"}
        runs += 1
        executed.clear()
        started = clock()
        try:
            if await toolchain_runner.sandbox_problem(workspace, cache):
                unavailable = True
                return {"status": "unavailable", "reason": STOP}
            native, problems = split_native_binding(
                await toolchain_runner.verify(workspace, report=report, cache=cache))
        finally:
            spent += clock() - started
        if native:
            # 道具が環境に合わない失敗。アプリを直させない（最後の検査が入れ直す）。
            unavailable = True
            if not problems:
                return {"status": "unavailable", "reason": STOP}
        # 飛ばした検査を黙っていると、モデルは「試験も通った」と報告する（実際に起きた）。
        skipped = [name for key, name in CHECKS.items() if key not in executed]
        result = {"status": "failed" if problems else "passed", "problems": problems,
                  "executed": [name for key, name in CHECKS.items() if key in executed], "skipped": skipped}
        if skipped:
            result["note"] = "skipped の検査は実行していません。通ったと報告しないでください。"
        return result

    return run
