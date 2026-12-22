"""生成モデルへ渡す能力の境界。ここが崩れるとワークスペース外へ手が届く。"""
import pytest
from backend.domain.workspace_tools import collect_sources, list_sources, read_source, write_source


def test_dependency_proxy_is_passed_only_to_downloads(tmp_path, monkeypatch):
    import asyncio
    from backend.worker import toolchain_runner

    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "package.json").write_text("{}", encoding="utf-8")
    calls = []
    proxy = "http://proxy.example.test:8080"
    monkeypatch.setenv("NO_PROXY", "localhost,.corp.example")

    async def run(_workspace, step, environment, _timeout, **_kwargs):
        calls.append((step.argv, environment))
        return (1, proxy) if step.network else (0, "")

    monkeypatch.setattr(toolchain_runner, "_run", run)
    failures = asyncio.run(toolchain_runner.install(tmp_path, {"KOYORINA_PACKAGE_PROXY": proxy}))
    assert [args[0:2] for args, _ in calls] == [["uv", "venv"], ["uv", "pip"], ["npm", "install"]]
    assert "HTTPS_PROXY" not in calls[0][1]
    for _, env in calls[1:]:
        assert env["HTTP_PROXY"] == env["https_proxy"] == env["NPM_CONFIG_HTTPS_PROXY"] == proxy
        assert env["NO_PROXY"] == env["no_proxy"] == "localhost,.corp.example"
        assert "KOYORINA_PACKAGE_PROXY" not in env
    assert len(failures) == 2 and all(proxy not in failure for failure in failures)

    calls.clear()
    asyncio.run(toolchain_runner.install(tmp_path, {}))
    assert all("HTTPS_PROXY" not in env for _, env in calls)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    (root / "backend").mkdir(parents=True)
    (root / "backend" / "main.py").write_text("x = 1\n")
    (tmp_path / "secret.txt").write_text("外部の秘密")
    return root


@pytest.mark.parametrize("path", [
    "../secret.txt", "../../etc/passwd", "/etc/passwd", "backend/../../secret.txt",
    "backend/main.py/../../../secret.txt", ".env", ".ssh/id_rsa", "backend/main.exe",
])
def test_paths_outside_the_workspace_are_refused(workspace, path):
    assert write_source(workspace, path, "x")["status"] == "rejected"
    assert read_source(workspace, path)["status"] == "rejected"
    assert not (workspace.parent / "secret.txt").read_text() == "x"


def test_symlinks_are_refused(workspace):
    (workspace / "backend" / "link.py").symlink_to(workspace.parent / "secret.txt")
    assert read_source(workspace, "backend/link.py")["status"] == "rejected"
    assert write_source(workspace, "backend/link.py", "x")["status"] == "rejected"
    assert (workspace.parent / "secret.txt").read_text() == "外部の秘密"


def test_unwritable_sources_are_refused_instead_of_raising(workspace):
    assert write_source(workspace, "frontend/src/App.ts", "x")["status"] == "written"
    assert write_source(workspace, "frontend/src/App.ts/util.ts", "x")["status"] == "rejected"
    (workspace / "backend/folder.py").mkdir(parents=True)
    assert write_source(workspace, "backend/folder.py", "x")["status"] == "rejected"
    assert write_source(workspace, "backend/bad.py", "\ud800")["status"] == "rejected"


def test_write_read_and_list(workspace):
    assert write_source(workspace, "frontend/src/App.vue", "<template/>")["status"] == "written"
    assert read_source(workspace, "frontend/src/App.vue")["text"] == "<template/>"
    assert read_source(workspace, "backend/missing.py")["status"] == "missing"
    listed = list_sources(workspace)
    assert listed["files"] == ["backend/main.py", "frontend/src/App.vue"]


def test_oversized_and_generated_output_are_excluded(workspace):
    assert write_source(workspace, "backend/big.py", "x" * 200_001)["status"] == "rejected"
    (workspace / "frontend" / "node_modules" / "pkg").mkdir(parents=True)
    (workspace / "frontend" / "node_modules" / "pkg" / "index.js").write_text("//")
    (workspace / "AGENTS.md").write_text("規約")
    # 依存物と規約は成果物ではない。一覧にも出さない。
    assert list_sources(workspace)["files"] == ["backend/main.py"]


