import { createSSRApp, defineComponent, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { expect, it } from 'vitest'
import type { ShotBook } from '../../api/shotBooks'
import ShotBookLibrary from './ShotBookLibrary.vue'

const RouterLinkStub = defineComponent({
  props: { to: { type: [String, Object], required: true } },
  setup(_, { slots }) {
    return () => h('a', slots.default?.())
  },
})

function makeBook(overrides: Partial<ShotBook> = {}): ShotBook {
  return {
    id: 'book-1',
    workbook_name: '心理-EP4-0108_TubeAiFolw.xlsx',
    project_title: '心理-EP4-0108',
    release_date: '20270108',
    voice_duration: 1766,
    source_name: 'subtitle.srt',
    aspect_ratio: '16:9',
    style_prompt: '',
    style_negative_prompt: '',
    batch_status: null,
    queued_batches: [],
    ...overrides,
  }
}

function renderLibrary(books: ShotBook[], quickBatchLoadingId = '') {
  const app = createSSRApp(ShotBookLibrary, {
    books,
    hasBooks: books.length > 0,
    loading: false,
    hasError: false,
    refreshFailed: false,
    releaseCalendar: new Date('2026-12-24T00:00:00Z'),
    saveReleaseDate: async () => {},
    selectedIds: new Set<string>(),
    allPageSelected: false,
    somePageSelected: false,
    quickBatchLoadingId,
  })
  app.component('RouterLink', RouterLinkStub)
  return renderToString(app)
}

it('renders a quick-create button for books with no batch', async () => {
  const html = await renderLibrary([makeBook()])
  expect(html).toContain('class="status-badge status-create"')
  expect(html).toContain('aria-label="为 心理-EP4-0108 快速创建批次"')
  expect(html).toContain('aria-haspopup="dialog"')
  expect(html).toContain('暂无批次')
})

it('shows loading label and disables button while loading book details', async () => {
  const html = await renderLibrary([makeBook({ id: 'book-loading' })], 'book-loading')
  expect(html).toContain('加载中…')
  expect(html).toMatch(/<button[^>]*status-create[^>]*disabled/)
})

it('does not render quick-create button when a book already has batch status or queued batches', async () => {
  const html = await renderLibrary([
    makeBook({ id: 'book-done', project_title: '已完成项目', batch_status: { status: 'succeeded', paused: false } }),
    makeBook({
      id: 'book-queued',
      project_title: '排队项目',
      batch_status: null,
      queued_batches: [{ id: 'batch-1', paused: false, queue_position: 2 }],
    }),
  ])
  expect(html).not.toContain('status-create')
  expect(html).toContain('已完成')
  expect(html).toContain('排队第 2 位')
})
