"use client"

import {useEffect, useMemo, useState} from 'react'
import {Bookmark, ChevronDown, Filter, Plus, Save, Search, Trash2, X} from 'lucide-react'
import {cloneOrderFilters, defaultOrderFilters, type OrderFilters, type OrderFilterView} from '@/lib/confirmationTools'

function validIsoDate(value: string) {
  if(!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
  const parsed = new Date(`${value}T00:00:00Z`)
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value
}

function displayDate(value: string) {
  const [year, month, day] = value.split('-')
  return day && month && year ? `${day}/${month}/${year.slice(-2)}` : value
}

function relativeDates(past: number, future: number) {
  const parts = new Intl.DateTimeFormat('en', {timeZone: 'Africa/Casablanca', year: 'numeric', month: '2-digit', day: '2-digit'}).formatToParts(new Date())
  const part = (type: string) => Number(parts.find(value => value.type === type)?.value)
  const day = Date.UTC(part('year'), part('month') - 1, part('day'))
  return {start: new Date(day - past * 86400000).toISOString().slice(0, 10), end: new Date(day + future * 86400000).toISOString().slice(0, 10)}
}

export function validateOrderFilters(filters: OrderFilters): string {
  if(filters.search.length > 200) return 'Search must be 200 characters or fewer.'
  if(filters.tag_rules.some(rule => !rule.tag.trim() || rule.tag.trim().length > 255 || /[,\r\n]/.test(rule.tag))) return 'Enter one complete tag per rule, or remove the empty rule.'
  if(!filters.cod.prefix.trim() || filters.cod.prefix.trim().length > 32) return 'Enter a COD tag prefix of 1–32 characters.'
  if(filters.cod.mode === 'relative' && (![filters.cod.past_days, filters.cod.future_days].every(value => Number.isInteger(value) && value >= 0 && value <= 3660))) return 'Use whole numbers from 0 to 3,660 days for the COD date window.'
  if(filters.cod.mode === 'range' && (!validIsoDate(filters.cod.start) || !validIsoDate(filters.cod.end) || filters.cod.start > filters.cod.end)) return 'Choose a valid COD start date and an end date on or after it.'
  return ''
}

function normalizedFilters(filters: OrderFilters): OrderFilters {
  return {...cloneOrderFilters(filters), search: filters.search.trim(), tag_rules: filters.tag_rules.map(rule => ({...rule, tag: rule.tag.trim()})), cod: {...filters.cod, prefix: filters.cod.prefix.trim()}}
}

export default function ConfirmationOrderFilters({applied, views, viewsLoading, busy, onApply, onSave, onDelete, onReloadViews}: {
  applied: OrderFilters,
  views: OrderFilterView[],
  viewsLoading: boolean,
  busy: boolean,
  onApply: (filters: OrderFilters) => void,
  onSave: (name: string, filters: OrderFilters, id?: string) => Promise<OrderFilterView | null>,
  onDelete: (id: string) => Promise<boolean>,
  onReloadViews: () => void,
}) {
  const [draft, setDraft] = useState(() => cloneOrderFilters(applied))
  const [expanded, setExpanded] = useState(false)
  const [selectedView, setSelectedView] = useState('')
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const appliedKey = JSON.stringify(applied)
  useEffect(() => { setDraft(cloneOrderFilters(applied)); setError('') }, [appliedKey])
  useEffect(() => { if(selectedView && !views.some(view => view.id === selectedView)) setSelectedView('') }, [views, selectedView])
  const changed = JSON.stringify(normalizedFilters(draft)) !== JSON.stringify(applied)
  const range = useMemo(() => {
    if(draft.cod.mode === 'relative' && [draft.cod.past_days, draft.cod.future_days].every(value => Number.isInteger(value) && value >= 0 && value <= 3660)) return relativeDates(draft.cod.past_days, draft.cod.future_days)
    if(draft.cod.mode === 'range' && validIsoDate(draft.cod.start) && validIsoDate(draft.cod.end)) return {start: draft.cod.start, end: draft.cod.end}
    return null
  }, [draft.cod])

  function codChange(change: Partial<OrderFilters['cod']>) {
    setDraft(previous => {
      const cod = {...previous.cod, ...change}
      return {...previous, cod, hide_confirmed: cod.mode !== 'off' || cod.only_malformed ? false : previous.hide_confirmed}
    })
  }
  function apply() {
    const issue = validateOrderFilters(draft)
    if(issue) { setError(issue); setExpanded(true); return }
    setError(''); onApply(normalizedFilters(draft))
  }
  async function save(update: boolean) {
    const issue = validateOrderFilters(draft)
    if(issue) { setError(issue); return }
    if(!name.trim()) { setError('Give this saved view a name.'); return }
    const view = await onSave(name.trim(), normalizedFilters(draft), update ? selectedView : undefined)
    if(view) { setSelectedView(view.id); setName(view.name); setError('') }
  }
  const field = 'w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-50'
  return <section aria-label="Order search and filters" className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
    <div className="flex flex-wrap items-center gap-2">
      <form onSubmit={event => {event.preventDefault(); apply()}} className="flex min-w-[240px] flex-1 items-center gap-2">
        <div className="relative min-w-0 flex-1"><Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
          <input value={draft.search} onChange={event => setDraft(previous => ({...previous, search: event.target.value}))} maxLength={200}
            aria-label="Search orders" placeholder="Search order number or email" className={`${field} pl-9`} />
        </div>
        <button type="submit" disabled={busy} className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50">Search / apply</button>
      </form>
      <button type="button" onClick={() => setExpanded(value => !value)} aria-expanded={expanded} className="inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-sm font-semibold hover:bg-slate-50"><Filter className="h-4 w-4" />Filters & saved views<ChevronDown className={`h-4 w-4 ${expanded ? 'rotate-180' : ''}`} /></button>
      <button type="button" onClick={() => {const filters = defaultOrderFilters(); setDraft(filters); setSelectedView(''); setName(''); setError(''); onApply(filters)}} disabled={busy}
        className="rounded-lg border px-3 py-2 text-sm font-medium hover:bg-slate-50 disabled:opacity-50">Default queue</button>
    </div>
    {changed && <p className="mt-2 text-xs font-medium text-amber-700">Filter changes are ready. Apply them to update the order list.</p>}
    {expanded && <div className="mt-4 space-y-4 border-t pt-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <label className="text-xs font-semibold text-slate-600">Order status<select value={draft.order_status} onChange={event => setDraft(previous => ({...previous, order_status: event.target.value as OrderFilters['order_status']}))} className={`${field} mt-1`}>
          <option value="open">Open — excludes cancelled</option><option value="closed">Closed</option><option value="cancelled">Cancelled</option><option value="any">Any status</option>
        </select></label>
        <label className="text-xs font-semibold text-slate-600">Fulfillment<select value={draft.fulfillment_status} onChange={event => setDraft(previous => ({...previous, fulfillment_status: event.target.value as OrderFilters['fulfillment_status']}))} className={`${field} mt-1`}>
          <option value="unfulfilled">Unfulfilled</option><option value="partial">Partially fulfilled</option><option value="fulfilled">Fulfilled</option><option value="any">Any fulfillment</option>
        </select></label>
        <label className="flex items-center gap-2 self-end rounded-lg border bg-slate-50 px-3 py-2 text-xs text-slate-600"><input type="checkbox" checked={draft.hide_confirmed} disabled={draft.cod.mode !== 'off' || draft.cod.only_malformed}
          onChange={event => setDraft(previous => ({...previous, hide_confirmed: event.target.checked}))} />Hide confirmed COD-tagged orders</label>
      </div>
      <div className="rounded-lg border border-slate-200 p-3">
        <div className="mb-2 flex items-center justify-between gap-2"><div><h3 className="text-sm font-semibold">Tag rules</h3><p className="text-xs text-slate-500">All rules must match. Use a separate rule for each exact tag.</p></div>
          <button type="button" onClick={() => setDraft(previous => ({...previous, tag_rules: [...previous.tag_rules, {mode: 'exclude', tag: ''}]}))} disabled={draft.tag_rules.length >= 20} className="inline-flex shrink-0 items-center gap-1 rounded-lg border px-2 py-1.5 text-xs font-semibold hover:bg-slate-50 disabled:opacity-50"><Plus className="h-3.5 w-3.5" />Add rule</button>
        </div>
        {!draft.tag_rules.length && <p className="text-xs text-slate-400">No exact-tag rules.</p>}
        <div className="space-y-2">{draft.tag_rules.map((rule, index) => <div key={index} className="flex flex-wrap items-center gap-2">
          <select aria-label={`Tag rule ${index + 1} condition`} value={rule.mode} onChange={event => setDraft(previous => ({...previous, tag_rules: previous.tag_rules.map((value, i) => i === index ? {...value, mode: event.target.value as 'include' | 'exclude'} : value)}))} className="rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm"><option value="include">Tagged with</option><option value="exclude">Not tagged with</option></select>
          <input aria-label={`Tag rule ${index + 1} tag`} value={rule.tag} maxLength={255} placeholder="e.g. cod 24/10/26" onChange={event => setDraft(previous => ({...previous, tag_rules: previous.tag_rules.map((value, i) => i === index ? {...value, tag: event.target.value} : value)}))} className={`${field} min-w-[170px] flex-1`} />
          <button type="button" aria-label={`Remove tag rule ${index + 1}`} onClick={() => setDraft(previous => ({...previous, tag_rules: previous.tag_rules.filter((_, i) => i !== index)}))} className="rounded-lg p-2 text-slate-400 hover:bg-rose-50 hover:text-rose-700"><X className="h-4 w-4" /></button>
        </div>)}</div>
      </div>
      <div className="rounded-lg border border-blue-100 bg-blue-50/40 p-3">
        <h3 className="text-sm font-semibold">COD date tags</h3>
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          <label className="text-xs font-semibold text-slate-600">Tag prefix<input value={draft.cod.prefix} maxLength={32} onChange={event => codChange({prefix: event.target.value})} placeholder="cod" className={`${field} mt-1`} /></label>
          <label className="text-xs font-semibold text-slate-600">Exclude orders tagged within<select value={draft.cod.mode} onChange={event => codChange({mode: event.target.value as OrderFilters['cod']['mode']})} className={`${field} mt-1`}>
            <option value="off">No date exclusion</option><option value="relative">Days around today</option><option value="range">Custom date range</option>
          </select></label>
          {draft.cod.mode === 'relative' && <>
            <label className="text-xs font-semibold text-slate-600">Days in the past<input type="number" min={0} max={3660} value={Number.isFinite(draft.cod.past_days) ? draft.cod.past_days : ''} onChange={event => codChange({past_days: event.target.value === '' ? NaN : Number(event.target.value)})} className={`${field} mt-1`} /></label>
            <label className="text-xs font-semibold text-slate-600">Days in the future<input type="number" min={0} max={3660} value={Number.isFinite(draft.cod.future_days) ? draft.cod.future_days : ''} onChange={event => codChange({future_days: event.target.value === '' ? NaN : Number(event.target.value)})} className={`${field} mt-1`} /></label>
          </>}
          {draft.cod.mode === 'range' && <>
            <label className="text-xs font-semibold text-slate-600">COD range start<input type="date" value={draft.cod.start} onChange={event => codChange({start: event.target.value})} className={`${field} mt-1`} /></label>
            <label className="text-xs font-semibold text-slate-600">COD range end<input type="date" value={draft.cod.end} onChange={event => codChange({end: event.target.value})} className={`${field} mt-1`} /></label>
          </>}
        </div>
        {range && <p className="mt-2 text-xs font-medium text-blue-800">Exclude valid {draft.cod.prefix || 'cod'} dates from {displayDate(range.start)} to {displayDate(range.end)}, inclusive.</p>}
        {draft.cod.mode === 'relative' && <p className="mt-1 text-xs text-slate-500">Uses today in Africa/Casablanca. Saved relative views recalculate their dates each time they run.</p>}
        <label className="mt-3 flex items-center gap-2 text-sm font-medium"><input type="checkbox" checked={draft.cod.only_malformed} onChange={event => codChange({only_malformed: event.target.checked})} />Only orders with malformed COD tags</label>
        <p className="mt-2 text-xs leading-5 text-slate-500">Only real dates in the exact format <span className="font-mono">{draft.cod.prefix || 'cod'} DD/MM/YY</span> match date exclusions. Tags such as <span className="font-mono">cod 22//10/26</span> or <span className="font-mono">cod 31/02/26</span> stay eligible. An order is excluded when any valid COD tag falls in the selected range.</p>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-500">Filters apply to your assigned orders in this store.</p>
        <button type="button" onClick={apply} disabled={busy} className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50">Apply filters</button>
      </div>
      <div className="border-t pt-4">
        <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold"><Bookmark className="h-4 w-4 text-slate-500" />Saved views</h3>
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="Saved order view" value={selectedView} onChange={event => {const id = event.target.value; setSelectedView(id); setName(views.find(view => view.id === id)?.name || '')}} disabled={viewsLoading || busy} className={`${field} min-w-[180px] flex-1`}><option value="">{viewsLoading ? 'Loading saved views…' : 'Choose a saved view'}</option>{views.map(view => <option key={view.id} value={view.id}>{view.name}</option>)}</select>
          <button type="button" disabled={!selectedView || busy} onClick={() => {const view = views.find(value => value.id === selectedView); if(view) {setDraft(cloneOrderFilters(view.filters)); setError(''); onApply(cloneOrderFilters(view.filters))}}} className="rounded-lg border px-3 py-2 text-sm font-semibold disabled:opacity-50">Load view</button>
          <button type="button" disabled={!selectedView || busy} onClick={async () => {if(await onDelete(selectedView)) {setSelectedView(''); setName('')}}} aria-label="Delete selected saved view" className="rounded-lg border p-2 text-rose-600 disabled:opacity-50"><Trash2 className="h-4 w-4" /></button>
          <button type="button" disabled={viewsLoading || busy} onClick={onReloadViews} className="rounded-lg border px-3 py-2 text-xs text-slate-600 disabled:opacity-50">Refresh views</button>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <input aria-label="Saved view name" value={name} maxLength={80} onChange={event => setName(event.target.value)} placeholder="Name this filter setup" className={`${field} min-w-[180px] flex-1`} />
          <button type="button" onClick={() => void save(false)} disabled={busy} className="inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 text-sm font-semibold disabled:opacity-50"><Save className="h-4 w-4" />Save as new view</button>
          <button type="button" onClick={() => void save(true)} disabled={!selectedView || busy} className="rounded-lg border px-3 py-2 text-sm font-semibold disabled:opacity-50">Update selected view</button>
        </div>
        <p className="mt-1.5 text-xs text-slate-500">Saved for your account and this store. Saving records the filter setup above.</p>
      </div>
    </div>}
    {error && <p role="alert" className="mt-3 rounded-lg bg-rose-50 p-2 text-xs text-rose-700">{error}</p>}
  </section>
}
