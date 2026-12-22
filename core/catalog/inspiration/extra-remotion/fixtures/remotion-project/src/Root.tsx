// Composition registry. Data arrives through --props so the same composition renders any prepared CSV.
import React from "react";
import { Composition } from "remotion";
import { RunningRanking, type RankingProps } from "./RunningRanking";
import { durationInFrames } from "./ranking";

const defaults: RankingProps = {
  title: "我的 2026 跑步年报",
  subtitle: "12 个月跑量排行",
  unit: "km",
  source: "数据：个人跑表记录（虚构）",
  rows: [{ name: "1月", value: 62.4, order: 0 }],
  timing: { fps: 30, titleFrames: 60, stepFrames: 25, holdFrames: 90 },
};

export const RemotionRoot: React.FC = () => (
  <Composition
    id="RunningRanking"
    component={RunningRanking}
    width={1080}
    height={1920}
    fps={30}
    durationInFrames={durationInFrames(defaults.rows.length, defaults.timing)}
    defaultProps={defaults}
    calculateMetadata={({ props }) => ({ durationInFrames: durationInFrames(props.rows.length, props.timing), fps: props.timing.fps })}
  />
);
