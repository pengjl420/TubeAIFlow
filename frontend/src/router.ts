import { createRouter, createWebHistory } from 'vue-router'

const VoiceGeneration = () => import('./pages/VoiceGeneration.vue')
const SettingsLayout = () => import('./pages/settings/SettingsLayout.vue')
const SystemSettings = () => import('./pages/settings/SystemSettings.vue')
const VoiceProfiles = () => import('./pages/settings/VoiceProfiles.vue')

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: to => {
    const content = document.getElementById('settings-content')
    if (content) {
      const target = to.hash === '#comfyui' ? content.querySelector('#comfyui') : null
      content.scrollTop = target
        ? content.scrollTop + target.getBoundingClientRect().top - content.getBoundingClientRect().top
        : 0
    }
    return { top: 0 }
  },
  routes: [
    { path: '/', redirect: '/voice-generation' },
    { path: '/cloud-gpu', redirect: '/settings/cloud-gpu' },
    { path: '/video-productions', component: () => import('./pages/VideoProductions.vue'), meta: { title: '制作管理' } },
    { path: '/voice-generation', component: VoiceGeneration, meta: { title: '配音生成' } },
    { path: '/shot-books', component: () => import('./pages/ShotBooks.vue'), meta: { title: '分镜管理' } },
    { path: '/shot-books/import', redirect: to => ({ path: '/shot-books', query: { ...to.query, import: '1' } }) },
    { path: '/channels', component: () => import('./pages/Channels.vue'), meta: { title: '频道管理' } },
    { path: '/youtube-downloads', component: () => import('./pages/YouTubeDownloads.vue'), meta: { title: 'YouTube 下载' } },
    { path: '/standard-prompts', component: () => import('./pages/StandardPrompts.vue'), meta: { title: '标准提示词' } },
    { path: '/voices', component: VoiceProfiles, meta: { title: '音色中心' } },
    {
      path: '/settings',
      component: SettingsLayout,
      meta: { title: '系统设置' },
      children: [
        { path: '', redirect: '/settings/general' },
        { path: 'cloud-gpu', component: () => import('./pages/settings/CloudGpuSettings.vue') },
        { path: 'download-tools', component: () => import('./pages/settings/DownloadToolsSettings.vue') },
        { path: ':section(general|tts|diagnostics)', component: SystemSettings },
      ],
    },
    { path: '/settings/:pathMatch(.*)*', redirect: '/settings/general' },
    { path: '/:pathMatch(.*)*', redirect: '/voice-generation' },
  ],
})

router.afterEach((to) => {
  document.title = `${String(to.meta.title || '系统设置')} · TubeAiFolw`
})

export default router
