const PII_COCO_CLASSES = new Set(['person', 'bicycle', 'car', 'motorcycle', 'bus', 'truck']);

const CATEGORY_TO_HAZARD_LABEL = {
  Roads: 'Pothole',
  'Pothole / Road Damage': 'Pothole',
  'Garbage & Solid Waste': 'Garbage Dump',
  Sanitation: 'Open Manhole',
  'Blocked Storm Drain': 'Open Manhole',
  Electrical: 'Damaged Pole',
  'Damaged Electric Pole / Wires': 'Damaged Pole',
  'Water Supply': 'Waterlogging',
  'Water Leak / Sewage': 'Waterlogging',
  Traffic: 'Traffic Hazard',
  'Traffic Hazard': 'Traffic Hazard',
};

let cocoModelPromise = null;
let blurScratchCanvas = null;
let sampleCanvas = null;

export function getHazardLabelForCategory(category) {
  return CATEGORY_TO_HAZARD_LABEL[category] || category || 'Hazard';
}

/**
 * Safely load global CDN TensorFlow.js COCO-SSD with try/catch fallback.
 * Never throws or blocks camera startup if scripts are blocked or offline.
 */
export function preloadLiveVisionModels() {
  if (cocoModelPromise) return cocoModelPromise;
  cocoModelPromise = (async () => {
    try {
      // Allow deferred CDN script a brief window to attach window.cocoSsd
      for (let i = 0; i < 12 && typeof window?.cocoSsd?.load !== 'function'; i += 1) {
        await new Promise((r) => setTimeout(r, 250));
      }
      if (typeof window?.cocoSsd?.load !== 'function') {
        return null;
      }
      return await window.cocoSsd.load({ base: 'lite_mobilenet_v2' });
    } catch {
      return null;
    }
  })();
  return cocoModelPromise;
}

/**
 * Cross-browser pixel/downscale-upscale blur (works identically in Chrome, Safari, Firefox, Edge
 * with zero reliance on ctx.filter). Draws ROI onto an offscreen canvas at 1/16th resolution
 * and stretches it back onto ctx with imageSmoothingEnabled = true.
 */
export function applyDownscaleBlurRegion(
  ctx,
  sourceVideo,
  destX,
  destY,
  destW,
  destH,
  srcX,
  srcY,
  srcW,
  srcH
) {
  if (destW <= 4 || destH <= 4 || srcW <= 2 || srcH <= 2) return;
  if (!blurScratchCanvas) {
    blurScratchCanvas = document.createElement('canvas');
  }
  const tinyW = Math.max(4, Math.round(destW / 16));
  const tinyH = Math.max(3, Math.round(destH / 16));
  if (blurScratchCanvas.width !== tinyW) blurScratchCanvas.width = tinyW;
  if (blurScratchCanvas.height !== tinyH) blurScratchCanvas.height = tinyH;

  const bctx = blurScratchCanvas.getContext('2d');
  if (!bctx) return;
  bctx.imageSmoothingEnabled = true;
  bctx.clearRect(0, 0, tinyW, tinyH);
  bctx.drawImage(sourceVideo, srcX, srcY, srcW, srcH, 0, 0, tinyW, tinyH);

  ctx.save();
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(blurScratchCanvas, 0, 0, tinyW, tinyH, destX, destY, destW, destH);
  ctx.restore();
}

function overlapsAny(boxA, boxesB, margin = 8) {
  const [ax, ay, aw, ah] = boxA;
  const ax2 = ax + aw;
  const ay2 = ay + ah;
  for (const b of boxesB) {
    const bx = b.x - margin;
    const by = b.y - margin;
    const bx2 = b.x + b.w + margin;
    const by2 = b.y + b.h + margin;
    const ix = Math.max(0, Math.min(ax2, bx2) - Math.max(ax, bx));
    const iy = Math.max(0, Math.min(ay2, by2) - Math.max(ay, by));
    if (ix * iy > 0) return true;
  }
  return false;
}

/**
 * Dynamic lower-road-zone edge/contrast contour detector (y >= 46% horizon cutoff).
 * Never requires external network models; highlights dark cavities, debris clusters,
 * and surface texture discontinuities cleanly with #EF4444 bounding boxes.
 */
