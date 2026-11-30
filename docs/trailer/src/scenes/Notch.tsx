import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import {
  CaptureFrame,
  Eyebrow,
  NotchPanel,
  Shot,
  easeOut,
  useEnter,
  useFade,
} from "../components";
import { C, MONO } from "../theme";

type ShotSpec = {
  src: string;
  label: string;
  fit: "cover" | "contain";
  start: number;
  end: number;
  zoom?: boolean;
};

const shots: ShotSpec[] = [
  {
    src: "compact.png",
    label: "COMPACT",
    fit: "contain",
    start: -10,
    end: 48,
  },
  {
    src: "glance.png",
    label: "GLANCE",
    fit: "contain",
    start: 44,
    end: 106,
  },
  {
    src: "now.png",
    label: "NOW",
    fit: "cover",
    start: 102,
    end: 172,
    zoom: true,
  },
  {
    src: "talk.png",
    label: "TALK",
    fit: "cover",
    start: 168,
    end: 224,
    zoom: true,
  },
];

const opacityFor = (frame: number, start: number, end: number) => {
  const inP = interpolate(frame, [start, start + 9], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const outP = interpolate(frame, [end - 9, end], [1, 0], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return Math.min(inP, outP);
};

export const Notch: React.FC<{ duration: number }> = ({ duration }) => {
  const frame = useCurrentFrame();
  const head = useEnter(4, 26, 16);
  const sub = useEnter(12, 24, 12);
  const panel = useEnter(0, 26, 22);
  const fade = useFade(0, 8);

  let active = shots[0];
  for (const shot of shots) {
    if (frame >= shot.start) active = shot;
  }

  const panelH = interpolate(
    frame,
    [0, 42, 62, 100, 124, duration],
    [64, 64, 380, 380, 720, 720],
    {
      easing: easeOut,
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    },
  );

  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <div style={{ position: "absolute", left: 140, top: 96 }}>
        <Eyebrow>01 / surface</Eyebrow>
      </div>

      <div
        style={{
          position: "absolute",
          left: 136,
          top: 220,
          fontSize: 78,
          lineHeight: 1.04,
          fontWeight: 500,
          letterSpacing: "-0.035em",
          color: C.white,
          ...head,
        }}
      >
        Native notch.
        <br />
        Same engine.
      </div>

      <div
        style={{
          position: "absolute",
          left: 140,
          top: 430,
          fontFamily: MONO,
          fontSize: 32,
          letterSpacing: "0.01em",
          color: C.white,
          ...sub,
        }}
      >
        {"Hold ⌘`. Speak. Release."}
      </div>

      <div
        style={{
          position: "absolute",
          left: 140,
          top: 498,
          fontFamily: MONO,
          fontSize: 20,
          letterSpacing: "0.08em",
          color: C.muted,
          ...sub,
        }}
      >
        Real capture · macOS notch app
      </div>

      <NotchPanel
        width={640}
        height={panelH}
        style={{ left: 1080, top: 176, ...panel }}
        label={
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 12,
              fontFamily: MONO,
              fontSize: 20,
              letterSpacing: "0.16em",
              color: C.muted,
            }}
          >
            <span
              style={{
                width: 8,
                height: 8,
                borderRadius: 4,
                background: C.quiet,
              }}
            />
            MAKI · {active.label}
            <span style={{ color: C.quiet, letterSpacing: "0.08em" }}>
              / REAL CAPTURE
            </span>
          </div>
        }
      >
        {shots.map((shot) => {
          const o = opacityFor(frame, shot.start, shot.end);
          if (o <= 0) return null;
          const scale = shot.zoom
            ? interpolate(frame, [shot.start, shot.end], [1.0, 1.035], {
                extrapolateLeft: "clamp",
                extrapolateRight: "clamp",
              })
            : 1;
          return (
            <div
              key={shot.src}
              style={{ position: "absolute", inset: 0, opacity: o }}
            >
              <Shot
                src={shot.src}
                fit={shot.fit}
                position={shot.fit === "cover" ? "50% 0%" : "50% 50%"}
                scale={scale}
              />
            </div>
          );
        })}
      </NotchPanel>

      <CaptureFrame
        style={{
          left: 140,
          top: 660,
          width: 360,
          height: 220,
          background: C.card,
          ...sub,
        }}
      >
        <div
          style={{
            padding: 22,
            fontFamily: MONO,
            fontSize: 18,
            lineHeight: 1.8,
            color: C.quiet,
            letterSpacing: "0.08em",
          }}
        >
          <div style={{ color: C.muted }}>SAME TURN ENGINE</div>
          <div>terminal · cli · http/sse</div>
          <div>mcp · acp · mobile</div>
          <div style={{ color: C.quiet }}>notch is a surface</div>
        </div>
      </CaptureFrame>
    </AbsoluteFill>
  );
};
