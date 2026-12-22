<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import GenerationProgress from './GenerationProgress.vue'
import GenerationChecks from './GenerationChecks.vue'
import SelectedModels from './SelectedModels.vue'
import GenerationPlan from './GenerationPlan.vue'
import { useAttachments } from '@/composables/useAttachments'
import { renderMarkdown } from '@/composables/useMarkdown'
import { modelRole, useModels } from '@/composables/useModels'
import { stored } from '@/composables/useStored'
import { useVoice } from '@/composables/useVoice'
import type { CodexStatus, GenerationJob, GenerationChoice as Choice, GenerationMode, ModelRole, Project } from '@/types'
const props = defineProps<{
  generate: (choice: Choice) => Promise<boolean>
  instruct: (text: string, choice: Choice) => Promise<boolean>
  project: Project; jobs: GenerationJob[]; loading: boolean; enabled: boolean
  status?: CodexStatus; active: boolean
  importPhase?: 'uploading' | 'analyzing' | 'saving' | 'failed'
  importError?: string
  importChatId?: string
  importCanSaveCode?: boolean
}>()
const importMessages = {
  uploading: 'ZIPを送信し、ソースと実行構成を検査しています。',
  analyzing: 'AIでソースを読み、機能と業務ルールを仕様にまとめています。',
  saving: '分析結果と取り込んだコードを保存しています。',
  failed: 'ZIPの取り込みに失敗しました。',
}
const aiImport = (job: GenerationJob) => job.source_type === 'local_codex' && !!job.provider
const zipImport = (job: GenerationJob) => aiImport(job)
  || (job.source_type === 'local_codex' && job.instruction === '既存WebアプリをZIPから取り込み')
const emit = defineEmits<{
  approvePlan: [jobId: string]; cancel: [jobId: string]; revalidate: [jobId: string]; connect: []; saveImportCode: [] }>()
