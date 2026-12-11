<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ListTree } from 'lucide-vue-next'
import { showToast } from '../../services/feedback'
import { renderMarkdownDocument } from '../../utils/markdown'

const props = withDefaults(defineProps<{
  content: string
  emptyText?: string
}>(), {
  emptyText: '暂无内容。',
})

const scrollContainer = ref<HTMLElement>()
const activeHeadingId = ref('')
const tocOpen = ref(false)
const rendered = computed(() => renderMarkdownDocument(props.content))
const headings = computed(() => rendered.value.headings)
const minHeadingLevel = computed(() => headings.value.reduce((min, item) => Math.min(min, item.level), 6))
const resetTimers = new Map<HTMLButtonElement, number>()

watch(headings, async (items) => {
  activeHeadingId.value = items[0]?.id ?? ''
  await nextTick()
  syncActiveHeading()
}, { immediate: true })

onBeforeUnmount(() => {
  for (const timer of resetTimers.values()) window.clearTimeout(timer)
  resetTimers.clear()
})

function syncActiveHeading() {
  const container = scrollContainer.value
  if (!container || !headings.value.length) return
  const containerTop = container.getBoundingClientRect().top
  let current = headings.value[0].id
  for (const heading of headings.value) {
    const el = container.querySelector<HTMLElement>(`#${CSS.escape(heading.id)}`)
    if (!el) continue
    if (el.getBoundingClientRect().top - containerTop <= 32) {
      current = heading.id
    } else {
      break
    }
  }
  activeHeadingId.value = current
}

function jumpToHeading(id: string, event?: MouseEvent) {
  const container = scrollContainer.value
  if (!container) return
  const target = container.querySelector<HTMLElement>(`#${CSS.escape(id)}`)
  if (!target) return
  const top = target.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop - 12
  activeHeadingId.value = id
  container.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
  if (event?.detail) (event.currentTarget as HTMLButtonElement | null)?.blur()
}

async function onPreviewClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const button = target?.closest<HTMLButtonElement>('[data-copy-code]')
  if (!button) return
  const codeText = button.closest('.md-code-block')?.querySelector('pre code')?.textContent ?? ''
  if (!codeText) return
  try {
    await navigator.clipboard.writeText(codeText)
  } catch {
    const helper = document.createElement('textarea')
    helper.value = codeText
    helper.style.position = 'fixed'
    helper.style.opacity = '0'
    document.body.appendChild(helper)
    helper.select()
    const copied = document.execCommand('copy')
    document.body.removeChild(helper)
    if (!copied) {
      showToast({ title: '复制失败，请手动选中复制', tone: 'danger' })
      return
    }
  }
  const previousTimer = resetTimers.get(button)
  if (previousTimer !== undefined) window.clearTimeout(previousTimer)
  button.textContent = '已复制'
  button.classList.add('is-copied')
  resetTimers.set(button, window.setTimeout(() => {
    button.textContent = '复制'
    button.classList.remove('is-copied')
    resetTimers.delete(button)
  }, 1800))
  showToast({ title: '已复制代码块内容', tone: 'success' })
}
</script>

