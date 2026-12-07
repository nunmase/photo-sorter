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
): number {
  if (naturalW <= 0 || naturalH <= 0 || renderedW <= 0 || renderedH <= 0) {
    return 2;
  }
  const ratio = Math.max(naturalW / renderedW, naturalH / renderedH);
  if (ratio < 1.25) {
    return 2;
  }
  return Math.min(MAX_ZOOM, ratio);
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
): ZoomState {
  const nextScale = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, nextScaleRaw));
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

export function formatZoomLabel(scale: number, naturalW: number, renderedW: number): string {
  if (scale <= FIT_SNAP_THRESHOLD) {
    return '맞춤';
  }
  if (naturalW > 0 && renderedW > 0) {
    const actualPct = Math.round(((renderedW * scale) / naturalW) * 100);
    if (Math.abs(actualPct - 100) <= 3) {
      return '100% (1:1)';
    }
    return `${actualPct}%`;
  }
  return `${Math.round(scale * 100)}%`;
}
