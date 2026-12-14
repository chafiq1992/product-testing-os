'use client'

import { createContext, useContext, useMemo } from 'react'

const API = process.env.NEXT_PUBLIC_API_BASE_URL || ''

export type WholesaleRequest = (path: string, init?: RequestInit) => Promise<Response>

type WholesaleApi = {
  provider: 'legacy' | 'sendo'
  request: WholesaleRequest
}

export const WholesaleApiContext = createContext<WholesaleApi>({
  provider: 'legacy',
  request: (path, init) => fetch(API + path, init),
})

export function useWholesaleApi() {
  const { provider, request } = useContext(WholesaleApiContext)

  return useMemo(() => {
    async function json(path: string, method = 'GET', body?: object) {
      const response = await request(path, {
        method,
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
      })
      const result = await response.json().catch(() => ({}))
      if (!response.ok) {
        const detail = result.detail || result
        const labels: Record<string, string> = {
          payment_status_mismatch: 'The amount does not match the selected payment status.',
          invalid_payment: 'Enter a valid amount within the order total.',
          order_cancelled: 'This order has been cancelled.',
        }
        throw new Error(labels[detail.error] || detail.message || detail.error ||
          (typeof detail === 'string' ? detail : 'HTTP ' + response.status))
      }
      return result
    }

    return {
      provider, request,
      get: json,
      post: (path: string, body: object) => json(path, 'POST', body),
      patch: (path: string, body: object) => json(path, 'PATCH', body),
    }
  }, [provider, request])
}

export function sendoWorkspacePath(path: string, sellerId: string) {
  const scoped = path.match(/^\/api\/wholesale\/vendors\/([^/]+)\/(.+)$/)
  if (scoped && decodeURIComponent(scoped[1]) === sellerId) return '/workspace/' + scoped[2]

  if (path === '/api/wholesale/upload-image') return '/workspace/upload-image'
  if (path === '/api/wholesale/analyze-image') return '/workspace/analyze-image'
  if (path === '/api/wholesale/generate-image') return '/workspace/generate-image'
  throw new Error('Outside the Sendo vendor workspace')
}

const pending = new Map<string, { fingerprint: string; id: string }>()

export async function checkoutFingerprint(body: object) {
  const bytes = new TextEncoder().encode(JSON.stringify(body))
  const digest = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
}

export function pendingOrderId(key: string, fingerprint: string) {
  let current = pending.get(key)
  try {
    const stored = JSON.parse(sessionStorage.getItem(key) || 'null')
    if (stored?.fingerprint === fingerprint && typeof stored.id === 'string') current = stored
  } catch { /* In-memory retries still work if tab storage is unavailable. */ }
  if (!current || current.fingerprint !== fingerprint) current = { fingerprint, id: crypto.randomUUID() }
  pending.set(key, current)
  try { sessionStorage.setItem(key, JSON.stringify(current)) } catch { /* See above. */ }
  return current.id
}

export function clearPendingOrder(key: string) {
  pending.delete(key)
  try { sessionStorage.removeItem(key) } catch { /* See above. */ }
}
