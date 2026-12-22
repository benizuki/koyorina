# Koyorina 開発ガイド

対話で仕様を作り、AIがWebアプリを生成し、プレビューと公開まで行うアプリ。
この文書は「どこを見ればよいか」の地図。機能の仕様は [README.md](README.md)、配備は [setup/README.md](setup/README.md) と `docs/deployment/` が正。

**構成・処理の流れ・下の入口表が変わる変更をしたら、この文書も同じ変更で直す。** ファイル一覧や行番号は書かない（検索で分かり、すぐ古くなる）。

## 最初に区別すること

このリポジトリには「Koyorina本体」と「生成アプリに渡す材料」が同居している。

| 場所 | 何か |
|---|---|
| `backend/`（`conventions/` を除く）, `frontend/` | Koyorina本体 |
| `backend/conventions/` | 生成アプリの規約（`AGENTS.md`）と雛形（`scaffold/`）。**本体を開発するときの規約ではない** |
| `Skills/` | 生成AIに配る手順書と雛形。本体の開発用スキルではない |
| `docker/preview-runtime/`, `docker/publication/` | 生成アプリをプレビュー・公開で動かすための材料 |

## 全体像

```text
frontend (Vue) ── /api ──> 管理アプリ backend/main.py ── PostgreSQL
                             ├─> 生成controller  worker/controller.py ──> 生成エージェント worker/agent.py
                             ├─> プレビューcontroller  worker/preview_controller.py ──> プレビューPod
                             └─> 公開controller  worker/publication_controller.py ──> ビルド・公開Pod
```

- 管理アプリはコードを生成・実行しない。クラスタは読み取りだけ（`core/cluster.py`）で、作成や削除は各controllerの決まったAPIに頼む。
- 管理アプリからの呼び出し口は `core/generation_client.py`、`core/preview_backend.py`、`core/publication_client.py`。
- イメージは3つ: app（管理アプリと各controller）、agent、preview-runtime。
- 実行形態は2つあり、片方だけ直すと差が出る。

| | k3s（Helm） | Docker Compose（1人用のお試し） |
|---|---|---|
| 定義 | `setup/helm/koyorina/` | `compose.yaml` |
| 生成 | 利用者・テナントごとのPod | 常駐1つ。`worker/compose_agent.py` が起動役 |
| プレビュー | `preview_backend.py` の `ControllerBackend` | 同 `DockerBackend`（`core/preview_runtime.py`） |
| 公開 | `worker/publication_controller.py` | `worker/compose_publication.py` |

## backend の役割分担

- `api/`: ルーター。入力検証、権限確認、DB操作、controllerの呼び出し。`main.py` で登録する。
- `domain/`: 業務ルール、入出力の型、AIへの指示文、検査。管理アプリとworkerの両方が使う。
- `core/`: DBモデル（`db.py`）、認証、外部・内部サービスとの通信、暗号化。
- `worker/`: 管理アプリとは別プロセス。**`api/`・`core/`・`domain/`・`main.py` から import しない。**
- `config/settings.py`: 管理アプリの設定。各controllerとagentは、それぞれのファイルに自分の設定クラスを持つ。
- `migrations/versions/`: 連番のAlembic。`db.py` を変えたら追加する。

## 生成1回の流れ

1. `api/generation.py` の `dispatch` が権限、モデル、担当、モードを決めて `GenerationJob` を作り、controllerへ送る。
2. `worker/controller.py` がエージェントを用意して中継する。
3. `worker/agent.py` の `Agent.generate` が次の順に進める（任意の工程は設定時だけ）。
   - 担当の自動選定 → 計画（必要なら承認待ち）→ 実装。独立テストの作成は実装と並行
   - 実装は `codex_phased` / `gemini_phased` / `claude_phased` / `openai_compatible_phased` に分かれる
   - `verify_and_repair` で依存導入・検査・修復 → セキュリティ審査・レビュー → 任意の再修復 → 履歴に記録
4. 画面は進捗を取得し、`api/generation.py` の `refresh` / `apply_status` が結果をDBへ反映する。

## 目的別の入口

パスは `backend/` または `frontend/src/` から。テストは `backend/tests/` の `test_*.py`。

