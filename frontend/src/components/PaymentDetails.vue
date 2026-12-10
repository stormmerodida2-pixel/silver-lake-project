<script setup>
// The "how to pay from the M-Pesa menu" box for one destination - the car owner's account when
// the booking pays them directly, otherwise SilverLake's. See utils/paymentDestination.js.
import { computed } from 'vue'

import { describeDestination } from '../utils/paymentDestination'

const props = defineProps({
  destination: { type: Object, required: true },
})

const info = computed(() => describeDestination(props.destination))
</script>

<template>
  <div v-if="info.notSetUp">
    <p class="font-semibold text-foreground">Payment details coming soon</p>
    <p class="mt-2">Payment details aren't set up yet - please contact SilverLake to pay.</p>
  </div>
  <div v-else>
    <p class="font-semibold text-foreground">{{ info.title }}</p>
    <p class="mt-2">{{ info.how }}</p>
    <p v-for="[label, value] in info.rows" :key="label" class="first-of-type:mt-2">
      {{ label }}: <span class="font-semibold text-foreground">{{ value }}</span>
    </p>
    <p v-if="info.accountName" class="text-xs text-foreground-subtle">Shows on M-Pesa as {{ info.accountName }}</p>
    <p v-if="destination.to_owner" class="mt-2 text-xs text-foreground-subtle">
      This car is owned by {{ info.payee }}, who is paid directly for this booking.
    </p>
  </div>
</template>
