"""1回の生成で使ったトークンを、生成元を問わず足していく入れ物。

生成元はそれぞれ使用量を「最後に」返す作りで、途中で失敗すると、そこまでに
使ったぶんが返らずに消えていた（推論の途中で落ちた Claude など）。
使用量が分かった時点で charge() で足しておき、失敗したときはこの合計を記録する。
成功したときは、これまでどおり各生成元が返した値を使う（ここと二重に数えない）。

生成ごとの入れ物は contextvars で持つ。生成元の関数の引数を増やさずに済み、
同じ Pod で別の生成が走っても混ざらない。
"""
from __future__ import annotations

import contextvars

_current: contextvars.ContextVar[dict | None] = contextvars.ContextVar("koyorina_usage", default=None)


def start() -> dict:
    """この生成の入れ物を作る。返した辞書に合計が溜まる。"""
    spent: dict = {}
    _current.set(spent)
    return spent


def charge(usage) -> None:
    """使用量を足す。生成の外（入れ物が無いとき）や空の値なら何もしない。"""
    spent = _current.get()
    if spent is None or not isinstance(usage, dict):
        return
    for key, value in usage.items():
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            spent[key] = spent.get(key, 0) + value


# 消費の数え方。名前の揺れも、入れ子の有無も、ここだけで吸収する。
TOKEN_ALIASES = {"input_tokens": ("inputTokens", "input_tokens", "promptTokens", "prompt_tokens"),
                 "output_tokens": ("outputTokens", "output_tokens", "completionTokens",
                                   "completion_tokens"),
                 "cached_tokens": ("cachedInputTokens", "cached_input_tokens", "cachedTokens",
                                   "cached_tokens"),
                 "total_tokens": ("totalTokens", "total_tokens")}


def token_counts(payload, section: str = "") -> dict:
    """消費の数を取り出す。見つからなければ空を返す。

    入れ子（tokenUsage.total）でも、平ら（tokenUsage 直下）でも拾う。
    CLIの版で形が変わるところなので、1か所に寄せて、外したら空が返るだけにする
    （0.155.1 で実際に変わり、条件を固く書いていたため消費が丸ごと0になった）。
    """
    if not isinstance(payload, dict):
        return {}
    source = payload.get(section) if section else payload
    if not isinstance(source, dict):
        # 入れ子が無い版。直下に数が並んでいることがある。
        source = payload if section == "total" else None
    if not isinstance(source, dict):
        return {}
    counts = {}
    for target, names in TOKEN_ALIASES.items():
        value = next((source.get(name) for name in names if isinstance(source.get(name), int)), None)
        if value is not None and value >= 0:
            counts[target] = value
    return counts if any(counts.values()) else {}
