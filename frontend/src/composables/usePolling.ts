import { onBeforeUnmount, onMounted } from 'vue'

export interface PollingOptions {
  /** Pause polling while the browser tab is hidden (defaults to true). */
  pauseWhenHidden?: boolean
  /** Trigger an immediate tick on mount (defaults to true). */
  immediate?: boolean
  /** Optional error handler to avoid unhandled rejections from async polling callbacks. */
  onError?: (error: unknown) => void
}

/**
 * Visibility-aware recursive timeout poller with automatic lifecycle cleanup.
 * Prevents overlapping ticks when an async callback takes longer than intervalMs.
 */
export function usePolling(
  task: () => Promise<void> | void,
  intervalMs: number,
  options: PollingOptions = {},
) {
  const { pauseWhenHidden = true, immediate = true, onError } = options
  let timer: number | undefined
  let active = false
  let running = false

  const clear = () => {
    if (timer !== undefined) {
      window.clearTimeout(timer)
      timer = undefined
    }
  }

  const schedule = () => {
    clear()
    if (!active) return
    timer = window.setTimeout(() => {
      void tick()
    }, intervalMs)
  }

  const tick = async () => {
    if (!active || running) return
    if (pauseWhenHidden && typeof document !== 'undefined' && document.hidden) {
      schedule()
      return
    }
    running = true
    try {
      await task()
    } catch (error) {
      onError?.(error)
    } finally {
      running = false
      if (active) schedule()
    }
  }

  const onVisibilityChange = () => {
    if (active && pauseWhenHidden && typeof document !== 'undefined' && !document.hidden) {
      void tick()
    }
  }

  const start = () => {
    if (active) return
    active = true
    if (pauseWhenHidden && typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibilityChange)
    }
    if (immediate) {
      void tick()
    } else {
      schedule()
    }
  }

  const stop = () => {
    active = false
    clear()
    if (pauseWhenHidden && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }

  onMounted(start)
  onBeforeUnmount(stop)

  return { start, stop, trigger: tick }
}
