"use client"
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Film,
  Image as ImageIcon,
  Layers,
  Loader2,
  Maximize2,
  Play,
  RefreshCw,
  X,
} from 'lucide-react'
import {
  fetchAdMediaPlayback,
  type MetaAdCarouselItem,
  type MetaAdMediaItem,
  type MetaAdPlaybackInfo,
} from '@/lib/api'

function formatDuration(seconds?: number | null): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return ''
  const total = Math.round(seconds)
  const mins = Math.floor(total / 60)
  const secs = total % 60
  return `${mins}:${String(secs).padStart(2, '0')}`
}

function formatStatusBadge(status?: string | null): { label: string; className: string; dotClass: string } {
  const s = String(status || '').toUpperCase()
  if (s === 'ACTIVE') {
    return {
      label: 'Active',
      className: 'bg-emerald-500/90 text-white',
      dotClass: 'bg-emerald-500',
    }
  }
  if (s === 'PAUSED' || s === 'ADSET_PAUSED' || s === 'CAMPAIGN_PAUSED') {
    return {
      label: 'Paused',
      className: 'bg-slate-700/85 text-white',
      dotClass: 'bg-slate-400',
    }
  }
  if (s === 'PENDING_REVIEW' || s === 'IN_PROCESS' || s === 'PREAPPROVED') {
    return {
      label: 'In review',
      className: 'bg-amber-500/90 text-white',
      dotClass: 'bg-amber-500',
    }
  }
  if (s === 'DISAPPROVED' || s === 'WITH_ISSUES') {
    return {
      label: s === 'DISAPPROVED' ? 'Rejected' : 'Issues',
      className: 'bg-rose-600/90 text-white',
      dotClass: 'bg-rose-500',
    }
  }
  if (s === 'ARCHIVED') {
    return {
      label: 'Archived',
      className: 'bg-zinc-600/85 text-white',
      dotClass: 'bg-zinc-400',
    }
  }
  return {
    label: s ? s.replace(/_/g, ' ').toLowerCase() : 'Unknown',
    className: 'bg-slate-600/80 text-white',
    dotClass: 'bg-slate-400',
  }
}

function summarizeMediaCounts(ads: MetaAdMediaItem[]): string {
  let videos = 0
  let images = 0
  let carousels = 0
  for (const ad of ads) {
    if (ad.media_type === 'video') videos += 1
    else if (ad.media_type === 'carousel') carousels += 1
    else images += 1
  }
  const parts: string[] = []
  if (videos > 0) parts.push(`${videos} ${videos === 1 ? 'video' : 'videos'}`)
  if (images > 0) parts.push(`${images} ${images === 1 ? 'image' : 'images'}`)
  if (carousels > 0) parts.push(`${carousels} ${carousels === 1 ? 'carousel' : 'carousels'}`)
  return parts.join(' · ')
}

function AdThumbnailImage({
  src,
  fallbackSrc,
  alt,
  mediaType,
  className,
}: {
  src?: string | null
  fallbackSrc?: string | null
  alt: string
  mediaType: string
  className?: string
}) {
  const [currentSrc, setCurrentSrc] = useState<string | null>(src || fallbackSrc || null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    setCurrentSrc(src || fallbackSrc || null)
    setFailed(false)
  }, [src, fallbackSrc])

  if (!currentSrc || failed) {
    return (
      <div className="w-full h-full flex flex-col items-center justify-center gap-1 bg-slate-800 text-slate-300">
        {mediaType === 'video' ? (
          <Film className="w-7 h-7 opacity-80" />
        ) : mediaType === 'carousel' ? (
          <Layers className="w-7 h-7 opacity-80" />
        ) : (
          <ImageIcon className="w-7 h-7 opacity-80" />
        )}
        <span className="text-[10px] uppercase tracking-wide opacity-75">
          {mediaType === 'video' ? 'Video' : mediaType === 'carousel' ? 'Carousel' : 'Ad Media'}
        </span>
      </div>
    )
  }

  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={currentSrc}
      alt={alt}
      referrerPolicy="no-referrer"
      loading="lazy"
      onError={() => {
        if (fallbackSrc && currentSrc !== fallbackSrc) {
          setCurrentSrc(fallbackSrc)
        } else {
          setFailed(true)
        }
      }}
      className={className}
    />
  )
}

type PlaybackCacheEntry = {
  loading?: boolean
  error?: string
  data?: MetaAdPlaybackInfo | null
}

