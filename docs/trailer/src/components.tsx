import React from "react";
import {
  Easing,
  Img,
  interpolate,
  staticFile,
  useCurrentFrame,
} from "remotion";
import { C, MONO, SANS } from "./theme";

export const easeOut = Easing.bezier(0.16, 1, 0.3, 1);

export const useEnter = (start: number, duration = 24, distance = 18) => {
  const frame = useCurrentFrame();
  const p = interpolate(frame, [start, start + duration], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return {
    opacity: p,
    transform: `translateY(${(1 - p) * distance}px)`,
  } as const;
};

export const useFade = (
  startIn: number,
  endIn: number,
  startOut?: number,
  endOut?: number,
) => {
  const frame = useCurrentFrame();
  const fadeIn = interpolate(frame, [startIn, endIn], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const fadeOut =
    startOut === undefined || endOut === undefined
      ? 1
      : interpolate(frame, [startOut, endOut], [1, 0], {
          easing: easeOut,
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
        });
  return Math.min(fadeIn, fadeOut);
};

export const Eyebrow: React.FC<{
  children: React.ReactNode;
  style?: React.CSSProperties;
}> = ({ children, style }) => (
  <div
    style={{
      fontFamily: MONO,
      fontSize: 19,
      letterSpacing: "0.22em",
      color: C.muted,
      textTransform: "uppercase",
      ...style,
    }}
  >
    {children}
  </div>
);

export const CaptureFrame: React.FC<{
  children: React.ReactNode;
  style?: React.CSSProperties;
  light?: boolean;
}> = ({ children, style, light }) => (
  <div
    style={{
      position: "absolute",
      border: `1px solid ${C.line}`,
      borderRadius: 18,
      overflow: "hidden",
      background: light ? C.white : C.black,
      ...style,
    }}
  >
    {children}
  </div>
);

export const NotchPanel: React.FC<{
  width: number;
  height: number;
  style?: React.CSSProperties;
  children: React.ReactNode;
  label?: React.ReactNode;
}> = ({ width, height, style, children, label }) => (
  <div style={{ position: "absolute", width, height, ...style }}>
    <div
      style={{
        position: "absolute",
        inset: 0,
        border: `1px solid ${C.line}`,
        borderRadius: 24,
        overflow: "hidden",
        background: C.black,
      }}
    >
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          overflow: "hidden",
        }}
      >
        {children}
      </div>
    </div>
    {label ? (
      <div style={{ position: "absolute", top: height + 16, left: 0 }}>
        {label}
      </div>
    ) : null}
  </div>
);

export const Shot: React.FC<{
  src: string;
  fit?: "cover" | "contain";
  position?: string;
  scale?: number;
  style?: React.CSSProperties;
}> = ({ src, fit = "cover", position = "50% 0%", scale = 1, style }) => (
  <Img
    src={staticFile(`captures/${src}`)}
    style={{
      position: "absolute",
      inset: 0,
      width: "100%",
      height: "100%",
      objectFit: fit,
      objectPosition: position,
      transform: `scale(${scale})`,
      ...style,
    }}
  />
);

export const Hairline: React.FC<{
  d: string;
  progress: number;
  color?: string;
  width?: number;
  dash?: string;
}> = ({ d, progress, color = C.line, width = 1, dash }) => (
  <path
    d={d}
    fill="none"
    stroke={color}
    strokeWidth={width}
    strokeDasharray={dash ?? "1"}
    pathLength={dash ? undefined : 1}
    strokeDashoffset={dash ? undefined : 1 - progress}
  />
);

export const ArrowHead: React.FC<{
  x: number;
  y: number;
  rotate?: number;
  color?: string;
  opacity?: number;
}> = ({ x, y, rotate = 0, color = C.muted, opacity = 1 }) => (
  <path
    d="M-5 -3.5 L0 0 L-5 3.5"
    fill="none"
    stroke={color}
    strokeWidth={1.2}
    transform={`translate(${x} ${y}) rotate(${rotate})`}
    opacity={opacity}
  />
);

export const Dot: React.FC<{
  x: number;
  y: number;
  r?: number;
  color?: string;
  opacity?: number;
}> = ({ x, y, r = 3, color = C.muted, opacity = 1 }) => (
  <circle cx={x} cy={y} r={r} fill={color} opacity={opacity} />
);

export const Canvas: React.FC<{ children: React.ReactNode }> = ({
  children,
}) => (
  <div
    style={{
      position: "absolute",
      inset: 0,
      background: C.black,
      color: C.white,
      fontFamily: SANS,
      overflow: "hidden",
    }}
  >
    {children}
  </div>
);
