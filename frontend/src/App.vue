<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { AudioLines, Clapperboard, Download, FileText, Mic2, Settings2 } from 'lucide-vue-next'
import AppFeedback from './components/common/AppFeedback.vue'

const route = useRoute()
const isSettings = computed(() => route.path.startsWith('/settings/'))
const mainContent = ref<HTMLElement>()
const navigation = [
  { label: '独立工具', items: [
    { to: '/voice-generation', label: '配音生成', icon: Mic2 },
    { to: '/shot-books', label: '分镜管理', icon: Clapperboard },
    { to: '/youtube-downloads', label: 'YT下载', icon: Download },
  ] },
  { label: '资源与系统', items: [
    { to: '/voices', label: '音色中心', icon: AudioLines },
    { to: '/standard-prompts', label: '标准提示词', icon: FileText },
    { to: '/settings/general', label: '系统设置', icon: Settings2 },
  ] },
]
</script>

<template>
  <div class="app-shell taf-shell" :class="{ 'is-settings': isSettings }">
    <a class="taf-skip-link" href="#main-content" @click.prevent="mainContent?.focus()">跳到页面内容</a>
    <aside class="sidebar taf-sidebar">
      <RouterLink class="brand taf-brand" to="/voice-generation" aria-label="前往配音生成">
        <img class="brand-mark taf-brand-mark" src="/brand/tubeaifolw-logo.png" alt="" width="32" height="32" />
        <strong>TubeAiFolw</strong>
      </RouterLink>
      <nav class="side-nav taf-side-nav" aria-label="主导航">
        <section v-for="group in navigation" :key="group.label" class="nav-group">
          <span class="nav-group-label">{{ group.label }}</span>
          <RouterLink v-for="item in group.items" :key="item.to" :to="item.to" active-class="is-active" :class="{ 'is-active': (item.to === '/settings/general' && isSettings) || (item.to === '/shot-books' && route.path.startsWith('/shot-books/')) }" :title="item.label" :aria-label="item.label">
            <component :is="item.icon" :size="20" :stroke-width="1.9" />
            <span class="nav-label">{{ item.label }}</span>
          </RouterLink>
        </section>
      </nav>
    </aside>
    <div class="app-content taf-content">
      <main id="main-content" ref="mainContent" class="taf-main" tabindex="-1"><RouterView /></main>
    </div>
    <AppFeedback />
  </div>
</template>
