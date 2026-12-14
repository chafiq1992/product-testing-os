import Link from 'next/link'
import {Loader2,Play,Power,RefreshCcw,Sparkles} from 'lucide-react'

export function Card({ children, className='' }:{ children: React.ReactNode, className?: string }){
  return <section className={`rounded-2xl border border-slate-200 bg-white shadow-sm ${className}`}>{children}</section>
}

export function Metric({ label, value, note }:{ label:string, value:string|number, note:string }){
  return <Card className="p-5">
    <div className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-400">{label}</div>
    <div className="mt-2 text-3xl font-bold tracking-tight text-slate-900">{value}</div>
    <div className="mt-1 text-xs text-slate-500">{note}</div>
  </Card>
}


export function ControlRoomHeader({subtitle,enabled,busy,onToggle,onRefresh,children}:{
  subtitle:string, enabled?:boolean, busy:boolean, onToggle:()=>void, onRefresh:()=>void, children?:React.ReactNode,
}){
  return (
    <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/90 backdrop-blur">
      <div className="mx-auto flex max-w-[1500px] flex-wrap items-center justify-between gap-3 px-4 py-3 md:px-7">
        <div className="flex items-center gap-3"><div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-fuchsia-600 text-white"><Sparkles className="h-5 w-5"/></div><div><h1 className="font-bold text-slate-950">Organic Social Agent</h1><p className="text-xs text-slate-500">{subtitle}</p></div></div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" role="switch" aria-checked={!!enabled} onClick={onToggle} disabled={enabled==null||busy} className={`inline-flex items-center gap-2 rounded-xl border px-3 py-2 text-sm font-semibold transition disabled:opacity-50 ${enabled?'border-emerald-300 bg-emerald-50 text-emerald-800':'border-slate-300 bg-slate-100 text-slate-600'}`}><Power className="h-4 w-4"/><span>Agency {enabled?'ON':'OFF'}</span><span className={`relative h-5 w-9 rounded-full transition ${enabled?'bg-emerald-500':'bg-slate-300'}`}><span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition ${enabled?'left-[18px]':'left-0.5'}`}/></span></button>
          {children}
          <button aria-label="Refresh dashboard" onClick={onRefresh} disabled={busy} className="rounded-xl border bg-white p-2.5 hover:bg-slate-50"><RefreshCcw className={`h-4 w-4 ${busy?'animate-spin':''}`}/></button>
          <Link href="/" className="rounded-xl bg-slate-950 px-4 py-2.5 text-sm font-semibold text-white">Home</Link>
        </div>
      </div>
    </header>
  )
}

export function ControlRoomTabs({tab,onChange}:{tab:'dashboard'|'settings',onChange:(tab:'dashboard'|'settings')=>void}){
  return <nav aria-label="Social agent views" className="flex gap-2 border-b border-slate-200 pb-3">
        {(['dashboard','settings'] as const).map(value=><button key={value} type="button" aria-current={tab===value?'page':undefined} onClick={()=>onChange(value)} className={`rounded-xl px-5 py-2.5 text-sm font-semibold ${tab===value?'bg-slate-950 text-white':'bg-white text-slate-600 hover:bg-slate-100'}`}>{value==='dashboard'?'Dashboard':'Settings'}</button>)}
      </nav>
}

export function ProductionActions({disabled,startDisabled,busy,onStart,onQueue,onNext}:{
  disabled:boolean, startDisabled:boolean, busy:string, onStart:()=>void, onQueue:()=>void, onNext:()=>void,
}){
  return <div className="flex flex-wrap gap-2">
    <button onClick={onStart} disabled={disabled||startDisabled}
      title={startDisabled?'Save your schedule changes first':'Start today’s batch now, keeping the recurring schedule'}
      className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-3 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50">
      {busy==='start-now'?<Loader2 className="h-3.5 w-3.5 animate-spin"/>:<Play className="h-3.5 w-3.5"/>} Start now
    </button>
    <button onClick={onQueue} disabled={disabled} className="rounded-xl border px-3 py-2 text-xs font-semibold hover:bg-slate-50 disabled:opacity-50">Queue current batch</button>
    <button onClick={onNext} disabled={disabled} className="inline-flex items-center gap-2 rounded-xl bg-fuchsia-600 px-3 py-2 text-xs font-semibold text-white hover:bg-fuchsia-700 disabled:opacity-50">
      {busy==='next'?<Loader2 className="h-3.5 w-3.5 animate-spin"/>:<Play className="h-3.5 w-3.5"/>} Create next
    </button>
  </div>
}
