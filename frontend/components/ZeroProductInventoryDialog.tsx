"use client"

import { useEffect, useState } from 'react'
import { AlertTriangle, RefreshCw } from 'lucide-react'
import ProductControlDialog from './ProductControlDialog'
import { productControlError, zeroProductOnHand, type ProductControlTarget } from '@/lib/productControls'

export default function ZeroProductInventoryDialog({ productId, resolveProduct, onUpdated, onClose }: {
  productId: string, resolveProduct: (productId: string) => Promise<ProductControlTarget>,
  onUpdated: (target: ProductControlTarget) => Promise<void>, onClose: () => void,
}) {
  const [target, setTarget] = useState<ProductControlTarget | null>(null)
  const [resolving, setResolving] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState(false)
  useEffect(() => {
    let alive = true
    void resolveProduct(productId).then(result => { if(alive) setTarget(result) })
      .catch(reason => { if(alive) setError(productControlError(reason)) })
      .finally(() => { if(alive) setResolving(false) })
    return () => { alive = false }
    // Resolve once per confirmation, independently of background table refreshes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [productId])
  async function confirm() {
    if(!target || saving || done) return
    setSaving(true); setError('')
    let updated = false
    try {
      await zeroProductOnHand(target)
      updated = true
      setDone(true)
      await onUpdated(target)
    } catch(reason) {
      setError(updated ? `On-hand inventory was set to 0. The table could not refresh: ${productControlError(reason)}` : productControlError(reason))
      if(!updated) { try { await onUpdated(target) } catch {} }
    } finally { setSaving(false) }
  }
  return <ProductControlDialog title={done ? 'Inventory updated' : 'Set on-hand inventory to 0?'} busy={saving} onClose={onClose}>
    <div className="mb-4 flex gap-3 rounded-xl border border-amber-200 bg-amber-50 p-3 text-amber-900">
      <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" />
      <div><p className="font-semibold">Product #{productId}{target ? ` · ${target.store}` : ''}</p>
        <p className="mt-1 text-xs leading-5">This will set on-hand inventory to <strong>0 for all variants at every stocked location</strong> for this product. The change is saved directly to Shopify.</p>
        <p className="mt-1 text-xs leading-5">Existing orders remain in place. Available quantities can differ from on-hand quantities when stock is committed or reserved.</p>
      </div>
    </div>
    {resolving && <p role="status" className="text-xs text-slate-500">Verifying the product and store…</p>}
    {done && <p role="status" className="mb-2 text-sm font-medium text-emerald-700">On-hand inventory is now 0.</p>}
    {error && <p role="alert" className="mb-3 rounded-lg bg-rose-50 p-3 text-xs text-rose-700">{error}</p>}
    <div className="mt-4 flex justify-end gap-2">
      <button type="button" data-dialog-initial onClick={onClose} disabled={saving} className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium disabled:opacity-50">{done ? 'Close' : 'Cancel'}</button>
      {!done && <button type="button" onClick={() => void confirm()} disabled={resolving || !target || saving}
        className="flex items-center gap-2 rounded-lg bg-rose-600 px-3 py-2 text-xs font-semibold text-white hover:bg-rose-700 disabled:opacity-50">{saving && <RefreshCw className="h-3 w-3 animate-spin" />}{saving ? 'Updating inventory…' : 'Confirm: set on-hand to 0'}</button>}
    </div>
  </ProductControlDialog>
}
