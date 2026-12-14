"use client"

import { useEffect, useRef, useState } from 'react'
import { Download, ImageIcon, RefreshCw } from 'lucide-react'
import ProductControlDialog from './ProductControlDialog'
import { confirmationImageError, confirmationItemImages, downloadConfirmationImage, type ConfirmationImageGallery } from '@/lib/confirmationImages'

export default function ConfirmationItemImages({orderId, lineItemId, store, title, variantTitle, onClose}: {
  orderId: string, lineItemId: string, store: string, title?: string | null, variantTitle?: string | null, onClose: () => void,
}) {
  const [gallery, setGallery] = useState<ConfirmationImageGallery | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState(0)
  const [retry, setRetry] = useState(0)
  const [broken, setBroken] = useState<string[]>([])
  const [downloading, setDownloading] = useState(false)
  const [notice, setNotice] = useState('')
  const downloadAbort = useRef<AbortController | null>(null)
  useEffect(() => {
    let alive = true
    const request = new AbortController()
    setLoading(true); setError(''); setGallery(null); setSelected(0); setBroken([]); setNotice('')
    void confirmationItemImages(store, orderId, lineItemId, request.signal)
      .then(result => { if(alive) setGallery(result) })
      .catch(reason => { if(alive) setError(confirmationImageError(reason)) })
      .finally(() => { if(alive) setLoading(false) })
    return () => { alive = false; request.abort() }
  }, [store, orderId, lineItemId, retry])
  useEffect(() => () => { downloadAbort.current?.abort() }, [])
  const image = gallery?.images[selected]
  const name = gallery?.product_title || title || 'Product'
  const variant = gallery?.variant_title || variantTitle
  async function download() {
    if(!image || downloading) return
    const controller = new AbortController()
    downloadAbort.current = controller
    setDownloading(true); setError(''); setNotice('')
    try {
      const result = await downloadConfirmationImage(store, orderId, lineItemId, image.id, controller.signal)
      const objectUrl = URL.createObjectURL(result.blob)
      const link = document.createElement('a')
      link.href = objectUrl; link.download = result.filename
      document.body.appendChild(link); link.click(); link.remove()
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
      setNotice('Image downloaded. You can attach it to your customer message.')
    } catch(reason) { if(!controller.signal.aborted) setError(confirmationImageError(reason)) }
    finally { if(!controller.signal.aborted) setDownloading(false); downloadAbort.current = null }
  }
  return <ProductControlDialog title="Product and variant images" busy={downloading} onClose={onClose}>
    <div className="mb-3">
      <p className="break-words font-semibold">{name}</p>
      {variant && variant.toLowerCase() !== 'default title' && <p className="mt-1 text-xs text-slate-500">Variant: {variant}</p>}
    </div>
    {loading && <p role="status" className="flex items-center gap-2 py-8 text-slate-500"><RefreshCw className="h-4 w-4 animate-spin" />Loading product images…</p>}
    {!loading && gallery?.images.length === 0 && <div className="rounded-xl border border-dashed p-8 text-center text-slate-500"><ImageIcon className="mx-auto mb-2 h-8 w-8 text-slate-300" /><p>No images are available for this item.</p></div>}
    {image && <>
      {!gallery?.images.some(photo => photo.kind === 'variant') && <p className="mb-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">This variant has no separate image. Showing the product’s photos.</p>}
      <div className="flex min-h-40 items-center justify-center overflow-hidden rounded-xl border bg-slate-50">
        {broken.includes(image.id) ? <p className="p-6 text-center text-xs text-slate-500">The preview could not load. Try another photo or download the image.</p>
          : <img src={image.url} alt={image.alt || `${name}${variant ? ` — ${variant}` : ''}`} className="max-h-[48vh] w-full object-contain"
              onError={() => setBroken(current => current.includes(image.id) ? current : [...current, image.id])} />}
      </div>
      <div className="mt-2 flex items-center justify-between gap-2 text-xs text-slate-500">
        <span>{image.kind === 'variant' ? 'Purchased variant photo' : 'Product photo'}</span>
        <span>{selected + 1} / {gallery?.images.length}</span>
      </div>
      {(gallery?.images.length || 0) > 1 && <div className="mt-3 flex gap-2 overflow-x-auto pb-1" aria-label="Choose a product image">
        {gallery?.images.map((photo, index) => <button key={photo.id} type="button" disabled={downloading} onClick={() => { setSelected(index); setError(''); setNotice('') }}
          aria-label={`${photo.kind === 'variant' ? 'Variant' : 'Product'} image ${index + 1}`} aria-pressed={selected === index}
          className={`h-16 w-16 shrink-0 overflow-hidden rounded-lg border-2 bg-slate-50 p-0.5 focus-visible:ring-2 focus-visible:ring-blue-500 disabled:opacity-50 ${selected === index ? 'border-blue-500' : 'border-slate-200'}`}>
          <img src={photo.url} alt={photo.alt || `Photo ${index + 1}`} className="h-full w-full rounded object-contain" />
        </button>)}
      </div>}
    </>}
    {error && <div role="alert" className="mt-3 rounded-lg bg-rose-50 p-3 text-xs text-rose-700">{error}{!gallery && <button type="button" onClick={() => setRetry(value => value + 1)} className="ml-2 font-semibold underline">Retry</button>}</div>}
    {notice && <p role="status" className="mt-3 text-xs text-emerald-700">{notice}</p>}
    <div className="mt-4 flex justify-end gap-2">
      <button type="button" onClick={onClose} disabled={downloading} className="rounded-lg border px-3 py-2 text-xs font-semibold disabled:opacity-50">Close</button>
      <button type="button" onClick={() => void download()} disabled={!image || downloading || loading}
        className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-3 py-2 text-xs font-semibold text-white hover:bg-black disabled:opacity-50">
        {downloading ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}{downloading ? 'Downloading…' : 'Download image'}
      </button>
    </div>
  </ProductControlDialog>
}
