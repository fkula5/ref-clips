import type { Directive } from 'vue'

// The fixed header, plus some air.
const TOP = 72

function show(element: HTMLElement) {
  // A frame later: the router and a closing dialog move the page and the focus first.
  requestAnimationFrame(() => {
    if (!element.isConnected) return
    if (!element.hasAttribute('tabindex')) element.tabIndex = -1
    element.focus({ preventScroll: true })
    const { top, bottom, height } = element.getBoundingClientRect()
    if (top >= TOP && bottom <= window.innerHeight) return
    element.style.scrollMargin = `${TOP}px 0 16px`
    element.scrollIntoView({
      block: height > window.innerHeight - TOP ? 'start' : 'nearest',
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    })
  })
}

/**
 * `v-reveal="value"` on a message or a form that an action brings up: scrolls it into view and focuses it when it
 * appears and whenever the value changes. A falsy value leaves the page alone.
 */
export const reveal: Directive<HTMLElement, unknown> = {
  mounted: (element, { value }) => { if (value) show(element) },
  updated: (element, { value, oldValue }) => { if (value && value !== oldValue) show(element) },
}