export function detectLiveRoadHazardBoxes(videoEl, width, height, category, piiBoxes = []) {
  if (!videoEl || videoEl.readyState < 2 || width < 64 || height < 64) return [];

  const sw = 160;
  const sh = 120;
  if (!sampleCanvas) {
    sampleCanvas = document.createElement('canvas');
    sampleCanvas.width = sw;
    sampleCanvas.height = sh;
  }
  const sctx = sampleCanvas.getContext('2d', { willReadFrequently: true });
  if (!sctx) return [];
  sctx.drawImage(videoEl, 0, 0, sw, sh);
  const { data } = sctx.getImageData(0, 0, sw, sh);

  // Restrict strictly to the lower half road region (below the 45% blurred upper horizon)
  const cellW = 24;
  const cellH = 18;
  const startRow = Math.floor(sh * 0.48);
  const endRow = Math.floor(sh * 0.88) - cellH;
  const startCol = Math.floor(sw * 0.08);
  const endCol = Math.floor(sw * 0.92) - cellW;

  let globalLumSum = 0;
  let globalCount = 0;
  for (let y = startRow; y < sh * 0.90; y += 2) {
    for (let x = startCol; x < sw * 0.92; x += 2) {
      const idx = (y * sw + x) * 4;
      globalLumSum += 0.299 * data[idx] + 0.587 * data[idx + 1] + 0.114 * data[idx + 2];
      globalCount += 1;
    }
  }
  const roadMeanLum = globalCount > 0 ? globalLumSum / globalCount : 95;

  const candidates = [];
  for (let gy = startRow; gy <= endRow; gy += 10) {
    for (let gx = startCol; gx <= endCol; gx += 14) {
      let sum = 0;
      let sumSq = 0;
      let edgeSum = 0;
      let n = 0;
      for (let py = gy; py < gy + cellH; py += 2) {
        for (let px = gx; px < gx + cellW; px += 2) {
          const i = (py * sw + px) * 4;
          const lum = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
          const ir = (py * sw + Math.min(sw - 1, px + 2)) * 4;
          const ib = (Math.min(sh - 1, py + 2) * sw + px) * 4;
          const lumR = 0.299 * data[ir] + 0.587 * data[ir + 1] + 0.114 * data[ir + 2];
          const lumB = 0.299 * data[ib] + 0.587 * data[ib + 1] + 0.114 * data[ib + 2];
          sum += lum;
          sumSq += lum * lum;
          edgeSum += Math.abs(lum - lumR) + Math.abs(lum - lumB);
          n += 1;
        }
      }
      const mean = sum / n;
      const variance = Math.max(0, sumSq / n - mean * mean);
      const std = Math.sqrt(variance);
      const edgeMean = edgeSum / (2 * n);
      const darknessDelta = Math.max(0, roadMeanLum - mean);

      const rawScore = std * 0.45 + edgeMean * 0.78 + darknessDelta * 0.52;
      if (rawScore > 20 && std > 10) {
        const scaleX = width / sw;
        const scaleY = height / sh;
        const minLowerY = Math.round(height * 0.47);
        const bx = Math.round(Math.max(12, (gx - 6) * scaleX));
        const by = Math.round(Math.max(minLowerY, (gy - 4) * scaleY));
        const bw = Math.round(Math.min(width - bx - 12, (cellW + 14) * scaleX));
        const bh = Math.round(Math.min(height - by - 54, (cellH + 10) * scaleY));
        if (bw > 24 && bh > 20 && !overlapsAny([bx, by, bw, bh], piiBoxes, 10)) {
          candidates.push({ x: bx, y: by, w: bw, h: bh, score: rawScore });
        }
      }
    }
  }

  if (candidates.length === 0) return [];
  candidates.sort((a, b) => b.score - a.score);

  const label = getHazardLabelForCategory(category);
  const picked = [];
  for (const cand of candidates) {
    const tooClose = picked.some(
      (p) => Math.abs(p.x - cand.x) < p.w * 0.85 && Math.abs(p.y - cand.y) < p.h * 0.85
    );
    if (tooClose) continue;
    const conf = Math.min(0.96, Math.max(0.79, 0.76 + Math.min(0.20, (cand.score - 20) / 140)));
    picked.push({
      x: cand.x,
      y: cand.y,
      w: cand.w,
      h: cand.h,
      label,
      confidence: Number(conf.toFixed(2)),
    });
    if (picked.length >= 2) break;
  }
  return picked;
}

/**
 * Safely run COCO-SSD (if loaded via CDN) + road contour detection with try/catch fallback.
 */
export async function detectLivePiiAndHazards(videoEl, width, height, category) {
  if (!videoEl || videoEl.readyState < 2) {
    return { piiBoxes: [], hazardBoxes: [] };
  }

  const piiBoxes = [];
  try {
    const cocoModel = await preloadLiveVisionModels();
    if (cocoModel) {
      const preds = await cocoModel.detect(videoEl, 10, 0.35);
      const vw = videoEl.videoWidth || width;
      const vh = videoEl.videoHeight || height;
      const sx = width / vw;
      const sy = height / vh;
      for (const p of preds) {
        if (!PII_COCO_CLASSES.has(p.class)) continue;
        const [bx, by, bw, bh] = p.bbox;
        const padX = bw * 0.08;
        const padY = bh * 0.08;
        const x = Math.max(0, Math.round(bx * sx - padX));
        const y = Math.max(0, Math.round(by * sy - padY));
        const w = Math.min(width - x, Math.round(bw * sx + padX * 2));
        const h = Math.min(height - y, Math.round(bh * sy + padY * 2));
        if (w > 8 && h > 8) {
          piiBoxes.push({ x, y, w, h, kind: p.class });
        }
      }
    }
  } catch {
    // Graceful fallback: upper 45% native downscale-upscale blur always remains active
  }

  const hazardBoxes = detectLiveRoadHazardBoxes(videoEl, width, height, category, piiBoxes);
  return { piiBoxes, hazardBoxes };
}
