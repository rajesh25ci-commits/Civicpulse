import React, { useCallback, useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import GeoCameraCapture from './GeoCameraCapture';
import { createRoadSignDivIcon, MapSignboardLegend } from './RoadSignIcon';
import {
  apiRequest,
  formatShortDate,
  formatSlaCountdown,
  haversineMeters,
  RR_NAGAR_LAT,
  RR_NAGAR_LNG,
} from '../utils/geo';
import {
  BENGALURU_DEST_PRESETS,
  computeSafeRouteAndDetour,
  searchBengaluruDestinations,
} from '../utils/safetyRouting';

const CATEGORY_OPTIONS = [
  { key: 'Roads', label: '🕳️ Pothole / Road Damage', dept: 'GBA Engineering (1533)' },
  {
    key: 'Garbage & Solid Waste',
    label: '🗑️ Garbage & Solid Waste',
    dept: 'GBA Solid Waste Management / BSWML — Helpline 1533',
  },
  { key: 'Sanitation', label: '🌊 Blocked Storm Drain / Manhole', dept: 'GBA SWM & SWD (1533)' },
  { key: 'Electrical', label: '⚡ Damaged Electric Pole / Wires', dept: 'BESCOM (1912)' },
  { key: 'Water Supply', label: '💧 Water Leak / Sewage', dept: 'BWSSB (1916)' },
  { key: 'Traffic', label: '🚦 Traffic Hazard', dept: 'Bengaluru Traffic Police (1095)' },
];

const COMMUTER_WAYPOINTS = [
  [12.9272, 77.5179],
  [12.9261, 77.5192],
  [12.9255, 77.5186],
  [12.9245, 77.5174],
  [12.9239, 77.5197],
];

export default function CitizenPortalView({ user, onSignOut, onToast, onOpenAuditDrawer, refreshTrigger = 0 }) {
  const [userPos, setUserPos] = useState({ lat: RR_NAGAR_LAT, lng: RR_NAGAR_LNG, label: 'RR Nagar Stage GPS' });
  const [tickets, setTickets] = useState([]);
  const [safetyHazards, setSafetyHazards] = useState([]);
  const [weather, setWeather] = useState(null);
  const [chainValid, setChainValid] = useState(true);

  const [category, setCategory] = useState('Roads');
  const [description, setDescription] = useState('');
  const [capture, setCapture] = useState(null);
  const [showCamera, setShowCamera] = useState(false);
  const [replaceTargetTicket, setReplaceTargetTicket] = useState(null);
  const [jurisdiction, setJurisdiction] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [mediaBusyId, setMediaBusyId] = useState(null);
  const [privacyReceipt, setPrivacyReceipt] = useState(null);
  const [listening, setListening] = useState(false);

  // Commuter 200m+ Safety Radar, Live GPS Watch & OSRM Safe Detour State
  const [liveWatchActive, setLiveWatchActive] = useState(false);
  const [nightRainSim, setNightRainSim] = useState(false);
  const [commuterSimActive, setCommuterSimActive] = useState(false);
  const [simPos, setSimPos] = useState(null);
  const [simWaypoints, setSimWaypoints] = useState(COMMUTER_WAYPOINTS);
  const [waypointIdx, setWaypointIdx] = useState(0);
  const [commuterAlert, setCommuterAlert] = useState(null);

  const [destQuery, setDestQuery] = useState('');
  const [destResults, setDestResults] = useState([]);
  const [destination, setDestination] = useState(null);
  const [routePlan, setRoutePlan] = useState(null);
  const [routeLoading, setRouteLoading] = useState(false);
  const [followingDetour, setFollowingDetour] = useState(false);

  const lastSpokenRef = useRef('');
  const alertCooldownRef = useRef({});
  const userPosRef = useRef(userPos);
  const [, setTick] = useState(0);

  const mapRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const wardsLayerRef = useRef(null);
  const shieldLayerRef = useRef(null);
  const markersLayerRef = useRef(null);
  const routeLayerRef = useRef(null);
  const commuterLayerRef = useRef(null);

  const activeAlertRadius = nightRainSim || weather?.is_raining ? 300 : 200;

  useEffect(() => {
    userPosRef.current = userPos;
  }, [userPos]);

  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(id);
  }, []);

  const refreshTickets = useCallback(async () => {
    try {
      const [ticketRes, bootRes, hazardRes] = await Promise.all([
        apiRequest(`/api/tickets?lat=${userPos.lat}&lng=${userPos.lng}`),
        apiRequest(`/api/bootstrap?lat=${userPos.lat}&lng=${userPos.lng}`),
        apiRequest(`/api/safety-hazards?lat=${userPos.lat}&lng=${userPos.lng}&radius=2000`),
      ]);
      setTickets(ticketRes.tickets || []);
      setWeather(bootRes.weather || null);
      setChainValid(Boolean(bootRes.chain_valid));
      setSafetyHazards(hazardRes.hazards || []);
    } catch (err) {
      onToast(err.message, 'error');
    }
  }, [userPos.lat, userPos.lng, onToast]);

  useEffect(() => {
    refreshTickets();
  }, [refreshTickets, refreshTrigger]);

  // Request notification permission safely on explicit user radar interaction
  const ensureNotificationPermission = () => {
    if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
      Notification.requestPermission().catch(() => {});
    }
  };

  // Continuous live GPS watchPosition for 200m+ lookahead safety alerts
  useEffect(() => {
    if (!liveWatchActive || !navigator.geolocation) return undefined;
    const watchId = navigator.geolocation.watchPosition(
      (pos) => {
        setUserPos({
          lat: Number(pos.coords.latitude.toFixed(6)),
          lng: Number(pos.coords.longitude.toFixed(6)),
          label: `Live GPS (±${Math.round(pos.coords.accuracy || 0)}m)`,
        });
      },
      () => {
        onToast('Live GPS watch unavailable — using current radar coordinates.', 'info');
        setLiveWatchActive(false);
      },
      { enableHighAccuracy: true, maximumAge: 3000 }
    );
    return () => {
      navigator.geolocation.clearWatch(watchId);
    };
  }, [liveWatchActive, onToast]);

  // Attempt single live GPS center on demand
  const detectLiveGps = () => {
    ensureNotificationPermission();
    if (!navigator.geolocation) {
      onToast('Geolocation unavailable — using RR Nagar coordinates.', 'info');
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setUserPos({
          lat: Number(pos.coords.latitude.toFixed(6)),
          lng: Number(pos.coords.longitude.toFixed(6)),
          label: 'Live Device GPS',
        });
        setLiveWatchActive(true);
        onToast('Live GPS 200m+ safety radar active!', 'success');
      },
      () => {
        setUserPos({ lat: RR_NAGAR_LAT, lng: RR_NAGAR_LNG, label: 'RR Nagar Stage GPS' });
        onToast('GPS denied — centered on RR Nagar (12.9255, 77.5186)', 'info');
      },
      { enableHighAccuracy: true, timeout: 6000 }
    );
  };

  // Live GBA Jurisdiction Preview
  const previewLat = capture ? capture.lat : userPos.lat;
  const previewLng = capture ? capture.lng : userPos.lng;
  useEffect(() => {
    let active = true;
    const params = new URLSearchParams({
      lat: String(previewLat),
      lng: String(previewLng),
      category,
    });
    apiRequest(`/api/jurisdiction?${params.toString()}`)
      .then((res) => {
        if (active) setJurisdiction(res);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [previewLat, previewLng, category]);

  const triggerHazardNotifications = useCallback((hazard, distMeters, hasDetour) => {
    const nowMs = Date.now();
    const lastFired = alertCooldownRef.current[hazard.id] || 0;
    if (nowMs - lastFired < 45000) return;
    alertCooldownRef.current[hazard.id] = nowMs;

    const spokenText = `Warning! ${hazard.category} hazard ${Math.round(distMeters)} meters ahead.${
      hasDetour ? ' Safe alternative detour available on your map.' : ''
    }`;
    if (typeof window !== 'undefined' && window.speechSynthesis) {
      try {
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(new SpeechSynthesisUtterance(spokenText));
      } catch {
        // ignore speech synthesis errors
      }
    }
    if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      try {
        new Notification(`⚠️ ${hazard.category} Hazard ${Math.round(distMeters)}m Ahead`, {
          body: hasDetour
            ? `Tap "Follow Safe Detour" to bypass ${hazard.ward_name} hazard cleanly.`
            : `Slow down approaching ${hazard.ward_name}.`,
        });
      } catch {
        // ignore notification errors
      }
    }
  }, []);

  const planRouteTo = useCallback(
    async (endLat, endLng, label = 'Selected Destination', overrideStart = null, overrideHazards = null) => {
      ensureNotificationPermission();
      const start = overrideStart || userPosRef.current;
      const hazardsList = overrideHazards || safetyHazards;
      setDestination({ lat: Number(endLat.toFixed(6)), lng: Number(endLng.toFixed(6)), label });
      setFollowingDetour(false);
      setRouteLoading(true);
      try {
        const plan = await computeSafeRouteAndDetour(start.lat, start.lng, endLat, endLng, hazardsList, 50);
        setRoutePlan(plan);
        if (plan.primaryHits.length > 0 && plan.safeDetourRoute) {
          const hit = plan.primaryHits[0].hazard;
          const dist = Math.round(haversineMeters(start.lat, start.lng, hit.lat, hit.lng));
          triggerHazardNotifications(hit, dist, true);
        }
        if (mapInstanceRef.current) {
          const allPts = [
            ...(plan.primaryRoute?.coords || []),
            ...(plan.safeDetourRoute?.coords || []),
            [start.lat, start.lng],
            [endLat, endLng],
          ];
          if (allPts.length >= 2) {
            mapInstanceRef.current.fitBounds(L.latLngBounds(allPts), { padding: [45, 45], maxZoom: 16 });
          }
        }
      } catch (err) {
        onToast(`Route computation failed: ${err.message}`, 'error');
      } finally {
        setRouteLoading(false);
      }
    },
    [safetyHazards, triggerHazardNotifications, onToast]
  );

  // Initialize Personal 1 km + 200m Commuter Radar Leaflet Map
  useEffect(() => {
    if (!mapRef.current || mapInstanceRef.current) return;
    const map = L.map(mapRef.current, {
      center: [userPos.lat, userPos.lng],
      zoom: 15,
    });
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap contributors',
      maxZoom: 19,
    }).addTo(map);

    wardsLayerRef.current = L.layerGroup().addTo(map);
    shieldLayerRef.current = L.layerGroup().addTo(map);
    routeLayerRef.current = L.layerGroup().addTo(map);
    markersLayerRef.current = L.layerGroup().addTo(map);
    commuterLayerRef.current = L.layerGroup().addTo(map);
    mapInstanceRef.current = map;

    map.on('click', (ev) => {
      if (ev?.latlng) {
        planRouteTo(ev.latlng.lat, ev.latlng.lng, `Map Pin (${ev.latlng.lat.toFixed(4)}, ${ev.latlng.lng.toFixed(4)})`);
      }
    });

    apiRequest('/api/radar/wards')
      .then((geojson) => {
        if (!mapInstanceRef.current) return;
        L.geoJSON(geojson, {
          style: {
            color: '#1E3A8A',
            weight: 1.0,
            opacity: 0.4,
            fillColor: '#3B82F6',
            fillOpacity: 0.02,
          },
        }).addTo(wardsLayerRef.current);
      })
      .catch(() => {});

    return () => {
      map.remove();
      mapInstanceRef.current = null;
    };
  }, []);

  // Re-bind click handler whenever planRouteTo updates so destination clicks always see fresh hazards
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map) return undefined;
    const handler = (ev) => {
      if (ev?.latlng) {
        planRouteTo(ev.latlng.lat, ev.latlng.lng, `Map Pin (${ev.latlng.lat.toFixed(4)}, ${ev.latlng.lng.toFixed(4)})`);
      }
    };
    map.off('click');
    map.on('click', handler);
    return () => {
      map.off('click', handler);
    };
  }, [planRouteTo]);

  // Update 1 km Shield, 200m/300m Lookahead Circle, Own Ticket Signs & Anonymized Hazard Beacons
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map || !shieldLayerRef.current || !markersLayerRef.current) return;

    shieldLayerRef.current.clearLayers();
    markersLayerRef.current.clearLayers();

    if (!destination && !commuterSimActive) {
      map.setView([userPos.lat, userPos.lng], 15, { animate: true });
    }

    // Visible 1,000m (1 km) Personal Shield Circle
    L.circle([userPos.lat, userPos.lng], {
      radius: 1000,
      color: '#1E3A8A',
      weight: 2.0,
      dashArray: '6 5',
      fillColor: '#3B82F6',
      fillOpacity: 0.05,
    }).addTo(shieldLayerRef.current);

    // Active 200m (or 300m Night/Rain) Lookahead Safety Radar Circle
    const radarCenter = commuterSimActive && simPos ? simPos : userPos;
    L.circle([radarCenter.lat, radarCenter.lng], {
      radius: activeAlertRadius,
      color: nightRainSim || weather?.is_raining ? '#F59E0B' : '#0EA5E9',
      weight: 2.2,
      fillColor: nightRainSim || weather?.is_raining ? '#F59E0B' : '#0EA5E9',
      fillOpacity: 0.14,
    })
      .bindTooltip(`${activeAlertRadius}m Lookahead Hazard Radar`)
      .addTo(shieldLayerRef.current);

    const userDot = L.divIcon({
      className: 'road-sign-marker',
      html: '<div style="width:16px;height:16px;border-radius:999px;background:#1E3A8A;border:3px solid #fff;box-shadow:0 0 8px rgba(30,58,138,0.8);"></div>',
      iconSize: [16, 16],
      iconAnchor: [8, 8],
    });
    L.marker([userPos.lat, userPos.lng], { icon: userDot })
      .bindTooltip(`Your Location (${userPos.label}) • 1 km Shield & ${activeAlertRadius}m Radar`)
      .addTo(shieldLayerRef.current);

    const ownIds = new Set(tickets.map((t) => t.id));
    // Anonymized public safety hazard beacons (zero PII, zero description, zero media)
    safetyHazards.forEach((h) => {
      if (ownIds.has(h.id)) return;
      L.circle([h.lat, h.lng], {
        radius: 28,
        color: '#DC2626',
        weight: 2,
        fillColor: '#EF4444',
        fillOpacity: 0.35,
      })
        .bindTooltip(`⚠️ Public Safety Hazard: ${h.category} (${h.status}) • ${h.ward_name}`)
        .addTo(markersLayerRef.current);
    });

    tickets.forEach((t) => {
      const icon = createRoadSignDivIcon(t.category, t.status);
      const marker = L.marker([t.latitude, t.longitude], { icon });
      marker.on('click', () => onOpenAuditDrawer(t));
      marker.bindPopup(`
        <div style="min-width:220px;font-family:Inter,sans-serif;">
          <strong style="color:#1E3A8A;">${t.ticket_code}</strong> • <strong>${t.status}</strong><br/>
          <div style="font-weight:700;margin-top:2px;">${t.category} — ${t.sub_category}</div>
          <div style="font-size:11px;color:#475569;margin-top:2px;">${t.description}</div>
          <div style="font-size:11px;color:#059669;font-weight:700;margin-top:4px;">${t.distance_meters ?? '--'}m away • ${t.reporter_alias}</div>
        </div>
      `);
      marker.addTo(markersLayerRef.current);
    });
  }, [tickets, safetyHazards, userPos, activeAlertRadius, nightRainSim, weather?.is_raining, destination, commuterSimActive, simPos]);

  // Render Vibrant Rapido-Style Electric Blue Navigation Route & Safe Detour on Leaflet Map
  useEffect(() => {
    const layer = routeLayerRef.current;
    if (!layer) return;
    layer.clearLayers();
    if (!routePlan || !destination) return;

    const addRapidoPolyline = (coords, tooltipText) => {
      if (!coords || coords.length < 2) return;
      // Subtle outer glow/casing polyline (#93C5FD)
      L.polyline(coords, {
        color: '#93C5FD',
        weight: 10,
        opacity: 0.45,
        lineCap: 'round',
        lineJoin: 'round',
      }).addTo(layer);
      // Vibrant Rapido-style Electric Blue core polyline (#2563EB)
      L.polyline(coords, {
        color: '#2563EB',
        weight: 6,
        opacity: 0.9,
        lineCap: 'round',
        lineJoin: 'round',
      })
        .bindTooltip(tooltipText)
        .addTo(layer);
    };

    const hasHazard = routePlan.primaryHits && routePlan.primaryHits.length > 0;
    if (routePlan.primaryRoute?.coords?.length >= 2) {
      if (hasHazard && routePlan.safeDetourRoute?.coords?.length >= 2) {
        L.polyline(routePlan.primaryRoute.coords, {
          color: '#EF4444',
          weight: 4,
          opacity: 0.55,
          dashArray: '8 8',
          lineCap: 'round',
          lineJoin: 'round',
        })
          .bindTooltip('⚠️ Blocked / Hazard on Primary Route')
          .addTo(layer);
      } else {
        addRapidoPolyline(
          routePlan.primaryRoute.coords,
          hasHazard ? '⚠️ Hazard on Route — Exercise Caution' : '✅ Active Rapido Blue Safe Route'
        );
      }
    }

    if (routePlan.safeDetourRoute?.coords?.length >= 2) {
      addRapidoPolyline(
        routePlan.safeDetourRoute.coords,
        `✅ Safe Alternative Detour (+${routePlan.extraMeters}m / +${routePlan.extraMinutes} min)`
      );
    }

    const destIcon = L.divIcon({
      className: 'road-sign-marker',
      html: '<div style="font-size:22px;filter:drop-shadow(0 2px 3px rgba(0,0,0,0.45));">🏁</div>',
      iconSize: [26, 26],
      iconAnchor: [13, 22],
    });
    L.marker([destination.lat, destination.lng], { icon: destIcon })
      .bindTooltip(`Destination: ${destination.label}`)
      .addTo(layer);
  }, [routePlan, destination, followingDetour]);

  // 200m+ Live GPS Proximity & Route Hazard Alert Engine (with per-hazard cooldown)
  useEffect(() => {
    const currentPos = commuterSimActive && simPos ? simPos : userPos;
    const hazardsPool = safetyHazards.length > 0
      ? safetyHazards
      : tickets
          .filter((t) => ['OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED'].includes(t.status))
          .map((t) => ({
            id: t.id,
            category: t.category,
            severity: t.severity_score,
            status: t.status,
            lat: Number(t.latitude),
            lng: Number(t.longitude),
            ward_name: t.ward_name,
          }));

    let nearest = null;
    let nearestDist = Infinity;
    for (const h of hazardsPool) {
      const d = haversineMeters(currentPos.lat, currentPos.lng, Number(h.lat), Number(h.lng));
      if (d <= activeAlertRadius && d < nearestDist) {
        nearestDist = d;
        nearest = h;
      }
    }

    const routeBlocker = !followingDetour && routePlan?.primaryHits?.length > 0 ? routePlan.primaryHits[0].hazard : null;
    const alertHazard = nearest || routeBlocker;

    if (alertHazard) {
      const dist = Math.round(
        haversineMeters(currentPos.lat, currentPos.lng, Number(alertHazard.lat), Number(alertHazard.lng))
      );
      const hasDetour = Boolean(routePlan?.safeDetourRoute);
      const msg = `⚠️ ${alertHazard.category} Hazard ${dist}m Ahead — ${
        hasDetour ? 'Safe Alternative Detour Available' : `${alertHazard.ward_name} (${alertHazard.status})`
      }`;
      setCommuterAlert({
        hazard: alertHazard,
        distance: dist,
        message: msg,
        detourAvailable: hasDetour,
      });
      triggerHazardNotifications(alertHazard, dist, hasDetour);
    } else {
      setCommuterAlert(null);
    }
  }, [
    userPos,
    simPos,
    commuterSimActive,
    activeAlertRadius,
    safetyHazards,
    tickets,
    routePlan,
    followingDetour,
    triggerHazardNotifications,
  ]);

  // Simulate 200m Approach & Detour (starts >230m upstream, routes straight through hazard, steps into 200m+ alert)
  const startApproachAndDetourDemo = async () => {
    ensureNotificationPermission();
    if (commuterSimActive) {
      setCommuterSimActive(false);
      setSimPos(null);
      if (commuterLayerRef.current) commuterLayerRef.current.clearLayers();
      return;
    }

    const activePool = safetyHazards.length > 0
      ? safetyHazards
      : tickets
          .filter((t) => ['OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED'].includes(t.status))
          .map((t) => ({
            id: t.id,
            category: t.category,
            severity: t.severity_score,
            status: t.status,
            lat: Number(t.latitude),
            lng: Number(t.longitude),
            ward_name: t.ward_name,
          }));

    const targetHazard = activePool[0] || {
      id: 999,
      category: 'Electrical',
      severity: 9.2,
      status: 'OPEN',
      lat: RR_NAGAR_LAT,
      lng: RR_NAGAR_LNG,
      ward_name: 'Rajarajeshwari Nagara',
    };

    const startLat = Number((Number(targetHazard.lat) + 0.0020).toFixed(6)); // ~260m NW
    const startLng = Number((Number(targetHazard.lng) - 0.0016).toFixed(6));
    const endLat = Number((Number(targetHazard.lat) - 0.0020).toFixed(6)); // ~260m SE past hazard
    const endLng = Number((Number(targetHazard.lng) + 0.0016).toFixed(6));

    // Reset cooldown for this simulated demo so alert & speech play cleanly
    delete alertCooldownRef.current[targetHazard.id];
    const startObj = { lat: startLat, lng: startLng, label: 'Simulated Approach Start' };
    setUserPos(startObj);

    const steps = [
      [startLat, startLng],
      [Number(((startLat * 2 + targetHazard.lat) / 3).toFixed(6)), Number(((startLng * 2 + targetHazard.lng) / 3).toFixed(6))],
      [Number(((startLat + targetHazard.lat * 2) / 3).toFixed(6)), Number(((startLng + targetHazard.lng * 2) / 3).toFixed(6))],
      [Number((targetHazard.lat + 0.0005).toFixed(6)), Number((targetHazard.lng - 0.0004).toFixed(6))],
    ];
    setSimWaypoints(steps);
    setWaypointIdx(0);
    setSimPos({ lat: steps[0][0], lng: steps[0][1] });
    setCommuterSimActive(true);

    await planRouteTo(endLat, endLng, `${targetHazard.ward_name} Bypass Destination`, startObj, [
      targetHazard,
      ...activePool.filter((h) => h.id !== targetHazard.id),
    ]);
  };

  useEffect(() => {
    if (!commuterSimActive) {
      if (commuterLayerRef.current) commuterLayerRef.current.clearLayers();
      setSimPos(null);
      return undefined;
    }
    const timer = setInterval(() => {
      setWaypointIdx((idx) => {
        const next = (idx + 1) % simWaypoints.length;
        const pt = simWaypoints[next];
        if (pt) setSimPos({ lat: pt[0], lng: pt[1] });
        return next;
      });
    }, 2000);
    return () => clearInterval(timer);
  }, [commuterSimActive, simWaypoints]);

  useEffect(() => {
    if (!commuterSimActive || !commuterLayerRef.current || !simPos) return;
    commuterLayerRef.current.clearLayers();
    const carIcon = L.divIcon({
      className: 'road-sign-marker',
      html: '<div style="font-size:24px;">🚘</div>',
      iconSize: [28, 28],
      iconAnchor: [14, 14],
    });
    L.marker([simPos.lat, simPos.lng], { icon: carIcon })
      .bindTooltip('Simulated Commuter Vehicle')
      .addTo(commuterLayerRef.current);
  }, [commuterSimActive, simPos]);

  const handleSearchDestination = async (e) => {
    e.preventDefault();
    if (!destQuery.trim()) return;
    setRouteLoading(true);
    const matches = await searchBengaluruDestinations(destQuery);
    setRouteLoading(false);
    if (matches.length === 0) {
      onToast('No Bengaluru place matched — click directly on the map or pick a preset below.', 'info');
      return;
    }
    if (matches.length === 1) {
      setDestResults([]);
      planRouteTo(matches[0].lat, matches[0].lng, matches[0].label.split(',')[0]);
    } else {
      setDestResults(matches);
    }
  };

  const handleVoiceDictate = () => {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      onToast('Web Speech dictation unsupported here — please type below.', 'info');
      return;
    }
    const rec = new SpeechRec();
    rec.lang = 'en-IN';
    setListening(true);
    rec.onresult = (ev) => {
      const txt = ev.results[0][0].transcript;
      setDescription((prev) => (prev ? `${prev} ${txt}` : txt));
    };
    rec.onend = () => setListening(false);
    rec.start();
  };

  const clearCapture = useCallback(() => {
    setCapture((prev) => {
      if (prev?.mediaType === 'video' && prev?.previewUrl?.startsWith('blob:')) {
        try {
          URL.revokeObjectURL(prev.previewUrl);
        } catch {
          // ignore
        }
      }
      return null;
    });
  }, []);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!capture || !capture.file) {
      onToast('Live camera capture required. Launching GeoCameraCapture...', 'warning');
      setShowCamera(true);
      return;
    }
    setSubmitting(true);
    try {
      const fd = new FormData();
      fd.append('category', category);
      fd.append('description', description.trim());
      fd.append('latitude', String(capture.lat));
      fd.append('longitude', String(capture.lng));
      fd.append('capture_mode', capture.captureMode);
      fd.append('capture_nonce', capture.captureNonce);
      fd.append('media', capture.file, capture.file.name);

      const res = await apiRequest('/api/tickets', { method: 'POST', body: fd });
      setPrivacyReceipt(res);
      setDescription('');
      clearCapture();
      setUserPos({ lat: res.ticket.latitude, lng: res.ticket.longitude, label: 'Report Pin GPS' });
      await refreshTickets();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleVetoReopen = async (ticketId) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/reopen`, {
        method: 'POST',
        body: JSON.stringify({ reason: 'Citizen veto during 72h probation' }),
      });
      await refreshTickets();
      onToast(res.message, 'warning');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  const handleReplaceTicketMedia = async (ticket, cap) => {
    setMediaBusyId(ticket.id);
    try {
      const fd = new FormData();
      fd.append('latitude', String(cap.lat));
      fd.append('longitude', String(cap.lng));
      fd.append('capture_mode', cap.captureMode);
      fd.append('capture_nonce', cap.captureNonce);
      fd.append('media', cap.file, cap.file.name);
      const res = await apiRequest(`/api/tickets/${ticket.id}/media`, { method: 'PUT', body: fd });
      setPrivacyReceipt(res);
      await refreshTickets();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setMediaBusyId(null);
    }
  };

  const upvoteNearbyHazard = async (hazardId) => {
    setMediaBusyId(`vote_${hazardId}`);
    try {
      const res = await apiRequest(`/api/tickets/${hazardId}/vote`, { method: 'POST' });
      await refreshTickets();
      onToast(res.message || 'Hazard vote recorded!', 'success');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setMediaBusyId(null);
    }
  };

  const handleDeleteFullTicket = async (ticket) => {
    if (!window.confirm('Remove this completed ticket from your history?')) return;
    setMediaBusyId(ticket.id);
    try {
      const res = await apiRequest(`/api/tickets/${ticket.id}`, { method: 'DELETE' });
      setTickets((prev) => prev.filter((item) => item.id !== ticket.id));
      await refreshTickets();
      onToast(res.message || 'Completed ticket removed from your history.', 'info');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setMediaBusyId(null);
    }
  };

  return (
    <div className="min-h-screen flex flex-col bg-[#F0FDF4]">
      {showCamera && (
        <GeoCameraCapture
          mode="CITIZEN_REPORT"
          category={category}
          onCapture={(res) => {
            setCapture(res);
            setShowCamera(false);
            onToast(`Live capture locked (${res.captureNonce})`, 'success');
          }}
          onClose={() => setShowCamera(false)}
        />
      )}

      {replaceTargetTicket && (
        <GeoCameraCapture
          mode="CITIZEN_REPORT"
          category={replaceTargetTicket.category}
          onCapture={(res) => {
            const tgt = replaceTargetTicket;
            setReplaceTargetTicket(null);
            handleReplaceTicketMedia(tgt, res);
          }}
          onClose={() => setReplaceTargetTicket(null)}
        />
      )}

      {/* Immediate Privacy Shield Verified — Safe Copy Confirmation Modal */}
      {privacyReceipt && (
        <div className="fixed inset-0 z-50 bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-3xl max-w-xl w-full shadow-2xl border-2 border-emerald-500 overflow-hidden">
            <div className="px-5 py-4 bg-emerald-700 text-white flex items-center justify-between gap-2">
              <div>
                <div className="text-[11px] font-extrabold uppercase tracking-wider text-emerald-200">
                  Zero-Trace Privacy Receipt • {privacyReceipt.ticket?.ticket_code}
                </div>
                <h3 className="text-base sm:text-lg font-extrabold">
                  Privacy Shield Verified — Your Safe Copy
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setPrivacyReceipt(null)}
                className="px-3 py-1 rounded-lg bg-emerald-900 hover:bg-emerald-950 text-xs font-bold"
              >
                ✕ Close
              </button>
            </div>

            <div className="p-5 space-y-4">
              <div className="rounded-2xl border-2 border-emerald-500 bg-emerald-50/40 p-3 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="px-2.5 py-0.5 rounded-full bg-emerald-600 text-white text-[11px] font-extrabold">
                    SAFE COPY SENT TO AUTHORITY
                  </span>
                  <span className="text-xs font-bold text-emerald-900">
                    {privacyReceipt.ticket?.agency_short_name}
                  </span>
                </div>

                {privacyReceipt.ticket?.media_type === 'video' &&
                privacyReceipt.ticket?.media_url &&
                (privacyReceipt.ticket.media_url.endsWith('.mp4') ||
                  privacyReceipt.ticket.media_url.endsWith('.webm')) ? (
                  <video
                    src={privacyReceipt.ticket.media_url}
                    poster={privacyReceipt.before_image_url}
                    controls
                    muted
                    playsInline
                    preload="metadata"
                    className="w-full h-56 object-cover rounded-xl bg-black border border-emerald-300"
                  />
                ) : (
                  <img
                    src={privacyReceipt.before_image_url}
                    alt="Redacted safe copy sent to authority"
                    className="w-full h-56 object-cover rounded-xl border border-emerald-300"
                  />
                )}
              </div>

              {/* Redaction Summary Chips */}
              <div className="flex flex-wrap gap-2 text-xs font-bold">
                <span className="px-3 py-1 rounded-full bg-slate-100 text-slate-800 border border-slate-300">
                  Faces Blurred: {privacyReceipt.faces_blurred_count ?? 0}
                </span>
                <span className="px-3 py-1 rounded-full bg-slate-100 text-slate-800 border border-slate-300">
                  Number Plates Blurred: {privacyReceipt.plates_blurred_count ?? 0}
                </span>
                <span className="px-3 py-1 rounded-full bg-emerald-100 text-emerald-900 border border-emerald-300">
                  Device EXIF Stripped
                </span>
                <span className="px-3 py-1 rounded-full bg-blue-100 text-[#1E3A8A] border border-blue-200">
                  Sender Identity: Anonymous {privacyReceipt.ticket?.reporter_alias}
                </span>
              </div>

              {privacyReceipt.ticket?.corridor_summary && (
                <div className="rounded-xl bg-slate-50 border border-slate-200 p-3 text-xs text-slate-700">
                  <strong className="text-[#1E3A8A]">1 km Corridor Scan:</strong> {privacyReceipt.ticket.corridor_summary}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <a
                  href={privacyReceipt.before_image_url}
                  download={`${privacyReceipt.ticket?.ticket_code || 'civicpulse'}_safe_copy.jpg`}
                  className="px-4 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-extrabold shadow"
                >
                  ⬇️ Download Safe Copy
                </a>
                <button
                  type="button"
                  onClick={() => setPrivacyReceipt(null)}
                  className="px-4 py-2.5 rounded-xl bg-[#1E3A8A] hover:bg-blue-900 text-white text-xs font-extrabold"
                >
                  Done &amp; View on 1 km Map
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Citizen Portal Top Header — Warm Emerald & Sky Civic Theme */}
      <header className="sticky top-0 z-40 bg-gradient-to-r from-[#059669] via-emerald-600 to-[#0284C7] text-white shadow-lg border-b border-emerald-400/40">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-2xl bg-white text-[#059669] flex items-center justify-center font-black text-lg shadow">
              🌱
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-lg font-extrabold tracking-tight">CivicPulse Radar</h1>
                <span className="px-2.5 py-0.5 rounded-full bg-white/20 border border-white/40 text-white text-[11px] font-extrabold">
                  🌱 Citizen Civic Action Portal
                </span>
                <span className="px-2 py-0.5 rounded-full bg-sky-950/35 border border-sky-200/40 text-sky-100 text-[10px] font-bold">
                  Personal 1 km Shield
                </span>
              </div>
              <p className="text-xs text-emerald-50">
                Anonymous Identity: <strong className="text-amber-200">{user.anonymous_alias}</strong> • SHA-256 Chain: {chainValid ? 'VERIFIED' : 'CHECK'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={detectLiveGps}
              className="px-3 py-1.5 rounded-xl bg-white/15 border border-white/30 hover:bg-white/25 text-xs font-bold"
            >
              📍 Use Live GPS
            </button>
            <button
              type="button"
              onClick={() => setUserPos({ lat: RR_NAGAR_LAT, lng: RR_NAGAR_LNG, label: 'RR Nagar Stage GPS' })}
              className="px-3 py-1.5 rounded-xl bg-white/15 border border-white/30 hover:bg-white/25 text-xs font-bold"
            >
              🎯 RR Nagar GPS
            </button>
            <button
              type="button"
              onClick={onSignOut}
              className="px-3.5 py-1.5 rounded-xl bg-white text-[#059669] hover:bg-emerald-50 text-xs font-extrabold shadow-sm"
            >
              Sign Out
            </button>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-6">
        {commuterAlert && (
          <div className="rounded-2xl bg-gradient-to-r from-red-700 via-rose-700 to-amber-600 text-white p-4 shadow-xl border-2 border-amber-300 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <span className="text-2xl animate-pulse">🔊</span>
              <div>
                <div className="text-[11px] font-extrabold uppercase text-amber-200">
                  Approaching Hazard Alert ({activeAlertRadius}m {nightRainSim ? 'Night/Rain' : 'Lookahead'} Radar)
                </div>
                <div className="text-sm sm:text-base font-extrabold">{commuterAlert.message}</div>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <span className="font-mono-timer text-xs font-bold bg-slate-950/70 px-3 py-1.5 rounded-full">
                {commuterAlert.hazard?.category} • {commuterAlert.distance}m away
              </span>
              {routePlan?.safeDetourRoute && !followingDetour && (
                <button
                  type="button"
                  onClick={() => {
                    setFollowingDetour(true);
                    setLiveWatchActive(true);
                    onToast('Following Safe Alternative Detour!', 'success');
                  }}
                  className="px-3.5 py-1.5 rounded-xl bg-emerald-400 hover:bg-emerald-300 text-slate-950 text-xs font-extrabold shadow"
                >
                  ✅ Follow Safe Detour
                </button>
              )}
            </div>
          </div>
        )}

        {/* Personal 1 km Live Map + Safe Route & Detour Planner */}
        <section className="bg-[#F8FAFC] rounded-[16px] border border-emerald-200/80 shadow-sm overflow-hidden">
          <div className="px-5 py-3.5 bg-white border-b border-emerald-100 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-extrabold text-slate-900">
                  My Personal 1 km Map &amp; {activeAlertRadius}m Commuter Safety Radar ({tickets.length} own • {safetyHazards.length} safety beacons)
                </h2>
                <p className="text-xs text-slate-500">
                  Personal tickets scoped to {user.anonymous_alias} within 1 km • Anonymized safety radar scans 2 km for detours ({userPos.lat.toFixed(4)}, {userPos.lng.toFixed(4)}).
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => {
                    ensureNotificationPermission();
                    setLiveWatchActive((v) => !v);
                  }}
                  className={`px-3 py-1.5 rounded-xl text-xs font-bold border ${
                    liveWatchActive ? 'bg-[#0284C7] text-white border-sky-700' : 'bg-white text-slate-700 border-emerald-200'
                  }`}
                >
                  📡 {liveWatchActive ? 'Live GPS Radar ON' : 'Live GPS Radar'}
                </button>
                <button
                  type="button"
                  onClick={() => setNightRainSim((v) => !v)}
                  className={`px-3 py-1.5 rounded-xl text-xs font-bold border ${
                    nightRainSim ? 'bg-amber-400 text-slate-950 border-amber-500' : 'bg-white text-slate-700 border-emerald-200'
                  }`}
                >
                  🌧️ {nightRainSim ? 'Night/Rain 300m ON' : 'Night/Rain 300m'}
                </button>
                <button
                  type="button"
                  onClick={startApproachAndDetourDemo}
                  className={`px-3 py-1.5 rounded-xl text-xs font-extrabold ${
                    commuterSimActive ? 'bg-red-600 text-white' : 'bg-[#059669] hover:bg-emerald-700 text-white'
                  }`}
                >
                  {commuterSimActive ? '⏹️ Stop Approach Simulation' : '🚘 Simulate 200m Approach & Detour'}
                </button>
              </div>
            </div>

            {/* Safe Route & Detour Planner Bar */}
            <div className="bg-[#F0FDF4]/60 rounded-2xl border border-emerald-200 p-3 space-y-2.5">
              <form onSubmit={handleSearchDestination} className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-extrabold text-[#059669]">🧭 Safe Route &amp; Detour Planner:</span>
                <input
                  type="text"
                  value={destQuery}
                  onChange={(e) => setDestQuery(e.target.value)}
                  placeholder="Enter Bengaluru destination (or click anywhere on map)..."
                  className="flex-1 min-w-[210px] rounded-xl border border-emerald-200 bg-white px-3 py-1.5 text-xs focus:outline-none focus:ring-2 focus:ring-[#0284C7]"
                />
                <button
                  type="submit"
                  disabled={routeLoading}
                  className="px-3.5 py-1.5 rounded-xl bg-[#0284C7] hover:bg-sky-700 text-white text-xs font-extrabold shadow-sm"
                >
                  {routeLoading ? 'Routing...' : '🔍 Find Safe Route'}
                </button>
                {destination && (
                  <button
                    type="button"
                    onClick={() => {
                      setDestination(null);
                      setRoutePlan(null);
                      setFollowingDetour(false);
                      setDestResults([]);
                    }}
                    className="px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-bold"
                  >
                    ✕ Clear Route
                  </button>
                )}
              </form>

              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="font-bold text-slate-500">Quick Destinations:</span>
                {BENGALURU_DEST_PRESETS.map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    onClick={() => planRouteTo(preset.lat, preset.lng, preset.label)}
                    className="px-2 py-0.5 rounded-full bg-blue-50 hover:bg-blue-100 text-[#1E3A8A] border border-blue-200 font-semibold"
                  >
                    🏁 {preset.label}
                  </button>
                ))}
              </div>

              {destResults.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1 border-t border-slate-100">
                  {destResults.map((res, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => {
                        setDestResults([]);
                        planRouteTo(res.lat, res.lng, res.label.split(',')[0]);
                      }}
                      className="text-left px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-blue-50 text-[11px] font-semibold text-slate-800 border border-slate-200"
                    >
                      📍 {res.label.slice(0, 65)}
                    </button>
                  ))}
                </div>
              )}

              {routePlan && destination && (
                <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs">
                  {routePlan.primaryHits.length > 0 && routePlan.safeDetourRoute ? (
                    <>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="px-2.5 py-1 rounded-lg bg-red-50 text-red-700 border border-red-200 font-extrabold">
                          ⚠️ Blocked / Hazard on Primary Route ({routePlan.primaryHits[0].hazard.category})
                        </span>
                        <span className="px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-800 border border-emerald-300 font-extrabold">
                          ✅ Safe Alternative Detour (+{routePlan.extraMeters}m • +{routePlan.extraMinutes} min)
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          setFollowingDetour(true);
                          setLiveWatchActive(true);
                          onToast('Active navigation switched to Safe Alternative Detour!', 'success');
                        }}
                        className={`px-3.5 py-1.5 rounded-lg text-xs font-extrabold shadow-sm ${
                          followingDetour
                            ? 'bg-emerald-700 text-white'
                            : 'bg-emerald-600 hover:bg-emerald-500 text-white'
                        }`}
                      >
                        {followingDetour ? '✅ Following Safe Detour' : '🧭 Follow Safe Detour'}
                      </button>
                    </>
                  ) : (
                    <span className="px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-800 border border-emerald-200 font-extrabold">
                      ✅ Primary Route to {destination.label} is Hazard-Free (≥50m clearance)
                    </span>
                  )}
                </div>
              )}
            </div>
          </div>

          <div ref={mapRef} className="w-full h-[380px] z-10 bg-slate-100" />

          <div className="p-3 bg-slate-50 border-t border-slate-200 space-y-2.5">
            <MapSignboardLegend />

            {safetyHazards.filter((h) => Number(h.distance_meters ?? 9999) <= 1000).length > 0 && (
              <div className="rounded-xl bg-white border border-emerald-200 p-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-extrabold text-[#059669]">
                    🗳️ Community Hazards Within 1 km — Confirm / Upvote to Escalate Priority
                  </span>
                  <span className="text-[11px] font-bold text-slate-500">
                    &gt;5 unique citizen votes triggers 🔴 Red Priority &amp; Zonal Freeze
                  </span>
                </div>
                <div className="flex flex-wrap gap-2">
                  {safetyHazards
                    .filter((h) => Number(h.distance_meters ?? 9999) <= 1000)
                    .slice(0, 6)
                    .map((h) => (
                      <div
                        key={h.id}
                        className={`flex items-center gap-2 px-3 py-1.5 rounded-xl border text-xs ${
                          h.high_priority_red
                            ? 'bg-rose-50 border-rose-400 text-rose-900'
                            : 'bg-slate-50 border-slate-200 text-slate-800'
                        }`}
                      >
                        <span className="font-mono-timer font-extrabold">Hazard #{h.id}</span>
                        <span className="font-semibold">
                          {h.category} • 📍 {h.area_name || h.ward_name} ({h.distance_meters}m)
                        </span>
                        <span className="px-2 py-0.5 rounded-full bg-white border border-slate-300 font-mono-timer text-[10px] font-extrabold">
                          🗳️ {h.vote_count || 1} {(h.vote_count || 1) > 5 ? '🚩 RED' : ''}
                        </span>
                        <button
                          type="button"
                          disabled={Boolean(h.has_voted) || mediaBusyId === `vote_${h.id}`}
                          onClick={() => upvoteNearbyHazard(h.id)}
                          className={`px-2.5 py-1 rounded-lg text-[11px] font-extrabold ${
                            h.has_voted
                              ? 'bg-emerald-100 text-emerald-800 cursor-default'
                              : 'bg-[#0284C7] hover:bg-sky-700 text-white'
                          }`}
                        >
                          {h.has_voted ? '✓ Confirmed' : '👍 Confirm / Upvote Hazard'}
                        </button>
                      </div>
                    ))}
                </div>
              </div>
            )}
          </div>
        </section>

        {/* Reporter Form + Personal Ticket Feed */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          <div className="lg:col-span-7 space-y-5">
            <form onSubmit={handleSubmit} className="bg-white rounded-[16px] border border-emerald-200/80 shadow-sm overflow-hidden">
              <div className="bg-gradient-to-r from-[#059669] to-[#0284C7] px-6 py-4 text-white flex items-center justify-between">
                <div>
                  <h3 className="text-base font-extrabold">📸 Report Live Civic Hazard</h3>
                  <p className="text-xs text-emerald-50">
                    Strict Live Camera Only (Photo / 5–10s Video) • Zero-PII Blurring • Anonymous {user.anonymous_alias}
                  </p>
                </div>
              </div>

              <div className="p-6 space-y-5">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {CATEGORY_OPTIONS.map((opt) => (
                    <button
                      key={opt.key}
                      type="button"
                      onClick={() => setCategory(opt.key)}
                      className={`px-3.5 py-2.5 rounded-2xl text-left transition-all ${
                        category === opt.key
                          ? 'border-2 border-[#059669] bg-emerald-50 text-[#059669] font-extrabold shadow-sm'
                          : 'border border-slate-200 bg-white text-slate-700 font-semibold hover:border-emerald-300'
                      }`}
                    >
                      <div className="text-xs">{opt.label}</div>
                      <div className="text-[10px] opacity-75">{opt.dept}</div>
                    </button>
                  ))}
                </div>

                {/* Live Camera Box (Zero Gallery Upload) */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm font-bold text-slate-800">Live Geo-Camera / Video Capture *</span>
                    <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-red-50 text-red-700 border border-red-200">
                      Gallery Uploads Prohibited
                    </span>
                  </div>

                  {!capture ? (
                    <div className="border-2 border-dashed border-emerald-300 bg-[#F0FDF4] rounded-2xl p-5 text-center space-y-3">
                      <p className="text-xs text-slate-600">
                        Issues single-use 120s cryptographic nonce + binary EXIF GPS + telemetry watermark.
                      </p>
                      <button
                        type="button"
                        onClick={() => setShowCamera(true)}
                        className="px-5 py-2.5 rounded-2xl bg-[#0284C7] hover:bg-sky-700 text-white text-xs font-extrabold shadow"
                      >
                        📸 Launch Live Geo-Camera
                      </button>
                    </div>
                  ) : (
                    <div className="rounded-xl border border-emerald-300 bg-emerald-50/40 p-3.5 flex flex-col sm:flex-row gap-3 items-start">
                      {capture.mediaType === 'video' ? (
                        <video
                          key={capture.previewUrl}
                          src={capture.previewUrl}
                          poster={capture.posterUrl}
                          controls
                          autoPlay
                          loop
                          muted
                          playsInline
                          onLoadedMetadata={(e) => {
                            try {
                              e.currentTarget.currentTime = 0.1;
                            } catch {
                              // ignore
                            }
                          }}
                          className="w-full sm:w-44 h-28 rounded-lg bg-black object-cover"
                        />
                      ) : (
                        <img src={capture.previewUrl} alt="Live capture" className="w-full sm:w-44 h-28 rounded-lg object-cover border border-emerald-300" />
                      )}
                      <div className="flex-1 text-xs space-y-1">
                        <div className="font-extrabold text-emerald-800">{capture.captureMode} • {capture.captureNonce}</div>
                        <div className="font-mono-timer text-slate-800">{capture.lat.toFixed(6)}, {capture.lng.toFixed(6)} (±{capture.accuracy}m)</div>
                        <div className="text-slate-600">{capture.capturedAt}</div>
                        <div className="pt-1 flex flex-wrap gap-2">
                          <button
                            type="button"
                            onClick={() => {
                              clearCapture();
                              setShowCamera(true);
                            }}
                            className="px-3 py-1 rounded bg-[#1E3A8A] hover:bg-blue-900 text-white text-[11px] font-bold"
                          >
                            🔄 Delete / Retake Capture
                          </button>
                          <button
                            type="button"
                            onClick={clearCapture}
                            className="px-3 py-1 rounded bg-white border border-rose-300 text-rose-700 text-[11px] font-bold hover:bg-rose-50"
                          >
                            🗑️ Discard
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1.5">
                    <label className="text-sm font-bold text-slate-800">Description *</label>
                    <button
                      type="button"
                      onClick={handleVoiceDictate}
                      className="text-xs font-bold px-2.5 py-1 rounded-lg bg-blue-50 text-[#1E3A8A] border border-blue-200"
                    >
                      🎙️ {listening ? 'Listening...' : 'Voice Note'}
                    </button>
                  </div>
                  <textarea
                    rows={3}
                    required
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="Describe the hazard & landmark..."
                    className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm"
                  />
                </div>

                {jurisdiction && (
                  <div className="rounded-xl bg-slate-50 border border-blue-200 p-3.5 text-xs space-y-1">
                    <div className="flex items-center justify-between font-extrabold text-[#1E3A8A]">
                      <span>🏛️ {jurisdiction.gba_corporation}</span>
                      <span>Ward #{jurisdiction.ward_number || '--'} {jurisdiction.ward_name}</span>
                    </div>
                    <div className="text-slate-700">
                      <strong>Agency:</strong> {jurisdiction.department} • Helpline: {jurisdiction.circle_helpline || jurisdiction.helpline}
                    </div>
                  </div>
                )}

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full py-3 rounded-2xl bg-[#059669] hover:bg-emerald-700 text-white font-extrabold text-sm shadow-md transition-all"
                >
                  {submitting ? 'Redacting PII & Analyzing 1 km Corridor...' : '🛡️ Submit Anonymous Geo-Verified Hazard'}
                </button>
              </div>
            </form>

            {privacyReceipt && (
              <div className="bg-white rounded-[16px] border-2 border-emerald-400 p-4 space-y-2 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-extrabold text-emerald-800">
                    ✅ {privacyReceipt.ticket.ticket_code} SAFE COPY SENT TO AUTHORITY • Faces Blurred: {privacyReceipt.faces_blurred_count ?? 0} • Number Plates Blurred: {privacyReceipt.plates_blurred_count ?? 0}
                  </span>
                  <a
                    href={privacyReceipt.before_image_url}
                    download={`${privacyReceipt.ticket.ticket_code}_safe_copy.jpg`}
                    className="px-2.5 py-1 rounded-xl bg-[#059669] text-white font-bold"
                  >
                    ⬇️ Download Safe Copy
                  </a>
                </div>
                <p className="text-slate-700">{privacyReceipt.ticket.corridor_summary}</p>
              </div>
            )}
          </div>

          {/* Citizen's Own Tickets Within 1 km */}
          <div className="lg:col-span-5 bg-white rounded-[16px] border border-emerald-200/80 shadow-sm overflow-hidden">
            <div className="px-5 py-4 bg-[#F8FAFC] border-b border-emerald-100 flex items-center justify-between">
              <div>
                <h3 className="text-base font-bold text-slate-900">My Reported Tickets (≤ 1 km)</h3>
                <p className="text-xs text-slate-500">Unresettable SLA clocks &amp; 72h Probation Veto</p>
              </div>
              <span className="px-2.5 py-0.5 rounded-full bg-emerald-100 text-[#059669] text-xs font-extrabold">
                {tickets.length} Visible
              </span>
            </div>

            <div className="p-4 space-y-3 max-h-[760px] overflow-y-auto">
              {tickets.length === 0 ? (
                <div className="text-xs text-slate-400 text-center py-8">
                  No tickets reported by you within 1 km of this location.
                </div>
              ) : (
                tickets.map((t) => {
                  const sla = formatSlaCountdown(t.sla_deadline);
                  return (
                    <article key={t.id} className="rounded-xl border border-slate-200 p-3.5 space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono-timer text-xs font-extrabold text-[#1E3A8A]">
                          {t.ticket_code} • {t.category}
                        </span>
                        <span className="px-2 py-0.5 rounded-full text-[10px] font-extrabold bg-slate-100 text-slate-800">
                          {t.status}
                        </span>
                      </div>
                      <p className="text-xs text-slate-600">{t.description}</p>

                      <div className="flex flex-wrap gap-1 text-[10px] font-bold">
                        <span className="px-2 py-0.5 rounded bg-sky-100 text-sky-900">
                          📍 {t.area_name || 'RR Nagar'}
                        </span>
                        <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-800">
                          🗳️ {t.vote_count ?? 1} Citizen Vote{(t.vote_count ?? 1) > 1 ? 's' : ''}
                        </span>
                        {t.high_priority_red && (
                          <span className="px-2 py-0.5 rounded bg-red-600 text-white">
                            🚩 RED PRIORITY ({t.vote_count} VOTES)
                          </span>
                        )}
                        {t.live_geo_exif_badge && (
                          <span className="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800">
                            LIVE GEO-CAMERA &amp; EXIF VERIFIED
                          </span>
                        )}
                        {t.under_contractor_warranty && (
                          <span className="px-2 py-0.5 rounded bg-amber-100 text-amber-900">
                            UNDER CONTRACTOR WARRANTY — ₹0 TAXPAYER COST
                          </span>
                        )}
                        {t.chronic_rework_flag && (
                          <span className="px-2 py-0.5 rounded bg-rose-100 text-rose-800">
                            CHRONIC REWORK DEFECT
                          </span>
                        )}
                      </div>

                      {!t.media_purged && (t.before_image_url || t.before_photo_url || t.after_media_url) && (
                        <div className={`grid ${t.after_media_url ? 'grid-cols-2' : 'grid-cols-1'} gap-2`}>
                          {(t.before_image_url || t.before_photo_url) && (
                            <div className="rounded-lg overflow-hidden border border-emerald-300">
                              <div className="bg-emerald-50 px-2 py-0.5 text-[9px] font-bold text-emerald-800">
                                SAFE COPY (REDACTED)
                              </div>
                              {t.media_type === 'video' &&
                              t.media_url &&
                              (t.media_url.endsWith('.mp4') || t.media_url.endsWith('.webm')) ? (
                                <video
                                  src={t.media_url}
                                  poster={t.before_image_url || t.before_photo_url}
                                  controls
                                  muted
                                  playsInline
                                  preload="metadata"
                                  className="w-full h-28 object-cover bg-black"
                                />
                              ) : (
                                <img
                                  src={t.before_image_url || t.before_photo_url}
                                  alt="Redacted Before"
                                  className="w-full h-24 object-cover"
                                />
                              )}
                            </div>
                          )}
                          {t.after_media_url && (
                            <div className="rounded-lg overflow-hidden border border-blue-300">
                              <div className="bg-blue-50 px-2 py-0.5 text-[9px] font-bold text-blue-800">AFTER PROOF</div>
                              <img src={t.after_media_url} alt="After Proof" className="w-full h-24 object-cover" />
                            </div>
                          )}
                        </div>
                      )}

                      <div className="pt-2 border-t border-slate-100 flex items-center justify-between text-[11px]">
                        <span className="text-slate-500">📍 {t.distance_meters}m away • Ward #{t.ward_number}</span>
                        {t.status === 'SOLVED' || t.status === 'RESOLVED' ? (
                          <span className="text-emerald-700 font-bold">Closed {formatShortDate(t.resolved_at)}</span>
                        ) : t.status === 'PROVISIONAL_FIX' ? (
                          <span className="text-blue-700 font-bold">⏳ {t.probation_hours_remaining}h probation</span>
                        ) : (
                          <span className={`font-mono-timer font-bold ${sla.breached ? 'text-rose-600' : 'text-slate-700'}`}>
                            SLA: {sla.text}
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() => onOpenAuditDrawer(t)}
                          className="text-[11px] font-bold text-[#0284C7] hover:underline"
                        >
                          🔍 1 km Risk &amp; SHA-256 Ledger
                        </button>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {!['PROVISIONAL_FIX', 'SOLVED', 'RESOLVED'].includes(t.status) && (
                            <button
                              type="button"
                              disabled={mediaBusyId === t.id}
                              onClick={() => setReplaceTargetTicket(t)}
                              className="px-2.5 py-1 rounded-lg bg-sky-50 hover:bg-sky-100 text-[#0284C7] border border-sky-200 text-[11px] font-bold"
                            >
                              🔄 Retake / Replace Live Capture
                            </button>
                          )}

                          {(t.status === 'SOLVED' || t.status === 'RESOLVED') && (
                            <button
                              type="button"
                              disabled={mediaBusyId === t.id}
                              onClick={() => handleDeleteFullTicket(t)}
                              className="px-3 py-1 rounded-full bg-white hover:bg-rose-50 text-rose-600 border border-rose-300 text-[11px] font-extrabold transition-colors"
                            >
                              🗑️ Delete
                            </button>
                          )}

                          {t.status === 'PROVISIONAL_FIX' && (
                            <button
                              type="button"
                              onClick={() => handleVetoReopen(t.id)}
                              className="px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-slate-950 text-[11px] font-extrabold"
                            >
                              🔄 Veto &amp; Re-Open (72h)
                            </button>
                          )}
                        </div>
                      </div>
                    </article>
                  );
                })
              )}
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
