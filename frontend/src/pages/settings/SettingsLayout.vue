<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { Cloud, CircleGauge, Database, Download, Mic2 } from 'lucide-vue-next'

const route = useRoute()
const navigation = [
  { path: 'general', label: '基础与存储', icon: Database, description: '配置本地服务、工作目录和工具路径' },
  { path: 'cloud-gpu', label: '云 GPU 平台', icon: Cloud, description: '管理云端 ComfyUI 连接与图片、视频生成工作流。' },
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
    <header class="settings-title taf-view-heading taf-compact-heading">
      <h1 id="settings-section-title">系统设置</h1>
      <span class="settings-section-desc">{{ activeSection.description }}</span>
      <div id="settings-header-actions" class="settings-actions"></div>
      <nav class="taf-list-tabs settings-top-tabs" aria-label="系统设置分类">
        <RouterLink v-for="item in navigation" :key="item.path" :to="`/settings/${item.path}`" active-class="is-active">
          <component :is="item.icon" :size="15" :stroke-width="1.9" aria-hidden="true" />
          <span>{{ item.label }}</span>
        </RouterLink>
      </nav>
    </header>
    <div id="settings-content" class="settings-content" tabindex="0" role="region" aria-labelledby="settings-section-title">
      <RouterView />
    </div>
  </section>
</template>
