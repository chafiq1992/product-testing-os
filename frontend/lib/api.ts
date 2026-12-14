import axios from 'axios'
import { embeddedWorkspace } from './sendoEmbed'
// When the frontend is served by FastAPI on the same domain we can use a relative URL.
const base = process.env.NEXT_PUBLIC_API_BASE_URL || ''

// De-dupe identical in-flight requests (prevents duplicate expensive API calls on re-render).
const __inflight = new Map<string, Promise<any>>()
function __stableStringify(obj: any): string {
  try{
    if(obj==null) return ''
    if(typeof obj !== 'object') return String(obj)
    const seen = new WeakSet()
    const sorter = (v: any): any => {
      if(v==null) return v
      if(typeof v !== 'object') return v
      if(seen.has(v)) return '[Circular]'
      seen.add(v)
      if(Array.isArray(v)) return v.map(sorter)
      const out: any = {}
      for(const k of Object.keys(v).sort()){
        out[k] = sorter(v[k])
      }
      return out
    }
    return JSON.stringify(sorter(obj))
  }catch{
    try{ return JSON.stringify(obj) }catch{ return String(obj) }
  }
}
function __dedupe<T>(key: string, fn: ()=>Promise<T>): Promise<T> {
  const hit = __inflight.get(key)
  if(hit) return hit as Promise<T>
  const p = fn().finally(()=> { __inflight.delete(key) })
  __inflight.set(key, p as any)
  return p
}
function normalizeStoreValue(value?: string | null): string | undefined {
  const v = String(value || '').trim().toLowerCase()
  if(!v) return undefined
  return v === 'nouralibas' ? 'irrakids' : v
}
function selectedStore(){
  try{
    if(typeof window==='undefined') return undefined
    // Embedded for a Sendo merchant: always and only that merchant's workspace.
    const workspace = embeddedWorkspace()
    if(workspace) return workspace
    // Check multi-store key first, fall back to legacy single key
    const multi = localStorage.getItem('ptos_stores_multi')
    if(multi){
      try{ const arr = JSON.parse(multi); if(Array.isArray(arr) && arr.length) return normalizeStoreValue(arr[0]) }catch{}
    }
    return normalizeStoreValue(localStorage.getItem('ptos_store'))
  }catch{ return undefined }
}
function confirmationToken(){
  try{ return typeof window!=='undefined'? (localStorage.getItem('ptos_confirmation_token')||'') : '' }catch{ return '' }
}
function confirmationHeaders(){
  const tok = confirmationToken()
  return tok? { Authorization: `Bearer ${tok}` } : {}
}

// -------- Confirmation (Order confirmation team) --------
export async function confirmationLogin(payload:{ email: string, password: string, remember?: boolean, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/confirmation/login`, body)
  return data as { data?: { token: string, agent: { email: string, name?: string|null } }, error?: string }
}

export async function confirmationListOrders(payload:{ store?: string, limit?: number, page_info?: string|null }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/confirmation/orders`, body, { headers: { ...confirmationHeaders() } })
  return data as { data?: { orders: any[], next_page_info?: string|null, prev_page_info?: string|null }, error?: string }
}

export async function confirmationOrderAction(payload:{ store?: string, order_id: string, action: 'phone'|'whatsapp'|'confirm', date?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/confirmation/order/action`, body, { headers: { ...confirmationHeaders() } })
  return data as { data?: { tags: string[], cod?: string }, error?: string }
}

export async function confirmationStats(payload?:{ store?: string }){
  const store = payload?.store ?? selectedStore()
  const qp = store? `?store=${encodeURIComponent(store)}` : ''
  const {data} = await axios.get(`${base}/api/confirmation/stats${qp}`, { headers: { ...confirmationHeaders() } })
  return data as { data?: Record<string, number>, error?: string }
}

export async function confirmationAgentAnalytics(payload?:{ store?: string }){
  const store = payload?.store ?? selectedStore()
  const qp = store? `?store=${encodeURIComponent(store)}` : ''
  const {data} = await axios.get(`${base}/api/confirmation/agent/analytics${qp}`, { headers: { ...confirmationHeaders() } })
  return data as {
    data?: {
      assigned_total?: number,
      n1?: number,
      n2?: number,
      n3?: number,
      any_n?: number,
      no_n?: number,
      all_n?: number,
      unassigned_total?: number,
      confirmed_total?: number,
      truncated?: boolean,
    },
    error?: string
  }
}

// -------- Confirmation Admin --------
function confirmationAdminToken(){
  try{ return typeof window!=='undefined'? (localStorage.getItem('ptos_confirmation_admin_token')||'') : '' }catch{ return '' }
}
function confirmationAdminHeaders(){
  const tok = confirmationAdminToken()
  return tok? { Authorization: `Bearer ${tok}` } : {}
}

export async function confirmationAdminLogin(payload:{ email: string, password: string, remember?: boolean }){
  const {data} = await axios.post(`${base}/api/confirmation/admin/login`, payload)
  return data as { data?: { token: string, admin: { email: string, name?: string|null } }, error?: string }
}

export async function confirmationAdminUsersList(payload?:{ store?: string }){
  const store = payload?.store ?? selectedStore()
  const qp = store? `?store=${encodeURIComponent(store)}` : ''
  const {data} = await axios.get(`${base}/api/confirmation/admin/users${qp}`, { headers: { ...confirmationAdminHeaders() } })
  return data as { data?: Array<{ email: string, name?: string|null, tags?: string[] }>, error?: string }
}

export async function confirmationAdminUserUpsert(payload:{ store?: string, email: string, name?: string, password?: string, tags?: string[]|string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/confirmation/admin/users/upsert`, body, { headers: { ...confirmationAdminHeaders() } })
  return data as { data?: { email: string, name?: string|null, tags?: string[], generated_password?: string|null }, error?: string }
}

export async function confirmationAdminUserDelete(payload:{ store?: string, email: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/confirmation/admin/users/delete`, body, { headers: { ...confirmationAdminHeaders() } })
  return data as { data?: { ok: boolean }, error?: string }
}

export async function confirmationAdminUserResetPassword(payload:{ store?: string, email: string, password?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/confirmation/admin/users/reset_password`, body, { headers: { ...confirmationAdminHeaders() } })
  return data as { data?: { email: string, generated_password?: string|null }, error?: string }
}

export async function confirmationAdminAnalytics(payload?:{ store?: string, days?: number }){
  const store = payload?.store ?? selectedStore()
  const days = payload?.days
  const parts: string[] = []
  if(store) parts.push(`store=${encodeURIComponent(store)}`)
  if(typeof days === 'number') parts.push(`days=${days}`)
  const qp = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/confirmation/admin/analytics${qp}`, { headers: { ...confirmationAdminHeaders() } })
  return data as { data?: { totals: {confirm:number, phone:number, whatsapp:number}, agents: Record<string, {confirm:number, phone:number, whatsapp:number, last_at?: string|null}>, daily: Array<{date:string, confirm:number, phone:number, whatsapp:number}> }, error?: string }
}
export async function launchTest(payload:{audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, images?:File[], targeting?:any, advantage_plus?:boolean, adset_budget?:number, model?:string, angles_prompt?:string, title_desc_prompt?:string, landing_copy_prompt?:string, sizes?:string[], colors?:string[] }){
  const form = new FormData()
  form.append('audience', payload.audience)
  form.append('benefits', JSON.stringify(payload.benefits))
  form.append('pain_points', JSON.stringify(payload.pain_points))
  if(payload.base_price!=null) form.append('base_price', String(payload.base_price))
  if(payload.title) form.append('title', payload.title)
  if(Array.isArray(payload.sizes)) form.append('sizes', JSON.stringify(payload.sizes))
  if(Array.isArray(payload.colors)) form.append('colors', JSON.stringify(payload.colors))
  if(payload.targeting) form.append('targeting', typeof payload.targeting==='string'? payload.targeting : JSON.stringify(payload.targeting))
  if(typeof payload.advantage_plus==='boolean') form.append('advantage_plus', String(payload.advantage_plus))
  if(typeof payload.adset_budget==='number') form.append('adset_budget', String(payload.adset_budget))
  if(payload.model) form.append('model', payload.model)
  if(payload.angles_prompt) form.append('angles_prompt', payload.angles_prompt)
  if(payload.title_desc_prompt) form.append('title_desc_prompt', payload.title_desc_prompt)
  if(payload.landing_copy_prompt) form.append('landing_copy_prompt', payload.landing_copy_prompt)
  for(const f of (payload.images||[])) form.append('images', f)
  const {data} = await axios.post(`${base}/api/tests`, form, { headers:{'Content-Type':'multipart/form-data'} })
  return data as { test_id:string, status:string }
}

export async function getTest(id: string){
  const {data} = await axios.get(`${base}/api/tests/${id}`)
  return data as { id:string, status:string, page_url?:string|null, campaign_id?:string|null, error?:any|null, payload?:any|null, result?:any|null }
}

export async function getTestSlim(id: string){
  const {data} = await axios.get(`${base}/api/tests/${id}?slim=1`)
  return data as { id:string, status:string, page_url?:string|null, payload?:any|null, created_at?:string }
}

export async function listTests(limit?: number){
  const q = typeof limit==='number'? `?limit=${limit}` : ''
  const {data} = await axios.get(`${base}/api/tests${q}`)
  return data as { data: Array<{ id:string, status:string, page_url?:string|null, payload?:any|null, result?:any|null, created_at?:string, card_image?:string }>, error?:string }
}

export async function saveDraft(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[] },
  image_urls?: string[],
  flow?: any,
  ui?: any,
  prompts?: { angles_prompt?:string, title_desc_prompt?:string, landing_copy_prompt?:string },
  settings?: { flow_type?: 'product'|'ads'|'promotion', model?:string, advantage_plus?:boolean, adset_budget?:number, targeting?:any, countries?:string[], saved_audience_id?:string, store?: string },
  ads?: any,
  card_image?: string,
}){
  const body = { ...payload, settings: { ...(payload.settings||{}), store: (payload as any)?.settings?.store ?? selectedStore() } }
  const {data} = await axios.post(`${base}/api/flows/draft`, body)
  return data as { id:string, status:string }
}

export async function updateDraft(id: string, payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[] },
  image_urls?: string[],
  flow?: any,
  ui?: any,
  prompts?: { angles_prompt?:string, title_desc_prompt?:string, landing_copy_prompt?:string },
  settings?: { flow_type?: 'product'|'ads'|'promotion', model?:string, advantage_plus?:boolean, adset_budget?:number, targeting?:any, countries?:string[], saved_audience_id?:string, store?: string },
  ads?: any,
  card_image?: string,
}){
  const body = { ...payload, settings: { ...(payload.settings||{}), store: (payload as any)?.settings?.store ?? selectedStore() } }
  const {data} = await axios.put(`${base}/api/flows/draft/${id}`, body)
  return data as { id:string, status:string }
}

// Structured flows API
export async function getFlow(id: string){
  const {data} = await axios.get(`${base}/api/flows/${id}`)
  return data as { id:string, status:string, title?:string|null, card_image?:string|null, page_url?:string|null, product?:any, flow?:any, ui?:any, prompts?:any, settings?:any, ads?:any, created_at?:string }
}
export async function listFlows(limit?: number, store?: string){
  const parts: string[] = []
  if(typeof limit==='number') parts.push(`limit=${limit}`)
  const s = (store||selectedStore())
  if(s) parts.push(`store=${encodeURIComponent(s)}`)
  const q = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/flows${q}`)
  return data as { data: Array<{ id:string, status:string, title?:string|null, card_image?:string|null, page_url?:string|null, created_at?:string, flow_type?: 'product'|'ads'|'promotion', store?: string }>, error?:string }
}

export async function deleteFlow(id: string){
  const {data} = await axios.delete(`${base}/api/flows/${id}`)
  return data as { ok?: boolean, error?: string }
}

export async function fetchSavedAudiences(){
  const {data} = await axios.get(`${base}/api/meta/audiences`)
  return data as { data: Array<{id:string,name:string,description?:string}>, error?:string }
}

// Ads automation (background)
export async function launchAdsAutomation(payload:{
  flow_id: string,
  landing_url?: string,
  source_image?: string,
  num_angles?: number,
  prompts?: { analyze_landing_prompt?:string, angles_prompt?:string, headlines_prompt?:string, copies_prompt?:string, gemini_ad_prompt?:string },
  model?: string,
}){
  const {data} = await axios.post(`${base}/api/flows/ads/launch`, payload)
  return data as { flow_id?: string, status?: string, error?: string }
}

// LLM interactive endpoints
export async function llmGenerateAngles(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[], target_category?:string },
  num_angles:number,
  model?:string,
  prompt?:string
}){
  const {data} = await axios.post(`${base}/api/llm/angles`, payload)
  return data as { angles: any[] }
}

