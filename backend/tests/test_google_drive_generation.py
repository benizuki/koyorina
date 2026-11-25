"""生成アプリに、Googleドライブの読み取りをOAuth仲介で作らせる規約・スキル・プロンプト。"""
import re
from pathlib import Path

import pytest

from backend.domain.generation import (GOOGLE_DRIVE_NOTE, GOOGLE_DRIVE_UNAVAILABLE_NOTE, PACKAGED_CONVENTIONS,
                                       generation_prompt, google_drive_note, instruction_prompt, manifest_prompt, mentions_google_drive,
                                       skill_catalogue)
from backend.domain.projects import GoogleDriveAvailability, ProjectInput
from backend.tests.test_projects import INPUT

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "Skills" / "google-drive-integration"


def spec(purpose, drive=None):
    return ProjectInput(**{**INPUT, "purpose": purpose, "google_drive": drive})


@pytest.mark.parametrize("text", [
    "Googleドライブのフォルダにあるファイルを集計する", "Google Drive の共有リンクを読み込む", "gdrive から取り込む",
    "ドライブの共有フォルダを指定して処理する", "共有されたスプレッドシートをGoogleドライブから読む",
])
def test_drive_requirements_are_recognised(text):
    assert mentions_google_drive(spec(text))


@pytest.mark.parametrize("text", ["ドライブレコーダーの映像を管理する", "商品の台帳を作る", "ファイルをアップロードして集計する"])
def test_other_requirements_do_not_get_the_drive_note(text):
    assert not mentions_google_drive(spec(text)) and google_drive_note(spec(text)) == ""


DRIVE = "Googleドライブの共有フォルダにあるCSVを集計する"


def test_an_enabled_tenant_is_told_to_use_the_broker_and_the_skill():
    note = google_drive_note(spec(DRIVE, GoogleDriveAvailability()))
    assert note == GOOGLE_DRIVE_NOTE
    assert "google-drive-integration" in note and "never holds a Google credential" in note
    assert "service account" in note and "Do not use" in note
    # リンクやIDを貼らせるのではなく、ファイル選択ダイアログから選ばせる。
    assert "file selection dialog" in note and "Googleドライブから選ぶ" in note
    assert "Do NOT build an input field for a share link" in note
    assert "httpx" in note and "request_selection" in note and "Never try to skip that confirmation" in note
    prompt = generation_prompt(spec(DRIVE, GoogleDriveAvailability()))
    assert "google-drive-integration" in prompt
    assert "httpx" in manifest_prompt(spec(DRIVE, GoogleDriveAvailability()))


def test_a_tenant_without_the_feature_must_not_invent_a_workaround():
    note = google_drive_note(spec(DRIVE))
    assert note == GOOGLE_DRIVE_UNAVAILABLE_NOTE
    assert "NEXT:" in note and "service account" in note and "upload" in note
    assert "httpx" not in manifest_prompt(spec(DRIVE))


def test_a_change_request_is_told_whether_drive_can_be_used():
    """作成済みのアプリを「OAuthで読むように直して」と頼む場合。修正依頼には仕様が入らない。"""
    request = "Googleドライブの読み込みを、共有フォルダの権限ではなくOAuthで行うように直してください。"
    enabled, disabled = spec("商品の台帳を作る", GoogleDriveAvailability()), spec("商品の台帳を作る")
    assert GOOGLE_DRIVE_NOTE in instruction_prompt(request, enabled)
    assert GOOGLE_DRIVE_UNAVAILABLE_NOTE in instruction_prompt(request, disabled)
    # 関係のない修正には付けない（元の要件にDriveがあっても）。依頼文はそのまま最後に来る。
    other = instruction_prompt("ボタンの色を変えてください。", spec(DRIVE, GoogleDriveAvailability()))
    assert "Google Drive" not in other and other.endswith("ボタンの色を変えてください。")
    # どの生成AIの経路も、仕様を添えて呼ぶ。
    for name in ("agent", "antigravity_sdk_agent", "claude_agent", "openai_compatible_agent"):
        text = (ROOT / f"backend/worker/{name}.py").read_text(encoding="utf-8")
        assert not re.search(r"instruction_prompt\((?:payload\.)?instruction\)", text), name


def test_the_google_drive_flag_is_not_saved_with_the_project_spec():
    spec_ = spec(DRIVE, GoogleDriveAvailability())
    assert "google_drive" not in spec_.model_dump(exclude={"llm", "google_drive"})
    assert ProjectInput(**INPUT).model_dump().get("google_drive") is None