const text = ref('')
const newChatId = () => crypto.randomUUID()
const currentChat = ref('')
const multi = ref(false)
const settingsOpen = ref(false)
const { models, roles, automatic, loaded: modelsLoaded, codexStatus, retrying, refresh: refreshModels } = useModels()
// 前回選んだものを覚えておく。毎回選び直すのは手間でしかない。
const model = stored('model', ''), effort = stored('effort', 'medium')
const chosen = computed(() => models.value.find(m => m.id === model.value))
const efforts = computed(() => chosen.value?.efforts ?? [])
const choices = computed(() => models.value.map(m => ({ title: m.label, value: m.id })))
// 選択肢が届いたら1つ選んでおく。未選択の行を見せても選ぶ手間が増えるだけ。
watch([models, modelsLoaded, retrying], ([list, loaded]) => {
  // 初回取得前の空配列で保存値を消さない。取得失敗時も、次回復旧に備えて残す。
  if (!loaded || !list.length) return
  // Codexの準備中と、失敗して取り直している間は、覚えていたCodexのモデルが一覧に無いだけ。選び直すと上書きされて戻らない。
  if ((codexStatus.value === 'preparing' || retrying.value) && !list.some(m => m.id === model.value) && model.value) return
  // 覚えていたモデルが今も選べるならそれを使う。無くなっていたときだけ選び直す。
  if (!list.some(m => m.id === model.value)) model.value = (list.find(m => m.is_default) ?? list[0])?.id ?? ''
}, { immediate: true })
// 一覧取得後にも検証する。モデル名が保存値のままならmodel自体は変化しないため。
watch([model, efforts], () => {
  if (!efforts.value.length) return
  if (!efforts.value.includes(effort.value)) {
    effort.value = chosen.value?.default_effort || efforts.value[0]
  }
})
// 添付と音声。どちらも依頼を送る前の入力を助けるもので、送信自体は変えない。
const files = useAttachments(props.project.id)
const voice = useVoice(() => props.project.tenant_id)
const picker = ref<HTMLInputElement>()
const pasteNotice = ref('')
const imagePreviews = ref<Record<string, string>>({})
const imageSuffix: Record<string, string> = {
  'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp',
}
function rememberPreview(name: string, file: File) {
  if (!file.type.startsWith('image/')) return
  imagePreviews.value = { ...imagePreviews.value, [name]: URL.createObjectURL(file) }
}
function attach(event: Event) {
  const input = event.target as HTMLInputElement
  const selected = Array.from(input.files ?? [])
  input.value = ''
  if (!selected.length) return
  pasteNotice.value = 'ファイルを添付しています。'
  let added = 0
  const failures: string[] = []
  for (const file of selected) {
    if (files.add(file)) added++
    else failures.push(`${file.name}（${files.error.value}）`)
  }
  if (failures.length) files.error.value = failures.join('、')
  pasteNotice.value = added ? `${added}件のファイルを添付しました。この依頼と一緒に送信されます。` : ''
}
// 長い文章（エラーの全文やログ）は、依頼の欄に入れずテキストの添付にする。Codex と同じ考え方。
// 欄は2000字で切れるので、そのまま貼ると末尾（たいてい肝心のところ）が黙って落ちる。
const LONG_PASTE_CHARS = 1000, LONG_PASTE_LINES = 20
function isLongText(value: string) {
  return value.length > LONG_PASTE_CHARS || value.split('\n').length > LONG_PASTE_LINES
}
const stamp = () => new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 17)
function pasteLongText(value: string) {
  const name = `貼り付けテキスト_${stamp()}_${crypto.randomUUID().slice(0, 8)}.txt`
  pasteNotice.value = '長い文章をテキストファイルとして添付しています。'
  if (files.add(new File([value], name, { type: 'text/plain', lastModified: Date.now() }))) {
    const lines = value.split('\n').length
    pasteNotice.value = `長い文章（${value.length.toLocaleString()}字・${lines}行）を「${name}」として添付しました。`
      + '依頼の欄には、してほしいこと（例：このエラーを直して）を書いてください。'
  } else pasteNotice.value = ''
}
function pasteImages(event: ClipboardEvent) {
  const direct = Array.from(event.clipboardData?.files ?? [])
  const fromItems = direct.length ? [] : Array.from(event.clipboardData?.items ?? [])
    .map(item => item.kind === 'file' ? item.getAsFile() : null).filter((file): file is File => !!file)
  const images = [...direct, ...fromItems].filter(file => file.type.startsWith('image/'))
  const pasted = images.length ? '' : event.clipboardData?.getData('text/plain') ?? ''
  if (pasted && isLongText(pasted)) {
    event.preventDefault()
    if (props.active || props.loading || files.loading.value) return
    pasteLongText(pasted)
    return
  }
  if (!images.length) return
  event.preventDefault()
  if (props.active || props.loading || files.loading.value) return
  pasteNotice.value = '画像を添付しています。'
  let added = 0
  for (const [index, image] of images.entries()) {
    const suffix = imageSuffix[image.type]
    if (!suffix) {
      files.error.value = '貼り付けられる画像はPNG・JPEG・GIF・WebPです。'
      continue
    }
    const name = `貼り付け画像_${stamp()}_${index + 1}_${crypto.randomUUID().slice(0, 8)}${suffix}`
    const named = new File([image], name, { type: image.type, lastModified: Date.now() })
    if (files.add(named)) added += 1
  }
  pasteNotice.value = added ? `${added}件の画像を添付しました。この依頼と一緒に送信されます。` : ''
}
function removeAttachment(name: string) {
  files.remove(name)
  pasteNotice.value = ''
}
async function dictate() {
  if (voice.recording.value) {
    const said = await voice.stop()
    if (said) text.value = text.value ? `${text.value} ${said}` : said
  } else await voice.start()
}
const size = (bytes: number) => bytes < 1024 * 1024
  ? `${Math.max(1, Math.round(bytes / 1024))}KB` : `${(bytes / 1024 / 1024).toFixed(1)}MB`
const thread = ref<HTMLElement>()
// 古い順に並べる。会話として上から読めるようにする。
const chats = computed(() => {
  const groups = new Map<string, GenerationJob[]>()
  for (const job of [...props.jobs].reverse()) {
    const group = groups.get(job.chat_id) ?? []
    group.push(job); groups.set(job.chat_id, group)
  }
  return [...groups.entries()].reverse().map(([id, jobs]) => {
    const first = jobs[0]
    return { value: id, title: first.instruction?.trim().slice(0, 32) || '初回開発' }
  })
})
const chatChoices = computed(() => currentChat.value && !chats.value.some(chat => chat.value === currentChat.value)
  ? [{ value: currentChat.value, title: '新しいチャット' }, ...chats.value] : chats.value)
const exchanges = computed(() => [...props.jobs]
  .filter(job => job.chat_id === currentChat.value).reverse())