def test_the_download_holds_what_the_file_tab_shows(workspace):
    (workspace / "frontend" / "node_modules").mkdir(parents=True)
    (workspace / "frontend" / "node_modules" / "index.js").write_text("//")
    (workspace / "AGENTS.md").write_text("規約")
    (workspace / ".env").write_text("SECRET=1")
    (workspace / "backend" / "link.py").symlink_to(workspace.parent / "secret.txt")
    collected = collect_sources(workspace)
    assert collected["files"] == [{"path": "backend/main.py", "content": "x = 1\n"}]
    assert collected["truncated"] is False
    # シンボリックリンクは一覧に名前だけ出るが、開けないのでZIPにも入れない。
    assert list_sources(workspace)["files"] == ["backend/link.py", "backend/main.py"]


def test_check_sources_reports_syntax_errors_and_missing_required_files(workspace):
    """自分でコマンドを流せないエージェントのために、受け取れない理由を先に返す。"""
    from backend.domain.workspace_tools import check_sources
    write_source(workspace, "backend/main.py", "def broken(:\n    pass\n")
    write_source(workspace, "frontend/package.json", "{invalid}")
    problems = check_sources(workspace)["problems"]
    assert any(p.startswith("backend/main.py:1:") and "構文" in p for p in problems)
    assert any(p.startswith("frontend/package.json:1:") for p in problems)
    assert any("frontend/src/app.vue: 必須ファイル" in p for p in problems)

    write_source(workspace, "backend/main.py", "app = 1\n")
    write_source(workspace, "frontend/package.json", '{"name":"app","scripts":{"build":"vite build"}}')
    write_source(workspace, "frontend/src/app.vue", "<template><div /></template>")
    write_source(workspace, "pyproject.toml", '[project]\nname = "ledger"\nversion = "0.1.0"\nrequires-python = ">=3.14"\ndependencies = ["fastapi>=0.141", "uvicorn[standard]>=0.34"]\n')
    assert check_sources(workspace) == {"status": "ok", "problems": []}


def test_tsconfig_may_carry_comments_but_package_json_may_not(workspace):
    """tsconfigはコメント付きで配られるのが普通。厳密なJSONで弾くと正しい生成物を落とす。"""
    from backend.domain.generation import parse_json_source
    from backend.domain.workspace_tools import check_sources
    tsconfig = '{\n  /* Bundler mode */\n  "moduleResolution": "bundler", // 既定\n  "strict": true,\n}\n'
    write_source(workspace, "frontend/tsconfig.json", tsconfig)
    write_source(workspace, "backend/main.py", "app = 1\n")
    write_source(workspace, "frontend/package.json", '{"name":"app","scripts":{"build":"vite build"}}')
    write_source(workspace, "frontend/src/app.vue", "<template><div /></template>")
    write_source(workspace, "pyproject.toml", '[project]\nname = "ledger"\nversion = "0.1.0"\nrequires-python = ">=3.14"\ndependencies = ["fastapi>=0.141", "uvicorn[standard]>=0.34"]\n')
    assert check_sources(workspace)["problems"] == []

    # 文字列の中は触らない。URLの // を消すと、通るはずのものが壊れる。
    parse_json_source("frontend/tsconfig.json", '{"url": "https://example.com/a/*b*/"}')
    with pytest.raises(ValueError):
        parse_json_source("frontend/package.json", '{"name": "app", // 説明\n}')


def test_check_sources_requires_frontend_build_and_non_404_root(workspace):
    from backend.domain.workspace_tools import check_sources
    write_source(workspace, "backend/main.py", "from fastapi import FastAPI\napp = FastAPI()\n")
    write_source(workspace, "frontend/package.json", '{"name":"app"}')
    write_source(workspace, "frontend/src/app.vue", "<template><div /></template>")
    write_source(workspace, "pyproject.toml", '[project]\nname = "ledger"\nversion = "0.1.0"\nrequires-python = ">=3.14"\ndependencies = ["fastapi>=0.141", "uvicorn[standard]>=0.34"]\n')
    problems = check_sources(workspace)["problems"]
    assert any("vite build" in problem for problem in problems)
    assert any("GET /" in problem for problem in problems)

    write_source(workspace, "backend/main.py",
                 "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/')\ndef index(): return 'ok'\n")
    write_source(workspace, "frontend/package.json", '{"scripts":{"build":"vue-tsc --noEmit && vite build"}}')
    write_source(workspace, "frontend/tsconfig.json", '{"compilerOptions":{"strict":true}}')
    assert check_sources(workspace) == {"status": "ok", "problems": []}


