import React, { useEffect, useRef, useState } from 'react';
import piexif from 'piexifjs';
import { apiRequest, formatIstParts, haversineMeters, RR_NAGAR_LAT, RR_NAGAR_LNG } from '../utils/geo';
import {
  applyDownscaleBlurRegion,
  detectLivePiiAndHazards,
  preloadLiveVisionModels,
} from '../utils/liveCanvasVision';

const GEOFENCE_MAX_METERS = 30.0;
const MIN_VIDEO_SEC = 3;
const MAX_VIDEO_SEC = 10;

function dataUrlToBlob(dataUrl) {
  const [header, b64] = dataUrl.split(',');
  const mime = (header.match(/:(.*?);/) || [])[1] || 'image/jpeg';
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return new Blob([bytes], { type: mime });
}

function getHudClockParts(date = new Date()) {
  const dateStr = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  }).format(date);
  const timeStr = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  }).format(date);
  return { dateStr, timeStr };
}

function drawRoundedRectPath(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

/**
 * 4-Layer Guaranteed HUD Canvas Renderer (works 100% natively in every browser):
 *  Layer 1 — Full Sharp Base Frame from live <video>
 *  Layer 2 — Selective Privacy Blur via 1/16th offscreen downscale-upscale (upper 45% horizon + COCO-SSD PII boxes)
 *  Layer 3 — Crisp #EF4444 Red Hazard Bounding Boxes + solid red 14px bold Inter label tabs
 *  Layer 4 — Single Top-Left Glass Metadata Card (rgba(15, 23, 42, 0.80))
 */
function renderHudFrameToCanvas(ctx, video, width, height, { coords, piiBoxes, hazardBoxes }) {
  const vw = video.videoWidth || width;
  const vh = video.videoHeight || height;

  // Layer 1 — Full Sharp Base Frame
  ctx.save();
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(video, 0, 0, width, height);

  // Layer 2 — Selective Privacy Blur (Upper 45% horizon + COCO-SSD lower-road vehicles/persons)
  const horizonDestH = Math.round(height * 0.45);
  const horizonSrcH = Math.round(vh * 0.45);
  applyDownscaleBlurRegion(ctx, video, 0, 0, width, horizonDestH, 0, 0, vw, horizonSrcH);

  for (const box of piiBoxes || []) {
    if (box.w <= 6 || box.h <= 6) continue;
    // Skip boxes completely inside already-blurred upper 45% horizon
    if (box.y + box.h <= horizonDestH) continue;
    const clippedY = Math.max(horizonDestH, box.y);
    const clippedH = box.y + box.h - clippedY;
    if (clippedH <= 4) continue;
    const sx = (box.x / width) * vw;
    const sy = (clippedY / height) * vh;
    const sw = (box.w / width) * vw;
    const sh = (clippedH / height) * vh;
    applyDownscaleBlurRegion(ctx, video, box.x, clippedY, box.w, clippedH, sx, sy, sw, sh);
  }

  // Layer 3 — Red Hazard Bounding Boxes (#EF4444, lineWidth=3) & 14px Bold Inter Label Tabs
  for (const hb of hazardBoxes || []) {
    ctx.save();
    ctx.strokeStyle = '#EF4444';
    ctx.lineWidth = 3;
    ctx.strokeRect(hb.x, hb.y, hb.w, hb.h);

    const tagText = `${hb.label} ${Number(hb.confidence || 0.91).toFixed(2)}`;
    ctx.font = '700 14px Inter, sans-serif';
    const textW = ctx.measureText(tagText).width;
    const tabW = Math.ceil(textW + 16);
    const tabH = 24;
    const tabX = hb.x;
    const tabY = hb.y >= tabH + 2 ? hb.y - tabH : hb.y;

    ctx.fillStyle = '#EF4444';
    drawRoundedRectPath(ctx, tabX, tabY, tabW, tabH, 4);
    ctx.fill();

    ctx.fillStyle = '#FFFFFF';
    ctx.textBaseline = 'middle';
    ctx.fillText(tagText, tabX + 8, tabY + tabH / 2);
    ctx.restore();
  }

  // Layer 4 — Single Top-Left Metadata Glass Card (Burned into Canvas)
  const { dateStr, timeStr } = getHudClockParts();
  const latStr = coords ? Math.abs(coords.lat).toFixed(4) : '--.----';
  const lngStr = coords ? Math.abs(coords.lng).toFixed(4) : '--.----';
  const latHem = !coords || coords.lat >= 0 ? 'N' : 'S';
  const lngHem = !coords || coords.lng >= 0 ? 'E' : 'W';

  const cardX = 20;
  const cardY = 20;
  const cardW = Math.min(310, width - 40);
  const cardH = 96;

  ctx.save();
  drawRoundedRectPath(ctx, cardX, cardY, cardW, cardH, 12);
  ctx.fillStyle = 'rgba(15, 23, 42, 0.80)';
  ctx.fill();
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.16)';
  ctx.lineWidth = 1;
  ctx.stroke();

  ctx.font = '600 13px Inter, sans-serif';
  ctx.fillStyle = '#FFFFFF';
  ctx.textBaseline = 'top';
  ctx.fillText(`📍 Location: ${latStr}° ${latHem}, ${lngStr}° ${lngHem}`, cardX + 14, cardY + 14, cardW - 28);
  ctx.fillStyle = '#E2E8F0';
  ctx.fillText(`📅 Date: ${dateStr}`, cardX + 14, cardY + 40, cardW - 28);
  ctx.fillText(`🕒 Time: ${timeStr}`, cardX + 14, cardY + 66, cardW - 28);
  ctx.restore();

  ctx.restore();
}

