"""生成アプリのバックエンド用。認証情報とモデルは実行環境からのみ取得する。"""
from functools import lru_cache
import os

from pydantic import BaseModel


class GeminiUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _client():
    from google import genai
    return genai.Client()


async def generate(contents, *, schema: type[BaseModel] | None = None):
    model = os.getenv("GEMINI_MODEL", "").strip()
    if not model:
        raise GeminiUnavailable("管理者に Gemini の設定を依頼してください。")
    from google.genai import errors, types

    try:
        config = types.GenerateContentConfig(
            http_options=types.HttpOptions(timeout=60000, retry_options=types.HttpRetryOptions(attempts=3)))
        if level := os.getenv("GEMINI_THINKING_LEVEL", "").strip():
            config.thinking_config = types.ThinkingConfig(thinking_level=level)
        if schema:
            config.response_mime_type = "application/json"
            config.response_schema = schema
        result = await _client().aio.models.generate_content(model=model, contents=contents, config=config)
        if not result.text:
            raise GeminiUnavailable("Gemini から回答を取得できませんでした。")
        return schema.model_validate_json(result.text) if schema else result.text
    except GeminiUnavailable:
        raise
    except errors.APIError as exc:
        message = {403: "管理者に Gemini の利用権限を確認してください。",
                   429: "利用制限に達しました。時間をおいて再試行してください。"}.get(
                       exc.code, "Gemini への問い合わせに失敗しました。")
        raise GeminiUnavailable(message) from None
    except Exception:
        raise GeminiUnavailable("Gemini の設定または回答を確認してください。") from None
