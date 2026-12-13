from backend.domain.source_flow import source_flow


def test_from_vue_button_to_fastapi_return():
    screen = '''<template><v-btn @click="save">保存</v-btn></template>
<script setup>
async function save() {
  await fetch(`/api/items/${id}`, {
    method: 'PUT',
    body: JSON.stringify(item)
  })
}
</script>'''
    server = '''router = APIRouter(prefix="/api")
@router.put("/items/{item_id}")
async def save(item_id: int):
    item = update(item_id)
    return item'''
    result = source_flow([("App.vue", screen), ("routes.py", server)])
    flow, = result["flows"]
    assert "保存" in flow["title"]
    assert [(s["path"], s["start"], s["end"]) for s in flow["steps"]] == [
        ("App.vue", 1, 1), ("App.vue", 3, 8), ("App.vue", 4, 5),
        ("routes.py", 2, 3), ("routes.py", 4, 4), ("routes.py", 5, 5)]
    assert result["sources"] == {"App.vue": screen, "routes.py": server}
    assert not result["partial"]


def test_unrelated_and_ambiguous_endpoints_stay_separate():
    server = '@app.get("/items")\ndef items():\n    return []'
    result = source_flow([("list.ts", 'const load = () => api("/items?page=1")'),
                          ("a.py", server), ("b.py", server),
                          ("c.py", server.replace("get", "post"))])
    assert len(result["flows"]) == 4
    assert all(len({s["path"] for s in f["steps"]}) == 1 for f in result["flows"])


def test_local_action_and_unsupported_files():
    result = source_flow([("tests/demo.py", '@app.get("/x")\ndef x(): pass'),
                          ("bad.py", "if :"), ("big.js", "x" * 250_001),
                          ("App.vue", '<button @click="clear">クリア</button>\nconst clear = () => reset()')])
    assert result["partial"]
    assert list(result["sources"]) == ["App.vue"]
    assert len(result["flows"][0]["steps"]) == 2
    assert source_flow([])["flows"] == []


def test_link_across_named_import_and_mounted_router():
    screen = '''<button @click="save">保存</button>
import { update as send } from "@/api/items"
async function save() {
  await send(id, item)
}'''
    helper = '''export async function update(id, item) {
  return axios.put(`/api/items/${id}`, item)
}'''
    main = '''from .routes import router as item_router
app.include_router(item_router, prefix="/api")'''
    server = '''router = APIRouter(prefix="/items")
@router.put("/{item_id}")
def update(item_id: int, item: Item):
    return store(item)'''
    entries = [("frontend/src/api/items.ts", helper), ("frontend/src/views/Edit.vue", screen),
               ("backend/main.py", main), ("backend/routes.py", server)]
    flow, = source_flow(entries)["flows"]
    assert "保存" in flow["title"]
    assert flow["link"] == dict(send=3, receive=4, method="PUT", url="/api/items/${id}", ambiguous=False)
    assert flow["steps"][3]["path"] == "frontend/src/api/items.ts"
    assert flow["steps"][4]["path"] == "backend/routes.py"
    assert "/api/items/{item_id}" in flow["steps"][4]["detail"]


def test_direct_imported_handler_and_mismatched_method():
    entries = [("src/App.vue", '''<button @click="load">読込</button>
import { load } from './items' '''),
               ("src/items.ts", 'export const load = () => fetch("/items")'),
               ("main.py", '@app.post("/items")\ndef create(): return 1')]
    front, back = source_flow(entries)["flows"]
    assert front["steps"][0]["title"] == "「読込」を押す"
    assert front["link"]["receive"] is None
    assert not front["link"]["ambiguous"]
    assert "link" not in back


def test_startup_links_to_auth_dependency_only_when_used():
    screen = '''onMounted(load)
async function load() {
  await fetch("/api/me")
}'''
    server = '''from backend.core.koyorina_auth import current_user as viewer
@app.get("/api/me")
def me(
    user = Depends(viewer),
):
    return user

@app.get("/status")
def status():
    return "ready"'''
    auth = "def current_user(request):\n    return identify(request)"
    result = source_flow([("App.vue", screen), ("backend/main.py", server),
                          ("backend/core/koyorina_auth.py", auth)])
    first, second = result["flows"]
    assert first["steps"][0]["startup"]
    receive = first["link"]["receive"]
    assert first["steps"][receive]["end"] == 5
    assert first["steps"][receive+1]["auth"]
    assert first["steps"][receive+1]["path"] == "backend/core/koyorina_auth.py"
    assert not any(s.get("auth") for s in second["steps"])


