<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { Pause, Play, Volume2, VolumeX } from 'lucide-vue-next'
import { formatDuration } from '../../utils/time'

defineProps<{ src: string; compact?: boolean; volumeControl?: boolean }>()
const emit = defineEmits<{ 'playing-change': [playing: boolean]; 'playback-error': [] }>()
const muted = defineModel<boolean>('muted', { default: false })

const audio = ref<HTMLAudioElement | null>(null)
const playing = ref(false)
const currentTime = ref(0)
const duration = ref(0)
const progress = computed(() => (duration.value ? (currentTime.value / duration.value) * 100 : 0))

function setPlaying(value: boolean) {
  playing.value = value
  emit('playing-change', value)
}

async function play() {
  try {
    await audio.value?.play()
  } catch (error) {
    if (!(error instanceof DOMException && error.name === 'AbortError')) emit('playback-error')
  }
}

function pause() {
  audio.value?.pause()
}

async function togglePlayback() {
  if (!audio.value) return
  if (audio.value.paused) await play()
  else pause()
}

defineExpose({ play, pause, togglePlayback })
onBeforeUnmount(pause)

function seek(event: Event) {
  if (!audio.value || !duration.value) return
  const value = Number((event.target as HTMLInputElement).value)
  audio.value.currentTime = (value / 100) * duration.value
}
</script>

<template>
  <div class="audio-player" :class="{ 'audio-player-compact': compact }">
    <audio
      ref="audio"
      :src="src"
      :muted="muted"
      preload="metadata"
      @loadedmetadata="duration = audio?.duration || 0"
      @timeupdate="currentTime = audio?.currentTime || 0"
      @play="setPlaying(true)"
      @pause="setPlaying(false)"
      @ended="setPlaying(false)"
    ></audio>
    <button class="audio-player-toggle" type="button" :aria-label="playing ? '暂停音频' : '播放音频'" @click="togglePlayback">
      <Pause v-if="playing" :size="15" fill="currentColor" />
      <Play v-else :size="15" fill="currentColor" />
    </button>
    <slot v-if="compact" :duration="formatDuration(duration, '00:00')" />
    <template v-else>
      <span class="audio-player-time">{{ formatDuration(currentTime, '00:00') }}</span>
      <input
        class="audio-player-progress"
        type="range"
        min="0"
        max="100"
        step="0.1"
        :value="progress"
        :aria-valuetext="formatDuration(currentTime, '00:00')"
        aria-label="音频播放进度"
        @input="seek"
      />
      <span class="audio-player-time">{{ formatDuration(duration, '00:00') }}</span>
      <button v-if="volumeControl" class="audio-player-mute" type="button" :aria-label="muted ? '取消静音' : '静音'" @click="muted = !muted">
        <VolumeX v-if="muted" :size="17" /><Volume2 v-else :size="17" />
      </button>
    </template>
  </div>
</template>