def test_gemini_also_gets_the_checks_run_for_it(tmp_path, monkeypatch):
    """Geminiはコマンドを実行できない。だからこそ、検査は基盤が走らせる。

    Codexと段階の分け方は違うが、「基盤が確かめて、落ちた内容を戻す」ところは同じ。
    モデルの「通りました」で先へ進めない。
    """
    import asyncio
    from uuid import uuid4
    from backend.worker import toolchain_runner
    from backend.worker.agent import Agent, AgentSettings, GenerationInput
    from backend.tests.test_projects import INPUT

    rounds = []

    async def verify(workspace, report=None, cache=None):
        rounds.append(1)
        return ["$ vite build\n(終了コード 1)\nsrc/app.vue(9,1): error TS1005"] if len(rounds) == 1 else []

    async def available(*args, **kwargs):
        return ""

    monkeypatch.setattr(toolchain_runner, "verify", verify)
    monkeypatch.setattr(toolchain_runner, "install", lambda *a, **k: _empty())
    monkeypatch.setattr(toolchain_runner, "sandbox_problem", available)

    prompts = []

    async def fake_turn(workspace, model, specification, instruction, progress, **kwargs):
        prompts.append(kwargs.get("text"))
        return {"total_tokens": 5}

    monkeypatch.setattr("backend.worker.agent.gemini_turn", fake_turn)

    async def run():
        agent = Agent(AgentSettings(_env_file=None, user_id=uuid4(),
                                    token="test-only-" + "x" * 40, root=tmp_path,
                                    generator="gemini"))
        payload = GenerationInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT)
        workspace = agent.workspace_path(payload.project_id)
        workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 受け取り検査も修正ループで見る。空の作業場所だとそちらで毎回落ちるので、
        # 受け取れる最小のアプリを置き、ビルドの失敗だけを確かめる。
        from backend.tests.test_codex_generation import BUNDLE
        for item in BUNDLE["files"]:
            (workspace / item["path"]).parent.mkdir(parents=True, exist_ok=True)
            (workspace / item["path"]).write_text(item["content"], encoding="utf-8")
        usage = await agent.gemini_phased(payload, workspace, _Progress())
        # 生成1回 + 修正1回ぶんを合算して返す。
        assert usage == {"total_tokens": 10}
        assert prompts[0] is None
        assert "src/app.vue(9,1): error TS1005" in prompts[1]
        await agent.close()
    asyncio.run(run())
    assert len(rounds) == 2


async def _empty():
    return []


class _Progress:
    def record(self, *args, **kwargs):
        pass


def test_skill_files_are_read_only_from_the_distributed_set():
    from backend.domain.workspace_tools import read_skill_source

    guide = read_skill_source("vue-vuetify-frontend/SKILL.md")
    assert guide["status"] == "read" and "Vuetify" in guide["text"]
    assert "vue-vuetify-frontend/assets/package.json" in guide["files"]
    assert all(read_skill_source(path)["status"] == "read" for path in guide["files"])
    # Codexと同じ置き場の書き方や、スキル名だけでも読める。
    assert read_skill_source(".agents/skills/vue-vuetify-frontend/SKILL.md") == guide
    assert read_skill_source("vue-vuetify-frontend") == guide
    # 旧サンプルを含むスキルは手順書だけ。Codexへ配る範囲と同じ。
    assert read_skill_source("webapp-auth-security/SKILL.md")["files"] == []
    for path in ("webapp-auth-security/assets/backend/core/dev_auth.py", "../README.md", "/etc/passwd",
                 "vue-vuetify-frontend/../../README.md", ""):
        assert read_skill_source(path)["status"] == "missing", path


def test_skill_tool_never_follows_links(tmp_path, monkeypatch):
    from backend.domain.workspace_tools import read_skill_source

    skill = tmp_path / "skills/sample"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\ndescription: 見本\n---\n本文", encoding="utf-8")
    (tmp_path / "secret.md").write_text("secret")
    (skill / "link.md").symlink_to(tmp_path / "secret.md")
    monkeypatch.setenv("GENERATION_SKILLS_ROOT", str(tmp_path / "skills"))
    assert read_skill_source("sample/SKILL.md")["files"] == []
    assert read_skill_source("sample/link.md")["status"] == "missing"


def test_readable_skills_match_what_codex_receives(tmp_path):
    from backend.domain.generation import install_generation_skills, readable_skill_files

    install_generation_skills(tmp_path / "skills")
    installed = {path.relative_to(tmp_path / "skills").as_posix()
                 for path in (tmp_path / "skills").rglob("*") if path.is_file()}
    assert {path for path in installed if "__pycache__" not in path} == set(readable_skill_files())


