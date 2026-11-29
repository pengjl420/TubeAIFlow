import { createRouter, createWebHistory } from 'vue-router'

const VoiceGeneration = () => import('./pages/VoiceGeneration.vue')
const SettingsLayout = () => import('./pages/settings/SettingsLayout.vue')
const SystemSettings = () => import('./pages/settings/SystemSettings.vue')
const VoiceProfiles = () => import('./pages/settings/VoiceProfiles.vue')
const VisualStyles = () => import('./pages/VisualStyles.vue')

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: to => to.path === '/cloud-gpu' && to.hash === '#comfyui' ? { el: to.hash } : { top: 0 },
  routes: [
    { path: '/', redirect: '/voice-generation' },
    { path: '/styles', component: VisualStyles, meta: { title: '风格中心' } },
    { path: '/cloud-gpu', component: () => import('./pages/CloudGpu.vue'), meta: { title: '云 GPU 平台' } },
    { path: '/voice-generation', component: VoiceGeneration, meta: { title: '配音生成' } },
    { path: '/subtitle-test', component: () => import('./pages/SubtitleTest.vue'), meta: { title: '字幕对齐测试' } },
    { path: '/shot-books', component: () => import('./pages/ShotBooks.vue'), meta: { title: '分镜管理' } },
    { path: '/shot-books/import', component: () => import('./pages/ShotBookImport.vue'), meta: { title: '导入分镜' } },
    { path: '/standard-prompts', component: () => import('./pages/StandardPrompts.vue'), meta: { title: '标准提示词' } },
    { path: '/voices', component: VoiceProfiles, meta: { title: '音色中心' } },
    {
      path: '/settings',
      component: SettingsLayout,
      meta: { title: '系统设置' },
      children: [
        { path: '', redirect: '/settings/general' },
        { path: 'cloud-gpu', component: () => import('./pages/settings/CloudGpuSettings.vue') },
        { path: ':section(general|ai-services|tts|image-generation|diagnostics)', component: SystemSettings },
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
