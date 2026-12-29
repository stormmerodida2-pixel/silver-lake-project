<script setup>
import { ref } from 'vue'

import SilverLakeWordmark from '../components/SilverLakeWordmark.vue'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const email = ref('')
const submitting = ref(false)
const submitted = ref(false)
const error = ref('')

async function submit() {
  submitting.value = true
  error.value = ''
  try {
    await auth.requestPasswordReset(email.value)
    submitted.value = true
  } catch {
    error.value = 'Something went wrong. Please try again.'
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
      <h1 class="mt-4 text-center font-display text-3xl font-bold text-foreground">Forgot Password</h1>

      <div v-if="submitted" class="mt-8 rounded-xl border border-border-subtle bg-surface p-6 text-center">
        <p class="text-sm text-foreground-muted">
          If {{ email }} is registered, we've sent a link to reset your password. Check your inbox.
        </p>
        <RouterLink to="/login" class="mt-4 inline-block font-semibold text-accent hover:text-accent-strong">
          Back to Log In
        </RouterLink>
      </div>

      <form v-else class="mt-8 space-y-4 rounded-xl border border-border-subtle bg-surface p-6" @submit.prevent="submit">
        <p class="text-sm text-foreground-muted">
          Enter the email you used to sign up and we'll send you a link to reset your password.
        </p>
        <div>
          <label class="mb-1 block text-sm text-foreground-muted">Email</label>
          <input
            v-model="email"
            type="email"
            required
            class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-foreground focus:border-accent-border focus:outline-none"
          />
        </div>
        <p v-if="error" class="text-sm text-danger">{{ error }}</p>
        <button
          type="submit"
          :disabled="submitting"
          class="w-full rounded-md bg-accent-bg px-4 py-2 font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
        >
          {{ submitting ? 'Sending...' : 'Send Reset Link' }}
        </button>
      </form>
    </div>
  </div>
</template>
