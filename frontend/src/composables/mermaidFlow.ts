// 構文エラー時だけ、通常の矩形・分岐・矢印ラベル内の丸括弧を文字として扱う。
// 既に引用された文字列、円形・円筒形などのノード構文、保存する原文には触れない。
export function quoteFlowLabels(code: string): string {
  if (!/^(flowchart|graph)\b/.test(code)) return code
  return code.replace(
    /"[^"\n]*"|\[([^"\[\]\n]+)\]|\{([^"{}\n]+)\}|\|([^"|\n]+)\|/g,
    (token, box, decision, edge) => {
      const label = box ?? decision ?? edge
      if (!label || !/[()]/.test(label) || (box && /^\(.*\)$/.test(box))) return token
      return token[0] + '"' + label + '"' + token[token.length - 1]
    },
  )
}