def test_learning_functions_match_platform_code():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    snippets = json.loads((root / "frontend/src/initialAccess.json").read_text())
    definitions = json.loads((root / "frontend/src/accessFunctions.json").read_text())
    for fn in definitions.values():
        source = (root / fn["path"]).read_text().splitlines()
        assert fn["code"] == "\n".join(source[fn["start"] - 1:fn["end"]])
        assert f'def {fn["name"]}(' in fn["code"]
        assert all(key in definitions for key in fn["calls"].values())
    for snippet in snippets.values():
        fn = definitions[snippet["definition"]]
        assert fn["path"] == snippet["path"]
        assert fn["start"] <= snippet["start"] <= snippet["end"] <= fn["end"]
    handoff = definitions[snippets["check"]["definition"]]
    assert {"previewable", "viewable"} <= handoff["calls"].keys()


def test_step_includes_function_and_only_reachable_helpers():
    result = source_flow([("main.py", """from lib import read
@app.get("/orders")
def orders(page: int) -> list:
    data = read(page)
    return data"""),
                          ("lib.py", "def read(page): return []"),
                          ("unused.py", "def read(page): return 42")])
    step = result["flows"][0]["steps"][-1]
    fn = result["definitions"][step["definition"]]
    assert step["start"] == 5 and (fn["start"], fn["end"]) == (2, 5)
    assert (fn["inputs"], fn["output"]) == ("page", "list")
    assert result["definitions"][fn["calls"]["read"]]["path"] == "lib.py"
    assert "unused.py" not in result["sources"]


def test_equipment_round_trip_across_three_helpers_and_vue_template():
    vue = """<template><v-select :items="equipments" /></template>
<script setup lang="ts">
import { getEquipment } from '@/api/dashboard'
onMounted(async () => {
  await load()
})
async function load() {
  const data = await getEquipment()
  equipments.value = data.items
}
</script>"""
    api = """import { request } from './client'
export function getEquipment() {
  return request<EquipmentList>('/equipments')
}"""
    client = """export async function request<T>(path: string) {
  const response = await fetch('/api' + path)
  return response.json()
}"""
    main = """from api import dashboard_api
app.include_router(dashboard_api.router, prefix="/api")"""
    server = """@router.get("/equipments")
def equipments():
    return {"items": []}"""
    entries = [("frontend/src/App.vue", vue), ("frontend/src/api/dashboard.ts", api),
               ("frontend/src/api/client.ts", client), ("backend/main.py", main),
               ("backend/api/dashboard_api.py", server)]
    flow, = source_flow(entries)["flows"]
    link = flow["link"]
    assert link["url"] == "/api/equipments"
    assert flow["steps"][0]["startup"]
    assert flow["steps"][link["receive"]]["path"] == "backend/api/dashboard_api.py"
    assert [(s["path"], s["start"]) for s in flow["steps"][link["resume"]:]] == [
        ("frontend/src/api/client.ts", 2), ("frontend/src/App.vue", 8),
        ("frontend/src/App.vue", 9), ("frontend/src/App.vue", 1)]


def test_separate_return_paths_for_callers_and_unmatched_endpoint():
    vue = """<template><p v-for="item in rows">{{ item }}</p></template>
onMounted(load)
async function load() {
  const res = await fetch(`${BASE}/equipments`)
  const data = await res.json()
  rows.value = data.items
}
const BASE = '/api'"""
    server = """@app.get("/api/equipments")
def equipments(): return []
@app.delete("/api/equipments")
def remove(): return None"""
    result = source_flow([("frontend/A.vue", vue), ("frontend/B.vue", vue), ("backend/main.py", server)])
    a, b, delete = result["flows"]
    for flow, path in ((a, "frontend/A.vue"), (b, "frontend/B.vue")):
        assert [s["start"] for s in flow["steps"][flow["link"]["resume"]:]] == [4, 5, 6, 1]
        assert flow["steps"][-1]["path"] == path
    assert "link" not in delete


def test_python_calls_include_try_return_and_nested_imports():
    api = """import services.images as images
from services.source import resolve as resolve_source
def _settings(number):
    return number
@router.get("/images")
def color_index_images(equipment):
    settings = _settings(equipment)
    source = resolve_source(settings)
    try:
        return images.query_images(
            source)
    except ValueError:
        raise"""
    service = """def query_images(data):
    return Reader.fetch(data)
class Reader:
    @classmethod
    def fetch(cls, data):
        return cls.read(data)
    @classmethod
    def read(cls, data):
        return data"""
    result = source_flow([("backend/api/color_index_api.py", api),
                          ("backend/services/images.py", service),
                          ("backend/services/source.py", "def resolve(settings): return settings")])
    steps = result["flows"][0]["steps"]
    assert steps[-1]["title"] == "結果を返す"
    assert (steps[-1]["start"], steps[-1]["end"]) == (10, 11)
    definitions = result["definitions"]
    fn = definitions[steps[0]["definition"]]
    assert [(s["name"], s["line"]) for s in fn["sites"]] == [
        ("_settings", 7), ("resolve_source", 8), ("images.query_images", 10)]
    assert fn["calls"]["resolve_source"] == "backend/services/source/resolve"
    for name in ["images.query_images", "Reader.fetch", "cls.read"]:
        fn = definitions[fn["calls"][name]]
    assert fn["name"] == "read"


