import pytest

from backend.domain.generation import scaffold_files
from backend.domain.generation_checks import normalized
from backend.domain.generation_review import inspect_sources
from backend.domain.projects import ProjectInput


def spec(**data):
    return ProjectInput(name="設備", purpose="設備を管理する", fields=[{"name": "設備ＩＤ"}], **data)


def test_matches_normalized_labels_and_only_asserting_test_functions():
    review = inspect_sources(spec(requirements=["登録", "重複拒否", "検索"]), {
        "frontend/src/App.vue": '<template><span>設備 ID</span></template>',
        "frontend/src/main.ts": """import './styles/tokens.css'
import './styles/base.css'
import { vuetifyOptions } from './styles/vuetify-defaults'""",
        "backend/tests/test_records.py": """
def test_req_01_create(): pass
def test_req_02_duplicate(): assert response.status_code == 409
# def test_req_03_search(): assert False
""",
    })
    assert review == dict(fields=1, missing=[], requirements=3, unlinked=[1, 3], style=[])
    assert normalized({"review": review})["review"] == review


def test_includes_master_excludes_comments_test_fixtures_and_css():
    project = spec(tables=[
        {"name": "記録", "fields": [{"name": "製品名"}, {"name": "生産日"}]},
        {"name": "設備", "kind": "master", "fields": [{"name": "号機"}]},
    ])
    review = inspect_sources(project, {
        "frontend/src/App.vue": """<template>製品名<!-- 生産日 --></template>
<style>.号機 {font-size: 16px; gap: 5px}</style>""",
        "frontend/src/App.test.ts": "号機",
        "backend/main.py": "生産日",
    })
    assert review["fields"] == 3 and review["missing"] == [2, 3]
    assert review["style"] == ["shared", "font", "spacing"]


def test_no_structured_fields_is_not_a_missing_requirement():
    project = ProjectInput(name="集計", generation_prompt="集計表を表示する",
                           creation_profile={"app_pattern": "local_file_visualization", "mode": "prompt"})
    review = inspect_sources(project, scaffold_files())
    assert review["fields"] == review["requirements"] == 0
    assert review["missing"] == review["unlinked"] == []


@pytest.mark.parametrize("extra", [{"missing": [2]}, {"missing": [True]}, {"style": ["PRIVATE"]},
                                   {"raw": "PRIVATE"}, {"unlinked": [1, 1]}])
def test_invalid_metadata_is_discarded_without_losing_checks(extra):
    review = inspect_sources(spec(requirements=["検索"]), {})
    assert "review" not in normalized({"api": "passed", "review": review | extra})
    assert normalized({"api": "passed", "review": review | extra})["api"] == "passed"


def test_short_names_require_literal_matches_and_constant_asserts_are_not_linked():
    project = ProjectInput(name="台帳", purpose="商品を登録する", fields=[{"name": "ID"}, {"name": "商品"}],
                           requirements=["登録"])
    review = inspect_sources(project, {
        "frontend/src/Items.vue": '<template><div class="grid"><v-select label="商品" /></div></template>',
        "backend/tests/test_items.py": "def test_req_01_add(): assert True",
    })
    assert review["missing"] == [1]
    assert review["unlinked"] == [1]
