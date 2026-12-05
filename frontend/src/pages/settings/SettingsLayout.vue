<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { Cloud, CircleGauge, Database, Download, Mic2 } from 'lucide-vue-next'

const route = useRoute()
const navigation = [
  { path: 'general', label: '基础与存储', icon: Database, description: '配置本地服务、工作目录和工具路径' },
  { path: 'cloud-gpu', label: '云 GPU 平台', icon: Cloud, description: '管理优云智算平台连接、GPU 实例与 ComfyUI 生成配置。' },
  { path: 'tts', label: '配音引擎', icon: Mic2, description: '配置本地配音引擎的运行环境，查看模型路径' },
  { path: 'download-tools', label: '下载工具', icon: Download, description: '配置 YouTube 下载所用的 yt-dlp 和 Deno' },
  { path: 'diagnostics', label: '系统诊断', icon: CircleGauge, description: '检查本地运行环境' },
]
const activeSection = computed(() => {
  const path = route.params.section || route.path.split('/').pop()
  return navigation.find(item => item.path === path) ?? navigation[0]
})
</script>

<template>
  <section class="settings-center settings-design-shell">
    <h1 class="taf-visually-hidden">系统设置</h1>
    <header class="settings-title taf-view-heading taf-compact-heading">
      <div class="settings-section-heading">
        <h2 id="settings-section-title">{{ activeSection.label }}</h2>
        <p>{{ activeSection.description }}</p>
      </div>
      <div id="settings-header-actions" class="settings-actions"></div>
    </header>
    <div class="settings-workspace">
      <aside class="settings-navigation">
        <nav aria-label="系统设置分类">
          <RouterLink v-for="item in navigation" :key="item.path" :to="`/settings/${item.path}`" active-class="is-active">
            <component :is="item.icon" :size="17" :stroke-width="1.8" />
            <span>{{ item.label }}</span>
          </RouterLink>
        </nav>
      </aside>
      <div id="settings-content" class="settings-content" tabindex="0" role="region" aria-labelledby="settings-section-title">
        <RouterView />
      </div>
    </div>
  </section>
</template>
