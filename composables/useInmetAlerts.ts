export type InmetAlert = {
  id: number
  when: string
  severity: string
  condition: string | null
  risks: string[]
  description: string | null
  instructions: string[] | null
  start: string | null
  end: string | null
  cities: string[]
  states: string | null
}
export type InmetAlerts = {
  generated_at: string
  source: { name: string; url: string; api?: string }
  municipalities: number
  active: InmetAlert[]
  upcoming: InmetAlert[]
  note?: string
}
// INMET severe-weather warnings that cover the observatory's municipalities, filtered by IBGE code in
// scripts/collect-alerts.mjs (daily Action). Only warnings whose list includes one of our codes are here.
export function useInmetAlerts() {
  const base = useRuntimeConfig().app.baseURL
  const { data } = useFetch<InmetAlerts | null>(`${base}data/alerts.json`, { server: false, default: () => null })
  const active = computed(() => data.value?.active ?? [])
  const upcoming = computed(() => data.value?.upcoming ?? [])
  return { data, active, upcoming }
}
