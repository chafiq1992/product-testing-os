"use client"

import { Fragment, useEffect, useMemo, useRef, useState } from "react"
import Link from "next/link"
import { CheckCircle2, ChevronRight, Copy, ImageIcon, LogOut, Phone, RefreshCw } from "lucide-react"
import { toast } from "sonner"
import { confirmationAgentAnalytics, confirmationLogin, confirmationOrderAction, confirmationStats } from "@/lib/api"
import ShopifyStoreSelect from "@/components/ShopifyStoreSelect"
import ConfirmationOrderFilters from "@/components/ConfirmationOrderFilters"
import ConfirmationItemImages from "@/components/ConfirmationItemImages"
import {cloneOrderFilters, defaultOrderFilters, confirmationToolsOrders, confirmationToolsViews, confirmationToolsSaveView, confirmationToolsDeleteView, confirmationToolsError, isConfirmationSessionError, isConfirmationCursorError, type ConfirmationOrder, type OrderFilters, type OrderFilterView} from '@/lib/confirmationTools'

type OrderRow = ConfirmationOrder

function dateLabel(value: string){
  const [year, month, day] = value.split('-')
  return day && month && year ? `${day}/${month}/${year.slice(-2)}` : value
}

function safeShopifyAdminUrl(value?: string){
  try{const url = new URL(value || ''); return url.protocol === 'https:' && (url.hostname === 'admin.shopify.com' || url.hostname.endsWith('.myshopify.com')) ? url.href : undefined}catch{return undefined}
}

function WhatsAppIcon({ className="" }:{ className?: string }){
  // Simple WhatsApp-ish bubble icon (no brand assets)
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      <path fill="currentColor" d="M12 2a9.8 9.8 0 0 0-8.3 15l-1 4 4.1-1a9.8 9.8 0 1 0 5.2-18Zm0 1.9a7.9 7.9 0 0 1 6.8 12.1l-.3.5.7 2.8-2.8-.7-.5.3A7.9 7.9 0 1 1 12 3.9Zm-3 4.2c-.4 0-.9.2-1.1.6-.3.4-.7 1-.7 2 0 1 .7 2.1.8 2.2.1.2 1.4 2.2 3.5 3.1 2.1.9 2.1.6 2.5.6.4 0 1.3-.5 1.5-1 .2-.5.2-.9.1-1-.1-.1-.4-.2-.8-.4-.4-.2-1.3-.6-1.5-.6-.2-.1-.4-.1-.6.2-.2.4-.7 1-.9 1.1-.2.1-.3.1-.6 0-.3-.2-1.2-.4-2.2-1.4-.8-.7-1.3-1.7-1.5-2-.2-.3 0-.4.1-.6.1-.1.3-.3.4-.5.1-.2.2-.3.3-.5.1-.2.1-.4 0-.6 0-.2-.6-1.4-.8-1.9-.2-.5-.4-.4-.6-.4Z"/>
    </svg>
  )
}

function TagBadge({ tag }:{ tag: string }){
  return <span className="inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] text-slate-700 bg-white">{tag}</span>
}

function StatPill({ label, value }:{ label: string, value: number|string }){
  return (
    <div className="shrink-0 inline-flex items-center gap-2 rounded-full border bg-white px-3 py-1 text-sm">
      <span className="text-slate-600">{label}</span>
      <span className="font-semibold text-slate-900">{value}</span>
    </div>
  )
}

