"""Portable development snapshots. Workspace sources may still be incomplete."""
import io
from pathlib import PurePosixPath
from typing import Literal
import stat
import zipfile
import zlib

from pydantic import BaseModel, Field, model_validator

from backend.domain.generation import (CodeBundle, PLATFORM_FILES, artifact_bytes, artifact_content,
                                       artifact_path_is_allowed, is_generated_leftover)
from backend.domain.projects import ProjectInput
from backend.domain.workspace_tools import MAX_COLLECTED_BYTES

MANIFEST = "koyorina-project.json"
MAX_ARCHIVE = MAX_COLLECTED_BYTES + 2 * 1024 * 1024
MAX_FILES = 1500
RESERVED_NAMES = {name.casefold() for name in PLATFORM_FILES}


class Manifest(BaseModel):
    format: Literal["koyorina-project-v1"]
    specification: ProjectInput
    specification_approved: bool | None = None
    # フィールドのない既存ZIPでは、ソースが成果物の検査を通るかで判定する。
    development_complete: bool | None = None


class WorkspaceSources(BaseModel):
    files: dict[str, str] = Field(max_length=MAX_FILES)

    @model_validator(mode="after")
    def check_sources(self):
        paths = set()
        directories = set()
        for name in self.files:
            parts = name.split("/")
            if (not artifact_path_is_allowed(name) or is_generated_leftover(parts)
                    or any(part.casefold() in RESERVED_NAMES for part in parts)):
                raise ValueError("移行できないソースファイル名です。")
            key = name.casefold()
            if key in paths:
                raise ValueError("ソースファイル名が重複しています。")
            paths.add(key)
            directories.update(str(p) for p in PurePosixPath(key).parents)
        if paths & directories or sum(len(artifact_bytes(path, content)) for path, content in self.files.items()) > MAX_COLLECTED_BYTES:
            raise ValueError("ソースの構成または容量が上限を超えています。")
        return self


def pack(spec, entries, *, specification_approved=None, development_complete=None):
    sources = WorkspaceSources(files=dict(entries))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        manifest = Manifest(format="koyorina-project-v1", specification=spec,
                            specification_approved=specification_approved,
                            development_complete=development_complete)
        archive.writestr(MANIFEST, manifest.model_dump_json(exclude_none=True))
        for path, text in sources.files.items():
            archive.writestr("source/" + path, artifact_bytes(path, text))
    return buffer.getvalue()


def unpack(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if (len(infos) > MAX_FILES + 1 or len({i.filename for i in infos}) != len(infos)
                    or sum(i.file_size for i in infos) > MAX_ARCHIVE
                    or archive.getinfo(MANIFEST).file_size > 1024 * 1024):
                raise ValueError
            files = {}
            for info in infos:
                if (info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16)):
                    raise ValueError
                if info.filename != MANIFEST:
                    if not info.filename.startswith("source/"):
                        raise ValueError
                    path = info.filename[7:]
                    files[path] = artifact_content(path, archive.read(info))
            manifest = Manifest.model_validate_json(archive.read(MANIFEST))
            return manifest, WorkspaceSources(files=files)
    except (ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        raise ValueError("対応するKoyorinaのプロジェクトZIPを選択してください。") from None


def completed_bundle(manifest: Manifest, sources: WorkspaceSources) -> CodeBundle | None:
    """取り込み先のプレビューと同じ成果物の条件を検査する。"""
    if manifest.development_complete is False or (manifest.development_complete is None and not sources.files):
        return None
    try:
        return CodeBundle.model_validate({"files": [{"path": path, "content": content}
                                                    for path, content in sources.files.items()]})
    except (ValueError, SyntaxError):
        if manifest.development_complete:
            raise ValueError("ZIP内の完成コードがこの環境のプレビュー条件を満たしていません。") from None
        return None
