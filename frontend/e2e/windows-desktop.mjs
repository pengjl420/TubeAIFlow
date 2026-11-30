import assert from 'node:assert/strict'
import { access, copyFile, mkdir, mkdtemp, writeFile } from 'node:fs/promises'
import { resolve, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { _electron as electron } from 'playwright'

const repo = fileURLToPath(new URL('../../', import.meta.url))
const executable = resolve(repo, process.argv[2] || 'desktop/dist/win-unpacked/TubeAiFolw.exe')
await access(executable)
const workspaces = join(repo, 'backend', '.test-tmp')
await mkdir(workspaces, { recursive: true })
const data = await mkdtemp(join(workspaces, 'windows-desktop-'))
const env = { ...process.env, TUBE_DESKTOP_DATA_DIR: data }
const sample = 'Windows 桌面端持久化验证'

async function verify(run) {
  const desktop = await electron.launch({ executablePath: executable, args: process.argv.slice(3), env })
  let origin
  try {
    const page = await desktop.firstWindow({ timeout: 90_000 })
    const nav = page.getByRole('navigation', { name: '主导航' })
    await nav.waitFor()
    origin = new URL(page.url()).origin
    assert.equal((await fetch(`${origin}/api/settings`)).status, 403)
    assert.deepEqual(
      await page.evaluate(() => [typeof window.require, typeof window.tubeDesktop.selectDirectory]),
      ['undefined', 'function'],
    )
    await nav.getByRole('link', { name: '标准提示词' }).click()
    const prompt = page.getByRole('textbox', { name: '逐字稿分段' })
    await prompt.waitFor()
    await run(page, prompt)
  } finally {
    await desktop.close()
  }
  await assert.rejects(fetch(`${origin}/api/health`, { signal: AbortSignal.timeout(2000) }))
}

await verify(async (page, prompt) => {
  await prompt.fill(sample)
  await page.getByRole('button', { name: '保存提示词' }).click()
  await page.getByText('标准提示词已保存', { exact: true }).waitFor()
  await page.reload()
  await prompt.waitFor()
  assert.equal(await prompt.inputValue(), sample)
})
await verify(async (_page, prompt) => assert.equal(await prompt.inputValue(), sample))
await access(join(data, 'workspace', 'app.db'))

if (process.argv.length <= 3) {
  const projectRoot = join(data, 'legacy-project')
  const legacyWorkspace = join(projectRoot, 'backend', 'workspace')
  await mkdir(legacyWorkspace, { recursive: true })
  await copyFile(join(data, 'workspace', 'app.db'), join(legacyWorkspace, 'app.db'))
  await writeFile(join(data, 'desktop.json'), JSON.stringify({ projectRoot }))
  await verify(async (_page, prompt) => assert.equal(await prompt.inputValue(), sample))
  await access(join(legacyWorkspace, 'logs', 'engine.log'))
}
console.log('Windows desktop startup, API protection, persistence and engine shutdown verified.')
