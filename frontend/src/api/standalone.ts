import { request } from './client'
import type { SelectOption, TagChoice } from '../types/api'

export interface StandaloneForm {
  values: { league: string; function: string; referee_user: string; referee_name: string }
  levels: SelectOption[]
  referees: SelectOption[]
  functions: SelectOption[]
  categories: (SelectOption & { custom: boolean })[]
  tags: TagChoice[]
  can_manage_leagues: boolean
  max_bytes: number
  max_seconds: number
  chunk_bytes: number
}

export interface UploadSpace {
  max_bytes: number
  acceptable_bytes: number
  acceptable_label: string
  note: string
  active: { filename: string; size: number } | null
}

export interface ConversionState {
  state: 'waiting' | 'converting' | 'ready' | 'error'
  percent?: number
  clip_id?: number
  message?: string
}

export const fetchStandaloneForm = (signal: AbortSignal) => request<StandaloneForm>('/clips/new', { signal })
export const fetchUploadSpace = () => request<UploadSpace>('/api/upload-space')
export const fetchConversion = (path: string, signal: AbortSignal) => request<ConversionState>(`${path}/clip`, { signal })
