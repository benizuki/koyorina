import type { ProjectInput, TableSpec } from '@/types'

const kinds = { text: '文字列', longtext: '長文', number: '数値', date: '日付', bool: '真偽値' }
const plain = (s: string) => s.replace(/[\r\n]+/g, ' ').replace(/([\\|*_~<>\[\]#`])/g, '\\$1')
const identifier = (s: string) => s.replace(/[^\p{L}\p{N}_]/gu, '_')

export function tableSummary(table: TableSpec) {
  return [table.kind === 'master' ? 'マスター' : 'データ', ...table.fields.map(f =>
    f.name + ' ・ ' + kinds[f.kind] + (f.required ? '（必須）' : '（任意）'))].join('\n')
}

export function documentText(spec: ProjectInput, body = spec.spec_markdown ?? '') {
  const tables = spec.tables?.length ? spec.tables :
    spec.fields?.length ? [{ name: spec.name, kind: 'record', fields: spec.fields }] : []
  const parts = ['# ' + plain(spec.name), '## 目的', plain(spec.purpose), body]
  if (spec.requirements?.length) {
    parts.push('## 確認した要件', spec.requirements.map(r => '- ' + plain(r)).join('\n'))
  }
  if (tables.length) {
    parts.push('## データとマスター')
    const er = ['~~~mermaid', 'erDiagram']
    tables.forEach((table, i) => {
      parts.push('### ' + plain(table.name) + (table.kind === 'master' ? '（マスター）' : '（データ）'),
        ['| 項目 | 型 | 必須 |', '| --- | --- | --- |', ...table.fields.map(f =>
          '| ' + plain(f.name) + ' | ' + kinds[f.kind] + ' | ' + (f.required ? 'はい' : 'いいえ') + ' |')].join('\n'))
      er.push('  T' + i + '["' + identifier(table.name) + '"] {')
      table.fields.forEach((f, j) => er.push('    ' + f.kind + ' f' + j + ' "' + identifier(f.name) + '"'))
      er.push('  }')
    })
    parts.push('## テーブル構成図', er.concat('~~~').join('\n'))
  }
  return parts.filter(Boolean).join('\n\n') + '\n'
}
