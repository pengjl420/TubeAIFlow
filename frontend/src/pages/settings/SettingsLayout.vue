<script setup lang="ts">
import { Bot, Cloud, CircleGauge, Database, Image, Mic2 } from 'lucide-vue-next'

const navigation = [
  { path: 'general', label: '基础与存储', icon: Database },
  { path: 'cloud-gpu', label: '云 GPU 平台', icon: Cloud },
  { path: 'ai-services', label: 'AI 服务', icon: Bot },
  { path: 'tts', label: '配音引擎', icon: Mic2 },
  { path: 'image-generation', label: '图片生成', icon: Image },
  { path: 'diagnostics', label: '系统诊断', icon: CircleGauge },
]
</script>

<template>
  <section class="settings-center settings-design-shell">
    <header class="settings-title taf-settings-sticky-heading">
      <h1>系统设置</h1>
      <p>配音环境、云端服务与存储</p>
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
      <div class="settings-content"><RouterView /></div>
    </div>
  </section>
</template>
