<script setup>
// A driver-partner's own "Where you get paid" page. See components/PayAccountForm.vue.
import PayAccountForm from '../../components/PayAccountForm.vue'
</script>

<template>
  <div class="max-w-2xl">
    <h1 class="font-display text-2xl font-bold text-foreground">Where You Get Paid</h1>
    <p class="mt-1 text-sm text-foreground-muted">
      Customers who book your own car pay this account directly. SilverLake then sends you a monthly invoice for its
      platform fee.
    </p>
    <div class="mt-6 rounded-xl border border-border-subtle bg-surface p-6">
      <PayAccountForm endpoint="/driver/pay-account/" />
    </div>
  </div>
</template>
