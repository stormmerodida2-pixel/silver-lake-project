<script setup>
// "Where you get paid" - a car owner's own account (payments.models.PayAccount). Used by a fleet
// partner's admin (Admin > Where You Get Paid), a platform admin editing any owner (Fleet
// Partners / Drivers pages) and a driver-partner (Driver portal > Where You Get Paid). Once it's
// set, NEW bookings on the owner's cars pay this account directly; SilverLake bills its platform
// fee monthly instead of collecting the money and paying the owner out.
import { computed, onMounted, reactive, ref, watch } from 'vue'

import apiClient from '../api/client'
import PhoneInput from './PhoneInput.vue'

const props = defineProps({
  endpoint: { type: String, required: true },
  canEdit: { type: Boolean, default: true },
})
const emit = defineEmits(['saved'])

const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const saved = ref(false)
const errors = ref({})
const current = ref(null)
const form = reactive({
  kind: '',
  paybill_number: '',
  account_number: '',
  bank_name: '',
  till_number: '',
  phone_number: '',
  account_name: '',
})

const HINTS = {
  bank: "Your bank's Paybill and your account number - e.g. Co-op 400200, Equity 247247, KCB 522522. Customers get an M-Pesa prompt and the money lands in your bank account.",
  paybill: 'Your own M-Pesa Paybill. Customers get an M-Pesa prompt.',
  till: 'Your M-Pesa Till (Buy Goods). Customers get an M-Pesa prompt.',
  phone:
    "A personal M-Pesa number. M-Pesa can't send prompts to these, so customers pay you from the M-Pesa menu (Send Money) instead.",
}

function apply(data) {
  current.value = data
  Object.assign(form, {
    kind: data.kind || 'bank',
    paybill_number: data.paybill_number,
    account_number: data.account_number,
    bank_name: data.bank_name,
    till_number: data.till_number,
    phone_number: data.phone_number,
    account_name: data.account_name,
  })
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const { data } = await apiClient.get(props.endpoint)
    apply(data)
  } catch (err) {
    loadError.value = err.response?.data?.detail || 'Could not load the payment details.'
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  saved.value = false
  errors.value = {}
  try {
    const { data } = await apiClient.put(props.endpoint, form)
    apply(data)
    saved.value = true
    emit('saved', data)
    setTimeout(() => (saved.value = false), 2500)
  } catch (err) {
    const data = err.response?.data
    errors.value = data && typeof data === 'object' ? data : { detail: 'Could not save these details.' }
  } finally {
    saving.value = false
  }
}

const usesPaybill = computed(() => form.kind === 'paybill' || form.kind === 'bank')
const inputClass =
  'mt-1 w-full rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none disabled:opacity-60'

watch(() => props.endpoint, load)
onMounted(load)
</script>

<template>
  <div>
    <p v-if="loading" class="text-sm text-foreground-muted">Loading...</p>
    <p v-else-if="loadError" class="text-sm text-danger">{{ loadError }}</p>

    <template v-else>
      <div
        class="rounded-lg border p-4 text-sm"
        :class="
          current.exists
            ? 'border-emerald-500/40 bg-emerald-500/10 text-success'
            : 'border-border-subtle bg-surface-2 text-foreground-secondary'
        "
        data-testid="pay-account-status"
      >
        <p v-if="current.exists" class="font-semibold">
          {{ current.owner_name }} is paid to: {{ current.description }}
        </p>
        <p v-else class="font-semibold">
          No account set yet - customers pay SilverLake, which pays {{ current.owner_name }} out after each trip.
        </p>
        <p class="mt-1 text-xs">
          Once set, new bookings on these cars pay this account directly, and SilverLake sends a monthly invoice for its
          platform fee. Bookings made before keep paying the way they started.
        </p>
        <p v-if="current.updated_by" class="mt-1 text-xs text-foreground-subtle">
          Last changed by {{ current.updated_by }} · {{ new Date(current.updated_at).toLocaleString() }}
        </p>
      </div>

      <p v-if="errors.detail" class="mt-4 rounded-lg bg-red-500/10 px-4 py-3 text-sm text-danger">
        {{ errors.detail }}
      </p>

      <form class="mt-5 space-y-4" @submit.prevent="save">
        <label class="block text-sm text-foreground-secondary">
          How do you want to be paid?
          <select v-model="form.kind" :disabled="!canEdit" :class="inputClass">
            <option v-for="choice in current.kind_choices" :key="choice.value" :value="choice.value">
              {{ choice.label }}
            </option>
          </select>
          <span class="mt-1 block text-xs text-foreground-subtle">{{ HINTS[form.kind] }}</span>
          <span v-if="errors.kind" class="text-xs text-danger">{{ errors.kind }}</span>
        </label>

        <div v-if="usesPaybill" class="grid gap-4 sm:grid-cols-2">
          <label v-if="form.kind === 'bank'" class="block text-sm text-foreground-secondary sm:col-span-2">
            Bank
            <input
              v-model="form.bank_name"
              :disabled="!canEdit"
              placeholder="e.g. Co-operative Bank"
              :class="inputClass"
            />
          </label>
          <label class="block text-sm text-foreground-secondary">
            {{ form.kind === 'bank' ? "Bank's Paybill number" : 'Paybill number' }}
            <input
              v-model="form.paybill_number"
              :disabled="!canEdit"
              inputmode="numeric"
              placeholder="e.g. 400200"
              :class="inputClass"
            />
            <span v-if="errors.paybill_number" class="text-xs text-danger">{{ errors.paybill_number }}</span>
          </label>
          <label class="block text-sm text-foreground-secondary">
            {{ form.kind === 'bank' ? 'Your account number' : 'Account number (optional)' }}
            <input v-model="form.account_number" :disabled="!canEdit" :class="inputClass" />
            <span v-if="errors.account_number" class="text-xs text-danger">{{ errors.account_number }}</span>
          </label>
        </div>

        <label v-if="form.kind === 'till'" class="block text-sm text-foreground-secondary">
          Till number
          <input v-model="form.till_number" :disabled="!canEdit" inputmode="numeric" :class="inputClass" />
          <span v-if="errors.till_number" class="text-xs text-danger">{{ errors.till_number }}</span>
        </label>

        <div v-if="form.kind === 'phone'" class="block text-sm text-foreground-secondary">
          M-Pesa number
          <div class="mt-1"><PhoneInput v-model="form.phone_number" /></div>
          <span v-if="errors.phone_number" class="text-xs text-danger">{{ errors.phone_number }}</span>
        </div>

        <label class="block text-sm text-foreground-secondary">
          Name customers see on M-Pesa (optional)
          <input
            v-model="form.account_name"
            :disabled="!canEdit"
            placeholder="e.g. Lakeside Fleet Ltd"
            :class="inputClass"
          />
          <span class="text-xs text-foreground-subtle">Helps customers check they're paying the right account.</span>
        </label>

        <button
          v-if="canEdit"
          type="submit"
          :disabled="saving"
          class="rounded-md bg-accent-bg px-5 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
        >
          {{ saving ? 'Saving...' : saved ? 'Saved!' : 'Save payment details' }}
        </button>
        <p v-else class="text-xs text-foreground-subtle">Only an admin can change where payments go.</p>
      </form>
    </template>
  </div>
</template>
