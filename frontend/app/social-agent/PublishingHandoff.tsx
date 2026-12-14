"use client"

import {useEffect, useRef, useState} from 'react'
import {getSocialPostReview, updateSocialHandoff, type SocialAgentPost, type SocialPlatform} from '@/lib/api'

const destinations = {facebook: 'Facebook', instagram: 'Instagram'} as const
const channels: SocialPlatform[] = ['facebook', 'instagram']
const button = 'rounded-xl border px-3 py-2 text-sm font-semibold disabled:opacity-50'
const instagramPhases: Record<string, string> = {
  preparing: 'Preparing image', waiting_media: 'Instagram is processing the image',
  submitting: 'Submitting to Instagram', verifying: 'Checking for an existing publication',
  retry_wait: 'Waiting for automatic retry', held: 'Needs attention',
}

export function canHandoff(post: SocialAgentPost) {
  if (post.status === 'publishing') {
    return !!post.updated_at && Date.now() - Date.parse(post.updated_at) >= 60 * 60 * 1000
  }
  return ['approved', 'preview_ready', 'partial', 'publish_failed', 'manual_publishing'].includes(post.status)
}

export function DeliveryStatus({post}: {post: SocialAgentPost}) {
  return <dl className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs">{channels.map(platform => {
    const receipt = post.platforms?.[platform]
    const url = receipt?.permalink || post.metrics?.[platform]?.permalink
    const background = platform === 'instagram' && !receipt?.id && post.status !== 'manual_publishing'
      && receipt?.managed_by === 'instagram_worker'
    const retry = background && receipt.next_retry_at ? Date.parse(receipt.next_retry_at) : NaN
    const label = receipt?.id ? (receipt.source === 'manual' ? 'Recorded manually' : 'Published')
      : background && instagramPhases[receipt.phase] ? instagramPhases[receipt.phase]
      : receipt?.verification_required ? 'Check on Meta' : post.error?.platform_errors?.[platform] ? 'Delivery failed' : 'Awaiting delivery'
    return <div key={platform} className="flex items-baseline gap-1.5">
      <dt className="font-semibold text-slate-800">{destinations[platform]}</dt>
      <dd className={receipt?.id ? 'text-emerald-700' : 'text-amber-800'}>
        {receipt?.id && typeof url === 'string' && url.startsWith('https://')
          ? <a href={url} target="_blank" rel="noreferrer" className="underline" aria-label={`Open published ${destinations[platform]} post`}>{label}</a>
          : <span title={receipt?.id ? String(receipt.id) : undefined}>{label}</span>}
        {background && <div className="mt-0.5 space-y-0.5 font-normal text-slate-600">
          {Number.isInteger(receipt.attempts) && receipt.attempts > 0 && <div>Attempts · {receipt.attempts}</div>}
          {Number.isFinite(retry) && <div>Next check · {new Date(retry).toLocaleString()}</div>}
          {typeof receipt.reason === 'string' && receipt.reason && <div>{receipt.reason}</div>}
        </div>}
      </dd>
    </div>
  })}</dl>
}

type Props = {
  store: string, postId: string, page?: {id?: string, name?: string}, username?: string,
  onClose: () => void, onChanged: () => void,
}

