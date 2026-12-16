"""環境ごとに変わる値の唯一の置き場を読む。

イメージの置き場・アプリ名は、Makefile（ビルド・push）と contrib/observability の
スクリプトから要る。同じ値をそれぞれに書くと、片方だけ直した状態が生まれる。
ここを通すことで、直す場所が1つに決まる。クラスタへの配備設定はHelmのvaluesが持つ。

標準ライブラリだけで動かす。依存を入れずに実行できることが要る。

    python setup/environments/load.py               # dev の値を KEY=value で並べる
    python setup/environments/load.py prod
    python setup/environments/load.py prod --value REGISTRY
    python setup/environments/load.py dev --format shell   # sh の eval 用
"""
import argparse
import re
import shlex
from pathlib import Path
from string import Template

DIRECTORY = Path(__file__).resolve().parent
DEFAULT = "dev"
LINE = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=(?P<value>.*)$")


def names() -> list[str]:
    return sorted(path.stem for path in DIRECTORY.glob("*.env"))


def values(name: str = DEFAULT) -> dict[str, str]:
    """1つの環境の値。書き方を間違えたら黙って無視せず、その場で止める。"""
    if name not in names():
        raise SystemExit(f"環境 {name} がありません。あるのは: {', '.join(names())}")
    result: dict[str, str] = {}
    for number, raw in enumerate((DIRECTORY / f"{name}.env").read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LINE.match(line)
        if not match:
            raise SystemExit(f"{name}.env:{number}: KEY=value の形で書いてください: {raw}")
        result[match["key"]] = match["value"].strip()
    # 置き場は環境で持ち方が違う。GCPはArtifact Registry（IMAGE_ROOT）、
    # 手元のk3sは自前のレジストリ（REGISTRY）。使う側で毎回分岐させない。
    root = result.get("IMAGE_ROOT") or result.get("REGISTRY", "")
    # Build/push callers need one resolved key.
    result["IMAGE_ROOT"] = root
    return result


def required(name: str, key: str) -> str:
    """空のまま使わせない。空で配備すると、名前の無いホストや置き場を指しに行く。"""
    value = values(name).get(key, "")
    if not value:
        raise SystemExit(f"{name}.env の {key} が空です。値を入れてから実行してください。")
    return value


def render(text: str, name: str = DEFAULT) -> str:
    """${KEY} を環境の値へ置き換える。知らない鍵が残っていたら止める。"""
    filled = Template(text).safe_substitute(values(name))
    unresolved = sorted(set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)\}", filled)))
    if unresolved:
        raise SystemExit(f"{name}.env に無い値が使われています: {', '.join(unresolved)}")
    return filled


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", nargs="?", default=DEFAULT, choices=names())
    parser.add_argument("--value", help="この鍵の値だけを出す。")
    parser.add_argument("--format", choices=["env", "shell"], default="env")
    args = parser.parse_args()
    if args.value:
        print(required(args.environment, args.value))
        return
    for key, value in values(args.environment).items():
        print(f"{key}={value}" if args.format == "env" else f"export {key}={shlex.quote(value)}")


if __name__ == "__main__":
    main()
