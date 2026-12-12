---
name: webapp-auth-security
description: Koyorinaの本人確認、権限、監査を実装・変更するときに必ず参照すること。
---

# Koyorina の本人確認

- ログインは基盤が担当する。独自のログイン画面、OAuth、認証を省略する設定は作らない。旧 assets のログイン処理は使用しない。
- 新規アプリは backend.core.koyorina_auth.current_user を全業務 API の共通依存関係にする。Drive のルーターにも dependencies=[Depends(current_user)] を指定する。公開するのは機密を含まないヘルスチェックなど仕様上必要な範囲に限る。
- 利用者 ID をキーに業務データへの権限を毎回確認する。管理者操作はサーバーで制限し、画面で隠すだけにしない。
- 秘密情報、ヘッダー、メール、業務データをログに残さない。未認証は 401、認証済みで権限不足は 403。既存の本人確認が同じ条件を満たす場合は維持する。
