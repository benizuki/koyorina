---
name: fastapi-backend
description: KoyorinaのFastAPI、業務API、SPA配信やテストを作成・変更する際に必ず参照すること。
---

# FastAPI の実装

- backend/main.py の app から起動する。pyproject.toml の dependencies に fastapi、uvicorn と使用するパッケージを宣言する。単独起動用の旧 assets/main.py や requirements.txt はコピーしない。
- 業務処理を API から分離し、入出力を Pydantic で検証する。業務データは database-management に従う。重複は DB 制約も設け、競合時はロールバックして 409 を返す。
- webapp-auth-security に従い、認証・権限を API 側で確認する。共通の SecurityHeadersMiddleware を組み込む。
- /healthz は機密を含まない JSON を返す。API を SPA のフォールバックより先に登録し、存在しない API は 404 とする。APP_BASE_PATH 配下でのアクセスも確認する。
- pytest と TestClient で未認証・権限不足・正常系・入力不正を試す。DB は一時領域を使い、外部サービスはテスト用の応答に置き換える。
