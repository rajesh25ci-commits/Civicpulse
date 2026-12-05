import React, { useEffect, useRef, useState } from 'react';
import piexif from 'piexifjs';
import { apiRequest, formatIstParts, haversineMeters, RR_NAGAR_LAT, RR_NAGAR_LNG } from '../utils/geo';

const GEOFENCE_MAX_METERS = 30.0;
const MIN_VIDEO_SEC = 5;
const MAX_VIDEO_SEC = 10;

function dataUrlToBlob(dataUrl) {
  const [header, b64] = dataUrl.split(',');
  const mime = (header.match(/:(.*?);/) || [])[1] || 'image/jpeg';
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return new Blob([bytes], { type: mime });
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
  const streamRef = useRef(null);
  const recorderRef = useRef(null);
  const chunksRef = useRef([]);
  const recordTimerRef = useRef(null);
  const posterRef = useRef('');

  const [captureKind, setCaptureKind] = useState('photo'); // 'photo' | 'video'
  const [cameraReady, setCameraReady] = useState(false);
  const [cameraError, setCameraError] = useState('');
  const [liveCoords, setLiveCoords] = useState(null);
  const [indoorDemoLock, setIndoorDemoLock] = useState(false);
  const [istTime, setIstTime] = useState(formatIstParts().display);
  const [jurisdiction, setJurisdiction] = useState(null);
  const [nonceInfo, setNonceInfo] = useState({ nonce: '', ttlLeft: 120 });

  // Video recording states & post-capture review
  const [recording, setRecording] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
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

  const distanceMeters =
    isClosure && activeCoords && targetLat !== null && targetLng !== null
      ? haversineMeters(activeCoords.lat, activeCoords.lng, targetLat, targetLng)
      : null;

  const withinGeofence =
    !isClosure ||
    indoorDemoLock ||
    (distanceMeters !== null && distanceMeters <= GEOFENCE_MAX_METERS);

  // Stop all hardware tracks cleanly
  const stopHardware = () => {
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

  // Issue single-use 120s cryptographic capture_nonce + start camera + GPS watch + IST clock
  useEffect(() => {
    let mounted = true;
    let watchId = null;

    setCameraReady(false);
    setCameraError('');
    apiRequest(`/api/capture-session?role=${role}`)
      .then((res) => {
        if (mounted) {
          setNonceInfo({ nonce: res.capture_nonce, ttlLeft: res.ttl_seconds || 120 });
        }
      })
      .catch((err) => {
        if (mounted) setCameraError(`Session nonce error: ${err.message}`);
      });

    const clockId = setInterval(() => {
      setIstTime(formatIstParts().display);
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
          if (videoRef.current) {
            videoRef.current.srcObject = stream;
            videoRef.current.onloadedmetadata = () => {
              if (mounted) setCameraReady(true);
            };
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
      clearInterval(clockId);
      if (watchId !== null && navigator.geolocation) {
        navigator.geolocation.clearWatch(watchId);
      }
      stopHardware();
    };
  }, [role, streamVersion]);

  // Fetch GBA Ward & Corporation whenever coordinates lock/change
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

  const capturePosterFrame = () => {
    try {
      const video = videoRef.current;
      if (!video || !video.videoWidth || !video.videoHeight) return '';
      const canvas = document.createElement('canvas');
      canvas.width = video.videoWidth || 640;
      canvas.height = video.videoHeight || 480;
      const ctx = canvas.getContext('2d');
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      return canvas.toDataURL('image/jpeg', 0.85);
    } catch {
      return '';
    }
  };

  // Capture Live Geo-Tagged Photo -> Canvas Telemetry Stamp -> piexifjs Binary EXIF GPS -> File
  const captureLivePhoto = () => {
    if (!activeCoords || !nonceInfo.nonce || !videoRef.current) return;
    setBusy(true);

    const video = videoRef.current;
    const width = video.videoWidth || 640;
    const height = video.videoHeight || 480;

    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, width, height);

    const ist = formatIstParts();
    const wardLabel = jurisdiction?.ward_name
      ? `Ward #${jurisdiction.ward_number || ''} ${jurisdiction.ward_name}`
      : 'Bengaluru GBA';

    // Bottom HUD telemetry stamp bar
    const barH = Math.max(46, Math.round(height * 0.11));
    ctx.fillStyle = 'rgba(15, 23, 42, 0.90)';
    ctx.fillRect(0, height - barH, width, barH);
    ctx.fillStyle = '#F59E0B';
    ctx.fillRect(0, height - barH, width, 3);
    ctx.font = `bold ${Math.max(11, Math.round(width * 0.017))}px monospace`;
    ctx.fillStyle = '#F8FAFC';
    ctx.textBaseline = 'middle';
    const stamp = `CivicPulse Live Capture | ${activeCoords.lat.toFixed(6)}, ${activeCoords.lng.toFixed(
      6
    )} | ${wardLabel} | ${ist.display} | ${nonceInfo.nonce}`;
    ctx.fillText(stamp, 12, height - barH / 2, width - 24);

    let dataUrl = canvas.toDataURL('image/jpeg', 0.92);

    // Inject binary EXIF GPS tags via piexifjs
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

  // Start Live 5-10s Situation Video via MediaRecorder
  const startVideoRecording = () => {
    if (!streamRef.current || !activeCoords || !nonceInfo.nonce) return;
    chunksRef.current = [];
    posterRef.current = capturePosterFrame();
    setRecordSeconds(0);
    setRecording(true);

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
      ? { mimeType: selectedMime, videoBitsPerSecond: 450000 }
      : { videoBitsPerSecond: 450000 };
    const recorder = new MediaRecorder(streamRef.current, recorderOpts);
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
      const posterUrl = capturePosterFrame() || posterRef.current || '';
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
      // Stop camera tracks ONLY inside onstop AFTER assembling Blob & previewUrl
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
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
        posterRef.current = capturePosterFrame() || posterRef.current;
        recorder.stop();
      }
    }, 1000);
  };

  const stopVideoRecording = () => {
    if (recordSeconds < MIN_VIDEO_SEC) return;
    if (recorderRef.current && recorderRef.current.state === 'recording') {
      posterRef.current = capturePosterFrame() || posterRef.current;
      // Do NOT stop stream tracks here; onstop handles shutdown after assembling Blob + URL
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
    <div className="fixed inset-0 z-50 bg-slate-950/85 backdrop-blur-sm flex items-center justify-center p-3 sm:p-5">
      <div className="bg-slate-900 text-white rounded-2xl border border-slate-700 shadow-2xl max-w-2xl w-full overflow-hidden flex flex-col">
        {/* Header */}
        <div className="px-4 py-3 bg-[#1E3A8A] border-b border-blue-800 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <span className="w-2.5 h-2.5 rounded-full bg-red-500 animate-pulse" />
            <span className="text-xs sm:text-sm font-extrabold tracking-wide">
              {isClosure ? 'AUTHORITY CLOSURE PROOF (30m GEOFENCE)' : 'CITIZEN LIVE GEO-CAMERA'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded bg-blue-950/70 border border-blue-700 font-mono-timer text-[11px] text-amber-300">
              Nonce: {nonceInfo.nonce || '...'} ({nonceInfo.ttlLeft}s)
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

        {/* Mode Switcher: Live Photo vs 5-10s Situation Video */}
        {!capturedPreview && (
          <div className="px-4 py-2 bg-slate-800/80 border-b border-slate-700 flex items-center justify-between gap-2">
            <div className="inline-flex p-1 rounded-lg bg-slate-900 border border-slate-700 gap-1">
              <button
                type="button"
                disabled={recording}
                onClick={() => setCaptureKind('photo')}
                className={`px-3 py-1 rounded-md text-xs font-bold ${
                  captureKind === 'photo' ? 'bg-[#1E3A8A] text-white' : 'text-slate-300 hover:text-white'
                }`}
              >
                📸 Live Geo-Photo (EXIF)
              </button>
              <button
                type="button"
                disabled={recording}
                onClick={() => setCaptureKind('video')}
                className={`px-3 py-1 rounded-md text-xs font-bold ${
                  captureKind === 'video' ? 'bg-amber-500 text-slate-950' : 'text-slate-300 hover:text-white'
                }`}
              >
                🎥 5–10s Situation Video
              </button>
            </div>
            <span className="text-[11px] text-slate-300 hidden sm:inline">Zero Gallery Uploads • Anti-Spoofing Active</span>
          </div>
        )}

        {/* Viewfinder / Post-Capture Review + Telemetry HUD */}
        <div className="relative bg-black aspect-video w-full overflow-hidden flex items-center justify-center">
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
                  className="w-full h-full object-contain bg-black"
                />
              ) : (
                <img src={capturedPreview.previewUrl} alt="Captured Geo Preview" className="w-full h-full object-contain bg-black" />
              )}
              <div className="absolute top-3 left-3 px-3 py-1 rounded-full bg-emerald-600/95 text-white text-xs font-extrabold shadow">
                ✓ Capture Ready • Review Before Use
              </div>
            </>
          ) : (
            <>
              <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-cover" />

              {(!cameraReady || cameraError) && (
                <div className="absolute inset-0 flex flex-col items-center justify-center text-center p-6 bg-slate-900/95">
                  <div className="text-3xl mb-2">📷</div>
                  <div className="text-sm font-bold text-amber-300">
                    {cameraError || 'Requesting live camera stream...'}
                  </div>
                  <p className="text-xs text-slate-300 mt-1 max-w-md">
                    CivicPulse strictly enforces live camera capture (`getUserMedia`) on localhost or HTTPS.
                  </p>
                </div>
              )}

              {/* Top-Right IST Timestamp */}
              <div className="absolute top-3 right-3 px-2.5 py-1 rounded-lg bg-slate-950/80 border border-slate-700 text-[11px] font-mono-timer font-bold text-amber-300">
                {istTime}
              </div>

              {/* Authority Distance Meter */}
              {isClosure && (
                <div
                  className={`absolute top-3 left-3 px-3 py-1.5 rounded-lg text-xs font-extrabold shadow-md border ${
                    distanceMeters !== null && (distanceMeters <= GEOFENCE_MAX_METERS || indoorDemoLock)
                      ? 'bg-emerald-600/90 border-emerald-300 text-white'
                      : 'bg-red-600/90 border-red-300 text-white'
                  }`}
                >
                  {distanceMeters !== null
                    ? `Distance to Incident: ${distanceMeters.toFixed(1)} meters`
                    : 'Distance to Incident: Acquiring GPS...'}
                </div>
              )}

              {/* Video Recording Indicator */}
              {recording && (
                <div className="absolute top-12 left-3 px-3 py-1 rounded-full bg-red-600 text-white text-xs font-extrabold flex items-center gap-2 shadow">
                  <span className="w-2 h-2 rounded-full bg-white animate-ping" />
                  <span>REC {String(recordSeconds).padStart(2, '0')}s / {MAX_VIDEO_SEC}s (min 5s)</span>
                </div>
              )}

              {/* Bottom HUD Overlay */}
              <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-slate-950/95 via-slate-950/80 to-transparent px-4 pt-6 pb-3 text-xs space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono-timer font-bold text-emerald-300">
                    {activeCoords
                      ? `${activeCoords.lat.toFixed(6)}, ${activeCoords.lng.toFixed(6)}${indoorDemoLock ? ' (STAGE LOCK)' : ''}`
                      : 'Waiting for High-Accuracy GPS...'}
                  </span>
                  <span className="font-mono-timer text-[11px] text-slate-300">
                    Accuracy: {activeCoords ? `±${activeCoords.accuracy} m` : '--'}
                  </span>
                </div>
                <div className="text-[11px] font-semibold text-blue-200 truncate">
                  {jurisdiction
                    ? `${jurisdiction.gba_corporation} • Ward #${jurisdiction.ward_number || '--'} ${jurisdiction.ward_name}`
                    : 'Resolving GBA 369-Ward Jurisdiction...'}
                </div>
              </div>
            </>
          )}
        </div>

        {/* Footer Controls & Discreet Stage Demo Helper */}
        <div className="p-4 bg-slate-900 border-t border-slate-800 space-y-3">
          {!capturedPreview ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="inline-flex items-center gap-2 cursor-pointer text-xs text-slate-300 hover:text-white select-none">
                  <input
                    type="checkbox"
                    checked={indoorDemoLock}
                    onChange={(e) => setIndoorDemoLock(e.target.checked)}
                    className="w-4 h-4 accent-amber-400 rounded cursor-pointer"
                  />
                  <span>Indoor Stage GPS Lock (RR Nagar Test Coordinates)</span>
                </label>

                <span className="text-[11px] font-semibold text-amber-300">
                  {!activeCoords
                    ? 'Waiting for GPS lock...'
                    : !withinGeofence
                    ? `Outside 30m geofence (${distanceMeters?.toFixed(1)}m)`
                    : !cameraReady
                    ? 'Waiting for live camera stream...'
                    : 'Ready — Live Capture Armed'}
                </span>
              </div>

              <div className="flex items-center justify-end gap-2.5">
                <button
                  type="button"
                  onClick={handleClose}
                  className="px-4 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-bold"
                >
                  Cancel
                </button>

                {captureKind === 'photo' ? (
                  <button
                    type="button"
                    disabled={!canUseShutter}
                    onClick={captureLivePhoto}
                    className="px-5 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-700 disabled:text-slate-400 text-white text-xs sm:text-sm font-extrabold shadow-lg transition-all"
                  >
                    📸 Capture Geo-Tagged Photo
                  </button>
                ) : !recording ? (
                  <button
                    type="button"
                    disabled={!canUseShutter}
                    onClick={startVideoRecording}
                    className="px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:bg-slate-700 disabled:text-slate-400 text-slate-950 text-xs sm:text-sm font-extrabold shadow-lg transition-all"
                  >
                    🎥 Start 5–10s Situation Video
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={recordSeconds < MIN_VIDEO_SEC}
                    onClick={stopVideoRecording}
                    className="px-5 py-2.5 rounded-xl bg-red-600 hover:bg-red-500 disabled:bg-slate-700 disabled:text-slate-400 text-white text-xs sm:text-sm font-extrabold shadow-lg transition-all"
                  >
                    {recordSeconds < MIN_VIDEO_SEC
                      ? `Recording... (${MIN_VIDEO_SEC - recordSeconds}s min left)`
                      : `⏹️ Stop & Review (${recordSeconds}s)`}
                  </button>
                )}
              </div>
            </>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2.5">
              <div className="text-xs text-slate-300">
                <span className="font-mono-timer text-emerald-300 font-bold">
                  {capturedPreview.lat.toFixed(6)}, {capturedPreview.lng.toFixed(6)}
                </span>{' '}
                • Nonce {capturedPreview.captureNonce}
              </div>
              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={handleRetakeDiscard}
                  className="px-4 py-2.5 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs sm:text-sm font-extrabold shadow-md"
                >
                  🗑️ Delete / Retake Capture
                </button>
                <button
                  type="button"
                  onClick={handleConfirmUseCapture}
                  className="px-5 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs sm:text-sm font-extrabold shadow-lg"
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
