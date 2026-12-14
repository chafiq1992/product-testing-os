"use client"

import {useCallback,useEffect,useRef,useState} from 'react'
import {Activity,BarChart3,Instagram,Loader2,Power} from 'lucide-react'
import AdminLogin from '../AdminLogin'
import {Card,Metric,ControlRoomHeader,ControlRoomTabs} from '../ControlRoom'
import SocialAgentNav from '../SocialAgentNav'
import DraftImage from './DraftImage'
import DraftReview,{errorMessage,statusLabels} from './DraftReview'
import SendoSettings from './SendoSettings'
import SendoProduction,{localTime} from './SendoProduction'
import {
  connectSendoInstagram,getSendoDashboard,setSendoDraftAutomation,systemHealthMe,saveSendoConfig,runSendoBatch,refreshSendoAnalytics,
  SENDO_INSTAGRAM_USERNAME,type SendoConfig,type SendoDashboard,type SendoDraft,
} from '@/lib/api'

const button='rounded-xl border bg-white px-4 py-2.5 text-sm font-semibold text-slate-800 disabled:opacity-40'
const callbackErrors:Record<string,string>={
  denied:'Meta authorization was cancelled.',
  permissions:'Meta did not grant the permissions needed for Sendo Instagram publishing.',
  account_mismatch:'The selected Facebook Page is linked to a different Instagram account.',
  failed:'Couldn’t finish the Instagram connection. Try connecting again.',
}

