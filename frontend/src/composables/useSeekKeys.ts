import { onMounted, onUnmounted } from 'vue'

const TYPING = 'input, textarea, select, [contenteditable], [role="combobox"], [role="slider"]'

// Left/right seek one second, with Shift five. Returns null for any other key.
export function seekDelta(event: KeyboardEvent): number | null {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return null
  return (event.key === 'ArrowLeft' ? -1 : 1) * (event.shiftKey ? 5 : 1)
}

export function isTypingTarget(event: KeyboardEvent): boolean {
  const target = event.composedPath()[0]
  return target instanceof HTMLElement && target.closest(TYPING) !== null
}

export function hasModifier(event: KeyboardEvent): boolean {
  return event.ctrlKey || event.metaKey || event.altKey
}

// Arrow-key seeking for pages whose player has no keyboard handler of its own (the recording view has one).
export function useSeekKeys(seek: (seconds: number) => void, enabled: () => boolean = () => true): void {
  function onKey(event: KeyboardEvent) {
    const delta = seekDelta(event)
    if (delta === null || event.defaultPrevented || hasModifier(event) || isTypingTarget(event) || !enabled()) return
    event.preventDefault()
    event.stopPropagation()
    seek(delta)
  }
  onMounted(() => window.addEventListener('keydown', onKey, true))
  onUnmounted(() => window.removeEventListener('keydown', onKey, true))
}
