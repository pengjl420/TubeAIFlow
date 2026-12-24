<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { AudioLines, Clapperboard, Download, FileText, ListChecks, Mic2, PanelLeftClose, PanelLeftOpen, Settings2, Tv } from 'lucide-vue-next'
import AppFeedback from './components/common/AppFeedback.vue'

const route = useRoute()
const router = useRouter()
const isSettings = computed(() => route.path.startsWith('/settings/'))
const mainContent = ref<HTMLElement>()
const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent)
const modKey = isMac ? '⌘' : 'Ctrl+'
const sidebarCollapsed = ref(typeof localStorage !== 'undefined' && localStorage.getItem('taf_sidebar_collapsed') === '1')

const navigation = [
  { label: '视频制作', items: [
    { to: '/video-productions', label: '制作管理', icon: ListChecks, shortcut: '1' },
    { to: '/voice-generation', label: '配音生成', icon: Mic2, shortcut: '2' },
    { to: '/shot-books', label: '分镜管理', icon: Clapperboard, shortcut: '3' },
  ] },
  { label: '资源与系统', items: [
    { to: '/channels', label: '频道管理', icon: Tv, shortcut: '4' },
    { to: '/standard-prompts', label: '标准提示词', icon: FileText, shortcut: '5' },
    { to: '/voices', label: '音色中心', icon: AudioLines, shortcut: '6' },
    { to: '/youtube-downloads', label: '视频下载', icon: Download, shortcut: '7' },
    { to: '/settings/general', label: '系统设置', icon: Settings2, shortcut: '8' },
  ] },
]
const flatNav = navigation.flatMap(group => group.items)

function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
  try {
    localStorage.setItem('taf_sidebar_collapsed', sidebarCollapsed.value ? '1' : '0')
  } catch { /* ignore storage errors */ }
}

function isCurrentSection(path: string) {
  if (path === '/settings/general') return isSettings.value
  return route.path === path
}

function isEditableElement(el: Element | null): boolean {
  if (!el) return false
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) return true
  return (el as HTMLElement).isContentEditable
}

function focusCurrentSearch(): boolean {
  const input = mainContent.value?.querySelector<HTMLInputElement>('.taf-search input[type="search"]:not(:disabled)')
  if (!input) return false
  input.focus()
  input.select()
  return true
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.altKey) return
  const primaryMod = isMac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey
  const hasModal = Boolean(document.querySelector('dialog[open], .voice-overlay'))

  // Cmd/Ctrl + B toggles desktop sidebar collapse
  if (primaryMod && !event.shiftKey && event.key.toLowerCase() === 'b' && !hasModal) {
    event.preventDefault()
    toggleSidebar()
    return
  }

  // Cmd/Ctrl + K focuses the active page's search input
  if (primaryMod && !event.shiftKey && event.key.toLowerCase() === 'k' && !hasModal) {
    if (focusCurrentSearch()) {
      event.preventDefault()
    }
    return
  }

  // '/' focuses search when not typing in an input or modal
  if (!primaryMod && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.key === '/' && !hasModal && !isEditableElement(document.activeElement)) {
    if (focusCurrentSearch()) {
      event.preventDefault()
    }
    return
  }

  // Cmd/Ctrl + 1..8 switches top-level sections
  if (primaryMod && !event.shiftKey && !hasModal && /^[1-8]$/.test(event.key)) {
    const target = flatNav[Number(event.key) - 1]
    if (target) {
      event.preventDefault()
      void router.push(target.to)
    }
  }
}

onMounted(() => window.addEventListener('keydown', onGlobalKeydown))
onUnmounted(() => window.removeEventListener('keydown', onGlobalKeydown))
</script>

<template>
  <div class="app-shell taf-shell" :class="{ 'is-settings': isSettings, 'is-sidebar-collapsed': sidebarCollapsed }">
    <a class="taf-skip-link" href="#main-content" @click.prevent="mainContent?.focus()">跳到页面内容</a>
    <aside class="sidebar taf-sidebar">
      <RouterLink class="brand taf-brand" to="/video-productions" aria-label="前往制作管理">
        <img class="brand-mark taf-brand-mark" src="/brand/tubeaifolw-logo.png" alt="" width="26" height="26" />
        <strong>TubeAiFolw</strong>
      </RouterLink>
      <nav class="side-nav taf-side-nav" aria-label="主导航">
        <section v-for="group in navigation" :key="group.label" class="nav-group">
          <span class="nav-group-label">{{ group.label }}</span>
          <RouterLink v-for="item in group.items" :key="item.to" :to="item.to"
            v-slot="{ href, navigate, isExactActive }" custom>
            <a :href="href" :class="{ 'is-active': isCurrentSection(item.to) }"
              :aria-current="isExactActive ? 'page' : isCurrentSection(item.to) ? 'location' : undefined"
              :aria-label="`${item.label} (${modKey}${item.shortcut})`"
              :title="`${item.label} (${modKey}${item.shortcut})`"
              @click="navigate">
              <component :is="item.icon" :size="17" :stroke-width="1.9" aria-hidden="true" />
              <span class="nav-label">{{ item.label }}</span>
              <span class="nav-shortcut" aria-hidden="true">{{ modKey }}{{ item.shortcut }}</span>
            </a>
          </RouterLink>
        </section>
      </nav>
      <div class="taf-sidebar-footer">
        <span class="taf-shortcut-hint" :title="`按 ${modKey}K 快速搜索，${modKey}1–8 切换页面`">
          <kbd>{{ modKey }}K</kbd> 搜索
        </span>
        <button
          type="button"
          class="taf-sidebar-toggle"
          :aria-label="sidebarCollapsed ? `展开侧边栏 (${modKey}B)` : `收起侧边栏 (${modKey}B)`"
          :title="sidebarCollapsed ? `展开侧边栏 (${modKey}B)` : `收起侧边栏 (${modKey}B)`"
          @click="toggleSidebar"
        >
          <PanelLeftOpen v-if="sidebarCollapsed" :size="16" aria-hidden="true" />
          <PanelLeftClose v-else :size="16" aria-hidden="true" />
        </button>
      </div>
    </aside>
    <div class="app-content taf-content">
      <main id="main-content" ref="mainContent" class="taf-main" tabindex="-1"><RouterView /></main>
    </div>
    <AppFeedback />
  </div>
</template>
