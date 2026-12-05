import { haversineMeters } from './geo';

export const BENGALURU_DEST_PRESETS = [
  { label: 'RR Nagar Arch (Mysore Rd)', lat: 12.9279, lng: 77.5204 },
  { label: 'Global Village Tech Park', lat: 12.9189, lng: 77.5034 },
  { label: 'BEML Layout 3rd Stage', lat: 12.9228, lng: 77.5214 },
  { label: 'Kengeri Metro Station', lat: 12.9078, lng: 77.4826 },
  { label: 'Banashankari 3rd Stage', lat: 12.9259, lng: 77.5468 },
];

/**
 * Shortest distance in meters from point P to segment AB using local equirectangular projection.
 */
export function pointToSegmentDistanceMeters(pLat, pLng, aLat, aLng, bLat, bLng) {
  const cosLat = Math.cos((pLat * Math.PI) / 180);
  const mPerDegLat = 111320.0;
  const mPerDegLng = 111320.0 * Math.max(0.1, cosLat);

  const ax = (aLng - pLng) * mPerDegLng;
  const ay = (aLat - pLat) * mPerDegLat;
  const bx = (bLng - pLng) * mPerDegLng;
  const by = (bLat - pLat) * mPerDegLat;

  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  if (lenSq <= 1e-6) {
    return Math.hypot(ax, ay);
  }
  const t = Math.max(0, Math.min(1, -(ax * dx + ay * dy) / lenSq));
  const closestX = ax + t * dx;
  const closestY = ay + t * dy;
  return Math.hypot(closestX, closestY);
}

/**
 * Return hazards passing within bufferMeters (default 50m) of any segment in coordsLatLng.
 */
export function findHazardsOnRoute(coordsLatLng, hazards, bufferMeters = 50) {
  if (!Array.isArray(coordsLatLng) || coordsLatLng.length < 2 || !Array.isArray(hazards)) {
    return [];
  }
  const hits = [];
  for (const h of hazards) {
    const hLat = Number(h.lat ?? h.latitude);
    const hLng = Number(h.lng ?? h.longitude);
    if (Number.isNaN(hLat) || Number.isNaN(hLng)) continue;

    let minDist = Infinity;
    for (let i = 0; i < coordsLatLng.length - 1; i += 1) {
      const [aLat, aLng] = coordsLatLng[i];
      const [bLat, bLng] = coordsLatLng[i + 1];
      const d = pointToSegmentDistanceMeters(hLat, hLng, aLat, aLng, bLat, bLng);
      if (d < minDist) minDist = d;
    }
    if (minDist <= bufferMeters) {
      hits.push({
        hazard: h,
        distanceToRouteMeters: Math.round(minDist),
      });
    }
  }
  hits.sort((a, b) => a.distanceToRouteMeters - b.distanceToRouteMeters);
  return hits;
}

function estimatePolylineDistanceMeters(coordsLatLng) {
  let total = 0;
  for (let i = 0; i < coordsLatLng.length - 1; i += 1) {
    total += haversineMeters(
      coordsLatLng[i][0],
      coordsLatLng[i][1],
      coordsLatLng[i + 1][0],
      coordsLatLng[i + 1][1]
    );
  }
  return total;
}

/**
 * Query public OSRM driving router with GeoJSON geometry.
 */
export async function fetchOsrmDrivingRoutes(waypointsLatLng, { alternatives = true, timeoutMs = 5000 } = {}) {
  const coordStr = waypointsLatLng.map(([lat, lng]) => `${lng.toFixed(6)},${lat.toFixed(6)}`).join(';');
  const url = `https://router.project-osrm.org/route/v1/driving/${coordStr}?overview=full&geometries=geojson&alternatives=${
    alternatives ? 'true' : 'false'
  }`;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(url, { signal: controller.signal });
    if (!resp.ok) throw new Error(`OSRM status ${resp.status}`);
    const data = await resp.json();
    if (data.code !== 'Ok' || !Array.isArray(data.routes) || data.routes.length === 0) {
      throw new Error('OSRM returned no routes');
    }
    return data.routes.map((r) => ({
      coords: (r.geometry?.coordinates || []).map(([lng, lat]) => [lat, lng]),
      distanceMeters: Number(r.distance || 0),
      durationSeconds: Number(r.duration || 0),
      isFallback: false,
    }));
  } finally {
    clearTimeout(timer);
  }
}

function offsetWaypointPerpendicular(originLat, originLng, startLat, startLng, endLat, endLng, offsetMeters) {
  const cosLat = Math.cos((originLat * Math.PI) / 180);
  const mPerDegLat = 111320.0;
  const mPerDegLng = 111320.0 * Math.max(0.1, cosLat);

  const vx = (endLng - startLng) * mPerDegLng;
  const vy = (endLat - startLat) * mPerDegLat;
  const norm = Math.hypot(vx, vy) || 1;

  // Perpendicular unit vector (-vy, vx)
  const px = -vy / norm;
  const py = vx / norm;

  return [
    Number((originLat + (py * offsetMeters) / mPerDegLat).toFixed(6)),
    Number((originLng + (px * offsetMeters) / mPerDegLng).toFixed(6)),
  ];
}

