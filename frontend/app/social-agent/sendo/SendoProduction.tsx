import {useState} from 'react'
import {CalendarClock,Layers} from 'lucide-react'
import {type SendoDashboard,type SendoDraft,type SendoRun} from '@/lib/api'
import {Card,ProductionActions} from '../ControlRoom'
import {statusLabels} from './DraftReview'

export function localTime(value:string,timezone:string,day=false){
  const parsed=new Date(value)
  if(!Number.isFinite(parsed.getTime()))return '—'
  return new Intl.DateTimeFormat(undefined,{timeZone:timezone,hour:'2-digit',minute:'2-digit',...(day?{day:'numeric',month:'short'}:{})}).format(parsed)
}
function slots(run:SendoRun){
  return run.slots || []
}
export default function SendoProduction({data,busy,dirty,onAction,review}:{
  data:SendoDashboard,busy:string,dirty:boolean,onAction:(action:'start-now'|'batches'|'prepare-next')=>void,review:(draft:SendoDraft)=>void,
}){
  const [chosen,setChosen]=useState('')
  const runs=data.runs || []
  const now=Date.now()
  const openRun=runs.find(run=>{
    if(!['running','queued','preparing'].includes(run.status) || !run.slots.length)return false
    const first=Date.parse(run.slots[0].scheduled_for)-data.config.prepare_minutes_before*60000
    const end=Date.parse(run.slots[run.slots.length-1].scheduled_for)+data.config.post_interval_minutes*60000
    return first<=now && now<end
  })
  const run=runs.find(row=>row.id===chosen) || openRun || runs[0]
  const timezone=data.config.timezone
  const dayFormat=new Intl.DateTimeFormat('en-CA',{timeZone:timezone,year:'numeric',month:'2-digit',day:'2-digit'})
  const today=dayFormat.format(new Date())
  const todaySlots=runs.flatMap(batch=>slots(batch)).filter(slot=>dayFormat.format(new Date(slot.scheduled_for))===today)
    .sort((left,right)=>Date.parse(left.scheduled_for)-Date.parse(right.scheduled_for))
  function row(slot:SendoRun['slots'][number]){
    const draft=slot.draft_id?data.drafts.find(post=>post.id===slot.draft_id):null
    const label=slot.topic_title || draft?.topic_title || `Post ${slot.position+1}`
    return <li key={`${slot.scheduled_for}-${slot.position}`} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border p-3">
      <div><div className="text-sm font-semibold">{label}</div><div className="text-xs text-slate-500">{localTime(slot.scheduled_for,timezone,true)} · Slot {slot.position+1}</div></div>
      <div className="flex items-center gap-2"><span className="rounded-full border bg-slate-50 px-2 py-1 text-[11px] font-semibold text-slate-700">{statusLabels[slot.status] || slot.status.replaceAll('_',' ')}</span>
        {draft&&<button type="button" onClick={()=>review(draft)} className="text-xs font-semibold text-fuchsia-700 underline">View post</button>}</div>
    </li>
  }
  return <div className="grid gap-6 xl:grid-cols-[1.1fr_.9fr]">
    <Card className="p-5"><div className="flex flex-wrap items-start justify-between gap-3">
      <div><h2 className="flex items-center gap-2 font-bold"><CalendarClock size={19} className="text-fuchsia-600"/>Today’s production</h2>
        <p className="mt-1 text-xs text-slate-500">{timezone} · {data.config.enabled?'Rolling batches prepare drafts for human review.':'Agency is off. Scheduled generation is paused.'}</p></div>
      <ProductionActions busy={busy} disabled={!!busy||!data.config.enabled||dirty} startDisabled={dirty}
        onStart={()=>onAction('start-now')} onQueue={()=>onAction('batches')} onNext={()=>onAction('prepare-next')}/>
    </div>
    {todaySlots.length?<ul className="mt-5 max-h-[400px] space-y-2 overflow-y-auto">{todaySlots.map(row)}</ul>
      :<p className="mt-5 rounded-xl border border-dashed p-6 text-center text-sm text-slate-500">No posts queued for today.</p>}
    </Card>
    <Card className="p-5"><div className="flex flex-wrap items-start justify-between gap-3">
      <h2 className="flex items-center gap-2 font-bold"><Layers size={19} className="text-fuchsia-600"/>Active batch</h2>
      {runs.length>1&&<select aria-label="Inspect batch" value={run?.id} onChange={event=>setChosen(event.target.value)} className="max-w-full rounded-lg border bg-white px-2 py-1 text-sm">
        {runs.map(batch=><option key={batch.id} value={batch.id}>{batch.context.local_date} · Batch {Number(batch.context.batch_index)+1}</option>)}</select>}
    </div>
    {run?<><p className="mt-3 text-sm text-slate-700">{!openRun?'No active batch. ':''}{run.context.local_date} · Batch {Number(run.context.batch_index)+1} · {run.status.replaceAll('_',' ')}</p>
      <p className="mt-1 text-xs text-slate-500">{run.completed_count} of {run.target_count} slots processed</p>
      <ul className="mt-3 max-h-[320px] space-y-2 overflow-y-auto">{slots(run).map(row)}</ul></>
      :<p className="mt-5 rounded-xl border border-dashed p-6 text-center text-sm text-slate-500">No batch queued.</p>}
    </Card>
  </div>
}
