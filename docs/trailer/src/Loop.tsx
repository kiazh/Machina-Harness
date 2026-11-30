import React from "react";
import { Fonts } from "./fonts";
import {
  AbsoluteFill,
  Img,
  interpolate,
  staticFile,
  useCurrentFrame,
} from "remotion";
import { C, MONO, SANS } from "./theme";
import { Dot, Eyebrow, Hairline, NotchPanel } from "./components";

export const Loop: React.FC = () => {
  const frame = useCurrentFrame();
  const panelIn = interpolate(frame, [14, 56, 148, 180], [0, 1, 1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const panelY = interpolate(frame, [14, 56, 148, 180], [22, 0, 0, 22], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ background: C.black, fontFamily: SANS }}>
      <Fonts />
      <div style={{ position: "absolute", inset: 0 }}>
        <div style={{ position: "absolute", left: 90, top: 92 }}>
          <Eyebrow>Self-hosted agent harness</Eyebrow>
        </div>

        <div
          style={{
            position: "absolute",
            left: 84,
            top: 178,
            fontSize: 122,
            lineHeight: 0.94,
            fontWeight: 600,
            letterSpacing: "-0.05em",
            color: C.white,
          }}
        >
          Machina
        </div>

        <div
          style={{
            position: "absolute",
            left: 90,
            top: 360,
            fontFamily: MONO,
            fontSize: 23,
            letterSpacing: "0.03em",
            color: C.muted,
          }}
        >
          PostgreSQL owns the work.
          <br />
          The model sees a bounded projection.
        </div>

        <div
          style={{
            position: "absolute",
            left: 90,
            top: 470,
            fontFamily: MONO,
            fontSize: 16,
            letterSpacing: "0.10em",
            color: C.quiet,
          }}
        >
          REAL CAPTURES + MOTION GRAPHICS
        </div>

        <NotchPanel
          width={360}
          height={430}
          style={{
            left: 742,
            top: 154,
            opacity: panelIn,
            transform: `translateY(${panelY}px)`,
          }}
          label={
            <div
              style={{
                width: 360,
                display: "flex",
                justifyContent: "space-between",
                fontFamily: MONO,
                fontSize: 12,
                letterSpacing: "0.12em",
                color: C.muted,
              }}
            >
              <span>MAKI · NOW</span>
              <span style={{ color: C.quiet }}>.:-=+*#%*+=-:.</span>
            </div>
          }
        >
          <Img
            src={staticFile("captures/now.png")}
            style={{
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              objectFit: "cover",
              objectPosition: "50% 0%",
            }}
          />
        </NotchPanel>

        <svg
          width={1200}
          height={675}
          style={{ position: "absolute", inset: 0 }}
        >
          <Hairline d="M90 624 H 1110" progress={1} />
          <g>
            <Dot x={90} y={624} r={2.5} color={C.muted} />
            <Dot x={430} y={624} r={2.2} color={C.quiet} />
            <Dot x={770} y={624} r={2.2} color={C.quiet} />
            <Dot x={1110} y={624} r={2.5} color={C.muted} />
          </g>
          <g
            transform="translate(1088 610)"
            fill="none"
            stroke={C.muted}
            strokeWidth={1}
            >
            <path d="M0 0 v 18 a 8 4 0 0 0 16 0 V 0" />
            <ellipse cx={8} cy={0} rx={8} ry={4} />
          </g>
          <text
            x={90}
            y={660}
            fill={C.quiet}
            fontFamily={MONO}
            fontSize={12}
            letterSpacing={1.4}
            >
            SESSION · TURN · CONTEXT · STORE
          </text>
        </svg>
      </div>
    </AbsoluteFill>
  );
};
