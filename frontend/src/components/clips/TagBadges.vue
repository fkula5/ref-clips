<script setup lang="ts">
import type { ClipTag } from '../../types/api'

defineProps<{ tags: ClipTag[] }>()
</script>

<template>
  <span v-if="tags.length" class="tag-badges">
    <span v-for="tag in tags" :key="tag.id" class="tag-badge" :title="tag.name">{{ tag.code }}</span>
  </span>
</template>

<style scoped>
.tag-badges { display: inline-flex; flex-wrap: wrap; gap: 4px; }
.tag-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--radius-pill);
  background: var(--surface-neutral);
  color: var(--text-neutral);
  font-size: 0.8rem;
  font-weight: 700;
  letter-spacing: 0.02em;
}
</style>