def test_python_does_not_follow_shadowed_helpers_or_nested_bodies():
    data = source_flow([("api.py", """def read(): return 42
def hidden(): return 1
@app.get("/test")
def test(read):
    def inner():
        return hidden()
    return read()""")])
    assert set(data["definitions"]) == {"api/test"}


def test_vue_fetch_imported_url_through_ts_reexport_and_response():
    vue = """<v-data-table :items="rows" />
import { manufacturingOrdersApi } from '@/api'
async function refresh() {
  const response = await fetch(manufacturingOrdersApi, { cache: 'no-store' })
  if (!response.ok) throw new Error()
  rows.value = await response.json()
}
onMounted(refresh)"""
    api = """const prefix = '/api'
export const orders: string = `${prefix}/manufacturing-orders` as const"""
    server = """@app.get("/api/manufacturing-orders")
def orders():
    return []"""
    entries = [("frontend/src/components/ProcessInventory.vue", vue),
               ("frontend/src/api/index.ts", "export { orders as manufacturingOrdersApi } from './routes'"),
               ("frontend/src/api/routes.ts", api), ("backend/api/orders.py", server)]
    result = source_flow(entries)
    flow, = result["flows"]
    steps, link = flow["steps"], flow["link"]
    assert link["method"] == "GET" and link["url"] == "/api/manufacturing-orders"
    assert steps[link["send"]]["start"] == 4
    assert steps[link["receive"]]["path"] == entries[3][0]
    url = steps[link["send"] - 1]
    assert (url["path"], url["start"]) == (entries[2][0], 2)
    fn = result["definitions"][steps[1]["definition"]]
    assert fn["references"]["manufacturingOrdersApi"] == url["definition"]
    assert result["definitions"][url["definition"]]["constant"]
    assert steps[-1]["title"] == "画面に反映する" and steps[-1]["start"] == 1

    from backend.domain.flow_analysis import structure_batches, StructureAnswer, organize_batch
    for focus in (None, 0):
        _, evidence = next(structure_batches(result, focus))
        answer = StructureAnswer(flows=[dict(feature=0, title="一覧", summary="取得",
            client=[dict(id=0, line=4, detail="通信")], server=0, reason="一致", response="表示")])
        analyzed = organize_batch(result, evidence, answer)["0"]
        assert analyzed["steps"][link["send"] - 1] == url
        assert analyzed["steps"][-1] == steps[-1]


def test_namespace_function_import_and_alias_url_in_ts():
    vue = """import * as orders from './api'
async function save() {
  await orders.create()
}
onMounted(save)"""
    ts = """import { endpoint as url } from './routes.js'
export async function create() {
  return fetch(url + '/new', { method: 'POST' })
}"""
    data = source_flow([("frontend/App.vue", vue), ("frontend/api.ts", ts),
                        ("frontend/routes.ts", "export const endpoint = '/orders';"),
                        ("backend/main.py", '@app.post("/orders/new")\ndef create(): return 1')])
    flow, = data["flows"]
    assert flow["link"]["method"] == "POST"
    assert flow["link"]["receive"] is not None
    assert data["definitions"]["frontend/App.vue/save"]["calls"]["orders.create"] == "frontend/api.ts/create"
    assert flow["steps"][2]["path"] == "frontend/api.ts"
    assert flow["steps"][3]["path"] == "frontend/routes.ts"


def test_unknown_shadowed_or_circular_ts_url_is_not_guessed():
    for source, params in [("const url = '/orders'", ""), ("export const url = '/orders'", "url: string"),
                           ("export const url = other\nconst other = url", "")]:
        vue = f"""import {{ url }} from './api'
async function load({params}) {{
  return fetch(url)
}}
onMounted(load)"""
        result = source_flow([("frontend/App.vue", vue), ("frontend/api.ts", source),
                              ("backend/main.py", '@app.get("/orders")\ndef orders(): return []')])
        assert len(result["flows"]) == 2
        assert not result["flows"][0].get("link")


def test_default_ts_function_and_typed_arrow_handler():
    data = source_flow([("frontend/src/App.vue", """import read from '@/client'
const refresh = async (): Promise<void> => {
  await read()
}
onMounted(refresh)"""),
                        ("frontend/src/client.ts", """export default async function load() {
  return fetch('/data')
}"""), ("backend/main.py", '@app.get("/data")\ndef data(): return []')])
    flow, = data["flows"]
    assert flow["steps"][0]["startup"]
    assert flow["steps"][2]["definition"] == "frontend/src/client.ts/load"
    assert flow["link"]["receive"] is not None
