"use client"

import {useState} from 'react'
import {Loader2, LogIn, ShieldCheck} from 'lucide-react'
import {systemHealthLogin} from '@/lib/api'

export default function AdminLogin({ onReady, title="Social Agent Control Room" }:{ onReady:()=>void, title?:string }){
  const [email,setEmail]=useState('')
  const [password,setPassword]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  async function submit(e:React.FormEvent){
    e.preventDefault(); setBusy(true); setError('')
    try{
      const result=await systemHealthLogin({email,password,remember:true})
      if(result.error || !result.data?.token) throw new Error(result.error||'Login failed')
      localStorage.setItem('ptos_system_admin_token',result.data.token)
      onReady()
    }catch(err:any){ setError(String(err?.response?.data?.detail||err?.message||err)) }
    finally{ setBusy(false) }
  }
  return <div className="min-h-screen bg-slate-950 flex items-center justify-center p-6">
    <form onSubmit={submit} className="w-full max-w-md rounded-3xl border border-white/10 bg-white p-7 shadow-2xl">
      <div className="mb-6 flex h-12 w-12 items-center justify-center rounded-2xl bg-fuchsia-600 text-white"><ShieldCheck/></div>
      <h1 className="text-2xl font-bold text-slate-950">{title}</h1>
      <p className="mt-2 text-sm text-slate-500">Use the same administrator account as System Health.</p>
      <label className="mt-6 block text-xs font-semibold uppercase tracking-wide text-slate-500">Email</label>
      <input value={email} onChange={e=>setEmail(e.target.value)} type="email" required className="mt-2 w-full rounded-xl border px-3 py-2.5 outline-none focus:ring-2 focus:ring-fuchsia-500"/>
      <label className="mt-4 block text-xs font-semibold uppercase tracking-wide text-slate-500">Password</label>
      <input value={password} onChange={e=>setPassword(e.target.value)} type="password" required className="mt-2 w-full rounded-xl border px-3 py-2.5 outline-none focus:ring-2 focus:ring-fuchsia-500"/>
      {error && <div className="mt-4 rounded-xl bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
      <button disabled={busy} className="mt-6 flex w-full items-center justify-center gap-2 rounded-xl bg-slate-950 px-4 py-3 font-semibold text-white hover:bg-slate-800 disabled:opacity-50">
        {busy?<Loader2 className="h-4 w-4 animate-spin"/>:<LogIn className="h-4 w-4"/>} Sign in
      </button>
    </form>
  </div>
}