function fmtDate(s?: string){
  try{
    if(!s) return ""
    const d = new Date(s)
    if(Number.isNaN(d.getTime())) return String(s)
    return d.toLocaleString(undefined, { year:"2-digit", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit" })
  }catch{ return String(s||"") }
}

function normalizeWaPhone(raw?: string|null){
  const p = String(raw||"")
  let digits = p.replace(/\D/g,"")
  // Heuristic: if local 0XXXXXXXXX (10 digits) assume MA and convert to 212XXXXXXXX
  if(digits.startsWith("0") && digits.length === 10){
    digits = "212" + digits.slice(1)
  }
  return digits
}

function fmtAddress(ship: any){
  try{
    if(!ship) return ""
    const parts: string[] = []
    const a1 = String(ship.address1||"").trim()
    const a2 = String(ship.address2||"").trim()
    const city = String(ship.city||"").trim()
    const prov = String(ship.province||ship.province_code||"").trim()
    const zip = String(ship.zip||"").trim()
    if(a1) parts.push(a1)
    if(a2) parts.push(a2)
    const loc = [city, prov, zip].filter(Boolean).join(" ")
    if(loc) parts.push(loc)
    return parts.join(" · ")
  }catch{ return "" }
}

function fmtMoney(value?: string|number|null, currency?: string){
  const n = Number(value ?? 0)
  const amount = Number.isFinite(n) ? n.toFixed(2) : String(value || "0")
  return currency ? `${amount} ${currency}` : amount
}

function variantChips(variant?: string|null){
  const raw = String(variant || "").trim()
  if(!raw || raw.toLowerCase() === "default title") return []
  const parts = raw.split("/").map(x=>x.trim()).filter(Boolean)
  if(parts.length >= 2){
    return [
      { label: "Size", value: parts[0] },
      { label: "Color", value: parts.slice(1).join(" / ") },
    ]
  }
  return [{ label: "Variant", value: raw }]
}

export default function ConfirmationPage(){
  const [store, setStore] = useState("irrakids")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [remember, setRemember] = useState(true)
  const [loggingIn, setLoggingIn] = useState(false)

  const [agentEmail, setAgentEmail] = useState<string>("")
  const [authed, setAuthed] = useState(false)

  const [orders, setOrders] = useState<OrderRow[]>([])
  const [loading, setLoading] = useState(false)
  const [pageInfo, setPageInfo] = useState<string|null>(null)
  const [nextPageInfo, setNextPageInfo] = useState<string|null>(null)
  const [cursorHistory, setCursorHistory] = useState<Array<string|null>>([])
  const [pageIdx, setPageIdx] = useState(1)
  const [filters, setFilters] = useState<OrderFilters>(defaultOrderFilters)
  const [orderError, setOrderError] = useState('')
  const [orderErrorRestart, setOrderErrorRestart] = useState(false)
  const [assignmentConfigured, setAssignmentConfigured] = useState(true)
  const [codRange, setCodRange] = useState<{start:string, end:string}|null>(null)
  const [views, setViews] = useState<OrderFilterView[]>([])
  const [viewsLoading, setViewsLoading] = useState(false)
  const [viewMutationBusy, setViewMutationBusy] = useState(false)
  const [viewsError, setViewsError] = useState('')
  const [imageItem, setImageItem] = useState<{orderId:string, lineItemId:string, title?:string|null, variantTitle?:string|null}|null>(null)
  const ordersSequence = useRef(0)
  const viewsSequence = useRef(0)
  const ordersAbort = useRef<AbortController|null>(null)
  const viewsAbort = useRef<AbortController|null>(null)
  const identity = useRef('')
  identity.current = `${store}|${agentEmail}|${authed}`

  const [stats, setStats] = useState<Record<string, number>>({})
  const myConfirmed = useMemo(()=> (agentEmail ? (stats[agentEmail]||0) : 0), [stats, agentEmail])

  const [agentAnalytics, setAgentAnalytics] = useState<any>({})

  const [confirming, setConfirming] = useState<{ orderId: string, date: string }|null>(null)
  const [contactModal, setContactModal] = useState<{ title: string, number: string, note?: string }|null>(null)
  const [expandedOrderId, setExpandedOrderId] = useState<string|null>(null)

  useEffect(()=>{
    try{
      const s = localStorage.getItem("ptos_store") || "irrakids"
      setStore(s)
      const tok = localStorage.getItem("ptos_confirmation_token") || ""
      const ae = localStorage.getItem("ptos_confirmation_email") || ""
      if(tok){
        setAuthed(true)
        setAgentEmail(ae)
      }
    }catch{}
  },[])

  async function refreshStats(){
    const scope = identity.current
    try{
      const res = await confirmationStats({ store })
      if((res as any)?.error){ return }
      if(identity.current === scope) setStats((res as any)?.data || {})
    }catch{}
  }

  async function refreshAgentAnalytics(){
    const scope = identity.current
    try{
      const res = await confirmationAgentAnalytics({ store })
      if((res as any)?.error){ return }
      if(identity.current === scope) setAgentAnalytics((res as any)?.data || {})
    }catch{}
  }

  async function loadOrders(opts?: { page_info?: string|null, direction?: "next"|"prev"|"reset", filters?: OrderFilters }){
    const dir = opts?.direction
    const sequence = ++ordersSequence.current
    ordersAbort.current?.abort()
    const controller = new AbortController()
    ordersAbort.current = controller
    try{
      setLoading(true)
      setOrderError('')
      setOrderErrorRestart(false)
      if(dir === 'reset') setOrders([])
      const data = await confirmationToolsOrders(store, opts?.filters || filters, opts?.page_info ?? null, controller.signal)
      if(sequence !== ordersSequence.current) return
      setOrders(data.orders)
      setAssignmentConfigured(data.assignment_configured !== false)
      setExpandedOrderId(null)
      setImageItem(null)
      setNextPageInfo(data.has_more ? data.next_cursor : null)
      setCodRange(data.cod_range || null)
      if(dir === "reset"){ setPageIdx(1); setPageInfo(null); setCursorHistory([]) }
      else if(dir === "next"){ setPageIdx(p=> p+1); setCursorHistory(previous => [...previous, pageInfo]); setPageInfo(opts?.page_info || null) }
      else if(dir === "prev"){ setPageIdx(p=> Math.max(1, p-1)); setCursorHistory(previous => previous.slice(0, -1)); setPageInfo(opts?.page_info || null) }
    }catch(e:any){
      if(controller.signal.aborted || sequence !== ordersSequence.current) return
      if(isConfirmationSessionError(e)) {toast.error('Please sign in to this store again.'); doLogout(); return}
      setOrderError(confirmationToolsError(e))
      setOrderErrorRestart(isConfirmationCursorError(e))
    }finally{
      if(sequence === ordersSequence.current) setLoading(false)
    }
  }

  async function loadViews(){
    const sequence = ++viewsSequence.current
    viewsAbort.current?.abort()
    const controller = new AbortController()
    viewsAbort.current = controller
    setViewsLoading(true); setViewsError('')
    try{
      const result = await confirmationToolsViews(store, controller.signal)
      if(sequence === viewsSequence.current) setViews(result)
    }catch(reason){
      if(!controller.signal.aborted && sequence === viewsSequence.current) setViewsError(confirmationToolsError(reason))
    }finally{if(sequence === viewsSequence.current) setViewsLoading(false)}
  }

  function applyFilters(next: OrderFilters){
    const copy = cloneOrderFilters(next)
    setFilters(copy); setPageInfo(null); setCursorHistory([]); setNextPageInfo(null); setPageIdx(1)
    void loadOrders({page_info:null, direction:'reset', filters:copy})
  }

  async function saveView(name: string, next: OrderFilters, id?: string): Promise<OrderFilterView|null>{
    const scope = identity.current
    setViewMutationBusy(true); setViewsError('')
    try{
      const view = await confirmationToolsSaveView(store, name, next, id)
      if(identity.current !== scope) return null
      setViews(previous => [...previous.filter(value => value.id !== view.id), view].sort((a,b) => a.name.localeCompare(b.name)))
      toast.success(id ? 'Saved view updated' : 'Filter view saved')
      return view
    }catch(reason){if(identity.current === scope) setViewsError(confirmationToolsError(reason)); return null}
    finally{if(identity.current === scope) setViewMutationBusy(false)}
  }

  async function deleteView(id: string): Promise<boolean>{
    const scope = identity.current
    setViewMutationBusy(true); setViewsError('')
    try{
      await confirmationToolsDeleteView(store, id)
      if(identity.current !== scope) return false
      setViews(previous => previous.filter(view => view.id !== id)); toast.success('Saved view deleted'); return true
    }catch(reason){if(identity.current === scope) setViewsError(confirmationToolsError(reason)); return false}
    finally{if(identity.current === scope) setViewMutationBusy(false)}
  }

  useEffect(()=>{
    if(!authed) return
    const initial = defaultOrderFilters()
    setFilters(initial); setViews([]); setCursorHistory([]); setNextPageInfo(null); setAssignmentConfigured(true)
    setPageInfo(null)
    loadOrders({ page_info: null, direction: "reset", filters: initial })
    loadViews()
    refreshStats()
    refreshAgentAnalytics()
    return () => {ordersSequence.current++; viewsSequence.current++; ordersAbort.current?.abort(); viewsAbort.current?.abort()}
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[authed, store])

  function doLogout(){
    ordersSequence.current++; viewsSequence.current++
    ordersAbort.current?.abort(); viewsAbort.current?.abort()
    try{
      localStorage.removeItem("ptos_confirmation_token")
      localStorage.removeItem("ptos_confirmation_email")
    }catch{}
    setAuthed(false)
    setAgentEmail("")
    setOrders([])
    setStats({})
    setPageInfo(null)
    setNextPageInfo(null)
    setCursorHistory([])
    setPageIdx(1)
    setExpandedOrderId(null)
    setImageItem(null); setConfirming(null); setContactModal(null); setFilters(defaultOrderFilters()); setViews([]); setViewsError(''); setOrderError(''); setOrderErrorRestart(false); setAssignmentConfigured(true); setLoading(false); setViewsLoading(false); setViewMutationBusy(false); setCodRange(null); setAgentAnalytics({})
  }

  function changeStore(value: string){
    if(value === store) return
    setStore(value)
    try{localStorage.setItem('ptos_store', value)}catch{}
    if(authed) {doLogout(); toast.info('Sign in to the selected store to view its orders.')}
  }

  async function onLogin(e: React.FormEvent){
    e.preventDefault()
    try{
      setLoggingIn(true)
      const res = await confirmationLogin({ email, password, remember, store })
      if((res as any)?.error){
        toast.error(String((res as any)?.error))
        return
      }
      const token = (res as any)?.data?.token
      const ae = (res as any)?.data?.agent?.email || email.trim().toLowerCase()
      if(!token){
        toast.error("Login failed")
        return
      }
      try{
        localStorage.setItem("ptos_confirmation_token", token)
        localStorage.setItem("ptos_confirmation_email", ae)
      }catch{}
      setAgentEmail(ae)
      setAuthed(true)
      toast.success("Signed in")
    }catch(e:any){
      toast.error(e?.message || "Login failed")
    }finally{
      setLoggingIn(false)
    }
  }

  async function mutateTags(orderId: string, action: "phone"|"whatsapp"|"confirm", date?: string){
    const scope = identity.current
    try{
      const res = await confirmationOrderAction({ store, order_id: orderId, action, date })
      if(identity.current !== scope) return null
      if((res as any)?.error){toast.error(String((res as any)?.error)); return null}
      return (res as any)?.data as { tags: string[], cod?: string }
    }catch(reason){if(identity.current === scope) toast.error(confirmationToolsError(reason)); return null}
  }

  async function onPhoneClick(o: OrderRow){
    if(!o.phone){ toast.error("No phone number on this order"); return }
    const data = await mutateTags(o.id, "phone")
    if(!data) return
    setOrders(arr=> arr.map(x=> x.id===o.id? { ...x, tags: (data.tags||[]) } : x))
    if(filters.tag_rules.length) void loadOrders({page_info:pageInfo})
    refreshAgentAnalytics()
    setContactModal({ title: "Phone number", number: String(o.phone || ""), note: "Use this number on your phone." })
  }

  async function onWhatsAppClick(o: OrderRow){
    const digits = normalizeWaPhone(o.phone || "")
    if(!digits){ toast.error("No phone number on this order"); return }
    const data = await mutateTags(o.id, "whatsapp")
    if(!data) return
    setOrders(arr=> arr.map(x=> x.id===o.id? { ...x, tags: (data.tags||[]) } : x))
    if(filters.tag_rules.length) void loadOrders({page_info:pageInfo})
    refreshAgentAnalytics()
    try{
      await navigator.clipboard.writeText(digits)
      toast.success("WhatsApp number copied")
    }catch{
      setContactModal({ title: "WhatsApp number", number: digits, note: "Copy this number for WhatsApp." })
    }
  }

  async function copyNumber(n: string){
    try{
      await navigator.clipboard.writeText(n)
      toast.success("Number copied")
    }catch{
      toast.error("Copy failed")
    }
  }

  async function onConfirmSubmit(){
    if(!confirming) return
    const { orderId, date } = confirming
    if(!date){ toast.error("Pick a date"); return }
    const data = await mutateTags(orderId, "confirm", date)
    if(!data) return
    toast.success(`Confirmed (${data.cod || date})`)
    setConfirming(null)
    void loadOrders({page_info:null, direction:'reset'})
    refreshStats()
    refreshAgentAnalytics()
  }

  if(!authed){
    return (
      <div className="min-h-screen w-full bg-white text-slate-800 flex items-center justify-center px-4">
        <div className="w-full max-w-md border rounded-2xl shadow-sm bg-white p-6">
          <div className="text-xl font-semibold">Order Collector Login</div>
          <div className="text-sm text-slate-500 mt-1">Sign in to track actions and view analytics.</div>
          <form onSubmit={onLogin} className="mt-4 space-y-3">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Store</label>
              <ShopifyStoreSelect value={store} onChange={changeStore} className="w-full rounded-lg border px-3 py-2 text-sm">
              </ShopifyStoreSelect>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Email</label>
              <input value={email} onChange={(e)=>setEmail(e.target.value)} placeholder="you@example.com" className="w-full rounded-lg border px-3 py-2 text-sm bg-slate-800 text-white placeholder:text-slate-300" />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Password</label>
              <input type="password" value={password} onChange={(e)=>setPassword(e.target.value)} placeholder="••••••••" className="w-full rounded-lg border px-3 py-2 text-sm bg-slate-800 text-white placeholder:text-slate-300" />
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-600 select-none">
              <input type="checkbox" checked={remember} onChange={(e)=>setRemember(e.target.checked)} />
              Remember me (stay signed in on this device)
            </label>
            <button disabled={loggingIn} className="w-full rounded-lg px-3 py-2 text-sm font-semibold bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-60">
              {loggingIn? "Signing in…" : "Sign in"}
            </button>
          </form>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen w-full bg-slate-50 text-slate-800">
      <header className="h-16 px-4 md:px-6 flex items-center justify-between border-b bg-white/80 backdrop-blur sticky top-0 z-50">
        <div className="flex items-center gap-3">
          <div className="font-semibold text-lg">Confirmation</div>
          <div className="text-xs text-slate-500">Signed in as <span className="font-medium">{agentEmail || "agent"}</span></div>
        </div>
        <div className="flex items-center gap-2">
          <ShopifyStoreSelect value={store} onChange={changeStore} className="rounded-xl border px-2 py-1 text-sm">
          </ShopifyStoreSelect>
          <Link href="/" className="rounded-xl font-semibold inline-flex items-center gap-2 px-4 py-2 bg-slate-900 hover:bg-slate-950 text-white">Home</Link>
          <button onClick={()=>{ refreshStats(); refreshAgentAnalytics(); loadOrders({ page_info: pageInfo, direction: undefined }) }} className="rounded-xl font-semibold inline-flex items-center gap-2 px-3 py-2 border bg-white hover:bg-slate-50">
            <RefreshCw className={`w-4 h-4 ${loading? "animate-spin": ""}`}/> Refresh
          </button>
          <button onClick={doLogout} className="rounded-xl font-semibold inline-flex items-center gap-2 px-3 py-2 border bg-white hover:bg-slate-50">
            <LogOut className="w-4 h-4"/> Logout
          </button>
        </div>
      </header>

      <div className="sticky top-16 z-40 border-b bg-white/80 backdrop-blur">
        <div className="px-4 md:px-6 py-2 flex items-center gap-2 overflow-auto">
          <StatPill label="Assigned" value={Number(agentAnalytics?.assigned_total||0)} />
          <StatPill label="Unassigned" value={Number(agentAnalytics?.unassigned_total||0)} />
          <StatPill label="N1" value={Number(agentAnalytics?.n1||0)} />
          <StatPill label="N2" value={Number(agentAnalytics?.n2||0)} />
          <StatPill label="N3" value={Number(agentAnalytics?.n3||0)} />
          <StatPill label="Total N" value={Number(agentAnalytics?.any_n||0)} />
          <StatPill label="No N" value={Number(agentAnalytics?.no_n||0)} />
          <StatPill label="All N (n1+n2+n3)" value={Number(agentAnalytics?.all_n||0)} />
          <StatPill label="Confirmed" value={Number(agentAnalytics?.confirmed_total ?? myConfirmed ?? 0)} />
          {agentAnalytics?.truncated && (
            <span className="shrink-0 text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-full px-3 py-1">
              Truncated (too many pages)
            </span>
          )}
        </div>
      </div>

      <div className="p-4 md:p-6 space-y-4">
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <div className="bg-white border rounded-xl p-4">
            <div className="text-xs text-slate-500">My confirmed orders</div>
            <div className="text-2xl font-semibold mt-1">{myConfirmed}</div>
          </div>
          <div className="bg-white border rounded-xl p-4 md:col-span-2">
            <div className="text-xs text-slate-500">Team confirmed (all agents)</div>
            <div className="mt-2 flex flex-wrap gap-2">
              {Object.keys(stats||{}).length===0 && <div className="text-sm text-slate-500">No data yet.</div>}
              {Object.entries(stats||{}).sort((a,b)=> (b[1]||0)-(a[1]||0)).map(([k,v])=> (
                <span key={k} className="inline-flex items-center gap-2 rounded-full border px-3 py-1 bg-white text-sm">
                  <span className="text-slate-600">{k}</span>
                  <span className="font-semibold">{v}</span>
                </span>
              ))}
            </div>
          </div>
        </div>

        <ConfirmationOrderFilters key={`${store}|${agentEmail}`} applied={filters} views={views} viewsLoading={viewsLoading} busy={loading || viewMutationBusy}
          onApply={applyFilters} onSave={saveView} onDelete={deleteView} onReloadViews={() => void loadViews()} />
        {viewsError && <p role="alert" className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">{viewsError}</p>}

        <div className="bg-white border rounded-xl overflow-hidden">
          <div className="px-4 py-3 border-b flex items-center justify-between">
            <div><div className="font-semibold">{JSON.stringify(filters) === JSON.stringify(defaultOrderFilters()) ? 'Open · Unfulfilled · Not confirmed' : 'Filtered orders'}</div>
              {codRange && <p className="mt-1 text-xs text-slate-500">Excluding {filters.cod.prefix} dates {dateLabel(codRange.start)}–{dateLabel(codRange.end)}, inclusive</p>}
              {filters.cod.only_malformed && <p className="mt-1 text-xs text-rose-700">Only orders with malformed {filters.cod.prefix} tags</p>}
            </div>
            <div className="text-xs text-slate-500">Page {pageIdx}</div>
          </div>

          {orderError && <div role="alert" className="border-b bg-rose-50 px-4 py-3 text-sm text-rose-700">{orderError} <button type="button" onClick={() => {if(orderErrorRestart) applyFilters(filters); else void loadOrders({page_info:pageInfo})}} className="font-semibold underline">{orderErrorRestart ? 'Restart search' : 'Retry'}</button></div>}

          <div className="overflow-auto">
            <table className="min-w-[980px] w-full text-sm">
              <thead className="bg-slate-50 text-xs text-slate-600">
                <tr>
                  <th className="text-left font-medium px-4 py-2">Order</th>
                  <th className="text-left font-medium px-4 py-2">Customer</th>
                  <th className="text-left font-medium px-4 py-2">Phone</th>
                  <th className="text-left font-medium px-4 py-2">Shipping</th>
                  <th className="text-left font-medium px-4 py-2">Total</th>
                  <th className="text-left font-medium px-4 py-2">Created</th>
                  <th className="text-left font-medium px-4 py-2">Tags</th>
                  <th className="text-right font-medium px-4 py-2">Actions</th>
                </tr>
              </thead>
              <tbody>
                {loading && (
                  <tr><td colSpan={8} className="px-4 py-6 text-slate-500">Loading…</td></tr>
                )}
                {!loading && orders.length===0 && (
                  <tr><td colSpan={8} className="px-4 py-6 text-slate-500">{!assignmentConfigured ? 'Your account has no assigned-order tags. Ask an administrator to configure your assignment in Confirmation Admin.' : nextPageInfo ? 'No matches in this batch. Continue searching to check the remaining orders.' : 'No orders match these filters.'}</td></tr>
                )}
                {!loading && orders.map(o=> {
                  const ship = (o as any)?.shipping_address || {}
                  const shipName = String(ship?.name || [ship?.first_name, ship?.last_name].filter(Boolean).join(" ")).trim()
                  const custName = ([o.customer?.first_name, o.customer?.last_name].filter(Boolean).join(" ").trim()) || shipName
                  const phone = o.phone || o.customer?.phone || ""
                  const shipAddr = fmtAddress(ship)
                  const expanded = expandedOrderId === o.id
                  return (
                    <Fragment key={o.id}>
                    <tr onClick={()=>setExpandedOrderId(expanded ? null : o.id)} className={`border-t cursor-pointer ${expanded ? "bg-slate-50/70" : "hover:bg-slate-50/50"}`}>
                      <td className="px-4 py-3 align-top">
                        <button onClick={(e)=>{ e.stopPropagation(); setExpandedOrderId(expanded ? null : o.id) }} className="inline-flex items-center gap-2 font-semibold text-left hover:text-blue-700">
                          <ChevronRight className={`w-4 h-4 text-slate-400 transition-transform ${expanded ? "rotate-90" : ""}`} />
                          {o.name || `#${o.id}`}
                        </button>
                        <div className="text-xs text-slate-500">{(o.line_items||[]).slice(0,2).map((li,i)=> (
                          <span key={i}>{li.title}{li.quantity? ` ×${li.quantity}`:""}{i===0 && (o.line_items||[]).length>1? " · ":""}</span>
                        ))}{(o.line_items||[]).length>2? " · …": ""}</div>
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div>{custName || o.email || "—"}</div>
                        <div className="text-xs text-slate-500">{o.email || o.customer?.email || ""}</div>
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div className="font-mono text-[13px]">{phone || "—"}</div>
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div className="text-[13px]">{shipAddr || "—"}</div>
                        <div className="text-xs text-slate-500">{String(ship?.city||"").trim() || ""}</div>
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div className="font-semibold">{o.total_price} {o.currency || ""}</div>
                        <div className="text-xs text-slate-500">{o.financial_status || ""}</div>
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div>{fmtDate(o.created_at || o.processed_at)}</div>
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div className="flex flex-wrap gap-1.5">
                          {(o.tags||[]).slice(0, 8).map(t=> <TagBadge key={t} tag={t} />)}
                          {(o.tags||[]).length>8 && <span className="text-xs text-slate-500">+{(o.tags||[]).length-8}</span>}
                        </div>
                        {!!o.malformed_cod_tags?.length && <div className="mt-2 space-y-1">
                          {o.malformed_cod_tags.map(tag => <div key={tag} className="break-all text-xs font-semibold text-rose-700">Invalid COD tag: {tag}</div>)}
                          {safeShopifyAdminUrl(o.shopify_admin_url) && <a href={safeShopifyAdminUrl(o.shopify_admin_url)} target="_blank" rel="noreferrer" onClick={event => event.stopPropagation()} className="inline-block text-xs font-semibold text-blue-700 underline">Fix tags in Shopify</a>}
                        </div>}
                      </td>
                      <td className="px-4 py-3 align-top">
                        <div className="flex items-center justify-end gap-2">
                          <button disabled={!phone || o.actions_available === false} onClick={(e)=>{ e.stopPropagation(); onPhoneClick(o) }} title="Call (cycles n1/n2/n3)" className="inline-flex items-center justify-center w-9 h-9 rounded-lg border bg-white hover:bg-slate-50 disabled:opacity-50">
                            <Phone className="w-4 h-4 text-slate-700"/>
                          </button>
                          <button disabled={!phone || o.actions_available === false} onClick={(e)=>{ e.stopPropagation(); onWhatsAppClick(o) }} title="WhatsApp (cycles wtp1/wtp2/wtp3)" className="inline-flex items-center justify-center w-9 h-9 rounded-lg border bg-white hover:bg-slate-50 disabled:opacity-50">
                            <WhatsAppIcon className="w-4 h-4 text-slate-700"/>
                          </button>
                          <button disabled={o.actions_available === false} onClick={(e)=>{ e.stopPropagation(); setConfirming({ orderId: o.id, date: new Date().toISOString().slice(0,10) }) }} title="Confirmed (adds cod dd/mm/yy tag)" className="inline-flex items-center gap-2 px-3 h-9 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold disabled:opacity-50">
                            <CheckCircle2 className="w-4 h-4"/> Confirmed
                          </button>
                        </div>
                      </td>
                    </tr>
                    {expanded && (
                      <tr className="border-t bg-slate-50/70">
                        <td colSpan={8} className="px-4 py-4">
                          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
                            {(o.line_items||[]).map((li, idx)=> {
                              const chips = variantChips(li.variant_title)
                              const openImages = () => {if(li.id) setImageItem({orderId: o.id, lineItemId: String(li.id), title: li.title, variantTitle: li.variant_title})}
                              return (
                                <div key={`${o.id}-${idx}`} className="rounded-xl border bg-white p-3 flex gap-3">
                                  <button type="button" onClick={openImages} disabled={!li.id} aria-label={`View and download images for ${li.title || 'item'}${li.variant_title ? ` · ${li.variant_title}` : ''}`}
                                    className="w-20 h-20 rounded-lg border bg-slate-50 flex items-center justify-center overflow-hidden shrink-0 hover:ring-2 hover:ring-blue-300 disabled:opacity-50">
                                    {li.image_url ? (
                                      // eslint-disable-next-line @next/next/no-img-element
                                      <img src={li.image_url} alt={li.title || "Product"} className="w-full h-full object-cover" />
                                    ) : (
                                      <ImageIcon className="w-6 h-6 text-slate-300" />
                                    )}
                                  </button>
                                  <div className="min-w-0 flex-1">
                                    <div className="font-semibold text-sm truncate">{li.title || "Item"}</div>
                                    <div className="mt-1 flex flex-wrap gap-1.5">
                                      {chips.map(c=> (
                                        <button type="button" key={`${c.label}-${c.value}`} onClick={openImages} disabled={!li.id} title="View this item's product and variant images" className="inline-flex items-center gap-1 rounded-full border border-blue-200 bg-blue-50 px-2 py-0.5 text-[11px] font-semibold text-blue-800 hover:bg-blue-100 disabled:opacity-50">
                                          <span className="text-blue-500">{c.label}</span>
                                          {c.value}
                                        </button>
                                      ))}
                                    </div>
                                    <div className="mt-2 grid grid-cols-2 gap-2 text-xs">
                                      <div className="rounded-lg bg-slate-50 border px-2 py-1">
                                        <span className="text-slate-500">Qty </span><span className="font-semibold">{li.quantity || 0}</span>
                                      </div>
                                      <div className="rounded-lg bg-slate-50 border px-2 py-1">
                                        <span className="text-slate-500">Unit </span><span className="font-semibold">{fmtMoney(li.price, o.currency)}</span>
                                      </div>
                                    </div>
                                    <div className="mt-2 flex items-center justify-between gap-2">
                                      <span className="text-xs text-slate-500 truncate">{li.sku ? `SKU ${li.sku}` : ""}</span>
                                      <span className="text-sm font-bold text-slate-900">{fmtMoney(li.total_price, o.currency)}</span>
                                    </div>
                                    <button type="button" onClick={openImages} disabled={!li.id} className="mt-2 text-xs font-semibold text-blue-700 hover:underline disabled:opacity-50">View / download images</button>
                                  </div>
                                </div>
                              )
                            })}
                            {(o.line_items||[]).length === 0 && <div className="text-sm text-slate-500">No items on this order.</div>}
                          </div>
                        </td>
                      </tr>
                    )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>

          <div className="px-4 py-3 border-t flex items-center justify-between">
            <div className="text-xs text-slate-500">{nextPageInfo ? 'More orders are available to check.' : 'End of matching orders.'}</div>
            <div className="flex items-center gap-2">
              <button disabled={!cursorHistory.length || loading} onClick={()=>{
                loadOrders({ page_info: cursorHistory[cursorHistory.length - 1] ?? null, direction: "prev" })
              }} className="px-3 py-1.5 rounded-lg border bg-white hover:bg-slate-50 disabled:opacity-50 text-sm font-semibold">Prev</button>
              <button disabled={!nextPageInfo || loading} onClick={()=>{
                loadOrders({ page_info: nextPageInfo, direction: "next" })
              }} className="px-3 py-1.5 rounded-lg border bg-white hover:bg-slate-50 disabled:opacity-50 text-sm font-semibold">{!orders.length && nextPageInfo ? 'Continue search' : 'Next'}</button>
            </div>
          </div>
        </div>
      </div>

      {imageItem && <ConfirmationItemImages {...imageItem} store={store} onClose={() => setImageItem(null)} />}

      {confirming && (
        <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/30 px-4">
          <div className="w-full max-w-sm bg-white border rounded-xl shadow-xl p-4">
            <div className="font-semibold">Select COD date</div>
            <div className="text-xs text-slate-500 mt-1">Adds a COD date tag and refreshes the order list using your current filters. Existing malformed tags can be corrected in Shopify.</div>
            <div className="mt-3">
              <input type="date" value={confirming.date} onChange={(e)=> setConfirming(v=> v? ({...v, date: e.target.value}): v)} className="w-full rounded-lg border px-3 py-2 text-sm" />
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={()=>setConfirming(null)} className="px-3 py-1.5 rounded-lg border bg-white hover:bg-slate-50 text-sm font-semibold">Cancel</button>
              <button onClick={onConfirmSubmit} className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-semibold">Confirm</button>
            </div>
          </div>
        </div>
      )}

      {contactModal && (
        <div className="fixed inset-0 z-[80] flex items-center justify-center bg-black/30 px-4">
          <div className="w-full max-w-sm bg-white border rounded-xl shadow-xl p-4">
            <div className="font-semibold">{contactModal.title}</div>
            {contactModal.note && <div className="text-xs text-slate-500 mt-1">{contactModal.note}</div>}
            <div className="mt-3 rounded-xl border bg-slate-50 p-3 font-mono text-lg break-all">{contactModal.number}</div>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={()=>setContactModal(null)} className="px-3 py-1.5 rounded-lg border bg-white hover:bg-slate-50 text-sm font-semibold">Close</button>
              <button onClick={()=>copyNumber(contactModal.number)} className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-black text-white text-sm font-semibold">
                <Copy className="w-4 h-4" /> Copy
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}


