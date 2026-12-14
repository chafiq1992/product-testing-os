"use client"

import { useEffect, useRef, useState } from 'react'
import { Plus, RefreshCw, Tag, Check, X } from 'lucide-react'
import ProductControlDialog from './ProductControlDialog'
import { addProductTag, removeProductTag, productControlError, productTagSuggestions, type ProductControlTarget, type ProductTagPage } from '@/lib/productControls'

export default function ProductTagsCell({ productId, tags, loading, resolveProduct, onUpdated }: {
  productId: string | null, tags?: string[], loading?: boolean,
  resolveProduct: (productId: string) => Promise<ProductControlTarget>,
  onUpdated: (target: ProductControlTarget) => void,
}) {
  const [open, setOpen] = useState(false)
  return <>
    <div className="flex min-w-[155px] max-w-[260px] flex-wrap items-center gap-1 py-0.5">
      {tags?.length ? tags.map(tag => <span key={tag} title={tag} className="max-w-full break-words rounded-md border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[11px] leading-4 text-slate-600">{tag}</span>)
        : <span className="text-[11px] text-slate-400">{loading ? 'Loading…' : tags ? 'No tags' : '—'}</span>}
      {productId && <button type="button" aria-label={`Add tag to product ${productId}`} title="Add a product tag" onClick={() => setOpen(true)}
        className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-slate-200 bg-white text-slate-500 hover:border-blue-300 hover:bg-blue-50 hover:text-blue-700 focus-visible:ring-2 focus-visible:ring-blue-500"><Plus className="h-3.5 w-3.5" /></button>}
    </div>
    {open && productId && <TagEditor productId={productId} resolveProduct={resolveProduct} onUpdated={onUpdated} onClose={() => setOpen(false)} />}
  </>
}

function TagEditor({ productId, resolveProduct, onUpdated, onClose }: {
  productId: string, resolveProduct: (productId: string) => Promise<ProductControlTarget>,
  onUpdated: (target: ProductControlTarget) => void, onClose: () => void,
}) {
  const [target, setTarget] = useState<ProductControlTarget | null>(null)
  const [input, setInput] = useState('')
  const [page, setPage] = useState<ProductTagPage | null>(null)
  const [resolving, setResolving] = useState(true)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [removing, setRemoving] = useState<string | null>(null)
  const [removalNotice, setRemovalNotice] = useState('')
  const [error, setError] = useState('')
  const [suggestionError, setSuggestionError] = useState('')
  const [retry, setRetry] = useState(0)
  const sequence = useRef(0)
  const tagInput = useRef<HTMLInputElement>(null)
  const busy = saving || removing !== null
  useEffect(() => {
    if(removalNotice && !removing) tagInput.current?.focus()
  }, [removing, removalNotice])
  useEffect(() => {
    let alive = true
    setResolving(true)
    void resolveProduct(productId).then(result => { if(alive) { setTarget(result); onUpdated(result) } })
      .catch(reason => { if(alive) setError(productControlError(reason)) })
      .finally(() => { if(alive) setResolving(false) })
    return () => { alive = false }
    // Resolve once per opening; table hydration must not restart the editor.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [productId])
  useEffect(() => {
    const request = ++sequence.current
    if(!target) return
    setLoading(true)
    setPage(null)
    setSuggestionError('')
    const timer = window.setTimeout(() => {
      void productTagSuggestions(target.store, input.trim()).then(result => { if(sequence.current === request) setPage(result) })
        .catch(reason => { if(sequence.current === request) setSuggestionError(productControlError(reason)) })
        .finally(() => { if(sequence.current === request) setLoading(false) })
    }, 200)
    return () => { window.clearTimeout(timer); sequence.current++ }
  }, [target?.store, input, retry])
  const tag = input.trim()
  const alreadyAdded = !!target?.tags.some(value => value.toLowerCase() === tag.toLowerCase())
  const knownTag = page?.tags.find(value => value.toLowerCase() === tag.toLowerCase())
  const valid = tag.length > 0 && tag.length <= 255 && !tag.includes(',') && !/[\r\n\t]/.test(tag)
  async function save() {
    if(!target || !valid || alreadyAdded || busy) return
    setSaving(true); setError(''); setRemovalNotice('')
    try { const result = await addProductTag(target, knownTag || tag); onUpdated(result); onClose() }
    catch(reason) { setError(productControlError(reason)) }
    finally { setSaving(false) }
  }
  async function remove(value: string) {
    if(!target || busy) return
    setRemoving(value); setError(''); setRemovalNotice('')
    try {
      const result = await removeProductTag(target, value)
      setTarget(result)
      onUpdated(result)
      setRemovalNotice(`Removed “${value}”.`)
    } catch(reason) { setError(productControlError(reason)) }
    finally { setRemoving(null) }
  }
  async function more() {
    if(!target || !page?.has_next_page || !page.end_cursor || loading) return
    const request = sequence.current
    setLoading(true); setSuggestionError('')
    try {
      const next = await productTagSuggestions(target.store, tag, page.end_cursor)
      if(sequence.current === request) setPage(previous => ({...next, tags: [...new Set([...(previous?.tags || []), ...next.tags])]}))
    } catch(reason) { if(sequence.current === request) setSuggestionError(productControlError(reason)) }
    finally { if(sequence.current === request) setLoading(false) }
  }
  return <ProductControlDialog title="Add product tag" busy={busy} onClose={onClose}>
    <p className="mb-3 text-xs text-slate-500">Product #{productId}{target ? ` · ${target.store}` : ''}</p>
    {target && <div className="mb-4" aria-label="Current product tags">
      <p className="mb-1.5 text-xs font-semibold">Current product tags</p>
      <div className="flex flex-wrap gap-1">{target.tags.length ? target.tags.map(value => <span key={value} className="inline-flex max-w-full items-center gap-1 rounded-md bg-slate-100 py-1 pl-2 pr-1 text-xs text-slate-600">
        <span className="min-w-0 break-words">{value}</span>
        <button type="button" onClick={() => void remove(value)} disabled={busy} aria-label={`Remove tag ${value}`} title={`Remove ${value} from this product`}
          className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-slate-400 hover:bg-rose-100 hover:text-rose-700 focus-visible:ring-2 focus-visible:ring-rose-400 disabled:opacity-50">
          {removing === value ? <RefreshCw className="h-3 w-3 animate-spin" /> : <X className="h-3 w-3" />}
        </button>
      </span>) : <span className="text-xs text-slate-400">No tags yet</span>}</div>
      {removing && <p role="status" className="mt-1.5 text-xs text-slate-500">Removing “{removing}”…</p>}
      {removalNotice && <p role="status" className="mt-1.5 text-xs text-emerald-700">{removalNotice}</p>}
    </div>}
    {resolving ? <p role="status" className="py-3 text-slate-500">Loading product tags…</p> : target && <form onSubmit={event => { event.preventDefault(); void save() }}>
      <label htmlFor={`product-tag-${productId}`} className="mb-1.5 block text-xs font-semibold">Search or create a tag</label>
      <input ref={tagInput} id={`product-tag-${productId}`} autoFocus value={input} onChange={event => setInput(event.target.value)} disabled={busy} maxLength={255}
        placeholder="Type a tag name…" className="w-full rounded-lg border border-slate-300 px-3 py-2 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100" />
      <div className="mt-3 max-h-52 overflow-y-auto rounded-lg border border-slate-200" aria-label="Suggested tags" aria-busy={loading}>
        <p className="px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400">Existing store tags</p>
        {page?.tags.map(value => {
          const added = target.tags.some(current => current.toLowerCase() === value.toLowerCase())
          return <button key={value} type="button" disabled={added || busy} onClick={() => setInput(value)} className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs hover:bg-blue-50 disabled:text-slate-400">
            <span className="flex items-center gap-2 break-all"><Tag className="h-3.5 w-3.5 shrink-0" />{value}</span>{added && <span className="flex shrink-0 items-center gap-1"><Check className="h-3 w-3" />Added</span>}
          </button>
        })}
        {loading && <p role="status" className="px-3 py-2 text-xs text-slate-500">Loading suggestions…</p>}
        {!loading && !suggestionError && page?.tags.length === 0 && <p className="px-3 py-2 text-xs text-slate-500">{tag ? 'No matching tags. Create this tag below.' : 'No existing tags. Type a name to create one.'}</p>}
        {page?.has_next_page && <button type="button" onClick={() => void more()} disabled={loading || busy} className="w-full border-t px-3 py-2 text-xs font-medium text-blue-700 disabled:opacity-50">Load more tags</button>}
      </div>
      {suggestionError && <div className="mt-2 text-xs text-amber-700" role="status">{suggestionError} <button type="button" onClick={() => setRetry(value => value + 1)} className="underline">Retry suggestions</button></div>}
      {alreadyAdded && <p className="mt-2 text-xs text-slate-500">This product already has that tag.</p>}
      {tag && !valid && <p className="mt-2 text-xs text-rose-700">Use one tag name without commas or line breaks.</p>}
      <div className="mt-5 flex justify-end gap-2">
        <button type="button" onClick={onClose} disabled={busy} className="rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium disabled:opacity-50">Cancel</button>
        <button type="submit" disabled={!valid || alreadyAdded || busy} className="flex items-center gap-2 rounded-lg bg-blue-600 px-3 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50">{saving && <RefreshCw className="h-3 w-3 animate-spin" />}{saving ? 'Adding…' : knownTag ? 'Add tag' : 'Create and add tag'}</button>
      </div>
    </form>}
    {error && <p role="alert" className="mt-3 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</p>}
  </ProductControlDialog>
}