export default function GeoCameraCapture({
  mode = 'CITIZEN_REPORT',
  category = 'Roads',
  targetLat = null,
  targetLng = null,
  onCapture,
  onClose,
}) {
  const isClosure = mode === 'AUTHORITY_CLOSURE';
  const role = isClosure ? 'OFFICER' : 'CITIZEN';

  const videoRef = useRef(null);
  const hudCanvasRef = useRef(null);
  const streamRef = useRef(null);
  const recorderRef = useRef(null);
  const chunksRef = useRef([]);
  const recordTimerRef = useRef(null);
  const posterRef = useRef('');
  const rafRef = useRef(null);
  const detTimerRef = useRef(null);
  const detBusyRef = useRef(false);

  const [cameraReady, setCameraReady] = useState(false);
  const [cameraError, setCameraError] = useState('');
  const [liveCoords, setLiveCoords] = useState(null);
  const [indoorDemoLock, setIndoorDemoLock] = useState(false);
  const [jurisdiction, setJurisdiction] = useState(null);
  const [nonceInfo, setNonceInfo] = useState({ nonce: '', ttlLeft: 120 });

  const [recording, setRecording] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [photoCapturedBadge, setPhotoCapturedBadge] = useState(false);
  const [busy, setBusy] = useState(false);
  const [capturedPreview, setCapturedPreview] = useState(null);
  const [streamVersion, setStreamVersion] = useState(0);

  const activeCoords = indoorDemoLock
    ? {
        lat: isClosure && targetLat !== null ? targetLat : RR_NAGAR_LAT,
        lng: isClosure && targetLng !== null ? targetLng : RR_NAGAR_LNG,
        accuracy: 5,
      }
    : liveCoords;

  const visionStateRef = useRef({
    coords: activeCoords,
    category,
    piiBoxes: [],
    hazardBoxes: [],
  });
  visionStateRef.current.coords = activeCoords;
  visionStateRef.current.category = category;

  const distanceMeters =
    isClosure && activeCoords && targetLat !== null && targetLng !== null
      ? haversineMeters(activeCoords.lat, activeCoords.lng, targetLat, targetLng)
      : null;

  const withinGeofence =
    !isClosure ||
    indoorDemoLock ||
    (distanceMeters !== null && distanceMeters <= GEOFENCE_MAX_METERS);

  const stopHardware = () => {
    if (rafRef.current) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    if (detTimerRef.current) {
      clearInterval(detTimerRef.current);
      detTimerRef.current = null;
    }
    if (recordTimerRef.current) clearInterval(recordTimerRef.current);
    if (recorderRef.current && recorderRef.current.state === 'recording') {
      try {
        recorderRef.current.stop();
      } catch {
        // ignore
      }
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
  };

  // Preload optional CDN COCO-SSD safely + acquire nonce + live getUserMedia stream + GPS lock
  useEffect(() => {
    let mounted = true;
    let watchId = null;

    preloadLiveVisionModels().catch(() => null);
    setCameraReady(false);
    setCameraError('');
    setPhotoCapturedBadge(false);
    visionStateRef.current.piiBoxes = [];
    visionStateRef.current.hazardBoxes = [];

    apiRequest(`/api/capture-session?role=${role}`)
      .then((res) => {
        if (mounted) {
          setNonceInfo({ nonce: res.capture_nonce, ttlLeft: res.ttl_seconds || 120 });
        }
      })
      .catch((err) => {
        if (mounted) setCameraError(`Session nonce error: ${err.message}`);
      });

    const ttlId = setInterval(() => {
      setNonceInfo((prev) => ({ ...prev, ttlLeft: Math.max(0, prev.ttlLeft - 1) }));
    }, 1000);

    if (navigator.mediaDevices?.getUserMedia) {
      navigator.mediaDevices
        .getUserMedia({
          video: { facingMode: 'environment', width: { ideal: 640 }, height: { ideal: 480 } },
          audio: false,
        })
        .then((stream) => {
          if (!mounted) {
            stream.getTracks().forEach((t) => t.stop());
            return;
          }
          streamRef.current = stream;
          const videoEl = videoRef.current;
          if (videoEl) {
            videoEl.srcObject = stream;
            const markReady = () => {
              if (!mounted) return;
              videoEl.play?.().catch(() => {});
              setCameraReady(true);
            };
            videoEl.onloadedmetadata = markReady;
            if (videoEl.readyState >= 1) markReady();
          }
        })
        .catch((err) => {
          if (mounted) setCameraError(`Live camera permission required (${err.message || err.name})`);
        });
    } else {
      setCameraError('navigator.mediaDevices.getUserMedia unavailable on this browser origin.');
    }

    if (navigator.geolocation) {
      watchId = navigator.geolocation.watchPosition(
        (pos) => {
          if (mounted) {
            setLiveCoords({
              lat: pos.coords.latitude,
              lng: pos.coords.longitude,
              accuracy: Math.round(pos.coords.accuracy || 0),
            });
          }
        },
        () => {},
        { enableHighAccuracy: true, maximumAge: 5000 }
      );
    }

    return () => {
      mounted = false;
      clearInterval(ttlId);
      if (watchId !== null && navigator.geolocation) {
        navigator.geolocation.clearWatch(watchId);
      }
      stopHardware();
    };
  }, [role, streamVersion]);

  // Guaranteed self-contained requestAnimationFrame renderHudFrame() loop on #hud-canvas
  useEffect(() => {
    if (!cameraReady || capturedPreview) return undefined;
    let active = true;

    const renderHudFrame = () => {
      if (!active) return;
      const video = videoRef.current;
      const canvas = hudCanvasRef.current;
      if (video && canvas && video.readyState >= 2) {
        const w = video.videoWidth || 640;
        const h = video.videoHeight || 480;
        if (canvas.width !== w) canvas.width = w;
        if (canvas.height !== h) canvas.height = h;
        const ctx = canvas.getContext('2d');
        if (ctx) {
          renderHudFrameToCanvas(ctx, video, w, h, visionStateRef.current);
        }
      }
      rafRef.current = requestAnimationFrame(renderHudFrame);
    };
    rafRef.current = requestAnimationFrame(renderHudFrame);

    detTimerRef.current = setInterval(async () => {
      if (!active || detBusyRef.current) return;
      const video = videoRef.current;
      const canvas = hudCanvasRef.current;
      if (!video || !canvas || video.readyState < 2) return;
      detBusyRef.current = true;
      try {
        const w = canvas.width || video.videoWidth || 640;
        const h = canvas.height || video.videoHeight || 480;
        const { piiBoxes, hazardBoxes } = await detectLivePiiAndHazards(
          video,
          w,
          h,
          visionStateRef.current.category
        );
        if (active) {
          visionStateRef.current.piiBoxes = piiBoxes;
          visionStateRef.current.hazardBoxes = hazardBoxes;
        }
      } finally {
        detBusyRef.current = false;
      }
    }, 120);

    return () => {
      active = false;
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      if (detTimerRef.current) {
        clearInterval(detTimerRef.current);
        detTimerRef.current = null;
      }
    };
  }, [cameraReady, capturedPreview]);

  // Fetch GBA Ward & Corporation whenever coordinates change
  useEffect(() => {
    if (!activeCoords) return;
    let active = true;
    const params = new URLSearchParams({
      lat: String(activeCoords.lat),
      lng: String(activeCoords.lng),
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
  }, [activeCoords?.lat?.toFixed(4), activeCoords?.lng?.toFixed(4), category]);

  const handleClose = () => {
    if (capturedPreview?.mediaType === 'video' && capturedPreview?.previewUrl?.startsWith('blob:')) {
      try {
        URL.revokeObjectURL(capturedPreview.previewUrl);
      } catch {
        // ignore
      }
    }
    stopHardware();
    onClose?.();
  };

  const capturePosterFromHud = () => {
    try {
      const canvas = hudCanvasRef.current;
      if (canvas && canvas.width > 0 && canvas.height > 0) {
        return canvas.toDataURL('image/jpeg', 0.92);
      }
      return '';
    } catch {
      return '';
    }
  };

  // Capture frozen composited #hud-canvas photo directly via toDataURL('image/jpeg', 0.92) + EXIF GPS
  const captureLivePhoto = () => {
    if (!activeCoords || !nonceInfo.nonce || !videoRef.current || !hudCanvasRef.current || recording) return;
    setBusy(true);
    setPhotoCapturedBadge(true);

    const video = videoRef.current;
    const canvas = hudCanvasRef.current;
    const width = canvas.width || video.videoWidth || 640;
    const height = canvas.height || video.videoHeight || 480;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      renderHudFrameToCanvas(ctx, video, width, height, visionStateRef.current);
    }

    const ist = formatIstParts();
    let dataUrl = canvas.toDataURL('image/jpeg', 0.92);

    const gpsIfd = {
      [piexif.GPSIFD.GPSLatitudeRef]: activeCoords.lat >= 0 ? 'N' : 'S',
      [piexif.GPSIFD.GPSLatitude]: piexif.GPSHelper.degToDmsRational(Math.abs(activeCoords.lat)),
      [piexif.GPSIFD.GPSLongitudeRef]: activeCoords.lng >= 0 ? 'E' : 'W',
      [piexif.GPSIFD.GPSLongitude]: piexif.GPSHelper.degToDmsRational(Math.abs(activeCoords.lng)),
      [piexif.GPSIFD.GPSDateStamp]: ist.exifDate,
    };
    const exifIfd = {
      [piexif.ExifIFD.DateTimeOriginal]: ist.exifDateTime,
      [piexif.ExifIFD.DateTimeDigitized]: ist.exifDateTime,
    };
    const exifBytes = piexif.dump({ Exif: exifIfd, GPS: gpsIfd });
    dataUrl = piexif.insert(exifBytes, dataUrl);

    const blob = dataUrlToBlob(dataUrl);
    const file = new File([blob], `civicpulse_${nonceInfo.nonce}.jpg`, { type: 'image/jpeg' });

    const payload = {
      file,
      previewUrl: dataUrl,
      mediaType: 'image',
      lat: Number(activeCoords.lat.toFixed(6)),
      lng: Number(activeCoords.lng.toFixed(6)),
      accuracy: activeCoords.accuracy,
      capturedAt: ist.display,
      captureMode: 'LIVE_CAMERA',
      captureNonce: nonceInfo.nonce,
      jurisdiction,
    };

    stopHardware();
    setBusy(false);
    setCapturedPreview(payload);
  };

  // Record 10s video directly from #hud-canvas.captureStream(30)
  const startVideoRecording = () => {
    if (!hudCanvasRef.current || !streamRef.current || !activeCoords || !nonceInfo.nonce) return;
    chunksRef.current = [];
    posterRef.current = capturePosterFromHud();
    setRecordSeconds(0);
    setRecording(true);

    const canvasStream =
      typeof hudCanvasRef.current.captureStream === 'function'
        ? hudCanvasRef.current.captureStream(30)
        : streamRef.current;

    const codecPriority = [
      'video/webm;codecs=vp8,opus',
      'video/webm;codecs=vp8',
      'video/webm',
      'video/mp4',
    ];
    let selectedMime = '';
    if (typeof MediaRecorder !== 'undefined' && typeof MediaRecorder.isTypeSupported === 'function') {
      for (const candidate of codecPriority) {
        if (MediaRecorder.isTypeSupported(candidate)) {
          selectedMime = candidate;
          break;
        }
      }
    }

    const recorderOpts = selectedMime
      ? { mimeType: selectedMime, videoBitsPerSecond: 750000 }
      : { videoBitsPerSecond: 750000 };
    const recorder = new MediaRecorder(canvasStream, recorderOpts);
    recorderRef.current = recorder;

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
    };

    recorder.onstop = () => {
      if (recordTimerRef.current) clearInterval(recordTimerRef.current);
      const actualMime = recorder.mimeType || selectedMime || 'video/webm';
      const baseMime = actualMime.split(';')[0] || 'video/webm';
      const ext = baseMime.includes('mp4') ? 'mp4' : 'webm';
      const blob = new Blob(chunksRef.current, { type: actualMime });
      const previewUrl = URL.createObjectURL(blob);
      const posterUrl = capturePosterFromHud() || posterRef.current || '';
      const file = new File([blob], `civicpulse_${nonceInfo.nonce}.${ext}`, { type: baseMime });
      const ist = formatIstParts();

      const payload = {
        file,
        previewUrl,
        posterUrl,
        mediaType: 'video',
        lat: Number(activeCoords.lat.toFixed(6)),
        lng: Number(activeCoords.lng.toFixed(6)),
        accuracy: activeCoords.accuracy,
        capturedAt: ist.display,
        captureMode: 'LIVE_VIDEO',
        captureNonce: nonceInfo.nonce,
        jurisdiction,
      };
      if (canvasStream !== streamRef.current) {
        canvasStream.getTracks().forEach((t) => t.stop());
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
      }
      if (rafRef.current) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      if (detTimerRef.current) {
        clearInterval(detTimerRef.current);
        detTimerRef.current = null;
      }
      recorderRef.current = null;
      setRecording(false);
      setCapturedPreview(payload);
    };

    recorder.start(250);
    let elapsed = 0;
    recordTimerRef.current = setInterval(() => {
      elapsed += 1;
      setRecordSeconds(elapsed);
      if (elapsed >= MAX_VIDEO_SEC && recorder.state === 'recording') {
        posterRef.current = capturePosterFromHud() || posterRef.current;
        recorder.stop();
      }
    }, 1000);
  };

  const stopVideoRecording = () => {
    if (recordSeconds < MIN_VIDEO_SEC) return;
    if (recorderRef.current && recorderRef.current.state === 'recording') {
      posterRef.current = capturePosterFromHud() || posterRef.current;
      recorderRef.current.stop();
    }
  };

  const handleRetakeDiscard = () => {
    if (capturedPreview?.mediaType === 'video' && capturedPreview?.previewUrl?.startsWith('blob:')) {
      try {
        URL.revokeObjectURL(capturedPreview.previewUrl);
      } catch {
        // ignore
      }
    }
    setCapturedPreview(null);
    setRecordSeconds(0);
    setPhotoCapturedBadge(false);
    setBusy(false);
    setStreamVersion((v) => v + 1);
  };

  const handleConfirmUseCapture = () => {
    if (!capturedPreview) return;
    stopHardware();
    onCapture(capturedPreview);
  };

  const canUseShutter =
    !capturedPreview &&
    cameraReady &&
    Boolean(activeCoords) &&
    Boolean(nonceInfo.nonce) &&
    nonceInfo.ttlLeft > 0 &&
    withinGeofence &&
    !busy;

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/90 backdrop-blur-sm flex items-center justify-center p-2 sm:p-4">
      <div className="bg-slate-950 text-white rounded-2xl border border-slate-700 shadow-2xl max-w-3xl w-full overflow-hidden flex flex-col">
        {/* Minimal Top Header Bar */}
        <div className="px-4 py-2.5 bg-[#1E3A8A] border-b border-blue-800 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="w-2.5 h-2.5 rounded-full bg-red-500 animate-pulse" />
            <span className="text-xs sm:text-sm font-extrabold tracking-wide">
              {isClosure ? 'AUTHORITY CLOSURE PROOF' : 'CITIZEN LIVE GEO-CAMERA'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded bg-blue-950/70 border border-blue-700 font-mono-timer text-[11px] text-amber-300">
              {nonceInfo.nonce || '...'} ({nonceInfo.ttlLeft}s)
            </span>
            <button
              type="button"
              onClick={handleClose}
              className="px-2.5 py-1 rounded-lg bg-blue-950/70 hover:bg-red-600 text-xs font-bold"
            >
              ✕ Close
            </button>
          </div>
        </div>

        {/* Full-Bleed Unobstructed #camera-stage (16:9 / min-h-[480px], zero stencils/SVGs) */}
        <div id="camera-stage" className="aspect-video w-full">
          <video id="raw-camera" ref={videoRef} autoPlay playsInline muted />

          {capturedPreview ? (
            <>
              {capturedPreview.mediaType === 'video' ? (
                <video
                  key={capturedPreview.previewUrl}
                  src={capturedPreview.previewUrl}
                  poster={capturedPreview.posterUrl}
                  controls
                  autoPlay
                  loop
                  muted
                  playsInline
                  onLoadedMetadata={(e) => {
                    try {
                      e.currentTarget.currentTime = 0.1;
                    } catch {
                      // ignore seek error on live stream blobs
                    }
                  }}
                  className="w-full h-full object-cover bg-black"
                />
              ) : (
                <img
                  src={capturedPreview.previewUrl}
                  alt="Captured Geo Preview"
                  className="w-full h-full object-cover bg-black"
                />
              )}

              {/* Keep Frozen Captured Pill Feedback Visible */}
              {capturedPreview.mediaType === 'image' && (
                <div className="pointer-events-none absolute inset-x-4 bottom-4 flex items-center justify-between gap-2">
                  <div
                    style={{ backgroundColor: 'rgba(15, 23, 42, 0.85)', backdropFilter: 'blur(8px)' }}
                    className="px-4 py-2 rounded-full border border-emerald-400/60 text-white text-xs font-extrabold shadow-lg"
                  >
                    📷 Captured Image ✅
                  </div>
                </div>
              )}
            </>
          ) : (
            <>
              <canvas id="hud-canvas" ref={hudCanvasRef} />

              {(!cameraReady || cameraError) && (
                <div className="absolute inset-0 flex flex-col items-center justify-center text-center p-6 bg-slate-900/95">
                  <div className="text-3xl mb-2">📷</div>
                  <div className="text-sm font-bold text-amber-300">
                    {cameraError || 'Requesting live camera stream...'}
                  </div>
                  <p className="text-xs text-slate-300 mt-1 max-w-md">
                    CivicPulse strictly enforces live camera capture (`getUserMedia`) on localhost or HTTPS. Gallery uploads are disabled.
                  </p>
                </div>
              )}

              {/* Authority Geofence Distance Badge (Closure Mode Only) */}
              {isClosure && (
                <div
                  className={`absolute top-3 right-3 px-3 py-1.5 rounded-lg text-xs font-extrabold shadow-md border ${
                    distanceMeters !== null && (distanceMeters <= GEOFENCE_MAX_METERS || indoorDemoLock)
                      ? 'bg-emerald-600/90 border-emerald-300 text-white'
                      : 'bg-red-600/90 border-red-300 text-white'
                  }`}
                >
                  {distanceMeters !== null ? `Distance: ${distanceMeters.toFixed(1)}m` : 'Acquiring GPS...'}
                </div>
              )}

              {/* Floating Bottom Controls over #camera-stage Corners */}
              <div className="pointer-events-none absolute inset-x-4 bottom-4 flex flex-wrap items-center justify-between gap-2">
                <button
                  type="button"
                  disabled={!canUseShutter || recording}
                  onClick={captureLivePhoto}
                  style={{ backgroundColor: 'rgba(15, 23, 42, 0.82)', backdropFilter: 'blur(8px)' }}
                  className="pointer-events-auto px-4 py-2 rounded-full border border-white/25 hover:border-emerald-400 disabled:opacity-50 text-white text-xs font-extrabold flex items-center gap-1.5 shadow-lg transition-all"
                >
                  <span>{photoCapturedBadge ? '📷 Captured Image ✅' : '📷 Capture Image'}</span>
                </button>

                {!recording ? (
                  <button
                    type="button"
                    disabled={!canUseShutter}
                    onClick={startVideoRecording}
                    style={{ backgroundColor: 'rgba(15, 23, 42, 0.82)', backdropFilter: 'blur(8px)' }}
                    className="pointer-events-auto px-4 py-2 rounded-full border border-white/25 hover:border-red-400 disabled:opacity-50 text-white text-xs font-extrabold flex items-center gap-2 shadow-lg transition-all"
                  >
                    <span>▶️ Video Recording 🔴</span>
                    <span className="font-mono-timer">00:00 / 00:10</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={recordSeconds < MIN_VIDEO_SEC}
                    onClick={stopVideoRecording}
                    className="pointer-events-auto px-4 py-2 rounded-full bg-red-600/95 hover:bg-red-500 border border-red-300/60 text-white text-xs font-extrabold flex items-center gap-2 shadow-lg transition-all"
                  >
                    <span className="w-2.5 h-2.5 rounded-full bg-white animate-ping" />
                    <span>{recordSeconds < MIN_VIDEO_SEC ? 'Recording 🔴' : '⏹️ Stop Video'}</span>
                    <span className="font-mono-timer">
                      00:{String(recordSeconds).padStart(2, '0')} / 00:10
                    </span>
                  </button>
                )}
              </div>
            </>
          )}
        </div>

        {/* Bottom Utility Row (Indoor Stage Lock & Review Confirmation) */}
        <div className="px-4 py-2.5 bg-slate-900 border-t border-slate-800">
          {!capturedPreview ? (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <label className="inline-flex items-center gap-2 cursor-pointer text-slate-300 hover:text-white select-none">
                <input
                  type="checkbox"
                  checked={indoorDemoLock}
                  onChange={(e) => setIndoorDemoLock(e.target.checked)}
                  className="w-3.5 h-3.5 accent-amber-400 rounded cursor-pointer"
                />
                <span>Indoor Stage GPS Lock (RR Nagar Test Coordinates)</span>
              </label>

              <div className="flex items-center gap-2.5">
                <span className="text-[11px] font-semibold text-amber-300">
                  {!activeCoords
                    ? 'Waiting for GPS lock...'
                    : !withinGeofence
                    ? `Outside 30m geofence (${distanceMeters?.toFixed(1)}m)`
                    : !cameraReady
                    ? 'Waiting for live camera...'
                    : jurisdiction
                    ? `Ward #${jurisdiction.ward_number || '--'} ${jurisdiction.ward_name}`
                    : 'Live HUD Armed'}
                </span>
                <button
                  type="button"
                  onClick={handleClose}
                  className="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-bold"
                >
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2.5">
              <div className="text-xs text-slate-300">
                <span className="font-mono-timer text-emerald-300 font-bold">
                  {capturedPreview.lat.toFixed(6)}, {capturedPreview.lng.toFixed(6)}
                </span>{' '}
                • {capturedPreview.mediaType === 'video' ? '10s HUD Video' : 'Geo-HUD Photo'} • Nonce {capturedPreview.captureNonce}
              </div>
              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={handleRetakeDiscard}
                  className="px-4 py-2 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-extrabold shadow-md"
                >
                  🗑️ Delete / Retake Capture
                </button>
                <button
                  type="button"
                  onClick={handleConfirmUseCapture}
                  className="px-5 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-extrabold shadow-lg"
                >
                  ✅ Use This Capture
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
