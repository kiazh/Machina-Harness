import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import {
  ArrowHead,
  Dot,
  Eyebrow,
  Hairline,
  easeOut,
  useEnter,
  useFade,
} from "../components";
import { C, MONO } from "../theme";

const Node: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  label: string;
  sub: string;
  dashed?: boolean;
  store?: boolean;
  amber?: boolean;
  opacity: number;
}> = ({ x, y, w, h, label, sub, dashed, store, amber, opacity }) => (
  <div
    style={{
      position: "absolute",
      left: x,
      top: y,
      width: w,
      height: h,
      border: `1px solid ${dashed ? "#3A3A38" : C.line}`,
      borderStyle: dashed ? "dashed" : "solid",
      borderRadius: 16,
      background: C.card,
      padding: "17px 19px",
      opacity,
      boxSizing: "border-box",
    }}
  >
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: 10,
        fontFamily: MONO,
        fontSize: 25,
        letterSpacing: "0.01em",
        color: C.white,
      }}
    >
      {store ? (
        <svg width={20} height={26} viewBox="0 0 20 26" aria-hidden="true">
          <path
            d="M1 1 v 20 a 9 4.5 0 0 0 18 0 V 1"
            fill="none"
            stroke={C.muted}
            strokeWidth={1}
          />
          <ellipse
            cx={10}
            cy={1}
            rx={9}
            ry={4.5}
            fill="none"
            stroke={C.muted}
            strokeWidth={1}
          />
          <path
            d="M1 9 a 9 4.5 0 0 0 18 0"
            fill="none"
            stroke={C.line}
            strokeWidth={1}
          />
        </svg>
      ) : null}
      {label}
      {amber ? (
        <span
          style={{
            width: 7,
            height: 7,
            borderRadius: 4,
            background: C.amber,
            display: "inline-block",
          }}
        />
      ) : null}
    </div>
    <div
      style={{
        marginTop: 8,
        fontFamily: MONO,
        fontSize: 14,
        letterSpacing: "0.04em",
        color: C.muted,
      }}
    >
      {sub}
    </div>
  </div>
);

