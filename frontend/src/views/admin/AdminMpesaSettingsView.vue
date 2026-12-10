<script setup>
// Admin > M-Pesa (Daraja): the platform superadmin enters the Safaricom Daraja keys and where
// prompted payments go (a bank's Paybill + account, e.g. Co-op 400200), tests them, then switches
// M-Pesa prompts on for invoices. Secrets are write-only: the API only says whether each is saved.
// See payments/daraja_views.py and payments.models.MpesaSettings.
import { computed, onMounted, reactive, ref } from 'vue'

import apiClient from '../../api/client'
import PhoneInput from '../../components/PhoneInput.vue'

const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const saved = ref(false)
const errors = ref({})
const state = ref(null)

const form = reactive({
  environment: 'sandbox',
  shortcode: '',
  consumer_key: '',
  consumer_secret: '',
  passkey: '',
  callback_url: '',
  pay_to_bank: true,
  paybill_number: '',
  account_number: '',
})

const testing = ref(false)
const testPhone = ref('')
const prompting = ref(false)
const promptMessage = ref('')
const promptError = ref('')
const toggling = ref(false)

function apply(data) {
  state.value = data
  Object.assign(form, {
    environment: data.environment,
    shortcode: data.shortcode,
    consumer_key: '',
    consumer_secret: '',
    passkey: '',
    callback_url: data.callback_url,
    pay_to_bank: data.pay_to_bank,
    paybill_number: data.paybill_number,
    account_number: data.account_number,
  })
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const { data } = await apiClient.get('/admin/mpesa-settings/')
    apply(data)
  } catch {
    loadError.value = 'Could not load the M-Pesa settings.'
  } finally {
    loading.value = false
  }
}

function firstError(err, fallback) {
  const data = err.response?.data
  if (data && typeof data === 'object' && !data.detail) return data
  return { detail: data?.detail || fallback }
}

async function save() {
  saving.value = true
  saved.value = false
  errors.value = {}
  try {
    const { data } = await apiClient.patch('/admin/mpesa-settings/', form)
    apply(data)
    saved.value = true
    setTimeout(() => (saved.value = false), 2500)
  } catch (err) {
    errors.value = firstError(err, 'Could not save these settings.')
  } finally {
    saving.value = false
  }
}

async function testConnection() {
  testing.value = true
  errors.value = {}
  try {
    const { data } = await apiClient.post('/admin/mpesa-settings/test-connection/')
    state.value = data
  } catch (err) {
    errors.value = firstError(err, 'Could not run the test.')
  } finally {
    testing.value = false
  }
}

async function sendTestPrompt() {
  prompting.value = true
  promptMessage.value = ''
  promptError.value = ''
  try {
    const { data } = await apiClient.post('/admin/mpesa-settings/test-prompt/', { phone_number: testPhone.value })
    promptMessage.value = data.detail
  } catch (err) {
    promptError.value = err.response?.data?.detail || 'Could not send the test prompt.'
  } finally {
    prompting.value = false
  }
}

async function setEnabled(value) {
  toggling.value = true
  errors.value = {}
  try {
    const { data } = await apiClient.patch('/admin/mpesa-settings/', { is_enabled: value })
    state.value = data
  } catch (err) {
    errors.value = firstError(err, 'Could not change this.')
  } finally {
    toggling.value = false
  }
}

const statusLine = computed(() => {
  const s = state.value
  if (!s) return ''
  if (s.prompts_live && s.active_source === 'admin') return 'M-Pesa prompts are ON, using the keys saved here.'
  if (s.prompts_live) return 'M-Pesa prompts are ON, using the server environment settings.'
  if (!s.is_enabled) return 'M-Pesa prompts are PAUSED. Clients pay from the M-Pesa menu.'
  if (s.is_complete) return 'Keys saved. Run Test connection: M-Pesa prompts start as soon as it passes.'
  return 'M-Pesa prompts start once the keys below are saved and pass Test connection. Until then clients pay from the M-Pesa menu.'
})

const inputClass =
  'mt-1 w-full rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none'

onMounted(load)
</script>

