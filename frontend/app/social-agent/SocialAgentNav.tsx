import {Package, Store, Truck} from 'lucide-react'

type Agent = 'irrakids' | 'sendo' | 'marketplace'
const agents = [
  {key:'irrakids', label:'Irrakids', href:'/social-agent/?store=irrakids', icon:Package},
  {key:'sendo', label:'Sendo Delivery', href:'/social-agent/sendo/', icon:Truck},
  {key:'marketplace', label:'Marketplace Agent', href:'/marketplace-agent/?store=irrakids', icon:Store},
] as const

export default function SocialAgentNav({current, disabled, allowNavigation}:{
  current?:Agent, disabled?:boolean, allowNavigation?:()=>boolean,
}){
  return <nav aria-label="Social agents" className="flex flex-wrap items-center gap-2">
    <span className="mr-1 text-sm font-semibold text-slate-600">Social agents</span>
    {agents.map(({key,label,href,icon:Icon})=><a key={key} href={href} aria-current={key===current?'page':undefined}
      aria-disabled={disabled || undefined} onClick={event=>{
        if(disabled || key===current || (allowNavigation && !allowNavigation())) event.preventDefault()
      }}
      className={`inline-flex items-center gap-2 rounded-xl border px-4 py-2 text-sm font-semibold ${key===current?'border-slate-950 bg-slate-950 text-white':'border-slate-300 bg-white text-slate-700 hover:bg-slate-100'}`}>
      <Icon size={16} aria-hidden/>{label}
    </a>)}
  </nav>
}