export async function llmTitleDescription(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[], target_category?:string },
  angle:any,
  prompt?:string,
  model?:string,
  image_urls?:string[]
}){
  const {data} = await axios.post(`${base}/api/llm/title_desc`, payload)
  return data as { title:string, description:string }
}

export async function llmLandingCopy(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[], target_category?:string },
  angle?:any,
  title?:string,
  description?:string,
  model?:string,
  image_urls?: string[],
  prompt?:string,
  product_url?: string,
  product_handle?: string,
}){
  const {data} = await axios.post(`${base}/api/llm/landing_copy`, payload)
  return data as { headline?:string, subheadline?:string, sections?:any[], faq?:any[], cta?:string, html?:string }
}

export async function llmAnalyzeLandingPage(payload:{ url:string, model?:string, prompt?:string }){
  const {data} = await axios.post(`${base}/api/llm/analyze_landing_page`, payload)
  return data as { url:string, title?:string, benefits?:string[], pain_points?:string[], offers?:string[], emotions?:string[], angles?: any[], images?: string[], prompt_used?: string, error?: string }
}

export async function shopifyCreateFromCopy(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[], target_category?:string },
  angle?:any,
  title:string,
  description:string,
  landing_copy:any,
  image_urls?:string[]
}){
  const {data} = await axios.post(`${base}/api/shopify/create_from_copy`, { ...payload, store: selectedStore() })
  return data as { page_url?:string|null, test_id?:string }
}

export async function metaLaunchFromPage(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[], target_category?:string },
  page_url:string,
  creatives?:any[]
}){
  const {data} = await axios.post(`${base}/api/meta/launch_from_page`, payload)
  return data as { campaign_id?:string|null, error?:string }
}

export async function metaDraftImageCampaign(payload:{
  headline: string,
  primary_text: string,
  description?: string,
  image_url: string,
  landing_url: string,
  call_to_action?: string,
  adset_budget?: number,
  targeting?: any,
  saved_audience_id?: string,
  campaign_name?: string,
  adset_name?: string,
  ad_name?: string,
  creative_name?: string,
  title?: string
}){
  const {data} = await axios.post(`${base}/api/meta/draft_image_campaign`, payload)
  return data as { campaign_id?: string, adsets?: { adset_id: string, ad_id: string, creative_id: string }[], requests?: any[], error?: string }
}

export async function metaDraftCarouselCampaign(payload:{
  primary_text: string,
  landing_url: string,
  cards: { image_url: string, headline?: string, description?: string, link?: string, call_to_action?: string }[],
  call_to_action?: string,
  adset_budget?: number,
  targeting?: any,
  saved_audience_id?: string,
  campaign_name?: string,
  adset_name?: string,
  ad_name?: string,
  creative_name?: string,
  title?: string
}){
  const {data} = await axios.post(`${base}/api/meta/draft_carousel_campaign`, payload)
  return data as { campaign_id?: string, adsets?: { adset_id: string, ad_id: string, creative_id: string }[], requests?: any[], error?: string }
}

export async function uploadImages(files: File[]){
  const form = new FormData()
  for(const f of (files||[])) form.append('files', f)
  const {data} = await axios.post(`${base}/api/uploads`, form, { headers:{'Content-Type':'multipart/form-data'} })
  return data as { urls: string[] }
}

export async function shopifyUploadProductImages(payload:{
  product_gid: string,
  image_urls: string[],
  title?: string,
  description?: string,
  landing_copy?: any
}){
  const {data} = await axios.post(`${base}/api/shopify/upload_images`, { ...payload, store: selectedStore() })
  return data as { urls: string[], images?: any[] }
}

export async function shopifyCreateProductFromTitleDesc(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, sizes?:string[], colors?:string[], target_category?:string, track_quantity?: boolean, quantity?: number, variants?: any[] },
  angle?: any,
  title: string,
  description?: string
}){
  const {data} = await axios.post(`${base}/api/shopify/product_create_from_title_desc`, { ...payload, store: selectedStore() })
  return data as { product_gid?: string, handle?: string, report?: { ok?: boolean, options_updated?:{size_count:number,color_count:number}, variants_created?: number, inventory_items_updated?: number, skipped?: {field:string, reason:string}[], errors?: string[] }, error?: string }
}

export async function shopifyUpdateDescription(payload:{ product_gid:string, description_html:string }){
  const {data} = await axios.post(`${base}/api/shopify/update_description`, { ...payload, store: selectedStore() })
  return data as { product_gid?: string, handle?: string }
}

export async function shopifyUpdateTitle(payload:{ product_gid:string, title:string }){
  const {data} = await axios.post(`${base}/api/shopify/update_title`, { ...payload, store: selectedStore() })
  return data as { product_gid?: string, handle?: string }
}

export async function shopifyCreatePageFromCopy(payload:{
  title: string,
  landing_copy: any,
  image_urls?: string[],
  product_gid?: string,
}){
  const {data} = await axios.post(`${base}/api/shopify/create_page_from_copy`, { ...payload, store: selectedStore() })
  const page_url = (data as any)?.page_url ?? (data as any)?.url ?? undefined
  return { page_url } as { page_url?: string }
}

export async function shopifyConfigureVariants(payload:{ product_gid:string, base_price?:number, sizes?:string[], colors?:string[], track_quantity?: boolean, quantity?: number, variants?: any[] }){
  const {data} = await axios.post(`${base}/api/shopify/configure_variants`, { ...payload, store: selectedStore() })
  return data as { ok?: boolean, options_updated?:{size_count:number,color_count:number}, variants_created?: number, inventory_items_updated?: number, skipped?: {field:string, reason:string}[], errors?: string[] }
}

export async function shopifyUploadProductFiles(payload:{
  product_gid: string,
  files: File[],
  title?: string,
  description?: string,
  landing_copy?: any
}){
  const form = new FormData()
  form.append('product_gid', payload.product_gid)
  if(payload.title) form.append('title', payload.title)
  if(payload.description) form.append('description', payload.description)
  if(payload.landing_copy) form.append('landing_copy', JSON.stringify(payload.landing_copy))
  const s = selectedStore(); if(s) form.append('store', s)
  for(const f of (payload.files||[])) form.append('files', f)
  const {data} = await axios.post(`${base}/api/shopify/upload_files`, form, { headers:{'Content-Type':'multipart/form-data'} })
  return data as { urls: string[], images?: any[], per_image?: any[] }
}

// Shopify: list product IDs in a collection
export async function shopifyCollectionProducts(payload:{ collection_id: string, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/shopify/collection_products`, body)
  return data as { data: { product_ids: string[] }, error?: string }
}

// Campaign mappings (persist manual product/collection IDs per campaign row)
export async function campaignMappingsList(store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/campaign_mappings${q}`)
  return data as { data: Record<string, { kind:'product'|'collection', id:string, store?:string }>, error?: string }
}

export async function campaignMappingUpsert(payload:{ campaign_key:string, kind:'product'|'collection', id:string, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/campaign_mappings`, body)
  return data as { data?: { store?:string, campaign_key:string, kind:'product'|'collection', id:string }, error?: string }
}

export async function campaignMappingDelete(campaignKey: string, store: string){
  const {data} = await axios.delete(`${base}/api/campaign_mappings`, { params: { campaign_key: campaignKey, store } })
  return data as { data?: { deleted: boolean }, error?: string }
}

// Campaign meta (supplier fields + timeline)
export type CampaignMetaRecord = {
  ads_analysis_signal?: Pick<CampaignAnalysisResult, 'product_signal' | 'confidence_level' | 'date_range' | 'analyzed_at'>,
  supplier_name?: string,
  supplier_alt_name?: string,
  supply_available?: string,
  owner?: string,
  timeline?: Array<{ text:string, at:string }>,
  life_activity_days?: Record<string, { actions: number, notes: number }>,
  product_life_checks?: Record<string, any>,
  timeline_entries?: number,
  incomplete_tasks?: number,
}

export async function campaignMetaList(store?: string, includeTimeline = false){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  params.push(`include_timeline=${includeTimeline ? 'true' : 'false'}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/campaign_meta${q}`)
  return data as { data: Record<string, CampaignMetaRecord>, error?: string }
}

export async function campaignMetaGet(campaignKey: string, store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/campaign_meta/${encodeURIComponent(campaignKey)}${q}`)
  return data as { data: CampaignMetaRecord, error?: string }
}

export async function campaignMetaUpsert(payload:{ campaign_key:string, supplier_name?:string, supplier_alt_name?:string, supply_available?:string, owner?:string, timeline?: Array<{ text:string, at:string }>, product_life_checks?: Record<string, any>, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/campaign_meta`, body)
  return data as { data?: { supplier_name?: string, supplier_alt_name?: string, owner?: string, timeline?: Array<{ text:string, at:string }> }, error?: string }
}

export async function campaignTimelineAdd(payload:{ campaign_key:string, text:string, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/campaign_meta/timeline`, body)
  return data as { data?: { supplier_name?: string, supplier_alt_name?: string, timeline?: Array<{ text:string, at:string }> }, error?: string }
}

// Gemini image generation (ad image from source image + prompt)
export async function geminiGenerateAdImages(payload:{ image_url:string, prompt:string, num_images?:number, neutral_background?: boolean }){
  const {data} = await axios.post(`${base}/api/gemini/ad_image`, payload)
  return data as { images: string[], prompt: string, input_image_url: string, error?: string }
}

export async function geminiGeneratePromotionalSet(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, currency?:string, sizes?:string[], colors?:string[], target_category?:string },
  angles: any[],
  image_url: string,
  count?: number
}){
  const {data} = await axios.post(`${base}/api/gemini/promotional_set`, payload)
  return data as { items: { prompt:string, image:string }[], model: string, input_image_url: string, error?: string }
}

// Gemini variant-set generation (per-variant images + composite)
export async function geminiGenerateVariantSet(payload:{ image_url:string, style_prompt?:string, max_variants?:number }){
  const {data} = await axios.post(`${base}/api/gemini/variant_set`, payload)
  return data as { items: Array<{ kind:'variant'|'composite', name?:string, description?:string, image:string, prompt:string }>, model: string, input_image_url: string, error?: string }
}

// Gemini feature/benefit close-up set
export async function geminiGenerateFeatureBenefitSet(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, currency?:string, sizes?:string[], colors?:string[], target_category?:string },
  image_url: string,
  count?: number
}){
  const {data} = await axios.post(`${base}/api/gemini/feature_benefit_set`, payload)
  return data as { items: { prompt:string, image:string }[], model: string, input_image_url: string, error?: string }
}

// Gemini prompt suggestion (no generation)
export async function geminiSuggestPrompts(payload:{
  product:{ audience:string, benefits:string[], pain_points:string[], base_price?:number, title?:string, currency?:string, sizes?:string[], colors?:string[] },
  image_url: string,
  include_feature_benefit?: boolean,
  max_variants?: number,
}){
  const {data} = await axios.post(`${base}/api/gemini/suggest_prompts`, {
    product: payload.product,
    image_url: payload.image_url,
    include_feature_benefit: payload.include_feature_benefit,
    max_variants: payload.max_variants,
  })
  return data as { input_image_url: string, ad_prompt: string, variant_prompts: { name:string, description?:string, prompt:string }[], feature_prompts: string[], error?: string }
}

// Agent SDK (experimental). Execute a tool-calling loop with chat messages.
export async function agentExecute(payload:{ messages: any[], model?: string }){
  const {data} = await axios.post(`${base}/api/agent/execute`, payload)
  return data as { text?: string, messages?: any[], error?: string }
}

// Ads Agent (separate endpoint)
export async function agentAdsExecute(payload:{ messages: any[], model?: string }){
  const {data} = await axios.post(`${base}/api/agent/ads/execute`, payload)
  return data as { text?: string, messages?: any[], error?: string }
}

// Translation API
export async function translateTexts(payload:{ texts: string[], target: 'ar'|'fr'|'ary', locale?: string, domain?: string, model?: string }){
  const {data} = await axios.post(`${base}/api/translate`, payload)
  return data as { translations: string[], target: string, error?: string }
}

// -------- Agents & Runs --------
export async function agentsList(limit?: number){
  const q = typeof limit==='number'? `?limit=${limit}` : ''
  const {data} = await axios.get(`${base}/api/agents${q}`)
  return data as { data: Array<{ id:string, name:string, description?:string, created_at?:string }>, error?: string }
}

export async function agentCreate(payload:{ id:string, name:string, description?:string, instruction?:string, output_pref?:string }){
  const {data} = await axios.post(`${base}/api/agents`, payload)
  return data as { ok?: boolean, id?: string, error?: string }
}

