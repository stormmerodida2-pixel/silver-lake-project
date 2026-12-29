<script setup>
// The Lake Sunset mark: a gold sun setting over two silver waves (Lake Victoria at dusk). Drawn
// inline so it stays sharp at every size; branding/silverlake-mark.svg is the same drawing for
// print, social media and the generated icons (see branding/README.md).
defineProps({
  size: {
    type: Number,
    default: 40,
  },
})
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 64 64"
    role="img"
    aria-label="SilverLake Car Rentals"
    class="shrink-0"
    xmlns="http://www.w3.org/2000/svg"
  >
    <rect width="64" height="64" rx="15" fill="#0a1730" />
    <path d="M18 36a14 14 0 0 1 28 0z" fill="#d4a537" />
    <path
      d="M11 41.5q5.25-3.2 10.5 0t10.5 0t10.5 0t10.5 0"
      fill="none"
      stroke="#cbd5e1"
      stroke-width="3"
      stroke-linecap="round"
    />
    <path d="M17 49q5-3 10 0t10 0t10 0" fill="none" stroke="#7d8fae" stroke-width="3" stroke-linecap="round" />
  </svg>
</template>
