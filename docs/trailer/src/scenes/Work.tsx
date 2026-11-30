import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import {
  CaptureFrame,
  Eyebrow,
  Shot,
  easeOut,
  useEnter,
  useFade,
} from "../components";
import { C, MONO } from "../theme";

const panels = [
  { src: "work.png", label: "WORK", note: "active · personal projects" },
  {
    src: "world.png",
    label: "HIS WORLD",
    note: "self-model · interests · saved work",
  },
];

export const Work: React.FC<{ duration: number }> = ({ duration }) => {
  const frame = useCurrentFrame();
  const head = useEnter(8, 26, 16);
  const sub = useEnter(24, 24, 12);
  const fade = useFade(0, 8);
  const zoom = interpolate(frame, [0, duration], [1.0, 1.02], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const strip = interpolate(frame, [18, 46], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <div style={{ position: "absolute", left: 140, top: 92 }}>
        <Eyebrow>02 / continuity</Eyebrow>
      </div>

      <div
        style={{
          position: "absolute",
          left: 136,
          top: 174,
          fontSize: 76,
          lineHeight: 1.05,
          fontWeight: 500,
          letterSpacing: "-0.035em",
          color: C.white,
          ...head,
        }}
      >
        Work survives the window.
      </div>

      <div
        style={{
          position: "absolute",
          left: 140,
          top: 274,
          fontFamily: MONO,
          fontSize: 30,
          letterSpacing: "0.01em",
          color: C.muted,
          ...sub,
        }}
      >
        Projects, memory, a self-model.
      </div>

      <div
        style={{
          position: "absolute",
          left: 160,
          top: 348,
          width: 1600,
          opacity: strip,
          transform: `translateY(${(1 - strip) * 12}px)`,
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            padding: "0 2px 10px",
            fontFamily: MONO,
            fontSize: 18,
            letterSpacing: "0.16em",
            color: C.muted,
          }}
        >
          <span>APPROVALS</span>
          <span style={{ color: C.quiet }}>0 PENDING</span>
        </div>
        <CaptureFrame style={{ position: "relative", width: 1600, height: 188 }}>
          <Shot src="approvals.png" fit="contain" position="50% 50%" />
        </CaptureFrame>
      </div>

      {panels.map((p, i) => {
        const enter = interpolate(
          frame,
          [30 + i * 9, 56 + i * 9],
          [0, 1],
          {
            easing: easeOut,
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          },
        );
        return (
          <div
            key={p.src}
            style={{
              position: "absolute",
              left: 160 + i * 810,
              top: 592,
              width: 760,
              opacity: enter,
              transform: `translateY(${(1 - enter) * 18}px)`,
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "baseline",
                padding: "0 2px 10px",
                fontFamily: MONO,
                fontSize: 20,
                letterSpacing: "0.16em",
                color: C.muted,
              }}
            >
              <span>{p.label}</span>
              <span style={{ fontSize: 13, color: C.quiet }}>
                {String.fromCharCode(65 + i)}
              </span>
            </div>
            <CaptureFrame
              style={{
                position: "relative",
                width: 760,
                height: 400,
                borderRadius: 16,
              }}
            >
              <Shot src={p.src} fit="cover" position="50% 0%" scale={zoom} />
            </CaptureFrame>
            <div
              style={{
                marginTop: 12,
                fontFamily: MONO,
                fontSize: 15,
                letterSpacing: "0.03em",
                color: C.quiet,
              }}
            >
              {p.note}
            </div>
          </div>
        );
      })}

    </AbsoluteFill>
  );
};