export async function agentGet(agent_id: string){
  const {data} = await axios.get(`${base}/api/agents/${agent_id}`)
  return data as { id:string, name:string, description?:string, instruction?:string, output_pref?:string }
}

export async function agentUpdate(agent_id: string, payload:{ name?:string, description?:string, instruction?:string, output_pref?:string }){
  const {data} = await axios.put(`${base}/api/agents/${agent_id}`, payload)
  return data as { ok?: boolean, error?: string }
}

export async function agentRunsList(agent_id: string, limit?: number){
  const q = typeof limit==='number'? `?limit=${limit}` : ''
  const {data} = await axios.get(`${base}/api/agents/${agent_id}/runs${q}`)
  return data as { data: Array<{ id:string, title?:string, status?:string, created_at?:string }>, error?: string }
}

export async function agentRunCreate(agent_id: string, payload:{ title?:string, status?:string, input?: any }){
  const {data} = await axios.post(`${base}/api/agents/${agent_id}/runs`, payload)
  return data as { id?: string, error?: string }
}

export async function agentRunUpdate(agent_id: string, run_id: string, payload:{ title?:string, status?:string, input?: any, output?: any, messages?: any[] }){
  const {data} = await axios.put(`${base}/api/agents/${agent_id}/runs/${run_id}`, payload)
  return data as { ok?: boolean, error?: string }
}

export async function agentRunGet(agent_id: string, run_id: string){
  const {data} = await axios.get(`${base}/api/agents/${agent_id}/runs/${run_id}`)
  return data as { id:string, agent_id:string, status?:string, title?:string, input?: any, output?: any, messages?: any[] }
}

// Generate angles from url/text using server aggregation
export async function agentAnglesGenerate(payload:{ url?: string, text?: string, model?: string }){
  const { data } = await axios.post(`${base}/api/agent/angles`, payload)
  return data as { angles: { angle_title:string, headlines:string[], ad_copies:string[] }[], error?: string }
}

// Extract product inputs from a single product image (OpenAI multimodal)
export async function productFromImage(payload:{ image_url:string, model?:string, target_category?: string }){
  const {data} = await axios.post(`${base}/api/llm/product_from_image`, payload)
  return data as { product?: { title?:string, audience?:string, benefits?:string[], pain_points?:string[], colors?:string[], sizes?:string[], variants?:{name:string, description?:string}[] }, input_image_url?: string, error?: string }
}

// Extended: Gemini variant-set with explicit variant descriptions
export async function geminiGenerateVariantSetWithDescriptions(payload:{ image_url:string, style_prompt?:string, max_variants?:number, variant_descriptions?:{name:string, description?:string}[] }){
  const {data} = await axios.post(`${base}/api/gemini/variant_set`, payload)
  return data as { items: Array<{ kind:'variant'|'composite', name?:string, description?:string, image:string, prompt:string }>, model: string, input_image_url: string, error?: string }
}

// -------- App-wide prompts (global defaults) --------
export async function getGlobalPrompts(){
  const {data} = await axios.get(`${base}/api/prompts`)
  // API returns a plain object mapping keys to strings
  return data as { [key:string]: string }
}

export async function setGlobalPrompts(payload:{ angles_prompt?:string, title_desc_prompt?:string, landing_copy_prompt?:string, gemini_ad_prompt?:string, gemini_variant_style_prompt?:string }){
  const {data} = await axios.post(`${base}/api/prompts`, payload)
  return data as { [key:string]: string }
}

export type ProductDeliveryIssue = {
  order_id: string
  order_name: string
  variants: string[]
  kind: 'product' | 'delivery' | 'queue' | 'unattributed' | 'unmatched'
  status: string
  reasons: string[]
  notes: string[]
  occurred_at: string | null
}

type ProductDeliveryScope = { store: string, product_id: string, start: string, end: string }

export type ProductDeliveryReport = ProductDeliveryScope & {
  shop_domain: string
  as_of: string
  delivery_available: boolean
  warning: string | null
  summary: {
    received: number
    fulfilled: number
    cancelled: number
    unfulfilled: number
    partially_fulfilled: number
    tracked: number | null
    delivered: number | null
    adverse: number | null
    in_progress: number | null
    queued: number | null
    queue_errors: number | null
    unmatched: number | null
    product_complaints: number | null
  }
  issues: ProductDeliveryIssue[]
}

export async function fetchProductDeliveryIssues(scope: ProductDeliveryScope, signal: AbortSignal) {
  const { data } = await axios.post<{ data?: ProductDeliveryReport, error?: string }>(
    `${base}/api/ads-management/product-delivery-issues`, scope, { signal },
  )
  if (!data.data || data.error) throw new Error(data.error || 'The product delivery report was empty.')
  return data.data
}

// Ads Management: aggregated bundle endpoint (single request for all data)
export type AdsManagementBundle = {
  campaigns: MetaCampaignRow[],
  mappings: Record<string, { kind: 'product'|'collection', id: string, store?: string }>,
  campaign_meta: Record<string, CampaignMetaRecord>,
  ad_account?: { id?: string, name?: string },
  product_life_instructions: { phases: Record<string, string[]> },
}
export async function fetchAdsManagementBundle(payload: {
  date_preset?: string,
  ad_account?: string,
  store?: string,
  start?: string,
  end?: string,
  profit_only?: boolean,
}){
  const url = `${base}/api/ads-management/bundle`
  const body = { ...payload, store: payload.store ?? selectedStore() }
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body, { timeout: 60000 })
    return data as { data?: AdsManagementBundle, error?: string }
  })
}

// Meta Ads: list active campaigns with insights
export type MetaCampaignRow = {
  campaign_id?: string,
  name?: string,
  spend: number,
  purchases: number,
  cpp?: number|null,
  ctr?: number|null,
  add_to_cart: number,
  status?: string|null,
  created_time?: string|null,
}
export async function fetchMetaCampaigns(datePreset?: string, adAccount?: string, range?: { start?: string, end?: string }, profitOnly?: boolean){
  const parts: string[] = []
  if(datePreset) parts.push(`date_preset=${encodeURIComponent(datePreset)}`)
  if(adAccount) parts.push(`ad_account=${encodeURIComponent(adAccount)}`)
  if(range?.start && range?.end){ parts.push(`start=${encodeURIComponent(range.start)}`); parts.push(`end=${encodeURIComponent(range.end)}`) }
  if(profitOnly) parts.push('profit_only=true')
  const s = selectedStore()
  if(s) parts.push(`store=${encodeURIComponent(s)}`)
  const qp = parts.length? `?${parts.join('&')}` : ''
  const url = `${base}/api/meta/campaigns${qp}`
  return __dedupe(`GET ${url}`, async ()=>{
    const {data} = await axios.get(url)
    return data as { data: MetaCampaignRow[], error?: string }
  })
}

// Ad account persistence per store
export async function metaGetAdAccount(store?: string){
  const parts: string[] = []
  const s = store ?? selectedStore()
  if(s) parts.push(`store=${encodeURIComponent(s)}`)
  const qp = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/meta/ad_account${qp}`)
  return data as { data?: { id?: string, name?: string }, error?: string }
}

export async function metaSetAdAccount(payload:{ id:string, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/meta/ad_account`, body)
  return data as { data?: { id?: string, name?: string }, error?: string }
}

export async function metaListAdAccounts(store?: string | string[]){
  const s = store ?? selectedStore()
  const query = Array.isArray(s) ? `stores=${encodeURIComponent(s.join(','))}` : s ? `store=${encodeURIComponent(s)}` : ''
  const {data} = await axios.get(`${base}/api/meta/ad_accounts${query ? `?${query}` : ''}`)
  return data as { data: Array<{ id:string, name:string, account_status?: number, store?: string }>, connected?: boolean, error?: string }
}

// Timezone Meta uses for an ad account's days (the ads manager's reporting clock)
export async function metaAdAccountTimezone(adAccount?: string, store?: string){
  const parts: string[] = []
  if(adAccount) parts.push(`ad_account=${encodeURIComponent(adAccount)}`)
  if(store) parts.push(`store=${encodeURIComponent(store)}`)
  const {data} = await axios.get(`${base}/api/meta/ad_account_timezone${parts.length ? `?${parts.join('&')}` : ''}`, { timeout: 15000 })
  return data as { data?: { id?: string, timezone_name?: string, timezone_offset_hours_utc?: number }, error?: string }
}

export async function metaSetCampaignStatus(campaign_id: string, status: 'ACTIVE'|'PAUSED', context?: { store?: string, ad_account?: string }){
  const {data} = await axios.post(`${base}/api/meta/campaigns/${encodeURIComponent(campaign_id)}/status`, { status, store: context?.store ?? selectedStore(), ad_account: context?.ad_account })
  return data as { data?: any, error?: string }
}

export type MetaAdsetRow = {
  adset_id?: string,
  name?: string,
  spend: number,
  purchases: number,
  cpp?: number|null,
  ctr?: number|null,
  add_to_cart: number,
  status?: string|null,
  insights_error?: string,
}

export type MetaDetailFailure = { error?: string, error_code?: string, retry_after?: number }
export async function fetchCampaignAdsets(campaign_id: string, datePreset?: string, range?: { start?: string, end?: string }, store?: string, adAccount?: string){
  const parts: string[] = []
  parts.push(`store=${encodeURIComponent(store ?? selectedStore() ?? '')}`)
  if(adAccount) parts.push(`ad_account=${encodeURIComponent(adAccount)}`)
  if(datePreset) parts.push(`date_preset=${encodeURIComponent(datePreset)}`)
  if(range?.start && range?.end){ parts.push(`start=${encodeURIComponent(range.start)}`); parts.push(`end=${encodeURIComponent(range.end)}`) }
  const qp = parts.length? `?${parts.join('&')}` : ''
  const url = `${base}/api/meta/campaigns/${encodeURIComponent(campaign_id)}/adsets${qp}`
  return __dedupe(`GET ${url}`, async ()=>{
    const {data} = await axios.get(url)
    return data as { data: MetaAdsetRow[] } & MetaDetailFailure
  })
}

export type MetaAdCarouselItem = {
  index: number,
  media_type: 'image'|'video',
  thumbnail_url?: string|null,
  image_url?: string|null,
  video_id?: string|null,
  video_url?: string|null,
  video_duration?: number|null,
  embed_url?: string|null,
  permalink_url?: string|null,
  headline?: string,
  description?: string,
  link?: string,
}

export type MetaAdMediaItem = {
  ad_id: string,
  adset_id: string,
  account_id?: string|null,
  name: string,
  status?: string|null,
  creative_id?: string|null,
  media_type: 'video'|'image'|'carousel'|'unknown',
  thumbnail_url?: string|null,
  image_url?: string|null,
  video_id?: string|null,
  video_url?: string|null,
  video_duration?: number|null,
  embed_url?: string|null,
  permalink_url?: string|null,
  preview_shareable_link?: string|null,
  headline?: string,
  primary_text?: string,
  description?: string,
  cta_type?: string,
  landing_url?: string,
  page_id?: string|null,
  carousel_items?: MetaAdCarouselItem[],
}

export type MetaAdPlaybackInfo = {
  ad_id: string,
  video_id?: string|null,
  video_url?: string|null,
  poster_url?: string|null,
  duration?: number|null,
  preview_iframe_url?: string|null,
  embed_url?: string|null,
  permalink_url?: string|null,
  preview_shareable_link?: string|null,
  ad_format?: string|null,
}

export async function fetchCampaignAdsetAds(
  campaign_id: string,
  opts?: { store?: string, adAccount?: string, refresh?: boolean },
){
  const parts: string[] = []
  const st = opts?.store ?? selectedStore()
  if(st) parts.push(`store=${encodeURIComponent(st)}`)
  if(opts?.adAccount) parts.push(`ad_account=${encodeURIComponent(opts.adAccount)}`)
  if(opts?.refresh) parts.push('refresh=true')
  const qp = parts.length ? `?${parts.join('&')}` : ''
  const url = `${base}/api/meta/campaigns/${encodeURIComponent(campaign_id)}/adsets/ads${qp}`
  if(opts?.refresh){
    const { data } = await axios.get(url)
    return data as { data: Record<string, MetaAdMediaItem[]> } & MetaDetailFailure
  }
  return __dedupe(`GET ${url}`, async ()=>{
    const { data } = await axios.get(url)
    return data as { data: Record<string, MetaAdMediaItem[]> } & MetaDetailFailure
  })
}