export default function PublishingHandoff({store, postId, page, username, onClose, onChanged}: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const captionField = useRef<HTMLTextAreaElement>(null)
  const [post, setPost] = useState<SocialAgentPost | null>(null)
  const [links, setLinks] = useState({facebook: '', instagram: ''})
  const [busy, setBusy] = useState('Loading post…')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [needsRefresh, setNeedsRefresh] = useState(false)
  function describe(problem: any) {
    return String(problem?.response?.data?.detail || problem?.message || problem)
  }
  async function readPost() {
    const response = await getSocialPostReview(store, postId)
    if (!response.data || response.error) throw new Error(response.error || 'Post unavailable')
    return response.data
  }
  useEffect(() => {
    let active = true
    dialog.current?.showModal()
    readPost().then(result => {if (active) setPost(result)})
      .catch(problem => {if (active) setError(describe(problem))})
      .finally(() => {if (active) setBusy('')})
    return () => {active = false}
  }, [store, postId])

  async function refresh() {
    setBusy('Checking saved delivery status…')
    try {
      setPost(await readPost())
      setNeedsRefresh(false)
      setError('')
    } catch (problem) {setError(describe(problem))}
    finally {setBusy('')}
  }
  async function update(action: Parameters<typeof updateSocialHandoff>[2], message: string) {
    if (!post || busy || needsRefresh) return
    setBusy('Saving…')
    setNotice('')
    setError('')
    try {
      const response = await updateSocialHandoff(store, post, action)
      if (!response.data || response.error) throw new Error(response.error || 'The server returned no updated post.')
      setPost(response.data)
      setNotice(message)
      onChanged()
    } catch (problem) {
      setError(describe(problem))
      try {setPost(await readPost()); onChanged()}
      catch {setNeedsRefresh(true)}
    } finally {setBusy('')}
  }
  const held = post?.status === 'manual_publishing'
  const pending = channels.filter(platform => !post?.platforms?.[platform]?.id)
  const image = post?.assets?.find(asset => asset.selected)?.shopify?.url
  const caption = post?.publish_caption || ''
  const suiteUrl = page?.id ? `https://business.facebook.com/latest/home?asset_id=${encodeURIComponent(page.id)}` : 'https://business.facebook.com/'
  async function copyCaption() {
    try {await navigator.clipboard.writeText(caption); setNotice('Caption copied.')}
    catch {captionField.current?.select(); setNotice('Caption selected. Use your browser’s Copy command.')}
  }
  async function downloadImage() {
    setBusy('Downloading image…')
    setError('')
    try {
      const response = await fetch(image, {credentials: 'omit'})
      if (!response.ok) throw new Error()
      const blob = await response.blob()
      if (!blob.type.startsWith('image/')) throw new Error()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${store}-${postId}.${blob.type.split('/')[1].replace('jpeg', 'jpg')}`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 60000)
    } catch {setError('Use Open image, then save the approved image from your browser.')}
    finally {setBusy('')}
  }
  return <dialog ref={dialog} aria-labelledby="handoff-title" onCancel={event => {if (busy) event.preventDefault(); else onClose()}}
    className="fixed inset-0 m-auto max-h-[90vh] w-[min(780px,95vw)] overflow-y-auto rounded-2xl bg-white p-5 text-slate-800 shadow-2xl backdrop:bg-slate-950/60">
    <div className="flex items-start justify-between gap-4">
      <div><h2 id="handoff-title" className="text-lg font-bold">Publish with Meta Business Suite</h2>
        <p className="mt-1 text-sm">{store}{page?.name && ` · ${page.name}`}{username && ` · @${username}`}</p></div>
      <button type="button" className={button} disabled={!!busy} onClick={onClose}>Close</button>
    </div>
    {post && <><h3 className="mt-5 font-semibold">{post.product?.title}</h3><DeliveryStatus post={post}/></>}
    {busy && <p role="status" className="mt-3 text-sm">{busy}</p>}
    {notice && <p role="status" className="mt-3 rounded-lg bg-blue-50 p-3 text-sm">{notice}</p>}
    {error && <p role="alert" className="mt-3 rounded-lg bg-amber-50 p-3 text-sm">{error}</p>}
    {(needsRefresh || !post) && !busy && <button className={button} onClick={refresh}>Refresh delivery status</button>}
    {post && !held && canHandoff(post) && !needsRefresh && <div className="mt-5 space-y-3">
      <p className="text-sm">Reserve this post to pause API retries while you finish its outstanding destinations in Business Suite. Check each account for an existing post first.</p>
      <button className={button} disabled={!!busy} onClick={() => update({kind: 'handoff'}, 'Post reserved for manual publishing.')}>Reserve for Business Suite</button>
    </div>}
    {held && !needsRefresh && <div className="mt-5 space-y-4">
      <p className="rounded-xl bg-amber-50 p-3 text-sm">Automatic delivery is paused for this post, including after you close this window. Check the live feed for {pending.map(platform => destinations[platform]).join(' and ')}. If the post exists, record its link below. Otherwise publish the approved image and caption to that destination.</p>
      {image && caption && <><div className="grid items-start gap-4 sm:grid-cols-[150px_1fr]">
        <img src={image} alt="Approved post image" className="max-h-48 w-full rounded-lg object-contain"/>
        <div><label htmlFor="handoff-caption" className="text-sm font-semibold">Caption to publish</label>
          <textarea id="handoff-caption" ref={captionField} dir="auto" value={caption} readOnly rows={5} className="mt-1 w-full rounded-lg border p-2 text-sm"/>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <button className={button} onClick={copyCaption}>Copy caption</button>
            <button className={button} disabled={!!busy} onClick={downloadImage}>Download image</button>
            <a href={image} target="_blank" rel="noreferrer" className="text-sm underline">Open image</a>
          </div></div>
      </div><a href={suiteUrl} target="_blank" rel="noreferrer" className="inline-block rounded-xl bg-slate-950 px-4 py-2 text-sm font-semibold text-white">Open Meta Business Suite</a></>}
      {(!image || !caption) && <p role="alert" className="text-sm text-amber-800">The approved image or caption is unavailable. Refresh delivery status before publishing.</p>}
      {pending.map(platform => <form key={platform} className="space-y-2 rounded-xl border p-3" onSubmit={event => {
        event.preventDefault()
        if (window.confirm(`Confirm you opened this live ${destinations[platform]} post and verified its image, caption and account for ${store}?`)) {
          update({kind: 'handoff-receipt', platform, permalink: links[platform].trim()}, `${destinations[platform]} publication recorded.`)
        }
      }}>
        <label className="text-sm font-semibold" htmlFor={`receipt-${platform}`}>Live {destinations[platform]} post link</label>
        <input type="url" required id={`receipt-${platform}`} disabled={!!busy} value={links[platform]} onChange={event => setLinks({...links, [platform]: event.target.value})} className="block w-full rounded-lg border p-2 text-sm"/>
        <button className={button} disabled={!!busy || !links[platform].trim()}>Record {destinations[platform]} post</button>
      </form>)}
      <div className="flex flex-wrap items-center gap-3">
        <button className={button} disabled={!!busy} onClick={refresh}>Refresh delivery status</button>
        <button className={button} disabled={!!busy} onClick={() => {
          if (window.confirm(`Have you checked ${pending.map(platform => destinations[platform]).join(' and ')} and confirmed that none of the outstanding destinations has a live or scheduled copy? Returning to the API allows it to publish there.`)) {
            update({kind: 'handoff-release'}, 'Outstanding destinations returned to API publishing.')
          }
        }}>Return outstanding destinations to API</button>
      </div>
    </div>}
    {post && !held && !canHandoff(post) && <p className="mt-4 text-sm">Current post status · {post.status.replaceAll('_', ' ')}</p>}
  </dialog>
}
