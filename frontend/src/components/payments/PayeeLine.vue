<script setup>
// "Paid to Equity Bank · Emmanuel Otieno" - who receives the money, shown right under the Pay
// button. Customers are rightly wary of paying the wrong account; naming the payee up front
// matches what M-Pesa shows on their phone. See utils/paymentDestination.js.
import { computed } from 'vue'

const props = defineProps({
  destination: { type: Object, required: true },
})

const text = computed(() => {
  const d = props.destination
  const who = d.to_owner ? d.owner_name || "the car's owner" : 'SilverLake Car Rentals'
  const where =
    d.kind === 'till'
      ? `Till ${d.till_number}`
      : d.kind === 'phone'
        ? 'M-Pesa'
        : d.bank_name || (d.paybill_number ? `Paybill ${d.paybill_number}` : '')
  return where ? `${where} · ${who}` : who
})
</script>

<template>
  <p class="mt-2 flex items-center justify-center gap-1.5 text-xs text-foreground-subtle" data-testid="payee-line">
    <svg class="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
      <path
        stroke-linecap="round"
        stroke-linejoin="round"
        d="M16.5 10.5V6.75a4.5 4.5 0 10-9 0v3.75m-.75 11.25h10.5a2.25 2.25 0 002.25-2.25v-6.75a2.25 2.25 0 00-2.25-2.25H6.75a2.25 2.25 0 00-2.25 2.25v6.75a2.25 2.25 0 002.25 2.25z"
      />
    </svg>
    Paid to {{ text }}
  </p>
</template>
