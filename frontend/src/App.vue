<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { AudioLines, Clapperboard, Download, FileText, ListChecks, Mic2, Settings2, Tv } from 'lucide-vue-next'
import AppFeedback from './components/common/AppFeedback.vue'

const route = useRoute()
const isSettings = computed(() => route.path.startsWith('/settings/'))
const mainContent = ref<HTMLElement>()
const navigation = [
  { label: '视频制作', items: [
    { to: '/video-productions', label: '制作管理', icon: ListChecks },
    { to: '/voice-generation', label: '配音生成', icon: Mic2 },
    { to: '/shot-books', label: '分镜管理', icon: Clapperboard },
  ] },
  { label: '资源与系统', items: [
    { to: '/channels', label: '频道管理', icon: Tv },
    { to: '/standard-prompts', label: '标准提示词', icon: FileText },
    { to: '/voices', label: '音色中心', icon: AudioLines },
    { to: '/youtube-downloads', label: '视频下载', icon: Download },
    { to: '/settings/general', label: '系统设置', icon: Settings2 },
  ] },
]

function isCurrentSection(path: string) {
  if (path === '/settings/general') return isSettings.value
  return route.path === path
}
</script>

<template>
  <div class="app-shell taf-shell" :class="{ 'is-settings': isSettings }">
    <a class="taf-skip-link" href="#main-content" @click.prevent="mainContent?.focus()">跳到页面内容</a>
    <aside class="sidebar taf-sidebar">
      <RouterLink class="brand taf-brand" to="/video-productions" aria-label="前往制作管理">
        <img class="brand-mark taf-brand-mark" src="/brand/tubeaifolw-logo.png" alt="" width="32" height="32" />
        <strong>TubeAiFolw</strong>
      </RouterLink>
      <nav class="side-nav taf-side-nav" aria-label="主导航">
        <section v-for="group in navigation" :key="group.label" class="nav-group">
          <span class="nav-group-label">{{ group.label }}</span>
          <RouterLink v-for="item in group.items" :key="item.to" :to="item.to"
            v-slot="{ href, navigate, isExactActive }" custom>
            <a :href="href" :class="{ 'is-active': isCurrentSection(item.to) }"
              :aria-current="isExactActive ? 'page' : isCurrentSection(item.to) ? 'location' : undefined"
              :aria-label="item.label" @click="navigate">
              <component :is="item.icon" :size="20" :stroke-width="1.9" aria-hidden="true" />
              <span class="nav-label">{{ item.label }}</span>
            </a>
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