export const Architecture: React.FC<{ duration: number }> = ({ duration }) => {
  const frame = useCurrentFrame();
  const head = useEnter(8, 26, 16);
  const sub = useEnter(20, 24, 12);
  const fade = useFade(0, 8);

  const aIn = interpolate(frame, [14, 44], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const aOut = interpolate(frame, [168, 184], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const bIn = interpolate(frame, [180, 210], [0, 1], {
    easing: easeOut,
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const bOut = interpolate(frame, [duration - 18, duration - 4], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const draw = (start: number, end: number) =>
    interpolate(frame, [start, end], [0, 1], {
      easing: easeOut,
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    });

  const p1 = draw(20, 40);
  const p2 = draw(32, 52);
  const p3 = draw(44, 66);
  const p4 = draw(58, 80);
  const p5 = draw(72, 94);
  const p6 = draw(88, 118);

  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <div style={{ position: "absolute", left: 140, top: 84 }}>
        <Eyebrow>03 / state</Eyebrow>
      </div>

      <div
        style={{
          position: "absolute",
          left: 136,
          top: 148,
          fontSize: 74,
          lineHeight: 1.04,
          fontWeight: 500,
          letterSpacing: "-0.035em",
          color: C.white,
          ...head,
        }}
      >
        PostgreSQL owns the work.
      </div>

      <div
        style={{
          position: "absolute",
          left: 140,
          top: 244,
          fontFamily: MONO,
          fontSize: 30,
          letterSpacing: "0.01em",
          color: C.muted,
          ...sub,
        }}
      >
        The model sees a bounded projection.
      </div>

      <div
        style={{
          position: "absolute",
          left: 96,
          top: 322,
          width: 1600,
          height: 620,
          transform: "scale(1.1)",
          transformOrigin: "0 0",
        }}
      >
        {/* Phase A — one turn */}
        <div style={{ position: "absolute", inset: 0, opacity: aIn * aOut }}>
          <svg
            width={1600}
            height={620}
            style={{ position: "absolute", inset: 0 }}
          >
            <Hairline d="M230 166 H300" progress={p1} />
            <Hairline d="M550 166 H650" progress={p2} />
            <Hairline d="M760 212 V340" progress={p3} />
            <Hairline d="M870 386 H960" progress={p4} />
            <Hairline d="M1170 386 H1220 V361 H1270" progress={p5} />
            <Hairline
              d="M1395 422 V540 H425 V212"
              progress={p6}
              color="#202020"
            />
            <ArrowHead x={300} y={166} opacity={p1 > 0.9 ? 1 : 0} />
            <ArrowHead x={650} y={166} opacity={p2 > 0.9 ? 1 : 0} />
            <ArrowHead
              x={760}
              y={340}
              rotate={90}
              opacity={p3 > 0.9 ? 1 : 0}
            />
            <ArrowHead x={960} y={386} opacity={p4 > 0.9 ? 1 : 0} />
            <ArrowHead x={1270} y={361} opacity={p5 > 0.9 ? 1 : 0} />
            <ArrowHead
              x={425}
              y={212}
              rotate={-90}
              color={C.line}
              opacity={p6 > 0.9 ? 1 : 0}
            />
            <g opacity={p6}>
              <Dot x={425} y={540} r={2.5} color={C.quiet} />
              <Dot x={1395} y={540} r={2.5} color={C.quiet} />
            </g>
            <text
              x={760}
              y={566}
              fill={C.quiet}
              fontFamily={MONO}
              fontSize={17}
              letterSpacing={1.4}
              textAnchor="middle"
              opacity={p6}
            >
              durable state · next projection
            </text>
          </svg>

          <Node
            x={20}
            y={120}
            w={210}
            h={92}
            label="Session"
            sub="durable claim"
            opacity={aIn}
          />
          <Node
            x={300}
            y={120}
            w={250}
            h={92}
            label="Context"
            sub="bounded projection"
            opacity={aIn}
          />
          <Node
            x={650}
            y={120}
            w={220}
            h={92}
            label="Model"
            sub="stateless"
            dashed
            opacity={aIn}
          />
          <Node
            x={650}
            y={340}
            w={220}
            h={92}
            label="Tool batch"
            sub="plans + effects"
            opacity={aIn}
          />
          <Node
            x={960}
            y={340}
            w={210}
            h={92}
            label="Approval"
            sub="review once"
            amber
            opacity={aIn}
          />
          <Node
            x={1270}
            y={300}
            w={250}
            h={122}
            label="PostgreSQL"
            sub="durable state"
            store
            opacity={aIn}
          />
        </div>

        {/* Phase B — delegation */}
        <div style={{ position: "absolute", inset: 0, opacity: bIn * bOut }}>
          <svg
            width={1600}
            height={620}
            style={{ position: "absolute", inset: 0 }}
          >
            <Hairline d="M700 132 V180 H410 V250" progress={bIn} />
            <Hairline d="M700 132 V250" progress={bIn} />
            <Hairline d="M700 132 V180 H1110 V250" progress={bIn} />
            <Hairline d="M410 342 V410 H620 V450" progress={bIn} />
            <Hairline d="M760 342 V450" progress={bIn} />
            <Hairline d="M1110 342 V410 H880 V450" progress={bIn} />
            <Hairline d="M880 496 H1210" progress={bIn} />
            <Hairline
              d="M520 296 H650"
              progress={bIn}
              color="#3A3A38"
              dash="3 5"
            />
            <ArrowHead x={410} y={250} rotate={90} opacity={bIn} />
            <ArrowHead x={700} y={250} rotate={90} opacity={bIn} />
            <ArrowHead x={1110} y={250} rotate={90} opacity={bIn} />
            <ArrowHead x={620} y={450} rotate={90} opacity={bIn} />
            <ArrowHead x={760} y={450} rotate={90} opacity={bIn} />
            <ArrowHead x={880} y={450} rotate={90} opacity={bIn} />
            <ArrowHead x={1210} y={501} opacity={bIn} />
            <text
              x={716}
              y={198}
              fill={C.quiet}
              fontFamily={MONO}
              fontSize={15}
              letterSpacing={1.1}
              opacity={bIn}
            >
              agent_messages
            </text>
            <text
              x={585}
              y={284}
              fill={C.quiet}
              fontFamily={MONO}
              fontSize={14}
              letterSpacing={0.8}
              textAnchor="middle"
              opacity={bIn}
            >
              peer mailbox
            </text>
            <text
              x={1044}
              y={486}
              fill={C.quiet}
              fontFamily={MONO}
              fontSize={15}
              letterSpacing={1.1}
              opacity={bIn}
            >
              subtree usage
            </text>
          </svg>

          <Node
            x={560}
            y={40}
            w={280}
            h={92}
            label="Parent turn"
            sub="own claim"
            opacity={bIn}
          />
          <Node
            x={300}
            y={250}
            w={220}
            h={92}
            label="Child A"
            sub="own turn"
            opacity={bIn}
          />
          <Node
            x={650}
            y={250}
            w={220}
            h={92}
            label="Child B"
            sub="own turn"
            opacity={bIn}
          />
          <Node
            x={1000}
            y={250}
            w={220}
            h={92}
            label="Child C"
            sub="own turn"
            opacity={bIn}
          />
          <Node
            x={560}
            y={450}
            w={320}
            h={92}
            label="Delegation ledger"
            sub="task · result · team events"
            opacity={bIn}
          />
          <Node
            x={1210}
            y={440}
            w={250}
            h={122}
            label="PostgreSQL"
            sub="messages · ledger · usage"
            store
            opacity={bIn}
          />
        </div>
      </div>
    </AbsoluteFill>
  );
};
