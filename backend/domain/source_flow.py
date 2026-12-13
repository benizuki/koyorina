"""Read common Vue/JS and FastAPI patterns without running the project."""
import ast
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from pathlib import PurePosixPath
import re

from backend.domain.spec_review import fingerprint
from backend.domain.source_definitions import python_definitions, reachable_definitions, script_definition
from backend.domain.source_modules import module_imports, resolve_urls
from backend.domain.source_response import append_response
from backend.domain.source_specification import EXCLUDED_PARTS, endpoint_routes, router_prefixes

EVENT = re.compile(r"""(?:@|v-on:|\bon)(click|submit|change)(?:\.\w+)*\s*=\s*["']\s*(\w+)""")
FUNCTION = re.compile(r"^(\s*)(?:(?:export|default|async)\s+)*(?:function\s+(\w+)\s*(?:<[^()]+>)?\s*\("
                      r"|(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\([^)]*\)\s*(?::\s*[^=;]+)?=>)")
REQUEST = re.compile(r"""\b(fetch|api|axios)(?:\.(get|put|patch|post|delete))?(?:<[^;()]+>)?"""
                     r"""\s*\(\s*["'`](/[^"'`\s]*)["'`]""")
METHOD = re.compile(r"""(?:method\s*:\s*|^\s*,\s*)["'](GET|POST|DELETE|PATCH|PUT)["']""", re.I)
ACTIONS = {"GET": "取得", "POST": "送信", "PUT": "更新", "PATCH": "部分更新", "DELETE": "削除"}
MAX_FLOWS = 150
STRUCTURE_VERSION = 4


def step(path, start, end, title, detail):
    return dict(path=path, start=start, end=end, title=title, detail=detail)


def python_imports(path, tree):
    imports = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            parts = path.split("/")[:-node.level] if node.level else []
            if node.module:
                parts.extend(node.module.split("."))
            for alias in node.names:
                imports[alias.asname or alias.name] = "/".join([*parts, alias.name])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imports[alias.asname or root] = alias.name.replace(".", "/") if alias.asname else root
    return imports