const generated = computed(() => props.jobs.some(j => j.status === 'generated'))
// automatic は管理者の設定。利用者の切り替えはこのチャット内だけで保持する。
const useAuto = ref(true)
const manualModel = ref<ModelRole | null>(null)
const manualCoder = computed(() => useAuto.value ? null : manualModel.value)
const autoEffort = ref(''), manualEffort = ref('')
const requestedEffort = computed({
  get: () => useAuto.value ? autoEffort.value : manualEffort.value,
  set: (value: string) => {
    if (useAuto.value) autoEffort.value = value
    else manualEffort.value = value
  },
})
watch(useAuto, enabled => {
  if (!enabled && !manualModel.value) manualModel.value = roles.value?.coder ?? null
})
watch(roles, current => {
  const selected = manualModel.value
  if (selected && !current?.automatic?.candidates.some(m => m.provider === selected.provider && m.model === selected.model)) {
    manualModel.value = null
    manualEffort.value = ''
  }
})
const effortChoices = computed(() => {
  const candidates = useAuto.value ? roles.value?.automatic?.candidates ?? [] : manualCoder.value ? [manualCoder.value] : []
  const supported = new Set(models.value.flatMap(option => {
    const m = modelRole(option)
    return candidates.some(c => c.provider === m.provider && c.model === m.model) ? option.efforts : []
  }))
  return ['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'].filter(e => supported.has(e))
})
watch(effortChoices, list => { if (!list.includes(requestedEffort.value)) requestedEffort.value = '' })
const assignment = computed(() => automatic.value || multi.value ? roles.value : undefined)
const providerLabels = { codex: 'Codex', gemini: 'Gemini', claude: 'Anthropic', openai_compatible: 'OpenAI互換API' }
const manualChoices = computed(() => (roles.value?.automatic?.candidates ?? []).map(m => ({
  title: m.model + '（' + providerLabels[m.provider] + '）', value: m,
})))
const allowedNames = computed(() => [...new Set(manualChoices.value.map(m => providerLabels[m.value.provider]))].join('・'))
const mode = ref<GenerationMode>('standard')
const modes = { standard: '標準', fast: '高速', quality: '高品質', auto: '自動' }
const resolvedMode = computed(() => {
  if (mode.value !== 'auto') return mode.value
  const p = props.project
  if (p.tables.length > 1 || (p.requirements?.length ?? 0) >= 5 || (p.generation_prompt?.length ?? 0) > 1200) return 'quality'
  const change = text.value.trim()
  return generated.value && [...change].length <= 100 && /色|余白|フォント|見出し|文言/.test(change) ? 'fast' : 'standard'
})
const coderKey = computed(() => resolvedMode.value === 'fast' && assignment.value?.fast_coder ? 'fast_coder'
  : resolvedMode.value === 'quality' && assignment.value?.quality_coder ? 'quality_coder' : 'coder')
const coder = computed(() => assignment.value?.[coderKey.value])
const depth = (role: string) => {
  const level = assignment.value?.efforts?.[role]
  return level ? `（${level.toUpperCase()}）` : ''
}
const provider = computed(() => coder.value?.provider || chosen.value?.provider || props.status?.generator || 'codex')
const settingsSummary = computed(() => {
  if (automatic.value) {
    const label = useAuto.value ? 'AIおまかせ' : manualCoder.value?.model ?? '実装モデルを選択してください'
    return [label, requestedEffort.value.toUpperCase()].filter(Boolean).join(' · ')
  }
  if (assignment.value) return `マルチモデル · ${modes[resolvedMode.value]} · ${coder.value?.model}`
  return [chosen.value?.label, efforts.value.length ? effort.value.toUpperCase() : ''].filter(Boolean).join(' · ')
})
const needsCodex = computed(() => (automatic.value ? manualCoder.value?.provider : provider.value) === 'codex')
const ready = computed(() => modelsLoaded.value && (!(multi.value || automatic.value) || !!assignment.value) && props.enabled && props.project.status === 'approved'
  && (!automatic.value || useAuto.value || !!manualCoder.value)
  && (!props.project.default_provider || !!chosen.value)
  && (!needsCodex.value || props.status?.status === 'connected'))
const labels = { starting: '環境を準備中', generating: '作成中', generated: '作成完了', failed: '失敗' }
const running = computed(() => props.jobs.find(j => ['starting', 'generating'].includes(j.status)))
// 失敗・停止した最新の生成は、作り直さずに作業場所の検査をやり直せる。
// 作業場所には最新の生成の中身しか無いので、古い生成は対象にしない。
// 検査で落ちたあとに再生成を止めると最新は「停止」になるので、失敗の理由では絞らない。
const latestJobId = computed(() => [...props.jobs]
  .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0]?.id)
const canRevalidate = (job: GenerationJob) => job.status === 'failed' && job.id === latestJobId.value
  && job.source_type === 'managed_codex' && !job.checks?.execution?.limited
  && (!job.checks?.execution?.approval || job.checks.execution.approval === 'approved')
