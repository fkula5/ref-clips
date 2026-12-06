<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { errorMessage } from '../../api/client'
import { useDirtyGuard } from '../../composables/useDirtyGuard'
import { useSession } from '../../composables/useSession'
import type { ClipEditor } from '../../types/api'
import TagPicker from './TagPicker.vue'

const props = defineProps<{ id: number; editor: ClipEditor; shortcuts?: boolean }>()
const emit = defineEmits<{ saved: [] }>()
const { submit } = useSession()
const fields = reactive({ ...props.editor.values, tag_ids: [...props.editor.values.tag_ids] })
const { markClean } = useDirtyGuard(() => fields)
markClean()
const officials = computed(() => [...props.editor.officials, { value: 'team', label: 'Cały zespół' }])
const custom = computed(() => props.editor.categories.some(option => option.value === fields.category_id && option.custom))
const busy = ref(false)
const error = ref('')
const required = (value: string) => Boolean(value) || 'Wybierz wartość.'
const form = ref<{ submit: () => void }>()
const category = ref<{ focus: () => void }>()
const description = ref<{ focus: () => void }>()

function keyboard(event: KeyboardEvent) {
  if (!props.shortcuts || props.editor.blocker || busy.value || event.defaultPrevented) return
  if (event.ctrlKey && event.key === 'Enter') { event.preventDefault(); form.value?.submit(); return }
  if (event.altKey || event.ctrlKey || event.metaKey || event.target instanceof HTMLElement
      && event.target.closest('input, textarea, select, button, [contenteditable], [role="combobox"]')) return
  const key = event.key.toLowerCase()
  if (key === 'k') { event.preventDefault(); category.value?.focus() }
  else if (key === 'd') { event.preventDefault(); description.value?.focus() }
  else if (key === '0') { event.preventDefault(); fields.official = 'team' }
  else if (['1', '2', '3'].includes(key)) {
    const slot = ['CC', 'U1', 'U2'][Number(key) - 1]
    const official = props.editor.officials.find(item => item.label.startsWith(slot + ' '))
    if (official) { event.preventDefault(); fields.official = official.value }
  }
}

onMounted(() => window.addEventListener('keydown', keyboard))
onUnmounted(() => window.removeEventListener('keydown', keyboard))
defineExpose({ submit: () => form.value?.submit() })

function body() {
  const data = new URLSearchParams()
  const { tag_ids: tagIds, ...rest } = fields
  const header = props.editor.header
  const standalone = props.editor.standalone
  const names = standalone ? ['category_id', 'custom_category', 'description'] as const
    : ['category_id', 'custom_category', 'description', 'official'] as const
  for (const name of names) data.set(name, rest[name])
  if (header) {
    const crew = rest.function === 'crew'
    data.set('league', rest.league)
    data.set('function', rest.function)
    data.set('referee_user', crew ? '' : rest.referee_user)
    data.set('referee_name', crew ? '' : rest.referee_name)
  }
  if (props.editor.tags) {
    data.set('tags_form', '1')
    tagIds.forEach(id => data.append('tag_ids', id))
  }
  return data
}

async function save() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await submit(`/clips/${props.id}/update`, body())
    markClean()
    emit('saved')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <q-banner v-if="editor.blocker" class="error-banner" role="alert">
    {{ editor.blocker.message }}
    <template v-if="editor.blocker.video_id" #action>
      <q-btn flat label="Otwórz odtwarzacz" :to="{ name: 'recording', params: { id: editor.blocker.video_id }, hash: '#poczatki-kwart' }" />
    </template>
  </q-banner>
  <q-form v-else ref="form" class="q-gutter-sm" @submit="save">
    <q-banner v-if="error" class="error-banner" role="alert">{{ error }}</q-banner>
    <template v-if="editor.header">
      <q-select v-model="fields.league" :options="editor.header.levels" emit-value map-options outlined label="Liga" :rules="[required]" :disable="busy" />
      <fieldset class="function-group">
        <legend>Kto gwiżdże w klipie</legend>
        <q-option-group v-model="fields.function" :options="editor.header.functions" type="radio" :disable="busy" />
      </fieldset>
      <template v-if="fields.function && fields.function !== 'crew'">
        <q-select v-model="fields.referee_user" :options="editor.header.referees" emit-value map-options outlined clearable label="Konto sędziego" :disable="busy" />
        <q-input v-model="fields.referee_name" outlined label="albo imię i nazwisko (sędzia bez konta)" maxlength="100" :disable="busy" />
      </template>
    </template>
    <q-select v-else-if="!editor.standalone" v-model="fields.official" :options="officials" emit-value map-options outlined label="Sędzia" :rules="[required]" :disable="busy" />
    <q-select ref="category" v-model="fields.category_id" :options="editor.categories" emit-value map-options outlined label="Kategoria" :rules="[required]" :disable="busy" />
    <q-input v-if="custom" v-model="fields.custom_category" outlined label="Nazwa własnej kategorii" maxlength="100" :disable="busy" />
    <TagPicker v-if="editor.tags" v-model="fields.tag_ids" :choices="editor.tags" legend="Tagi" :disabled="busy" />
    <q-input ref="description" v-model="fields.description" outlined type="textarea" label="Opis" maxlength="2000" :disable="busy" />
    <q-btn type="submit" color="primary" label="Zapisz opis" :loading="busy" />
  </q-form>
</template>

<style scoped>
.function-group { min-width: 0; margin: 0; padding: 0; border: 0; }
.function-group legend { padding: 0; margin-bottom: 4px; font-size: 0.9rem; color: var(--text-muted); }
</style>
