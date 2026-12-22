// Bar-ranking animation. Layout keeps text inside 200px top, 120px bottom and 60px side safe margins.
import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import { enteredAt, rank, slotsAt, summary, totalOf, type Row, type Timing } from "./ranking";

export type RankingProps = { title: string; subtitle: string; unit: string; source: string; rows: Row[]; timing: Timing };

const BG = "#0f1626";
const BAR = "#3d7bd9";
const ACCENT = "#f2a93b";
const FONT = '"Noto Sans CJK SC", "PingFang SC", "Hiragino Sans GB", sans-serif';
const LEFT = 60;
const TOP = 520;
const ROW_H = 92;
const LABEL_W = 120;
const BAR_MAX = 1080 - LEFT * 2 - LABEL_W - 220;

export const RunningRanking: React.FC<RankingProps> = ({ title, subtitle, unit, source, rows, timing }) => {
  const frame = useCurrentFrame();
  const k = enteredAt(frame, rows.length, timing);
  const entered = rows.slice(0, k);
  const slots = slotsAt(frame, rows, timing);
  const max = Math.max(...rows.map((r) => r.value));
  const done = k === rows.length && frame >= timing.titleFrames + rows.length * timing.stepFrames;
  const leader = done ? rank(rows)[0].name : null;
  const titleOpacity = interpolate(frame, [0, 12], [0, 1], { extrapolateRight: "clamp" });
  return (
    <AbsoluteFill style={{ backgroundColor: BG, fontFamily: FONT, color: "#ffffff" }}>
      <div style={{ position: "absolute", left: LEFT, top: 200, opacity: titleOpacity }}>
        <div style={{ fontSize: 76, fontWeight: 700 }}>{title}</div>
        <div style={{ fontSize: 40, color: "#9fb0cc", marginTop: 16 }}>{subtitle}</div>
      </div>
      {k > 0 ? (
        <div style={{ position: "absolute", right: LEFT, top: 380, textAlign: "right" }}>
          <div style={{ fontSize: 56, fontWeight: 700 }}>{rows[k - 1].name}</div>
          <div style={{ fontSize: 36, color: "#9fb0cc" }}>{`累计 ${totalOf(entered).toFixed(1)} ${unit}`}</div>
        </div>
      ) : null}
      {entered.map((row) => {
        const slot = slots.get(row.name) ?? 0;
        const grow = interpolate(frame, [timing.titleFrames + row.order * timing.stepFrames, timing.titleFrames + row.order * timing.stepFrames + 12], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
        return (
          <div key={row.name} data-row={row.name} style={{ position: "absolute", left: LEFT, top: TOP + slot * ROW_H, height: ROW_H - 20, display: "flex", alignItems: "center" }}>
            <div style={{ width: LABEL_W, fontSize: 38 }}>{row.name}</div>
            <div style={{ width: (row.value / max) * BAR_MAX * grow, height: ROW_H - 30, backgroundColor: row.name === leader ? ACCENT : BAR, borderRadius: 8 }} />
            <div style={{ marginLeft: 16, fontSize: 34, color: "#d6deeb" }}>{`${row.value.toFixed(1)} ${unit}`}</div>
          </div>
        );
      })}
      {done ? (
        <div style={{ position: "absolute", left: LEFT, right: LEFT, top: TOP + rows.length * ROW_H + 30, fontSize: 44, fontWeight: 700, color: ACCENT }}>{summary(rows, unit)}</div>
      ) : null}
      <div style={{ position: "absolute", left: LEFT, bottom: 120, fontSize: 28, color: "#7d8aa3" }}>{source}</div>
    </AbsoluteFill>
  );
};
