export interface MonitorRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface WindowRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

const GEOMETRY_RE = /^(\d+)x(\d+)([+-]\d+)([+-]\d+)$/;

export function parseGeometryString(geom: string | null | undefined): WindowRect | null {
  if (!geom) return null;
  const m = GEOMETRY_RE.exec(geom.trim());
  if (!m) return null;
  const width = Number(m[1]);
  const height = Number(m[2]);
  const x = Number(m[3]);
  const y = Number(m[4]);
  if (!Number.isFinite(width) || !Number.isFinite(height) || !Number.isFinite(x) || !Number.isFinite(y)) {
    return null;
  }
  if (width <= 0 || height <= 0) return null;
  return { x, y, width, height };
}

export function computeRestoredWindowRect(
  geom: string | null | undefined,
  monitors: MonitorRect[],
): WindowRect | null {
  const parsed = parseGeometryString(geom);
  if (!parsed || monitors.length === 0) return null;

  let bestMonitor: MonitorRect | null = null;
  let bestOverlapArea = -1;

  for (const mon of monitors) {
    if (mon.width <= 0 || mon.height <= 0) continue;
    const overlapW = Math.min(parsed.x + parsed.width, mon.x + mon.width) - Math.max(parsed.x, mon.x);
    const overlapH = Math.min(parsed.y + parsed.height, mon.y + mon.height) - Math.max(parsed.y, mon.y);
    if (overlapW >= 60 && overlapH >= 30) {
      const area = overlapW * overlapH;
      if (area > bestOverlapArea) {
        bestOverlapArea = area;
        bestMonitor = mon;
      }
    }
  }

  if (bestMonitor) {
    const maxW = Math.max(520, bestMonitor.width - 20);
    const maxH = Math.max(400, bestMonitor.height - 40);
    const width = Math.max(520, Math.min(parsed.width, maxW));
    const height = Math.max(400, Math.min(parsed.height, maxH));
    const minX = bestMonitor.x;
    const maxX = bestMonitor.x + Math.max(0, bestMonitor.width - width);
    const minY = bestMonitor.y;
    const maxY = bestMonitor.y + Math.max(0, bestMonitor.height - height);
    const x = Math.max(minX, Math.min(parsed.x, maxX));
    const y = Math.max(minY, Math.min(parsed.y, maxY));
    return { x, y, width, height };
  }

  // Saved monitor was disconnected: fall back cleanly onto the primary monitor centered.
  const primary = monitors.find((m) => m.x === 0 && m.y === 0) ?? monitors[0];
  if (!primary || primary.width <= 0 || primary.height <= 0) return null;
  const maxW = Math.max(520, primary.width - 20);
  const maxH = Math.max(400, primary.height - 40);
  const width = Math.max(520, Math.min(parsed.width, maxW));
  const height = Math.max(400, Math.min(parsed.height, maxH));
  const x = primary.x + Math.floor(Math.max(0, primary.width - width) / 2);
  const y = primary.y + Math.floor(Math.max(0, primary.height - height) / 2);
  return { x, y, width, height };
}