function startNewChat() { currentChat.value = newChatId(); text.value = '' }
// 変換確定のEnterで送らない。IME中はkeydownのisComposingが立つ。
function submitKey(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  send()
}
async function send() {
  if (props.active || props.loading || files.loading.value || !ready.value) return
  const choice: Choice = { model: model.value, effort: efforts.value.length ? effort.value : '',
                           provider: chosen.value?.provider ?? '', chat_id: currentChat.value || newChatId() }
  if (automatic.value) {
    Object.assign(choice, { provider: '', model: '', effort: requestedEffort.value, roles: assignment.value, mode: useAuto.value ? 'auto' : 'standard' })
    if (manualCoder.value) choice.manual_coder = manualCoder.value
  } else if (assignment.value) Object.assign(choice, coder.value, { roles: assignment.value, mode: mode.value, effort: '' })
  const followUp = generated.value
  const instruction = text.value.trim()
  if (followUp && !instruction) return
  const accepted = await files.submit(attachments => {
    if (props.active || props.loading || !ready.value) return Promise.resolve(false)
    choice.attachments = attachments
    return followUp ? props.instruct(instruction, choice) : props.generate(choice)
  })
  if (accepted) {
    text.value = ''
    pasteNotice.value = ''
  }
}
onMounted(() => { refreshModels(props.project.tenant_id) })
watch(() => props.jobs, jobs => {
  const active = jobs.find(job => ['starting', 'generating'].includes(job.status))
  if (active) currentChat.value = active.chat_id
  else if (!currentChat.value) currentChat.value = jobs[0]?.chat_id ?? newChatId()
}, { immediate: true, deep: true })
watch(files.items, items => {
  const present = new Set(items.map(file => file.name))
  for (const file of items) {
    if (!Object.prototype.hasOwnProperty.call(imagePreviews.value, file.name)) rememberPreview(file.name, file)
  }
  const remaining: Record<string, string> = {}
  for (const [name, url] of Object.entries(imagePreviews.value)) {
    if (present.has(name)) remaining[name] = url
    else URL.revokeObjectURL(url)
  }
  imagePreviews.value = remaining
}, { immediate: true })
watch(() => props.importChatId, id => { if (id) currentChat.value = id })
watch([() => props.jobs.length, () => props.importPhase, () => props.importChatId], async () => {
  await nextTick()
  thread.value?.scrollTo({ top: thread.value.scrollHeight, behavior: 'smooth' })
})
onUnmounted(() => Object.values(imagePreviews.value).forEach(url => URL.revokeObjectURL(url)))
</script>

