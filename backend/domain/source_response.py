"""Follow direct awaited values into Vue state and template bindings."""
import re

ASSIGN = re.compile(r"\b(\w+)(\.value)?\s*=\s*(?:\(\s*)?await\s+")
STATE = re.compile(r"\b(\w+)\.value\s*=\s*(?:await\s+)?(\w+)\b")
BINDING = re.compile(r"""(?:v-for|v-if|v-show|:[\w-]+)\s*=\s*["']([^"']+)["']|\{\{([^}]+)\}\}""")


def server_steps(flow, receive):
    """A shared endpoint must never copy another caller's response handling."""
    return flow["steps"][receive:flow.get("link", {}).get("resume")]


def append_response(flow, definitions, screens):
    link = flow.get("link")
    if not link or link["receive"] is None:
        return
    steps = flow["steps"]
    send = steps[link["send"]]
    stack = []
    for item in steps[:link["receive"]]:
        key = item.get("definition")
        if key and not definitions[key].get("constant") and (not stack or key != stack[-1]):
            stack.append(key)
    if not stack:
        return

    def add(n, title, detail, template=False):
        if "resume" not in link:
            link["resume"] = len(steps)
        item = dict(path=path, start=n, end=n, title=title, detail=detail)
        if not template:
            item["definition"] = key
        steps.append(item)

    callee = None
    for key in reversed(stack):
        fn = definitions[key]
        path = fn["path"]
        lines = screens[path]
        line = send["start"]
        if callee:
            names = [name for name, ref in fn["calls"].items() if ref == callee]
            if not names:
                break
            call = re.compile(r"\b(?:%s)(?:<[^;()]+>)?\s*\(" % "|".join(map(re.escape, names)))
            occurrences = [n for n in range(fn["start"], fn["end"]+1) if call.search(lines[n-1])]
            if len(occurrences) != 1:
                break
            line = occurrences[0]
        callee = key
        text = lines[line-1]
        match = ASSIGN.search(text)
        if not match:
            if re.search(r"\breturn\b|=>\s*(?!\s*\{)", text):
                continue
            if re.search(r"\bif\s*\(\s*await\b", text):
                add(line, "結果を判定する", "処理が成功したときに実行する内容を確認します。")
                if line < fn["end"] and re.match(r"\s*\w+\.value\s*=", lines[line]):
                    add(line+1, "画面の状態を更新する", "条件を満たした場合に画面で使う値を更新します。")
            break
        variable = match[1]
        state = variable if match[2] else None
        add(line, "画面の状態を更新する" if state else "結果を受け取る",
            f"処理が終わるのを待って、結果を {variable} に入れます。")
        returned = False
        for n in range(line+1, min(fn["end"], line+60)+1):
            code = lines[n-1].strip()
            if code.startswith(("//", "/*", "*")):
                continue
            if update := STATE.search(code):
                if update[2] == variable:
                    state = update[1]
                    detail = f"受け取った値を {state} に反映します。"
                    if re.search(r"\b" + re.escape(variable) + r"\.json\(", code):
                        detail = f"応答をJSONとして読み取り、{state} に反映します。"
                    add(n, "画面の状態を更新する", detail)
                    break
            if decoded := re.search(r"\b(\w+)\s*=\s*await\s+" + re.escape(variable) + r"\.json\(", code):
                variable = decoded[1]
                add(n, "応答の中身を読み取る", f"JSONを読み取り、{variable} として使えるようにします。")
            if re.match(r"return\s+(?:await\s+)?" + re.escape(variable) + r"\b", code):
                returned = True
                break
            if re.match(re.escape(variable) + r"\s*=(?!=)", code):
                break
        if returned and not state:
            continue
        if state and path.endswith(".vue"):
            for n, code in enumerate(lines, 1):
                if any(re.search(r"\b" + re.escape(state) + r"\b", m[1] or m[2]) for m in BINDING.finditer(code)):
                    add(n, "画面に反映する", f"画面のこの部分で {state} の値を使っています。", template=True)
                    break
        break
