// Pure frame math for the ranking animation. Every frame depends only on the frame number and the props.
export type Row = { name: string; value: number; order: number };
export type Timing = { fps: number; titleFrames: number; stepFrames: number; holdFrames: number };

export const durationInFrames = (count: number, t: Timing): number => t.titleFrames + count * t.stepFrames + t.holdFrames;

// Stable ranking: larger value first, earlier source record first on ties.
export const rank = (rows: Row[]): Row[] => [...rows].sort((a, b) => b.value - a.value || a.order - b.order);

// Number of entered rows at a frame, 0 before the first entry.
export const enteredAt = (frame: number, count: number, t: Timing): number => {
  if (frame < t.titleFrames) return 0;
  return Math.min(count, Math.floor((frame - t.titleFrames) / t.stepFrames) + 1);
};

const ease = (x: number): number => (x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2);

// Fractional slot of every entered row, interpolated between the previous and the current ranking.
export const slotsAt = (frame: number, rows: Row[], t: Timing): Map<string, number> => {
  const k = enteredAt(frame, rows.length, t);
  const result = new Map<string, number>();
  if (k === 0) return result;
  const now = rank(rows.slice(0, k));
  const before = rank(rows.slice(0, k - 1));
  const start = t.titleFrames + (k - 1) * t.stepFrames;
  const p = ease(Math.min(1, Math.max(0, (frame - start) / (t.stepFrames * 0.6))));
  now.forEach((row, index) => {
    const old = before.findIndex((r) => r.name === row.name);
    const from = old === -1 ? now.length - 1 : old;
    result.set(row.name, from + (index - from) * p);
  });
  return result;
};

export const totalOf = (rows: Row[]): number => Math.round(rows.reduce((sum, r) => sum + r.value * 10, 0)) / 10;

export const summary = (rows: Row[], unit: string): string => {
  const top = rank(rows)[0];
  return `${top.name}最拼：${top.value.toFixed(1)} ${unit}，全年合计 ${totalOf(rows).toFixed(1)} ${unit}`;
};