<template>
  <div class="chat">
    <div class="chat-toolbar">
      <v-select v-if="chats.length" v-model="currentChat" :items="chatChoices" label="開発チャット"
        density="compact" hide-details class="chat-picker" />
      <span v-else class="meta">新しい開発チャット</span>
      <v-btn v-if="generated" variant="outlined" size="small" prepend-icon="mdi-message-plus-outline"
        :disabled="active" @click="startNewChat">新しいチャット</v-btn>
    </div>
    <div ref="thread" class="thread">
      <p v-if="!exchanges.length && !importPhase" class="tip">
        {{ generated ? '新しい改良内容を入力してください。このチャット内に依頼と結果をまとめます。'
          : '承認した仕様からアプリを作ります。下の「作成を依頼」で始めてください。' }}
      </p>
      <div v-for="job in exchanges" :key="job.id" class="exchange">
        <!-- 自分が出した依頼だと一目で分かるようにする。この下が、それに対する応答。 -->
        <p class="who"><v-icon size="14" icon="mdi-account-outline" /><span>依頼</span></p>
        <p v-if="job.instruction" class="bubble bubble--mine">{{ job.instruction }}</p>
        <p v-else class="bubble bubble--mine">承認した仕様（第{{ job.revision }}版）からアプリを作成</p>
        <!-- この依頼に添えた資料。次の依頼には持ち越さない。 -->
        <div v-if="job.attachments?.length" class="attached">
          <span v-for="name in job.attachments" :key="name" class="chip chip--sm">
            <v-icon size="12" icon="mdi-paperclip" />{{ name }}
          </span>
        </div>
        <div class="reply">
          <span class="chip chip--pill"
            :class="job.status === 'failed' ? 'chip--danger' : job.status === 'generated' ? 'chip--brand' : 'chip--warn'">
            {{ labels[job.status] }}
          </span>
          <span class="meta">{{ new Date(job.created_at).toLocaleString('ja-JP') }}</span>
          <span class="meta">{{ job.source_type === 'imported_archive' ? 'ZIPから取り込み'
            : aiImport(job) ? 'ZIP取り込み・AI仕様化'
            : zipImport(job) ? 'ZIPから取り込み'
            : job.source_type === 'local_codex' ? '手元のCodexアプリ' : 'AppGen' }}</span>
        </div>
        <SelectedModels v-if="job.status === 'generating' && job.checks?.selection" :selection="job.checks.selection" />
        <p v-else-if="!job.checks?.selection && job.model && job.effort" class="meta">
          実装　{{ job.model }}（思考レベル {{ job.effort.toUpperCase() }}）
        </p>
        <GenerationPlan v-if="job.checks?.planning" :result="job.checks.planning" />
        <v-alert v-if="job.status === 'generating' && job.checks?.execution?.approval === 'waiting'"
          type="info" variant="tonal" density="compact" class="my-2">
          実装前に計画を確認してください。15分以内に承認しない場合は停止します。
          <v-btn :disabled="loading || !enabled" class="my-1" @click="emit('approvePlan', job.id)">計画を承認して実装</v-btn>
        </v-alert>
        <GenerationChecks v-if="job.status === 'generated' || (job.status === 'failed' && job.checks)" :checks="job.checks"
          :spec="project.spec_revision === job.revision ? project : undefined" />
        <!-- 生成AIの最後の報告。Codex や Claude の画面と同じく、作業の締めくくりとして読める形で出す。
             本文は実行環境で伏せ字にしてあり、Markdownは HTML を通さない描画器で組み立てる。 -->
        <template v-if="job.summary || job.next_steps?.length">
          <p class="who who--ai"><v-icon size="14" icon="mdi-robot-outline" />
            <span>{{ zipImport(job) ? 'ZIP取り込み結果' : 'AppGenの報告' }}</span></p>
          <div class="bubble bubble--ai">
            <div v-if="job.summary" class="report" v-html="renderMarkdown(job.summary)" />
            <template v-if="job.next_steps?.length">
              <p class="next-title">{{ aiImport(job) ? '確認が必要な点' : '次に頼めること' }}</p>
              <ul class="next"><li v-for="step in job.next_steps" :key="step">{{ step }}</li></ul>
            </template>
          </div>
        </template>
        <p v-if="job.error" class="tip tip--warn">{{ job.error }}</p>
        <div v-if="canRevalidate(job) && enabled" class="revalidate">
          <v-btn variant="tonal" color="primary" size="small" prepend-icon="mdi-shield-refresh-outline"
            :loading="loading" :disabled="loading || !!running" @click="emit('revalidate', job.id)">
            作り直さずに再検査して完了にする</v-btn>
          <span class="meta">書けているファイルをもう一度検査します。通れば、生成し直さずに完了になります。</span>
        </div>
        <GenerationProgress :project-id="project.id"
          :job-id="job.id" :active="['starting', 'generating'].includes(job.status)" />
      </div>
      <div v-if="importPhase" class="exchange">
        <p class="who who--ai"><v-icon size="14" icon="mdi-robot-outline" /><span>ZIP取り込み・AI仕様化</span></p>
        <div class="bubble bubble--ai" role="status">
          <v-progress-circular v-if="importPhase !== 'failed'" indeterminate size="16" width="2" class="mr-2" />
          {{ importMessages[importPhase] }}
          <p v-if="importPhase === 'failed'" class="tip tip--warn">{{ importError }}</p>
          <v-btn v-if="importPhase === 'failed' && importCanSaveCode" variant="tonal" size="small"
            :disabled="loading || active" class="mt-2" @click="emit('saveImportCode')">AI分析を省略してコードだけ登録</v-btn>
        </div>
      </div>
    </div>
    <div class="composer" @paste.capture="pasteImages">
      <p v-if="project.status !== 'approved'" class="tip tip--warn">
        先に仕様タブで内容を確認し、承認してください。
      </p>
      <p v-else-if="!enabled" class="tip tip--warn">AppGenの実行環境が未接続です。</p>
      <template v-else-if="needsCodex && status && status.status !== 'connected'">
        <p class="tip tip--warn">
          ご本人のCodexアカウントへのログインが必要です。Geminiのモデルを選べば、接続なしで作成できます。
        </p>
        <v-btn variant="outlined" size="small" @click="emit('connect')">Codexの接続へ</v-btn>
      </template>
      <button v-if="!generated" type="button" class="paste-target"
        :disabled="active || loading || files.loading.value" @click="picker?.click()">
        <v-icon icon="mdi-image-plus-outline" />
        <span>クリックして画像や資料を選択。画像は貼り付けもできます。</span>
      </button>
      <v-textarea v-if="generated" v-model="text" rows="1" max-rows="6" auto-grow variant="outlined"
        density="comfortable" hide-details maxlength="2000" :disabled="loading || files.loading.value || active || !ready"
        placeholder="例：一覧に日付の絞り込みを足して、金額を右寄せにして"
        @keydown.enter.exact="submitKey" @keydown.enter.shift.exact.stop />
      <p v-if="generated" class="meta input-help">Enter で送信 · Shift＋Enter で改行
        <template v-if="!assignment"> · 画像や長文は貼り付けで添付</template>
        <template v-else> · 担当AIに仕様・依頼・コード抜粋を送信（追加料金の可能性あり）</template>
      </p>
      <p v-else class="meta input-help">PNG・JPEG・GIF・WebP、1件4MBまで。添付画像は初回生成の参考資料になります。</p>
      <v-alert v-if="pasteNotice" type="success" density="compact" closable class="my-2"
        @click:close="pasteNotice = ''">{{ pasteNotice }}</v-alert>
      <v-alert v-if="files.error.value || voice.error.value" type="warning" density="compact"
        class="my-2">{{ files.error.value || voice.error.value }}</v-alert>
      <div v-if="!active && Object.keys(imagePreviews).length" class="image-previews" aria-label="添付した画像">
        <figure v-for="(url, name) in imagePreviews" :key="name" class="image-preview">
          <img :src="url" :alt="`${name} のプレビュー`" />
          <figcaption>{{ name }}</figcaption>
        </figure>
      </div>
      <div v-if="!active && files.items.value.length" class="attached">
        <span v-for="file in files.items.value" :key="file.name" class="chip chip--sm">
          <v-icon v-if="/\.(png|jpe?g|gif|webp)$/i.test(file.name)" size="12" icon="mdi-image-outline" />
          {{ file.name }}（{{ size(file.size) }}）
          <v-btn variant="text" size="x-small" icon="mdi-close" :disabled="files.loading.value || active || loading"
            :aria-label="`${file.name} を外す`" @click="removeAttachment(file.name)" />
        </span>
      </div>
      <p v-if="automatic && !assignment" class="tip tip--warn">AIおまかせで使えるモデルが不足しています。接続と管理者の設定を確認してください。</p>
      <p v-else-if="assignment && (!generated || assignment.approve_plan)" class="meta input-help">
        <template v-if="!generated">担当AIに仕様・依頼・コード抜粋を送信します。追加料金がかかる場合があります。</template>
        <template v-if="assignment.approve_plan">計画の承認が必要です。</template>
      </p>
      <p v-if="codexStatus === 'preparing'" class="meta" role="status">Codexを準備しています…</p>
      <p v-else-if="project.default_provider && modelsLoaded && !choices.length" class="meta" role="status">
        テナントの既定AIを利用できません。接続と利用権限を確認してください。
      </p>
      <div class="input-row">
        <div class="tools">
          <input ref="picker" type="file" class="hidden-input" multiple :disabled="active || loading || files.loading.value"
            accept="image/png,image/jpeg,image/gif,image/webp,.pdf,.xlsx,.docx,.pptx,.txt,.md,.csv,.tsv,.json"
            @change="attach" />
          <v-btn variant="text" size="small" icon="mdi-paperclip" title="資料を添える"
            aria-label="資料を添える" :loading="files.loading.value" :disabled="active || loading || files.loading.value"
            @click="picker?.click()" />
          <v-btn variant="text" size="small" :color="voice.recording.value ? 'error' : undefined"
            :icon="voice.recording.value ? 'mdi-stop-circle-outline' : 'mdi-microphone-outline'"
            :title="voice.recording.value ? '録音を終えて文字にする' : '話して入力'"
            :aria-label="voice.recording.value ? '録音を終えて文字にする' : '話して入力'"
            :loading="voice.busy.value" :disabled="active" @click="dictate" />
          <v-btn variant="text" size="small" icon="mdi-cog-outline" title="生成設定"
            aria-label="生成設定" aria-haspopup="dialog" :aria-expanded="settingsOpen"
            :disabled="!modelsLoaded || (automatic && !assignment)" @click="settingsOpen = true" />
          <span v-if="voice.recording.value" class="meta">{{ voice.seconds.value }}秒</span>
        </div>
        <span class="meta settings-summary" :title="settingsSummary">{{ settingsSummary }}</span>
        <div class="send">
          <v-btn v-if="running" color="error" variant="outlined" :loading="loading"
            prepend-icon="mdi-stop-circle-outline" @click="emit('cancel', running.id)">生成を止める</v-btn>
          <v-btn v-else color="primary" :loading="loading || files.loading.value"
            :disabled="!ready || files.loading.value || (generated && !text.trim())"
            :prepend-icon="generated ? 'mdi-send-outline' : 'mdi-play-outline'" @click="send">
            {{ generated ? '変更を依頼' : '作成を依頼' }}
          </v-btn>
        </div>
      </div>
    </div>
    <v-dialog v-model="settingsOpen" max-width="500" scrollable aria-label="生成設定">
      <v-card>
        <v-card-title class="d-flex align-center justify-space-between">
          生成設定
          <v-btn variant="text" size="small" icon="mdi-close" aria-label="生成設定を閉じる" @click="settingsOpen = false" />
        </v-card-title>
        <v-card-text>
          <div v-if="automatic && assignment?.automatic" class="my-2">
            <v-switch v-model="useAuto" color="primary" label="AIおまかせ" hide-details
              :disabled="active || loading" />
            <p v-if="useAuto" class="meta">依頼に合わせて {{ allowedNames }} から担当モデルを選びます。</p>
            <p v-else class="meta">実装と自動修復に使うモデルを選んでください。他の工程は管理者の設定に従います。</p>
            <p v-if="assignment.approve_plan" class="meta">計画を承認するまで実装を開始しません。</p>
            <p v-if="assignment.pricing?.budget" class="meta">概算予算 {{ assignment.pricing.budget }} 円（工程単位で判定）</p>
            <v-select v-if="!useAuto" v-model="manualModel" :items="manualChoices" label="実装モデル"
              class="mt-4" :disabled="active || loading" hide-details="auto"
              :error-messages="manualModel ? [] : ['利用可能な実装モデルを選び直してください。']" />
            <v-select v-if="effortChoices.length" v-model="requestedEffort" label="実装の思考レベル"
              :items="[{ title: useAuto ? 'AIおまかせ' : 'モデル既定', value: '' },
                ...effortChoices.map(e => ({ title: e.toUpperCase(), value: e }))]"
              class="mt-4" :disabled="active || loading" persistent-hint
              :hint="useAuto ? '思考レベルだけを指定することもできます。' : '実装と自動修復に適用します。'" />
            <p v-else-if="useAuto || manualModel" class="meta mt-2">実装の思考レベルはモデル既定です。現在の候補では変更できません。</p>
          </div>
          <v-checkbox v-if="!automatic && (roles || multi)" v-model="multi" density="compact" hide-details
            label="マルチモデルで生成" :disabled="loading || active" />
          <div v-if="!automatic && assignment" class="meta">
            <v-select v-model="mode" label="生成モード" class="my-3" density="compact" :disabled="loading || active"
              :items="Object.entries(modes).map(([value, title]) => ({ value, title }))" hide-details />
            <p v-if="mode === 'auto'">今回の選択　{{ modes[resolvedMode] }}</p>
            <p v-if="resolvedMode === 'fast'">独立テストとレビュー後の自動修復を省略します。承認不要なら計画も省略します。</p>
            <p v-if="assignment.approve_plan">計画を承認するまで実装を開始しません。</p>
            <p v-else-if="assignment.planner && resolvedMode !== 'fast'">計画担当に仕様と変更依頼を送信します。計画を作成できない場合も実装を続けます。</p>
            <p v-if="assignment.tester && resolvedMode !== 'fast'">テスト担当に仕様・変更依頼と作成済みの計画を渡し、実装と並行してテストを作成します。</p>
            <p v-if="assignment.security">セキュリティ審査担当（{{ assignment.security.model }}）にも仕様とコードを送信します。</p>
            <p v-if="assignment.pricing?.budget">概算予算 {{ assignment.pricing.budget }} 円（工程単位で判定）</p>
            <p>レビュー担当にも仕様・変更依頼とコードの抜粋を送信します。追加料金がかかる場合があります。</p>
          </div>
          <p v-else-if="!automatic && multi" class="meta">マルチモデルを利用できません。設定を確認してください。</p>
          <span v-if="!automatic && assignment" class="meta">
            <template v-if="assignment.planner && (assignment.approve_plan || resolvedMode !== 'fast')">計画　{{ assignment.planner.model }}{{ depth('planner') }} ／ </template>
            実装　{{ coder?.model }}{{ depth(coderKey) }} ／
            <template v-if="assignment.tester && resolvedMode !== 'fast'">テスト　{{ assignment.tester.model }}{{ depth('tester') }} ／ </template>
            レビュー　{{ assignment.reviewer.model }}{{ depth('reviewer') }}
            <template v-if="assignment.security"> ／ セキュリティ審査　{{ assignment.security.model }}{{ depth('security') }}</template>
          </span>
          <v-select v-else-if="!automatic" v-model="model" :items="choices" density="compact" hide-details
            class="mt-3" label="実装モデル" :disabled="loading || active" />
          <v-select v-if="!automatic && !assignment && efforts.length" v-model="effort"
            :items="efforts.map(e => ({ title: e, value: e }))" density="compact" hide-details
            class="mt-4" label="思考レベル" :disabled="loading || active" />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="tonal" color="primary" @click="settingsOpen = false">完了</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.chat { container: chat / inline-size; display: flex; flex-direction: column; height: 100%; min-height: 0; }
