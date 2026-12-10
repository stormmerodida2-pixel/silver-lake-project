<script setup>
// "Paid" made to feel finished: tick, amount, the M-Pesa receipt code, a receipt to download, and
// what happens next. Shared by the booking, pay and invoice pages.
defineProps({
  amountLabel: { type: String, required: true },
  receipt: { type: String, default: '' },
  message: { type: String, default: '' },
  nextSteps: { type: String, default: '' },
  downloadLabel: { type: String, default: 'Download receipt' },
  downloadHref: { type: String, default: '' }, // a plain link (no-login pages)
  downloading: { type: Boolean, default: false },
})
const emit = defineEmits(['download']) // when there's no href (needs the logged-in API client)
</script>

<template>
  <div class="text-center" data-testid="payment-success">
    <div class="mx-auto flex h-16 w-16 items-center justify-center rounded-full bg-emerald-500/10 text-success">
      <svg class="h-8 w-8" fill="none" stroke="currentColor" stroke-width="2.2" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" d="M5 13l4 4L19 7" />
      </svg>
    </div>
    <h2 class="mt-4 font-display text-xl font-bold text-foreground">{{ amountLabel }} received</h2>
    <p v-if="receipt" class="mt-1 text-sm text-foreground-secondary">
      M-Pesa receipt <span class="font-mono font-semibold text-foreground">{{ receipt }}</span>
    </p>
    <p v-if="message" class="mt-3 text-sm text-foreground-muted">{{ message }}</p>
    <p v-if="nextSteps" class="mt-3 rounded-lg bg-surface-2 px-4 py-3 text-left text-sm text-foreground-secondary">
      <span class="font-semibold text-foreground">What happens next:</span> {{ nextSteps }}
    </p>
    <div class="mt-5 flex flex-wrap justify-center gap-3">
      <a
        v-if="downloadHref"
        :href="downloadHref"
        target="_blank"
        rel="noopener"
        class="rounded-md border border-accent-border-strong px-5 py-2.5 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent"
      >
        {{ downloadLabel }}
      </a>
      <button
        v-else
        type="button"
        :disabled="downloading"
        class="rounded-md border border-accent-border-strong px-5 py-2.5 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent disabled:opacity-60"
        @click="emit('download')"
      >
        {{ downloading ? 'Downloading...' : downloadLabel }}
      </button>
      <slot />
    </div>
  </div>
</template>