export default function SendoAgentPage(){
  const [auth,setAuth]=useState<boolean|null>(null)
  const [data,setData]=useState<SendoDashboard|null>(null)
  const [selected,setSelected]=useState<{draft:SendoDraft,username:string|null}|null>(null)
  const [filter,setFilter]=useState('all')
  const [visible,setVisible]=useState(12)
  const [tab,setTab]=useState<'dashboard'|'settings'>('dashboard')
  const [edits,setEdits]=useState<Partial<SendoConfig>>({})
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')
  const [loadError,setLoadError]=useState('')
  const [notice,setNotice]=useState('')
  const [username,setUsername]=useState<string>(SENDO_INSTAGRAM_USERNAME)
  const [callback,setCallback]=useState('')
  const seq=useRef(0)
  const refresh=useCallback(async ()=>{
    const id=++seq.current
    try{
      const result=await getSendoDashboard()
      if(id===seq.current){setData(result);setLoadError('')}
      return result
    }catch(problem:any){
      if(id===seq.current){
        if(problem?.response?.status===401){setData(null);setSelected(null);setAuth(false)}
        else setLoadError(errorMessage(problem))
      }
      return null
    }
  },[])
  useEffect(()=>{
    let active=true
    setCallback(new URLSearchParams(window.location.search).get('instagram') || '')
    systemHealthMe().then(response=>{if(active)setAuth(!response.error)}).catch(()=>{if(active)setAuth(false)})
    return ()=>{active=false;seq.current++}
  },[])
  useEffect(()=>{
    if(auth)refresh()
  },[auth,refresh])
  const activeWork=!!busy||data?.drafts.some(draft=>['generating','approved','publishing','verifying'].includes(draft.status))
  useEffect(()=>{
    if(!auth)return
    let pending=false
    async function check(){
      if(document.hidden || pending)return
      pending=true
      try{await refresh()}finally{pending=false}
    }
    const timer=window.setInterval(check,activeWork?30000:180000)
    document.addEventListener('visibilitychange',check)
    return ()=>{window.clearInterval(timer);document.removeEventListener('visibilitychange',check)}
  },[auth,refresh,activeWork])
  async function act(kind:string,fn:()=>Promise<void>){
    if(busy)return
    setBusy(kind);setError('');setNotice('')
    try{await fn()}catch(problem){setError(errorMessage(problem))}
    finally{await refresh();setBusy('')}
  }
  function saved(draft:SendoDraft){
    setSelected(null)
    setData(old=>old?{...old,drafts:old.drafts.map(item=>item.id===draft.id?draft:item)}:old)
    setNotice(draft.status==='published'?'Instagram publication confirmed.':`Draft status · ${statusLabels[draft.status] || draft.status}`)
    refresh()
  }
  async function connect(event:React.FormEvent){
    event.preventDefault()
    if(busy||username.trim().replace(/^@/,'').toLowerCase()!==SENDO_INSTAGRAM_USERNAME)return
    setBusy('connect');setError('');setCallback('')
    try{window.location.assign(await connectSendoInstagram(username.trim().replace(/^@/,'')))}
    catch(problem){setError(errorMessage(problem));setBusy('')}
  }
  const dirty=Object.keys(edits).length>0
  function change<K extends keyof SendoConfig>(key:K,value:SendoConfig[K]){
    setEdits(previous=>{
      const next={...previous,[key]:value}
      if(JSON.stringify(data?.config?.[key])===JSON.stringify(value))delete next[key]
      return next
    })
  }
  function save(){
    const patch={...edits}
    if(patch.hashtags)patch.hashtags=patch.hashtags.map(v=>v.trim()).filter(Boolean)
    return act('save',async()=>{
      const config=await saveSendoConfig(patch)
      setData(old=>old?{...old,config}:old);setEdits({});setNotice('Sendo settings saved.')
    })
  }
  function batch(action:'start-now'|'batches'|'prepare-next'){
    return act(action==='prepare-next'?'next':action,async()=>{
      const result=await runSendoBatch(action)
      if(result.post){
        setFilter('all');setVisible(12)
      }
      const outcome=result.post?' · '+(statusLabels[result.post.status] || result.post.status):''
      setNotice(action==='start-now'?(result.already_started?'Today’s batch was already started.':'Today’s batch started.')+outcome
        : action==='batches'?(result.run?'Current batch queued.':'No batch due.')+outcome
        : result.post?'Next queued post processed'+outcome:'No queued post is ready to create.')
    })
  }
  if(auth===null)return <div className="flex min-h-screen items-center justify-center bg-slate-50"><Loader2 className="animate-spin" aria-label="Checking administrator session"/></div>
  if(!auth)return <AdminLogin title="Sendo Delivery sign-in" onReady={()=>setAuth(true)}/>
  const drafts=data?.drafts || []
  const rows=drafts.filter(draft=>filter==='all'||(filter==='approved'?['approved','publishing','verifying','publish_failed'].includes(draft.status):draft.status===filter))
  const account=data?.account
  const connected=account?.ready && account.username?.toLowerCase()===SENDO_INSTAGRAM_USERNAME
  const config=data?.config
  const stats=data?.stats
  const measured=!!stats?.measured_posts
  const inspect=(draft:SendoDraft)=>setSelected({draft,username:account?.username || null})
  const allowedNavigation=()=>!dirty||window.confirm('Discard unsaved Sendo settings before changing agents?')
  const accountPanel=data?<Card className="p-5">
    <div><h2 className="flex items-center gap-2 font-semibold"><Instagram size={17}/> Instagram destination</h2>
            {connected ? <p className="mt-2 text-sm font-semibold text-teal-800">Connected to @{SENDO_INSTAGRAM_USERNAME}</p>
              : <><p className="mt-2 text-sm font-semibold text-slate-900">@{SENDO_INSTAGRAM_USERNAME}</p>
                <p className="mt-1 text-sm text-amber-800">{account?.reason || 'Connect the Sendo Instagram account before publishing.'}</p>
                <form onSubmit={connect} className="mt-3 space-y-2">
                  <label htmlFor="sendo-handle" className="text-sm font-semibold">Sendo Instagram username</label>
                  <div className="flex flex-wrap gap-2"><input type="text" id="sendo-handle" value={username} autoCapitalize="none" autoCorrect="off" spellCheck={false}
                    placeholder="@username" pattern="@?[A-Za-z0-9._]{1,30}" maxLength={31} required onChange={event=>setUsername(event.target.value)}
                    className="min-w-0 rounded-lg border px-3 py-2 text-sm"/>
                    <button disabled={!!busy||username.trim().replace(/^@/,'').toLowerCase()!==SENDO_INSTAGRAM_USERNAME} className={button}>{busy==='connect'?'Opening Meta…':'Continue to Meta'}</button></div>
                  <p className="text-xs text-slate-500">On Meta, select the Facebook Page linked to this exact Instagram account.</p>
                </form></>}
          </div>
  </Card>:null
  return <div className="min-h-screen bg-slate-50 text-slate-800">
    <ControlRoomHeader subtitle="Sendo Delivery · Instagram publishing" enabled={config?.enabled} busy={!!busy}
      onToggle={()=>{if(config && (!config.enabled?window.confirm(config.auto_publish_after_24h
        ?'Turn the Sendo agency on and resume draft generation and 24-hour auto-publishing?'
        :'Turn the Sendo agency on and resume scheduled draft generation?'):true)){
        act('agency-toggle',async()=>{await setSendoDraftAutomation(!config.enabled);setNotice(`Sendo agency turned ${config.enabled?'off':'on'}.`)})
      }}} onRefresh={refresh}>
      <span className="rounded-xl border bg-white px-3 py-2 text-sm font-medium">Sendo Delivery</span>
    </ControlRoomHeader>
    <main className="mx-auto max-w-[1500px] space-y-6 px-4 py-6 md:px-7">
      <SocialAgentNav current="sendo" disabled={!!busy} allowNavigation={allowedNavigation}/>
      <ControlRoomTabs tab={tab} onChange={setTab}/>
      {callbackErrors[callback]&&<p role="alert" className="rounded-xl bg-amber-50 p-3 text-sm text-amber-800">{callbackErrors[callback]}</p>}
      {notice&&<p role="status" className="rounded-xl bg-teal-50 p-3 text-sm text-teal-800">{notice}</p>}
      {error&&<p role="alert" className="rounded-xl bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
      {loadError&&<p role="alert" className="rounded-xl bg-amber-50 p-3 text-sm text-amber-800">{loadError} <button onClick={refresh} className="ml-2 underline">Refresh dashboard</button></p>}
      {!data&&!loadError&&<p role="status" className="text-sm text-slate-500">Loading Sendo dashboard…</p>}
      {data && !config && <p role="alert" className="rounded-xl bg-amber-50 p-4 text-sm">Sendo scheduling settings are unavailable. Refresh the dashboard.</p>}
      {tab==='settings' && config && <>
        <SendoSettings config={{...config,...edits}} busy={!!busy} dirty={dirty} change={change} discard={()=>setEdits({})} save={save}/>
        {accountPanel}
      </>}
      {tab==='dashboard' && data && config && <>
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white px-5 py-4 text-sm">
          <span className="font-semibold">AI workspace · Sendo Delivery</span>
          <span className="text-slate-500">Caption · {config.copy_model} · {config.copy_reasoning} reasoning</span>
        </div>
        <section className="overflow-hidden rounded-3xl bg-slate-950 p-6 text-white md:p-8">
          <div className="grid gap-7 lg:grid-cols-[1.25fr_.75fr] lg:items-end">
            <div><div className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs ${config.enabled?'border-emerald-400/30 bg-emerald-400/10 text-emerald-200':'border-white/15 bg-white/5 text-slate-300'}`}><Power size={14}/>{config.enabled?'Agency is ON':'Agency is OFF'}</div>
              <h2 className="mt-5 max-w-3xl text-3xl font-bold tracking-tight md:text-5xl">Sendo Delivery</h2>
              <p className="mt-4 max-w-2xl text-sm leading-6 text-slate-300">One service feature per post for Moroccan merchants. Drafts are scheduled from {config.posting_window_start} to {config.posting_window_end} in {config.timezone}, every {config.post_interval_minutes} minutes in batches of {config.batch_size}. {config.auto_publish_after_24h
                ? config.enabled ? 'Complete drafts still awaiting approval after 24 hours publish automatically.' : 'Draft generation and automatic publishing are paused.'
                : 'Each post waits for your review before it goes to Instagram.'}</p>
            </div>
            <div className="grid gap-3 text-sm sm:grid-cols-3 lg:grid-cols-1 xl:grid-cols-3">
              <div className="rounded-2xl border border-white/10 bg-white/5 p-4"><p className="text-slate-400">Instagram destination</p><p className="mt-2 break-all font-semibold">@{SENDO_INSTAGRAM_USERNAME}</p><p className={`mt-2 text-xs ${connected?'text-emerald-200':'text-amber-200'}`}>{connected?'Connected':'Needs connection'}</p></div>
              <div className="rounded-2xl border border-white/10 bg-white/5 p-4"><p className="text-slate-400">Image generator</p><p className="mt-2 font-semibold">{config.image_provider==='gemini'?'Gemini':'OpenAI'}</p><p className="mt-2 break-words text-xs text-slate-300">{config.image_provider==='gemini'?config.gemini_image_model:config.openai_image_model}</p></div>
              <div className="rounded-2xl border border-white/10 bg-white/5 p-4"><p className="text-slate-400">Generation scheduler</p><p className="mt-2 font-semibold">{data.scheduler.daily_post_count} slots · {data.scheduler.daily_batch_count} batches/day</p>
                <p className="mt-2 text-xs text-slate-300">{data.scheduler.last_tick_at?`Last check-in ${localTime(data.scheduler.last_tick_at,config.timezone,true)}`:'No check-in recorded.'}</p></div>
            </div>
          </div>
        </section>
        {!connected&&accountPanel}
        {stats&&<div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
          <Metric label="Generated" value={stats.generated} note="Last 45 days"/>
          <Metric label="Awaiting approval" value={stats.awaiting_approval} note={config.enabled && config.auto_publish_after_24h ? 'Auto-publishes after 24 hours' : 'Waiting for review'}/>
          <Metric label="Approved" value={stats.review_approved} note="Explicit human approvals"/>
          <Metric label="Published" value={stats.published} note="Instagram receipt recorded"/>
          <Metric label="Organic reach" value={measured&&stats.total_reach!=null?stats.total_reach.toLocaleString():'—'} note={measured?`${stats.measured_posts} measured posts`:'No measurements yet'}/>
          <Metric label="Engagement" value={measured&&stats.engagement_rate!=null?`${stats.engagement_rate.toFixed(1)}%`:'—'} note={measured&&stats.total_interactions!=null?`${stats.total_interactions.toLocaleString()} interactions`:'No measurements yet'}/>
        </div>}
        <SendoProduction data={data} busy={busy} dirty={dirty} onAction={batch} review={inspect}/>
        <div className="grid gap-6 xl:grid-cols-[1.1fr_.9fr]">
          <Card className="p-5"><div className="flex flex-wrap items-center justify-between gap-2"><h2 className="flex items-center gap-2 font-bold"><Activity size={18} className="text-fuchsia-600"/>Closed-loop learning memory</h2>
            <button disabled={!!busy||!connected} type="button" className={button} onClick={()=>act('analytics',async()=>{await refreshSendoAnalytics();setNotice('Sendo analytics refreshed.')})}><BarChart3 size={15} className="mr-1 inline"/>Refresh analytics</button></div>
            <p className="mt-2 text-sm text-slate-600">{data.learning?.summary || 'Awaiting Instagram performance measurements.'}</p>
            {data.learning?.sample_size>0&&<p className="mt-2 text-xs text-slate-500">{data.learning.sample_size} measured posts</p>}
            {!!data.learning?.winning_patterns?.length&&<><h3 className="mt-4 text-xs font-semibold uppercase text-emerald-700">Winning patterns</h3><ul className="mt-2 list-disc pl-5 text-sm">{data.learning.winning_patterns.map((v,i)=><li key={i}>{v}</li>)}</ul></>}
            {!!data.learning?.next_rules?.length&&<><h3 className="mt-4 text-xs font-semibold uppercase text-blue-700">Next experiments</h3><ul className="mt-2 list-disc pl-5 text-sm">{data.learning.next_rules.map((v,i)=><li key={i}>{v}</li>)}</ul></>}
            {!!data.best_posts?.length&&<><h3 className="mt-4 text-sm font-semibold">Top measured posts</h3><ul className="mt-2 space-y-1 text-sm">{data.best_posts.map(d=><li key={d.id}><button onClick={()=>inspect(d)} className="text-fuchsia-700 underline">{d.topic_title}</button>{d.metrics?.reach!=null?` · ${d.metrics.reach.toLocaleString()} reach`:''}</li>)}</ul></>}
            {data.scheduler.last_analytics&&<p className="mt-3 text-xs text-slate-500">Last measurement · {new Date(data.scheduler.last_analytics).toLocaleString()}</p>}
          </Card>
          <Card className="p-5"><h2 className="font-bold">Feature rotation</h2><p className="mt-1 text-xs text-slate-500">Verified Sendo topics available for upcoming batches.</p>
            <ul className="mt-4 grid gap-2 sm:grid-cols-2">{data.topics.map(topic=><li key={topic.key} className="rounded-lg border px-3 py-2 text-sm">{topic.title}</li>)}</ul>
          </Card>
        </div>
      <section aria-label="Creative queue" className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-xl font-bold">Creative queue</h2>
          <div className="flex items-center gap-2 text-sm"><label htmlFor="sendo-filter">Show</label><select id="sendo-filter" value={filter} onChange={event=>{setFilter(event.target.value);setVisible(12)}} className="rounded-lg border bg-white px-3 py-2">
            <option value="all">Recent drafts</option><option value="awaiting_approval">Awaiting approval</option><option value="approved">Approved for delivery</option>
            <option value="published">Published</option><option value="rejected">Rejected</option><option value="generation_failed">Generation failed</option>
          </select></div></div>
        {data&&rows.length===0&&<p className="rounded-xl border border-dashed bg-white p-8 text-center text-slate-600">{drafts.length?'No recent drafts match this filter.':'No Sendo drafts yet.'}</p>}
        <div className="space-y-4">{rows.slice(0,visible).map(draft=><article key={draft.id} className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
          <div className="grid md:grid-cols-[220px_1fr]">
            <div className="bg-slate-100"><DraftImage draft={draft}/></div>
            <div className="p-5">
              <p className="text-xs font-semibold uppercase tracking-[0.12em] text-fuchsia-700">{statusLabels[draft.status] || draft.status}</p>
              <h3 className="mt-2 text-lg font-bold">{draft.topic_title || 'Sendo draft'}</h3>
              <p className="mt-1 text-xs text-slate-500">{draft.scheduled_for&&config?`Scheduled ${localTime(draft.scheduled_for,config.timezone,true)} · `:''}Created {new Date(draft.created_at).toLocaleString()}</p>
              {draft.editorial_angle&&<p className="mt-2 text-xs font-semibold text-slate-600">{draft.editorial_angle}</p>}
              {draft.caption&&<p dir="auto" className="mt-3 line-clamp-3 whitespace-pre-line rounded-xl bg-slate-50 p-3 text-sm leading-6">{draft.caption}</p>}
              <button type="button" onClick={()=>inspect(draft)} className="mt-4 rounded-xl border px-3 py-2 text-sm font-semibold hover:bg-slate-50">
                {draft.status==='awaiting_approval'?'Review draft':draft.status==='verifying'?'Check publication':draft.status==='publish_failed'?'Review failed delivery':'View draft'}</button>
            </div>
          </div></article>)}</div>
        {rows.length>visible&&<button type="button" className={button} onClick={()=>setVisible(count=>count+12)}>Show more drafts</button>}
      </section>
      </>}
    </main>
    {selected&&<DraftReview key={JSON.stringify([selected.draft.id,selected.draft.updated_at,selected.username])} {...selected}
      dashboard={data} refresh={refresh} onSaved={saved} onClose={()=>setSelected(null)} onReopen={(draft,username)=>setSelected({draft,username})}
      onEdited={async draft=>{
        const current=await refresh()
        const latest=current?.drafts.find(item=>item.id===draft.id) || draft
        setSelected({draft:latest,username:current?.account.username ?? selected.username})
        setNotice('Caption saved. Review it again before approving.')
      }}/>}
  </div>
}
