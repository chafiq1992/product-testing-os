"use client"

import {Save,Settings2} from 'lucide-react'
import {type SendoConfig,type SendoStage} from '@/lib/api'
import {Card} from '../ControlRoom'

const input='mt-2 block w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm font-normal text-slate-900'
const label='text-sm font-medium text-slate-700'
const stages:{id:SendoStage,title:string,description:string}[]=[
  {id:'analyzer',title:'1. Feature analyzer',description:'Turn a verified service feature into a brief for a Moroccan merchant.'},
  {id:'copy',title:'2. Post text generation',description:'Write the Arabic headline and caption from the feature brief.'},
  {id:'image_prompt',title:'3. Image prompt specialist',description:'Plan the visual, composition and on-image copy for the selected feature.'},
]
const models=['gpt-6.2-sol','gpt-6.1-sol','gpt-6-astra','gpt-5.6-sol','gpt-5.6-terra','gpt-5.6-luna']

export default function SendoSettings({config,dirty,busy,change,discard,save}:{
  config:SendoConfig,dirty:boolean,busy:boolean,change:<K extends keyof SendoConfig>(key:K,value:SendoConfig[K])=>void,
  discard:()=>void,save:()=>void,
}){
  return <form onSubmit={event=>{event.preventDefault();if(dirty&&!busy)save()}} className="space-y-5">
    <div className="sticky top-[72px] z-30 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white/95 p-4 shadow-sm backdrop-blur">
      <div className="text-sm text-slate-600">Sendo Delivery · {dirty?'Unsaved changes':'Saved settings'}</div>
      <div className="flex gap-2"><button type="button" disabled={!dirty||busy} onClick={discard} className="rounded-xl border px-4 py-2 text-sm disabled:opacity-40">Discard changes</button>
        <button type="submit" disabled={!dirty||busy} className="inline-flex items-center gap-2 rounded-xl bg-fuchsia-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"><Save size={16}/>Save all settings</button></div>
    </div>
    <fieldset disabled={busy} className="space-y-5">
      <Card className="p-5"><h2 className="flex items-center gap-2 text-lg font-bold"><Settings2 size={19} className="text-fuchsia-600"/>Automation and review</h2>
        <label className="mt-4 flex items-start gap-3 text-sm">
          <input type="checkbox" className="mt-1" checked={config.auto_publish_after_24h}
            onChange={event=>change('auto_publish_after_24h',event.target.checked)}/>
          <span><strong>Auto-publish after 24 hours</strong>
            <span className="mt-1 block text-slate-600">Complete drafts still awaiting review 24 hours after creation go to @sendolivraison. Older drafts already in the queue are eligible when you turn this on.</span>
          </span>
        </label>
        <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <label className={label}>Posting window start<input required type="time" className={input} value={config.posting_window_start} onChange={e=>change('posting_window_start',e.target.value)}/></label>
          <label className={label}>Posting window end<input required type="time" className={input} value={config.posting_window_end} onChange={e=>change('posting_window_end',e.target.value)}/></label>
          <label className={label}>Timezone<input required className={input} value={config.timezone} onChange={e=>change('timezone',e.target.value)} placeholder="Africa/Casablanca"/></label>
          <label className={label}>Posts per rolling batch<input type="number" required min={1} max={5} className={input} value={config.batch_size} onChange={e=>change('batch_size',Number(e.target.value))}/></label>
          <label className={label}>Minutes between posts<input type="number" required min={2} max={60} className={input} value={config.post_interval_minutes} onChange={e=>change('post_interval_minutes',Number(e.target.value))}/></label>
          <label className={label}>Prepare ahead (minutes)<input type="number" required min={15} max={180} className={input} value={config.prepare_minutes_before} onChange={e=>change('prepare_minutes_before',Number(e.target.value))}/></label>
        </div>
      </Card>
      <div className="rounded-2xl border border-fuchsia-200 bg-fuchsia-50 p-5"><h2 className="text-xl font-bold">Creative team settings</h2>
        <p className="mt-2 text-sm text-slate-600">Each slot produces one complete poster and caption from a verified Sendo service feature. Changes apply to new generation attempts.</p></div>
      {stages.map(({id,title,description})=><Card key={id} className="p-5"><h3 className="text-lg font-bold">{title}</h3><p className="mt-1 text-sm text-slate-500">{description}</p>
        <div className="mt-5 grid gap-4 md:grid-cols-3">
          <label className={label}>Model<select className={input} value={config[`${id}_model`]} onChange={e=>change(`${id}_model`,e.target.value)}>{models.map(model=><option key={model}>{model}</option>)}</select></label>
          <label className={label}>Reasoning<select className={input} value={config[`${id}_reasoning`]} onChange={e=>change(`${id}_reasoning`,e.target.value as 'low'|'medium'|'high')}>{['low','medium','high'].map(v=><option key={v}>{v}</option>)}</select></label>
          <label className={label}>Output token limit<input type="number" required min={1500} max={12000} className={input} value={config[`${id}_max_output_tokens`]} onChange={e=>change(`${id}_max_output_tokens`,Number(e.target.value))}/></label>
        </div><label className={`${label} mt-5 block`}>Instructions<textarea required maxLength={8000} className={`${input} min-h-28`} value={config[`${id}_instructions`]} onChange={e=>change(`${id}_instructions`,e.target.value)}/></label>
      </Card>)}
      <Card className="p-5"><h3 className="text-lg font-bold">4. Image generation</h3>
        <p className="mt-1 text-sm text-slate-500">Sendo’s final Instagram poster is a 1024 × 1280 JPEG.</p>
        <div className="mt-5 grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <label className={label}>Provider<select className={input} value={config.image_provider} onChange={e=>change('image_provider',e.target.value as SendoConfig['image_provider'])}><option value="openai">OpenAI</option><option value="gemini">Gemini</option></select></label>
          {config.image_provider==='openai'?<>
            <label className={label}>Image model<select className={input} value={config.openai_image_model} onChange={e=>change('openai_image_model',e.target.value)}>{['gpt-image-2.5-flare','gpt-image-2.5-flare-2026-09-08','gpt-image-2'].map(v=><option key={v}>{v}</option>)}</select></label>
            <label className={label}>Generation quality<select className={input} value={config.image_quality} onChange={e=>change('image_quality',e.target.value as SendoConfig['image_quality'])}>{['low','medium','high'].map(v=><option key={v}>{v}</option>)}</select></label>
            <label className={label}>Source image size<select className={input} value={config.image_size} onChange={e=>change('image_size',e.target.value as SendoConfig['image_size'])}>{['1024x1024','1024x1280','1024x1536'].map(v=><option key={v}>{v}</option>)}</select></label>
          </>:<label className={label}>Gemini image model<select className={input} value={config.gemini_image_model} onChange={e=>change('gemini_image_model',e.target.value as SendoConfig['gemini_image_model'])}>{['gemini-3.1-flash-image','gemini-3.1-flash-lite-image','gemini-3-pro-image'].map(v=><option key={v}>{v}</option>)}</select></label>}
          <label className={label}>On-image text<select className={input} value={config.image_text_mode} onChange={e=>change('image_text_mode',e.target.value as SendoConfig['image_text_mode'])}><option value="headline">Headline</option><option value="headline_benefit">Headline and benefit</option><option value="none">No text</option></select></label>
          <label className={label}>Short Arabic CTA<input maxLength={24} dir="rtl" lang="ar" className={input} disabled={config.image_text_mode==='none'} value={config.image_cta_ar} onChange={e=>change('image_cta_ar',e.target.value)}/></label>
        </div><label className={`${label} mt-5 block`}>Image renderer instructions<textarea className={`${input} min-h-28`} required maxLength={8000} value={config.image_instructions} onChange={e=>change('image_instructions',e.target.value)}/></label>
      </Card>
      <Card className="p-5"><h3 className="text-lg font-bold">Inputs, outputs and cost controls</h3>
        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <label className={label}>Maximum caption characters<input required type="number" min={200} max={1800} className={input} value={config.caption_max_chars} onChange={e=>change('caption_max_chars',Number(e.target.value))}/></label>
          <label className={label}>Default hashtags<input dir="auto" className={input} value={config.hashtags.join(' ')} onChange={e=>change('hashtags',e.target.value.split(/\s+/))}/></label>
          <label className={label}>Brand notes<textarea maxLength={2000} className={input} value={config.brand_notes} onChange={e=>change('brand_notes',e.target.value)}/></label>
          <label className={label}>Shared cost and efficiency instructions<textarea className={input} required maxLength={8000} value={config.cost_instructions} onChange={e=>change('cost_instructions',e.target.value)}/></label>
        </div></Card>
    </fieldset>
  </form>
}
