"use client"

import {useEffect, useRef, useState} from 'react'
import {instagramRecoveryStatus, type InstagramRecovery} from '@/lib/api'

const phases: Record<string, string> = {
  idle: 'Waiting for eligible posts',
  processing: 'Processing a post',
  paused: 'Paused',
  retry_wait: 'Waiting to retry',
  published: 'Post published',
  reconciled: 'Publication confirmed',
  verifying: 'Checking for an existing publication',
  held: 'Post needs attention',
  waiting_media: 'Waiting for Instagram media',
  error: 'Worker reported an error',
}

type Props = {
  store: string, initial?: InstagramRecovery | null, dashboardCheckedAt: number,
  enabled?: boolean, livePublish?: boolean, onDeliveryChange: () => void,
}

function parseTime(value?: string | null) {
  const timestamp = value ? Date.parse(value) : NaN
  return Number.isFinite(timestamp) ? timestamp : null
}

export default function InstagramDelivery({store, initial, dashboardCheckedAt, enabled, livePublish, onDeliveryChange}: Props) {
  const [snapshot, setSnapshot] = useState<{marker: InstagramRecovery | null, at: number} | null>(null)
  const [failed, setFailed] = useState(false)
  const previousDelivery = useRef<string | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController()
    let loading = false
    async function check() {
      if (loading || document.hidden) return
      loading = true
      try {
        const response = await instagramRecoveryStatus(store, controller.signal)
        if (!controller.signal.aborted) {
          setSnapshot({marker: response.data, at: Date.now()})
          setFailed(false)
        }
      } catch {
        if (!controller.signal.aborted) setFailed(true)
      } finally {loading = false}
    }
    check()
    const timer = window.setInterval(check, 60000)
    document.addEventListener('visibilitychange', check)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [store])

  const useSnapshot = snapshot && (initial === undefined || snapshot.at >= dashboardCheckedAt)
  const marker = useSnapshot ? snapshot.marker : initial
  useEffect(() => {
    if (marker === undefined) return
    const delivery = JSON.stringify([marker?.last_post_id, marker?.phase, marker?.last_outcome])
    if (previousDelivery.current !== undefined && previousDelivery.current !== delivery) onDeliveryChange()
    previousDelivery.current = delivery
  }, [marker, onDeliveryChange])
  const at = useSnapshot ? snapshot.at : dashboardCheckedAt
  const lastTick = parseTime(marker?.last_tick_at)
  const nextSend = parseTime(marker?.next_publish_at)
  const overdue = lastTick !== null && at - lastTick > 15 * 60 * 1000
  const phase = marker?.phase || ''
  const status = marker === undefined ? (failed ? 'Status unavailable' : 'Checking worker…')
    : lastTick === null ? 'No worker check-in recorded'
    : phases[phase] || 'Check-in received'

  return <section aria-label="Automatic Instagram delivery" className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h2 className="font-bold text-slate-950">Automatic Instagram delivery</h2>
        <p className="mt-1 text-sm text-slate-600">The delivery worker checks approved posts missing an Instagram receipt.</p>
      </div>
      <div className="text-sm"><span className="text-slate-500">Last worker status</span>
        <span className="ml-2 font-semibold text-slate-900">{status}</span></div>
    </div>
    {enabled === false || livePublish === false ? <p className="mt-3 text-sm text-amber-800">{enabled === false ? 'Agency is off.' : 'Live publishing is off.'} Automatic delivery is paused for this store.</p> : null}
    {lastTick !== null && <dl className="mt-3 flex flex-wrap gap-x-8 gap-y-2 text-sm">
      <div><dt className="text-xs text-slate-500">Last check-in</dt><dd>{new Date(lastTick).toLocaleString()}</dd></div>
      {nextSend !== null && nextSend > at && <div><dt className="text-xs text-slate-500">Posting interval ends</dt><dd>{new Date(nextSend).toLocaleString()}</dd></div>}
      {marker?.last_outcome && <div><dt className="text-xs text-slate-500">Last outcome</dt><dd>{marker.last_outcome}</dd></div>}
    </dl>}
    {overdue && <p className="mt-2 text-sm text-amber-800">The latest check-in was over 15 minutes old at the last status refresh.</p>}
    {failed && marker !== undefined && <p className="mt-2 text-xs text-amber-800">Couldn’t refresh the worker status. Showing the last available update.</p>}
  </section>
}