export async function fetchAdMediaPlayback(
  ad_id: string,
  opts?: { videoId?: string|null, pageId?: string|null, adFormat?: string, store?: string, adAccount?: string, refresh?: boolean },
){
  const parts: string[] = []
  const st = opts?.store ?? selectedStore()
  if(st) parts.push(`store=${encodeURIComponent(st)}`)
  if(opts?.adAccount) parts.push(`ad_account=${encodeURIComponent(opts.adAccount)}`)
  if(opts?.videoId) parts.push(`video_id=${encodeURIComponent(opts.videoId)}`)
  if(opts?.pageId) parts.push(`page_id=${encodeURIComponent(opts.pageId)}`)
  if(opts?.adFormat) parts.push(`ad_format=${encodeURIComponent(opts.adFormat)}`)
  if(opts?.refresh) parts.push('refresh=true')
  const qp = parts.length ? `?${parts.join('&')}` : ''
  const url = `${base}/api/meta/ads/${encodeURIComponent(ad_id)}/playback${qp}`
  const { data } = await axios.get(url)
  return data as { data: MetaAdPlaybackInfo | null } & MetaDetailFailure
}

export async function metaSetAdsetStatus(adset_id: string, status: 'ACTIVE'|'PAUSED', context?: { store?: string, ad_account?: string }){
  const {data} = await axios.post(`${base}/api/meta/adsets/${encodeURIComponent(adset_id)}/status`, { status, store: context?.store ?? selectedStore(), ad_account: context?.ad_account })
  return data as { data?: any, error?: string }
}

export async function fetchCampaignPerformance(campaign_id: string, days?: number, tz?: string, store?: string){
  const parts: string[] = []
  parts.push(`store=${encodeURIComponent(store ?? selectedStore() ?? '')}`)
  if(typeof days==='number') parts.push(`days=${days}`)
  if(tz) parts.push(`tz=${encodeURIComponent(tz)}`)
  const qp = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/meta/campaigns/${encodeURIComponent(campaign_id)}/performance${qp}`)
  return data as { data: { days: { date:string, spend:number, purchases:number, cpp?:number|null, ctr?:number|null, add_to_cart:number }[] }, error?: string }
}

export type AttributedOrder = {
  order_id?: string|number,
  name?: string,
  processed_at?: string,
  total_price?: number,
  currency?: string,
  landing_site?: string|null,
  utm?: Record<string,string>,
  ad_id?: string,
  adset_id?: string,
  campaign_id?: string,
  store?: string,
}

export async function fetchCampaignAdsetOrders(campaign_id: string, range: { start: string, end: string }, store?: string, stores?: string[], mappingKind?: 'product'|'collection', metaStore?: string, adAccount?: string){
  const params: string[] = []
  if(range?.start) params.push(`start=${encodeURIComponent(range.start)}`)
  if(range?.end) params.push(`end=${encodeURIComponent(range.end)}`)
  // Multi-store support: pass comma-separated stores param
  if(stores && stores.length > 0){
    params.push(`stores=${encodeURIComponent(stores.join(','))}`)
  } else {
    const s = store ?? selectedStore()
    if(s) params.push(`store=${encodeURIComponent(s)}`)
  }
  if(mappingKind) params.push(`mapping_kind=${encodeURIComponent(mappingKind)}`)
  if(adAccount) params.push(`ad_account=${encodeURIComponent(adAccount)}`)
  if(metaStore ?? store) params.push(`meta_store=${encodeURIComponent(metaStore ?? store ?? '')}`)
  const qp = params.length? `?${params.join('&')}` : ''
  const url = `${base}/api/meta/campaigns/${encodeURIComponent(campaign_id)}/adsets/orders${qp}`
  return __dedupe(`GET ${url}`, async ()=>{
    const {data} = await axios.get(url)
    return data as { data: Record<string, { count:number, orders: AttributedOrder[] }> } & MetaDetailFailure
  })
}

export type CollectionOrderChannel = 'storefront'|'whatsapp'|'unknown'
export type CollectionAttributedOrder = AttributedOrder & {
  order_channel: CollectionOrderChannel,
  attribution_basis: 'collection_tag'|'campaign_mapping',
}
export type CollectionOrderSummary = {
  timezone?: string,
  source_count: number,
  channel_counts: Record<CollectionOrderChannel, number>,
  daily_counts: Record<string, number>,
  collection_only_count: number,
  collection_only_channels: Record<CollectionOrderChannel, number>,
  tagged_collection_count: number,
  tagged_collection_channels: Record<CollectionOrderChannel, number>,
  unattributed_whatsapp_count: number,
}
export type CollectionCampaignOrders = CollectionOrderSummary & {
  orders: CollectionAttributedOrder[],
  product_ids: string[],
  products: Record<string, { count: number, orders: CollectionAttributedOrder[] }>,
  campaign_count: number,
  collection_count: number,
}

type CollectionMetaScope = { metaStore?: string, adAccount?: string, reportingTimeZone?: string }
type CollectionOrderRange = { start: string, end: string }
export function fetchCampaignCollectionOrders(campaignId: string, collectionId: string, range: CollectionOrderRange, store: string, summaryOnly: true, meta?: CollectionMetaScope): Promise<CollectionOrderSummary>
export function fetchCampaignCollectionOrders(campaignId: string, collectionId: string, range: CollectionOrderRange, store: string, summaryOnly?: false, meta?: CollectionMetaScope): Promise<CollectionCampaignOrders>
export async function fetchCampaignCollectionOrders(campaignId: string, collectionId: string, range: CollectionOrderRange, store: string, summaryOnly = false, meta?: CollectionMetaScope){
  const params = new URLSearchParams({ collection_id: collectionId, start: range.start, end: range.end })
  params.set('store', store)
  if(summaryOnly) params.set('summary_only', 'true')
  if(meta?.metaStore) params.set('meta_store', meta.metaStore)
  if(meta?.adAccount) params.set('ad_account', meta.adAccount)
  const url = `${base}/api/meta/campaigns/${encodeURIComponent(campaignId)}/collection/orders?${params}`
  const timeZone = meta?.reportingTimeZone
  return __dedupe(`GET ${url} ${timeZone || ''}`, async ()=>{
    const {data: response} = await axios.get(url, timeZone ? { headers: { 'X-Reporting-Timezone': timeZone } } : undefined)
    if(response?.error) throw new Error(response.error)
    const data = response?.data
    if(!Number.isInteger(data?.source_count) || !data.channel_counts || !data.daily_counts ||
       !Number.isInteger(data.collection_only_count) || !Number.isInteger(data.tagged_collection_count)){
      throw new Error('Collection attribution is unavailable')
    }
    if(!summaryOnly && (!Array.isArray(data.orders) || !Array.isArray(data.product_ids) || !data.products)){
      throw new Error('Collection order details are unavailable')
    }
    return data as CollectionCampaignOrders
  })
}

// Shopify: count orders by line item title substring for a time range
export async function shopifyOrdersCountByTitle(payload:{ names: string[], start: string, end: string, store?: string, include_closed?: boolean, date_field?: 'processed'|'created' }){
  const body = { ...payload, store: payload.store ?? selectedStore(), include_closed: payload.include_closed ?? true, date_field: payload.date_field }
  const url = `${base}/api/shopify/orders_count_by_title`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { [name:string]: number }, error?: string }
  })
}

// Shopify: count PAID orders by line item product/variant id for a time range
export async function shopifyOrdersCountPaidByTitle(payload:{ names: string[], start: string, end: string, store?: string, include_closed?: boolean, date_field?: 'processed'|'created' }){
  const body = { ...payload, store: payload.store ?? selectedStore(), include_closed: payload.include_closed ?? true, date_field: payload.date_field }
  const url = `${base}/api/shopify/orders_count_paid_by_title`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { [name:string]: number }, error?: string }
  })
}

export type ShopifyProductDeliveryRate = {
  fulfilled_orders: number
  paid_or_delivered_orders: number
  delivery_rate: number
}

export async function shopifyOrdersDeliveryRateByTitle(payload:{ names: string[], start: string, end: string, store?: string, include_closed?: boolean }){
  const body = { ...payload, store: payload.store ?? selectedStore(), include_closed: payload.include_closed ?? true, date_field: 'processed' }
  const url = `${base}/api/shopify/orders_delivery_rate_by_title`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { [name:string]: ShopifyProductDeliveryRate }, error?: string }
  })
}

export async function shopifyProductsBrief(payload:{ ids: string[], store?: string, fresh_inventory?: boolean }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const url = `${base}/api/shopify/products_brief`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { [id:string]: { image?: string|null, total_available: number, zero_variants: number, zero_sizes?: number, price?: number|null, tags?: string[], store?: string } }, error?: string }
  })
}

export type AdsShopifyHydrateProduct = {
  tags?: string[],
  store?: string,
  image?: string|null,
  total_available?: number,
  zero_variants?: number,
  zero_sizes?: number,
  price?: number|null,
  orders?: number,
  cached?: boolean,
  refreshing?: boolean,
}

export async function shopifyHydrateProducts(payload:{
  product_ids: string[],
  start: string,
  end: string,
  store?: string,
  stores?: string[],
  include?: Array<'brief'|'orders'>,
  cache_mode?: 'stale_then_refresh',
}){
  const body = {
    ...payload,
    store: payload.store ?? selectedStore(),
    include: payload.include ?? ['brief', 'orders'],
    cache_mode: payload.cache_mode ?? 'stale_then_refresh',
  }
  const url = `${base}/api/ads-management/shopify-hydrate`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    // Hard timeout so a hung request fails fast and the caller's retry logic kicks in
    const {data} = await axios.post(url, body, { timeout: 45000 })
    return data as { data: { products: Record<string, AdsShopifyHydrateProduct> }, error?: string }
  })
}

export async function warmShopifyUtmOrders(payload:{ start: string, end: string, store?: string, stores?: string[] }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const url = `${base}/api/ads-management/utm-orders/warm`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { ok?: boolean, queued?: boolean, stores?: string[], error?: string }
  })
}

export async function shopifyProductVariantsInventory(payload:{ product_id: string, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const url = `${base}/api/shopify/product_variants_inventory`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { sizes: string[], colors: string[], matrix: Record<string, Record<string, number>>, total_available: number }, error?: string }
  })
}

export async function shopifyOrdersCountByCollection(payload:{ collection_id: string, start: string, end: string, store?: string, include_closed?: boolean, aggregate?: 'orders'|'items'|'sum_product_orders', date_field?: 'processed'|'created' }){
  const body = { ...payload, store: payload.store ?? selectedStore(), include_closed: payload.include_closed ?? true, aggregate: payload.aggregate, date_field: payload.date_field }
  const url = `${base}/api/shopify/orders_count_by_collection`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { count: number }, error?: string }
  })
}

// Shopify: count total orders for store over a time range
export async function shopifyOrdersCountTotal(payload:{ start: string, end: string, store?: string, include_closed?: boolean, date_field?: 'processed'|'created', timezone_mode?: 'shop'|'reporting', date_preset?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore(), include_closed: payload.include_closed ?? true, date_field: payload.date_field }
  const url = `${base}/api/shopify/orders_count_total`
  return __dedupe(`POST ${url} ${__stableStringify(body)}`, async ()=>{
    const {data} = await axios.post(url, body)
    return data as { data: { count: number|null, timezone?: string, start?: string, end?: string }, error?: string }
  })
}

// Profit Calculator costs (per product)
export type ShopifyProductUnitCost = {
  product_id: string
  store: string
  product_cost: number | null
  status: 'uniform' | 'missing' | 'mixed' | 'incomplete'
  variant_count: number
  missing_variants: number
  unit_costs: number[]
  source: 'shopify'
}

export async function shopifyProductCostsRead(payload: { store: string, product_ids: string[] }) {
  const ids = [...new Set(payload.product_ids.map(String).filter(id => /^\d+$/.test(id)))]
  const data: Record<string, ShopifyProductUnitCost> = {}
  const errors: Array<{ product_id: string, error: string }> = []
  for(let offset = 0; offset < ids.length; offset += 100) {
    const response = await axios.post(`${base}/api/product-costs/read`, { store: payload.store, product_ids: ids.slice(offset, offset + 100) })
    if(response.data?.error) throw new Error(String(response.data.error))
    Object.assign(data, response.data?.data || {})
    errors.push(...(response.data?.errors || []))
  }
  return { data, errors }
}

export async function profitCostsList(store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/profit_costs${q}`)
  return data as { data?: Record<string, { product_cost?: number|null, service_delivery_cost?: number|null }>, error?: string }
}

export async function profitCostsUpsert(payload:{ product_id: string, product_cost?: number|null, service_delivery_cost?: number|null, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/profit_costs`, body)
  return data as { data?: { product_cost?: number|null, service_delivery_cost?: number|null }, error?: string }
}

// Exchange rate (USD -> MAD)
export async function usdToMadRateGet(store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/exchange/usd_to_mad${q}`)
  return data as { data?: { rate: number }, error?: string }
}

