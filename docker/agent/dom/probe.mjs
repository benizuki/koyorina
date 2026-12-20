// Run only in the offline, disposable bwrap sandbox. The DOM is not a security boundary.
import { readFileSync } from 'node:fs'
import { Browser } from 'happy-dom'

const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
const scenario = process.argv[2] === 'test' ? JSON.parse(readFileSync(0, 'utf8')) : null

async function runSteps(document, steps) {
  for (const [index, step] of steps.entries()) {
    if (step.operation === 'click') {
      const button = [...document.querySelectorAll('button, a, [role="button"]')]
        .find(element => element.innerText.trim() === step.target && !element.disabled)
      if (!button) return 75
      button.click()
      await wait(750)
    } else if (step.operation !== 'text' || !document.body.innerText.includes(step.target)) {
      return 21 + index
    }
  }
  return 20
}

const browser = new Browser({ settings: { enableJavaScriptEvaluation: true } })
try {
  const page = browser.newPage()
  await page.goto('http://127.0.0.1:18931/')
  await wait(2000)
  const document = page.mainFrame.document
  const root = document.querySelector('#app')
  const rendered = root && (root.textContent.trim() || root.querySelector('button,input,svg,canvas,img'))
  process.exitCode = !rendered ? 75 : scenario ? await runSteps(document, scenario.steps) : 0
} finally {
  await browser.close()
}
