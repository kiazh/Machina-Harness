import React from "react";
import { AbsoluteFill, Img, interpolate, staticFile, useCurrentFrame } from "remotion";
import { C, MONO, SANS } from "./theme";
import { Fonts } from "./fonts";
import { Frame, Kicker, Line, easeOut } from "./components";

const nodes = [
  { x: 80, label: "session", sub: "turn claim" },
  { x: 260, label: "turn", sub: "bounded" },
  { x: 440, label: "context", sub: "projection" },
  { x: 620, label: "model / tools", sub: "stateless" },
  { x: 800, label: "approval", sub: "review once" },
  { x: 1000, label: "PostgreSQL", sub: "durable state" },
];

export const ReadmeLoop: React.FC = () => {
  const f = useCurrentFrame();
  const line = interpolate(f, [20, 90], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const branch = interpolate(f, [80, 130], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const insets = interpolate(f, [185, 215], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const out = interpolate(f, [235, 258], [1, 0], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  return (
    <AbsoluteFill style={{ background: C.bg, fontFamily: SANS, color: C.white }}>
      <Fonts />
      <div style={{ position: "absolute", left: 64, top: 48 }}>
        <Kicker style={{ fontSize: 14 }}>self-hosted agent workbench</Kicker>
        <div style={{ marginTop: 12, fontSize: 94, lineHeight: 0.94, fontWeight: 600, letterSpacing: "-.05em" }}>Machina</div>
        <div style={{ marginTop: 18, fontFamily: MONO, fontSize: 20, color: C.muted }}>PostgreSQL owns the work.</div>
        <div style={{ marginTop: 4, fontFamily: MONO, fontSize: 20, color: C.muted }}>The model sees a bounded projection.</div>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: out }}>
        <svg width={1200} height={675} style={{ position: "absolute", inset: 0 }}>
          <Line d="M80 368 H 1130" p={line} />
          <Line d="M440 368 V 442 H 340" p={branch} color="#202020" />
          <Line d="M440 442 H 540" p={branch} color="#202020" />
          <Line d="M620 368 V 442 H 560" p={branch} color="#202020" />
          <Line d="M620 442 H 720" p={branch} color="#202020" />
        </svg>
        <div style={{ position: "absolute", inset: 0, opacity: line }}>
        {nodes.map((n) => (
          <React.Fragment key={n.label}>
            <div style={{ position: "absolute", left: n.x, top: 352, width: 10, height: 10, borderRadius: 5, background: C.muted }} />
            <div style={{ position: "absolute", left: n.x, top: 384, fontFamily: MONO, fontSize: 14, color: C.white }}>{n.label}</div>
            <div style={{ position: "absolute", left: n.x, top: 404, fontFamily: MONO, fontSize: 11, color: C.dim }}>{n.sub}</div>
          </React.Fragment>
        ))}
        <div style={{ position: "absolute", left: 340, top: 425, fontFamily: MONO, fontSize: 11, color: C.dim }}>memory / RSI</div>
        <div style={{ position: "absolute", left: 560, top: 425, fontFamily: MONO, fontSize: 11, color: C.dim }}>delegation / agent_messages</div>
        </div>

        <div style={{ position: "absolute", inset: 0, opacity: insets }}>
          <Frame style={{ left: 760, top: 512, width: 300, height: 128, borderRadius: 12 }}><Img src={staticFile("captures/tui-code-mono.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 0%" }} /></Frame>
          <Frame style={{ left: 1080, top: 512, width: 80, height: 120, borderRadius: 12 }}><Img src={staticFile("captures/maki-awake-now.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 0%" }} /></Frame>
          <div style={{ position: "absolute", left: 760, top: 648, fontFamily: MONO, fontSize: 10, letterSpacing: ".12em", color: C.dim }}>REAL TUI + NATIVE NOTCH</div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const ReadmePoster: React.FC = () => (
  <AbsoluteFill style={{ background: C.bg, fontFamily: SANS, color: C.white }}>
    <Fonts />
    <div style={{ position: "absolute", left: 64, top: 48 }}>
      <Kicker style={{ fontSize: 14 }}>self-hosted agent workbench</Kicker>
      <div style={{ marginTop: 12, fontSize: 94, lineHeight: 0.94, fontWeight: 600, letterSpacing: "-.05em" }}>Machina</div>
      <div style={{ marginTop: 18, fontFamily: MONO, fontSize: 20, color: C.muted }}>PostgreSQL owns the work.</div>
      <div style={{ marginTop: 4, fontFamily: MONO, fontSize: 20, color: C.muted }}>The model sees a bounded projection.</div>
    </div>
    <svg width={1200} height={675} style={{ position: "absolute", inset: 0 }}>
      <Line d="M80 368 H 1130" p={1} />
      <Line d="M440 368 V 442 H 340" p={1} color="#202020" /><Line d="M440 442 H 540" p={1} color="#202020" />
      <Line d="M620 368 V 442 H 560" p={1} color="#202020" /><Line d="M620 442 H 720" p={1} color="#202020" />
    </svg>
    {nodes.map((n) => (
      <React.Fragment key={n.label}>
        <div style={{ position: "absolute", left: n.x, top: 352, width: 10, height: 10, borderRadius: 5, background: C.muted }} />
        <div style={{ position: "absolute", left: n.x, top: 384, fontFamily: MONO, fontSize: 14, color: C.white }}>{n.label}</div>
        <div style={{ position: "absolute", left: n.x, top: 404, fontFamily: MONO, fontSize: 11, color: C.dim }}>{n.sub}</div>
      </React.Fragment>
    ))}
    <div style={{ position: "absolute", left: 340, top: 425, fontFamily: MONO, fontSize: 11, color: C.dim }}>memory / RSI</div>
    <div style={{ position: "absolute", left: 560, top: 425, fontFamily: MONO, fontSize: 11, color: C.dim }}>delegation / agent_messages</div>
    <Frame style={{ left: 760, top: 512, width: 300, height: 128, borderRadius: 12 }}><Img src={staticFile("captures/tui-code-mono.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 0%" }} /></Frame>
    <Frame style={{ left: 1080, top: 512, width: 80, height: 120, borderRadius: 12 }}><Img src={staticFile("captures/maki-awake-now.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 0%" }} /></Frame>
    <div style={{ position: "absolute", left: 760, top: 648, fontFamily: MONO, fontSize: 10, letterSpacing: ".12em", color: C.dim }}>REAL TUI + NATIVE NOTCH</div>
  </AbsoluteFill>
);
