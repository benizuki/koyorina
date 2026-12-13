"""Resolve project-local ES module bindings and static URL expressions without running JS."""
import posixpath
import re

NAMED = re.compile(r"""^\s*(import|export)\s*\{([^}]+)\}\s*from\s*["']([^"']+)["']""", re.M)
NAMESPACE = re.compile(r"""^\s*import\s*\*\s*as\s+(\w+)\s+from\s*["']([^"']+)["']""", re.M)
DEFAULT = re.compile(r"""^\s*import\s+(\w+)\s+from\s*["']([^"']+)["']""", re.M)
DEFAULT_FUNCTION = re.compile(r"^\s*export\s+default\s+(?:async\s+)?function\s+(\w+)", re.M)
CONST = re.compile(r"^\s*(export\s+)?const\s+(\w+)\s*(?::\s*string\s*)?=\s*(.+?)\s*(?:as const)?\s*;?\s*$")
NAME = r"[A-Za-z_]\w*(?:\.\w+)?"
PART = re.compile(r"""("[^"\\]*"|'[^'\\]*'|`[^`\\]*`|""" + NAME + r")\s*(?:\+\s*|$)")
PLACEHOLDER = re.compile(r"\$\{(" + NAME + r")\}")
ARGUMENT = re.compile(r"""(?<![.\w])(?:fetch|api|axios)(?:\.(?:get|put|post|patch|delete))?(?:<[^;()]+>)?\s*\(\s*"""
                      r"""(?P<expr>(?:""" + NAME + r"""|`\$\{[^`]+`)(?:\s*\+\s*(?:'[^']*'|"[^"]*"))*)\s*(?=[,)])""")


def module_path(path, module, screens):
    if module.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
    elif module.startswith("@/") and "src/" in path:
        base = path.split("src/", 1)[0] + "src/" + module[2:]
    else:
        return None
    candidates = [base + ext for ext in ("", ".ts", ".js", "/index.ts", "/index.js") if base + ext in screens]
    if not candidates and base.endswith(".js") and base[:-3] + ".ts" in screens:
        return base[:-3] + ".ts"
    return candidates[0] if len(candidates) == 1 else None


def module_imports(screens, sources):
    imports = {path: {} for path in screens}
    exports = {}
    defaults = {path: m[1] for path in screens if (m := DEFAULT_FUNCTION.search(sources[path]))}
    for path in screens:
        source = sources[path]
        for kind, names, module in NAMED.findall(source):
            target = module_path(path, module, screens)
            if not target:
                continue
            for name in names.split(","):
                parts = re.split(r"\s+as\s+", name.strip())
                if not re.fullmatch(r"\w+", parts[0]):
                    continue
                if kind == "import":
                    imports[path][parts[-1]] = (target, parts[0])
                else:
                    exports[path, parts[-1]] = (target, parts[0])
        for alias, module in DEFAULT.findall(source):
            target = module_path(path, module, screens)
            if target in defaults:
                imports[path][alias] = (target, defaults[target])
        for namespace, module in NAMESPACE.findall(source):
            target = module_path(path, module, screens)
            if target:
                for name in re.findall(r"\b" + re.escape(namespace) + r"\.(\w+)", source):
                    imports[path][namespace + "." + name] = (target, name)
    for bindings in imports.values():
        for name, key in list(bindings.items()):
            for _ in range(12):
                if key not in exports:
                    bindings[name] = key
                    break
                key = exports[key]
            else:
                del bindings[name]
    return imports


def resolve_urls(screens, imports, definitions):
    constants = {}
    shadowed = set()
    for path, lines in screens.items():
        for n, line in enumerate(lines, 1):
            if match := CONST.match(line):
                key = (path, match[2])
                if key in constants or match[2] in imports[path]:
                    shadowed.add(key)
                constants[key] = (n, match[3], bool(match[1]))
            # A function parameter can hide a module-level name. Avoid guessing in that file.
            if params := re.search(r"(?:\bfunction\s+\w+|=\s*(?:async\s*)?)\s*\(([^()]*)\)\s*(?:=>|\{)", line):
                for arg in params[1].split(","):
                    if name := re.match(r"\s*(\w+)", arg):
                        shadowed.add((path, name[1]))

    resolved = {}

    def evaluate(path, expr, depth=0):
        if depth > 10:
            return None
        refs = {}

        def value(name):
            key = imports[path].get(name, (path, name))
            if (path, name) in shadowed or key in shadowed or key not in constants:
                return ""
            n, raw, exported = constants[key]
            if path != key[0] and not exported:
                return ""
            if key not in resolved:
                resolved[key] = ""
                result = evaluate(key[0], raw, depth + 1)
                if not result:
                    return ""
                url, parents = result
                resolved[key] = url
                definitions["/".join(key)] = dict(path=key[0], name=key[1], start=n, end=n,
                    constant=True, references=parents, calls={}, inputs="", output=url)
            if not resolved[key]:
                return ""
            refs[name] = "/".join(key)
            return resolved[key]

        pos, url = 0, ""
        while pos < len(expr):
            part = PART.match(expr, pos)
            if not part:
                return None
            token = part[1]
            if token.startswith("`"):
                piece = PLACEHOLDER.sub(lambda m: value(m[1]) or m[0], token[1:-1])
            elif token.startswith(("'", '"')):
                piece = token[1:-1]
            else:
                piece = value(token)
            if not piece or (depth and "${" in piece) or len(url) + len(piece) > 2000:
                return None
            url += piece
            pos = part.end()
        if re.fullmatch(r"""/(?!/)[^\s'"`\\]*""", url):
            return url, refs

    normalized, sites = {}, {}
    for path, lines in screens.items():
        normalized[path] = list(lines)
        for n, line in enumerate(lines, 1):
            if line.lstrip().startswith(("//", "/*", "*", "<!--")):
                continue
            for match in ARGUMENT.finditer(line):
                result = evaluate(path, match["expr"])
                if not result or not result[1]:
                    continue
                url, refs = result
                sites[path, n, url.split("?")[0]] = refs
                normalized[path][n-1] = line[:match.start("expr")] + "`" + url + "`" + line[match.end("expr"):]
                break
    return normalized, sites