<template>
  <div class="markdown-preview">
    <div ref="scrollContainer" class="markdown-preview-scroll" @click="onPreviewClick" @scroll.passive="syncActiveHeading">
      <!-- eslint-disable-next-line vue/no-v-html -->
      <div v-if="rendered.html" class="markdown-body" v-html="rendered.html" />
      <p v-else class="markdown-empty">{{ emptyText }}</p>
    </div>

    <aside
      v-if="headings.length"
      class="markdown-toc-dock"
      :class="{ 'is-open': tocOpen }"
      aria-label="文档目录导航"
      @mouseenter="tocOpen = true"
      @mouseleave="tocOpen = false"
    >
      <button
        type="button"
        class="markdown-toc-handle"
        aria-label="展开目录导航"
        :aria-expanded="tocOpen"
        @focus="tocOpen = true"
      >
        <ListTree :size="14" aria-hidden="true" />
        <span>目录</span>
      </button>
      <nav class="markdown-toc-panel" :aria-hidden="!tocOpen">
        <header class="markdown-toc-header">
          <span>目录导航</span>
          <small>{{ headings.length }} 项</small>
        </header>
        <ul class="markdown-toc-list">
          <li
            v-for="heading in headings"
            :key="heading.id"
            :style="{ '--toc-depth': heading.level - minHeadingLevel }"
          >
            <button
              type="button"
              class="markdown-toc-item"
              :class="{ 'is-active': activeHeadingId === heading.id, 'is-root': heading.level === minHeadingLevel }"
              :title="heading.text"
              @click="jumpToHeading(heading.id, $event)"
            >
              {{ heading.text }}
            </button>
          </li>
        </ul>
      </nav>
    </aside>
  </div>
</template>

<style scoped>
.markdown-preview {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 272px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--ink);
  overflow: hidden;
}

.markdown-preview-scroll {
  flex: 1 1 0;
  min-height: 0;
  padding: 14px 16px 14px 36px;
  overflow: auto;
  overscroll-behavior: contain;
}

.markdown-toc-dock {
  position: absolute;
  top: 0;
  left: 0;
  bottom: 0;
  z-index: 4;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  pointer-events: none;
}

.markdown-toc-handle {
  position: relative;
  z-index: 2;
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 5px;
  width: 28px;
  min-height: 76px;
  padding: 10px 4px;
  border: 1px solid var(--line-strong);
  border-left: 0;
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
  background: color-mix(in srgb, var(--surface) 94%, var(--primary-soft) 6%);
  color: var(--ink-soft);
  font-size: 11px;
  font-weight: 650;
  line-height: 1.15;
  box-shadow: 2px 2px 10px rgba(23, 32, 51, 0.08);
  cursor: pointer;
  pointer-events: auto;
  transition: opacity 0.16s ease, color 0.16s ease, border-color 0.16s ease, background-color 0.16s ease;
}

.markdown-toc-handle:hover {
  color: var(--primary);
  border-color: var(--primary);
  background: var(--primary-soft);
}

.markdown-toc-handle span {
  writing-mode: vertical-rl;
  letter-spacing: 0.14em;
}

.markdown-toc-panel {
  position: absolute;
  top: 8px;
  left: 0;
  bottom: 8px;
  z-index: 3;
  display: flex;
  flex-direction: column;
  width: min(296px, 65vw);
  border: 1px solid var(--line-strong);
  border-left: 0;
  border-radius: 0 var(--radius-md) var(--radius-md) 0;
  background: color-mix(in srgb, var(--surface) 97%, transparent);
  backdrop-filter: blur(8px);
  box-shadow: 10px 8px 28px rgba(23, 32, 51, 0.14);
  opacity: 0;
  transform: translateX(-100%);
  pointer-events: none;
  transition: transform 0.18s ease, opacity 0.16s ease;
}

.markdown-toc-dock.is-open .markdown-toc-panel {
  opacity: 1;
  transform: translateX(0);
  pointer-events: auto;
}

.markdown-toc-dock.is-open .markdown-toc-handle {
  opacity: 0;
  pointer-events: none;
}

.markdown-toc-header {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--line);
  font-size: 13px;
  font-weight: 700;
  color: var(--ink);
}

.markdown-toc-header small {
  color: var(--ink-soft);
  font-weight: 500;
}

