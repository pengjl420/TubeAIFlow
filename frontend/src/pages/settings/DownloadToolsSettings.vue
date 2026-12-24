<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { getDownloadTools, saveDownloadTools, type DownloadTools } from '../../api/youtubeDownloads'

const tools = ref<DownloadTools>()
const ytDlpPath = ref('')
const denoPath = ref('')
const busy = ref(true)
const error = ref('')
const saved = ref(false)

async function checkTools(save = false) {
  busy.value = true
  error.value = ''
  saved.value = false
  try {
    const result = save
      ? await saveDownloadTools({ yt_dlp_path: ytDlpPath.value, deno_path: denoPath.value })
      : await getDownloadTools()
    tools.value = result
    ytDlpPath.value = result.yt_dlp_path
    denoPath.value = result.deno_path
    saved.value = save
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '工具检测失败'
  } finally {
    busy.value = false
  }
}

onMounted(() => void checkTools())
</script>

<template>
  <section class="settings-page settings-design-page">
    <Teleport defer to="#settings-header-actions">
      <button class="secondary-button" type="button" :disabled="busy" @click="checkTools()">重新检测</button>
      <button class="primary-button" type="submit" form="download-tools-form" :disabled="busy">保存并检测</button>
    </Teleport>
    <form id="download-tools-form" class="setting-card form-list download-tools" @submit.prevent="checkTools(true)">
      <h3>工具路径</h3>
      <p>路径留空时，优先在项目工具目录查找，再从系统 PATH 查找。FFmpeg 使用系统设置中的配置。</p>
      <label><span>yt-dlp</span><input v-model.trim="ytDlpPath" :disabled="busy" placeholder="yt-dlp 的完整路径" /></label>
      <label><span>Deno</span><input v-model.trim="denoPath" :disabled="busy" placeholder="deno 的完整路径" /></label>
      <p v-if="busy" class="tool-status" role="status">正在检测下载工具…</p>
      <template v-else>
        <p v-if="saved" class="tool-status is-ok" role="status">下载工具路径已保存。</p>
        <p v-if="error || tools?.error" class="tool-status is-error" role="alert">{{ error || tools?.error }}</p>
        <p v-else-if="tools" class="tool-status is-ok" role="status">已就绪 · yt-dlp {{ tools.yt_dlp_version }} · {{ tools.deno_version }}</p>
      </template>
      <div class="tool-actions">
        <RouterLink to="/settings/diagnostics">FFmpeg 诊断</RouterLink>
        <a href="https://github.com/yt-dlp/yt-dlp/releases" target="_blank" rel="noopener noreferrer">yt-dlp 官方发行页</a>
        <a href="https://github.com/denoland/deno/releases" target="_blank" rel="noopener noreferrer">Deno 官方发行页</a>
      </div>
    </form>
  </section>
</template>

<style scoped>
.download-tools { max-width: 790px; }
.download-tools h3, .download-tools p { margin: 0; }
.download-tools > p { color: var(--ink-soft); font-size: 13px; line-height: 1.6; }
.tool-status {
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--surface-soft);
  color: var(--ink-soft);
  font-size: 13px;
}
.tool-status.is-ok {
  border-color: #bfe8d5;
  background: #edf9f3;
  color: #146344;
}
.tool-status.is-error {
  border-color: #f2cbd2;
  background: #fff2f4;
  color: #a61f38;
}
.tool-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-top: 4px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  font-size: 13px;
}
.tool-actions a { color: var(--primary); font-weight: 600; }
.tool-actions a:hover { text-decoration: underline; }
</style>