/**
 * Compute primary route and, if blocked by any active hazard within 50m, automatically
 * compute a hazard-free bypass detour route via OSRM alternatives or perpendicular waypoints.
 */
export async function computeSafeRouteAndDetour(
  startLat,
  startLng,
  endLat,
  endLng,
  hazards,
  bufferMeters = 50
) {
  let baseRoutes = null;
  try {
    baseRoutes = await fetchOsrmDrivingRoutes(
      [
        [startLat, startLng],
        [endLat, endLng],
      ],
      { alternatives: true }
    );
  } catch {
    const fallbackCoords = [
      [startLat, startLng],
      [(startLat + endLat) / 2, (startLng + endLng) / 2],
      [endLat, endLng],
    ];
    const dist = estimatePolylineDistanceMeters(fallbackCoords);
    baseRoutes = [
      {
        coords: fallbackCoords,
        distanceMeters: dist,
        durationSeconds: Math.round(dist / 7.5),
        isFallback: true,
      },
    ];
  }

  const primary = baseRoutes[0];
  const primaryHits = findHazardsOnRoute(primary.coords, hazards, bufferMeters);

  if (primaryHits.length === 0) {
    return {
      primaryRoute: primary,
      primaryHits: [],
      safeDetourRoute: null,
      extraMeters: 0,
      extraMinutes: 0,
    };
  }

  // 1. Check built-in OSRM alternative routes first
  const safeAlternatives = [];
  for (let i = 1; i < baseRoutes.length; i += 1) {
    const alt = baseRoutes[i];
    const hits = findHazardsOnRoute(alt.coords, hazards, bufferMeters);
    if (hits.length === 0) safeAlternatives.push(alt);
  }

  // 2. If no built-in alternative is hazard-free, probe OSRM bypass waypoints around the blocking hazard
  if (safeAlternatives.length === 0 && !primary.isFallback) {
    const blocker = primaryHits[0].hazard;
    const bLat = Number(blocker.lat ?? blocker.latitude);
    const bLng = Number(blocker.lng ?? blocker.longitude);
    const candidateOffsets = [260, -260, 440, -440];

    const detourResults = await Promise.allSettled(
      candidateOffsets.map(async (off) => {
        const [viaLat, viaLng] = offsetWaypointPerpendicular(
          bLat,
          bLng,
          startLat,
          startLng,
          endLat,
          endLng,
          off
        );
        const routes = await fetchOsrmDrivingRoutes(
          [
            [startLat, startLng],
            [viaLat, viaLng],
            [endLat, endLng],
          ],
          { alternatives: false, timeoutMs: 4500 }
        );
        return routes[0];
      })
    );

    for (const res of detourResults) {
      if (res.status === 'fulfilled' && res.value) {
        const hits = findHazardsOnRoute(res.value.coords, hazards, bufferMeters);
        if (hits.length === 0) {
          safeAlternatives.push(res.value);
        }
      }
    }
  }

  // 3. Offline / dense-cluster fallback detour arc if OSRM was unreachable or blocked on all roads
  let chosenDetour = null;
  if (safeAlternatives.length > 0) {
    safeAlternatives.sort((a, b) => a.distanceMeters - b.distanceMeters);
    chosenDetour = safeAlternatives[0];
  } else {
    const blocker = primaryHits[0].hazard;
    const bLat = Number(blocker.lat ?? blocker.latitude);
    const bLng = Number(blocker.lng ?? blocker.longitude);
    const candidates = [280, -280, 450, -450].map((off) => {
      const [viaLat, viaLng] = offsetWaypointPerpendicular(
        bLat,
        bLng,
        startLat,
        startLng,
        endLat,
        endLng,
        off
      );
      const coords = [
        [startLat, startLng],
        [viaLat, viaLng],
        [endLat, endLng],
      ];
      const d = estimatePolylineDistanceMeters(coords);
      return {
        coords,
        distanceMeters: d,
        durationSeconds: Math.round(d / 7.2),
        isFallback: true,
        hits: findHazardsOnRoute(coords, hazards, bufferMeters),
      };
    });
    candidates.sort((a, b) => a.hits.length - b.hits.length || a.distanceMeters - b.distanceMeters);
    chosenDetour = candidates[0];
  }

  const extraMeters = Math.max(0, Math.round(chosenDetour.distanceMeters - primary.distanceMeters));
  const extraMinutes = Math.max(1, Math.round((chosenDetour.durationSeconds - primary.durationSeconds) / 60));

  return {
    primaryRoute: primary,
    primaryHits,
    safeDetourRoute: chosenDetour,
    extraMeters,
    extraMinutes,
  };
}

/**
 * Search Bengaluru places via free OpenStreetMap Nominatim API.
 */
export async function searchBengaluruDestinations(query) {
  const q = (query || '').trim();
  if (!q) return [];
  const url = `https://nominatim.openstreetmap.org/search?format=json&q=${encodeURIComponent(
    q
  )}&limit=5&viewbox=77.35,13.15,77.80,12.75&bounded=1`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    const resp = await fetch(url, { signal: controller.signal });
    if (!resp.ok) return [];
    const items = await resp.json();
    return (items || []).map((it) => ({
      label: it.display_name,
      lat: Number(it.lat),
      lng: Number(it.lon),
    }));
  } catch {
    return [];
  } finally {
    clearTimeout(timer);
  }
}