def test_the_repair_loop_also_returns_acceptance_problems(tmp_path, monkeypatch):
    """ビルドが通っても、受け取れないものは修正ターンへ戻す。最後の検査で初めて落とさない。"""
    import asyncio
    from uuid import uuid4
    from backend.worker import toolchain_runner
    from backend.worker.agent import Agent, AgentSettings, GenerationInput
    from backend.tests.test_projects import INPUT
    from backend.tests.test_codex_generation import NO_ENTRY

    async def passes(*args, **kwargs):
        return []

    async def available(*args, **kwargs):
        return ""

    monkeypatch.setattr(toolchain_runner, "verify", passes)
    monkeypatch.setattr(toolchain_runner, "install", lambda *a, **k: _empty())
    monkeypatch.setattr(toolchain_runner, "sandbox_problem", available)
    requests = []

    async def repair(text):
        requests.append(text)
        main = workspace / "backend/main.py"
        main.write_text(main.read_text() + "@app.get('/')\ndef index(): return {}\n")
        return {"total_tokens": 1}

    agent = Agent(AgentSettings(_env_file=None, user_id=uuid4(),
                                token="test-only-" + "x" * 40, root=tmp_path))
    payload = GenerationInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT)
    workspace = agent.workspace_path(payload.project_id)
    for item in NO_ENTRY["files"]:
        (workspace / item["path"]).parent.mkdir(parents=True, exist_ok=True)
        (workspace / item["path"]).write_text(item["content"], encoding="utf-8")
    asyncio.run(agent.verify_and_repair(payload, workspace, _Progress(), repair=repair))
    assert len(requests) == 1 and "画面の入口" in requests[0] and "backend/main.py" in requests[0]


# ---- ビルド道具そのものが動かないとき（環境の問題）-----------------------------------------------

NATIVE = ("$ node_modules/.bin/vite build\n(終了コード 1)\nError: Cannot find module "
          "'@rollup/rollup-linux-x64-musl'. npm has a bug related to optional dependencies")


def native_agent(tmp_path, monkeypatch, outcomes):
    """verify の結果を順に返す Agent。モデルへの修正依頼と、入れ直しの回数を記録する。"""
    import asyncio
    from uuid import uuid4
    from backend.worker import toolchain_runner
    from backend.worker.agent import Agent, AgentSettings, GenerationInput
    from backend.tests.test_projects import INPUT
    from backend.tests.test_codex_generation import BUNDLE

    rounds = iter(outcomes)
    state = {"verify": 0, "installs": 0, "prompts": [], "events": []}

    async def verify(workspace, report=None, cache=None):
        state["verify"] += 1
        return next(rounds)

    async def install(*args, **kwargs):
        state["installs"] += 1
        return []

    async def available(*args, **kwargs):
        return ""

    monkeypatch.setattr(toolchain_runner, "verify", verify)
    monkeypatch.setattr(toolchain_runner, "install", install)
    monkeypatch.setattr(toolchain_runner, "sandbox_problem", available)

    class Recorder:
        def record(self, kind, message, **kwargs):
            state["events"].append((kind, message, kwargs.get("state")))

    agent = Agent(AgentSettings(_env_file=None, user_id=uuid4(), token="test-only-" + "x" * 40, root=tmp_path))
    payload = GenerationInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT)
    workspace = agent.workspace_path(payload.project_id)
    for item in BUNDLE["files"]:
        (workspace / item["path"]).parent.mkdir(parents=True, exist_ok=True)
        (workspace / item["path"]).write_text(item["content"], encoding="utf-8")

    async def repair(text):
        state["prompts"].append(text)
        return {"total_tokens": 1}

    asyncio.run(agent.verify_and_repair(payload, workspace, Recorder(), repair=repair))
    return state


def test_a_toolchain_that_cannot_start_is_reinstalled_by_koyorina_and_never_sent_to_the_model(tmp_path, monkeypatch):
    state = native_agent(tmp_path, monkeypatch, [[NATIVE], []])
    assert state["prompts"] == []                       # モデルに直させない
    assert state["verify"] == 2 and state["installs"] == 2  # 入れ直して、もう一度検査した
    assert ("command", "実施した検査は合格です。未実施の項目があります。", "done") in state["events"]


def test_if_reinstalling_does_not_help_it_is_reported_as_an_environment_problem(tmp_path, monkeypatch):
    state = native_agent(tmp_path, monkeypatch, [[NATIVE], [NATIVE], [NATIVE]])
    assert state["prompts"] == [] and state["verify"] == 2  # 同じものを何度も回さない
    report = [message for kind, message, st in state["events"] if st == "failed"]
    assert any("アプリの不具合ではない" in message and "コードは直していません" in message for message in report)


