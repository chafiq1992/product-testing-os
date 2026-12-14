"use client"

import {useEffect,useRef,useState} from 'react'
import {Image as ImageIcon} from 'lucide-react'
import {getSendoDraftImage,type SendoDraft} from '@/lib/api'

export default function DraftImage({draft,expanded=false,onReady}:{
  draft:SendoDraft, expanded?:boolean, onReady?:(ready:boolean)=>void,
}){
  const frame=useRef<HTMLDivElement>(null)
  const [visible,setVisible]=useState(expanded)
  const [source,setSource]=useState('')
  const [failed,setFailed]=useState(false)
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    const node=frame.current
    if(!node || visible) return
    if(!('IntersectionObserver' in window)){setVisible(true);return}
    const observer=new IntersectionObserver(entries=>{
      if(entries.some(entry=>entry.isIntersecting)){setVisible(true);observer.disconnect()}
    },{rootMargin:'150px'})
    observer.observe(node)
    return ()=>observer.disconnect()
  },[visible])
  useEffect(()=>{
    if(!draft.has_image || !visible) return
    const controller=new AbortController()
    let url=''
    setSource('');setFailed(false);onReady?.(false)
    getSendoDraftImage(draft.id,controller.signal).then(blob=>{
      if(controller.signal.aborted)return
      url=URL.createObjectURL(blob);setSource(url)
    }).catch(()=>{if(!controller.signal.aborted)setFailed(true)})
    return ()=>{controller.abort();if(url)URL.revokeObjectURL(url)}
  },[draft.id,draft.has_image,draft.updated_at,visible,retry,onReady])
  return <div ref={frame} className={`flex items-center justify-center overflow-hidden bg-slate-100 ${expanded?'min-h-52 rounded-xl':'aspect-[4/3] rounded-t-2xl'}`}>
    {source&&!failed ? <img src={source} alt={draft.alt_text || draft.topic_title} onLoad={()=>onReady?.(true)}
      onError={()=>{onReady?.(false);setFailed(true)}} className={expanded?'max-h-[64vh] w-full object-contain':'h-full w-full object-contain'}/>
      : <div className="p-4 text-center text-sm text-slate-500"><ImageIcon className="mx-auto mb-2" size={23}/>
        {failed ? <>Image unavailable. <button type="button" onClick={()=>setRetry(value=>value+1)} className="underline">Reload image</button></>
          : draft.has_image ? 'Loading image…' : draft.status==='generating'?'Generating image…':'No image saved'}
      </div>}
  </div>
}
