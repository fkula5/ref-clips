import { readonly, ref } from 'vue'
import { fetchCsrf, fetchSession, loginRequest, logoutRequest } from '../api/auth'
import { ApiError, request, showWorkspace, shownWorkspaceId } from '../api/client'
import type { LoginCredentials, User } from '../types/api'

// Written on every switch so that the other tabs of this browser learn about it.
export const WORKSPACE_KEY = 'refclips.workspace'

// A single session is shared by route guards, views and the layout.
const user = ref<User | null>(null)
const viewEpoch = ref(0)
let csrf = ''
let initialized = false
let pending: Promise<void> | null = null

/** The tab now renders the selected workspace. A refresh alone does not: what is on screen stays. */
function showCurrent(): void {
  showWorkspace(user.value?.workspace?.id ?? null)
}

function showsCurrent(): boolean {
  return shownWorkspaceId() === (user.value?.workspace?.id ?? null)
}

async function initialize(): Promise<void> {
  if (initialized) return
  if (pending) return pending
  pending = (async () => {
    try {
      const session = await fetchSession()
      user.value = session.user
      csrf = session.csrf_token
      showCurrent()
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error
      user.value = null
      csrf = (await fetchCsrf()).csrf_token
    }
    initialized = true
  })()
  try { await pending } finally { pending = null }
}

async function login(credentials: LoginCredentials): Promise<void> {
  await initialize()
  // Refresh the anonymous token: another tab may have replaced its cookie.
  csrf = (await fetchCsrf()).csrf_token
  const session = await loginRequest(credentials, csrf)
  user.value = session.user
  csrf = session.csrf_token
  showCurrent()
  initialized = true
}

async function refresh(): Promise<void> {
  const session = await fetchSession()
  user.value = session.user
  csrf = session.csrf_token
  if (shownWorkspaceId() === null) showCurrent()
}

async function switchWorkspace(id: number): Promise<void> {
  await initialize()
  const result = await request<{ user: User }>('/api/frontend/session/workspace', {
    method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: new URLSearchParams({ workspace_id: String(id) }),
  })
  user.value = result.user
  showCurrent()
  try {
    localStorage.setItem(WORKSPACE_KEY, `${id} ${Date.now()}`)
  } catch { /* storage may be blocked: other tabs then notice on their next reload */ }
}

/** Throws the current view away, so that nothing loaded for another workspace stays on screen. */
function rebuildViews(): void {
  showCurrent()
  viewEpoch.value++
}

function clear(): void {
  user.value = null
  csrf = ''
  initialized = false
  showWorkspace(null)
}

async function logout(): Promise<void> {
  try {
    await logoutRequest(csrf)
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error
  }
  clear()
}

export function useSession() {
  async function csrfHeaders() {
    await initialize()
    return { 'X-CSRF-Token': csrf }
  }

  async function submit<T = null>(path: string, fields: Record<string, string> | URLSearchParams = {}) {
    return request<T>(path, {
      method: 'POST', headers: await csrfHeaders(), body: new URLSearchParams(fields),
    })
  }
  return {
    user: readonly(user), viewEpoch: readonly(viewEpoch), initialize, refresh, login, logout, clear, submit,
    csrfHeaders, switchWorkspace, rebuildViews, showCurrent, showsCurrent,
  }
}
