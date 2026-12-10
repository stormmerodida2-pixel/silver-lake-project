<script setup>
// A fleet partner's own "Where you get paid" page (their org-admin edits it; their support staff
// can see it). See components/PayAccountForm.vue and payments/pay_account_views.py.
import PayAccountForm from '../../components/PayAccountForm.vue'
import { useAuthStore } from '../../stores/auth'

const auth = useAuthStore()
</script>

<template>
  <div class="max-w-2xl">
    <h1 class="font-display text-2xl font-bold text-foreground">Where You Get Paid</h1>
    <p class="mt-1 text-sm text-foreground-muted">
      Customers booking your cars pay this account directly. SilverLake then sends you a monthly invoice for its
      platform fee.
    </p>
    <div class="mt-6 rounded-xl border border-border-subtle bg-surface p-6">
      <PayAccountForm endpoint="/admin/pay-account/" :can-edit="!!auth.user?.is_superuser" />
    </div>
  </div>
</template>
