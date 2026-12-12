"""Advisory source checks. No source text, requirement text or file paths leave the worker."""
import ast
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.domain.projects import ProjectInput


class Review(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fields: int = Field(ge=0, le=100)
    missing: list[Annotated[int, Field(ge=1, le=100)]] = Field(max_length=100)
    requirements: int = Field(ge=0, le=40)
    unlinked: list[Annotated[int, Field(ge=1, le=40)]] = Field(max_length=40)
    style: list[Literal["shared", "font", "spacing"]] = Field(max_length=3)

    @model_validator(mode="after")
    def valid_indices(self):
        for items, limit in ((self.missing, self.fields), (self.unlinked, self.requirements)):
            if items != sorted(set(items)) or any(i > limit for i in items):
                raise ValueError("Invalid review indices")
        if len(set(self.style)) != len(self.style):
            raise ValueError("Duplicate style check")
        return self


def _fold(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _linked_tests(source: str) -> set[int]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return set()
    linked = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            match = re.match(r"test_req_(\d{1,2})_.+", node.name)
            if match and any(isinstance(n, ast.Assert) and not isinstance(n.test, ast.Constant)
                             for n in ast.walk(node)):
                linked.add(int(match[1]))
    return linked


def inspect_sources(spec: ProjectInput, files: dict[str, str]) -> dict:
    """Use final bundle contents only. A name match does not prove behaviour."""
    fields = [field for table in spec.tables for field in table.fields] if spec.tables else spec.fields
    linked = set()
    labels, styles, imports = set(), [], set()
    for path, text in files.items():
        if path.startswith("backend/tests/test_") and path.endswith(".py"):
            linked.update(_linked_tests(text))
        if not path.startswith("frontend/src/") or "/__tests__/" in path or ".test." in path or ".spec." in path:
            continue
        if path.endswith((".vue", ".ts", ".js", ".json")):
            text = re.sub(r"<!--.*?-->|/\*.*?\*/", "", text, flags=re.S)
            text = re.sub(r"(?m)^[ \t]*//[^\n]*", "", text)
            if path.endswith(".vue"):
                styles.extend(re.findall(r"<style\b[^>]*>(.*?)</style>", text, flags=re.S | re.I))
                text = re.sub(r"<style\b[^>]*>.*?</style>", "", text, flags=re.S | re.I)
                labels.update(_fold(t) for t in re.findall(r">([^<>]{1,160})<", text))
            # Literal labels and column titles, not arbitrary identifier substrings (ID vs grid).
            for quote in ("'", '"', chr(96)):
                labels.update(_fold(t) for t in re.findall(rf"{quote}([^{quote}\n]{{1,160}}){quote}", text))
            imports.update(re.findall(r"""\bimport[ \t]+(?:[^;'"]{1,256}?\bfrom\s*)?['"]([^'"]+)['"]""", text))
        elif path.endswith(".css") and path not in ("frontend/src/styles/base.css", "frontend/src/styles/tokens.css"):
            styles.append(re.sub(r"/\*.*?\*/", "", text, flags=re.S))
    missing = [i for i, field in enumerate(fields, 1) if _fold(field.name) not in labels]
    count = len(spec.requirements)
    css = "\n".join(styles)
    warnings = []
    basenames = {path.rsplit("/", 1)[-1].removesuffix(".ts") for path in imports}
    if not {"tokens.css", "base.css", "vuetify-defaults"}.issubset(basenames):
        warnings.append("shared")
    if re.search(r"(?i)(?:^|[;{])\s*font-size\s*:\s*[\d.]+px\b", css):
        warnings.append("font")
    if re.search(r"(?i)(?:^|[;{])\s*(?:gap|row-gap|column-gap|(?:padding|margin)(?:-[a-z-]+)?)\s*:\s*[\d.]+px\b", css):
        warnings.append("spacing")
    return Review(fields=len(fields), missing=missing, requirements=count,
                  unlinked=[i for i in range(1, count + 1) if i not in linked], style=warnings).model_dump()
