"use client"

import {useEffect,useRef,useState} from 'react'
import {reviewSendoDraft,saveSendoCaption,SENDO_INSTAGRAM_USERNAME,type SendoDashboard,type SendoDraft} from '@/lib/api'
import DraftImage from './DraftImage'

export const statusLabels:Record<string,string>={
  generating:'Generating', awaiting_approval:'Awaiting approval', approved:'Approved · queued for Instagram',
  publishing:'Publishing', published:'Published', verifying:'Checking publication', publish_failed:'Publishing failed',
  generation_failed:'Generation failed', rejected:'Rejected',
}
export function errorMessage(problem:any){
  const detail=problem?.response?.data?.detail
  return typeof detail==='string'?detail:String(problem?.message || 'Request failed.')
}
export function instagramLink(value?:string|null){
  if(!value)return null
  try{
    const url=new URL(value)
    return url.protocol==='https:' && ['instagram.com','www.instagram.com'].includes(url.host) && !url.username && !url.password ? url.href : null
  }catch{return null}
}
type Props={
  draft:SendoDraft, username:string|null, dashboard:SendoDashboard | null,
  refresh:()=>Promise<SendoDashboard|null>, onSaved:(draft:SendoDraft)=>void, onClose:()=>void,
  onEdited:(draft:SendoDraft)=>void,
  onReopen:(draft:SendoDraft,username:string|null)=>void,
}
export default function DraftReview({draft,username,dashboard,refresh,onSaved,onClose,onEdited,onReopen}:Props){
  const dialog=useRef<HTMLDialogElement>(null)
  const [imageReady,setImageReady]=useState(false)
  const [acknowledged,setAcknowledged]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [refreshRequired,setRefreshRequired]=useState(false)
  const [editing,setEditing]=useState<string|null>(null)
  useEffect(()=>{dialog.current?.showModal()},[])
  const latest=dashboard?.drafts.find(item=>item.id===draft.id) || dashboard?.best_posts?.find(item=>item.id===draft.id)
  const changed=latest?.updated_at!==draft.updated_at || username!==dashboard?.account.username
  const review=draft.status==='awaiting_approval'
  const retry=draft.status==='publish_failed'
  const verify=draft.status==='verifying'
  const canAct=!busy&&!changed&&!refreshRequired
  const pinnedElsewhere=!!draft.username && draft.username!==username
  const ready=dashboard?.account.ready && username?.toLowerCase()===SENDO_INSTAGRAM_USERNAME
  const canSend=canAct && editing===null && ready && !pinnedElsewhere && (
    review ? imageReady && !!draft.caption?.trim() && acknowledged : retry || verify
  )
  const destination=draft.username || SENDO_INSTAGRAM_USERNAME
  const handle=destination?'@'+destination.replace(/^@/,''):''
  const receipt=instagramLink(draft.permalink)
  async function act(action:'publish'|'reject'){
    if(!canAct || (action==='publish' && (!canSend || !username)))return
    if(action==='reject' && (!review || !window.confirm('Reject this Sendo Delivery draft?')))return
    setBusy(true);setError('')
    try{
      const saved=await reviewSendoDraft(draft,action==='reject'?{kind:'reject'}:{kind:'approve-publish',username:username!})
      onSaved(saved)
    }catch(problem){
      setAcknowledged(false);setRefreshRequired(true);setError(errorMessage(problem))
      await refresh()
    }finally{setBusy(false)}
  }
  async function saveCaption(){
    if(!canAct || editing===null || !editing.trim())return
    if(editing.trim()===draft.caption?.trim()){setEditing(null);return}
    setBusy(true);setError('')
    try{
      const saved=await saveSendoCaption(draft,editing)
      setEditing(null);setAcknowledged(false)
      onEdited(saved)
    }catch(problem){
      setRefreshRequired(true);setError(errorMessage(problem))
      await refresh()
    }finally{setBusy(false)}
  }
  async function reopen(){
    setBusy(true)
    try{
      const current=await refresh()
      const saved=current?.drafts.find(item=>item.id===draft.id)
      if(saved && current) {
        setAcknowledged(false);setRefreshRequired(false);setError('')
        onReopen(saved,current.account.username)
      }else setError('Couldn’t reload this draft. Close the review and refresh the queue.')
    }finally{setBusy(false)}
  }
  return <dialog ref={dialog} aria-labelledby="sendo-review-title" onCancel={event=>{if(busy)event.preventDefault();else onClose()}}
    className="fixed inset-0 m-auto max-h-[92vh] w-[min(1040px,96vw)] overflow-y-auto rounded-2xl bg-white p-0 text-slate-900 shadow-xl backdrop:bg-slate-950/60">
    <header className="sticky top-0 z-10 flex items-start justify-between gap-4 border-b bg-white p-5">
      <div><p className="text-xs font-semibold text-teal-700">Sendo Delivery · {statusLabels[draft.status] || draft.status}</p>
        <h2 id="sendo-review-title" className="mt-1 text-xl font-bold">{draft.topic_title || 'Review draft'}</h2></div>
      <button type="button" onClick={onClose} disabled={busy} className="rounded-lg border px-3 py-2 text-sm">Close</button>
    </header>
    <div className="grid gap-5 p-5 md:grid-cols-[1.05fr_1fr]">
      <DraftImage draft={draft} expanded onReady={setImageReady}/>
      <div className="space-y-4">
        {draft.editorial_angle&&<p className="text-sm text-slate-600"><strong>Editorial angle</strong> · {draft.editorial_angle}</p>}
        {draft.scheduled_for&&<p className="text-sm text-slate-600"><strong>Scheduled slot</strong> · {new Date(draft.scheduled_for).toLocaleString(undefined,{timeZone:dashboard?.config?.timezone})} {dashboard?.config?.timezone}</p>}
        <div><div className="flex items-center justify-between gap-2"><h3 className="font-semibold">Instagram caption</h3>
            {review&&editing===null&&<button type="button" disabled={!canAct} onClick={()=>{setEditing(draft.caption||'');setAcknowledged(false)}} className="text-sm font-semibold text-teal-800 underline disabled:opacity-40">Edit caption</button>}</div>
          {editing===null
            ?<p dir="auto" className="mt-2 whitespace-pre-wrap break-words rounded-xl bg-slate-50 p-4 text-sm leading-7">{draft.caption || 'No caption saved.'}</p>
            :<div className="mt-2 space-y-2">
              <textarea dir="auto" aria-label="Instagram caption" maxLength={2200} value={editing} disabled={busy} onChange={event=>setEditing(event.target.value)}
                className="block min-h-56 w-full rounded-xl border border-slate-300 p-4 text-sm leading-7"/>
              <div className="flex items-center gap-2 text-sm">
                <button type="button" disabled={!canAct||!editing.trim()} onClick={saveCaption} className="rounded-lg bg-teal-800 px-3 py-2 font-semibold text-white disabled:opacity-40">{busy?'Saving…':'Save caption'}</button>
                <button type="button" disabled={busy} onClick={()=>setEditing(null)} className="rounded-lg border px-3 py-2">Cancel</button>
                <span className="ml-auto text-xs text-slate-500">{editing.length} / 2200 · the image and its headline don’t change</span>
              </div></div>}
        </div>
        <p className="text-sm"><strong>Destination</strong> · {handle || 'Sendo Instagram account unavailable'}</p>
        <details className="rounded-lg border p-3 text-sm"><summary className="cursor-pointer font-semibold">Review details</summary>
          {draft.headline&&<p className="mt-3" dir="auto"><strong>Headline</strong> · {draft.headline}</p>}
          {draft.alt_text&&<p className="mt-2" dir="auto"><strong>Image description</strong> · {draft.alt_text}</p>}
          {draft.image_prompt&&<p className="mt-2 whitespace-pre-line"><strong>Image prompt</strong> · {draft.image_prompt}</p>}
          {draft.metrics?.reach!=null&&<p className="mt-2"><strong>Measured reach</strong> · {draft.metrics.reach.toLocaleString()}</p>}
        </details>
        {draft.approved_at && <p className="text-sm text-slate-600">{draft.auto_released?'Released automatically':'Approved'} {new Date(draft.approved_at).toLocaleString()}{!draft.auto_released && draft.approved_by && ` by ${draft.approved_by}`}.</p>}
        {draft.status==='approved' && <p className="text-sm text-slate-600">This post is queued for Instagram delivery.</p>}
        {draft.status==='publishing' && <p className="text-sm text-slate-600">Instagram delivery is in progress.</p>}
        {pinnedElsewhere&&(retry||verify)&&<p className="text-sm text-amber-800">This post was approved for {handle}. Reconnect its approved destination to continue delivery.</p>}
        {verify && <p className="text-sm text-amber-800">Instagram may have received the post. Check its publication status before retrying delivery.</p>}
        {receipt && <a href={receipt} target="_blank" rel="noreferrer" className="inline-block text-sm font-semibold text-teal-800 underline">View Instagram post</a>}
        {!receipt && draft.media_id && <p className="break-all text-xs text-slate-600">Instagram media ID · {draft.media_id}</p>}
        {draft.error && <p className="rounded-lg bg-amber-50 p-3 text-sm text-amber-800">{draft.error}</p>}
        {error && <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
        {(changed||refreshRequired) && <div className="space-y-2 rounded-lg bg-amber-50 p-3 text-sm">Refresh the saved draft and destination before taking another action.
          <button type="button" disabled={busy} onClick={reopen} className="block font-semibold underline">Refresh review</button></div>}
        {review&&<label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={acknowledged} disabled={!canAct || !imageReady || !ready} onChange={event=>setAcknowledged(event.target.checked)} className="mt-1"/>
          <span>I reviewed this image and caption and approve this post for {handle || 'the Sendo Instagram account'}.</span></label>}
        {(review||retry||verify)&&!ready&&<p className="text-sm text-amber-800">{dashboard?.account.reason || `Connect @${SENDO_INSTAGRAM_USERNAME} to publish.`}</p>}
        <div className="flex flex-wrap gap-2">
          {(review||retry||verify)&&<button type="button" disabled={!canSend} onClick={()=>act('publish')} className="rounded-xl bg-teal-800 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-40">
            {busy?'Saving…':verify?'Check Instagram publication':retry?`Retry approved post to ${handle || 'Instagram'}`:`Approve and publish to ${handle || 'Instagram'}`}
          </button>}
          {review&&<button type="button" disabled={!canAct} onClick={()=>act('reject')} className="rounded-xl border border-rose-200 px-4 py-2.5 text-sm font-semibold text-rose-800 disabled:opacity-40">Reject draft</button>}
        </div>
      </div>
    </div>
  </dialog>
}