export async function usdToMadRateSet(payload:{ rate: number, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/exchange/usd_to_mad`, body)
  return data as { data?: { rate: number }, error?: string }
}

// Profit cards (saved snapshots)
export type ProfitCard = {
  id: string
  store?: string|null
  product_id: string
  range: { start: string, end: string }
  usd_to_mad_rate?: number
  product?: { image?: string|null, inventory?: number|null, price_mad?: number|null }
  shopify?: { orders_total?: number, paid_orders_total?: number }
  costs?: { product_cost?: number, service_delivery_cost?: number }
  campaigns?: Array<{
    campaign_id?: string|null
    name?: string|null
    status?: string|null
    spend_usd?: number
    spend_mad?: number
    orders_total?: number
    paid_orders_total?: number
    product_price_mad?: number|null
    inventory?: number|null
    product_cost?: number
    service_delivery_cost?: number
    net_profit_mad?: number
  }>
  created_at?: string
  updated_at?: string
}

export async function profitCardsList(store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/profit_cards${q}`)
  return data as { data?: ProfitCard[], error?: string }
}

export async function profitCardCreate(payload:{ product_id: string, start: string, end: string, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/profit_cards`, body)
  return data as { data?: ProfitCard, error?: string }
}

export async function profitCardRefresh(payload:{ card_id: string, store?: string }){
  const params: string[] = []
  const s = payload.store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.post(`${base}/api/profit_cards/${encodeURIComponent(payload.card_id)}/refresh${q}`)
  return data as { data?: ProfitCard, error?: string }
}

export async function profitCardDelete(payload:{ card_id: string, store?: string }){
  const params: string[] = []
  const s = payload.store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.delete(`${base}/api/profit_cards/${encodeURIComponent(payload.card_id)}${q}`)
  return data as { data?: { ok: boolean }, error?: string }
}

// Profit campaign cards (saved per campaign_id + ad_account)
export type ProfitCampaignCard = {
  campaign_id: string
  campaign_name?: string|null
  status?: string|null
  ad_account?: string|null
  range?: { start: string, end: string }
  usd_to_mad_rate?: number
  spend_usd?: number
  spend_mad?: number
  product?: { id?: string|null, image?: string|null, inventory?: number|null, price_mad?: number|null }
  shopify?: { orders_total?: number, paid_orders_total?: number }
  costs?: { product_cost?: number, service_delivery_cost?: number }
  revenue_mad?: number
  net_profit_mad?: number
  profit_per_paid_order_mad?: number
  created_at?: string
  updated_at?: string
}

export async function profitCampaignCardsList(payload?: { store?: string, ad_account?: string }){
  const params: string[] = []
  const s = payload?.store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  if(payload?.ad_account) params.push(`ad_account=${encodeURIComponent(payload.ad_account)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/profit_campaign_cards${q}`)
  return data as { data?: Record<string, ProfitCampaignCard>, error?: string }
}

export async function profitCampaignCardCalculate(payload:{ campaign_id: string, start: string, end: string, store?: string, ad_account?: string, force?: boolean }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/profit_campaign_cards/calculate`, body)
  return data as { data?: ProfitCampaignCard, error?: string }
}

export async function profitCampaignCardDelete(payload:{ campaign_id: string, store?: string, ad_account?: string }){
  const params: string[] = []
  const s = payload.store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  if(payload.ad_account) params.push(`ad_account=${encodeURIComponent(payload.ad_account)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.delete(`${base}/api/profit_campaign_cards/${encodeURIComponent(payload.campaign_id)}${q}`)
  return data as { data?: { ok: boolean }, error?: string }
}

// -------- Page Builder (AI Agent) --------

export async function pageBuilderSearchProducts(query?: string, store?: string){
  const parts: string[] = []
  if(query) parts.push(`query=${encodeURIComponent(query)}`)
  const s = store ?? selectedStore()
  if(s) parts.push(`store=${encodeURIComponent(s)}`)
  const q = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/page-builder/products${q}`)
  return data as { data: Array<{ id:string, title:string, handle:string, image?:string|null, price?:string|null, status?:string }>, error?: string }
}

export async function pageBuilderGenerate(payload:{
  prompt: string,
  product_handle?: string,
  product_id?: string,
  product_title?: string,
  store?: string,
  model?: string,
  hide_header?: boolean,
  hide_footer?: boolean,
  messages?: any[],
  slug?: string,
}){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/page-builder/generate`, body, { timeout: 120000 })
  return data as { text?: string, page_url?: string, slug?: string, template_suffix?: string, messages?: any[], error?: string }
}

export async function pageBuilderToggleLayout(payload:{
  slug: string,
  show_header?: boolean,
  show_footer?: boolean,
  store?: string,
}){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/page-builder/toggle-layout`, body)
  return data as { data?: any, layout?: string, error?: string }
}

export async function pageBuilderStatus(slug: string, store?: string){
  const parts: string[] = []
  const s = store ?? selectedStore()
  if(s) parts.push(`store=${encodeURIComponent(s)}`)
  const q = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/page-builder/status/${encodeURIComponent(slug)}${q}`)
  return data as { data?: any, slug?: string, error?: string }
}

export async function pageBuilderListPages(store?: string){
  const parts: string[] = []
  const s = store ?? selectedStore()
  if(s) parts.push(`store=${encodeURIComponent(s)}`)
  const q = parts.length? `?${parts.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/page-builder/pages${q}`)
  return data as { data: Array<{ id:string, title:string, handle:string, template_suffix:string, slug:string, url:string, created_at?:string, updated_at?:string }>, error?: string }
}

export async function pageBuilderTranslate(payload:{
  slug: string,
  store?: string,
}){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/page-builder/translate`, body, { timeout: 180000 })
  return data as { ok?: boolean, translated_sections?: number, total_sections?: number, error?: string }
}

// -------- Marketing Hub (AI Agents) --------

export async function marketingStrategist(payload:{
  page_url?: string,
  product_info?: object,
  store?: string,
  model?: string,
}){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/page-builder/marketing/strategist`, body, { timeout: 90000 })
  return data as { data?: { product_summary?: string, angles: Array<{ name: string, big_idea: string, target_audience: { description: string, demographics: string, interests: string[], lookalike_suggestion: string }, method: { primary: string, secondary: string, budget_split: string, funnel_stage: string }, timing: { best_days: string[], best_hours: string, seasonality_note: string, launch_tip: string }, estimated_cpa_range: string, confidence_score: number }> }, error?: string }
}

export async function marketingCopywriter(payload:{
  angle: any,
  product_info?: object,
  page_url?: string,
  store?: string,
  model?: string,
}){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/page-builder/marketing/copywriter`, body, { timeout: 90000 })
  return data as { data?: { angle_name?: string, headlines: string[], sub_headlines: string[], ad_copy: { short: string, medium: string, long: string }, cta_options: string[], hooks: string[], hashtags: string[] }, error?: string }
}

export async function marketingMediaBuyer(payload:{
  angle: any,
  copy: any,
  product_info?: object,
  store?: string,
  model?: string,
}){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/page-builder/marketing/media-buyer`, body, { timeout: 90000 })
  return data as { data?: { image_prompts: Array<{ prompt: string, format: string, style: string, platform: string, headline_overlay: string }>, video_concepts: Array<{ title: string, duration: string, hook: string, body: string, cta: string, style: string, music_mood: string }>, format_recommendations: Array<{ format: string, why: string, platform: string }>, creative_notes: string }, error?: string }
}

// -------- Product Life --------
export async function productLifeInstructionsGet(store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const q = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/product_life/instructions${q}`)
  return data as { data?: { phases: Record<string, string[]> }, error?: string }
}

