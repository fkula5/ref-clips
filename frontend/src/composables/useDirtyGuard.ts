import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { confirmDialog } from './useConfirmDialog'

/**
 * Warns before text typed into a form is lost: on a route change (leaving the screen or switching between
 * the edit and preview routes, which reuse the component) and when the tab is closed or reloaded.
 * The form is clean until `markClean` is first called, so call it once the data is loaded and again
 * after each successful save, before navigating away.
 */
export function useDirtyGuard(snapshot: () => unknown) {
  const baseline = ref<string | null>(null)
  const dirty = computed(() => baseline.value !== null && JSON.stringify(snapshot()) !== baseline.value)

  function markClean() {
    baseline.value = JSON.stringify(snapshot())
  }

  const proceed = () => !dirty.value || confirmDialog({
    title: 'Niezapisane zmiany',
    message: 'Masz niezapisane zmiany. Jeśli wyjdziesz, wpisany tekst zostanie utracony.',
    ok: 'Wyjdź bez zapisywania',
    cancel: 'Zostań',
  })

  function warn(event: BeforeUnloadEvent) {
    if (!dirty.value) return
    event.preventDefault()
    event.returnValue = ''  // some browsers show the prompt only when this is set
  }

  onBeforeRouteLeave(proceed)
  onBeforeRouteUpdate(proceed)
  onMounted(() => window.addEventListener('beforeunload', warn))
  onBeforeUnmount(() => window.removeEventListener('beforeunload', warn))

  return { dirty, markClean }
}
