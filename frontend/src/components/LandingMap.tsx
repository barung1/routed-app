import React, { useEffect, useMemo, useRef, useState } from 'react'
import MapGL, { Layer, Marker, Source } from 'react-map-gl'
import 'mapbox-gl/dist/mapbox-gl.css'
import api from '../api/client'

import mapIconUrl from '../assets/map.png'

const MAPBOX_TOKEN = (import.meta.env.VITE_MAPBOX_ACCESS_TOKEN as string | undefined)?.trim()

interface TripMarker {
  id: string
  lat: number
  lng: number
  fromLat: number | null
  fromLng: number | null
  toLat: number | null
  toLng: number | null
  label: string
  toPlace: string | null
  fromPlace: string | null
}

type MapboxGeocodeResponse = {
  features?: Array<{
    center?: [number, number] // [lng, lat]
  }>
}

const defaultViewState = {
  longitude: 0,
  latitude: 20,
  zoom: 2,
}

/** Slightly offset markers that share the same position so each pin is visible. */
function offsetOverlappingMarkers<T extends { lat: number; lng: number }>(
  markers: T[],
  thresholdDegrees = 0.0001,
  offsetDegrees = 0.002,
): Array<T & { lat: number; lng: number }> {
  const result: Array<T & { lat: number; lng: number }> = []
  const groups: T[][] = []

  for (const m of markers) {
    let placed = false
    for (const group of groups) {
      const first = group[0]
      if (
        Math.abs(m.lat - first.lat) < thresholdDegrees &&
        Math.abs(m.lng - first.lng) < thresholdDegrees
      ) {
        group.push(m)
        placed = true
        break
      }
    }
    if (!placed) groups.push([m])
  }

  for (const group of groups) {
    const n = group.length
    const base = group[0]
    if (n === 1) {
      result.push({ ...base, lat: base.lat, lng: base.lng })
      continue
    }
    group.forEach((m, i) => {
      const angle = (2 * Math.PI * i) / n
      const lat = base.lat + offsetDegrees * Math.cos(angle)
      const lng = base.lng + offsetDegrees * Math.sin(angle)
      result.push({ ...m, lat, lng })
    })
  }
  return result
}

