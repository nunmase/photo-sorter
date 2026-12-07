export const MIN_ZOOM = 1;
export const MAX_ZOOM = 6;
export const FIT_SNAP_THRESHOLD = 1.04;

export interface ZoomState {
  scale: number;
  offsetX: number;
  offsetY: number;
  isFit: boolean;
}

export const FIT_ZOOM_STATE: ZoomState = {
  scale: 1,
  offsetX: 0,
  offsetY: 0,
  isFit: true,
};

export function computeOneToOneScale(
  naturalW: number,
  naturalH: number,
  renderedW: number,
  renderedH: number,
  devicePixelRatio = 1,
): number {
  if (naturalW <= 0 || naturalH <= 0 || renderedW <= 0 || renderedH <= 0) {
    return 2;
  }
  const dpr = Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? devicePixelRatio : 1;
  return Math.max(naturalW / (renderedW * dpr), naturalH / (renderedH * dpr));
}

export function zoomToOneToOne(
  state: ZoomState,
  targetScale: number,
  cursorOffsetX: number,
  cursorOffsetY: number,
  stageW: number,
  stageH: number,
  baseW: number,
  baseH: number,
): ZoomState {
  const nextScale = Math.max(
    0.05,
    Number.isFinite(targetScale) && targetScale > 0 ? targetScale : 1,
  );
  const ratio = nextScale / Math.max(0.05, state.scale);
  const rawOffsetX = cursorOffsetX - ratio * (cursorOffsetX - state.offsetX);
  const rawOffsetY = cursorOffsetY - ratio * (cursorOffsetY - state.offsetY);
  const clamped = clampZoomOffsets(nextScale, rawOffsetX, rawOffsetY, stageW, stageH, baseW, baseH);
  return {
    scale: nextScale,
    offsetX: clamped.offsetX,
    offsetY: clamped.offsetY,
    isFit: false,
  };
}

export function clampZoomOffsets(
  scale: number,
  offsetX: number,
  offsetY: number,
  stageW: number,
  stageH: number,
  baseW: number,
  baseH: number,
): { offsetX: number; offsetY: number } {
  const maxPanX = Math.max(0, (baseW * scale - stageW) / 2);
  const maxPanY = Math.max(0, (baseH * scale - stageH) / 2);
  return {
    offsetX: Math.max(-maxPanX, Math.min(maxPanX, offsetX)),
    offsetY: Math.max(-maxPanY, Math.min(maxPanY, offsetY)),
  };
}

export function zoomAroundPoint(
  state: ZoomState,
  nextScaleRaw: number,
  cursorOffsetX: number,
  cursorOffsetY: number,
  stageW: number,
  stageH: number,
  baseW: number,
  baseH: number,
  maxZoom = MAX_ZOOM,
): ZoomState {
  const upperLimit = Math.max(MAX_ZOOM, maxZoom);
  const nextScale = Math.max(MIN_ZOOM, Math.min(upperLimit, nextScaleRaw));
  if (nextScale <= FIT_SNAP_THRESHOLD) {
    return { ...FIT_ZOOM_STATE };
  }
  const ratio = nextScale / Math.max(MIN_ZOOM, state.scale);
  const rawOffsetX = cursorOffsetX - ratio * (cursorOffsetX - state.offsetX);
  const rawOffsetY = cursorOffsetY - ratio * (cursorOffsetY - state.offsetY);
  const clamped = clampZoomOffsets(nextScale, rawOffsetX, rawOffsetY, stageW, stageH, baseW, baseH);
  return {
    scale: nextScale,
    offsetX: clamped.offsetX,
    offsetY: clamped.offsetY,
    isFit: false,
  };
}

export function formatZoomLabel(
  scale: number,
  naturalW: number,
  renderedW: number,
  devicePixelRatio = 1,
  isFit = false,
): string {
  if (isFit) {
    return '맞춤';
  }
  const dpr = Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? devicePixelRatio : 1;
  if (naturalW > 0 && renderedW > 0) {
    const actualPct = Math.round(((renderedW * dpr * scale) / naturalW) * 100);
    if (Math.abs(actualPct - 100) <= 3) {
      return '100% (1:1)';
    }
    return `${actualPct}%`;
  }
  return `${Math.round(scale * 100)}%`;
}
