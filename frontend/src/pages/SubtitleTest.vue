<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { downloadSubtitles, subtitleModes, testSubtitles, type SubtitleFile, type SubtitleMode } from '../api/forcedSubtitles'
import type { VoiceLanguage } from '../api/voices'

const audio = ref<File | null>(null)
const audioUrl = ref('')
const text = ref('')
const language = ref<VoiceLanguage>('zh-CN')
const running = ref<SubtitleMode | null>(null)
const results = ref<Partial<Record<SubtitleMode, SubtitleFile>>>({})
const error = ref('')

function clearResults() {
  results.value = {}
  error.value = ''
}

function chooseAudio(event: Event) {
  if (audioUrl.value) URL.revokeObjectURL(audioUrl.value)
  audio.value = (event.target as HTMLInputElement).files?.[0] ?? null
  audioUrl.value = audio.value ? URL.createObjectURL(audio.value) : ''
  clearResults()
}

async function generate(mode: SubtitleMode) {
  if (!audio.value || !text.value.trim() || running.value) return
  running.value = mode
  error.value = ''
  try {
    results.value[mode] = await testSubtitles(audio.value, text.value, language.value, mode)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '字幕生成失败'
  } finally {
    running.value = null
  }
}

onBeforeUnmount(() => {
  if (audioUrl.value) URL.revokeObjectURL(audioUrl.value)
})
</script>

<template>
  <section class="subtitle-page">
    <header>
      <h1>字幕对齐测试</h1>
      <p>上传音频并粘贴与实际口播一致的逐字稿。单个测试音频最长 5 分钟，最大 100 MB。</p>
    </header>
    <fieldset :disabled="running !== null">
      <div class="audio-fields">
        <label>音频文件<input type="file" accept="audio/*,.wav,.mp3,.m4a,.flac,.ogg,.aac,.opus" @change="chooseAudio"></label>
        <label>口播语言
          <select v-model="language" @change="clearResults">
            <option value="zh-CN">普通话</option>
            <option value="en-US">英语</option>
            <option value="yue-HK">粤语</option>
          </select>
        </label>
      </div>
      <audio v-if="audioUrl" controls preload="metadata" :src="audioUrl" />
      <label>原始逐字稿
        <textarea v-model="text" rows="8" maxlength="50000" placeholder="粘贴音频对应的原稿。测试原始分段时，每行填写一个分段。" @input="clearResults" />
      </label>
    </fieldset>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div class="mode-grid">
      <article v-for="mode in subtitleModes" :key="mode.id">
        <h2>{{ mode.label }}</h2>
        <p>{{ mode.description }}</p>
        <div class="actions">
          <button type="button" class="generate" :disabled="!audio || !text.trim() || running !== null" @click="generate(mode.id)">
            {{ running === mode.id ? '正在对齐…' : '生成 SRT' }}
          </button>
          <button v-if="results[mode.id]" type="button" @click="downloadSubtitles(results[mode.id]!)">下载 SRT</button>
        </div>
        <pre v-if="results[mode.id]" tabindex="0">{{ results[mode.id]?.content }}</pre>
      </article>
    </div>
  </section>
</template>

<style scoped>
.subtitle-page { max-width: 1100px; margin: 0 auto; color: #172033; }
h1 { margin: 0 0 8px; font-size: 24px; }
h2 { margin: 0; font-size: 16px; }
p { color: #536278; margin: 8px 0 16px; font-size: 13px; }
fieldset, article { min-width: 0; margin: 0; padding: 18px; background: #fff; border: 1px solid #e1e7ef; border-radius: 12px; }
fieldset, label { display: grid; gap: 10px; }
label { min-width: 0; font-size: 13px; font-weight: 650; }
.audio-fields, .mode-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.mode-grid { margin-top: 16px; }
input, select, textarea, button { font: inherit; border: 1px solid #ccd7e4; border-radius: 7px; background: #fff; padding: 8px 10px; }
textarea { resize: vertical; line-height: 1.6; }
audio { width: min(100%, 480px); }
.actions { display: flex; flex-wrap: wrap; gap: 8px; }
button { cursor: pointer; font-size: 13px; }
button:disabled { cursor: not-allowed; opacity: .55; }
.generate { background: #0864eb; border-color: #0864eb; color: #fff; }
.error { color: #ad2133; }
pre { background: #f3f6fa; border-radius: 8px; max-height: 340px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; font-size: 12px; }
@media (max-width: 720px) { .audio-fields, .mode-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
