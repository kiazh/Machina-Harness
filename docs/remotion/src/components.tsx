import React from "react";
import { Easing, Img, interpolate, staticFile, useCurrentFrame } from "remotion";
import { C, MONO, SANS } from "./theme";

export const easeOut = Easing.bezier(0.16, 1, 0.3, 1);
export const useEnter = (start: number, duration = 24, distance = 16) => {
  const frame = useCurrentFrame();
  const p = interpolate(frame, [start, start + duration], [0, 1], {
    easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp",
  });
  return { opacity: p, transform: `translateY(${(1 - p) * distance}px)` } as const;
};
export const useFade = (a: number, b: number, c?: number, d?: number) => {
  const frame = useCurrentFrame();
  const inP = interpolate(frame, [a, b], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const outP = c === undefined || d === undefined ? 1 : interpolate(frame, [c, d], [1, 0], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  return Math.min(inP, outP);
};
export const Frame: React.FC<{ children: React.ReactNode; style?: React.CSSProperties }> = ({ children, style }) => (
  <div style={{ position: "absolute", border: `1px solid ${C.line}`, borderRadius: 16, overflow: "hidden", background: C.black, ...style }}>{children}</div>
);
export const Shot: React.FC<{ src: string; fit?: "cover" | "contain"; pos?: string; style?: React.CSSProperties }> = ({ src, fit = "cover", pos = "50% 0%", style }) => (
  <Img src={staticFile(`captures/${src}`)} style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: fit, objectPosition: pos, ...style }} />
);
export const Kicker: React.FC<{ children: React.ReactNode; style?: React.CSSProperties }> = ({ children, style }) => (
  <div style={{ fontFamily: MONO, fontSize: 18, letterSpacing: "0.2em", color: C.muted, textTransform: "uppercase", ...style }}>{children}</div>
);
export const Node: React.FC<{ x: number; y: number; w: number; h: number; label: string; sub?: string; dashed?: boolean; amber?: boolean; opacity?: number }> = ({ x, y, w, h, label, sub, dashed, amber, opacity = 1 }) => (
  <div style={{ position: "absolute", left: x, top: y, width: w, height: h, border: `1px solid ${dashed ? "#3a3a3a" : C.line}`, borderStyle: dashed ? "dashed" : "solid", borderRadius: 14, background: C.card, padding: "14px 16px", opacity, boxSizing: "border-box" }}>
    <div style={{ display: "flex", alignItems: "center", gap: 9, fontFamily: MONO, fontSize: 24, color: C.white }}>{label}{amber ? <span style={{ width: 6, height: 6, borderRadius: 3, background: C.amber, display: "inline-block" }} /> : null}</div>
    {sub ? <div style={{ marginTop: 6, fontFamily: MONO, fontSize: 13, color: C.dim }}>{sub}</div> : null}
  </div>
);
export const Line: React.FC<{ d: string; p: number; color?: string; dash?: string }> = ({ d, p, color = C.line, dash }) => (
  <path d={d} fill="none" stroke={color} strokeWidth={1} pathLength={dash ? undefined : 1} strokeDasharray={dash ?? "1"} strokeDashoffset={dash ? undefined : 1 - p} />
);
export const Arrow: React.FC<{ x: number; y: number; rot?: number; opacity?: number; color?: string }> = ({ x, y, rot = 0, opacity = 1, color = C.muted }) => (
  <path d="M-5 -3.5 L0 0 L-5 3.5" fill="none" stroke={color} strokeWidth={1.2} transform={`translate(${x} ${y}) rotate(${rot})`} opacity={opacity} />
);
export const Caption: React.FC<{ children: React.ReactNode; size?: number; style?: React.CSSProperties }> = ({ children, size = 64, style }) => (
  <div style={{ fontFamily: SANS, fontSize: size, lineHeight: 1.04, fontWeight: 600, letterSpacing: "-0.035em", color: C.white, ...style }}>{children}</div>
);
export const Sub: React.FC<{ children: React.ReactNode; style?: React.CSSProperties }> = ({ children, style }) => (
  <div style={{ fontFamily: MONO, fontSize: 22, color: C.muted, letterSpacing: "0.02em", ...style }}>{children}</div>
);
