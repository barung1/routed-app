import React, { useEffect, useRef, useState } from 'react'
import { PlaceAutocomplete } from './PlaceAutocomplete'

export interface GooglePlaceResult {
  display_name: string
  lat?: number
  lng?: number
  placeId?: string
}

interface GooglePlaceAutocompleteProps {
  value: string
  onChange: (place: GooglePlaceResult | null) => void
  onQueryChange?: (query: string) => void
  placeholder?: string
  label?: string
  className?: string
  inputClassName?: string
}

// Simple script loader to avoid duplicate tags
let googleMapsPromise: Promise<void> | null = null

function loadGoogleMaps(apiKey: string): Promise<void> {
  if (googleMapsPromise) return googleMapsPromise
  googleMapsPromise = new Promise((resolve, reject) => {
    if (typeof window === 'undefined') {
      resolve()
      return
    }
    // Already loaded
    if ((window as any).google?.maps?.places) {
      resolve()
      return
    }
    const script = document.createElement('script')
    script.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(apiKey)}&libraries=places`
    script.async = true
    script.defer = true
    script.onload = () => resolve()
    script.onerror = () => reject(new Error('Failed to load Google Maps script'))
    document.head.appendChild(script)
  })
  return googleMapsPromise
}

export const GooglePlaceAutocomplete: React.FC<GooglePlaceAutocompleteProps> = ({
  value,
  onChange,
  onQueryChange,
  placeholder = 'e.g. Toronto, Paris',
  label,
  className = '',
  inputClassName,
}) => {
  const apiKey = (import.meta.env.VITE_GOOGLE_MAPS_API_KEY as string | undefined)?.trim()
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [ready, setReady] = useState(false)

  // If no API key configured, fall back to existing Nominatim-based autocomplete
  if (!apiKey) {
    return (
      <PlaceAutocomplete
        value={value}
        onChange={(p) =>
          onChange(
            p
              ? {
                  display_name: p.display_name,
                  lat: p.lat,
                  lng: p.lon,
                }
              : null,
          )
        }
        onQueryChange={onQueryChange}
        placeholder={placeholder}
        className={className}
        inputClassName={inputClassName}
      />
    )
  }

  useEffect(() => {
    let cancelled = false
    loadGoogleMaps(apiKey)
      .then(() => {
        if (!cancelled) setReady(true)
      })
      .catch(() => {
        if (!cancelled) setReady(false)
      })
    return () => {
      cancelled = true
    }
  }, [apiKey])

  useEffect(() => {
    if (!ready || !inputRef.current) return
    const g = (window as any).google
    if (!g?.maps?.places) return

    const autocomplete = new g.maps.places.Autocomplete(inputRef.current, {
      fields: ['place_id', 'formatted_address', 'name', 'geometry'],
      types: ['geocode', 'establishment'],
    })

    const listener = autocomplete.addListener('place_changed', () => {
      const place = autocomplete.getPlace()
      if (!place) return
      const addr = place.formatted_address || place.name || ''
      const loc = place.geometry?.location
      const lat = loc ? loc.lat() : undefined
      const lng = loc ? loc.lng() : undefined
      const result: GooglePlaceResult = {
        display_name: addr,
        lat,
        lng,
        placeId: place.place_id,
      }
      onChange(result)
      onQueryChange?.(addr)
    })

    return () => {
      const gg = (window as any).google
      if (listener && gg?.maps?.event) {
        gg.maps.event.removeListener(listener)
      }
    }
  }, [ready, onChange, onQueryChange])

  const baseInputClass =
    'w-full px-3 py-2.5 border border-gray-200 rounded-xl text-sm bg-gray-50 focus:bg-white focus:outline-none focus:ring-2 focus:ring-brand-500/30 focus:border-brand-500 transition'
  const inputClass = inputClassName ? `${baseInputClass} ${inputClassName}` : baseInputClass

  // While loading Google, show a disabled input to keep layout stable
  if (!ready) {
    return (
      <div className={`relative ${className}`}>
        <input
          ref={inputRef}
          type="text"
          value={value}
          onChange={(e) => onQueryChange?.(e.target.value)}
          placeholder={placeholder}
          disabled
          className={`${inputClass} bg-gray-100 text-gray-500`}
        />
        <span className="absolute right-3 top-1/2 -translate-y-1/2 text-xs text-gray-400">Loading…</span>
      </div>
    )
  }

  return (
    <div className={`relative ${className}`}>
      {label && (
        <label className="block text-xs font-semibold text-gray-600 mb-1">{label}</label>
      )}
      <input
        ref={inputRef}
        type="text"
        value={value}
        onChange={(e) => onQueryChange?.(e.target.value)}
        placeholder={placeholder}
        autoComplete="off"
        className={inputClass}
      />
    </div>
  )
}

