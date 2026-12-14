import axios from 'axios'

const base = process.env.NEXT_PUBLIC_API_BASE_URL || ''

export type ProductControlTarget = { product_id: string, store: string, tags: string[] }
export type ProductTagPage = { tags: string[], has_next_page: boolean, end_cursor: string | null, store: string }

export function productControlError(error: unknown): string {
  if(axios.isAxiosError(error)) {
    const body = error.response?.data
    const detail = body?.details
    const progress = detail && typeof detail.updated_levels === 'number' && detail.updated_levels > 0
      ? ` ${detail.updated_levels} inventory levels were updated. Refresh inventory before trying again.` : ''
    return `${body?.message || (typeof body?.detail === 'string' ? body.detail : '') || body?.error || error.message}${progress}`
  }
  return error instanceof Error ? error.message : 'The update could not be completed. Please try again.'
}

export async function productTagSuggestions(store: string, query: string, after?: string | null): Promise<ProductTagPage> {
  let cursor = after || undefined
  const seen = new Set<string>()
  while(true) {
    const {data} = await axios.get(`${base}/api/shopify/product-controls/tags`, { params: {store, query, after: cursor} })
    if(!data?.data || data.error) throw new Error(data.message || data.error || 'Tags could not be loaded.')
    const page = data.data as ProductTagPage
    if(page.tags.length || !page.has_next_page) return page
    // Search beyond pages without matches so later store tags remain discoverable.
    if(!page.end_cursor || seen.has(page.end_cursor)) throw new Error('Tag suggestions could not continue. Please retry.')
    seen.add(page.end_cursor)
    cursor = page.end_cursor
  }
}

export async function addProductTag(target: ProductControlTarget, tag: string): Promise<ProductControlTarget> {
  const {data} = await axios.post(`${base}/api/shopify/product-controls/tags`, {store: target.store, product_id: target.product_id, tag})
  if(!data?.data || data.error) throw new Error(data.message || data.error || 'The tag could not be added.')
  return data.data
}

export async function zeroProductOnHand(target: ProductControlTarget) {
  const {data} = await axios.post(`${base}/api/shopify/product-controls/inventory-zero`, {
    store: target.store, product_id: target.product_id, confirmed: true,
  })
  if(!data?.data || data.error) throw new Error(data.message || data.error || 'Inventory could not be updated.')
  return data.data as {product_id: string, store: string, updated_levels: number, total_levels: number, already_zero_levels: number}
}

export async function removeProductTag(target: ProductControlTarget, tag: string): Promise<ProductControlTarget> {
  const {data} = await axios.post(`${base}/api/shopify/product-controls/tags/remove`, {store: target.store, product_id: target.product_id, tag})
  if(!data?.data || data.error) throw new Error(data.message || data.error || 'The tag could not be removed.')
  return data.data
}
