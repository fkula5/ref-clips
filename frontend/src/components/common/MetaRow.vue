<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ items: (string | number | null | undefined | false)[] }>()
const visible = computed(() => props.items.filter(item => item !== null && item !== undefined && item !== false && item !== ''))
</script>

<template>
  <span class="meta-row"><template v-for="(item, index) in visible" :key="index"><span>{{ item }}</span>{{ ' ' }}</template></span>
</template>
