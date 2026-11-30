import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import {
  Dot,
  Eyebrow,
  Hairline,
  easeOut,
  useEnter,
  useFade,
} from "../components";
import { C, MONO } from "../theme";
import { interpolate } from "remotion";

const CURL =
  "curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash";

export const End: React.FC<{ duration: number }> = ({ duration }) => {
  const frame = useCurrentFrame();
  const title = useEnter(0, 12, 10);
  const tag = useEnter(10, 20, 10);
  const cmd = useEnter(18, 20, 10);
  const url = useEnter(26, 20, 8);
  const fade = useFade(0, 8);
  const line = interpolate(frame, [20, 70], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <div style={{ position: "absolute", left: 156, top: 110 }}>
        <Eyebrow>05 / machina</Eyebrow>
      </div>

      <div
        style={{
          position: "absolute",
          left: 146,
          top: 206,
          fontSize: 152,
          lineHeight: 0.94,
          fontWeight: 500,
          letterSpacing: "-0.05em",
          color: C.white,
          ...title,
        }}
      >
        Machina
      </div>

      <div
        style={{
          position: "absolute",
          left: 152,
          top: 380,
          fontFamily: MONO,
          fontSize: 28,
          letterSpacing: "0.06em",
          color: C.muted,
          ...tag,
        }}
      >
        self-hosted · PostgreSQL · native notch
      </div>

      <div
        style={{
          position: "absolute",
          left: 152,
          top: 486,
          width: 1560,
          height: 92,
          border: `1px solid ${C.line}`,
          borderRadius: 16,
          background: C.card,
          display: "flex",
          alignItems: "center",
          padding: "0 28px",
          boxSizing: "border-box",
          ...cmd,
        }}
      >
        <span
          style={{
            fontFamily: MONO,
            fontSize: 23,
            letterSpacing: "0.005em",
            color: C.white,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {CURL}
        </span>
      </div>

      <div
        style={{
          position: "absolute",
          left: 154,
          top: 626,
          fontFamily: MONO,
          fontSize: 26,
          letterSpacing: "0.04em",
          color: C.muted,
          ...url,
        }}
      >
        github.com/kiazh/Machina-Harness
      </div>

      <svg
        width={1920}
        height={1080}
        style={{ position: "absolute", inset: 0, opacity: fade }}
      >
        <Hairline d="M154 820 H 1760" progress={line} />
        <g opacity={line}>
          <Dot x={154} y={820} r={3} color={C.muted} />
          <Dot x={700} y={820} r={2.5} color={C.quiet} />
          <Dot x={1240} y={820} r={2.5} color={C.quiet} />
          <Dot x={1760} y={820} r={3} color={C.muted} />
        </g>
        <text
          x={154}
          y={990}
          fill={C.quiet}
          fontFamily={MONO}
          fontSize={16}
          letterSpacing={1.6}
          opacity={line}
        >
          REAL CAPTURES + MOTION GRAPHICS · 45 SECONDS
        </text>
        <text
          x={1760}
          y={990}
          fill={C.quiet}
          fontFamily={MONO}
          fontSize={16}
          letterSpacing={1.6}
          textAnchor="end"
          opacity={line}
        >
          NO HOSTED SERVICE · NO SLA
        </text>
      </svg>
    </AbsoluteFill>
  );
};