<template>
  <div>
    <h1 class="font-display text-2xl font-bold text-foreground">M-Pesa (Daraja)</h1>
    <p class="mt-1 max-w-2xl text-sm text-foreground-muted">
      Connect Safaricom Daraja so invoices can send an M-Pesa PIN prompt to the client's phone. Payments go straight
      into the Paybill and account below.
    </p>

    <p v-if="loading" class="mt-6 text-center text-foreground-muted">Loading...</p>
    <p v-else-if="loadError" class="mt-6 text-center text-danger">{{ loadError }}</p>

    <template v-else>
      <div
        class="mt-6 max-w-2xl rounded-xl border p-4 text-sm"
        :class="
          state.prompts_live
            ? 'border-emerald-500/40 bg-emerald-500/10 text-success'
            : 'border-border-subtle bg-surface text-foreground-secondary'
        "
        data-testid="mpesa-status"
      >
        <p class="font-semibold">{{ statusLine }}</p>
        <p v-if="state.last_tested_at" class="mt-1 text-xs">
          Last connection test {{ new Date(state.last_tested_at).toLocaleString() }}:
          <span :class="state.last_test_ok ? 'text-success' : 'text-danger'">
            {{ state.last_test_ok ? 'passed' : 'failed' }}
          </span>
          <span v-if="state.last_error"> · {{ state.last_error }}</span>
        </p>
        <p v-if="state.updated_by" class="mt-1 text-xs text-foreground-subtle">
          Last changed by {{ state.updated_by }} · {{ new Date(state.updated_at).toLocaleString() }}
        </p>
      </div>

      <p v-if="errors.detail" class="mt-4 max-w-2xl rounded-lg bg-red-500/10 px-4 py-3 text-sm text-danger">
        {{ errors.detail }}
      </p>

      <form class="mt-6 max-w-2xl space-y-6" @submit.prevent="save">
        <!-- Keys -->
        <section class="rounded-xl border border-border-subtle bg-surface p-6">
          <h2 class="font-semibold text-foreground">Daraja keys</h2>
          <p class="mt-1 text-xs text-foreground-subtle">
            From your app on developer.safaricom.co.ke. Saved keys are encrypted and never shown again; leave a key
            field empty to keep the saved one.
          </p>

          <div class="mt-4 grid gap-4 sm:grid-cols-2">
            <label class="block text-sm text-foreground-secondary">
              Environment
              <select v-model="form.environment" :class="inputClass">
                <option value="sandbox">Sandbox (testing)</option>
                <option value="production">Production (live money)</option>
              </select>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Business short code
              <input v-model="form.shortcode" inputmode="numeric" placeholder="e.g. 174379" :class="inputClass" />
              <span v-if="errors.shortcode" class="text-xs text-danger">{{ errors.shortcode }}</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Consumer key
              <input
                v-model="form.consumer_key"
                autocomplete="off"
                :placeholder="state.consumer_key_hint ? `Saved (${state.consumer_key_hint})` : 'Not set'"
                :class="inputClass"
              />
            </label>
            <label class="block text-sm text-foreground-secondary">
              Consumer secret
              <input
                v-model="form.consumer_secret"
                type="password"
                autocomplete="new-password"
                :placeholder="state.consumer_secret_set ? 'Saved' : 'Not set'"
                :class="inputClass"
              />
            </label>
            <label class="block text-sm text-foreground-secondary sm:col-span-2">
              Lipa na M-Pesa Online passkey
              <input
                v-model="form.passkey"
                type="password"
                autocomplete="new-password"
                :placeholder="state.passkey_set ? 'Saved' : 'Not set'"
                :class="inputClass"
              />
            </label>
            <label class="block text-sm text-foreground-secondary sm:col-span-2">
              Callback address
              <input
                v-model="form.callback_url"
                type="url"
                :placeholder="state.suggested_callback_url"
                :class="inputClass"
              />
              <span v-if="errors.callback_url" class="text-xs text-danger">{{ errors.callback_url }}</span>
              <span v-else class="text-xs text-foreground-subtle">
                Where Safaricom reports each payment. Usually
                <button
                  type="button"
                  class="font-semibold text-accent hover:text-accent-strong"
                  @click="form.callback_url = state.suggested_callback_url"
                >
                  {{ state.suggested_callback_url }}</button
                >. Must be public HTTPS in production.
              </span>
            </label>
          </div>
        </section>

        <!-- Destination -->
        <section class="rounded-xl border border-border-subtle bg-surface p-6">
          <h2 class="font-semibold text-foreground">Where payments go</h2>
          <label class="mt-3 flex items-start gap-2 text-sm text-foreground-secondary">
            <input v-model="form.pay_to_bank" type="checkbox" class="mt-0.5" />
            <span>
              Pay straight into a bank account through the bank's Paybill (recommended). The keys above only send the
              prompt; the money never lands on their short code.
            </span>
          </label>
          <div v-if="form.pay_to_bank" class="mt-4 grid gap-4 sm:grid-cols-2">
            <label class="block text-sm text-foreground-secondary">
              Bank Paybill number
              <input v-model="form.paybill_number" inputmode="numeric" placeholder="400200" :class="inputClass" />
              <span v-if="errors.paybill_number" class="text-xs text-danger">{{ errors.paybill_number }}</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Account number
              <input v-model="form.account_number" placeholder="01101465587001" :class="inputClass" />
              <span v-if="errors.account_number" class="text-xs text-danger">{{ errors.account_number }}</span>
            </label>
          </div>
          <p v-else class="mt-3 text-xs text-foreground-subtle">
            Payments go to the short code above ({{ form.shortcode || 'not set' }}).
          </p>
        </section>

        <button
          type="submit"
          :disabled="saving"
          class="rounded-md bg-accent-bg px-5 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
        >
          {{ saving ? 'Saving...' : saved ? 'Saved!' : 'Save settings' }}
        </button>
      </form>

      <!-- Test and switch on -->
      <section class="mt-6 max-w-2xl rounded-xl border border-border-subtle bg-surface p-6">
        <h2 class="font-semibold text-foreground">Test and switch on</h2>

        <div class="mt-4 flex flex-wrap items-center gap-3">
          <button
            :disabled="testing"
            class="rounded-md border border-accent-border-strong px-4 py-2 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent disabled:opacity-60"
            @click="testConnection"
          >
            {{ testing ? 'Testing...' : '1. Test connection' }}
          </button>
          <span class="text-xs text-foreground-subtle">Checks the keys with Safaricom. No money moves.</span>
        </div>

        <div class="mt-5">
          <p class="text-sm text-foreground-secondary">2. Send a KES 1 test prompt</p>
          <p class="text-xs text-foreground-subtle">
            Enter your own phone. Approve it with your PIN and check that KES 1 reaches the account above.
          </p>
          <div class="mt-2 flex flex-wrap gap-2">
            <div class="w-60"><PhoneInput v-model="testPhone" /></div>
            <button
              :disabled="prompting || !testPhone"
              class="rounded-md border border-accent-border-strong px-4 py-2 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent disabled:opacity-60"
              @click="sendTestPrompt"
            >
              {{ prompting ? 'Sending...' : 'Send KES 1 prompt' }}
            </button>
          </div>
          <p v-if="promptMessage" class="mt-2 text-sm text-success">{{ promptMessage }}</p>
          <p v-if="promptError" class="mt-2 text-sm text-danger">{{ promptError }}</p>
        </div>

        <div class="mt-5 border-t border-border-subtle pt-5">
          <p class="text-sm text-foreground-secondary">3. M-Pesa prompts for clients</p>
          <p class="text-xs text-foreground-subtle">
            On by default: clients get the prompt as soon as the keys pass Test connection. Pause it any time.
          </p>
          <p v-if="errors.is_enabled" class="mt-1 text-sm text-danger">{{ errors.is_enabled }}</p>
          <button
            v-if="!state.is_enabled"
            :disabled="toggling || !state.is_complete || !state.last_test_ok"
            class="mt-2 rounded-md bg-accent-bg px-4 py-2 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
            @click="setEnabled(true)"
          >
            {{ toggling ? 'Resuming...' : 'Resume M-Pesa prompts' }}
          </button>
          <button
            v-else
            :disabled="toggling"
            class="mt-2 rounded-md border border-danger-border px-4 py-2 text-sm font-semibold text-danger transition hover:bg-red-500 hover:text-foreground disabled:opacity-60"
            @click="setEnabled(false)"
          >
            {{ toggling ? 'Pausing...' : 'Pause M-Pesa prompts' }}
          </button>
          <p v-if="!state.is_complete" class="mt-1 text-xs text-foreground-subtle">Save every field above first.</p>
          <p v-else-if="!state.last_test_ok && !state.is_enabled" class="mt-1 text-xs text-foreground-subtle">
            Run Test connection successfully first.
          </p>
        </div>
      </section>
    </template>
  </div>
</template>