.chat-toolbar { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3);
  padding-bottom: var(--sp-3); }
.chat-picker { min-width: 0; max-width: 20rem; }
.thread { flex: 1; overflow-y: auto; min-height: 0; padding-right: var(--sp-2); }
.exchange { margin-bottom: var(--sp-6); }
.who { display: flex; gap: var(--sp-1); align-items: center; margin-bottom: var(--sp-1);
  color: var(--text-brand); font-size: var(--fs-xs); font-weight: var(--fw-bold); }
.bubble { overflow-wrap: anywhere; border-radius: var(--radius-md); padding: var(--sp-3) var(--sp-4); white-space: pre-wrap;
  font-size: var(--fs-sm); }
/* 依頼は、色の濃さだけでなく枠と左の帯でも示す。淡い面だけだと地に沈んで、
   どこからどこまでが自分の依頼か読み取れない。 */
.bubble--mine { background: var(--surface-accent); color: var(--ink-1);
  border: 1px solid var(--border-brand);
  box-shadow: inset 3px 0 var(--surface-accent-solid); padding-left: var(--sp-5); }
/* 報告は依頼と色を分ける。依頼＝ブランドの帯、報告＝落ち着いた面。 */
.who--ai { color: var(--ink-3); margin-top: var(--sp-3); }
.bubble--ai { background: var(--surface-subtle); color: var(--ink-2); border: 1px solid var(--border-default);
  white-space: normal; line-height: 1.8; overflow-wrap: anywhere; }
