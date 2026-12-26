<script setup>
import SilverLakeLogo from './SilverLakeLogo.vue'

// Mark + "SilverLake / CAR RENTALS", the one lockup used in the menu, footer and sign-in pages.
const props = defineProps({
  size: {
    type: String,
    default: 'md',
    validator: (value) => ['sm', 'nav', 'md', 'lg'].includes(value),
  },
})

const sizes = {
  sm: { mark: 32, name: 'text-base', tag: 'text-[8px] mt-1' },
  nav: { mark: 40, name: 'text-xl', tag: 'text-[9px] mt-1' },
  md: { mark: 36, name: 'text-lg', tag: 'text-[9px] mt-1' },
  lg: { mark: 48, name: 'text-2xl', tag: 'text-[11px] mt-1.5' },
}
const s = sizes[props.size]
</script>

<template>
  <span class="inline-flex items-center gap-2.5">
    <SilverLakeLogo :size="s.mark" />
    <span class="flex flex-col items-start leading-none">
      <span class="font-extrabold tracking-tight text-foreground" :class="s.name">
        Silver<span class="text-accent">Lake</span>
      </span>
      <span class="font-semibold uppercase tracking-[0.32em] text-foreground-muted" :class="s.tag">Car Rentals</span>
    </span>
  </span>
</template>
