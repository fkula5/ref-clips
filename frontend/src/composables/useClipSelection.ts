import { computed, ref, watch } from 'vue'
import { useSession } from './useSession'

interface Entry { shareable: boolean; exportable: boolean }
interface Selectable { id: number; shareable: boolean; exportable?: boolean }

const KEY_PREFIX = 'refclips.clip-selection.'

function read(key: string): Record<string, Entry> {
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(key) ?? '{}')
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as Record<string, Entry> : {}
  } catch {
    return {}
  }
}

/**
 * Clips picked for sharing or export. It outlives page and filter changes (the list is re-fetched each
 * time), so the flags of every picked clip are stored: a clip on another page cannot be looked up.
 */
export function useClipSelection(scope: string) {
  // Clips picked in one workspace must not show up, or be shared, in another.
  const key = `${KEY_PREFIX}${useSession().user.value?.workspace?.id ?? 0}.${scope}`
  const entries = ref<Record<string, Entry>>(read(key))
  watch(entries, value => {
    try {
      sessionStorage.setItem(key, JSON.stringify(value))
    } catch { /* storage may be blocked: the selection then lasts until the page is closed */ }
  }, { deep: true })

  const ids = computed(() => Object.keys(entries.value).map(Number))
  const count = computed(() => ids.value.length)
  const allShareable = computed(() => Object.values(entries.value).every(entry => entry.shareable))
  const exportableIds = computed(() => ids.value.filter(id => entries.value[id]?.exportable))

  function has(id: number) {
    return id in entries.value
  }

  function toggle(clip: Selectable, picked: boolean) {
    if (!picked) {
      delete entries.value[clip.id]
      return
    }
    entries.value[clip.id] = { shareable: clip.shareable, exportable: clip.exportable ?? false }
  }

  /** Refreshes the flags of the picked clips that are in a freshly loaded list. */
  function sync(clips: Selectable[]) {
    for (const clip of clips) {
      if (has(clip.id)) entries.value[clip.id] = { shareable: clip.shareable, exportable: clip.exportable ?? false }
    }
  }

  function clear() {
    entries.value = {}
  }

  return { ids, count, allShareable, exportableIds, has, toggle, sync, clear }
}

export type ClipSelection = ReturnType<typeof useClipSelection>
