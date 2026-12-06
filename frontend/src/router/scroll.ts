import { nextTick } from 'vue'
import type { RouteLocationNormalized, RouterScrollBehavior } from 'vue-router'

// Under the fixed header.
const HEADER_OFFSET = 64
const WAIT_MS = 3000
const INTERACTION = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const

type Waited<T> = { status: 'found'; value: T } | { status: 'timeout' | 'abandoned' }

// Pages fill in after a fetch, so scroll targets appear late. Poll until the condition yields a value, and give up
// on timeout or when the person starts interacting (so we never move the page under their hands).
export function waitFor<T>(find: () => T | null | undefined | false): Promise<Waited<T>> {
  return new Promise(resolve => {
    const deadline = performance.now() + WAIT_MS
    const finish = (result: Waited<T>) => {
      for (const type of INTERACTION) window.removeEventListener(type, abandon, true)
      resolve(result)
    }
    const abandon = () => finish({ status: 'abandoned' })
    for (const type of INTERACTION) window.addEventListener(type, abandon, { capture: true, passive: true, once: true })
    const poll = () => {
      const value = find()
      if (value) finish({ status: 'found', value })
      else if (performance.now() > deadline) finish({ status: 'timeout' })
      else requestAnimationFrame(poll)
    }
    poll()
  })
}

function anchorId(hash: string): string | null {
  // "#room=…" and similar carry state, they are not anchors.
  if (!/^#[^=&]+$/.test(hash)) return null
  try { return decodeURIComponent(hash.slice(1)) } catch { return null }
}

export const scrollBehavior: RouterScrollBehavior = (to: RouteLocationNormalized, from, saved) => {
  if (saved) {
    const reachable = () => {
      const room = document.documentElement.scrollHeight - window.innerHeight
      return saved.top === 0 || room >= saved.top - 1 ? saved : null
    }
    return waitFor(reachable).then(result => result.status === 'found' ? result.value : false)
  }
  const id = anchorId(to.hash)
  if (id) {
    return waitFor(() => document.getElementById(id)).then(result => {
      if (result.status === 'found') return { el: result.value, top: HEADER_OFFSET }
      return result.status === 'timeout' && to.path !== from.path ? { top: 0 } : false
    })
  }
  // Only the hash changed (for example a watch room): leave the page where it is.
  if (to.path === from.path && to.hash !== from.hash) return false
  return { top: 0 }
}

// After navigation, move focus to the page heading so screen readers announce the new page.
export function focusPageHeading(): void {
  // The previous page is still in the DOM until the router view has rendered.
  void nextTick()
    .then(() => waitFor(() => document.querySelector<HTMLElement>('main h1')))
    .then(result => {
      if (result.status !== 'found') return
      result.value.tabIndex = -1
      result.value.focus({ preventScroll: true })
    })
}