def test_the_skill_is_discoverable_and_says_when_to_use_it():
    names = {name: summary for name, summary in skill_catalogue(ROOT / "Skills")}
    assert "google-drive-integration" in names
    summary = names["google-drive-integration"]
    assert "Google ドライブ" in summary and "google_drive.available" in summary
    assert len(summary) < 1200  # 一覧に切り詰められずに載る


def test_the_skill_ships_the_parts_the_document_promises():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for path in re.findall(r"`([\w./-]+\.(?:py|ts|vue))`", text):
        if "/" in path and not path.startswith(("backend/", "frontend/")):
            assert list(SKILL.rglob(Path(path).name)), path
    for relative in ("backend/core/koyorina_drive.py", "backend/api/drive_api.py", "backend/tests/test_koyorina_drive.py",
                     "frontend/src/composables/useDriveFiles.ts", "frontend/src/components/DriveFileSelector.vue"):
        assert (SKILL / "assets" / relative).is_file(), relative


def test_the_conventions_name_the_skill_and_the_same_contract_as_the_code():
    text = (PACKAGED_CONVENTIONS / "AGENTS.md").read_text(encoding="utf-8")
    section = text.split("## Googleドライブから読み込む機能")[1].split("\n## ")[0]
    for word in ("google-drive-integration", "google_drive.available", "X-Forge-Drive-Grant", "KOYORINA_INTERNAL_URL",
                 "/internal/google/connection", "/internal/google/selections", "X-Koyorina-Needs-Consent", "httpx",
                 "confirm_url", "request_selection", "picker-sessions", "picker_url", "ファイル選択ダイアログ",
                 "共有リンクやIDの入力欄は作らない", "koyorina.drive.selected", "koyorina.drive.cancelled"):
        assert word in section, word
    assert "サービスアカウント" in section and "作らない" in section
    # 規約に書いたAPIが、実際の本体に存在する。
    api = (ROOT / "backend/api/google_internal.py").read_text(encoding="utf-8")
    for path in ("/connection", "/picker-sessions", "/selections", "/children", "/content"):
        assert path in api


def test_every_part_follows_the_confirmation_flow():
    """指定は利用者の確認で成立する。以前の形（バックエンドだけで指定が済む）を、どこにも残さない。"""
    texts = {path: path.read_text(encoding="utf-8") for path in SKILL.rglob("*")
             if path.is_file() and path.suffix in {".py", ".ts", ".vue", ".md"}}
    texts[PACKAGED_CONVENTIONS / "AGENTS.md"] = (PACKAGED_CONVENTIONS / "AGENTS.md").read_text(encoding="utf-8")
    for path, text in texts.items():
        assert "add_selection" not in text, path
    composable = (SKILL / "assets/frontend/src/composables/useDriveFiles.ts").read_text(encoding="utf-8")
    assert "event.origin !== origin" in composable and "event.source !== popup" in composable
    pages = (ROOT / "backend/api/google_picker.py").read_text(encoding="utf-8")
    for kind in ("koyorina.drive.selected", "koyorina.drive.cancelled", "koyorina.drive.connected"):
        assert kind in pages, kind


def test_the_dialog_is_the_standard_way_to_choose_a_file():
    """OAuthで同意した利用者に、リンクやIDを調べて貼らせない。部品そのものが、その形になっていること。"""
    selector = (SKILL / "assets/frontend/src/components/DriveFileSelector.vue").read_text(encoding="utf-8")
    assert "drive.pick()" in selector and "Googleドライブから選ぶ" in selector
    assert "v-text-field" not in selector and "共有リンク" not in selector
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for rule in ("選び方は、ファイル選択ダイアログが標準", "共有リンクやIDの入力欄は作らない",
                 "選ばずに閉じたときはエラーにしない", "扱えない種類が選ばれたら"):
        assert rule in text, rule


def test_the_generated_code_parts_hold_no_google_credentials():
    for path in (SKILL / "assets").rglob("*"):
        if path.is_file() and path.suffix in {".py", ".ts", ".vue"}:
            text = path.read_text(encoding="utf-8").lower()
            for word in ("google.oauth2", "googleapiclient", "service_account", "private_key", "client_secret"):
                assert word not in text, (path.name, word)
