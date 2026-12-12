// Run only in the offline, disposable bwrap sandbox. The DOM is not a security boundary.
import { Browser } from 'happy-dom'

const browser = new Browser({ settings: { enableJavaScriptEvaluation: true } })
try {
  const page = browser.newPage()
  await page.goto('http://127.0.0.1:18931/')
  await new Promise(resolve => setTimeout(resolve, 2000))
  const root = page.mainFrame.document.querySelector('#app')
  process.exitCode = root && (root.textContent.trim() || root.querySelector('button,input,svg,canvas,img')) ? 0 : 75
} finally {
  await browser.close()
}
