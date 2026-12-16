<script setup lang="ts">
import { useId } from 'vue'
import type { TagChoice } from '../../types/api'

const selected = defineModel<string[]>({ required: true })
defineProps<{ choices: TagChoice[]; legend: string; hint?: string; disabled?: boolean }>()
const hintId = useId()
</script>

<template>
  <fieldset class="tag-picker" :aria-describedby="hint ? hintId : undefined" :disabled="disabled">
    <legend>{{ legend }}</legend>
    <p v-if="hint" :id="hintId" class="muted tag-hint">{{ hint }}</p>
    <div class="tag-choices">
      <label v-for="tag in choices" :key="tag.id" class="tag-choice"
        :title="tag.description ? `${tag.name}: ${tag.description}` : tag.name">
        <input v-model="selected" type="checkbox" :value="String(tag.id)">
        <span><b>{{ tag.code }}</b> {{ tag.name }}</span>
      </label>
    </div>
  </fieldset>
</template>

<style scoped>
.tag-picker { min-width: 0; margin-inline: 0; padding: 0; border: 0; }
.tag-picker legend { padding: 0; margin-bottom: 6px; font-size: 0.9rem; color: var(--text-muted); }
.tag-hint { margin: 0 0 6px; font-size: 0.85rem; }
.tag-choices { display: flex; flex-wrap: wrap; gap: 8px; }
.tag-choice {
  position: relative;
  display: inline-flex;
  align-items: center;
  min-height: 44px;
  max-width: 100%;
  cursor: pointer;
}
.tag-choice input { position: absolute; opacity: 0; inset: 0; width: 100%; height: 100%; margin: 0; cursor: pointer; }
.tag-choice span {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 44px;
  max-width: 100%;
  padding: 6px 14px;
  border: 1px solid var(--surface-border);
  border-radius: var(--radius-pill);
  background: var(--surface);
  color: var(--text-body);
  overflow-wrap: anywhere;
}
.tag-choice input:checked + span { border-color: var(--q-primary); background: var(--surface-accent); color: var(--text-link); }
.tag-choice input:focus-visible + span { outline: 3px solid var(--q-primary); outline-offset: 2px; }
.tag-picker:disabled .tag-choice { cursor: not-allowed; }
.tag-picker:disabled .tag-choice span { background: var(--surface-separator); color: var(--text-muted); border-color: var(--surface-border); }
</style>
