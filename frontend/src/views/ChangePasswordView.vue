<script setup>
import { reactive, ref } from 'vue'

import PasswordInput from '../components/PasswordInput.vue'
import SilverLakeWordmark from '../components/SilverLakeWordmark.vue'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()

const form = reactive({ oldPassword: '', newPassword: '', confirmPassword: '' })
const submitting = ref(false)
const error = ref('')
const success = ref(false)

async function submit() {
  error.value = ''
  success.value = false
  if (form.newPassword !== form.confirmPassword) {
    error.value = 'New passwords do not match.'
    return
  }
  submitting.value = true
  try {
    await auth.changePassword(form.oldPassword, form.newPassword)
    success.value = true
    form.oldPassword = ''
    form.newPassword = ''
    form.confirmPassword = ''
  } catch (err) {
    const data = err.response?.data
    error.value = data ? Object.values(data).flat().join(' ') : 'Could not change your password.'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="bg-page">
    <div class="mx-auto max-w-md px-4 py-16 sm:px-6">
      <RouterLink to="/" class="flex items-center justify-center gap-2">
        <SilverLakeWordmark size="lg" />
      </RouterLink>
      <h1 class="mt-4 text-center font-display text-3xl font-bold text-foreground">Change Password</h1>

      <form class="mt-8 space-y-4 rounded-xl border border-border-subtle bg-surface p-6" @submit.prevent="submit">
        <div>
          <label class="mb-1 block text-sm text-foreground-muted">Current password</label>
          <PasswordInput
            v-model="form.oldPassword"
            required
            input-class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-foreground focus:border-accent-border focus:outline-none"
          />
        </div>
        <div>
          <label class="mb-1 block text-sm text-foreground-muted">New password</label>
          <PasswordInput
            v-model="form.newPassword"
            required
            input-class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-foreground focus:border-accent-border focus:outline-none"
          />
        </div>
        <div>
          <label class="mb-1 block text-sm text-foreground-muted">Confirm new password</label>
          <PasswordInput
            v-model="form.confirmPassword"
            required
            input-class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-foreground focus:border-accent-border focus:outline-none"
          />
        </div>
        <p v-if="error" class="text-sm text-danger">{{ error }}</p>
        <p v-if="success" class="text-sm text-success">Password changed successfully.</p>
        <button
          type="submit"
          :disabled="submitting"
          class="w-full rounded-md bg-accent-bg px-4 py-2 font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
        >
          {{ submitting ? 'Saving...' : 'Change Password' }}
        </button>
      </form>
    </div>
  </div>
</template>
