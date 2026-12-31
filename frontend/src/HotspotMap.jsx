import { useEffect, useRef } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'

// Approximate centroid coordinates for all 16 Nanded district talukas in the dataset.
const TALUKA_COORDS = {
  nanded: [19.1383, 77.3210],
  ardhapur: [19.2421, 77.3811],
  bhokar: [19.2178, 77.6749],
  biloli: [18.7706, 77.7236],
  degloor: [18.5539, 77.5754],
  dharmabad: [18.8981, 77.8504],
  hadgaon: [19.4981, 77.6725],
  himayatnagar: [19.5125, 77.8569],
  kandhar: [18.8842, 77.1965],
  kinwat: [19.6227, 78.2022],
  loha: [18.9675, 77.1105],
  mahur: [19.8300, 77.9167],
  mudkhed: [19.1680, 77.5236],
  mukhed: [18.7031, 77.3672],
  naigaon: [18.8648, 77.5234],
  umri: [19.0468, 77.7011],
}

const DISTRICT_CENTER = [19.1383, 77.45]

function stableJitter(seedText) {
  let h = 0
  for (let i = 0; i < seedText.length; i += 1) {
    h = (h * 31 + seedText.charCodeAt(i)) % 997
  }
  const latOff = ((h % 31) - 15) * 0.0045
  const lonOff = (((Math.floor(h / 31)) % 31) - 15) * 0.0045
  return [latOff, lonOff]
}

function riskColor(risk) {
  const r = String(risk || '').toUpperCase()
  if (r === 'HIGH' || r === 'CRITICAL') return '#b42318'
  if (r === 'MEDIUM') return '#d97706'
  return '#553463'
}

export function HotspotMap({ hotspots = [], recurringAreas = [], selectedIndex = -1, onSelect }) {
  const containerRef = useRef(null)
  const mapRef = useRef(null)
  const layerRef = useRef(null)

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return
    const map = L.map(containerRef.current, {
      center: DISTRICT_CENTER,
      zoom: 9,
      scrollWheelZoom: false,
      attributionControl: true,
    })
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 17,
      attribution: '&copy; OpenStreetMap contributors',
    }).addTo(map)
    layerRef.current = L.layerGroup().addTo(map)
    mapRef.current = map
    setTimeout(() => map.invalidateSize(), 150)

    return () => {
      map.remove()
      mapRef.current = null
      layerRef.current = null
    }
  }, [])

  useEffect(() => {
    const map = mapRef.current
    const group = layerRef.current
    if (!map || !group) return
    group.clearLayers()

    const bounds = []
    const items = hotspots.length > 0
      ? hotspots
      : recurringAreas.map(a => {
        const parts = String(a.area || '').split(',')
        return {
          locality: (parts[0] || '').trim(),
          taluka: (parts[1] || parts[0] || '').trim(),
          category_id: 'ALL',
          total_cases: a.count || 0,
          open_cases: a.count || 0,
          overdue_cases: 0,
          hotspot_risk: (a.count || 0) >= 18 ? 'HIGH' : (a.count || 0) >= 10 ? 'MEDIUM' : 'LOW',
        }
      })

    items.forEach((h, i) => {
      const key = String(h.taluka || '').trim().toLowerCase()
      const base = TALUKA_COORDS[key]
      if (!base) return
      const [jLat, jLon] = stableJitter(`${h.locality}-${h.category_id}-${i}`)
      const lat = base[0] + jLat
      const lon = base[1] + jLon
      const count = Number(h.total_cases || 1)
      const color = riskColor(h.hotspot_risk)
      const isSelected = i === selectedIndex
      const radius = Math.min(26, Math.max(8, 6 + Math.sqrt(count) * 3.2))

      const marker = L.circleMarker([lat, lon], {
        radius,
        color: isSelected ? '#1f1026' : '#ffffff',
        weight: isSelected ? 3 : 2,
        fillColor: color,
        fillOpacity: isSelected ? 0.92 : 0.72,
      })

      const popup = document.createElement('div')
      popup.style.fontSize = '13px'
      popup.style.lineHeight = '1.4'
      const title = document.createElement('strong')
      title.textContent = `${h.locality || h.taluka}, ${h.taluka}`
      popup.appendChild(title)
      popup.appendChild(document.createElement('br'))
      const meta = document.createElement('span')
      meta.textContent = `Category: ${h.category_id || '—'} · Risk: ${h.hotspot_risk || 'LOW'}`
      popup.appendChild(meta)
      popup.appendChild(document.createElement('br'))
      const stats = document.createElement('span')
      stats.textContent = `Total: ${count} · Overdue: ${h.overdue_cases ?? 0}`
      popup.appendChild(stats)

      marker.bindPopup(popup)
      marker.on('click', () => {
        if (onSelect) onSelect(i)
      })
      marker.addTo(group)
      bounds.push([lat, lon])
    })

    if (bounds.length > 1) {
      map.fitBounds(bounds, { padding: [28, 28], maxZoom: 11 })
    } else if (bounds.length === 1) {
      map.setView(bounds[0], 11)
    }
  }, [hotspots, recurringAreas, selectedIndex, onSelect])

  return (
    <div className="stack-sm">
      <div
        ref={containerRef}
        style={{
          width: '100%',
          height: 320,
          borderRadius: 10,
          overflow: 'hidden',
          border: '1px solid #d9d0c6',
          background: '#f3f0e9',
          zIndex: 0,
        }}
        aria-label="Nanded district grievance hotspot map"
      />
      <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12, color: '#5b4b63' }}>
        <span><span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: '50%', background: '#b42318', marginRight: 5 }} />High Risk</span>
        <span><span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: '50%', background: '#d97706', marginRight: 5 }} />Medium Risk</span>
        <span><span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: '50%', background: '#553463', marginRight: 5 }} />Low Risk</span>
        <small style={{ marginLeft: 'auto' }}>Approximate Nanded taluka centroids</small>
      </div>
    </div>
  )
}
