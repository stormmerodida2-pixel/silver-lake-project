<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import apiClient from '../api/client'
import { useCatalogStore } from '../stores/catalog'
import VehicleCard from '../components/VehicleCard.vue'
import { formatDateRange } from '../utils/format'

const catalog = useCatalogStore()
const route = useRoute()
const router = useRouter()
const activeCategory = ref('all')
const todayString = new Date().toISOString().split('T')[0]

const categories = computed(() => [
  { value: 'all', label: 'All' },
  ...catalog.categories.map((c) => ({ value: c.slug, label: c.name })),
])

// ── Date-first search ────────────────────────────────────────────────────
// Filters the listing down to vehicles actually free for the whole requested range, instead
// of a customer discovering a conflict only after picking a vehicle and filling out the whole
// booking form. `null` here (not just empty dates) distinguishes "no search run yet" from "ran
// a search and nothing was available".
const dateFilter = reactive({
  start_date: typeof route.query.start_date === 'string' ? route.query.start_date : '',
  end_date: typeof route.query.end_date === 'string' ? route.query.end_date : '',
})
const dateFilteredVehicles = ref(null)
const dateFilterLoading = ref(false)
const dateFilterError = ref('')
const isDateFilterActive = computed(() => dateFilteredVehicles.value !== null)

async function checkAvailability() {
  if (!dateFilter.start_date || !dateFilter.end_date) return
  dateFilterLoading.value = true
  dateFilterError.value = ''
  try {
    const { data } = await apiClient.get('/vehicles/', { params: dateFilter })
    dateFilteredVehicles.value = data.results ?? data
    // Keeps the URL shareable/bookmarkable, and is what lets a vehicle's detail-page CTA
    // carry these dates forward into the booking form instead of the customer re-typing them.
    // Merges into the current query rather than replacing it outright, so an active search/sort
    // (see their own watchers below) survives running a date search.
    router.replace({ query: { ...route.query, start_date: dateFilter.start_date, end_date: dateFilter.end_date } })
  } catch {
    dateFilterError.value = 'Could not check availability for those dates.'
  } finally {
    dateFilterLoading.value = false
  }
}

function clearDateFilter() {
  dateFilter.start_date = ''
  dateFilter.end_date = ''
  dateFilteredVehicles.value = null
  dateFilterError.value = ''
  const query = { ...route.query }
  delete query.start_date
  delete query.end_date
  router.replace({ query })
}

// ── Self-drive / with a driver ───────────────────────────────────────────
// Set from the home page search (?service=) or the toggle below; '' shows every car.
const serviceOptions = [
  { value: '', label: 'Any' },
  { value: 'self_drive', label: 'Self-drive' },
  { value: 'with_driver', label: 'With a driver' },
]
const service = ref(serviceOptions.some((o) => o.value === route.query.service) ? route.query.service : '')
// The nav bar's Cars / With a driver links change ?service= while this page is already open.
watch(
  () => route.query.service,
  (value) => {
    const next = serviceOptions.some((o) => o.value === value) ? value : ''
    if (next !== service.value) service.value = next
  },
)
watch(service, (value) => {
  const query = { ...route.query }
  if (value) query.service = value
  else delete query.service
  router.replace({ query })
})

const baseVehicles = computed(() => dateFilteredVehicles.value ?? catalog.vehicles)
const serviceFilteredVehicles = computed(() => {
  if (service.value === 'self_drive') return baseVehicles.value.filter((v) => v.allow_self_drive)
  if (service.value === 'with_driver') return baseVehicles.value.filter((v) => v.allow_with_driver)
  return baseVehicles.value
})
const categoryFilteredVehicles = computed(() => {
  if (activeCategory.value === 'all') return serviceFilteredVehicles.value
  return serviceFilteredVehicles.value.filter((v) => v.category === activeCategory.value)
})

