"use client"

import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowRight, Check, Package, RefreshCw, Search, X } from 'lucide-react'

type CostProduct = {
  id: string; title: string; handle: string; status: string; image: string | null; vendor: string
  variants: { id: string; title: string; sku: string; cost: number | null }[]
  has_missing_cost: boolean; missing_count: number; owner: '' | 'chafiq' | 'nour' | 'adil'
}
type Store = 'irrakids' | 'irranova'
type OwnerFilter = 'all' | 'chafiq' | 'nour' | 'adil' | 'unassigned'
const OWNER_VENDORS = [
  { owner: 'chafiq', name: 'Chafiq', code: 'CHF' },
  { owner: 'nour', name: 'Nour', code: 'NR' },
  { owner: 'adil', name: 'Adil', code: 'AD' },
] as const
const API = process.env.NEXT_PUBLIC_API_BASE_URL || ''

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'The request failed. Please try again.'
}

async function request(path: string, init?: RequestInit) {
  const response = await fetch(`${API}/api/product-costs/${path}`, { credentials: 'same-origin', ...init })
  const payload = await response.json().catch(() => ({}))
  if(!response.ok || payload.error) {
    const detail = payload.detail || payload.error || `Request failed (${response.status})`
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  if(!payload.data) throw new Error('The server returned no result. Please try again.')
  return payload.data
}

export default function ProductCostEditor({ initialStore }: { initialStore?: string }) {
  const [open, setOpen] = useState(false)
  return <>
    <button type="button" onClick={() => setOpen(true)} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-emerald-200 bg-white px-2.5 text-[13px] font-medium text-emerald-700 shadow-sm hover:bg-emerald-50">
      <Package className="h-4 w-4" /> Product costs
    </button>
    {open && <CostDialog initialStore={initialStore === 'irranova' ? 'irranova' : 'irrakids'} onClose={() => setOpen(false)} />}
  </>
}

function CostDialog({ initialStore, onClose }: { initialStore: Store; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const costInput = useRef<HTMLInputElement>(null)
  const sequence = useRef(0)
  const [store, setStore] = useState<Store>(initialStore)
  const [owner, setOwner] = useState<OwnerFilter>('all')
  const [products, setProducts] = useState<CostProduct[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [scanned, setScanned] = useState(0)
  const [search, setSearch] = useState('')
  const [skipped, setSkipped] = useState<string[]>([])
  const [cost, setCost] = useState('')
  const [vendor, setVendor] = useState('')
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [syncErrors, setSyncErrors] = useState<string[]>([])
  const [saved, setSaved] = useState(0)
  const busy = saving || syncing

  useEffect(() => {
    dialog.current?.showModal()
    return () => { ++sequence.current }
  }, [])

  async function load(reset = false) {
    const run = ++sequence.current
    const targetStore = store
    const targetOwner = owner
    setLoading(true)
    setError('')
    if(reset) { setProducts([]); setCursor(null); setScanned(0); setSkipped([]); setCost(''); setVendor('') }
    let after = reset ? null : cursor
    const found: CostProduct[] = []
    let count = 0
    try {
      // Keep looking past pages containing only complete products. Limit each
      // scan so large catalogs remain usable and can continue with Load more.
      for(let page = 0; page < 8; page++) {
        const params = new URLSearchParams({ store: targetStore, owner: targetOwner })
        if(after) params.set('after', after)
        const data = await request(`catalog?${params}`)
        if(run !== sequence.current) return
        const rows: CostProduct[] = data.products || []
        count += Number.isFinite(Number(data.scanned_count)) ? Number(data.scanned_count) : rows.length
        found.push(...rows.filter(product => product.has_missing_cost || product.missing_count > 0 || product.variants.some(variant => variant.cost == null || Number(variant.cost) <= 0)))
        after = data.next_cursor || null
        if(found.length || !after) break
      }
      if(run !== sequence.current) return
      setProducts(previous => {
        const unique = new Map((reset ? [] : previous).map(product => [product.id, product]))
        found.forEach(product => unique.set(product.id, product))
        return [...unique.values()]
      })
      setCursor(after)
      setScanned(previous => (reset ? 0 : previous) + count)
    } catch(err) {
      if(run === sequence.current) setError(errorMessage(err))
    } finally {
      if(run === sequence.current) setLoading(false)
    }
  }

  useEffect(() => {
    setSearch(''); setNotice(''); setSyncErrors([]); setSaved(0)
    void load(true)
    // Store and owner changes restart the backend-filtered catalog, including
    // subsequent pages, rather than filtering only products already loaded.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, owner])

  const queue = useMemo(() => {
    const query = search.trim().toLowerCase()
    return products.filter(product => !skipped.includes(product.id) && (!query || `${product.title} ${product.id} ${product.vendor} ${product.handle}`.toLowerCase().includes(query)))
  }, [products, skipped, search])
  const product = queue[0]
  const ownerDescription = owner === 'all' ? '' : ` for ${owner === 'unassigned' ? 'unassigned products' : OWNER_VENDORS.find(option => option.owner === owner)?.name}`
  useEffect(() => {
    setCost('')
    setVendor(product ? OWNER_VENDORS.find(option => option.owner === product.owner)?.code || product.vendor || '' : '')
    costInput.current?.focus()
  }, [product?.id, product?.owner, product?.vendor, store, owner])

  async function save() {
    const amount = Number(cost)
    if(!product || busy) return
    if(!cost.trim() || !Number.isFinite(amount) || amount <= 0) {
      setError('Enter a product cost greater than zero.'); costInput.current?.focus(); return
    }
    setSaving(true); setError(''); setNotice('')
    try {
      const data = await request('save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ store, product_id: product.id, product_cost: amount, missing_only: true, vendor: vendor.trim() || null }) })
      window.dispatchEvent(new CustomEvent('ptos-product-cost-updated', { detail: { store, product_id: product.id } }))
      setProducts(previous => previous.filter(item => item.id !== product.id))
      setSaved(previous => previous + 1)
      setNotice(`${product.title}: saved ${amount.toFixed(2)} MAD to Shopify (${data.updated_variants} variants). ${data.vendor_saved ? `Vendor saved: ${data.vendor}. ` : `Vendor kept: ${data.vendor || product.vendor || 'unchanged'}. `}${data.profit_cost_saved ? 'Profit Mode updated.' : 'Existing variant costs differ, so Profit Mode was kept unchanged.'}`)
      setCost('')
      setVendor('')
      if(queue.length === 1 && cursor) await load()
    } catch(err) { setError(errorMessage(err)) }
    finally { setSaving(false) }
  }

  async function sync() {
    setSyncing(true); setError(''); setNotice(''); setSyncErrors([])
    try {
      const data = await request('sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ store, dry_run: false, include_vendors: true }) })
      window.dispatchEvent(new CustomEvent('ptos-product-cost-updated', { detail: { store } }))
      const failures = (data.errors || []).map((item: { product_id: string; error: string }) => `${item.product_id}: ${item.error}`)
      const conflicts = (data.vendor_conflicts || []).map((item: unknown) => `Vendor conflict: ${typeof item === 'string' ? item : JSON.stringify(item)}`)
      setSyncErrors([...failures, ...conflicts])
      setNotice(`Profit costs and vendors synced: ${data.updated || 0} updated, ${data.unchanged || 0} unchanged, ${failures.length} failed. The latest saved cost and Ads Manager owner are used.`)
      await load(true)
    } catch(err) { setError(errorMessage(err)) }
    finally { setSyncing(false) }
  }

  return <dialog ref={dialog} aria-labelledby="product-costs-title" onCancel={event => { if(busy) event.preventDefault(); else onClose() }} onClose={onClose}
    className="m-auto max-h-[94dvh] w-[min(960px,96vw)] overflow-y-auto rounded-2xl border-0 bg-white p-0 text-slate-800 shadow-2xl backdrop:bg-slate-900/60">
    <div className="flex items-start justify-between gap-4 border-b border-slate-100 px-5 py-4">
      <div><h2 id="product-costs-title" className="text-lg font-bold">Product costs</h2><p className="mt-1 text-sm text-slate-500">Add missing Shopify costs, one product at a time.</p></div>
      <button type="button" onClick={onClose} disabled={busy} aria-label="Close product costs" className="rounded-lg p-2 hover:bg-slate-100 disabled:opacity-40"><X className="h-5 w-5" /></button>
    </div>
    <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 bg-slate-50 px-5 py-3">
      <label className="text-xs font-semibold text-slate-600">Store
        <select aria-label="Product cost store" value={store} onChange={event => setStore(event.target.value as Store)} disabled={busy} className="ml-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">
          <option value="irrakids">Irrakids</option><option value="irranova">Irranova</option>
        </select>
      </label>
      <label className="text-xs font-semibold text-slate-600">Owner
        <select aria-label="Product cost owner" value={owner} onChange={event => setOwner(event.target.value as OwnerFilter)} disabled={busy} className="ml-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm">
          <option value="all">All</option><option value="chafiq">Chafiq</option><option value="nour">Nour</option><option value="adil">Adil</option><option value="unassigned">Unassigned</option>
        </select>
      </label>
      <label className="flex min-w-48 flex-1 items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2"><Search className="h-4 w-4 text-slate-400" /><input aria-label="Search loaded products" value={search} onChange={event => setSearch(event.target.value)} disabled={busy} placeholder="Search loaded products…" className="w-full bg-transparent text-sm outline-none" /></label>
      <button type="button" onClick={() => void load(true)} disabled={busy || loading} aria-label="Refresh missing costs" className="rounded-lg border border-slate-200 bg-white p-2 disabled:opacity-40"><RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} /></button>
    </div>
    <div className="px-5 pt-3 text-xs text-slate-500" role="status" aria-live="polite">{loading ? `Checking Shopify products… ${scanned} checked` : `${queue.length} missing-cost products loaded · ${scanned} products checked · ${saved} saved this session`}</div>
    {notice && <p role="status" className="mx-5 mt-3 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{notice}</p>}
    {error && <p role="alert" className="mx-5 mt-3 break-words rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</p>}
    {syncErrors.length > 0 && <details open className="mx-5 mt-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800"><summary>{syncErrors.length} sync issues need review</summary><ul className="mt-2 list-disc space-y-1 pl-5">{syncErrors.map((item, index) => <li key={index} className="break-words">{item}</li>)}</ul></details>}
    {product ? <div className="grid gap-6 p-5 md:grid-cols-2">
      <div className="flex aspect-square items-center justify-center overflow-hidden rounded-xl border border-slate-100 bg-slate-50">
        {product.image ? <img src={product.image} alt={product.title} className="h-full w-full object-contain" /> : <div className="text-center text-slate-400"><Package className="mx-auto mb-2 h-14 w-14" />No product image</div>}
      </div>
      <div className="flex flex-col justify-center">
        <span className="mb-2 text-xs font-semibold uppercase tracking-wide text-emerald-700">{store} · {product.status}</span>
        <h3 className="text-xl font-bold leading-snug">{product.title}</h3>
        <p className="mt-2 text-sm text-slate-500">Product #{product.id}{product.vendor ? ` · Vendor: ${product.vendor}` : ''}</p>
        <p className="mt-1 text-sm text-slate-500">Owner: {OWNER_VENDORS.find(option => option.owner === product.owner)?.name || 'Unassigned'}</p>
        <p className="mt-3 text-sm text-slate-600">{product.missing_count} variants need a cost. Existing positive variant costs are kept.</p>
        <details className="mt-2 text-xs text-slate-500"><summary className="cursor-pointer">View variants</summary><ul className="mt-2 max-h-32 space-y-1 overflow-y-auto">{product.variants.map(variant => <li key={variant.id}>{variant.title}{variant.sku ? ` · ${variant.sku}` : ''} — {variant.cost == null || Number(variant.cost) <= 0 ? 'Missing cost' : `${Number(variant.cost).toFixed(2)} MAD`}</li>)}</ul></details>
        <form onSubmit={event => { event.preventDefault(); void save() }} className="mt-6">
          <label htmlFor="product-unit-cost" className="text-sm font-semibold">Cost per unit (MAD)</label>
          <input ref={costInput} id="product-unit-cost" type="number" inputMode="decimal" min="0.01" step="0.01" required value={cost} onChange={event => setCost(event.target.value)} disabled={busy} placeholder="0.00" className="mt-2 w-full rounded-xl border border-slate-300 px-4 py-3 text-2xl font-semibold outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100 disabled:opacity-60" />
          <label htmlFor="product-vendor" className="mt-4 block text-sm font-semibold">Vendor</label>
          <input id="product-vendor" type="text" list="product-vendor-options" maxLength={255} value={vendor} onChange={event => setVendor(event.target.value)} disabled={busy} placeholder="Leave blank to keep current vendor" className="mt-2 w-full rounded-xl border border-slate-300 px-4 py-2.5 text-base outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100 disabled:opacity-60" />
          <datalist id="product-vendor-options">{OWNER_VENDORS.map(option => <option key={option.code} value={option.code}>{option.name}</option>)}</datalist>
          <div className="mt-2 flex flex-wrap gap-2" aria-label="Vendor quick choices">
            {OWNER_VENDORS.map(option => <button key={option.code} type="button" disabled={busy} onClick={() => setVendor(option.code)} aria-pressed={vendor === option.code} className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium disabled:opacity-40 ${vendor === option.code ? 'border-emerald-300 bg-emerald-50 text-emerald-800' : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'}`}>{option.name} · {option.code}</button>)}
          </div>
          <p className="mt-2 text-xs text-slate-500">Choose an owner code or enter any vendor. Blank keeps the current Shopify vendor.</p>
          <p className="mt-2 text-xs text-slate-500">Saves missing Shopify costs. Profit Mode also updates when every variant has the same cost.</p>
          <div className="mt-5 flex gap-2">
            <button type="button" onClick={() => { setSkipped(previous => [...previous, product.id]); setError(''); if(queue.length === 1 && cursor) void load() }} disabled={busy || loading} className="rounded-xl border border-slate-200 px-4 py-3 text-sm font-semibold hover:bg-slate-50 disabled:opacity-40">Skip</button>
            <button type="submit" disabled={busy || loading || !cost.trim()} className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-3 font-semibold text-white hover:bg-emerald-700 disabled:opacity-50">{saving ? 'Saving…' : 'Save & next'}<ArrowRight className="h-4 w-4" /></button>
          </div>
        </form>
      </div>
    </div> : <div className="px-5 py-14 text-center">
      <Check className="mx-auto mb-3 h-10 w-10 text-emerald-500" />
      <p className="font-semibold">{loading ? `Looking for products with missing costs${ownerDescription}…` : search ? `No loaded products match this search${ownerDescription}.` : cursor ? `No missing costs${ownerDescription} in the pages checked so far.` : skipped.length ? `All loaded products${ownerDescription} are saved or skipped.` : `No missing product costs found${ownerDescription}.`}</p>
      {!loading && <p className="mt-2 text-sm text-slate-500">{cursor ? 'Load more to continue checking the Shopify catalog.' : 'You can refresh to check Shopify again.'}</p>}
    </div>}
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 bg-slate-50 px-5 py-4">
      <div className="flex flex-wrap gap-2">
        {cursor && <button type="button" onClick={() => void load()} disabled={busy || loading} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium disabled:opacity-40">{loading ? 'Loading…' : 'Load more products'}</button>}
        {skipped.length > 0 && <button type="button" onClick={() => setSkipped([])} disabled={busy} className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium disabled:opacity-40">Review {skipped.length} skipped</button>}
      </div>
      <button type="button" onClick={() => void sync()} disabled={busy || loading} className="inline-flex items-center gap-2 rounded-lg border border-emerald-200 bg-white px-3 py-2 text-sm font-semibold text-emerald-700 hover:bg-emerald-50 disabled:opacity-40"><RefreshCw className={`h-4 w-4 ${syncing ? 'animate-spin' : ''}`} />{syncing ? 'Syncing…' : 'Sync Profit costs & vendors'}</button>
    </div>
  </dialog>
}