.report :deep(p), .report :deep(ul), .report :deep(ol) { margin: 0 0 var(--sp-2); }
.report :deep(ul), .report :deep(ol), .next { padding-left: var(--sp-5); }
.report :deep(h1), .report :deep(h2), .report :deep(h3), .report :deep(h4) { font-size: var(--fs-sm);
  color: var(--ink-1); margin: var(--sp-3) 0 var(--sp-1); }
.report :deep(code) { font-family: var(--font-mono); font-size: var(--fs-xs); background: var(--surface-muted);
  border-radius: var(--radius-sm); padding: 0 var(--sp-1); }
.report :deep(> :last-child) { margin-bottom: 0; }
.next-title { margin: var(--sp-3) 0 var(--sp-1); color: var(--ink-1); font-weight: var(--fw-medium); }
.next { margin: 0; }
.reply { display: flex; gap: var(--sp-3); align-items: center; flex-wrap: wrap; margin: var(--sp-3) 0; }
.composer { border-top: 1px solid var(--border-default); padding-top: var(--sp-3); margin-top: var(--sp-2); }
.paste-target { display: flex; width: 100%; text-align: left; gap: var(--sp-2); align-items: center; min-height: var(--control-lg);
  padding: var(--sp-3); border: 1px dashed var(--border-brand); border-radius: var(--radius-md);
  background: var(--surface-subtle); color: var(--ink-2); font-size: var(--fs-sm); cursor: pointer; }
