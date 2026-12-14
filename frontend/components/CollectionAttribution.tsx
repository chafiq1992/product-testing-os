import { useRef, useState } from 'react'
import type { CollectionAttributedOrder, CollectionCampaignOrders, CollectionOrderChannel, CollectionOrderSummary } from '@/lib/api'

const channelLabels: Record<CollectionOrderChannel, string> = {
  storefront: 'Storefront',
  whatsapp: 'WhatsApp',
  unknown: 'Channel unknown',
}

export function CollectionTrackingParameters({ collectionId }: { collectionId: string }){
  const input = useRef<HTMLInputElement>(null)
  const [copyStatus, setCopyStatus] = useState('')
  const parameters = `pt_collection_id=${collectionId}&utm_source=meta&utm_medium=paid_social&utm_campaign={{campaign.id}}&adset_id={{adset.id}}&ad_id={{ad.id}}`
  return (
    <details className="my-2 rounded border bg-white px-3 py-2 text-xs">
      <summary className="cursor-pointer font-medium">Tracking parameters for collection {collectionId}</summary>
      <label className="mt-2 block">
        Paste these into the URL parameters field on a Meta ad linking to this collection.
        <input ref={input} aria-label="Meta ad URL parameters" readOnly value={parameters} onFocus={event=> event.currentTarget.select()}
          className="mt-1 block w-full rounded border px-2 py-1 font-mono" />
      </label>
      <button type="button" className="mt-2 rounded bg-blue-100 px-2 py-1 text-blue-800" onClick={async()=>{
        try{
          await navigator.clipboard.writeText(parameters)
          setCopyStatus('Copied')
        }catch{
          input.current?.focus()
          input.current?.select()
          setCopyStatus('Press Ctrl+C or ⌘C to copy')
        }
      }}>Copy parameters</button>
      <span className="ml-2" role="status">{copyStatus}</span>
      <p className="mt-2 text-slate-600">For ads that open WhatsApp directly, map the campaign before launch. Use a campaign dedicated to this collection so the ad ID in the chat identifies one collection.</p>
    </details>
  )
}

function OrdersTable({ orders, timeZone }: { orders: CollectionAttributedOrder[], timeZone: string }){
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead className="text-slate-600"><tr>
          <th className="p-1">Shopify order</th><th className="p-1">Channel</th><th className="p-1">Collection evidence</th>
          <th className="p-1">Meta ad ID</th><th className="p-1">Processed ({timeZone})</th><th className="p-1">Total</th>
        </tr></thead>
        <tbody>{orders.map(order=>(
          <tr key={String(order.order_id)} className="border-t">
            <td className="p-1">{order.name || order.order_id}</td>
            <td className="p-1">{channelLabels[order.order_channel] || channelLabels.unknown}</td>
            <td className="p-1">{order.attribution_basis === 'campaign_mapping' ? 'Campaign mapping' : 'Recorded collection ID'}</td>
            <td className="p-1 font-mono">{order.ad_id || '—'}</td>
            <td className="p-1">{order.processed_at ? new Date(order.processed_at).toLocaleString(undefined, { timeZone }) : '—'}</td>
            <td className="p-1">{order.total_price ?? '—'} {order.currency || ''}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  )
}

export function CollectionAttribution({ data, detail, timeZone }: { data: CollectionOrderSummary, detail?: CollectionCampaignOrders, timeZone: string }){
  const orderTimeZone = detail?.timezone || data.timezone || timeZone
  return (
    <section aria-label="Collection attribution" className="rounded border bg-white p-3 text-xs">
      <div className="mb-1 font-semibold text-slate-800">{data.source_count} tracked orders for this campaign and collection</div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-600">
        {Object.entries(channelLabels).map(([key, label])=>(
          <span key={key}>{label} <b>{data.channel_counts[key as CollectionOrderChannel]}</b></span>
        ))}
      </div>
      <p className="mt-2 text-slate-600">
        Store-wide, <b>{data.tagged_collection_count}</b> orders recorded this collection ID during the selected dates.
        {' '}Of those, <b>{data.collection_only_count}</b> have no recorded campaign, ad set or ad ID
        {data.collection_only_channels?.whatsapp > 0 ? ` (${data.collection_only_channels.whatsapp} via WhatsApp)` : ''}.
      </p>
      {data.unattributed_whatsapp_count > 0 && (
        <p className="mt-1 text-slate-600">
          Across this store, {data.unattributed_whatsapp_count} WhatsApp orders have no collection or ad source. They are excluded from attributed totals.
        </p>
      )}
      {detail && detail.orders.length > 0 && (
        <details className="mt-2 rounded border p-2">
          <summary className="cursor-pointer font-medium">View tracked orders</summary>
          <OrdersTable orders={detail.orders} timeZone={orderTimeZone} />
        </details>
      )}
      {detail && detail.product_ids.length > 0 && (
        <details className="mt-2 rounded border p-2">
          <summary className="cursor-pointer font-medium">Collection products in tracked orders</summary>
          <p className="my-2 text-slate-600">An order with two products appears under both. The campaign total counts it once.</p>
          {detail.product_ids.map(id=>{
            const product = detail.products[id]
            return (
              <details key={id} className="border-t px-1 py-1.5">
                <summary className="cursor-pointer">Product {id} · {product.count} orders</summary>
                {product.count > 0 ? <OrdersTable orders={product.orders} timeZone={orderTimeZone} /> : <p className="p-1 text-slate-600">No tracked orders contain this product.</p>}
              </details>
            )
          })}
        </details>
      )}
    </section>
  )
}
