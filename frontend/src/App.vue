<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { AudioLines, Clapperboard, Cloud, FileText, Image, Mic2, Settings2 } from 'lucide-vue-next'
import AppFeedback from './components/common/AppFeedback.vue'
import { getEngineHealth } from './api/client'

const route = useRoute()
const mainContent = ref<HTMLElement>()
const navigation = [
  { label: '独立工具', items: [
    { to: '/voice-generation', label: '配音生成', icon: Mic2 },
    { to: '/subtitle-test', label: '字幕对齐测试', icon: FileText },
    { to: '/shot-books', label: '分镜管理', icon: Clapperboard },
  ] },
  { label: '资源与系统', items: [
    { to: '/cloud-gpu', label: '云 GPU 平台', icon: Cloud },
    { to: '/styles', label: '风格中心', icon: Image },
    { to: '/voices', label: '音色中心', icon: AudioLines },
    { to: '/standard-prompts', label: '标准提示词', icon: FileText },
    { to: '/settings/general', label: '系统设置', icon: Settings2 },
  ] },
]
const engineState = ref<'checking' | 'online' | 'offline'>('checking')
let checkingEngine = false
let healthTimer: number | undefined

async function checkEngine() {
  if (checkingEngine) return
  checkingEngine = true
  try {
    const health = await getEngineHealth()
    engineState.value = health.status === 'ok' && health.product === 'TubeAiFolw' ? 'online' : 'offline'
  } catch {
    engineState.value = 'offline'
  } finally {
    checkingEngine = false
  }
}

onMounted(() => {
  void checkEngine()
  healthTimer = window.setInterval(() => void checkEngine(), 10000)
})
onBeforeUnmount(() => {
  if (healthTimer !== undefined) window.clearInterval(healthTimer)
})
</script>

<template>
  <div class="app-shell taf-shell">
    <a class="taf-skip-link" href="#main-content" @click.prevent="mainContent?.focus()">跳到页面内容</a>
    <aside class="sidebar taf-sidebar">
      <RouterLink class="brand taf-brand" to="/voice-generation" aria-label="前往配音生成">
        <img class="brand-mark taf-brand-mark" src="/brand/tubeaifolw-logo.png" alt="" width="32" height="32" />
        <strong>TubeAiFolw</strong>
      </RouterLink>
      <nav class="side-nav taf-side-nav" aria-label="主导航">
        <section v-for="group in navigation" :key="group.label" class="nav-group">
          <span class="nav-group-label">{{ group.label }}</span>
          <RouterLink v-for="item in group.items" :key="item.to" :to="item.to" active-class="is-active" :class="{ 'is-active': (item.to === '/settings/general' && route.path.startsWith('/settings/')) || (item.to === '/shot-books' && route.path.startsWith('/shot-books/')) }" :title="item.label" :aria-label="item.label">
            <component :is="item.icon" :size="20" :stroke-width="1.9" />
            <span class="nav-label">{{ item.label }}</span>
          </RouterLink>
        </section>
      </nav>
      <div class="sidebar-spacer" />
      <div class="taf-system-state">
        <div><span>控制端</span><strong>本地</strong></div>
        <div :class="engineState" role="status"><i /><span>{{ engineState === 'online' ? '本地引擎运行中' : engineState === 'checking' ? '正在检查本地引擎' : '本地引擎未连接' }}</span></div>
      </div>
    </aside>
    <div class="app-content taf-content">
      <main id="main-content" ref="mainContent" class="taf-main" tabindex="-1"><RouterView /></main>
    </div>
    <AppFeedback />
  </div>
</template>

<style scoped>
.taf-system-state .checking i{background:var(--line-strong)}
.taf-system-state .offline i{background:#e04b57}.taf-system-state .offline span{color:#c34a55}
</style>
