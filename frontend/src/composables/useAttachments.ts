import { inject, ref, shallowRef, type InjectionKey, type ShallowRef } from 'vue'

// HomeView の存続中だけ、アプリごとに未送信の File を保持する。
export const attachmentDrafts: InjectionKey<Map<string, ShallowRef<File[]>>> = Symbol('attachmentDrafts')

function encode(file: File) {
  return new Promise<{ name: string; content: string }>((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = reader.onabort = () => reject(new Error(`${file.name} を読み取れませんでした。`))
    reader.onload = () => resolve({ name: file.name, content: String(reader.result).split(',', 2)[1] ?? '' })
    reader.readAsDataURL(file)
  })
}

export function useAttachments(projectId: string) {
  const drafts = inject(attachmentDrafts)!
  const items = drafts.get(projectId) ?? shallowRef<File[]>([])
  drafts.set(projectId, items)
  const loading = ref(false), error = ref('')

  function add(file: File) {
    error.value = ''
    if (!file.size) error.value = '中身が空のファイルは添付できません。'
    else if (file.size > 4 * 1024 * 1024) error.value = '1ファイルは4MiBまでです。'
    else if (items.value.length >= 10) error.value = '添付は10件までです。'
    else if (items.value.some(item => item.name === file.name)) error.value = '同名の添付を先に外してください。'
    else if (items.value.reduce((sum, item) => sum + item.size, file.size) > 16 * 1024 * 1024)
      error.value = '添付の合計は16MiBまでです。'
    if (error.value) return false
    items.value = [...items.value, file]
    return true
  }

  function remove(name: string) {
    items.value = items.value.filter(file => file.name !== name)
    error.value = ''
  }

  async function submit(send: (files: { name: string; content: string }[]) => Promise<boolean>) {
    if (loading.value) return false
    loading.value = true
    error.value = ''
    const pending = items.value
    try {
      if (!await send(await Promise.all(pending.map(encode)))) return false
      items.value = items.value.filter(file => !pending.includes(file))
      return true
    } catch (e) {
      error.value = e instanceof Error ? e.message : '添付を送信できませんでした。'
      return false
    } finally { loading.value = false }
  }

  return { items, loading, error, add, remove, submit }
}