| やりたいこと | backend | frontend | テスト |
|---|---|---|---|
| 生成の流れ・履歴 | `api/generation.py`, `worker/agent.py`, `domain/generation.py` | `ChatPanel.vue`, `useGeneration.ts` | `generation_api`, `codex_generation` |
| マルチモデルの工程・担当 | `domain/multi_model.py`, `worker/agent.py`, `api/system_settings.py` | `SystemGenerationRoles.vue`, `GenerationChecks.vue` | `multi_model`, `role_efforts`, `automatic_generation` |
| モード・予算・秘密値の検査 | `domain/generation_policy.py`, `core/model_prices.py` | `SystemGenerationRoles.vue` | `generation_policy`, `model_prices` |
| セキュリティ審査 / 独立テスト | `domain/security_review.py` / `domain/acceptance.py` | `GenerationChecks.vue` | `security_review` / `independent_tests` |
| 生成元ごとの挙動 | `core/codex_bridge.py`, `worker/gemini_generation.py`, `worker/claude_agent.py`, `worker/openai_compatible_agent.py` | — | `codex_generation`, `gemini_generation`, `claude_agent`, `openai_compatible_agent` |
| 生成後の依存導入・検査 | `domain/toolchain.py`, `worker/toolchain_runner.py`, `worker/self_checks.py` | `GenerationChecks.vue` | `toolchain`, `self_checks` |
| 生成アプリの作り方・見た目 | `conventions/`, `Skills/`（ルート） | — | `conventions_source`, `generation_components` |
| 生成AIの設定・APIキー | `domain/system_llm.py`, `domain/system_gemini.py`, `domain/tenant_llm.py` と対応する `api/`、Claudeのモデル一覧は `core/claude_models.py` | `SystemLlm*.vue`, `SystemGemini.vue`, `TenantAiSettings.vue` | `system_llm`, `system_gemini`, `tenant_llm`, `claude_models` |
| プロジェクト・仕様・ヒアリング | `api/projects.py`, `domain/projects.py`, `domain/interview.py`, `api/spec_review.py` | `HomeView.vue`, `SpecDocuments.vue`, `RequirementsInterview.vue` | `projects`, `spec_review`, `interview_schema` |
| プレビュー | `api/preview.py`, `core/preview_backend.py`, `worker/preview_controller.py`, `domain/preview.py` | `PreviewControls.vue`, `usePreview.ts` | `preview*` |
| 公開・ビルド | `api/publication.py`, `domain/publication.py`, `worker/publication_controller.py` | `PublicationPanel.vue`, `PublicationOperations.vue` | `publication`, `compose_publication` |
| 生成アプリのURLと本人確認 | `domain/app_hosts.py`, `core/app_session.py`, `api/app_handoff.py`, `api/app_proxy.py`, `api/published_proxy.py` | — | `app_hosts`, `relay_paths` |
| 処理の流れ図・全体解析 | `domain/source_*.py`, `domain/flow_analysis.py`, `api/project_structure.py` | `SourceFlow.vue`, `useStructure.ts` | `source_flow`, `flow_analysis` |
| 利用者・テナント・権限 | `api/masters.py`, `domain/roles.py`, `core/auth.py` | `MasterAdmin.vue`, `TenantAdmin.vue` | `masters`, `tenants`, `tenant_admins` |
| Googleドライブ連携 | `api/google_*.py`, `core/drive_*.py`, 仕様は `docs/google-drive-broker.md` | `*GoogleDrive.vue` | `google_*` |
| Helm・配備 | `setup/helm/koyorina/`（ルート） | — | `deployment_config`, `manifests`, `portability` |

frontendの画面は実質 `HomeView.vue` 1枚で、開発中の画面は `DevelopWorkspace.vue`。API呼び出しは `composables/useApi.ts` の `api()`、共通の型は `types.ts`。

## コマンド

リポジトリのルートで実行する。

```sh
.venv/bin/python -m pytest -q backend/tests/test_multi_model.py   # 関係するテストだけ
.venv/bin/python -m pytest -q                                     # 全体
npm --prefix frontend run typecheck                               # 型検査
npm --prefix frontend run build                                   # 型検査とビルド
npm --prefix frontend run check:contrast                          # 配色を変えたとき
python3 setup/conventions/sync.py --check                         # 雛形のずれを確認（--check なしで揃える）
make helm-lint                                                    # Helmチャートの検査
make compose-up                                                   # Compose版を起動（localhost:8080）
```

- APIテストの多くは実PostgreSQLが必要。`KOYORINA_TEST_DATABASE_URL` に、移行済みのテスト専用DB（localhost）を指定する。**未指定だとスキップされるので、「全部通った」と判断しない。**
- 開発サーバーはbackendが8080、Viteが5173（`frontend/vite.config.ts` が `/api` などを中継する）。

## 一緒に直すもの・間違えやすい点

- **配色**: 正は `frontend/src/styles/tokens.css` と `main.ts` のテーマ色。変更後に `setup/conventions/sync.py` で雛形と `Skills/` へ配る。
- **共通部品**: 正は `backend/conventions/scaffold/`。対応する `Skills/` 側の写しを直接直さない（対象は `sync.py` の `MIRRORED`）。
- **イメージの更新範囲**: `backend/` と `Skills/` はappとagentの両方に入る。`domain/` や規約の変更は両方の再ビルドが要る。
- **agentのAPIを変える**: `worker/agent.py`、中継する `worker/controller.py`、呼び出す `api/` を揃える。
- **設定を増やす**: 設定クラスに加え、Helm（`values.yaml` と `templates/`）と `compose.yaml` にも要るか確認する。
- **backendに新しいパスの系統を足す**: `/api` 以外なら `frontend/vite.config.ts` の中継にも足す。
- **環境固有値を書かない**: ドメイン、内部ホスト、GCPプロジェクトなどは設定から渡す（一部を `test_portability.py` が検査する）。
- **依存**: 宣言は `pyproject.toml`、固定は `uv.lock`。両方を揃える（イメージのビルドは `--locked`）。下限の更新は `setup/dependencies.py`。
- **AIの出力と生成コードは信頼しない**: 型で検証し、管理アプリではimportも実行もしない。秘密値やソース本文をログに出さない。
- 画面の文言、コメント、コミットメッセージは日本語。
