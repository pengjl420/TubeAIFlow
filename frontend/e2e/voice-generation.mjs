import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createWriteStream } from 'node:fs'
import { access, mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = fileURLToPath(new URL('../', import.meta.url))
const backend = resolve(frontend, '../backend')
const testRoot = join(backend, '.test-tmp')
const inferenceTimeout = 10 * 60_000
const frontendPort = Number(process.env.TUBEAIFOLW_E2E_PORT || 15173)
assert(Number.isInteger(frontendPort) && frontendPort > 0 && frontendPort <= 65535)
const reference = process.argv[2]
assert(reference, 'Usage: npm run test:e2e -- <reference-audio-path>')
await access(resolve(reference))

const python = process.env.TUBEAIFOLW_E2E_PYTHON || join(backend, '.venv', 'Scripts', 'python.exe')
await mkdir(testRoot, { recursive: true })
const workspace = await mkdtemp(join(testRoot, 'browser-voice-'))
const backendLog = createWriteStream(join(workspace, 'backend.log'))
const engine = spawn(python, [join(frontend, 'e2e', 'voice_generation_backend.py'), workspace, String(frontendPort)], {
  cwd: backend,
  windowsHide: true,
  stdio: ['ignore', 'pipe', 'pipe'],
})
const engineClosed = new Promise(resolve => engine.once('close', resolve))
let startupError
engine.on('error', error => { startupError = error })
engine.stdout.pipe(backendLog, { end: false })
engine.stderr.pipe(backendLog, { end: false })

async function waitForEngine() {
  const deadline = Date.now() + 30_000
  while (Date.now() < deadline) {
    if (startupError) throw startupError
    if (engine.exitCode !== null) throw new Error(`Engine exited with code ${engine.exitCode}`)
    const port = await readFile(join(workspace, 'backend-port'), 'ascii').catch(() => '')
    if (port) {
      const response = await fetch(`http://127.0.0.1:${port}/api/health`, {
        signal: AbortSignal.timeout(1000),
      }).catch(() => null)
      if (response?.ok) return port
    }
    await delay(200)
  }
  throw new Error('Engine did not become ready in 30 seconds')
}

async function download(page, control, filename) {
  const [file] = await Promise.all([
    page.waitForEvent('download', { timeout: inferenceTimeout }),
    control.click(),
  ])
  assert.equal(file.suggestedFilename(), filename)
  const destination = join(workspace, filename)
  await file.saveAs(destination)
  return readFile(destination)
}

async function run(page, url) {
  const nav = page.getByRole('navigation', { name: '主导航' })
  await page.goto(url)
  await page.getByRole('heading', { name: '配音生成', exact: true }).waitFor()

  await nav.getByRole('link', { name: '音色中心' }).click()
  await page.getByRole('button', { name: '新建音色', exact: true }).click()
  await page.getByLabel('音色名称').fill('浏览器回归音色')
  await page.locator('.voice-drawer').getByLabel('配音引擎').selectOption('qwen3_tts')
  await page.getByLabel('选择参考音频文件', { exact: true }).setInputFiles(resolve(reference))
  await page.getByRole('button', { name: '保存音色', exact: true }).click()
  await page.getByText('浏览器回归音色', { exact: true }).waitFor()
  await page.getByRole('button', { name: '关闭音色编辑' }).click()

  await nav.getByRole('link', { name: '配音生成', exact: true }).click()
  await page.getByRole('button', { name: '新建视频计划' }).click()
  const execution = page.getByLabel('TTS 执行位置')
  assert.equal(await execution.inputValue(), 'local')
  await execution.selectOption('cloud')
  await page.getByRole('button', { name: '使用已有计划' }).click()
  await page.getByRole('button', { name: '返回新建' }).click()
  assert.equal(await execution.inputValue(), 'cloud')
  await page.reload()
  await page.getByRole('button', { name: '新建视频计划' }).click()
  assert.equal(await execution.inputValue(), 'cloud')
  await execution.selectOption('local')
  await page.getByLabel('视频标题', { exact: true }).fill('浏览器配音回归')
  const voice = page.getByLabel('参考音色')
  const option = voice.getByRole('option', { name: /^浏览器回归音色/ })
  await option.waitFor({ state: 'attached' })
  await voice.selectOption(await option.getAttribute('value'))
  await page.getByLabel('输出文件名').fill('browser-voice.mp4')
  const transcript = page.getByLabel('逐字稿', { exact: true })
  await transcript.fill('这是配音测试。')
  await page.getByText(/请补充至少/).first().waitFor()
  assert(await page.getByRole('button', { name: '生成配音', exact: true }).isDisabled())
  await transcript.fill('字'.repeat(599))
  await page.getByText(/请补充至少 1 字/).first().waitFor()
  await transcript.fill('字'.repeat(600))
  await page.getByText('预览分段').click()
  await page.getByText('600 字符', { exact: true }).waitFor()
  await transcript.fill('字'.repeat(1150))
  await page.getByText(/请删减至少 50 字，或补充至少 50 字/).first().waitFor()
  assert(await page.getByRole('button', { name: '生成配音', exact: true }).isDisabled())
  const firstPassage = '这是配音测试。我们一起来听一听这段声音是否清楚自然。'
  const secondPassage = '这是第二个片段。接下来我们继续验证音频和字幕是否对应。'
  await transcript.fill([firstPassage.repeat(24), secondPassage.repeat(24)].join('\n\n'))
  await page.getByText('预览分段').click()
  await page.getByRole('listitem').filter({ hasText: '这是第二个片段。' }).waitFor()
  await page.getByRole('button', { name: '生成配音', exact: true }).click()
  console.log('Plan submitted through the browser. Waiting for local Qwen3-TTS.')

  const task = page.getByRole('article').filter({
    has: page.getByRole('heading', { name: '浏览器配音回归', exact: true }),
  })
  await Promise.race([
    task.getByRole('link', { name: '下载 WAV' }).waitFor({ timeout: inferenceTimeout }),
    task.getByText('查看失败原因', { exact: true }).waitFor({ timeout: inferenceTimeout }).then(async () => {
      await task.getByText('查看失败原因', { exact: true }).click()
      throw new Error(await task.innerText())
    }),
  ])
  const wav = await download(page, task.getByRole('link', { name: '下载 WAV' }), 'browser-voice.wav')
  assert.equal(wav.toString('ascii', 0, 4), 'RIFF')
  assert.equal(wav.toString('ascii', 8, 12), 'WAVE')
  assert(wav.length > 44)

  await task.getByRole('button', { name: '分段进度', exact: true }).click()
  const taskDrawer = page.getByRole('dialog', { name: '浏览器配音回归' })
  const segments = taskDrawer.getByRole('link', { name: '下载本段' })
  await segments.nth(1).waitFor()
  assert.equal(await segments.count(), 2)
  for (const [index, filename] of ['browser-voice_0001.wav', 'browser-voice_0002.wav'].entries()) {
    const segment = await download(page, segments.nth(index), filename)
    assert.equal(segment.toString('ascii', 8, 12), 'WAVE')
    assert(segment.length > 44)
  }
  await taskDrawer.getByRole('button', { name: '任务详情与逐字稿' }).click()
  await taskDrawer.getByText('这是配音测试。', { exact: false }).waitFor()
  await taskDrawer.getByRole('button', { name: '关闭任务详情' }).click()

  console.log('Merged and segmented WAV downloads checked. Waiting for subtitle alignment.')
  const subtitle = task.getByRole('link', { name: '下载 SRT', exact: true })
  await Promise.race([
    subtitle.waitFor({ timeout: inferenceTimeout }),
    task.getByText('口播字幕生成失败', { exact: true }).waitFor({ timeout: inferenceTimeout }).then(async () => {
      await task.getByText('口播字幕生成失败', { exact: true }).click()
      throw new Error(await task.innerText())
    }),
  ])
  const srt = (await download(page, subtitle, 'browser-voice.spoken.srt')).toString('utf8')
  assert(srt.includes('这是配音测试'))
  assert(srt.includes('这是第二个片段'))

  await page.reload()
  await subtitle.waitFor()
  await task.getByRole('link', { name: '下载 WAV' }).waitFor()
  await page.getByRole('button', { name: '新建视频计划' }).click()
  await page.getByRole('button', { name: '使用已有计划' }).click()
  await page.getByRole('button', { name: '查看配音任务' }).waitFor()
}

let browser
let server
try {
  console.log(`Browser regression workspace: ${workspace}`)
  process.env.VITE_API_PORT = await waitForEngine()
  server = await createServer({
    root: frontend,
    cacheDir: join(workspace, 'vite-cache'),
    server: { port: frontendPort, strictPort: true },
  })
  await server.listen()
  const { port } = server.httpServer.address()
  const executablePath = process.env.TUBEAIFOLW_E2E_BROWSER
  browser = await chromium.launch({ executablePath })
  const page = await browser.newPage({ acceptDownloads: true })
  page.setDefaultTimeout(15_000)
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await run(page, `http://127.0.0.1:${port}/`)
  assert.deepEqual(errors, [])
  console.log('PASS: voice profile, saved plan, real TTS, WAV downloads, automatic spoken SRT download, and reload')
} finally {
  try {
    await browser?.close()
  } finally {
    try {
      await server?.close()
    } finally {
      await writeFile(join(workspace, 'stop-engine'), '')
      await engineClosed
      backendLog.end()
    }
  }
}