.markdown-toc-list {
  flex: 1 1 0;
  min-height: 0;
  margin: 0;
  padding: 6px;
  list-style: none;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.markdown-toc-list li {
  padding-left: calc(var(--toc-depth, 0) * 12px);
}

.markdown-toc-item {
  display: block;
  width: 100%;
  min-height: 28px;
  padding: 5px 8px;
  border: 0;
  border-left: 2px solid transparent;
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
  background: transparent;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.4;
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}

.markdown-toc-item.is-root {
  color: var(--ink);
  font-weight: 600;
}

.markdown-toc-item:hover {
  background: var(--surface-soft);
  color: var(--primary);
}

.markdown-toc-item.is-active {
  border-left-color: var(--primary);
  background: var(--primary-soft);
  color: var(--primary);
  font-weight: 650;
}

.markdown-empty {
  margin: 0;
  color: var(--ink-soft);
}

.markdown-body {
  font-size: 14px;
  line-height: 1.75;
  word-break: break-word;
}

.markdown-body :deep(> :first-child) {
  margin-top: 0;
}

.markdown-body :deep(> :last-child) {
  margin-bottom: 0;
}

.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4),
.markdown-body :deep(h5),
.markdown-body :deep(h6) {
  margin: 1.25em 0 0.55em;
  color: var(--ink);
  font-weight: 700;
  line-height: 1.35;
}

.markdown-body :deep(h1) {
  font-size: 1.45em;
  padding-bottom: 0.3em;
  border-bottom: 1px solid var(--line);
}

.markdown-body :deep(h2) {
  font-size: 1.25em;
  padding-bottom: 0.25em;
  border-bottom: 1px solid var(--line);
}

.markdown-body :deep(h3) {
  font-size: 1.1em;
}

.markdown-body :deep(p),
.markdown-body :deep(ul),
.markdown-body :deep(ol),
.markdown-body :deep(blockquote),
.markdown-body :deep(pre),
.markdown-body :deep(table) {
  margin: 0.75em 0;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 1.5em;
}

.markdown-body :deep(li + li) {
  margin-top: 0.25em;
}

.markdown-body :deep(blockquote) {
  padding: 6px 14px;
  border-left: 3px solid var(--primary);
  background: var(--surface-soft);
  color: var(--ink-soft);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
}

.markdown-body :deep(code) {
  padding: 0.14em 0.4em;
  border-radius: 5px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.9em;
}

.markdown-body :deep(.md-code-block) {
  margin: 0.75em 0;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface-soft);
  overflow: hidden;
}

.markdown-body :deep(.md-code-header) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px 6px 14px;
  border-bottom: 1px solid var(--line);
  background: color-mix(in srgb, var(--surface-soft) 70%, var(--line) 30%);
}

.markdown-body :deep(.md-code-lang) {
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 600;
  user-select: none;
}

.markdown-body :deep(.md-copy-btn) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 26px;
  padding: 0 10px;
  border: 1px solid var(--line-strong);
  border-radius: 5px;
  background: var(--surface);
  color: var(--ink);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.markdown-body :deep(.md-copy-btn:hover) {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-soft);
}

.markdown-body :deep(.md-copy-btn.is-copied) {
  border-color: var(--success);
  color: var(--success);
  background: var(--surface);
}

.markdown-body :deep(pre) {
  margin: 0;
  padding: 12px 14px;
  background: transparent;
  overflow-x: auto;
  line-height: 1.6;
}

.markdown-body :deep(pre code) {
  padding: 0;
  border: 0;
  background: transparent;
  font-size: 13px;
}

.markdown-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 13.5px;
}

.markdown-body :deep(th),
.markdown-body :deep(td) {
  padding: 7px 10px;
  border: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

.markdown-body :deep(th) {
  background: var(--surface-soft);
  font-weight: 650;
}

.markdown-body :deep(hr) {
  margin: 1.25em 0;
  border: 0;
  border-top: 1px solid var(--line);
}

.markdown-body :deep(a) {
  color: var(--primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.markdown-body :deep(a:hover) {
  color: var(--primary-hover);
}

.markdown-body :deep(img) {
  max-width: 100%;
  height: auto;
  border-radius: var(--radius-sm);
}

.markdown-body :deep(input[type='checkbox']) {
  width: auto;
  min-height: 0;
  margin-right: 6px;
  vertical-align: middle;
}
</style>