export async function productLifeInstructionsSet(payload:{ phases: Record<string, string[]>, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/product_life/instructions`, body)
  return data as { data?: { phases: Record<string, string[]> }, error?: string }
}

// -------- Campaign AI Analyzer --------
export type CampaignAnalysisResult = {
  product_signal?: 'potential_winner' | 'at_risk' | 'needs_optimization' | 'inconclusive'
  warnings?: Array<{ severity: string, title: string, explanation: string }>
  data_gaps?: string[]
  funnel_stages?: Array<{ stage: string, status: string, evidence: string[], hypothesis: string, suggested_test: string }>
  visual_evidence?: Array<{ id: string, status: string, title?: string, url?: string, source_url?: string, note: string }>
  visual_findings?: Array<{ evidence_id: string, area: string, observation: string, why_it_matters: string, suggested_change: string }>
  date_range?: { start: string, end: string }
  analyzed_at?: string
  campaign_ids?: string[]
  agent?: { model: string, reasoning_effort: string, reviewer_model?: string | null }
  review?: { decision_supported: boolean, summary: string, concerns: string[] }
  customer_profile: Record<string, any>
  overall_verdict?: string
  confidence_level?: string
  summary?: string
  recommendations: Array<{
    priority: number
    category: string
    finding: string
    recommendation: string
    expected_impact: string
  }>
  scaling_plan: {
    current_phase?: string
    verdict?: string
    next_steps?: string[]
    budget_recommendation?: string
    timeline?: string
  }
  creative_analysis?: {
    headline_score?: number
    headline_feedback?: string
    ad_copy_score?: number
    ad_copy_feedback?: string
    suggested_headlines?: string[]
    suggested_ad_copy?: string
    new_creative_examples?: Array<{
      concept_name?: string
      angle?: string
      format?: string
      hook?: string
      visual_direction?: string
      primary_text?: string
      headline?: string
      why_it_should_work?: string
    }>
  }
  customer_alignment?: {
    score?: number
    gaps?: string[]
    opportunities?: string[]
  }
  landing_page_diagnosis?: {
    primary_issue?: string
    confidence?: string
    evidence?: string[]
    recommended_fixes?: string[]
  }
  meta_inputs?: Record<string, any>
  ad_creatives_input?: Array<Record<string, string>>
  product_info_input?: Record<string, any>
  clarity_insights_input?: Record<string, any>
}

export async function campaignAnalyze(payload: {
  campaign_id?: string
  campaign_ids?: string[]
  campaign_name?: string
  product_id?: string
  store?: string
  ad_account?: string
  date_range?: { start: string, end: string }
  metrics?: Record<string, any>
  campaign_age_days?: number
  campaign_key?: string
}, options?: { signal?: AbortSignal }): Promise<{ data?: CampaignAnalysisResult, error?: string }>{
  const body = { ...payload, store: payload.store ?? selectedStore() }
  // Step 1: Start the job (returns immediately with job_id)
  const startRes = await axios.post(`${base}/api/campaign/analyze`, body, { timeout: 15000, signal: options?.signal })
  const jobId = startRes.data?.job_id
  if(!jobId){
    // Fallback: old-style response with data/error directly
    return startRes.data as { data?: CampaignAnalysisResult, error?: string }
  }
  // Jobs and final reports persist across reloads and server instances.
  const maxAttempts = 300
  for(let i = 0; i < maxAttempts; i++){
    if(options?.signal?.aborted) return { error: 'Analysis cancelled' }
    await new Promise<void>((resolve, reject) => {
      const onAbort = () => {
        clearTimeout(timer)
        reject(new DOMException('Analysis cancelled', 'AbortError'))
      }
      const timer = setTimeout(() => { options?.signal?.removeEventListener('abort', onAbort); resolve() }, 3000)
      options?.signal?.addEventListener('abort', onAbort, { once: true })
    })
    try{
      const statusRes = await axios.get(`${base}/api/campaign/analyze/status/${jobId}`, { params: { store: body.store }, timeout: 10000, signal: options?.signal })
      const job = statusRes.data
      if(job.status === 'done'){
        return { data: job.result as CampaignAnalysisResult }
      }
      if(job.status === 'error'){
        return { error: job.error || 'Analysis failed' }
      }
      if(job.status === 'not_found'){
        return { error: 'Job not found' }
      }
      // status === 'pending' → keep polling
    }catch(pollErr: any){
      if(options?.signal?.aborted) throw pollErr
      // Network blip during polling — keep trying
      console.warn('Analysis poll error:', pollErr?.message)
    }
  }
  return { error: 'Analysis exceeded 15 minutes. Reopen the saved reports before retrying.' }
}

export type AdsAnalyzerSettings = {
  enabled: boolean, model: string, reasoning_effort: 'low' | 'medium' | 'high', max_output_tokens: number,
  profiler_enabled: boolean, reviewer_enabled: boolean, reviewer_model: string, clarity_enabled: boolean,
  screenshots_enabled: boolean, compare_previous_period: boolean, min_purchases: number, min_spend: number,
  target_cpa: number | null, target_roas: number | null, language: 'auto' | 'English' | 'Arabic' | 'French', instructions: string
}
export type AdsModelCatalog = { models: Array<{ id: string, available: boolean }>, source: string, error?: string | null }
export async function adsAgentSettings(store?: string): Promise<AdsAnalyzerSettings> {
  const { data } = await axios.get(`${base}/api/ads-management/agent/settings`, { params: { store: store ?? selectedStore() } })
  if(data.error) throw new Error(data.error)
  return data.data
}
export async function adsAgentSettingsSave(settings: AdsAnalyzerSettings, store?: string) {
  const { data } = await axios.put(`${base}/api/ads-management/agent/settings`, { settings, store: store ?? selectedStore() })
  if(data.error) throw new Error(data.error)
  return data.data as AdsAnalyzerSettings
}
export async function adsAgentModels(refresh = false): Promise<AdsModelCatalog> {
  const { data } = await axios.get(`${base}/api/ads-management/agent/models`, { params: { refresh } })
  return data.data
}
export async function adsAgentReports(campaignKey: string, store?: string): Promise<CampaignAnalysisResult[]> {
  const { data } = await axios.get(`${base}/api/ads-management/agent/reports`, { params: { campaign_key: campaignKey, store: store ?? selectedStore() } })
  if(data.error) throw new Error(data.error)
  return data.data || []
}
export function analysisEvidenceUrl(path: string) { return path.startsWith('/uploads/ads-evidence-') ? `${base}${path}` : '' }

// -------- Product owners (saved per product; Shopify vendor NR/CHF/AD-IL wins) --------
export type ProductOwnerInfo = { owner: string, source: 'vendor' | 'saved' | null, vendor?: string | null, saved_owner?: string }
export async function productOwnersResolve(productIds: string[], stores: string[], refresh = false): Promise<{ data?: Record<string, ProductOwnerInfo>, errors?: string[], error?: string }>{
  const { data } = await axios.post(`${base}/api/product-owners/resolve`, { product_ids: productIds, stores, refresh }, { timeout: 60000 })
  return data
}
export async function productOwnerSave(productId: string, owner: string): Promise<{ data?: ProductOwnerInfo & { product_id: string }, error?: string }>{
  const { data } = await axios.post(`${base}/api/product-owners`, { product_id: productId, owner }, { timeout: 20000 })
  return data
}

// -------- Purchase orders (Shopify inventory transfers / Inventory Helper) --------
export type PurchaseOrderProduct = {
  product_id: string | null, title: string, image?: string | null, quantity: number,
  sizes: string[], colors: string[], matrix: Record<string, Record<string, number>>,
}
export type PurchaseOrder = {
  id: string, name: string, transfer_name?: string | null, created_at?: string | null,
  status: 'open' | 'closed', status_label: string, total_items: number, total_crates: number,
  destination?: string | null, received_items?: number | null, received_crates?: number | null,
  products: PurchaseOrderProduct[], partial_lines?: boolean,
}
export type PurchaseOrdersData = {
  store: string | null, date_from: string, date_to: string, source: string | null,
  orders: PurchaseOrder[], by_product: Record<string, string[]>, errors: string[],
}
export async function purchaseOrdersRecent(store: string, days = 5, refresh = false): Promise<{ data?: PurchaseOrdersData | null, error?: string }>{
  const { data } = await axios.get(`${base}/api/purchase-orders`, { params: { store, days, refresh }, timeout: 90000 })
  return data
}

// -------- Owner analyst (5-day scale / fix decision per product) --------
export type OwnerReportAction = { priority: number, title: string, detail: string, expected_effect: string }
export type OwnerProductReport = {
  signal: 'scale' | 'fix' | 'watch'
  headline: string
  summary: string
  confidence: 'low' | 'medium' | 'high'
  key_findings: string[]
  ads_creative: OwnerReportAction[]
  adsets: Array<{ adset_id: string, adset_name: string, action: 'scale' | 'keep' | 'reduce' | 'pause' | 'duplicate' | 'watch', reason: string }>
  landing_page: OwnerReportAction[]
  offer_and_pricing: OwnerReportAction[]
  inventory: OwnerReportAction[]
  scaling_plan: { method: string, steps: string[], budget_change: string, guardrails: string[] }
  other_platforms: Array<{ platform: string, why: string, how: string }>
  data_gaps: string[]
  next_check: string
  guardrail_notes?: string[]
  product_id: string
  product_name?: string
  owner?: string
  store?: string
  date_range?: { start: string, end: string }
  analyzed_at?: string
  economics?: {
    currency?: string | null, fx_note?: string,
    daily: Array<{ date: string, spend_mad: number, link_ctr?: number | null, add_to_cart?: number | null, meta_purchases?: number | null, real_orders: number, true_cpp_mad?: number | null }>
    totals: Record<string, number | null>
    unit_economics: Record<string, number | string | null>
    trend: Record<string, number | null>
    inventory_cover: Record<string, number | null>
  }
  adsets_input?: Array<{ adset_id: string, name?: string, status?: string, days_active?: number | null, spend_5d_mad?: number, daily_spend_mad?: Record<string, number>, link_ctr?: number | null, add_to_cart?: number, meta_purchases?: number }>
  landing_page_input?: { url?: string | null, lang?: string | null, title?: string | null }
  visual_evidence?: Array<{ id: string, status: string, title?: string, url?: string, note?: string }>
  input_data_gaps?: string[]
  agent?: { model: string, reasoning_effort?: string }
}
export type OwnerAnalysisJob = {
  status: 'pending' | 'running' | 'done' | 'cancelled' | 'error' | 'not_found'
  owner?: string, store?: string, error?: string, job_id?: string
  progress?: { done: number, total: number }
  product_ids?: string[]
  results?: Record<string, { signal: OwnerProductReport['signal'], headline: string, analyzed_at: string }>
  failures?: Record<string, string>
  cancel_requested?: boolean
}
export type OwnerAnalysisProductInput = { product_id: string, name?: string, campaign_ids: string[], store?: string, stores?: string[], meta_store?: string, ad_account?: string }
export async function ownerAnalysisStart(payload: { store: string, owner: string, products: OwnerAnalysisProductInput[] }): Promise<{ job_id?: string, data?: OwnerAnalysisJob, error?: string }>{
  const { data } = await axios.post(`${base}/api/ads-management/owner-analysis`, payload, { timeout: 20000 })
  if(Array.isArray(data?.detail)) return { error: 'Some products could not be sent for analysis. Refresh and try again.' }
  return data
}
export async function ownerAnalysisStatus(jobId: string, store: string): Promise<OwnerAnalysisJob>{
  const { data } = await axios.get(`${base}/api/ads-management/owner-analysis/status/${encodeURIComponent(jobId)}`, { params: { store }, timeout: 15000 })
  return data
}
export async function ownerAnalysisLatest(owner: string, store: string): Promise<OwnerAnalysisJob | null>{
  const { data } = await axios.get(`${base}/api/ads-management/owner-analysis/latest`, { params: { owner, store }, timeout: 15000 })
  return data?.data || null
}
export async function ownerAnalysisCancel(jobId: string, store: string){
  const { data } = await axios.post(`${base}/api/ads-management/owner-analysis/cancel/${encodeURIComponent(jobId)}`, null, { params: { store }, timeout: 15000 })
  return data as { data?: { cancel_requested: boolean }, error?: string }
}
export async function ownerAnalysisResults(items: Array<{ product_id: string, store?: string }>): Promise<Record<string, OwnerProductReport>>{
  if(!items.length) return {}
  const { data } = await axios.post(`${base}/api/ads-management/owner-analysis/results`, { items }, { timeout: 20000 })
  return data?.data || {}
}

// -------- Campaign Analysis Checks (implementation checkmarks) --------
export async function campaignAnalysisChecksSave(payload: { campaign_key: string, checks: Record<string, boolean>, store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/campaign/analysis_checks`, body)
  return data as { data?: any, error?: string }
}