export const LandingMap: React.FC<{ className?: string; height?: string }> = ({
  className = '',
  height = '400px',
}) => {
  const [trips, setTrips] = useState<TripMarker[]>([])
  const [viewState, setViewState] = useState(defaultViewState)
  const [popupTrip, setPopupTrip] = useState<TripMarker | null>(null)
  const [routeDotT, setRouteDotT] = useState(0)
  const fromGeocodeCacheRef = useRef<Map<string, { lat: number; lng: number }>>(new globalThis.Map())
  const inflightFromGeocodeRef = useRef<Set<string>>(new Set())

  useEffect(() => {
    api
      .get<Array<{
        id: string
        toLat: number | null
        toLng: number | null
        fromLat: number | null
        fromLng: number | null
        toPlace: string | null
        fromPlace: string | null
      }>>('/trips/map')
      .then((res) => {
        const markers: TripMarker[] = []
        for (const t of res.data || []) {
          // Pin destination when available; fallback to origin.
          const lat = t.toLat ?? t.fromLat
          const lng = t.toLng ?? t.fromLng
          if (lat != null && lng != null && !Number.isNaN(lat) && !Number.isNaN(lng)) {
            markers.push({
              id: t.id,
              lat,
              lng,
              fromLat: t.fromLat ?? null,
              fromLng: t.fromLng ?? null,
              toLat: t.toLat ?? null,
              toLng: t.toLng ?? null,
              label: (t.toPlace || t.fromPlace) ?? 'Trip',
              toPlace: t.toPlace,
              fromPlace: t.fromPlace,
            })
          }
        }
        setTrips(offsetOverlappingMarkers(markers))
        if (markers.length > 0) {
          const avgLat = markers.reduce((s, m) => s + m.lat, 0) / markers.length
          const avgLng = markers.reduce((s, m) => s + m.lng, 0) / markers.length
          setViewState((prev) => ({
            ...prev,
            longitude: avgLng,
            latitude: avgLat,
            zoom: 3,
          }))
        }
      })
      .catch(() => setTrips([]))
  }, [])

  // Lazy-fill missing origin coordinates from fromPlace using Mapbox geocoding (covers existing + future trips)
  useEffect(() => {
    if (!popupTrip) return
    if (popupTrip.fromLat != null && popupTrip.fromLng != null) return
    if (!popupTrip.fromPlace) return
    if (!MAPBOX_TOKEN) return

    const key = `${popupTrip.id}::${popupTrip.fromPlace}`
    const cached = fromGeocodeCacheRef.current.get(key)
    if (cached) {
      setPopupTrip((prev) => (prev && prev.id === popupTrip.id ? { ...prev, fromLat: cached.lat, fromLng: cached.lng } : prev))
      setTrips((prev) =>
        prev.map((t) => (t.id === popupTrip.id ? { ...t, fromLat: cached.lat, fromLng: cached.lng } : t)),
      )
      return
    }
    if (inflightFromGeocodeRef.current.has(key)) return
    inflightFromGeocodeRef.current.add(key)

    const controller = new AbortController()
    const run = async () => {
      try {
        const url = `https://api.mapbox.com/geocoding/v5/mapbox.places/${encodeURIComponent(
          popupTrip.fromPlace as string,
        )}.json?access_token=${encodeURIComponent(MAPBOX_TOKEN)}&limit=1`
        const res = await fetch(url, { signal: controller.signal })
        const data = (await res.json()) as MapboxGeocodeResponse
        const center = data.features?.[0]?.center
        if (!center || center.length !== 2) return
        const [lng, lat] = center
        if (Number.isNaN(lat) || Number.isNaN(lng)) return
        fromGeocodeCacheRef.current.set(key, { lat, lng })
        setPopupTrip((prev) => (prev && prev.id === popupTrip.id ? { ...prev, fromLat: lat, fromLng: lng } : prev))
        setTrips((prev) => prev.map((t) => (t.id === popupTrip.id ? { ...t, fromLat: lat, fromLng: lng } : t)))
      } catch {
        // ignore
      } finally {
        inflightFromGeocodeRef.current.delete(key)
      }
    }
    run()

    return () => {
      controller.abort()
      inflightFromGeocodeRef.current.delete(key)
    }
  }, [popupTrip])

  // Animate a moving dot along the route (only while a popup trip with both coords is selected)
  useEffect(() => {
    if (!popupTrip) return
    const hasFrom = popupTrip.fromLat != null && popupTrip.fromLng != null
    const hasTo = popupTrip.toLat != null && popupTrip.toLng != null
    if (!hasFrom || !hasTo) return

    let raf = 0
    let last = performance.now()
    const tick = (now: number) => {
      const dt = now - last
      last = now
      // ~2.2s loop
      setRouteDotT((t) => {
        const next = t + dt / 2200
        return next >= 1 ? next - 1 : next
      })
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [popupTrip])

  const routeGeoJson = useMemo(() => {
    if (!popupTrip) return null
    const hasFrom = popupTrip.fromLat != null && popupTrip.fromLng != null
    const hasTo = popupTrip.toLat != null && popupTrip.toLng != null
    if (!hasFrom || !hasTo) return null
    return {
      type: 'FeatureCollection' as const,
      features: [
        {
          type: 'Feature' as const,
          properties: {},
          geometry: {
            type: 'LineString' as const,
            coordinates: [
              [popupTrip.fromLng as number, popupTrip.fromLat as number],
              [popupTrip.toLng as number, popupTrip.toLat as number],
            ],
          },
        },
      ],
    }
  }, [popupTrip])

  const routeDot = useMemo(() => {
    if (!popupTrip) return null
    const hasFrom = popupTrip.fromLat != null && popupTrip.fromLng != null
    const hasTo = popupTrip.toLat != null && popupTrip.toLng != null
    if (!hasFrom || !hasTo) return null
    const fromLng = popupTrip.fromLng as number
    const fromLat = popupTrip.fromLat as number
    const toLng = popupTrip.toLng as number
    const toLat = popupTrip.toLat as number
    const lng = fromLng + (toLng - fromLng) * routeDotT
    const lat = fromLat + (toLat - fromLat) * routeDotT
    return { lng, lat }
  }, [popupTrip, routeDotT])

  if (!MAPBOX_TOKEN) {
    return (
      <div
        className={`rounded-2xl overflow-hidden border border-slate-200/80 shadow-lg flex items-center justify-center bg-slate-100 text-slate-600 ${className}`}
        style={{ height }}
      >
        <p className="text-sm">Add VITE_MAPBOX_ACCESS_TOKEN to show the map.</p>
      </div>
    )
  }

  return (
    <div
      className={`relative rounded-2xl overflow-hidden border border-slate-200/80 shadow-lg ${className}`}
      style={{ height }}
    >
      <MapGL
        mapboxAccessToken={MAPBOX_TOKEN}
        mapStyle="mapbox://styles/mapbox/streets-v12"
        {...viewState}
        onMove={(ev) => setViewState(ev.viewState)}
        style={{ width: '100%', height: '100%', minHeight: height }}
        attributionControl={true}
      >
        {/* Dotted route line for selected trip (when from+to coords are available) */}
        {routeGeoJson && (
          <Source id="landing-route" type="geojson" data={routeGeoJson as any}>
            <Layer
              id="landing-route-dots"
              type="line"
              paint={{
                'line-color': '#2563EB',
                'line-width': 3,
                'line-opacity': 0.85,
                'line-dasharray': [0.6, 1.2],
              }}
            />
          </Source>
        )}
        {routeDot && (
          <Marker longitude={routeDot.lng} latitude={routeDot.lat} anchor="center">
            <div
              style={{
                width: 10,
                height: 10,
                borderRadius: 999,
                background: '#2563EB',
                boxShadow: '0 0 0 6px rgba(37,99,235,0.18)',
              }}
            />
          </Marker>
        )}

        {/* Show an origin pin during route animation */}
        {popupTrip &&
          popupTrip.fromLat != null &&
          popupTrip.fromLng != null &&
          popupTrip.toLat != null &&
          popupTrip.toLng != null && (
            <Marker longitude={popupTrip.fromLng} latitude={popupTrip.fromLat} anchor="bottom">
              <div className="relative">
                <img
                  src={mapIconUrl}
                  alt=""
                  className="w-7 h-7 object-contain drop-shadow-md"
                  style={{ filter: 'hue-rotate(190deg) saturate(1.15)' }}
                  draggable={false}
                />
                <div
                  className="absolute left-1/2 -bottom-1 w-2.5 h-2.5 rounded-full -translate-x-1/2"
                  style={{ background: '#2563EB', boxShadow: '0 0 0 6px rgba(37,99,235,0.16)' }}
                />
              </div>
            </Marker>
          )}

        {trips.map((t) => (
          <Marker
            key={t.id}
            longitude={t.lng}
            latitude={t.lat}
            anchor="bottom"
            onClick={() => setPopupTrip(t)}
          >
            <img
              src={mapIconUrl}
              alt=""
              className="w-8 h-8 object-contain drop-shadow-md cursor-pointer hover:scale-110 transition-transform"
              draggable={false}
            />
          </Marker>
        ))}
      </MapGL>

      {/* Trip info panel (outside map canvas so it never blocks the route line) */}
      {popupTrip && (
        <div className="absolute top-3 right-3 z-10 pointer-events-auto">
          <div className="rounded-2xl border border-slate-200/80 bg-white/70 backdrop-blur-md shadow-lg px-4 py-3 max-w-[320px]">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="font-semibold text-slate-900 truncate">{popupTrip.label}</div>
                {popupTrip.fromPlace && (
                  <div className="text-sm text-slate-700 mt-1">
                    <span className="font-medium">From:</span> {popupTrip.fromPlace}
                  </div>
                )}
                {popupTrip.toPlace && (
                  <div className="text-sm text-slate-700">
                    <span className="font-medium">To:</span> {popupTrip.toPlace}
                  </div>
                )}
                {popupTrip.fromPlace && !(popupTrip.fromLat != null && popupTrip.fromLng != null) && (
                  <div className="text-xs text-slate-600 mt-1">Finding origin coordinates…</div>
                )}
              </div>
              <button
                onClick={() => setPopupTrip(null)}
                className="shrink-0 rounded-xl px-2 py-1 text-sm text-slate-700 hover:bg-slate-900/5 transition"
                aria-label="Close trip details"
              >
                ✕
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
