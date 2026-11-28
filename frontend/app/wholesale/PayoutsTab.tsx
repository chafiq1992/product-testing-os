'use client'

import { useEffect, useState } from 'react'
import { Loader2, Wallet } from 'lucide-react'
import { useWholesaleApi } from './vendorApi'

type Payout = { id: string; amount: string; currency: string; reference: string; paid_at: string; note?: string }
type Page = { items: Payout[]; has_more: boolean }

const labels = {
  en: {
    title: 'Payouts', help: 'View payments your merchant has recorded for your vendor account.',
    loading: 'Loading payouts…', empty: 'No payouts have been recorded yet.', error: 'Could not load payouts.',
    retry: 'Try again', previous: 'Previous', next: 'Next', date: 'Payment date', reference: 'Transfer reference',
    amount: 'Amount', note: 'Note',
  },
  ar: {
    title: 'الدفعات', help: 'اطّلع على الدفعات التي سجّلها التاجر لحسابك كمورّد.',
    loading: 'جارٍ تحميل الدفعات…', empty: 'لم تُسجّل أي دفعات بعد.', error: 'تعذّر تحميل الدفعات.',
    retry: 'حاول مرة أخرى', previous: 'السابق', next: 'التالي', date: 'تاريخ الدفع', reference: 'مرجع التحويل',
    amount: 'المبلغ', note: 'ملاحظة',
  },
}

export default function PayoutsTab({ vendorId, lang }: { vendorId: string; lang: 'ar' | 'en' }) {
  const { request } = useWholesaleApi()
  const [offset, setOffset] = useState(0)
  const [retry, setRetry] = useState(0)
  const [page, setPage] = useState<Page | null>(null)
  const [failed, setFailed] = useState(false)
  const copy = labels[lang]
  const locale = lang === 'ar' ? 'ar-MA' : 'en-GB'

  useEffect(() => {
    const controller = new AbortController()
    setPage(null)
    setFailed(false)
    request('/api/wholesale/vendors/' + encodeURIComponent(vendorId) + '/payouts?offset=' + offset, {
      signal: controller.signal,
    }).then(async response => {
      if (!response.ok) throw new Error('Payouts unavailable')
      const result = await response.json()
      if (!controller.signal.aborted) setPage(result.data)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [vendorId, request, offset, retry])

  return (
    <section className="mx-auto max-w-6xl space-y-5">
      <header>
        <h2 className="flex items-center gap-3 text-2xl font-bold text-slate-900"><Wallet className="text-blue-600" />{copy.title}</h2>
        <p className="mt-1 text-sm text-slate-600">{copy.help}</p>
      </header>
      {failed ? (
        <div role="alert" className="rounded-2xl border border-red-200 bg-white p-5 text-sm text-red-800">
          <p>{copy.error}</p>
          <button type="button" className="mt-2 font-semibold underline" onClick={() => setRetry(value => value + 1)}>{copy.retry}</button>
        </div>
      ) : !page ? (
        <p role="status" className="flex items-center gap-2 text-sm text-slate-600"><Loader2 className="animate-spin" size={18} />{copy.loading}</p>
      ) : page.items.length === 0 ? (
        <p className="rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600">{copy.empty}</p>
      ) : (
        <ul className="grid gap-3">
          {page.items.map(payout => (
            <li key={payout.id} className="grid gap-4 rounded-2xl border border-slate-200 bg-white p-4 sm:grid-cols-[1fr_1.5fr_1fr]">
              <div><p className="text-xs font-semibold text-slate-500">{copy.date}</p>
                <p className="font-semibold text-slate-900">{new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(new Date(payout.paid_at))}</p>
              </div>
              <div className="min-w-0"><p className="text-xs font-semibold text-slate-500">{copy.reference}</p>
                <p className="break-words font-semibold text-slate-900"><bdi>{payout.reference}</bdi></p>
              </div>
              <div><p className="text-xs font-semibold text-slate-500">{copy.amount}</p>
                <p className="font-bold text-emerald-800">{new Intl.NumberFormat(locale, { style: 'currency', currency: payout.currency }).format(Number(payout.amount))}</p>
              </div>
              {payout.note && <p className="text-sm text-slate-600 sm:col-span-3">{payout.note}</p>}
            </li>
          ))}
        </ul>
      )}
      {(offset > 0 || page?.has_more) && (
        <div className="flex gap-2">
          <button type="button" className="rounded-lg border bg-white px-4 py-2 text-sm font-semibold disabled:opacity-40"
            disabled={offset === 0 || (!page && !failed)} onClick={() => setOffset(value => Math.max(value - 25, 0))}>{copy.previous}</button>
          <button type="button" className="rounded-lg border bg-white px-4 py-2 text-sm font-semibold disabled:opacity-40"
            disabled={!page?.has_more} onClick={() => setOffset(value => value + 25)}>{copy.next}</button>
        </div>
      )}
    </section>
  )
}
