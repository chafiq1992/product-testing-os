import axios from 'axios'

const base = process.env.NEXT_PUBLIC_API_BASE_URL || ''
export type ConfirmationImage = { id: string, url: string, kind: 'variant' | 'product', alt?: string | null, download_url?: string }
export type ConfirmationImageGallery = { images: ConfirmationImage[], product_title?: string | null, variant_title?: string | null, variant_id?: string | null }

function headers() {
  const token = typeof window !== 'undefined' ? localStorage.getItem('ptos_confirmation_token') : ''
  if(!token) throw new Error('Your session has expired. Please sign in again.')
  return {Authorization: `Bearer ${token}`}
}

export function confirmationImageError(error: unknown): string {
  if(axios.isAxiosError(error)) {
    if(error.response?.status === 401) return 'Your session has expired. Please sign in again.'
    const data = error.response?.data
    return data?.message || (typeof data?.detail === 'string' ? data.detail : '') || data?.error || error.message
  }
  return error instanceof Error ? error.message : 'The image could not be loaded. Please try again.'
}

function itemPath(orderId: string, lineItemId: string) {
  return `/api/confirmation/tools/orders/${encodeURIComponent(orderId)}/items/${encodeURIComponent(lineItemId)}/images`
}

export async function confirmationItemImages(store: string, orderId: string, lineItemId: string, signal?: AbortSignal): Promise<ConfirmationImageGallery> {
  const {data} = await axios.get(`${base}${itemPath(orderId, lineItemId)}`, {params: {store}, headers: headers(), signal})
  if(data.error || !data.data || !Array.isArray(data.data.images)) throw new Error(data.message || data.error || 'Product images are unavailable.')
  return data.data
}

export async function downloadConfirmationImage(store: string, orderId: string, lineItemId: string, imageId: string, signal?: AbortSignal): Promise<{blob: Blob, filename: string}> {
  try {
    const response = await axios.get(`${base}${itemPath(orderId, lineItemId)}/${encodeURIComponent(imageId)}/download`, {
      params: {store}, headers: headers(), responseType: 'blob', signal,
    })
    const disposition = String(response.headers['content-disposition'] || '')
    const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
    const plain = disposition.match(/filename="([^"]+)"/i)?.[1]
    let filename = plain || `product-${orderId}-${lineItemId}-${imageId}.jpg`
    if(encoded) { try { filename = decodeURIComponent(encoded) } catch {} }
    filename = filename.replace(/[\x00-\x1f/\\]/g, '_').slice(0, 180)
    return {blob: response.data as Blob, filename}
  } catch(error) {
    if(axios.isAxiosError(error) && error.response?.data instanceof Blob) {
      try {
        const data = JSON.parse(await error.response.data.text())
        throw new Error(data.message || data.error || 'The image could not be downloaded.')
      } catch(parsed) {
        if(parsed instanceof Error && !(parsed instanceof SyntaxError)) throw parsed
      }
    }
    throw error
  }
}
