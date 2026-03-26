import React, { useEffect, useMemo, useState } from 'react'
import MapGL, { Layer, Marker, Source } from 'react-map-gl'
import 'mapbox-gl/dist/mapbox-gl.css'
import mapIconUrl from '../assets/map.png'

const MAPBOX_TOKEN = (import.meta.env.VITE_MAPBOX_ACCESS_TOKEN as string | undefined)?.trim()

export type TripPoint = { lat: number | null; lng: number | null; name?: string }

export const TripRoutePreviewMap: React.FC<{
  height?: string
  className?: string
  from: TripPoint
  to: TripPoint
}> = ({ height = '360px', className = '', from, to }) => {
  const [t, setT] = useState(0)

  const hasFrom = from.lat != null && from.lng != null
  const hasTo = to.lat != null && to.lng != null

  useEffect(() => {
    if (!hasFrom || !hasTo) return
    let raf = 0
    let last = performance.now()
    const tick = (now: number) => {
      const dt = now - last
      last = now
      setT((p) => {
        const next = p + dt / 2200
        return next >= 1 ? next - 1 : next
      })
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [hasFrom, hasTo])

  const viewState = useMemo(() => {
    if (hasFrom && hasTo) {
      const midLng = ((from.lng as number) + (to.lng as number)) / 2
      const midLat = ((from.lat as number) + (to.lat as number)) / 2
      return { longitude: midLng, latitude: midLat, zoom: 3.1 }
    }
    const lng = hasTo ? (to.lng as number) : hasFrom ? (from.lng as number) : 0
    const lat = hasTo ? (to.lat as number) : hasFrom ? (from.lat as number) : 20
    return { longitude: lng, latitude: lat, zoom: hasFrom || hasTo ? 3.3 : 1.8 }
  }, [hasFrom, hasTo, from.lat, from.lng, to.lat, to.lng])

  // Keep the user's pan/zoom interactions; reset only when from/to changes.
  const [currentView, setCurrentView] = useState(viewState)
  useEffect(() => {
    setCurrentView(viewState)
  }, [viewState.longitude, viewState.latitude, viewState.zoom])

  const routeGeoJson = useMemo(() => {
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
              [from.lng as number, from.lat as number],
              [to.lng as number, to.lat as number],
            ],
          },
        },
      ],
    }
  }, [hasFrom, hasTo, from.lat, from.lng, to.lat, to.lng])

  const dot = useMemo(() => {
    if (!hasFrom || !hasTo) return null
    const lng = (from.lng as number) + ((to.lng as number) - (from.lng as number)) * t
    const lat = (from.lat as number) + ((to.lat as number) - (from.lat as number)) * t
    return { lng, lat }
  }, [hasFrom, hasTo, from.lat, from.lng, to.lat, to.lng, t])

  if (!MAPBOX_TOKEN) {
    return (
      <div
        className={`rounded-2xl overflow-hidden border border-slate-200/80 bg-slate-100 text-slate-600 flex items-center justify-center ${className}`}
        style={{ height }}
      >
        <p className="text-sm">Add VITE_MAPBOX_ACCESS_TOKEN to preview the route.</p>
      </div>
    )
  }

  return (
    <div
      className={`rounded-2xl overflow-hidden border border-slate-200/80 shadow-lg ${className}`}
      style={{ height }}
    >
      <MapGL
        mapboxAccessToken={MAPBOX_TOKEN}
        mapStyle="mapbox://styles/mapbox/streets-v12"
        {...currentView}
        onMove={(ev) => setCurrentView(ev.viewState)}
        style={{ width: '100%', height: '100%' }}
        dragPan={true}
        scrollZoom={true}
        doubleClickZoom={true}
        touchZoomRotate={true}
        attributionControl={true}
      >
        {routeGeoJson && (
          <Source id="trip-form-route" type="geojson" data={routeGeoJson as any}>
            <Layer
              id="trip-form-route-dots"
              type="line"
              paint={{
                'line-color': '#2563EB',
                'line-width': 3,
                'line-opacity': 0.9,
                'line-dasharray': [0.6, 1.2],
              }}
            />
          </Source>
        )}

        {dot && (
          <Marker longitude={dot.lng} latitude={dot.lat} anchor="center">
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

        {hasFrom && (
          <Marker longitude={from.lng as number} latitude={from.lat as number} anchor="bottom">
            <img src={mapIconUrl} alt="" className="w-7 h-7 object-contain drop-shadow-md" draggable={false} />
          </Marker>
        )}
        {hasTo && (
          <Marker longitude={to.lng as number} latitude={to.lat as number} anchor="bottom">
            <img src={mapIconUrl} alt="" className="w-7 h-7 object-contain drop-shadow-md" draggable={false} />
          </Marker>
        )}
      </MapGL>
    </div>
  )
}

