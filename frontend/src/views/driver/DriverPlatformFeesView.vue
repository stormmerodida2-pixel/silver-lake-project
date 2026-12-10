<script setup>
// Driver portal > Platform Fees: a driver-partner paid directly by their customers sees and pays
// SilverLake's monthly fee invoices. See components/FeeInvoiceCard.vue.
import { onMounted, ref } from 'vue'

import apiClient from '../../api/client'
import FeeInvoiceCard from '../../components/FeeInvoiceCard.vue'

const invoices = ref([])
const loading = ref(true)
const error = ref('')

async function load() {
  loading.value = true
  try {
    const { data } = await apiClient.get('/driver/platform-fees/')
    invoices.value = data
  } catch {
    error.value = 'Could not load your platform fee invoices.'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="max-w-3xl">
    <h1 class="font-display text-2xl font-bold text-foreground">Platform Fees</h1>
    <p class="mt-1 text-sm text-foreground-muted">
      Customers who book your own car pay you directly. Each month SilverLake invoices its platform fee on your
      completed trips - pay it here with M-Pesa.
    </p>
    <p v-if="loading" class="mt-6 text-foreground-muted">Loading...</p>
    <p v-else-if="error" class="mt-6 text-danger">{{ error }}</p>
    <p v-else-if="!invoices.length" class="mt-6 text-foreground-subtle">No platform fee invoices yet.</p>
    <ul v-else class="mt-6 space-y-3">
      <FeeInvoiceCard
        v-for="invoice in invoices"
        :key="invoice.id"
        :invoice="invoice"
        mode="owner"
        endpoint-base="/driver/platform-fees"
        @updated="load"
      />
    </ul>
  </div>
</template>