def router_mounts(path, tree, imports):
    """Resolve literal include_router prefixes against local or imported routers."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "include_router" and node.args):
            continue
        target = node.args[0]
        if isinstance(target, ast.Name):
            ref = imports.get(target.id, path[:-3] + "/" + target.id)
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            module = imports.get(target.value.id)
            if not module:
                continue
            ref = module + "/" + target.attr
        else:
            continue
        prefix = next((kw.value for kw in node.keywords if kw.arg == "prefix"), None)
        if prefix is None:
            yield ref, ""
        elif isinstance(prefix, ast.Constant) and isinstance(prefix.value, str):
            yield ref, prefix.value


def user_dependency(path, node, decorator, imports):
    for part in (node.args, decorator):
        for call in ast.walk(part):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == "Depends" and call.args and isinstance(call.args[0], ast.Name)):
                continue
            name = call.args[0].id
            ref = imports.get(name, path[:-3] + "/" + name)
            if ref.endswith("/current_user"):
                return ref
    return None


def endpoints(path, tree, imports):
    prefixes = router_prefixes(tree)
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator, method, route in endpoint_routes(node, prefixes):
            steps = [step(path, decorator.lineno, max(node.lineno, node.body[0].lineno - 1), "サーバーで受け取る",
                          f"{method} {route} への依頼を {node.name} が受け取ります。")]
            last = node.body[-1]
            if isinstance(last, ast.Try) and isinstance(last.body[-1], ast.Return):
                last = last.body[-1]
            end = last.lineno - 1 if isinstance(last, ast.Return) else node.end_lineno
            if end >= node.body[0].lineno:
                steps.append(step(path, node.body[0].lineno, end, "依頼を処理する",
                                  "サーバー側の処理です。入力した値がどこで使われるかを探してみましょう。"))
            if isinstance(last, ast.Return):
                steps.append(step(path, last.lineno, last.end_lineno, "結果を返す",
                                  "最後まで進むと、return で指定した結果が呼び出し元に返ります。"))
            target = decorator.func.value
            ref = path[:-3] + "/" + target.id if isinstance(target, ast.Name) else None
            yield ref, method, route, steps, user_dependency(path, node, decorator, imports)


URL_CONSTANT = re.compile(r"""^\s*(?:export\s+)?const\s+(\w+)\s*=\s*["'`](/[^"'`\s]*)["'`]\s*;?\s*$""")


def requests(lines):
    bases = {m[1]: m[2] for line in lines if (m := URL_CONSTANT.match(line))}
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("//", "*", "/*")):
            continue
        if bases:
            line = re.sub(r"\$\{(\w+)\}(?=/)", lambda m: bases.get(m[1], m[0]), line)
        for match in REQUEST.finditer(line):
            client, verb, url = match.groups()
            if client == "axios" and not verb:
                continue
            options = line[match.end():]
            if options.lstrip().startswith("+"):
                continue
            if re.match(r"\s*,\s*\{", options):
                options = "\n".join([options, *lines[i+1:i+10]]).split("}", 1)[0]
            else:
                options = options.split(")", 1)[0]
            method = METHOD.search(options)
            verb = (verb or (method[1] if method else "GET")).upper()
            end = i + 1
            if method:
                end += options[:method.end()].count("\n")
            yield i + 1, end, verb, url.split("?")[0]


def route_shape(url):
    return re.sub(r"\$?\{[^/{}]+\}", "{}", url)


def screen_functions(path, lines):
    events = defaultdict(list)
    functions = []
    for number, line in enumerate(lines, 1):
        if line.lstrip().startswith(("<!--", "//")):
            continue
        if mount := re.search(r"\bonMounted\(\s*(\w+)\s*\)", line):
            events[mount[1]].append(dict(step(path, number, number, "画面を開く",
                                         f"画面を表示した直後に {mount[1]} を呼び出します。"), startup=True))
        for match in EVENT.finditer(line):
            label = re.search(r">\s*([^<>{}\n]{1,50})\s*<", line[match.end():])
            action = {"click": "押す", "submit": "送信する", "change": "変更する"}[match[1]]
            title = f"「{label[1].strip()}」を{action}" if label else f"{match[2]} を呼び出す"
            events[match[2]].append(step(path, number, number, title,
                                         f"画面の {match[1]} という操作で {match[2]} が動きます。"))
        if mounted := re.match(r"^(\s*)onMounted\(\s*(?:async\s*)?\(\s*\)\s*=>", line):
            name = f"onMounted_{number}"
            functions.append((number, name, mounted[1]))
            events[name].append(dict(step(path, number, number, "画面を開く",
                                          "画面が表示された直後にこの処理が始まります。"), startup=True))
        if fn := FUNCTION.match(line):
            functions.append((number, fn[2] or fn[3], fn[1]))

    calls = list(requests(lines))
    positions = [call[0] for call in calls]
    linked = set()
    for index, (start, name, indent) in enumerate(functions):
        limit = functions[index+1][0]-1 if index+1 < len(functions) else len(lines)
        end = next((n for n in range(start, limit+1)
                    if lines[n-1].startswith(indent + "}") or lines[n-1].strip() == "</script>"), limit)
        if "{" not in lines[start-1] or lines[start-1].rstrip().endswith(("}", "};")):
            end = start
        related = calls[bisect_left(positions, start):bisect_right(positions, end)]
        linked.update(related)
        body = step(path, start, end, "画面側で処理する",
                    f"{name} は一連の処理をまとめた関数です。上から順に読んでみましょう。")
        yield name, body, related, events.pop(name, [])
    for name, triggers in events.items():
        yield name, None, [], triggers
    for call in calls:
        if call not in linked:
            yield "", None, [call], []


# change('/' + lot.id + '/status', 'PUT', ...) → fetch('/api/lots' + path, { method })
WRAPPED = re.compile(r"""(?<![.\w])(\w+)\(\s*((?:['"][^'"]*['"]|\x60[^\x60]*\x60)(?:\s*\+\s*(?:[\w.]+|['"][^'"]*['"]))*)\s*,\s*['"](GET|POST|PUT|PATCH|DELETE)['"]""")
PREFIX = re.compile(r"""\b(?:fetch|api)(?:<[^;()]+>)?\(\s*['"](/[^'"]*)['"]\s*\+\s*(\w+)\s*,""")


GET_CALL = re.compile(r"""(?<![.\w])(\w+)(?:<[^;()]+>)?\(\s*['"`](/[^'"`\s]*)['"`]\s*\)""")
GET_FETCH = re.compile(r"""\bfetch\(\s*(?:['"](/[^'"]*)['"]\s*\+\s*(\w+)|`(/[^\x60$]*)\$\{(\w+)\}`|(\w+))\s*\)""")


def get_helpers(functions, screens):
    """Only resolve wrappers whose first argument is visibly passed to a GET fetch."""
    result = {}
    for key, fn in functions.items():
        code = screens[key[0]]
        param = re.search(r"\(\s*(\w+)", code[fn["start"]-1])
        if not param:
            continue
        matches = []
        for n in range(fn["start"], fn["end"]+1):
            for call in GET_FETCH.finditer(code[n-1]):
                if (call[2] or call[4] or call[5]) == param[1]:
                    matches.append((n, call[1] or call[3] or ""))
        if len(matches) == 1:
            result[key] = matches[0]
    return result


def wrapped_calls(lines, body, functions, screens, imports, path, getters):
    for line_no in range(body["start"], body["end"] + 1):
        line = lines[line_no - 1]
        if line.strip().startswith(("//", "/*", "*")):
            continue
        for match in GET_CALL.finditer(line):
            name, url = match.groups()
            key = imports.get(name, (path, name))
            if key in getters:
                n, base = getters[key]
                yield dict(functions[key], title=f"{name} で通信する",
                           detail=f"{line_no}行目から受け取ったパスを使います。"), (
                        n, n, "GET", (base + url).split("?")[0])
        for match in WRAPPED.finditer(line):
            name, expr, method = match.groups()
            target, helper = imports.get(name, (path, name))
            fn = functions.get((target, helper))
            if not fn:
                continue
            code = screens[target]
            params = re.search(r"\(\s*(\w+)[^,]*,\s*(\w+)", code[fn["start"] - 1])
            if not params:
                continue
            for n in range(fn["start"], fn["end"] + 1):
                prefix = PREFIX.search(code[n - 1])
                if not prefix or prefix[2] != params[1]:
                    continue
                options = "\n".join(code[n-1:min(n+4, fn["end"])])[prefix.end():]
                if not re.search(r"(?:\bmethod\s*:\s*|[,{]\s*)" + re.escape(params[2]) + r"\s*[,}]", options):
                    continue
                suffix = "".join(p[1:-1] if p[0] in "'\"`" else "${" + p + "}"
                                 for p in re.split(r"\s*\+\s*", expr) if p)
                yield step(target, fn["start"], fn["end"], f"{name} で送り先を組み立てる",
                           f"{line_no}行目から受け取ったパスに {prefix[1]} を付けます。"), (
                    n, n, method, (prefix[1] + suffix).split("?")[0])


def screen_flows(screens, routes, used, definitions, bindings, normalized, sites):
    functions = {path: list(screen_functions(path, lines)) for path, lines in normalized.items()}
    local = {(path, name): body for path, items in functions.items() for name, body, _, _ in items if body}
    getters = get_helpers(local, screens)
    helpers = {}
    for path, items in functions.items():
        imports = bindings[path]
        for name, body, calls, _ in items:
            if not body:
                continue
            key = path + "/" + name
            definitions[key] = script_definition(path, name, body, screens[path], imports)
            for line, _, _, url in calls:
                if refs := sites.get((path, line, url)):
                    definitions[key].setdefault("references", {}).update(refs)
            wrapped = list(wrapped_calls(screens[path], body, local, screens, imports, path, getters))
            if wrapped and imports.get("api", (path, "api")) in getters:
                calls = [c for c in calls if not re.search(r"\bapi(?:<[^;()]+>)?\(", screens[path][c[0]-1])]
            helpers[key] = (body, calls, wrapped)

    # Traverse named calls from each UI entry point. Keep the shortest path to a shared helper.
    linked = set()
    for path, items in functions.items():
        imports = bindings[path]
        for name, body, _, triggers in items:
            if not triggers:
                continue
            root = path + "/" + name if body else "/".join(imports.get(name, ()))
            if root not in helpers:
                continue
            for trigger in triggers:
                queue = deque([(root, [trigger])])
                visited = {root}
                found = False
                while queue:
                    key, parents = queue.popleft()
                    fn, calls, wrapped = helpers[key]
                    info = definitions[key]
                    detail = fn if body is fn else dict(fn, title=f"{info['name']} を呼び出す",
                        detail=f"呼び出し元から {info['name']} に処理を渡します。")
                    steps = [*parents, detail]
                    if calls or wrapped:
                        found = True
                        linked.add(key)
                    if calls:
                        yield from connect(trigger["title"], steps, calls, fn["path"], routes, used)
                    for helper, call in wrapped:
                        yield from connect(trigger["title"], [*steps, helper], [call], helper["path"], routes, used)
                    if len(steps) <= 8:
                        for target in info["calls"].values():
                            if target in helpers and target not in visited and len(visited) < 64:
                                visited.add(target)
                                queue.append((target, steps))
                if not found:
                    yield dict(title=trigger["title"], steps=[trigger, helpers[root][0]])
    for path, items in functions.items():
        for name, body, calls, triggers in items:
            key = path + "/" + name
            if not triggers and key not in linked:
                if body:
                    _, calls, wrapped = helpers[key]
                    for helper, call in wrapped:
                        yield from connect(name, [body, helper], [call], helper["path"], routes, used)
                if calls:
                    yield from connect(name, [body] if body else [], calls, path, routes, used)


def connect(title, steps, calls, path, routes, used):
    if not calls:
        yield dict(title=title, steps=steps)
    for line, end, method, url in calls:
        key = (method, route_shape(url))
        matches = routes.get(key, [])
        chain = [*steps, step(path, line, end, "サーバーに依頼する",
                              f"{method} は{ACTIONS[method]}の依頼です。送り先は {url} です。")]
        link = dict(method=method, url=url, send=len(steps), receive=None, ambiguous=len(matches) > 1)
        if len(matches) == 1:
            link["receive"] = len(chain)
            used.add(key)
            chain.extend(matches[0][1])
        yield dict(title=f"{title}　{method} {url}".strip(), steps=chain, link=link)


def source_flow(entries):
    definitions = {}
    routes = defaultdict(list)
    mounts = defaultdict(set)
    users = {}
    pending = []
    screens = {}
    sources = {}
    partial = False
    remaining = 1_500_000
    for path, source in entries:
        file = PurePosixPath(path)
        if file.suffix not in {".py", ".vue", ".html", ".js", ".ts"} or EXCLUDED_PARTS.intersection(file.parts):
            continue
        if len(source) > min(250_000, remaining) or any(len(line) > 4000 for line in source.splitlines()):
            partial = True
            continue
        remaining -= len(source)
        if file.suffix == ".py":
            try:
                tree = ast.parse(source)
                imports = python_imports(path, tree)
                definitions.update(python_definitions(path, tree, imports))
                for node in tree.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "current_user":
                        users[path[:-3] + "/current_user"] = step(
                            path, node.lineno, node.end_lineno, "生成アプリで利用者を確認する",
                            "FastAPIは処理の前に current_user を呼びます。誰の情報をどのように確認しているか見てみましょう。")
                for ref, prefix in router_mounts(path, tree, imports):
                    mounts[ref].add(prefix)
                pending.extend(endpoints(path, tree, imports))
            except (SyntaxError, ValueError, RecursionError):
                partial = True
        else:
            screens[path] = source.split("\n")
        sources[path] = source

    # Some apps run with backend/ as the Python import root.
    for ref, prefixes in list(mounts.items()):
        module = ref.rsplit("/", 1)[0]
        if module + ".py" not in sources and "backend/" + module + ".py" in sources:
            mounts["backend/" + ref].update(prefixes)
    count = 0
    for ref, method, route, steps, user in pending:
        if count >= 2000 or len(mounts.get(ref, ())) > 20:
            partial = True
            continue
        if user in users:
            steps.insert(1, dict(users[user], auth=True))
        for prefix in sorted(mounts.get(ref, {""})):
            count += 1
            url = prefix + route
            receive = dict(steps[0], method=method, route=url, detail=steps[0]["detail"].replace(method + " " + route, method + " " + url, 1))
            routes[method, route_shape(url)].append((f"{ACTIONS[method]}　{method} {url}", [receive, *steps[1:]]))

    used = set()
    flows = []
    bindings = module_imports(screens, sources)
    normalized, url_sites = resolve_urls(screens, bindings, definitions)
    for flow in screen_flows(screens, routes, used, definitions, bindings, normalized, url_sites):
        link = flow.get("link")
        if link:
            send = flow["steps"][link["send"]]
            refs = url_sites.get((send["path"], send["start"], link["url"]), {})
            for name, key in refs.items():
                fn = definitions[key]
                info = step(fn["path"], fn["start"], fn["end"], f"{name} の定義を確認する",
                            f"{send['path'].split('/')[-1]} の{send['start']}行目では、この定数を使って送り先を指定します。")
                flow["steps"].insert(link["send"], dict(info, definition=key))
                link["send"] += 1
                if link["receive"] is not None:
                    link["receive"] += 1
        flows.append(flow)
        if len(flows) > MAX_FLOWS:
            break
    for key, matches in routes.items():
        if key not in used:
            flows.extend(dict(title=title, steps=steps) for title, steps in matches)
    visible = flows[:MAX_FLOWS]
    steps = [s for flow in visible for s in flow["steps"]]
    functions = reachable_definitions(definitions, steps)
    for flow in visible:
        append_response(flow, functions, screens)
    paths = {s["path"] for s in steps} | {fn["path"] for fn in functions.values()}
    return dict(hash=fingerprint(entries), flows=visible, definitions=functions, sources={p: sources[p] for p in paths}, partial=partial or len(flows) > MAX_FLOWS)