def test_real_application_errors_still_go_to_the_model_while_the_native_failure_is_set_aside(tmp_path, monkeypatch):
    real = "$ vue-tsc --noEmit\n(終了コード 2)\nsrc/App.vue(9,1): error TS1005"
    state = native_agent(tmp_path, monkeypatch, [[NATIVE, real], [NATIVE, real], []])
    assert len(state["prompts"]) == 1
    assert "TS1005" in state["prompts"][0] and "rollup-linux-x64-musl" not in state["prompts"][0]


def test_the_repair_prompt_forbids_swapping_the_toolchain():
    from backend.domain.generation import verification_repair_prompt
    text = verification_repair_prompt(["x"])
    assert "Never change the build toolchain" in text and "overrides" in text


@pytest.mark.parametrize("source", [
    "from fastapi import UploadFile\nasync def upload(file: UploadFile): pass",
    "from fastapi import File as InputFile\nfile = InputFile(...)",
    "import fastapi as api\nfield = api.Form()",
    "async def submit(request): return await request.form()",
    "from fastapi.security import OAuth2PasswordRequestForm\nform = OAuth2PasswordRequestForm",
])
def test_form_dependencies_checked_before_preview(workspace, source):
    from backend.domain.workspace_tools import check_sources

    write_source(workspace, "backend/main.py", "app = 1")
    write_source(workspace, "frontend/package.json", '{"scripts":{"build":"vite build"}}')
    write_source(workspace, "frontend/src/app.vue", "<template><div /></template>")
    manifest = '[project]\ndependencies = ["fastapi", "uvicorn"]'
    write_source(workspace, "pyproject.toml", manifest)
    write_source(workspace, "backend/routes.py", "from fastapi import File\n# File()\nasync def post(request): return await request.json()")
    assert check_sources(workspace)["status"] == "ok"
    write_source(workspace, "backend/routes.py", source)
    assert "python-multipart" in check_sources(workspace)["problems"][0]
    write_source(workspace, "pyproject.toml", manifest[:-1] + ', "python-multipart>=0.0.36,<0.1"]')
    assert check_sources(workspace)["status"] == "ok"


def test_edits_change_one_unambiguous_place_only(tmp_path):
    from backend.domain.workspace_tools import edit_source

    target = tmp_path / "backend/main.py"
    target.parent.mkdir()
    target.write_bytes("値 = 1\r\nx = 1\r\nx = 1\r\naaa\r\n".encode())
    before = target.read_bytes()
    for old, new in (("x = 1", "x = 2"), ("aa", "b"), ("無い", "b"), ("", "b"), ("値", "値")):
        assert edit_source(tmp_path, "backend/main.py", old, new)["status"] == "rejected", old
    assert edit_source(tmp_path, "backend/main.py", "値", "\ud800")["status"] == "rejected"
    assert target.read_bytes() == before
    assert edit_source(tmp_path, "backend/none.py", "a", "b")["status"] == "missing"
    assert edit_source(tmp_path, "../main.py", "a", "b")["status"] == "rejected"
    assert edit_source(tmp_path, "backend/main.py", "値 = 1", "値 = 2")["line"] == 1
    assert target.read_bytes() == before.replace("値 = 1".encode(), "値 = 2".encode())


def test_search_stays_inside_the_application(tmp_path):
    from backend.domain.workspace_tools import MAX_MATCHES, search_sources

    root = tmp_path / "app"
    (root / "backend").mkdir(parents=True)
    (root / "frontend/node_modules/x").mkdir(parents=True)
    (tmp_path / "secret.py").write_text("NEEDLE outside")
    (root / "backend/link.py").symlink_to(tmp_path / "secret.py")
    (root / "frontend/node_modules/x/index.js").write_text("NEEDLE")
    (root / "backend/main.py").write_text("x" * 1000 + "Needle" + "y" * 1000 + "\n(a+)+$\n")
    found = search_sources(root, "needle")["matches"]
    assert [item["path"] for item in found] == ["backend/main.py"]
    assert "Needle" in found[0]["text"] and len(found[0]["text"]) <= 240
    assert search_sources(root, "(a+)+$")["matches"][0]["line"] == 2
    assert search_sources(root, " ")["status"] == "rejected"
    (root / "backend/many.py").write_text("needle\n" * (MAX_MATCHES + 1))
    result = search_sources(root, "needle")
    assert len(result["matches"]) == MAX_MATCHES and result["truncated"]


def test_a_failure_that_differs_only_in_duration_stops_the_repair(tmp_path, monkeypatch):
    state = native_agent(tmp_path, monkeypatch, [[f"E assert 1\n1 failed in 0.1{n}s"] for n in range(5)])
    assert len(state["prompts"]) == 1
