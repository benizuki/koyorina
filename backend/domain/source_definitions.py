"""Function ranges for the learning view. Resolve only names in the source snapshot."""
import ast
import re


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def body_nodes(node):
    pending = list(reversed(node.body))
    while pending:
        item = pending.pop()
        if isinstance(item, (*FUNCTIONS, ast.ClassDef, ast.Lambda)):
            continue
        yield item
        pending.extend(reversed(list(ast.iter_child_nodes(item))))


def python_definitions(path, tree, imports):
    functions = [(node, None) for node in tree.body if isinstance(node, FUNCTIONS)]
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef):
            functions.extend((n, cls.name) for n in cls.body if isinstance(n, FUNCTIONS))
    classes = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    module = path[:-3]
    for node, owner in functions:
        args = node.args
        params = [a.arg for a in [*args.posonlyargs, *args.args]]
        if args.vararg:
            params.append("*" + args.vararg.arg)
        params.extend(a.arg for a in args.kwonlyargs)
        if args.kwarg:
            params.append("**" + args.kwarg.arg)
        names = {}
        results = []
        sites = []
        local = {name.lstrip("*") for name in params}
        for item in body_nodes(node):
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                local.add(item.id)
        local.update(n.name for n in node.body if isinstance(n, (*FUNCTIONS, ast.ClassDef)))
        # Keep named callbacks (including Depends) clickable without showing them as direct calls.
        for item in ast.walk(node.args):
            if isinstance(item, ast.Name) and item.id not in local:
                names[item.id] = imports.get(item.id, module + "/" + item.id)
        for item in body_nodes(node):
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load) and item.id not in local:
                names[item.id] = imports.get(item.id, module + "/" + item.id)
            if isinstance(item, ast.Call):
                func = item.func
                parts = []
                while isinstance(func, ast.Attribute):
                    parts.append(func.attr)
                    func = func.value
                if not isinstance(func, ast.Name):
                    continue
                root = func.id
                if owner and root in ("self", "cls") and parts:
                    ref = module + "/" + owner
                elif root in local or (parts and root not in imports and root not in classes):
                    continue
                else:
                    ref = imports.get(root, module + "/" + root)
                name = ".".join([root, *reversed(parts)])
                names[name] = "/".join([ref, *reversed(parts)])
                sites.append(dict(name=name, line=item.lineno, end=item.end_lineno))
            if isinstance(item, ast.Return) and item.value:
                value = item.value
                if isinstance(value, ast.Call):
                    value = value.func
                if isinstance(value, ast.Name):
                    results.append(value.id)
                elif isinstance(value, ast.Attribute):
                    results.append(value.attr)
        returns = "、".join(dict.fromkeys(results[:4]))
        if node.returns:
            try:
                returns = ast.unparse(node.returns)[:100]
            except RecursionError:
                returns = ""
        key = module + "/" + (owner + "/" if owner else "") + node.name
        yield key, dict(sites=sites,
            path=path, name=node.name, start=min([node.lineno, *(d.lineno for d in node.decorator_list)]),
            end=node.end_lineno, inputs="、".join(params) or "なし",
            output=returns or "関数内の return を確認してください。省略時は None です。", calls=names)


def script_definition(path, name, body, lines, imports):
    start, end = body["start"], body["end"]
    header = lines[start-1]
    params = re.search(r"\(([^()]*)\)", header)
    inputs = (params[1].strip() or "なし") if params else "定義を確認してください"
    calls = {}
    sites = []
    for n, line in enumerate(lines[start-1:end], start):
        if line.lstrip().startswith(("//", "/*", "*")):
            continue
        for other in re.findall(r"(?<![.\w])(\w+(?:\.\w+)?)(?:<[^;()]+>)?\s*\(", line):
            if other != name:
                sites.append(dict(name=other, line=n, end=n))
                calls[other] = "/".join(imports.get(other, (path, other)))
    annotation = re.search(r"\)\s*:\s*([^={]+)", header)
    return dict(path=path, name=name, start=start, end=end, inputs=inputs,
                output=annotation[1].strip() if annotation else "return や矢印（=>）の後の式を確認してください。",
                calls=calls, sites=sites)


def reachable_definitions(definitions, steps):
    """Include helpers called from a displayed function without returning unrelated files."""
    by_path = {}
    for key, fn in definitions.items():
        by_path.setdefault(fn["path"], []).append(key)
    pending = []
    for step in steps:
        if step.get("definition"):
            pending.append(step["definition"])
            continue
        for key in by_path.get(step["path"], []):
            fn = definitions[key]
            if not fn.get("constant") and fn["start"] <= step["start"] <= step["end"] <= fn["end"]:
                step["definition"] = key
                pending.append(key)
                break
    found = {}
    while pending:
        key = pending.pop()
        if key in found:
            continue
        fn = definitions[key]
        calls = {}
        for name, ref in fn["calls"].items():
            if fn["path"].endswith(".py") and ref not in definitions:
                ref = "backend/" + ref
            if ref in definitions:
                calls[name] = ref
        found[key] = dict(fn, calls=calls)
        if "sites" in fn:
            found[key]["sites"] = [site for site in fn["sites"] if site["name"] in calls]
        pending.extend(calls.values())
        pending.extend(fn.get("references", {}).values())
    return found