// ── Keyword search ───────────────────────────────────────────────────────
// Client-side over the already-fetched/filtered list, same as category filtering above - the
// fleet is small enough that a server round-trip per keystroke would only add latency.
const searchQuery = ref(typeof route.query.q === 'string' ? route.query.q : '')
const searchedVehicles = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return categoryFilteredVehicles.value
  return categoryFilteredVehicles.value.filter((v) =>
    [v.name, v.tagline, v.category_name].some((field) => field?.toLowerCase().includes(q)),
  )
})

// ── Sort ──────────────────────────────────────────────────────────────────
const sortOptions = [
  { value: 'featured', label: 'Featured' },
  { value: 'price_asc', label: 'Price: Low to High' },
  { value: 'price_desc', label: 'Price: High to Low' },
  { value: 'popular', label: 'Most Popular' },
]
const sortBy = ref(sortOptions.some((o) => o.value === route.query.sort) ? route.query.sort : 'featured')
const filteredVehicles = computed(() => {
  const vehicles = searchedVehicles.value
  if (sortBy.value === 'price_asc') {
    return [...vehicles].sort((a, b) => Number(a.price_per_day) - Number(b.price_per_day))
  }
  if (sortBy.value === 'price_desc') {
    return [...vehicles].sort((a, b) => Number(b.price_per_day) - Number(a.price_per_day))
  }
  if (sortBy.value === 'popular') {
    return [...vehicles].sort((a, b) => (b.trips_completed || 0) - (a.trips_completed || 0))
  }
  return vehicles
})

// Keeps the search/sort choice shareable/bookmarkable, same reasoning as the date filter's own
// router.replace above - merges into whatever's already in the query (e.g. start_date/end_date
// from a date search) rather than overwriting it. Debounced for the search box so typing doesn't
// rewrite the URL on every keystroke; sort fires immediately since it's a single discrete choice.
let searchSyncTimer = null
watch(searchQuery, (value) => {
  clearTimeout(searchSyncTimer)
  searchSyncTimer = setTimeout(() => {
    const query = { ...route.query }
    if (value.trim()) query.q = value.trim()
    else delete query.q
    router.replace({ query })
  }, 400)
})

watch(sortBy, (value) => {
  const query = { ...route.query }
  if (value !== 'featured') query.sort = value
  else delete query.sort
  router.replace({ query })
})

onMounted(() => {
  catalog.fetchVehicles()
  catalog.fetchCategories()
  if (dateFilter.start_date && dateFilter.end_date) checkAvailability()
})
</script>

