import axios from 'axios'

const base = process.env.NEXT_PUBLIC_API_BASE_URL || ''

export type OrderFilters = {
  search: string,
  order_status: 'open' | 'closed' | 'cancelled' | 'any',
  fulfillment_status: 'unfulfilled' | 'partial' | 'fulfilled' | 'any',
  hide_confirmed: boolean,
  tag_rules: Array<{mode: 'include' | 'exclude', tag: string}>,
  cod: {mode: 'off' | 'relative' | 'range', prefix: string, past_days: number, future_days: number, start: string, end: string, only_malformed: boolean},
}

export type ConfirmationOrder = {
  id: string,
  name?: string,
  created_at?: string,
  processed_at?: string,
  total_price?: string | number,
  currency?: string,
  financial_status?: string | null,
  fulfillment_status?: string | null,
  email?: string | null,
  phone?: string | null,
  customer?: {first_name?: string | null, last_name?: string | null, email?: string | null, phone?: string | null},
  shipping_address?: any,
  billing_address?: any,
  line_items?: Array<{id?: string, title?: string | null, variant_title?: string | null, quantity?: number | null, sku?: string | null, product_id?: string | number | null, variant_id?: string | number | null, price?: string | number | null, total_price?: string | number | null, image_url?: string | null}>,
  tags: string[],
  malformed_cod_tags?: string[],
  shopify_admin_url?: string,
  actions_available?: boolean,
}

export type OrderFilterView = {id: string, name: string, filters: OrderFilters, updated_at?: string}
export type ConfirmationOrderPage = {orders: ConfirmationOrder[], next_cursor: string | null, has_more: boolean, scanned: number, assignment_configured?: boolean, cod_range?: {start: string, end: string} | null}

export function defaultOrderFilters(): OrderFilters {
  return {search: '', order_status: 'open', fulfillment_status: 'unfulfilled', hide_confirmed: true, tag_rules: [],
    cod: {mode: 'off', prefix: 'cod', past_days: 10, future_days: 10, start: '', end: '', only_malformed: false}}
}

export function cloneOrderFilters(filters: OrderFilters): OrderFilters {
  return {...filters, tag_rules: filters.tag_rules.map(rule => ({...rule})), cod: {...filters.cod, start: filters.cod.start || '', end: filters.cod.end || ''}}
}

function headers() {
  const token = typeof window !== 'undefined' ? localStorage.getItem('ptos_confirmation_token') || '' : ''
  return token ? {Authorization: `Bearer ${token}`} : {}
}

export function confirmationToolsError(error: unknown): string {
  if(axios.isAxiosError(error)) {
    const body = error.response?.data
    if(error.response?.status === 422) return body?.message || 'Check the filter values and try again.'
    return body?.message || (typeof body?.error === 'string' ? body.error : '') || error.message || 'The request could not be completed.'
  }
  return error instanceof Error ? error.message : 'The request could not be completed.'
}

export function isConfirmationSessionError(error: unknown): boolean {
  return axios.isAxiosError(error) && (error.response?.status === 401 || error.response?.status === 403)
}

export function isConfirmationCursorError(error: unknown): boolean {
  return axios.isAxiosError(error) && error.response?.status === 409 && error.response?.data?.error === 'invalid_cursor'
}

export async function confirmationToolsOrders(store: string, filters: OrderFilters, cursor: string | null = null, signal?: AbortSignal): Promise<ConfirmationOrderPage> {
  const {data} = await axios.post(`${base}/api/confirmation/tools/orders`, {store, filters, cursor, limit: 50}, {headers: headers(), signal, timeout: 120000})
  if(data?.error || !data?.data || !Array.isArray(data.data.orders)) throw new Error(data?.message || data?.error || 'Orders could not be loaded.')
  return data.data
}

export async function confirmationToolsViews(store: string, signal?: AbortSignal): Promise<OrderFilterView[]> {
  const {data} = await axios.get(`${base}/api/confirmation/tools/views`, {params: {store}, headers: headers(), signal})
  if(data?.error || !Array.isArray(data?.data?.views)) throw new Error(data?.message || data?.error || 'Saved views could not be loaded.')
  return data.data.views
}

export async function confirmationToolsSaveView(store: string, name: string, filters: OrderFilters, id?: string): Promise<OrderFilterView> {
  const {data} = await axios.put(`${base}/api/confirmation/tools/views`, {store, name, filters, ...(id ? {id} : {})}, {headers: headers()})
  if(data?.error || !data?.data?.view) throw new Error(data?.message || data?.error || 'This view could not be saved.')
  return data.data.view
}

export async function confirmationToolsDeleteView(store: string, id: string): Promise<void> {
  const {data} = await axios.delete(`${base}/api/confirmation/tools/views/${encodeURIComponent(id)}`, {params: {store}, headers: headers()})
  if(data?.error || !data?.data?.deleted) throw new Error(data?.message || data?.error || 'This view could not be deleted.')
}
