import React from "react";
import { Fonts } from "./fonts";
import { AbsoluteFill, Img, interpolate, staticFile } from "remotion";
import { C, MONO, SANS } from "./theme";
import { Dot, Eyebrow, Hairline, NotchPanel } from "./components";

export const Poster: React.FC = () => {
  return (
    <AbsoluteFill style={{ background: C.black, fontFamily: SANS }}>
      <Fonts />
      <div
        style={{
          position: "absolute",
          inset: 0,
          border: `1px solid ${C.line}`,
          borderRadius: 24,
          margin: 1,
          overflow: "hidden",
        }}
      >
        <div style={{ position: "absolute", left: 64, top: 62 }}>
          <Eyebrow>Self-hosted agent harness</Eyebrow>
        </div>

        <div
          style={{
            position: "absolute",
            left: 58,
            top: 112,
            fontSize: 104,
            lineHeight: 0.94,
            fontWeight: 600,
            letterSpacing: "-0.048em",
            color: C.white,
          }}
        >
          Machina
        </div>

        <div
          style={{
            position: "absolute",
            left: 62,
            top: 258,
            fontSize: 25,
            lineHeight: 1.34,
            letterSpacing: "-0.012em",
            color: "#DCDAD4",
          }}
        >
          PostgreSQL owns the work.
          <br />
          The model sees a bounded projection.
        </div>

        <div
          style={{
            position: "absolute",
            left: 64,
            top: 348,
            fontFamily: MONO,
            fontSize: 14,
            letterSpacing: "0.04em",
            color: C.muted,
          }}
        >
          durable sessions · memory · delegation · native notch
        </div>

        <NotchPanel
          width={320}
          height={392}
          style={{ left: 810, top: 62 }}
          label={
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                width: 320,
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

        <div
          style={{
            position: "absolute",
            left: 62,
            top: 470,
            display: "flex",
            alignItems: "center",
            gap: 18,
          }}
        >
          <div
            style={{
              width: 54,
              height: 54,
              borderRadius: 27,
              border: `1px solid ${C.line}`,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
            }}
          >
            <div
              style={{
                width: 0,
                height: 0,
                borderTop: "8px solid transparent",
                borderBottom: "8px solid transparent",
                borderLeft: `12px solid ${C.white}`,
                marginLeft: 4,
              }}
            />
          </div>
          <div
            style={{
              fontFamily: MONO,
              fontSize: 15,
              letterSpacing: "0.16em",
              color: C.white,
            }}
          >
            WATCH THE 45-SECOND TRAILER
          </div>
        </div>

        <svg
          width={1200}
          height={630}
          style={{ position: "absolute", inset: 0 }}
        >
          <Hairline d="M64 566 H 1136" progress={1} />
          <g>
            <Dot x={64} y={566} r={2.5} color={C.muted} />
            <Dot x={430} y={566} r={2.2} color={C.quiet} />
            <Dot x={790} y={566} r={2.2} color={C.quiet} />
            <Dot x={1136} y={566} r={2.5} color={C.muted} />
          </g>
          <g
            transform="translate(1114 552)"
            fill="none"
            stroke={C.muted}
            strokeWidth={1}
          >
            <path d="M0 0 v 18 a 8 4 0 0 0 16 0 V 0" />
            <ellipse cx={8} cy={0} rx={8} ry={4} />
          </g>
          <text
            x={64}
            y={608}
            fill={C.quiet}
            fontFamily={MONO}
            fontSize={12}
            letterSpacing={1.4}
          >
            REAL CAPTURES + MOTION GRAPHICS · REMOTION
          </text>
          <text
            x={1136}
            y={608}
            fill={C.quiet}
            fontFamily={MONO}
            fontSize={12}
            letterSpacing={1.4}
            textAnchor="end"
          >
            github.com/kiazh/Machina-Harness
          </text>
        </svg>
      </div>
    </AbsoluteFill>
  );
};
