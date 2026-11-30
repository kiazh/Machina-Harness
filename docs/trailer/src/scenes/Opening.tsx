import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import {
  Dot,
  Eyebrow,
  Hairline,
  ArrowHead,
  easeOut,
  useEnter,
  useFade,
} from "../components";
import { C, MONO } from "../theme";

const nodes = [
  { x: 180, label: "session" },
  { x: 660, label: "turn" },
  { x: 1140, label: "context" },
  { x: 1620, label: "postgres" },
];

export const Opening: React.FC<{ duration: number }> = ({ duration }) => {
  const frame = useCurrentFrame();
  const text = useEnter(8, 26, 16);
  const graph = useFade(34, 64, duration - 26, duration - 2);
  const fade = useFade(0, 10, duration - 10, duration);

  const main = interpolate(frame, [24, 60], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const branch = interpolate(frame, [46, 74], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const back = interpolate(frame, [60, 96], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const nodeIn = interpolate(frame, [46, 78], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <div style={{ position: "absolute", left: 160, top: 88 }}>
        <Eyebrow>00 / premise</Eyebrow>
      </div>

      <div
        style={{
          position: "absolute",
          left: 156,
          top: 356,
          width: 1500,
          fontSize: 88,
          lineHeight: 1.05,
          fontWeight: 500,
          letterSpacing: "-0.035em",
          color: C.white,
          ...text,
        }}
      >
        The model is the
        <br />
        stateless part.
      </div>

      <svg
        width={1920}
        height={1080}
        style={{ position: "absolute", inset: 0, opacity: graph }}
      >
        <Hairline d="M180 820 H 1620" progress={main} />
        <Hairline d="M1140 820 V 742 H 1030" progress={branch} />
        <Hairline d="M1140 742 H 1250" progress={branch} />
        <Hairline
          d="M1620 820 V 924 H 180 V 846"
          progress={back}
          color="#202020"
        />
        <ArrowHead
          x={180}
          y={846}
          rotate={-90}
          color={C.line}
          opacity={back > 0.9 ? 1 : 0}
        />

        {nodes.map((n, i) => (
          <g key={n.label} opacity={nodeIn}>
            <Dot x={n.x} y={820} r={i === 3 ? 4 : 3} color={C.muted} />
            <text
              x={n.x}
              y={864}
              fill={C.quiet}
              fontFamily={MONO}
              fontSize={22}
              letterSpacing={1.2}
            >
              {n.label}
            </text>
          </g>
        ))}

        <g opacity={nodeIn * 0.9}>
          <Dot x={1030} y={742} r={2.5} color={C.quiet} />
          <Dot x={1250} y={742} r={2.5} color={C.quiet} />
          <text
            x={1030}
            y={722}
            fill={C.quiet}
            fontFamily={MONO}
            fontSize={19}
            letterSpacing={1.2}
          >
            memory
          </text>
          <text
            x={1250}
            y={722}
            fill={C.quiet}
            fontFamily={MONO}
            fontSize={19}
            letterSpacing={1.2}
          >
            approvals
          </text>
        </g>

        <text
          x={960}
          y={952}
          fill={C.quiet}
          fontFamily={MONO}
          fontSize={19}
          letterSpacing={1.4}
          textAnchor="middle"
          opacity={nodeIn}
        >
          durable state
        </text>
      </svg>
    </AbsoluteFill>
  );
};