/**
 * Popup modal opened from the "Show ads" button on an ad set row.
 * Opens on a clean grid of all ads (images, carousels, and videos) in the ad set,
 * and transitions in-place to the full in-app video player / image viewer when any ad is clicked.
 */
export function AdsetAdsModal({
  open,
  ads,
  loading,
  error,
  adsetName,
  campaignName,
  store,
  adAccount,
  onRetry,
  onClose,
}: {
  open: boolean
  ads: MetaAdMediaItem[]
  loading: boolean
  error?: string
  adsetName?: string
  campaignName?: string
  store?: string
  adAccount?: string
  onRetry?: () => void
  onClose: () => void
}) {
  // null = gallery grid of all ads in the ad set; number = active ad index in player/viewer
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null)
  const [slideIndex, setSlideIndex] = useState(0)
  const [viewMode, setViewMode] = useState<'media' | 'preview'>('media')
  const [previewFormat, setPreviewFormat] = useState<'MOBILE_FEED_STANDARD' | 'DESKTOP_FEED_STANDARD'>('MOBILE_FEED_STANDARD')
  const [playbackCache, setPlaybackCache] = useState<Record<string, PlaybackCacheEntry>>({})
  const [videoLoadFailed, setVideoLoadFailed] = useState<Record<string, boolean>>({})
  const retriedVideoKeysRef = useRef<Set<string>>(new Set())

  const summary = useMemo(() => summarizeMediaCounts(ads), [ads])

  // Reset to gallery grid whenever opening for a new ad set
  useEffect(() => {
    if (open) {
      setSelectedIndex(null)
      setSlideIndex(0)
      setViewMode('media')
    }
  }, [open, adsetName])

  const safeIndex =
    selectedIndex !== null && ads.length > 0
      ? Math.max(0, Math.min(selectedIndex, ads.length - 1))
      : null
  const ad = safeIndex !== null ? ads[safeIndex] || null : null

  const slides: MetaAdCarouselItem[] = useMemo(() => {
    if (!ad) return []
    if (ad.carousel_items && ad.carousel_items.length > 0) return ad.carousel_items
    return []
  }, [ad])

  const activeSlide = slides.length > 0 ? slides[Math.max(0, Math.min(slideIndex, slides.length - 1))] : null
  const activeMediaType = activeSlide ? activeSlide.media_type : ad?.media_type || 'unknown'
  const activeVideoId = activeSlide ? activeSlide.video_id : ad?.video_id
  const activeInitialVideoUrl = activeSlide ? activeSlide.video_url : ad?.video_url
  const activeInitialEmbedUrl = activeSlide ? activeSlide.embed_url : ad?.embed_url
  const activeInitialPermalink = activeSlide ? activeSlide.permalink_url : ad?.permalink_url
  const activePosterUrl = activeSlide
    ? activeSlide.thumbnail_url || activeSlide.image_url || ad?.thumbnail_url
    : ad?.thumbnail_url || ad?.image_url
  const activeImageUrl = activeSlide
    ? activeSlide.image_url || activeSlide.thumbnail_url || ad?.image_url || ad?.thumbnail_url
    : ad?.image_url || ad?.thumbnail_url
  const activeDuration = activeSlide ? activeSlide.video_duration : ad?.video_duration

  const playbackKey = ad ? `${ad.ad_id}:${activeVideoId || 'primary'}:${previewFormat}` : ''
  const playbackState = playbackKey ? playbackCache[playbackKey] : undefined

  // Reset slide & view mode when switching between ads in player view
  useEffect(() => {
    setSlideIndex(0)
    setViewMode('media')
  }, [ad?.ad_id])

  const requestPlayback = useCallback(
    async (opts?: { refresh?: boolean; format?: 'MOBILE_FEED_STANDARD' | 'DESKTOP_FEED_STANDARD' }) => {
      if (!ad) return
      const fmt = opts?.format || previewFormat
      const key = `${ad.ad_id}:${activeVideoId || 'primary'}:${fmt}`
      setPlaybackCache((prev) => ({
        ...prev,
        [key]: { ...(prev[key] || {}), loading: true, error: undefined },
      }))
      try {
        const res = await fetchAdMediaPlayback(ad.ad_id, {
          videoId: activeVideoId || undefined,
          pageId: ad.page_id || undefined,
          adFormat: fmt,
          store,
          adAccount: adAccount || ad.account_id || undefined,
          refresh: opts?.refresh,
        })
        if (res?.error) {
          setPlaybackCache((prev) => ({
            ...prev,
            [key]: { loading: false, error: res.error, data: res.data || null },
          }))
        } else {
          setPlaybackCache((prev) => ({
            ...prev,
            [key]: { loading: false, data: res?.data || null },
          }))
        }
      } catch (err: any) {
        setPlaybackCache((prev) => ({
          ...prev,
          [key]: { loading: false, error: err?.message || 'Could not load video playback', data: null },
        }))
      }
    },
    [ad, activeVideoId, previewFormat, store, adAccount],
  )

  // Automatically resolve playback when opening a video that lacks a direct video_url,
  // or when switching to the Meta Ad Preview tab.
  useEffect(() => {
    if (!open || !ad || !playbackKey) return
    const existing = playbackCache[playbackKey]
    if (existing?.loading || existing?.data || existing?.error) return
    if (viewMode === 'preview') {
      void requestPlayback()
      return
    }
    if (activeMediaType === 'video' && !activeInitialVideoUrl) {
      void requestPlayback()
    }
  }, [open, ad, playbackKey, playbackCache, viewMode, activeMediaType, activeInitialVideoUrl, requestPlayback])

  // Keyboard navigation
  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose()
        return
      }
      if (safeIndex === null) return
      if (e.key === 'ArrowLeft') {
        if (slides.length > 1 && slideIndex > 0) {
          setSlideIndex((idx) => Math.max(0, idx - 1))
        } else if (ads.length > 1 && safeIndex > 0) {
          setSelectedIndex(safeIndex - 1)
        }
      } else if (e.key === 'ArrowRight') {
        if (slides.length > 1 && slideIndex < slides.length - 1) {
          setSlideIndex((idx) => Math.min(slides.length - 1, idx + 1))
        } else if (ads.length > 1 && safeIndex < ads.length - 1) {
          setSelectedIndex(safeIndex + 1)
        }
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, onClose, safeIndex, slides.length, slideIndex, ads.length])

  if (!open) return null

  // ---------------- VIEW 1: GALLERY POPUP OF ALL ADS IN THE AD SET ----------------
  if (!ad || safeIndex === null) {
    return (
      <div
        className="fixed inset-0 z-[100] bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-3 sm:p-6"
        onClick={(e) => {
          if (e.target === e.currentTarget) onClose()
        }}
        role="dialog"
        aria-modal="true"
        aria-label={`Ads for ${adsetName || 'ad set'}`}
      >
        <div className="w-full max-w-5xl max-h-[90vh] bg-white rounded-2xl shadow-2xl border border-slate-200 overflow-hidden flex flex-col">
          {/* Header */}
          <div className="px-5 py-3.5 border-b bg-slate-50 flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h2 className="text-sm font-semibold text-slate-900 truncate" dir="auto">
                  {adsetName || 'Ad set ads'}
                </h2>
                {!loading && (
                  <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 border border-blue-200 text-[11px] font-semibold">
                    {ads.length} {ads.length === 1 ? 'ad' : 'ads'}
                  </span>
                )}
                {summary && <span className="text-xs text-slate-500">{summary}</span>}
              </div>
              {campaignName && (
                <div className="text-[11px] text-slate-500 truncate mt-0.5">{campaignName}</div>
              )}
            </div>

            <div className="flex items-center gap-2">
              {onRetry && (
                <button
                  type="button"
                  onClick={onRetry}
                  disabled={loading}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-100 text-xs font-medium text-slate-700 disabled:opacity-50"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
                  Refresh
                </button>
              )}
              <button
                type="button"
                onClick={onClose}
                className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 hover:bg-slate-200/70 transition-colors"
                aria-label="Close ads popup"
              >
                <X className="w-5 h-5" />
              </button>
            </div>
          </div>

          {/* Body */}
          <div className="flex-1 min-h-0 overflow-y-auto bg-slate-50/80 p-4 sm:p-5">
            {loading && ads.length === 0 ? (
              <div>
                <div className="flex items-center gap-2 text-xs text-slate-500 mb-3">
                  <Loader2 className="w-4 h-4 animate-spin text-blue-500" />
                  <span>Loading ad images &amp; videos…</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                  {[0, 1, 2].map((idx) => (
                    <div
                      key={idx}
                      className="rounded-xl border border-slate-200 bg-white overflow-hidden animate-pulse"
                    >
                      <div className="aspect-[4/3] bg-slate-200" />
                      <div className="p-3 space-y-2">
                        <div className="h-3 bg-slate-200 rounded w-3/4" />
                        <div className="h-2.5 bg-slate-100 rounded w-1/2" />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : error && ads.length === 0 ? (
              <div className="rounded-xl border border-amber-200 bg-amber-50 p-5 text-center space-y-3">
                <p className="text-xs text-amber-900">Could not load ad creatives: {error}</p>
                {onRetry && (
                  <button
                    type="button"
                    onClick={onRetry}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white border border-amber-300 text-amber-800 hover:bg-amber-100 text-xs font-medium"
                  >
                    <RefreshCw className="w-3.5 h-3.5" />
                    Retry
                  </button>
                )}
              </div>
            ) : ads.length === 0 ? (
              <div className="py-16 text-center text-slate-500 space-y-2">
                <ImageIcon className="w-8 h-8 mx-auto opacity-40" />
                <div className="text-sm font-medium text-slate-700">No ads found in this ad set</div>
                <p className="text-xs text-slate-500">
                  Active and paused ads in this ad set will appear here with their images and videos.
                </p>
              </div>
            ) : (
              <>
                {error && (
                  <div className="mb-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 flex items-center justify-between gap-2">
                    <span>Showing cached creatives. Refresh failed: {error}</span>
                    {onRetry && (
                      <button
                        type="button"
                        onClick={onRetry}
                        className="underline font-medium"
                      >
                        Retry
                      </button>
                    )}
                  </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                  {ads.map((item, idx) => {
                    const badge = formatStatusBadge(item.status)
                    const carouselCount = item.carousel_items?.length || 0
                    const hasVideoInCarousel = !!item.carousel_items?.some((c) => c.media_type === 'video')
                    const isVideo = item.media_type === 'video'
                    const isCarousel = item.media_type === 'carousel' && carouselCount > 0
                    const duration = formatDuration(item.video_duration)
                    const previewThumb =
                      item.thumbnail_url || item.image_url || item.carousel_items?.[0]?.thumbnail_url || null
                    const fallbackThumb = item.image_url || item.thumbnail_url || null

                    return (
                      <button
                        key={item.ad_id}
                        type="button"
                        onClick={() => setSelectedIndex(idx)}
                        className="group rounded-xl border border-slate-200 bg-white overflow-hidden text-left shadow-sm hover:shadow-lg hover:border-blue-400 transition-all flex flex-col focus:outline-none focus:ring-2 focus:ring-blue-500/40"
                      >
                        <div className="relative aspect-[4/3] w-full bg-slate-900 overflow-hidden">
                          <AdThumbnailImage
                            src={previewThumb}
                            fallbackSrc={fallbackThumb}
                            alt={item.name}
                            mediaType={item.media_type}
                            className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.03]"
                          />
                          <span className="absolute top-2 left-2 inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-black/70 text-white text-[10px] font-medium backdrop-blur-[1px]">
                            {isVideo ? (
                              <>
                                <Film className="w-3 h-3" />
                                Video
                              </>
                            ) : isCarousel ? (
                              <>
                                <Layers className="w-3 h-3" />
                                Carousel · {carouselCount}
                              </>
                            ) : (
                              <>
                                <ImageIcon className="w-3 h-3" />
                                Image
                              </>
                            )}
                          </span>
                          <span
                            className={`absolute top-2 right-2 px-2 py-0.5 rounded-md text-[10px] font-semibold uppercase tracking-wide ${badge.className}`}
                          >
                            {badge.label}
                          </span>
                          {isVideo || hasVideoInCarousel ? (
                            <span className="absolute inset-0 flex items-center justify-center bg-black/15 group-hover:bg-black/35 transition-colors">
                              <span className="w-12 h-12 rounded-full bg-black/70 text-white ring-2 ring-white/90 shadow-lg flex items-center justify-center group-hover:bg-blue-600 group-hover:scale-110 transition-all">
                                <Play className="w-5 h-5 fill-current ml-0.5" />
                              </span>
                            </span>
                          ) : (
                            <span className="absolute inset-0 flex items-center justify-center bg-black/0 group-hover:bg-black/25 transition-colors">
                              <span className="opacity-0 group-hover:opacity-100 w-10 h-10 rounded-full bg-black/70 text-white ring-1 ring-white/85 flex items-center justify-center transition-opacity">
                                <Maximize2 className="w-4 h-4" />
                              </span>
                            </span>
                          )}
                          {duration && (
                            <span className="absolute bottom-2 right-2 px-1.5 py-0.5 rounded bg-black/80 text-white text-[10px] font-mono">
                              {duration}
                            </span>
                          )}
                        </div>

                        <div className="p-3 flex-1 flex flex-col justify-between gap-2">
                          <div className="space-y-1">
                            <div className="flex items-center gap-1.5 min-w-0">
                              <span className={`w-2 h-2 rounded-full flex-shrink-0 ${badge.dotClass}`} />
                              <span className="text-xs font-semibold text-slate-900 truncate" dir="auto" title={item.name}>
                                {item.name}
                              </span>
                            </div>
                            {(item.headline || item.primary_text) && (
                              <p className="text-[11px] text-slate-600 line-clamp-2 leading-snug" dir="auto">
                                {item.headline || item.primary_text}
                              </p>
                            )}
                          </div>

                          <div className="pt-1.5 border-t border-slate-100 flex items-center justify-between gap-2 text-[11px]">
                            <span className="inline-flex items-center gap-1 font-medium text-blue-600 group-hover:text-blue-700">
                              {isVideo ? (
                                <>
                                  <Play className="w-3 h-3 fill-current" />
                                  Play video
                                </>
                              ) : isCarousel ? (
                                <>View {carouselCount} slides</>
                              ) : (
                                <>View full image</>
                              )}
                            </span>
                            {item.cta_type && (
                              <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[10px] font-medium">
                                {item.cta_type.replace(/_/g, ' ')}
                              </span>
                            )}
                          </div>
                        </div>
                      </button>
                    )
                  })}
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    )
  }

  // ---------------- VIEW 2: IN-APP VIDEO PLAYER / IMAGE & CAROUSEL VIEWER ----------------
  const resolvedVideoUrl = playbackState?.data?.video_url || activeInitialVideoUrl || null
  const resolvedPosterUrl = playbackState?.data?.poster_url || activePosterUrl || null
  const resolvedDuration = playbackState?.data?.duration ?? activeDuration
  const resolvedPreviewIframe = playbackState?.data?.preview_iframe_url || null
  const resolvedEmbedUrl = playbackState?.data?.embed_url || activeInitialEmbedUrl || null
  const resolvedPermalink =
    playbackState?.data?.permalink_url ||
    activeInitialPermalink ||
    playbackState?.data?.preview_shareable_link ||
    ad.preview_shareable_link ||
    null

  const videoKey = `${ad.ad_id}:${activeVideoId || 'primary'}:${resolvedVideoUrl || ''}`
  const isCurrentVideoBroken = !!videoLoadFailed[videoKey]
  const canPlayNativeVideo = activeMediaType === 'video' && !!resolvedVideoUrl && !isCurrentVideoBroken
  const fallbackIframeUrl = resolvedPreviewIframe || resolvedEmbedUrl

  const statusBadge = formatStatusBadge(ad.status)
  const slideHeadline = activeSlide?.headline || ad.headline
  const slideDescription = activeSlide?.description || ad.description
  const slideLink = activeSlide?.link || ad.landing_url

  const handleVideoError = () => {
    setVideoLoadFailed((prev) => ({ ...prev, [videoKey]: true }))
    const retryScope = `${ad.ad_id}:${activeVideoId || 'primary'}`
    if (!retriedVideoKeysRef.current.has(retryScope)) {
      retriedVideoKeysRef.current.add(retryScope)
      void requestPlayback({ refresh: true })
    }
  }

  return (
    <div
      className="fixed inset-0 z-[100] bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-3 sm:p-6"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
      role="dialog"
      aria-modal="true"
      aria-label={ad.name}
    >
      <div className="w-full max-w-5xl max-h-[92vh] bg-white rounded-2xl shadow-2xl border border-slate-200 overflow-hidden flex flex-col">
        {/* Top bar */}
        <div className="px-4 py-3 border-b bg-slate-50 flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => setSelectedIndex(null)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 bg-white hover:bg-slate-100 text-xs font-medium text-slate-700 flex-shrink-0"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              All ads ({ads.length})
            </button>
            <span className={`px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide flex-shrink-0 ${statusBadge.className}`}>
              {statusBadge.label}
            </span>
            <div className="min-w-0">
              <div className="text-sm font-semibold text-slate-900 truncate" dir="auto">
                {ad.name}
              </div>
              {(adsetName || campaignName) && (
                <div className="text-[11px] text-slate-500 truncate">
                  {[campaignName, adsetName].filter(Boolean).join(' · ')}
                </div>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2">
            {/* Mode switcher */}
            <div className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setViewMode('media')}
                className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
                  viewMode === 'media' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {activeMediaType === 'video' ? 'Video Player' : slides.length > 0 ? 'Gallery' : 'Image'}
              </button>
              <button
                type="button"
                onClick={() => setViewMode('preview')}
                className={`px-2.5 py-1 rounded-md font-medium transition-colors ${
                  viewMode === 'preview' ? 'bg-slate-900 text-white' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Meta Preview
              </button>
            </div>

            {/* Ad pagination inside ad set */}
            {ads.length > 1 && (
              <div className="inline-flex items-center gap-1 text-xs text-slate-600">
                <button
                  type="button"
                  disabled={safeIndex <= 0}
                  onClick={() => setSelectedIndex(safeIndex - 1)}
                  className="p-1 rounded-lg border bg-white hover:bg-slate-100 disabled:opacity-35"
                  aria-label="Previous ad"
                >
                  <ChevronLeft className="w-4 h-4" />
                </button>
                <span className="px-1 font-mono text-[11px]">
                  {safeIndex + 1}/{ads.length}
                </span>
                <button
                  type="button"
                  disabled={safeIndex >= ads.length - 1}
                  onClick={() => setSelectedIndex(safeIndex + 1)}
                  className="p-1 rounded-lg border bg-white hover:bg-slate-100 disabled:opacity-35"
                  aria-label="Next ad"
                >
                  <ChevronRight className="w-4 h-4" />
                </button>
              </div>
            )}

            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 hover:bg-slate-200/70 transition-colors"
              aria-label="Close media viewer"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-y-auto lg:overflow-hidden">
          {/* Media Stage */}
          <div className="flex-1 min-h-[320px] bg-slate-950 flex flex-col items-center justify-center relative p-3 sm:p-5 overflow-hidden">
            {viewMode === 'preview' ? (
              <div className="w-full h-full flex flex-col items-center justify-center gap-3">
                <div className="flex items-center gap-2 text-xs">
                  <button
                    type="button"
                    onClick={() => setPreviewFormat('MOBILE_FEED_STANDARD')}
                    className={`px-2.5 py-1 rounded-md border transition-colors ${
                      previewFormat === 'MOBILE_FEED_STANDARD'
                        ? 'bg-white text-slate-900 border-white font-medium'
                        : 'bg-slate-900 text-slate-300 border-slate-700 hover:border-slate-500'
                    }`}
                  >
                    Mobile Feed
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewFormat('DESKTOP_FEED_STANDARD')}
                    className={`px-2.5 py-1 rounded-md border transition-colors ${
                      previewFormat === 'DESKTOP_FEED_STANDARD'
                        ? 'bg-white text-slate-900 border-white font-medium'
                        : 'bg-slate-900 text-slate-300 border-slate-700 hover:border-slate-500'
                    }`}
                  >
                    Desktop Feed
                  </button>
                  <button
                    type="button"
                    onClick={() => void requestPlayback({ refresh: true })}
                    disabled={playbackState?.loading}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-slate-800 text-slate-200 hover:bg-slate-700 border border-slate-700 disabled:opacity-50"
                  >
                    <RefreshCw className={`w-3 h-3 ${playbackState?.loading ? 'animate-spin' : ''}`} />
                    Reload
                  </button>
                </div>

                {playbackState?.loading ? (
                  <div className="flex flex-col items-center gap-2 text-slate-300 py-16">
                    <Loader2 className="w-7 h-7 animate-spin text-blue-400" />
                    <span className="text-xs">Loading Meta ad preview…</span>
                  </div>
                ) : fallbackIframeUrl ? (
                  <div className="w-full flex-1 min-h-[460px] max-w-[540px] bg-white rounded-xl overflow-hidden shadow-xl">
                    <iframe
                      key={fallbackIframeUrl}
                      src={fallbackIframeUrl}
                      title={`Meta preview for ${ad.name}`}
                      className="w-full h-full min-h-[460px] border-0"
                      allow="autoplay; clipboard-write; encrypted-media; picture-in-picture; web-share"
                      allowFullScreen
                    />
                  </div>
                ) : (
                  <div className="text-center text-slate-300 max-w-sm space-y-2 py-12">
                    <p className="text-xs">
                      {playbackState?.error || 'Meta did not return an embeddable preview for this ad.'}
                    </p>
                    {resolvedPermalink && (
                      <a
                        href={resolvedPermalink}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium"
                      >
                        Open on Facebook
                        <ExternalLink className="w-3.5 h-3.5" />
                      </a>
                    )}
                  </div>
                )}
              </div>
            ) : activeMediaType === 'video' ? (
              <div className="w-full h-full flex flex-col items-center justify-center gap-3">
                {canPlayNativeVideo ? (
                  <video
                    key={videoKey}
                    src={resolvedVideoUrl || undefined}
                    poster={resolvedPosterUrl || undefined}
                    controls
                    autoPlay
                    playsInline
                    onError={handleVideoError}
                    className="max-h-[64vh] max-w-full rounded-xl bg-black shadow-2xl"
                  />
                ) : playbackState?.loading ? (
                  <div className="relative flex items-center justify-center max-h-[62vh] w-full">
                    {resolvedPosterUrl && (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={resolvedPosterUrl}
                        alt={ad.name}
                        referrerPolicy="no-referrer"
                        className="max-h-[62vh] max-w-full rounded-xl object-contain opacity-45"
                      />
                    )}
                    <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-white">
                      <Loader2 className="w-8 h-8 animate-spin text-blue-400" />
                      <span className="text-xs font-medium bg-black/60 px-3 py-1 rounded-full">
                        Loading video player…
                      </span>
                    </div>
                  </div>
                ) : fallbackIframeUrl ? (
                  <div className="w-full max-w-[540px] flex-1 min-h-[440px] bg-white rounded-xl overflow-hidden shadow-2xl">
                    <iframe
                      key={fallbackIframeUrl}
                      src={fallbackIframeUrl}
                      title={`Video player for ${ad.name}`}
                      className="w-full h-full min-h-[440px] border-0"
                      allow="autoplay; clipboard-write; encrypted-media; picture-in-picture; web-share"
                      allowFullScreen
                    />
                  </div>
                ) : (
                  <div className="flex flex-col items-center gap-3 text-center max-w-md">
                    {resolvedPosterUrl ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={resolvedPosterUrl}
                        alt={ad.name}
                        referrerPolicy="no-referrer"
                        className="max-h-[50vh] max-w-full rounded-xl object-contain border border-slate-700"
                      />
                    ) : (
                      <div className="w-48 h-48 rounded-xl bg-slate-800 flex items-center justify-center text-slate-400">
                        <Film className="w-10 h-10" />
                      </div>
                    )}
                    <div className="text-xs text-slate-300">
                      {playbackState?.error
                        ? `Video stream unavailable: ${playbackState.error}`
                        : 'Meta restricted direct video playback for this creative with the current token.'}
                    </div>
                    <div className="flex flex-wrap items-center justify-center gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          setVideoLoadFailed({})
                          void requestPlayback({ refresh: true })
                        }}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-white text-xs border border-slate-700"
                      >
                        <RefreshCw className="w-3.5 h-3.5" />
                        Retry playback
                      </button>
                      {resolvedPermalink && (
                        <a
                          href={resolvedPermalink}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-medium"
                        >
                          Watch on Facebook
                          <ExternalLink className="w-3.5 h-3.5" />
                        </a>
                      )}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="w-full h-full flex items-center justify-center">
                {activeImageUrl ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    key={activeImageUrl}
                    src={activeImageUrl}
                    alt={ad.name}
                    referrerPolicy="no-referrer"
                    className="max-h-[66vh] max-w-full rounded-xl object-contain shadow-2xl"
                  />
                ) : (
                  <div className="flex flex-col items-center gap-2 text-slate-400">
                    <ImageIcon className="w-10 h-10" />
                    <span className="text-xs">No image available for this ad.</span>
                    <button
                      type="button"
                      onClick={() => setViewMode('preview')}
                      className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-white text-xs"
                    >
                      Try Meta Preview
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Carousel / Multi-asset controls */}
            {viewMode === 'media' && slides.length > 1 && (
              <>
                <button
                  type="button"
                  disabled={slideIndex <= 0}
                  onClick={() => setSlideIndex((i) => Math.max(0, i - 1))}
                  className="absolute left-3 top-1/2 -translate-y-1/2 w-9 h-9 rounded-full bg-black/65 hover:bg-black/85 text-white flex items-center justify-center disabled:opacity-25 transition"
                  aria-label="Previous slide"
                >
                  <ChevronLeft className="w-5 h-5" />
                </button>
                <button
                  type="button"
                  disabled={slideIndex >= slides.length - 1}
                  onClick={() => setSlideIndex((i) => Math.min(slides.length - 1, i + 1))}
                  className="absolute right-3 top-1/2 -translate-y-1/2 w-9 h-9 rounded-full bg-black/65 hover:bg-black/85 text-white flex items-center justify-center disabled:opacity-25 transition"
                  aria-label="Next slide"
                >
                  <ChevronRight className="w-5 h-5" />
                </button>

                <div className="mt-3 flex items-center gap-1.5 overflow-x-auto max-w-full pb-1">
                  {slides.map((slide, idx) => (
                    <button
                      key={`${slide.index}-${idx}`}
                      type="button"
                      onClick={() => setSlideIndex(idx)}
                      className={`relative w-12 h-12 rounded-md overflow-hidden border-2 flex-shrink-0 transition ${
                        idx === slideIndex
                          ? 'border-blue-400 ring-2 ring-blue-400/40'
                          : 'border-slate-700 opacity-70 hover:opacity-100'
                      }`}
                      aria-label={`Slide ${idx + 1}`}
                    >
                      <AdThumbnailImage
                        src={slide.thumbnail_url || slide.image_url}
                        fallbackSrc={slide.image_url || slide.thumbnail_url}
                        alt={slide.headline || `Slide ${idx + 1}`}
                        mediaType={slide.media_type}
                        className="w-full h-full object-cover"
                      />
                      {slide.media_type === 'video' && (
                        <span className="absolute inset-0 flex items-center justify-center bg-black/35">
                          <Play className="w-3.5 h-3.5 text-white fill-current" />
                        </span>
                      )}
                    </button>
                  ))}
                </div>
              </>
            )}
          </div>

          {/* Right sidebar: Ad details & copy */}
          <div className="w-full lg:w-[320px] border-t lg:border-t-0 lg:border-l border-slate-200 bg-white p-4 overflow-y-auto space-y-3 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium capitalize">
                {activeMediaType === 'video' ? (
                  <Film className="w-3 h-3" />
                ) : slides.length > 1 ? (
                  <Layers className="w-3 h-3" />
                ) : (
                  <ImageIcon className="w-3 h-3" />
                )}
                {slides.length > 1
                  ? `Slide ${slideIndex + 1}/${slides.length} · ${activeMediaType}`
                  : activeMediaType}
              </span>
              {formatDuration(resolvedDuration) && (
                <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 font-mono">
                  {formatDuration(resolvedDuration)}
                </span>
              )}
              {ad.cta_type && (
                <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-medium">
                  {ad.cta_type.replace(/_/g, ' ')}
                </span>
              )}
            </div>

            {slideHeadline && (
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">
                  Headline
                </div>
                <div className="text-sm font-semibold text-slate-900 leading-snug" dir="auto">
                  {slideHeadline}
                </div>
              </div>
            )}

            {ad.primary_text && (
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">
                  Primary Text
                </div>
                <div
                  className="text-slate-700 whitespace-pre-wrap leading-relaxed max-h-48 overflow-y-auto rounded-lg bg-slate-50 border border-slate-100 p-2.5"
                  dir="auto"
                >
                  {ad.primary_text}
                </div>
              </div>
            )}

            {slideDescription && (
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">
                  Description
                </div>
                <div className="text-slate-600 leading-relaxed" dir="auto">
                  {slideDescription}
                </div>
              </div>
            )}

            {slideLink && (
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold mb-0.5">
                  Destination URL
                </div>
                <a
                  href={slideLink}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-blue-600 hover:underline break-all"
                >
                  <span>{slideLink}</span>
                  <ExternalLink className="w-3 h-3 flex-shrink-0" />
                </a>
              </div>
            )}

            <div className="pt-2 border-t border-slate-100 space-y-1 text-[11px] text-slate-500">
              <div>
                Ad ID: <span className="font-mono text-slate-700">{ad.ad_id}</span>
              </div>
              {ad.creative_id && (
                <div>
                  Creative ID: <span className="font-mono text-slate-700">{ad.creative_id}</span>
                </div>
              )}
              {activeVideoId && (
                <div>
                  Video ID: <span className="font-mono text-slate-700">{activeVideoId}</span>
                </div>
              )}
            </div>

            <div className="pt-2 flex flex-wrap gap-2">
              {activeMediaType === 'video' && (
                <button
                  type="button"
                  onClick={() => {
                    setVideoLoadFailed({})
                    void requestPlayback({ refresh: true })
                  }}
                  disabled={playbackState?.loading}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 bg-slate-50 hover:bg-slate-100 text-slate-700 font-medium disabled:opacity-50"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${playbackState?.loading ? 'animate-spin' : ''}`} />
                  Refresh video
                </button>
              )}
              {resolvedPermalink && (
                <a
                  href={resolvedPermalink}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-blue-200 bg-blue-50 hover:bg-blue-100 text-blue-700 font-medium"
                >
                  Open on Meta
                  <ExternalLink className="w-3.5 h-3.5" />
                </a>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
