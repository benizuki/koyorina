"""Read bounded text previews from Office Open XML attachments."""
from io import BytesIO
from itertools import islice
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


OFFICE_MEDIA_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
MAIN_PARTS = {
    ".xlsx": "xl/workbook.xml",
    ".docx": "word/document.xml",
    ".pptx": "ppt/presentation.xml",
}
MAX_EXPANDED_BYTES = 25 * 1024 * 1024
MAX_PARTS = 2000


class NoDoctype(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("文書のXMLにDOCTYPEを含むOfficeファイルは添付できません。")


def read_xml(archive: ZipFile, name: str):
    parser = ElementTree.XMLParser(target=NoDoctype())
    return ElementTree.fromstring(archive.read(name), parser=parser)


def validate(data: bytes, suffix: str) -> None:
    try:
        with ZipFile(BytesIO(data)) as archive:
            parts = archive.infolist()
            names = {part.filename for part in parts}
            if len(parts) > MAX_PARTS or sum(part.file_size for part in parts) > MAX_EXPANDED_BYTES:
                raise ValueError("Officeファイルの展開後サイズまたは項目数が上限を超えています。")
            if (len(names) != len(parts)
                    or any(part.flag_bits & 1 or part.filename.lower().endswith("/vbaproject.bin")
                           for part in parts)):
                raise ValueError("暗号化またはマクロを含むOfficeファイルは添付できません。")
            manifest = read_xml(archive, "[Content_Types].xml")
            main = MAIN_PARTS[suffix]
            if main in names and any(
                node.get("PartName") == f"/{main}"
                and node.get("ContentType") == OFFICE_MEDIA_TYPES[suffix] + ".main+xml"
                for node in manifest
            ):
                return
    except (BadZipFile, KeyError, ElementTree.ParseError, NotImplementedError, RuntimeError):
        pass
    raise ValueError("Officeファイルを読み取れません。拡張子と形式を確認してください。")


def text_parts(root, name):
    return root.iterfind(f".//{{*}}{name}")


def paragraph_text(root):
    for paragraph in text_parts(root, "p"):
        yield "".join(node.text or "" for node in text_parts(paragraph, "t"))


def numbered_parts(archive, pattern):
    matches = [match for name in archive.namelist() if (match := re.fullmatch(pattern, name))]
    return sorted(matches, key=lambda match: int(match.group(1)))


def excel_lines(archive):
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = ["".join(node.text or "" for node in text_parts(item, "t"))
                  for item in text_parts(read_xml(archive, "xl/sharedStrings.xml"), "si")]
    for part in numbered_parts(archive, r"xl/worksheets/sheet(\d+)\.xml"):
        yield f"[シート XML 番号 {part.group(1)}]"
        for row in islice(text_parts(read_xml(archive, part.group(0)), "row"), 40):
            values = []
            for cell in islice(text_parts(row, "c"), 30):
                value = next(text_parts(cell, "v"), None)
                text = (value.text or "") if value is not None else ""
                if cell.get("t") == "s":
                    index = int(text)
                    text = shared[index] if 0 <= index < len(shared) else ""
                elif cell.get("t") == "inlineStr":
                    text = "".join(node.text or "" for node in text_parts(cell, "t"))
                if text:
                    values.append(f"{cell.get('r', '?')}: {text}")
            yield " | ".join(values)


def preview_lines(archive: ZipFile, suffix: str):
    if suffix == ".docx":
        yield from paragraph_text(read_xml(archive, MAIN_PARTS[suffix]))
    elif suffix == ".xlsx":
        yield from excel_lines(archive)
    else:
        for part in numbered_parts(archive, r"ppt/slides/slide(\d+)\.xml"):
            yield f"[スライド XML 番号 {part.group(1)}]"
            yield from paragraph_text(read_xml(archive, part.group(0)))


def preview(path: Path, limit: int) -> str:
    lines = []
    remaining = limit
    try:
        with ZipFile(path) as archive:
            for line in preview_lines(archive, path.suffix.lower()):
                line = line.strip()
                if line:
                    lines.append(line[:remaining])
                    remaining -= len(line) + 1
                    if remaining <= 0:
                        break
    except (OSError, ValueError, BadZipFile, KeyError, ElementTree.ParseError, NotImplementedError, RuntimeError):
        return ""
    return "\n".join(lines)