export async function campaignAnalysisChecksGet(campaign_key: string, store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const qp = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/campaign/analysis_checks/${encodeURIComponent(campaign_key)}${qp}`)
  return data as { data?: Record<string, boolean>, error?: string }
}

// -------- Action Tasks (AI-generated management task list) --------
export type ActionTask = {
  id: string
  priority: number
  urgency: string
  category: string
  title: string
  title_ar?: string
  description: string
  description_ar?: string
  campaigns: string[]
  campaign_keys?: string[]
  expected_impact: string
  expected_impact_ar?: string
  source_recommendation?: Record<string, any>
  done: boolean
}

export type ActionTasksResult = {
  summary: string
  urgent_count: number
  tasks: ActionTask[]
}

export async function generateActionTasks(payload: {
  analyses: any[]
  store?: string
}): Promise<{ data?: ActionTasksResult, error?: string }>{
  const body = { ...payload, store: payload.store ?? selectedStore() }
  // Step 1: Start the job
  const startRes = await axios.post(`${base}/api/campaign/generate_action_tasks`, body, { timeout: 15000 })
  const jobId = startRes.data?.job_id
  if(!jobId){
    return startRes.data as { data?: ActionTasksResult, error?: string }
  }
  // Step 2: Poll for result every 3 seconds (up to 3 minutes)
  const maxAttempts = 60
  for(let i = 0; i < maxAttempts; i++){
    await new Promise(r => setTimeout(r, 3000))
    try{
      const statusRes = await axios.get(`${base}/api/campaign/generate_action_tasks/status/${jobId}`, { timeout: 10000 })
      const job = statusRes.data
      if(job.status === 'done'){
        return { data: job.result as ActionTasksResult }
      }
      if(job.status === 'error'){
        return { error: job.error || 'Task generation failed' }
      }
    }catch(pollErr: any){
      console.warn('Action task poll error:', pollErr?.message)
    }
  }
  return { error: 'Task generation timed out after 3 minutes' }
}

export async function getActionTasks(store?: string): Promise<{ data?: ActionTasksResult, error?: string }>{
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const qp = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.get(`${base}/api/campaign/action_tasks${qp}`)
  return data as { data?: ActionTasksResult, error?: string }
}

export async function saveActionTasks(payload: { tasks: ActionTask[], store?: string }){
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const {data} = await axios.post(`${base}/api/campaign/action_tasks/save`, body)
  return data as { data?: any, error?: string }
}

export async function clearActionTasks(store?: string){
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const qp = params.length? `?${params.join('&')}` : ''
  const {data} = await axios.delete(`${base}/api/campaign/action_tasks${qp}`)
  return data as { data?: { ok: boolean }, error?: string }
}


// -------- Bulk Analyze All Active Campaigns --------
export type BulkAnalysisJob = {
  job_id?: string
  status: 'pending' | 'fetching_campaigns' | 'analyzing' | 'generating_tasks' | 'done' | 'error'
  progress?: { done: number, total: number, phase: string }
  error?: string
  result?: {
    task_count?: number
    incomplete_count?: number
    summary?: string
    analyses_count?: number
    groups_analyzed?: string[]
    message?: string
  }
  date_range?: { start: string, end: string }
  updated_at?: string
}

export async function analyzeAllCampaigns(payload: {
  store?: string
  ad_account?: string
  ad_accounts?: string[]
  date_range?: { start: string, end: string }
}): Promise<{ job_id?: string, error?: string }> {
  const body = { ...payload, store: payload.store ?? selectedStore() }
  const { data } = await axios.post(`${base}/api/campaign/analyze_all`, body, { timeout: 15000 })
  return data as { job_id?: string, error?: string }
}

export async function getAnalyzeAllStatus(jobId: string, store?: string): Promise<BulkAnalysisJob> {
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const qp = params.length ? `?${params.join('&')}` : ''
  const { data } = await axios.get(`${base}/api/campaign/analyze_all/status/${encodeURIComponent(jobId)}${qp}`, { timeout: 10000 })
  return data as BulkAnalysisJob
}

export async function getLatestBulkAnalysis(store?: string): Promise<{ data?: BulkAnalysisJob | null, error?: string }> {
  const params: string[] = []
  const s = store ?? selectedStore()
  if(s) params.push(`store=${encodeURIComponent(s)}`)
  const qp = params.length ? `?${params.join('&')}` : ''
  const { data } = await axios.get(`${base}/api/campaign/analyze_all/latest${qp}`)
  return data as { data?: BulkAnalysisJob | null, error?: string }
}


// -------- System Health (admin-only) --------
function systemAdminToken(){
  try{ return typeof window!=='undefined' ? (localStorage.getItem('ptos_system_admin_token')||'') : '' }catch{ return '' }
}
function systemAdminHeaders(){
  const tok = systemAdminToken()
  return tok? { Authorization: `Bearer ${tok}` } : {}
}

export async function systemHealthLogin(payload:{ email: string, password: string, remember?: boolean }){
  const { data } = await axios.post(`${base}/api/system-health/login`, payload)
  return data as { data?: { token: string, admin: { email: string, name?: string|null } }, error?: string, hint?: string }
}

export async function systemHealthMe(){
  const { data } = await axios.get(`${base}/api/system-health/me`, { headers: { ...systemAdminHeaders() } })
  return data as { data?: { admin: { email: string, name?: string|null } }, error?: string }
}

export const SENDO_INSTAGRAM_USERNAME = 'sendolivraison'

export type SendoDraft = {
  id:string, topic_key:string, topic_title:string, status:string, caption:string, alt_text:string,
  image_prompt?:string, headline:string, has_image:boolean, updated_at:string, created_at:string,
  error?:string|null, permalink?:string|null, media_id?:string|null,
  approved_by?:string|null, approved_at?:string|null, auto_released?:boolean, username?:string|null, editorial_angle?:string|null,
  scheduled_for?:string|null, metrics?:{reach:number|null, interactions:number|null, engagement_rate:number|null}|null,
}
export type SendoStage = 'analyzer'|'copy'|'image_prompt'
export type SendoConfig = Pick<SocialAgentConfig,
  | `${SendoStage}_${'model'|'reasoning'|'max_output_tokens'|'instructions'}`
  | 'enabled'|'timezone'|'posting_window_start'|'posting_window_end'|'post_interval_minutes'|'batch_size'|'prepare_minutes_before'
  | 'image_provider'|'openai_image_model'|'gemini_image_model'|'image_quality'|'image_size'|'image_text_mode'|'image_cta_ar'
  | 'image_instructions'|'caption_max_chars'|'hashtags'|'cost_instructions'|'brand_notes'
> & {schedule_mode:'rolling',live_publish:false,ai_review_enabled:false,auto_publish_after_24h:boolean}
export type SendoRun = {
  id:string,slot:'rolling',status:string,target_count:number,completed_count:number,
  context:{local_date:string,scheduled_for:string[],batch_index:number},
  slots:{scheduled_for:string,position:number,status:string,draft_id?:string|null,topic_title?:string|null}[],
}
export type SendoDashboard = {
  account:{ready:boolean, username:string|null, reason?:string},
  model:string, reasoning:string, cadence:string,
  automation:{enabled:boolean, last_check_at?:string}, topics:{key:string, title:string}[], drafts:SendoDraft[],
  config:SendoConfig, runs:SendoRun[],
  stats:{generated:number,review_approved:number,published:number,rejected:number,awaiting_approval:number,measured_posts:number,
    total_reach:number|null,total_interactions:number|null,engagement_rate:number|null},
  scheduler:{mode:'rolling',last_tick_at:string|null,daily_post_count:number,daily_batch_count:number,last_analytics?:string|null},
  best_posts:SendoDraft[],learning:{summary:string,winning_patterns:string[],next_rules:string[],sample_size:number},
}
const sendoAgentBase = `${base}/api/social-agent/sendo`

export async function getSendoDashboard(){
  const response=await axios.get<{data:SendoDashboard}>(`${sendoAgentBase}/dashboard`, {headers:systemAdminHeaders(), timeout:30000})
  return response.data.data
}
export async function getSendoDraftImage(id:string, signal:AbortSignal){
  const response=await axios.get<Blob>(`${sendoAgentBase}/drafts/${encodeURIComponent(id)}/image`, {
    headers:systemAdminHeaders(), responseType:'blob', signal, timeout:45000,
  })
  if(!response.data.type.startsWith('image/')) throw new Error('Draft image unavailable.')
  return response.data
}
export async function generateSendoDraft(){
  const response=await axios.post<{data:SendoDraft}>(`${sendoAgentBase}/generate`, {}, {headers:systemAdminHeaders(), timeout:600000})
  return response.data.data
}
export async function setSendoDraftAutomation(enabled:boolean){
  await axios.put(`${sendoAgentBase}/automation`, {enabled}, {headers:systemAdminHeaders(),timeout:30000})
}
export async function saveSendoConfig(patch:Partial<SendoConfig>){
  const result=await axios.put<{data:SendoConfig}>(`${sendoAgentBase}/config`, {patch}, {headers:systemAdminHeaders(),timeout:30000})
  return result.data.data
}
export async function runSendoBatch(action:'start-now'|'batches'|'prepare-next'){
  const result=await axios.post<{data:{run:SendoRun|null,post:SendoDraft|null,already_started?:boolean}}>(
    `${sendoAgentBase}/${action}`, {}, {headers:systemAdminHeaders(),timeout:600000},
  )
  return result.data.data
}
export async function refreshSendoAnalytics(){
  await axios.post(`${sendoAgentBase}/analytics`, {}, {headers:systemAdminHeaders(),timeout:120000})
}
export async function connectSendoInstagram(username:string){
  const response=await axios.post<{data:{url:string}}>(`${sendoAgentBase}/connect`, {username}, {headers:systemAdminHeaders(),timeout:30000})
  const url=new URL(response.data.data.url)
  if(url.protocol!=='https:' || !['facebook.com','www.facebook.com'].includes(url.hostname) || url.username || url.password || url.port){
    throw new Error('Meta returned an unexpected connection address.')
  }
  return url.href
}
export async function saveSendoCaption(draft:SendoDraft, caption:string){
  const response=await axios.put<{data:SendoDraft}>(`${sendoAgentBase}/drafts/${encodeURIComponent(draft.id)}/caption`, {
    caption,expected_updated_at:draft.updated_at,
  }, {headers:systemAdminHeaders(),timeout:30000})
  return response.data.data
}
export async function reviewSendoDraft(draft:SendoDraft, action:{kind:'reject'}|{kind:'approve-publish',username:string}){
  const payload=action.kind==='reject' ? {} : {expected_username:action.username}
  const response=await axios.post<{data:SendoDraft}>(`${sendoAgentBase}/drafts/${encodeURIComponent(draft.id)}/${action.kind}`, {
    ...payload,expected_updated_at:draft.updated_at,confirm:true,
  }, {headers:systemAdminHeaders(),timeout:180000})
  return response.data.data
}

export async function systemHealthSnapshot(){
  const { data } = await axios.get(`${base}/api/system-health/snapshot`, { headers: { ...systemAdminHeaders() } })
  return data as { data?: any, error?: string }
}

export async function systemHealthStatus(){
  const { data } = await axios.get(`${base}/api/system-health/status`, { headers: { ...systemAdminHeaders() } })
  return data as { data?: { level: 'ok'|'warn'|'crit', reasons: Array<{ level:'ok'|'warn'|'crit', code:string, msg:string, value?:any, threshold?:any, provider?:string, surface?:string }>, uptime_s?: number, now?: number }, error?: string }
}

export async function systemHealthRefreshConfirmation(){
  const { data } = await axios.post(`${base}/api/system-health/confirmation-probe/refresh`, {}, { headers: { ...systemAdminHeaders() } })
  return data as { data?: any, error?: string }
}

export async function systemHealthClearIncidents(){
  const { data } = await axios.post(`${base}/api/system-health/incidents/clear`, {}, { headers: { ...systemAdminHeaders() } })
  return data as { data?: { cleared: number }, error?: string }
}

// -------- Autonomous organic social agent --------
export type SocialAgentStage = 'analyzer'|'copy'|'image_prompt'|'reviewer'|'learning'
export type SocialAgentPipelineConfig = {
  [K in `${SocialAgentStage}_model` | `${SocialAgentStage}_instructions`]: string
} & { [K in `${SocialAgentStage}_reasoning`]: 'low'|'medium'|'high' }
  & { [K in `${SocialAgentStage}_max_output_tokens`]: number }

export type SocialAgentConfig = SocialAgentPipelineConfig & {
  openai_image_model: string
  image_quality: 'low'|'medium'|'high'
  image_repair_quality: 'low'|'medium'|'high'
  image_repair_model: 'same'|'gpt-image-2.5-sunburst'
  image_size: '1024x1024'|'1024x1280'|'1024x1536'
  image_instructions: string
  image_text_mode: 'headline_benefit'|'headline'|'none'
  image_badge_mode: 'price'|'discount'|'none'
  copy_language?: 'darija'|'fusha'
  image_cta_ar: string
  image_follow_cta?: string
  source_image_limit: number
  caption_max_chars: number
  animated_every?: number
  animated_image_model?: 'gpt-image-2.6-flare'|'gpt-image-2.6-sunburst'
  animated_frame_count?: number
  animated_frame_ms?: number
  animated_video_seconds?: number
  cost_instructions: string
  enabled: boolean
  live_publish: boolean
  timezone: string
  schedule_mode: 'rolling'|'legacy'
  posting_window_start: string
  posting_window_end: string
  midday_time: string
  evening_time: string
  evening_end_time: string
  batch_size: number
  midday_post_interval_minutes: number
  post_interval_minutes: number
  prepare_minutes_before: number
  creative_variants: number
  minimum_review_score: number
  max_review_attempts: number
  minimum_inventory: number
  image_provider: 'openai'|'gemini'
  gemini_image_model: 'gemini-3.1-flash-image'|'gemini-3.1-flash-lite-image'|'gemini-3-pro-image'
  quantity_offer_enabled: boolean
  approved_quantity_offer_ar: string
  brand_notes: string
  hashtags: string[]
  analytics_lookback_days: number
  content_themes_enabled?: boolean
  brand_promises?: Record<string, string>
  dm_offer_enabled?: boolean
  dm_offer_extra_percent?: number
  dm_offer_max_total_percent?: number
  dm_offer_min_extra_percent?: number
  dm_offer_every?: number
  dm_offer_valid_days?: number
}

export type SocialAgentPost = {
  id: string
  run_id: string
  store: string
  slot: 'midday'|'evening'|'rolling'
  position: number
  status: string
  scheduled_for: string
  product_id: string
  product: any
  strategy: any
  assets: any[]
  review: any
  platforms: any
  metrics: any
  error?: any
  updated_at?: string
  publish_caption?: string
}

export type InstagramRecovery = {
  last_tick_at?: string | null
  phase?: string | null
  last_post_id?: string | null
  next_publish_at?: string | null
  last_outcome?: string | null
}

export type SocialAgentDashboard = {
  config: SocialAgentConfig
  text_generator?: { configured: boolean, dedicated: boolean, credential_label: string }
  image_generator: { provider: 'openai'|'gemini', model: string, label: string, configured: boolean, ready: boolean }
  learning: any
  runs: any[]
  posts: SocialAgentPost[]
  best_posts: SocialAgentPost[]
  stats: {
    generated: number
    review_approved: number
    published: number
    rejected: number
    total_reach: number
    total_interactions: number
    engagement_rate: number
  }
  scheduler: { endpoint: string, secret_configured: boolean, last_tick_at?: string|null, instagram_recovery?: InstagramRecovery|null, last_analytics: any, mode?: string, daily_post_count?: number, daily_batch_count?: number, catalog_refresh?: string }
}

export async function socialAgentDashboard(store?: string){
  const s = store ?? selectedStore() ?? 'irrakids'
  const { data } = await axios.get(`${base}/api/social-agent/dashboard?store=${encodeURIComponent(s)}`, { headers: { ...systemAdminHeaders() } })
  return data as { data?: SocialAgentDashboard, error?: string }
}

export async function instagramRecoveryStatus(store: string, signal: AbortSignal) {
  const {data} = await axios.get(`${base}/api/social-agent/instagram-recovery`, {
    params: {store}, headers: systemAdminHeaders(), signal, timeout: 15000,
  })
  return data as {data: InstagramRecovery | null}
}

export async function socialAgentCatalog(store?: string, limit=20){
  const s = store ?? selectedStore() ?? 'irrakids'
  const { data } = await axios.get(`${base}/api/social-agent/catalog-preview?store=${encodeURIComponent(s)}&limit=${limit}`, { headers: { ...systemAdminHeaders() }, timeout: 90000 })
  return data as { data?: { season: string, products: any[], active_count: number, eligible_count: number }, error?: string }
}

export async function socialAgentConnection(store?: string){
  const s = store ?? selectedStore() ?? 'irrakids'
  const { data } = await axios.get(`${base}/api/social-agent/connection?store=${encodeURIComponent(s)}`, { headers: { ...systemAdminHeaders() }, timeout: 60000 })
  return data as { data?: any, error?: string }
}

export async function saveSocialAgentConfig(store: string, patch: Partial<SocialAgentConfig>, confirmLive=false){
  const { data } = await axios.put(`${base}/api/social-agent/config`, { store, patch, confirm_live_publish: confirmLive }, { headers: { ...systemAdminHeaders() } })
  return data as { data?: { config: SocialAgentConfig, armed_preview_posts: number }, error?: string }
}

export async function queueSocialAgentBatch(store: string, slot: 'midday'|'evening'|'rolling', prepareOneNow=true){
  const { data } = await axios.post(`${base}/api/social-agent/batches`, { store, slot, prepare_one_now: prepareOneNow }, { headers: { ...systemAdminHeaders() }, timeout: 600000 })
  return data as { data?: any, error?: string }
}

export async function prepareNextSocialPost(store: string){
  const { data } = await axios.post(`${base}/api/social-agent/prepare-next`, { store }, { headers: { ...systemAdminHeaders() }, timeout: 600000 })
  return data as { data?: any, error?: string }
}

export async function publishDueSocialPosts(store: string){
  const { data } = await axios.post(`${base}/api/social-agent/publish-due`, { store }, { headers: { ...systemAdminHeaders() }, timeout: 300000 })
  return data as { data?: any[], error?: string }
}

export async function publishSocialPost(store: string, postId: string, force=false){
  const { data } = await axios.post(`${base}/api/social-agent/posts/${encodeURIComponent(postId)}/publish`, { store, force, confirm: true }, { headers: { ...systemAdminHeaders() }, timeout: 300000 })
  return data as { data?: SocialAgentPost, error?: string }
}

export async function getSocialPostReview(store:string, postId:string){
  const {data}=await axios.get(`${base}/api/social-agent/posts/${encodeURIComponent(postId)}/review`, {params:{store},headers:systemAdminHeaders()})
  return data as {data?:SocialAgentPost,error?:string}
}

export type SocialPlatform = 'facebook' | 'instagram'

export async function socialRecoveryPosts(store: string, offset: number, limit: number, group?: 'delivery' | 'review') {
  const {data} = await axios.get(`${base}/api/social-agent/recovery`, {
    params: {store, offset, limit, group}, headers: systemAdminHeaders(),
  })
  return data as {data?: {posts: SocialAgentPost[], total: number}, error?: string}
}

export async function updateSocialHandoff(store: string, post: SocialAgentPost, action:
  | {kind: 'handoff' | 'handoff-release'}
  | {kind: 'handoff-receipt', platform: SocialPlatform, permalink: string}
) {
  const {kind, ...receipt} = action
  const {data} = await axios.post(`${base}/api/social-agent/posts/${encodeURIComponent(post.id)}/${kind}`, {
    store, expected_updated_at: post.updated_at, confirm: true, ...receipt,
  }, {headers: systemAdminHeaders()})
  return data as {data?: SocialAgentPost, error?: string}
}

export async function generateSocialReviewDraft(store:string, postId:string){
  const {data}=await axios.post(`${base}/api/social-agent/posts/${encodeURIComponent(postId)}/review-draft`, {store}, {headers:systemAdminHeaders(),timeout:600000})
  return data
}

export async function approveAndPublishSocialPost(store:string, postId:string, candidate:number, updatedAt:string, note:string){
  const {data}=await axios.post(`${base}/api/social-agent/posts/${encodeURIComponent(postId)}/approve-publish`,
    {store,candidate,expected_updated_at:updatedAt,note,confirm:true}, {headers:systemAdminHeaders(),timeout:300000})
  return data as {data?:SocialAgentPost,error?:string}
}

export async function refreshSocialAnalytics(store: string){
  const { data } = await axios.post(`${base}/api/social-agent/analytics`, { store }, { headers: { ...systemAdminHeaders() }, timeout: 300000 })
  return data as { data?: any, error?: string }
}

// -------- Governed paid ad launcher --------
export type AdLauncherJob = {
  id:string
  store:string
  status:'queued'|'running'|'approved'|'rejected'|'failed'|'launching'|'launched'|'launch_failed'
  stage:string
  progress:number
  created_at?:string
  updated_at?:string
  launched_at?:string
  request?:any
  activity?:Array<{
    at?:string
    stage?:string
    status?:string
    title?:string
    summary?:string
    source?:string
  }>
  result?:{
    product?:any
    landing_page?:any
    uploaded_media?:any[]
    generated_media?:any[]
    plan?:any
    review?:any
    meta?:any
    model?:string
    model_reasoning_effort?:string
    review_model?:string
    review_reasoning_effort?:string
    reasoning_summaries?:{
      creative_strategy?:string[]
      independent_review?:string[]
    }
    image_model?:string
    meta_api_version?:string
  }
  error?:{type?:string,message?:string}|null
}

export type AdLauncherProductCard = {
  job_id:string
  store:string
  status:string
  created_at?:string
  updated_at?:string
  product_id:string
  product_title:string
  cover_url?:string|null
  review_score?:number|null
  request:any
}

export async function adLauncherConnection(store:string,adAccountId?:string){
  const params=new URLSearchParams({store})
  if(adAccountId) params.set('ad_account_id',adAccountId)
  const { data } = await axios.get(`${base}/api/ad-launcher/connection?${params.toString()}`, {
    headers:{...systemAdminHeaders()}, timeout:60000,
  })
  return data as { data?:any, error?:string }
}

export async function createAdLauncherJob(payload:{
  store:string
  ad_account_id?:string
  source_job_id?:string
  product_id:string
  landing_url?:string
  daily_budget_per_adset_usd:number
  adset_count:2|3
  creative_type:'image'|'carousel'|'video'
  ai_generated_adsets:boolean
  countries:string[]
  timezone?:string
  auto_launch?:boolean
  confirm_live_launch?:boolean
  files:File[]
}){
  const form=new FormData()
  form.append('store',payload.store)
  if(payload.ad_account_id) form.append('ad_account_id',payload.ad_account_id)
  form.append('product_id',payload.product_id)
  if(payload.landing_url) form.append('landing_url',payload.landing_url)
  if(payload.source_job_id) form.append('source_job_id',payload.source_job_id)
  form.append('daily_budget_per_adset_usd',String(payload.daily_budget_per_adset_usd))
  form.append('adset_count',String(payload.adset_count))
  form.append('creative_type',payload.creative_type)
  form.append('ai_generated_adsets',String(!!payload.ai_generated_adsets))
  form.append('countries',JSON.stringify(payload.countries||['MA']))
  form.append('timezone',payload.timezone||'Africa/Casablanca')
  form.append('auto_launch',String(!!payload.auto_launch))
  form.append('confirm_live_launch',String(!!payload.confirm_live_launch))
  for(const file of payload.files||[]) form.append('files',file)
  const {data}=await axios.post(`${base}/api/ad-launcher/jobs`,form,{
    headers:{...systemAdminHeaders(),'Content-Type':'multipart/form-data'},timeout:300000,
  })
  return data as {data?:{job_id:string,status:string},error?:string}
}

export async function getAdLauncherJob(store:string,jobId:string){
  const {data}=await axios.get(`${base}/api/ad-launcher/jobs/${encodeURIComponent(jobId)}?store=${encodeURIComponent(store)}`,{
    headers:{...systemAdminHeaders()},timeout:60000,
  })
  return data as {data?:AdLauncherJob,error?:string}
}

export async function getAdLauncherProductCards(store?:string){
  const query=store?`?store=${encodeURIComponent(store)}`:''
  const {data}=await axios.get(`${base}/api/ad-launcher/product-cards${query}`,{
    headers:{...systemAdminHeaders()},timeout:60000,
  })
  return data as {data?:AdLauncherProductCard[],error?:string}
}

export async function retryAdLauncherJob(store:string,jobId:string){
  const {data}=await axios.post(`${base}/api/ad-launcher/jobs/${encodeURIComponent(jobId)}/retry`,{store,confirm:true},{
    headers:{...systemAdminHeaders()},timeout:60000,
  })
  return data as {data?:{job_id:string,status:string},error?:string}
}

export async function launchAdLauncherJob(store:string,jobId:string){
  const {data}=await axios.post(`${base}/api/ad-launcher/jobs/${encodeURIComponent(jobId)}/launch`,{store,confirm:true},{
    headers:{...systemAdminHeaders()},timeout:600000,
  })
  return data as {data?:any,error?:string}
}


export async function startSocialAgentNow(store: string){
  const { data } = await axios.post(`${base}/api/social-agent/start-now`, { store }, { headers: { ...systemAdminHeaders() }, timeout: 600000 })
  return data
}

// -------- Marketplace Agent (Shopify -> Chattbase -> Facebook Marketplace) --------
export type MarketplaceAgentConfig = {
  enabled: boolean
  publish_mode: 'assisted' | 'auto'
  copy_language: 'darija' | 'fusha' | 'french'
  default_city: string
  default_category: string
  default_condition: string
  minimum_inventory: number
  daily_listing_cap: number
  rotation_days: number
  brand_promises: string
  brand_notes: string
  model: string
  chattbase_base_url: string
  chattbase_workspace: string
  default_profile_id: string
  has_chattbase_agent_key?: boolean
  has_chattbase_webhook_secret?: boolean
}

export type MarketplaceAgentListing = {
  id: string
  store: string
  status: string
  shopify_product_id: string
  shopify_handle: string
  product?: any
  title: string
  price_mad: number
  category: string
  condition: string
  location: string
  description: string
  images: string[]
  tags: string[]
  strategy?: any
  target_profile_id: string
  publish_mode: 'assisted' | 'auto'
  chattbase_listing_id: string
  fb_listing_id: string
  fb_listing_url: string
  error?: { message?: string } | null
  published_at?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export type MarketplaceAgentDashboard = {
  store: string
  config: MarketplaceAgentConfig
  bridge: {
    connected: boolean
    workspace?: string
    profiles: Array<{ asset_id: string; name: string; city: string; status: string; active: boolean; safety_mode: string }>
    counts?: Record<string, number>
    ai_mode?: string
    error?: string
  }
  summary: {
    drafts: number
    queued: number
    published: number
    failed: number
    active_profiles: number
    open_chats: number
  }
  listings: MarketplaceAgentListing[]
  events: Array<{ id: string; event_type: string; payload: any; created_at: string }>
}

export async function marketplaceAgentDashboard(store: string){
  const { data } = await axios.get(`${base}/api/marketplace-agent/dashboard?store=${encodeURIComponent(store)}`, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: MarketplaceAgentDashboard; error?: string }
}

export async function saveMarketplaceAgentConfig(store: string, patch: Record<string, any>){
  const { data } = await axios.put(`${base}/api/marketplace-agent/config`, { store, patch }, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: MarketplaceAgentConfig; error?: string }
}

export async function marketplaceAgentCatalog(store: string, limit = 30){
  const { data } = await axios.get(`${base}/api/marketplace-agent/catalog?store=${encodeURIComponent(store)}&limit=${limit}`, {
    headers: { ...systemAdminHeaders() }, timeout: 120000,
  })
  return data as { data?: { items: any[]; total: number }; error?: string }
}

export async function generateMarketplaceListing(payload: {
  store: string; product_id?: string; target_profile_id?: string; city?: string; publish_mode?: string
}){
  const { data } = await axios.post(`${base}/api/marketplace-agent/listings/generate`, payload, {
    headers: { ...systemAdminHeaders() }, timeout: 120000,
  })
  return data as { data?: MarketplaceAgentListing; error?: string }
}

export async function generateMarketplaceBatch(store: string, count = 3, target_profile_id = ''){
  const { data } = await axios.post(`${base}/api/marketplace-agent/listings/batch`, { store, count, target_profile_id }, {
    headers: { ...systemAdminHeaders() }, timeout: 240000,
  })
  return data as { data?: { items: MarketplaceAgentListing[] }; error?: string }
}

export async function updateMarketplaceListing(listingId: string, payload: Record<string, any>){
  const { data } = await axios.patch(`${base}/api/marketplace-agent/listings/${encodeURIComponent(listingId)}`, payload, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: MarketplaceAgentListing; error?: string }
}

export async function queueMarketplaceListing(listingId: string, payload: { store: string; target_profile_id?: string; publish_mode?: string }){
  const { data } = await axios.post(`${base}/api/marketplace-agent/listings/${encodeURIComponent(listingId)}/queue`, payload, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: MarketplaceAgentListing; error?: string }
}

export async function rejectMarketplaceListing(listingId: string, store: string){
  const { data } = await axios.post(`${base}/api/marketplace-agent/listings/${encodeURIComponent(listingId)}/reject`, { store }, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: MarketplaceAgentListing; error?: string }
}

export async function syncMarketplaceChattbase(store: string){
  const { data } = await axios.post(`${base}/api/marketplace-agent/sync`, { store }, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: any; error?: string }
}

export async function marketplaceAgentConversations(store: string){
  const { data } = await axios.get(`${base}/api/marketplace-agent/conversations?store=${encodeURIComponent(store)}`, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: { items: any[]; connected: boolean }; error?: string }
}

export async function replyMarketplaceConversation(store: string, threadId: string, text: string){
  const { data } = await axios.post(`${base}/api/marketplace-agent/conversations/${encodeURIComponent(threadId)}/reply`, { store, text }, {
    headers: { ...systemAdminHeaders() }, timeout: 60000,
  })
  return data as { data?: any; error?: string }
}

