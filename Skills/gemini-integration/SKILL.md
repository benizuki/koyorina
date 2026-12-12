---
name: gemini-integration
description: 生成アプリでGeminiによるOCR、文章生成、要約、構造化抽出を実装する場合に必ず参照すること。
---

# 生成アプリの Gemini

- llm.available が true のときだけ実装し、google-genai を dependencies に加える。アプリ生成用のモデルや資格情報を使わない。
- 新規実装は backend.core.koyorina_gemini.generate(contents, schema=出力型) を await する。出力型は Pydantic モデルを渡し、構造化しないときは省略する。PDF・画像は types.Part.from_bytes を使用し、種類とサイズを検証する。
- GeminiUnavailable は機能単位で 503 として案内する。生成結果は人が確認・修正した後に保存する。API キー、入力内容やモデルの回答をログに出さない。
