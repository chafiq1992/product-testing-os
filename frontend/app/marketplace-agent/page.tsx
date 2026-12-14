"use client"

import Link from 'next/link'
import { useCallback, useEffect, useState } from 'react'
import {
  CheckCircle2, Copy, ExternalLink, Layers, Loader2, MessageSquare,
  Package, Play, Power, RefreshCcw, Save, Send, Settings2, Sparkles, Store, XCircle,
} from 'lucide-react'
import ShopifyStoreSelect from '@/components/ShopifyStoreSelect'
import AdminLogin from '../social-agent/AdminLogin'
import SocialAgentNav from '../social-agent/SocialAgentNav'
import { Card, Metric } from '../social-agent/ControlRoom'
import {
  generateMarketplaceBatch, generateMarketplaceListing, marketplaceAgentCatalog,
  marketplaceAgentConversations, marketplaceAgentDashboard, queueMarketplaceListing,
  rejectMarketplaceListing, replyMarketplaceConversation, saveMarketplaceAgentConfig,
  syncMarketplaceChattbase, systemHealthMe, updateMarketplaceListing,
  type MarketplaceAgentConfig, type MarketplaceAgentDashboard, type MarketplaceAgentListing,
} from '@/lib/api'

function StatusPill({ status }: { status: string }) {
  const tone =
    status === 'published' ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
      : ['queued', 'prefilling', 'awaiting_review'].includes(status) ? 'bg-blue-50 text-blue-700 border-blue-200'
      : ['failed', 'rejected', 'cancelled'].includes(status) ? 'bg-rose-50 text-rose-700 border-rose-200'
      : 'bg-amber-50 text-amber-800 border-amber-200'
  return (
    <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide ${tone}`}>
      {status.replaceAll('_', ' ')}
    </span>
  )
}

function ListingCard({
  listing, profiles, busy, onSave, onQueue, onReject,
}: {
  listing: MarketplaceAgentListing
  profiles: Array<{ asset_id: string; name: string; city: string; status: string; active: boolean }>
  busy: boolean
  onSave: (id: string, patch: Record<string, any>) => Promise<void>
  onQueue: (id: string, patch: { target_profile_id?: string; publish_mode?: string }) => Promise<void>
  onReject: (id: string) => Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState(listing.title)
  const [price, setPrice] = useState(String(listing.price_mad))
  const [location, setLocation] = useState(listing.location)
  const [category, setCategory] = useState(listing.category)
  const [description, setDescription] = useState(listing.description)
  const [profileId, setProfileId] = useState(listing.target_profile_id || '')
  const [mode, setMode] = useState<'assisted' | 'auto'>(listing.publish_mode || 'assisted')

  useEffect(() => {
    setTitle(listing.title)
    setPrice(String(listing.price_mad))
    setLocation(listing.location)
    setCategory(listing.category)
    setDescription(listing.description)
    setProfileId(listing.target_profile_id || '')
    setMode(listing.publish_mode || 'assisted')
  }, [listing])

  const cover = listing.images?.[0] || listing.product?.images?.[0]?.url
  const editable = ['draft', 'failed', 'queued', 'awaiting_review'].includes(listing.status)

  return (
    <Card className="overflow-hidden">
      <div className="grid gap-0 md:grid-cols-[200px_1fr]">
        <div className="relative min-h-48 bg-slate-100">
          {cover ? (
            <img src={cover} alt={listing.title} className="absolute inset-0 h-full w-full object-cover" />
          ) : (
            <div className="absolute inset-0 flex items-center justify-center text-slate-400">
              <Package className="h-8 w-8" />
            </div>
          )}
          <div className="absolute left-3 top-3"><StatusPill status={listing.status} /></div>
          <div className="absolute bottom-2 left-2 rounded-lg bg-slate-950/80 px-2.5 py-1 text-xs font-bold text-white">
            {listing.price_mad} DH
          </div>
        </div>
        <div className="p-5">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <div className="text-xs font-semibold uppercase tracking-[0.14em] text-teal-700">
                {listing.category} · {listing.location} · {listing.publish_mode === 'auto' ? 'Auto' : 'Hybrid review'}
              </div>
              <h3 className="mt-1 text-lg font-bold text-slate-900">{listing.title}</h3>
              <p className="mt-0.5 text-xs text-slate-500">
                Shopify stock: {listing.product?.inventory ?? '—'} · Images: {listing.images?.length || 0}
                {listing.strategy?.provider ? ` · ${listing.strategy.provider}` : ''}
              </p>
            </div>
            {listing.fb_listing_url && (
              <a
                href={listing.fb_listing_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-semibold text-emerald-800 hover:bg-emerald-100"
              >
                Live on Marketplace <ExternalLink className="h-3.5 w-3.5" />
              </a>
            )}
          </div>

          {!editing ? (
            <div dir="auto" className="mt-3 whitespace-pre-line rounded-xl border border-slate-100 bg-slate-50 p-3.5 text-sm leading-6 text-slate-800">
              {listing.description}
            </div>
          ) : (
            <div className="mt-3 space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="text-xs font-semibold text-slate-600">
                  Title
                  <input value={title} onChange={e => setTitle(e.target.value)} className="mt-1 w-full rounded-lg border bg-white px-2.5 py-1.5 text-sm text-slate-900" />
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Price (MAD)
                  <input type="number" value={price} onChange={e => setPrice(e.target.value)} className="mt-1 w-full rounded-lg border bg-white px-2.5 py-1.5 text-sm text-slate-900" />
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  City / Location
                  <input value={location} onChange={e => setLocation(e.target.value)} className="mt-1 w-full rounded-lg border bg-white px-2.5 py-1.5 text-sm text-slate-900" />
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Category
                  <input value={category} onChange={e => setCategory(e.target.value)} className="mt-1 w-full rounded-lg border bg-white px-2.5 py-1.5 text-sm text-slate-900" />
                </label>
              </div>
              <label className="block text-xs font-semibold text-slate-600">
                Description
                <textarea dir="auto" rows={5} value={description} onChange={e => setDescription(e.target.value)} className="mt-1 w-full rounded-lg border bg-white px-2.5 py-1.5 text-sm text-slate-900" />
              </label>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={async () => {
                    await onSave(listing.id, { title, price_mad: Number(price) || 0, location, category, description, target_profile_id: profileId, publish_mode: mode })
                    setEditing(false)
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-slate-900 px-3 py-2 text-xs font-semibold text-white"
                >
                  <Save className="h-3.5 w-3.5" /> Save edits
                </button>
                <button type="button" onClick={() => setEditing(false)} className="rounded-xl border bg-white px-3 py-2 text-xs font-semibold text-slate-600">
                  Cancel
                </button>
              </div>
            </div>
          )}

          {listing.error?.message && (
            <p className="mt-2 text-xs font-medium text-rose-700">Error: {listing.error.message}</p>
          )}

          <div className="mt-4 flex flex-wrap items-center gap-2">
            {editable && (
              <>
                <select
                  aria-label="Target Facebook seller profile"
                  value={profileId}
                  onChange={e => setProfileId(e.target.value)}
                  className="rounded-xl border bg-white px-2.5 py-2 text-xs font-medium text-slate-700"
                >
                  <option value="">Any active profile</option>
                  {profiles.filter(p => p.active).map(p => (
                    <option key={p.asset_id} value={p.asset_id}>{p.name} ({p.status})</option>
                  ))}
                </select>
                <select
                  aria-label="Publish mode"
                  value={mode}
                  onChange={e => setMode(e.target.value === 'auto' ? 'auto' : 'assisted')}
                  className="rounded-xl border bg-white px-2.5 py-2 text-xs font-medium text-slate-700"
                >
                  <option value="assisted">Hybrid (Review in Chrome)</option>
                  <option value="auto">Auto-publish (Opt-in)</option>
                </select>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onQueue(listing.id, { target_profile_id: profileId, publish_mode: mode })}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-teal-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-teal-700 disabled:opacity-50"
                >
                  <Send className="h-3.5 w-3.5" /> {listing.status === 'draft' ? 'Approve & Queue for Extension' : 'Re-push to Extension'}
                </button>
                {!editing && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => setEditing(true)}
                    className="rounded-xl border px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                  >
                    Edit copy
                  </button>
                )}
              </>
            )}
            {listing.status !== 'published' && listing.status !== 'rejected' && (
              <button
                type="button"
                disabled={busy}
                onClick={() => onReject(listing.id)}
                className="inline-flex items-center gap-1 rounded-xl border border-rose-200 px-3 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-50"
              >
                <XCircle className="h-3.5 w-3.5" /> Reject
              </button>
            )}
          </div>
        </div>
      </div>
    </Card>
  )
}

export default function MarketplaceAgentPage() {
  const [authed, setAuthed] = useState<boolean | null>(null)
  const [store, setStore] = useState('irrakids')
  const [tab, setTab] = useState<'dashboard' | 'catalog' | 'chats' | 'settings'>('dashboard')
  const [dashboard, setDashboard] = useState<MarketplaceAgentDashboard | null>(null)
  const [config, setConfig] = useState<MarketplaceAgentConfig | null>(null)
  const [agentKeyInput, setAgentKeyInput] = useState('')
  const [webhookSecretInput, setWebhookSecretInput] = useState('')
  const [catalog, setCatalog] = useState<any[] | null>(null)
  const [conversations, setConversations] = useState<any[]>([])
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    const requested = typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('store') : null
    if (requested) {
      setStore(requested)
    } else {
      try {
        const saved = localStorage.getItem('ptos_store')
        if (saved) setStore(saved)
      } catch {}
    }
    systemHealthMe()
      .then(res => setAuthed(Boolean(res?.data?.admin)))
      .catch(() => setAuthed(false))
  }, [])

  const load = useCallback(async (selectedStore = store) => {
    setBusy('loading')
    setError('')
    try {
      const res = await marketplaceAgentDashboard(selectedStore)
      if (res.data) {
        setDashboard(res.data)
        setConfig(res.data.config)
      }
      const convRes = await marketplaceAgentConversations(selectedStore).catch(() => null)
      if (convRes?.data?.items) {
        setConversations(convRes.data.items)
      }
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || 'Could not load Marketplace Agent'))
    } finally {
      setBusy('')
    }
  }, [store])

  useEffect(() => {
    if (authed) load(store)
  }, [authed, store, load])

  const loadCatalog = useCallback(async () => {
    setBusy('catalog')
    setError('')
    try {
      const res = await marketplaceAgentCatalog(store, 40)
      setCatalog(res.data?.items || [])
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || 'Could not load Shopify catalog'))
    } finally {
      setBusy('')
    }
  }, [store])

  useEffect(() => {
    if (authed && tab === 'catalog' && catalog === null) {
      loadCatalog()
    }
  }, [authed, tab, catalog, loadCatalog])

  async function runAction(name: string, fn: () => Promise<any>, okText: string) {
    setBusy(name)
    setError('')
    setNotice('')
    try {
      await fn()
      setNotice(okText)
      await load(store)
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || 'Action failed'))
    } finally {
      setBusy('')
    }
  }

  if (authed === null) {
    return <div className="flex min-h-screen items-center justify-center bg-slate-50 text-slate-600"><Loader2 className="mr-2 h-5 w-5 animate-spin" /> Loading…</div>
  }
  if (!authed) {
    return <AdminLogin title="Marketplace Agent Control Room" onReady={() => setAuthed(true)} />
  }

  const webhookUrl = typeof window !== 'undefined'
    ? `${window.location.origin}/api/marketplace-agent/webhook/${encodeURIComponent(store)}`
    : `/api/marketplace-agent/webhook/${encodeURIComponent(store)}`

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-3 px-4 py-3 md:px-7">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-teal-600 text-white">
              <Store className="h-5 w-5" />
            </div>
            <div>
              <h1 className="font-bold text-slate-950">Facebook Marketplace Agent</h1>
              <p className="text-xs text-slate-500">Shopify Catalog → Darija Listing Copy → Chattbase Chrome Bridge</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              role="switch"
              aria-checked={Boolean(config?.enabled)}
              disabled={!config || Boolean(busy)}
              onClick={() => runAction('toggle', () => saveMarketplaceAgentConfig(store, { enabled: !config?.enabled }), `Marketplace Agent ${!config?.enabled ? 'enabled' : 'paused'}.`)}
              className={`inline-flex items-center gap-2 rounded-xl border px-3 py-2 text-sm font-semibold transition disabled:opacity-50 ${config?.enabled ? 'border-emerald-300 bg-emerald-50 text-emerald-800' : 'border-slate-300 bg-slate-100 text-slate-600'}`}
            >
              <Power className="h-4 w-4" />
              <span>Agency {config?.enabled ? 'ON' : 'OFF'}</span>
            </button>
            <ShopifyStoreSelect
              disabled={Boolean(busy)}
              value={store}
              onChange={val => {
                setStore(val)
                setCatalog(null)
                try { localStorage.setItem('ptos_store', val) } catch {}
              }}
              className="rounded-xl border bg-white px-3 py-2 text-sm font-medium"
            />
            <button
              type="button"
              aria-label="Refresh"
              disabled={Boolean(busy)}
              onClick={() => load(store)}
              className="rounded-xl border bg-white p-2.5 hover:bg-slate-50"
            >
              <RefreshCcw className={`h-4 w-4 ${busy === 'loading' ? 'animate-spin' : ''}`} />
            </button>
            <Link href="/" className="rounded-xl bg-slate-950 px-4 py-2.5 text-sm font-semibold text-white">Home</Link>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1500px] space-y-6 px-4 py-6 md:px-7">
        <SocialAgentNav current="marketplace" disabled={Boolean(busy)} />

        {notice && (
          <div role="status" className="flex items-center gap-2 rounded-2xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm font-medium text-emerald-800">
            <CheckCircle2 className="h-4 w-4 shrink-0" /> {notice}
          </div>
        )}
        {error && (
          <div role="alert" className="rounded-2xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm font-medium text-rose-800">
            {error}
          </div>
        )}

        <div className="rounded-3xl bg-slate-950 p-6 text-white shadow-lg">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div>
              <div className="text-xs font-semibold uppercase tracking-[0.18em] text-teal-300">CHATTBASE BRIDGE STATUS · {store}</div>
              <h2 className="mt-1 text-xl font-bold">
                {dashboard?.bridge?.connected
                  ? `Connected to Chattbase workspace "${dashboard.bridge.workspace}"`
                  : 'Connect Chattbase Marketplace Channel in Settings'}
              </h2>
              <p className="mt-1 text-sm text-slate-300">
                {dashboard?.bridge?.connected
                  ? `${dashboard.bridge.profiles.length} seller profile(s) · AI mode: ${dashboard.bridge.ai_mode || 'copilot'}`
                  : dashboard?.bridge?.error || 'Generate an Agent API Key in Chattbase → Settings → Channels → Marketplace and paste it here.'}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={Boolean(busy)}
                onClick={() => runAction('draft-one', () => generateMarketplaceListing({ store }), 'Drafted next Shopify product for Facebook Marketplace.')}
                className="inline-flex items-center gap-2 rounded-xl bg-teal-500 px-4 py-2.5 text-xs font-bold text-slate-950 hover:bg-teal-400 disabled:opacity-50"
              >
                {busy === 'draft-one' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />} Draft next product
              </button>
              <button
                type="button"
                disabled={Boolean(busy)}
                onClick={() => runAction('batch', () => generateMarketplaceBatch(store, 3), 'Drafted a batch of 3 Shopify products for Marketplace.')}
                className="inline-flex items-center gap-2 rounded-xl border border-white/20 bg-white/10 px-4 py-2.5 text-xs font-semibold text-white hover:bg-white/20 disabled:opacity-50"
              >
                <Layers className="h-4 w-4" /> Prepare batch (3)
              </button>
              <button
                type="button"
                disabled={Boolean(busy)}
                onClick={() => runAction('sync', () => syncMarketplaceChattbase(store), 'Synced live listing URLs and conversations from Chattbase.')}
                className="inline-flex items-center gap-2 rounded-xl border border-white/20 bg-white/10 px-4 py-2.5 text-xs font-semibold text-white hover:bg-white/20 disabled:opacity-50"
              >
                <RefreshCcw className="h-4 w-4" /> Sync Chattbase
              </button>
            </div>
          </div>
        </div>

        <nav aria-label="Marketplace agent views" className="flex flex-wrap gap-2 border-b border-slate-200 pb-3">
          {([
            ['dashboard', 'Dashboard & Listings', Store],
            ['catalog', 'Shopify Catalog Picker', Package],
            ['chats', `Marketplace Chats (${conversations.length})`, MessageSquare],
            ['settings', 'Bridge & AI Settings', Settings2],
          ] as const).map(([id, label, Icon]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold ${tab === id ? 'bg-slate-950 text-white' : 'bg-white text-slate-600 hover:bg-slate-100'}`}
            >
              <Icon className="h-4 w-4" /> {label}
            </button>
          ))}
        </nav>

        {tab === 'dashboard' && (
          <div className="space-y-6">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <Metric label="Seller Profiles" value={dashboard?.summary?.active_profiles ?? 0} note="Active Chrome profiles in Chattbase" />
              <Metric label="Ready Drafts" value={dashboard?.summary?.drafts ?? 0} note="Awaiting approval before extension queue" />
              <Metric label="Queued / Live" value={`${dashboard?.summary?.queued ?? 0} / ${dashboard?.summary?.published ?? 0}`} note="Extension queue vs published on FB" />
              <Metric label="Marketplace Chats" value={dashboard?.summary?.open_chats ?? 0} note="Synced buyer threads in Chattbase" />
            </div>

            <div className="space-y-4">
              <h3 className="text-sm font-bold uppercase tracking-wider text-slate-500">Marketplace Listing Queue</h3>
              {(dashboard?.listings || []).length === 0 ? (
                <Card className="p-8 text-center text-sm text-slate-500">
                  No Marketplace drafts yet. Click <strong>Draft next product</strong> or pick a product from the <strong>Shopify Catalog Picker</strong> tab.
                </Card>
              ) : (
                (dashboard?.listings || []).map(item => (
                  <ListingCard
                    key={item.id}
                    listing={item}
                    profiles={dashboard?.bridge?.profiles || []}
                    busy={Boolean(busy)}
                    onSave={(id, patch) => runAction('edit', () => updateMarketplaceListing(id, { store, ...patch }), 'Listing draft updated.')}
                    onQueue={(id, patch) => runAction('queue', () => queueMarketplaceListing(id, { store, ...patch }), 'Listing queued in Chattbase for the Chrome extension!')}
                    onReject={id => runAction('reject', () => rejectMarketplaceListing(id, store), 'Listing draft rejected.')}
                  />
                ))
              )}
            </div>
          </div>
        )}

        {tab === 'catalog' && (
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <p className="text-sm text-slate-600">Active in-stock Shopify products ranked by Moroccan season &amp; inventory.</p>
              <button type="button" disabled={Boolean(busy)} onClick={loadCatalog} className="rounded-xl border bg-white px-3 py-2 text-xs font-semibold hover:bg-slate-50">
                Refresh catalog
              </button>
            </div>
            {catalog === null ? (
              <Card className="p-8 text-center text-sm text-slate-500"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" /> Loading Shopify catalog…</Card>
            ) : catalog.length === 0 ? (
              <Card className="p-8 text-center text-sm text-slate-500">No eligible active products found for {store}.</Card>
            ) : (
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {catalog.map(prod => (
                  <Card key={prod.id} className="flex flex-col overflow-hidden">
                    <div className="relative h-48 bg-slate-100">
                      {prod.images?.[0]?.url && <img src={prod.images[0].url} alt={prod.title} className="h-full w-full object-cover" />}
                      <span className="absolute right-2 top-2 rounded-lg bg-slate-950/80 px-2.5 py-1 text-xs font-bold text-white">
                        {prod.price ?? '—'} DH
                      </span>
                    </div>
                    <div className="flex flex-1 flex-col justify-between p-4">
                      <div>
                        <h4 className="font-bold text-slate-900">{prod.title}</h4>
                        <p className="mt-1 text-xs text-slate-500">Stock: {prod.inventory} · Score: {prod.ranking?.score ?? '—'}/100</p>
                      </div>
                      <button
                        type="button"
                        disabled={Boolean(busy)}
                        onClick={() => runAction('draft-prod', async () => {
                          await generateMarketplaceListing({ store, product_id: prod.id })
                          setTab('dashboard')
                        }, `Drafted "${prod.title}" for Facebook Marketplace.`)}
                        className="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-teal-600 px-3 py-2 text-xs font-semibold text-white hover:bg-teal-700 disabled:opacity-50"
                      >
                        <Play className="h-3.5 w-3.5" /> Draft for Marketplace
                      </button>
                    </div>
                  </Card>
                ))}
              </div>
            )}
          </div>
        )}

        {tab === 'chats' && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm text-slate-600">Live Facebook Marketplace buyer conversations synced through Chattbase.</p>
              {config?.chattbase_base_url && (
                <a href={config.chattbase_base_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 rounded-xl bg-slate-950 px-3.5 py-2 text-xs font-semibold text-white">
                  Open Chattbase Inbox <ExternalLink className="h-3.5 w-3.5" />
                </a>
              )}
            </div>
            {conversations.length === 0 ? (
              <Card className="p-8 text-center text-sm text-slate-500">
                No Marketplace chats synced yet. Connect Chattbase in Settings and open Facebook Messenger with the Chrome bridge extension.
              </Card>
            ) : (
              <div className="grid gap-4 md:grid-cols-2">
                {conversations.map(conv => (
                  <Card key={conv.thread_id} className="p-4">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <h4 className="font-bold text-slate-900">{conv.name}</h4>
                        <p className="text-xs text-slate-500">
                          Seller profile: {conv.account_name} {conv.listing_title ? `· ${conv.listing_title}` : ''} {conv.listing_price ? `(${conv.listing_price})` : ''}
                        </p>
                      </div>
                      {conv.pending_outbox_count > 0 && (
                        <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800">
                          {conv.pending_outbox_count} queued
                        </span>
                      )}
                    </div>
                    <p dir="auto" className="mt-3 rounded-xl bg-slate-50 p-3 text-sm text-slate-800">{conv.last_message}</p>
                    <form
                      className="mt-3 flex gap-2"
                      onSubmit={e => {
                        e.preventDefault()
                        const text = (replyDrafts[conv.thread_id] || '').trim()
                        if (!text) return
                        runAction(`reply-${conv.thread_id}`, async () => {
                          await replyMarketplaceConversation(store, conv.thread_id, text)
                          setReplyDrafts(prev => ({ ...prev, [conv.thread_id]: '' }))
                        }, `Reply queued for ${conv.name} via Chattbase extension bridge.`)
                      }}
                    >
                      <input
                        dir="auto"
                        placeholder="Quick reply via Chattbase bridge…"
                        value={replyDrafts[conv.thread_id] || ''}
                        onChange={e => setReplyDrafts(prev => ({ ...prev, [conv.thread_id]: e.target.value }))}
                        className="flex-1 rounded-xl border px-3 py-2 text-sm"
                      />
                      <button type="submit" disabled={Boolean(busy)} className="rounded-xl bg-teal-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-teal-700 disabled:opacity-50">
                        Send
                      </button>
                    </form>
                  </Card>
                ))}
              </div>
            )}
          </div>
        )}

        {tab === 'settings' && config && (
          <form
            className="grid gap-6 lg:grid-cols-2"
            onSubmit={e => {
              e.preventDefault()
              const patch: Record<string, any> = { ...config }
              if (agentKeyInput.trim()) patch.chattbase_agent_key = agentKeyInput.trim()
              if (webhookSecretInput.trim()) patch.chattbase_webhook_secret = webhookSecretInput.trim()
              runAction('save-cfg', async () => {
                await saveMarketplaceAgentConfig(store, patch)
                setAgentKeyInput('')
                setWebhookSecretInput('')
              }, 'Marketplace Agent settings saved.')
            }}
          >
            <Card className="space-y-4 p-6">
              <h3 className="text-base font-bold text-slate-950">Chattbase Bridge Connection</h3>
              <p className="text-xs text-slate-500">Links this store&apos;s Marketplace Agent to your Chattbase Marketplace channel and Chrome extension fleet.</p>
              <label className="block text-xs font-semibold text-slate-600">
                Chattbase Base URL
                <input
                  type="url"
                  placeholder="https://app.chattbase.site"
                  value={config.chattbase_base_url}
                  onChange={e => setConfig({ ...config, chattbase_base_url: e.target.value })}
                  className="mt-1 w-full rounded-xl border px-3 py-2 text-sm"
                />
              </label>
              <label className="block text-xs font-semibold text-slate-600">
                Chattbase Workspace ID
                <input
                  value={config.chattbase_workspace}
                  onChange={e => setConfig({ ...config, chattbase_workspace: e.target.value })}
                  className="mt-1 w-full rounded-xl border px-3 py-2 text-sm"
                />
              </label>
              <label className="block text-xs font-semibold text-slate-600">
                Chattbase Marketplace Agent API Key {config.has_chattbase_agent_key ? '(configured — leave blank to keep)' : ''}
                <input
                  type="password"
                  placeholder="mpa_..."
                  value={agentKeyInput}
                  onChange={e => setAgentKeyInput(e.target.value)}
                  className="mt-1 w-full rounded-xl border px-3 py-2 text-sm"
                />
              </label>
              <label className="block text-xs font-semibold text-slate-600">
                Webhook Signing Secret {config.has_chattbase_webhook_secret ? '(configured — leave blank to keep)' : ''}
                <input
                  type="password"
                  placeholder="Must match secret set in Chattbase"
                  value={webhookSecretInput}
                  onChange={e => setWebhookSecretInput(e.target.value)}
                  className="mt-1 w-full rounded-xl border px-3 py-2 text-sm"
                />
              </label>
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                <div className="text-xs font-semibold text-slate-600">Webhook URL to paste into Chattbase</div>
                <div className="mt-1 flex items-center gap-2">
                  <code className="flex-1 truncate text-xs text-slate-800">{webhookUrl}</code>
                  <button
                    type="button"
                    onClick={() => { navigator.clipboard?.writeText(webhookUrl); setNotice('Webhook URL copied.') }}
                    className="inline-flex items-center gap-1 rounded-lg border bg-white px-2.5 py-1 text-xs font-semibold"
                  >
                    <Copy className="h-3.5 w-3.5" /> Copy
                  </button>
                </div>
              </div>
            </Card>

            <Card className="space-y-4 p-6">
              <h3 className="text-base font-bold text-slate-950">Listing Copy &amp; Publishing Defaults</h3>
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="text-xs font-semibold text-slate-600">
                  Default Publish Mode
                  <select
                    value={config.publish_mode}
                    onChange={e => setConfig({ ...config, publish_mode: e.target.value === 'auto' ? 'auto' : 'assisted' })}
                    className="mt-1 w-full rounded-xl border bg-white px-3 py-2 text-sm"
                  >
                    <option value="assisted">Hybrid (Pre-fill &amp; review in Chrome)</option>
                    <option value="auto">Auto-publish (requires extension opt-in)</option>
                  </select>
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Copy Language
                  <select
                    value={config.copy_language}
                    onChange={e => setConfig({ ...config, copy_language: e.target.value as any })}
                    className="mt-1 w-full rounded-xl border bg-white px-3 py-2 text-sm"
                  >
                    <option value="darija">Moroccan Darija (Arabic script)</option>
                    <option value="fusha">Standard Arabic</option>
                    <option value="french">French</option>
                  </select>
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Default Moroccan City
                  <input value={config.default_city} onChange={e => setConfig({ ...config, default_city: e.target.value })} className="mt-1 w-full rounded-xl border px-3 py-2 text-sm" />
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Default Category
                  <input value={config.default_category} onChange={e => setConfig({ ...config, default_category: e.target.value })} className="mt-1 w-full rounded-xl border px-3 py-2 text-sm" />
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Minimum Stock
                  <input type="number" min={1} value={config.minimum_inventory} onChange={e => setConfig({ ...config, minimum_inventory: Number(e.target.value) })} className="mt-1 w-full rounded-xl border px-3 py-2 text-sm" />
                </label>
                <label className="text-xs font-semibold text-slate-600">
                  Daily Listing Cap
                  <input type="number" min={1} max={30} value={config.daily_listing_cap} onChange={e => setConfig({ ...config, daily_listing_cap: Number(e.target.value) })} className="mt-1 w-full rounded-xl border px-3 py-2 text-sm" />
                </label>
              </div>
              <label className="block text-xs font-semibold text-slate-600">
                Approved Brand / COD Delivery Promises
                <textarea dir="auto" rows={3} value={config.brand_promises} onChange={e => setConfig({ ...config, brand_promises: e.target.value })} className="mt-1 w-full rounded-xl border px-3 py-2 text-sm" />
              </label>
              <label className="block text-xs font-semibold text-slate-600">
                Extra Brand Notes
                <textarea rows={2} value={config.brand_notes} onChange={e => setConfig({ ...config, brand_notes: e.target.value })} className="mt-1 w-full rounded-xl border px-3 py-2 text-sm" />
              </label>
              <button type="submit" disabled={Boolean(busy)} className="inline-flex items-center gap-2 rounded-xl bg-teal-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-teal-700 disabled:opacity-50">
                <Save className="h-4 w-4" /> Save Settings
              </button>
            </Card>
          </form>
        )}
      </main>
    </div>
  )
}