.paste-target:hover:enabled { border-style: solid; }
.paste-target:focus-visible { outline: 2px solid var(--border-brand); outline-offset: 2px; }
.paste-target:disabled { opacity: .6; cursor: default; }
.image-previews { display: flex; gap: var(--sp-3); overflow-x: auto; margin-top: var(--sp-3); }
.image-preview { flex: 0 0 132px; margin: 0; }
.image-preview img { display: block; width: 132px; height: 88px; object-fit: contain;
  border: 1px solid var(--border-default); border-radius: var(--radius-sm); background: var(--surface-sunken); }
.image-preview figcaption { overflow: hidden; margin-top: var(--sp-1); color: var(--ink-4);
  font-size: var(--fs-2xs); text-overflow: ellipsis; white-space: nowrap; }
/* 依頼文は本文より一段小さく。会話の吹き出しと大きさを揃える。 */
.composer :deep(textarea) { font-size: var(--fs-sm); }
.input-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: var(--sp-2);
  align-items: center; margin-top: var(--sp-2); }
.tools, .send { display: flex; align-items: center; }
.tools { gap: var(--sp-1); }
.send { justify-content: flex-end; }
.settings-summary { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
@container chat (max-width: 26rem) {
  .input-row { grid-template-columns: auto 1fr; }
  .settings-summary { display: none; }
}
@container chat (max-width: 18rem) {
  .chat-toolbar, .input-row { display: flex; flex-wrap: wrap; justify-content: space-between; }
}
.attached { display: flex; gap: var(--sp-2); flex-wrap: wrap; margin-top: var(--sp-2); }
.hidden-input { display: none; }
.meta { color: var(--ink-4); font-size: var(--fs-xs); }
.input-help { margin-top: var(--sp-1); }
.revalidate { display: flex; align-items: center; gap: var(--sp-3); flex-wrap: wrap; margin-top: var(--sp-2); }
</style>