<template>
  <div class="bg-page">
    <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
      <p class="text-center text-sm font-semibold uppercase tracking-widest text-accent">Select Your Car</p>
      <h1 class="mt-2 text-center font-display text-3xl font-bold text-foreground">Our Fleet</h1>
      <p class="mt-2 text-center text-foreground-muted">Comfort for every need, available with a driver or self drive.</p>

      <div
        class="mx-auto mt-8 flex max-w-2xl flex-wrap items-end justify-center gap-3 rounded-2xl border border-border-subtle bg-surface p-4"
      >
        <div>
          <label class="mb-1 block text-xs font-medium text-foreground-muted">Pickup date</label>
          <input
            v-model="dateFilter.start_date"
            type="date"
            :min="todayString"
            class="rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm text-foreground [color-scheme:dark] focus:border-accent-border focus:outline-none"
          />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium text-foreground-muted">Return date</label>
          <input
            v-model="dateFilter.end_date"
            type="date"
            :min="dateFilter.start_date || todayString"
            class="rounded-lg border border-border bg-surface-2 px-3 py-2 text-sm text-foreground [color-scheme:dark] focus:border-accent-border focus:outline-none"
          />
        </div>
        <button
          type="button"
          :disabled="!dateFilter.start_date || !dateFilter.end_date || dateFilterLoading"
          class="rounded-full bg-accent-bg px-5 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:cursor-not-allowed disabled:opacity-50"
          @click="checkAvailability"
        >
          {{ dateFilterLoading ? 'Checking...' : 'Check Availability' }}
        </button>
        <button
          v-if="isDateFilterActive"
          type="button"
          class="rounded-full px-3 py-2.5 text-sm font-semibold text-foreground-muted transition hover:text-foreground"
          @click="clearDateFilter"
        >
          Clear
        </button>
      </div>
      <p v-if="dateFilterError" class="mt-3 text-center text-sm text-danger">{{ dateFilterError }}</p>
      <p v-else-if="isDateFilterActive" class="mt-3 text-center text-sm text-foreground-muted">
        Showing vehicles available {{ formatDateRange(dateFilter.start_date, dateFilter.end_date) }}.
      </p>

      <div role="group" aria-label="Trip type" class="mt-6 flex flex-wrap justify-center gap-2">
        <button
          v-for="option in serviceOptions"
          :key="option.value"
          type="button"
          class="rounded-full border px-4 py-2 text-sm font-semibold transition"
          :class="
            service === option.value
              ? 'border-accent-border bg-accent-bg/15 text-accent-strong'
              : 'border-border text-foreground-secondary hover:bg-surface-2'
          "
          :aria-pressed="service === option.value"
          @click="service = option.value"
        >
          {{ option.label }}
        </button>
      </div>

      <div class="mt-4 flex flex-wrap justify-center gap-2">
        <button
          v-for="cat in categories"
          :key="cat.value"
          class="rounded-full px-5 py-2 text-sm font-semibold transition"
          :class="
            activeCategory === cat.value
              ? 'bg-accent-bg text-on-accent shadow-lg shadow-gold-500/20'
              : 'bg-surface text-foreground-secondary hover:bg-surface-2'
          "
          @click="activeCategory = cat.value"
        >
          {{ cat.label }}
        </button>
      </div>

      <div class="mx-auto mt-6 flex max-w-2xl flex-wrap items-center justify-center gap-3">
        <div class="relative flex-1 min-w-[220px]">
          <svg
            class="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-foreground-subtle"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            viewBox="0 0 24 24"
          >
            <circle cx="11" cy="11" r="7" stroke-linecap="round" stroke-linejoin="round" />
            <path stroke-linecap="round" stroke-linejoin="round" d="M20 20l-3.5-3.5" />
          </svg>
          <input
            v-model="searchQuery"
            type="search"
            placeholder="Search by name, e.g. 'Prado'"
            class="w-full rounded-full border border-border bg-surface py-2.5 pl-9 pr-4 text-sm text-foreground placeholder:text-foreground-subtle focus:border-accent-border focus:outline-none"
          />
        </div>
        <select
          v-model="sortBy"
          class="rounded-full border border-border bg-surface px-4 py-2.5 text-sm font-semibold text-foreground-secondary focus:border-accent-border focus:outline-none"
        >
          <option v-for="option in sortOptions" :key="option.value" :value="option.value">
            Sort: {{ option.label }}
          </option>
        </select>
      </div>

      <div v-if="catalog.loading.vehicles" class="mt-10 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
        <div v-for="n in 6" :key="n" class="h-80 animate-pulse rounded-3xl border border-border-subtle bg-surface" />
      </div>
      <div v-else class="mt-10 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
        <VehicleCard
          v-for="vehicle in filteredVehicles"
          :key="vehicle.id"
          v-reveal
          :vehicle="vehicle"
          :start-date="dateFilter.start_date"
          :end-date="dateFilter.end_date"
          :available="isDateFilterActive"
          :service="service"
        />
      </div>

      <p v-if="!catalog.loading.vehicles && !filteredVehicles.length" class="mt-10 text-center text-foreground-muted">
        {{
          searchQuery.trim()
            ? `No vehicles match "${searchQuery.trim()}".`
            : isDateFilterActive
              ? service
                ? 'No vehicles of that trip type are available for those dates.'
                : 'No vehicles are available for those dates.'
              : 'No vehicles in this category yet.'
        }}
      </p>
    </div>
  </div>
</template>
