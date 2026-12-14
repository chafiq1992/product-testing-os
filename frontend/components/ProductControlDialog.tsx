"use client"

import { useEffect, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'

export default function ProductControlDialog({ title, children, busy, onClose }: {
  title: string, children: ReactNode, busy: boolean, onClose: () => void,
}) {
  const panel = useRef<HTMLDivElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const busyRef = useRef(busy)
  busyRef.current = busy
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    const initial = panel.current?.querySelector<HTMLElement>('[data-dialog-initial]') || panel.current?.querySelector<HTMLElement>('input, button')
    initial?.focus()
    const onKey = (event: KeyboardEvent) => {
      if(event.key === 'Escape') { event.preventDefault(); if(!busyRef.current) closeRef.current(); return }
      if(event.key !== 'Tab') return
      const elements = Array.from(panel.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), [tabindex="0"]') || [])
      const first = elements[0], last = elements[elements.length - 1]
      if(!first) { event.preventDefault(); return }
      if(event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
      else if(!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); if(previous?.isConnected) previous.focus() }
  }, [])
  return createPortal(<div className="fixed inset-0 z-[1200] flex items-center justify-center bg-slate-950/40 p-4" onMouseDown={event => { if(event.target === event.currentTarget && !busy) onClose() }}>
    <div ref={panel} role="dialog" aria-modal="true" aria-label={title} aria-busy={busy}
      className="flex max-h-[85vh] w-full max-w-lg flex-col overflow-y-auto rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-800 shadow-2xl">
      <div className="mb-4 flex items-start justify-between gap-3">
        <h2 className="text-base font-semibold">{title}</h2>
        <button type="button" onClick={onClose} disabled={busy} aria-label="Close dialog" className="rounded-md p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-40"><X className="h-4 w-4" /></button>
      </div>
      {children}
    </div>
  </div>, document.body)
}
