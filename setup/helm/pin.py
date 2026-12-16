"""Helmチャートの既定値（values.yaml）が指すKoyorinaのイメージdigestを差し替える。

イメージはdigestで固定する。tagだと、同じ名前のまま中身が入れ替わり、いま何が
動いているのか後から分からなくなるため。ただしその結果、pushしたあとに
digestを直さないと、helm upgrade は**前と同じ古いイメージを当て直す**。
画面は何も変わらず、何も失敗しないので、原因に気づきにくい。

手で書き換える運用をやめ、ここを通す。差し替えた結果は git diff に出るので、
「検証済みのdigestだけを当てる」という性質は変わらない。

    make pin                                         # push済みのTAGのdigestを調べて差し替える
    python setup/helm/pin.py --repository agent sha256:...   # digestを直接指定する
    python setup/helm/pin.py --check                 # 現在のdigestを表示する

本体・生成を実行するagent・生成アプリを動かすpreview-runtimeは別のイメージで、
別々に更新する。valuesで imageTag（または images.<名前>.tag）を指定した環境では
digestは使われない。
"""
import argparse
import re
from pathlib import Path

VALUES = Path(__file__).resolve().parent / "koyorina" / "values.yaml"
# CLIでは短い名前を使い、values.yaml の images 配下のキーへ対応させる。
REPOSITORIES = ("app", "agent", "preview-runtime")
KEYS = {"app": "app", "agent": "agent", "preview-runtime": "previewRuntime"}
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def pattern(repository: str) -> re.Pattern:
    """images: の下の <キー>: の直後にある digest: 行だけを指す。"""
    return re.compile(r"(?m)(?P<prefix>^images:\n(?:^[ #].*\n)*?^  " + re.escape(KEYS[repository])
                      + r":\n(?:^    .*\n)*?^    digest: \")(?P<digest>sha256:[0-9a-f]{64})(?=\")")


def current(repository: str, text: str | None = None) -> str:
    text = VALUES.read_text(encoding="utf-8") if text is None else text
    match = pattern(repository).search(text)
    if not match:
        raise SystemExit(f"{VALUES} に images.{KEYS[repository]}.digest が見つかりません。")
    return match["digest"]


def apply(repository: str, digest: str) -> bool:
    text = VALUES.read_text(encoding="utf-8")
    current(repository, text)
    updated = pattern(repository).sub(lambda m: m["prefix"] + digest, text, count=1)
    if updated == text:
        return False
    VALUES.write_text(updated, encoding="utf-8")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("digest", nargs="?", help="sha256:...")
    parser.add_argument("--repository", default="app", choices=REPOSITORIES)
    parser.add_argument("--check", action="store_true", help="差し替えず、現在のdigestを表示する。")
    args = parser.parse_args()
    if args.check:
        for repository in REPOSITORIES:
            print(f"{repository}: {current(repository)}")
        return
    if not args.digest:
        raise SystemExit("差し替えるdigestを指定してください（make pin が調べて渡します）。")
    if not DIGEST.fullmatch(args.digest):
        raise SystemExit("digestは sha256: に続く64桁の16進で指定してください。")
    before = current(args.repository)
    if before == args.digest:
        print(f"{args.repository}: すでに {args.digest} を指しています。")
        return
    apply(args.repository, args.digest)
    print(f"{args.repository}: {before} → {args.digest}")
    print("git diff で確認してから make deploy（helm upgrade）を実行してください。")


if __name__ == "__main__":
    main()
