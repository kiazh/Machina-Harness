import React from "react";
import { AbsoluteFill, Audio, Sequence, interpolate, staticFile, useCurrentFrame } from "remotion";
import { C, MONO, SANS } from "./theme";
import { Fonts } from "./fonts";
import { Arrow, Caption, Frame, Kicker, Line, Node, Shot, Sub, easeOut, useEnter, useFade } from "./components";

const fadeAt = (frame: number, a: number, b: number, c: number, d: number) =>
  Math.min(
    interpolate(frame, [a, b], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" }),
    interpolate(frame, [c, d], [1, 0], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" }),
  );

/* ---------- 0–6: opening ---------- */
const Opening: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const title = useEnter(4, 22, 14);
  const sub = useEnter(16, 22, 10);
  const line = interpolate(f, [30, 110], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const fade = useFade(0, 8, duration - 12, duration);
  const nodes = [
    { x: 160, label: "session", sub: "turn claim" },
    { x: 500, label: "turn", sub: "bounded" },
    { x: 840, label: "context", sub: "projection" },
    { x: 1180, label: "model / tools", sub: "stateless" },
    { x: 1520, label: "PostgreSQL", sub: "durable" },
  ];
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <Kicker style={{ position: "absolute", left: 120, top: 90 }}>00 / harness</Kicker>
      <div style={{ ...title, position: "absolute", left: 116, top: 190 }}>
        <Caption size={150}>Machina</Caption>
        <Sub style={{ marginTop: 16, fontSize: 28 }}>A durable agent harness.</Sub>
      </div>
      <div style={{ ...sub, position: "absolute", left: 120, top: 520 }}>
        <div style={{ fontFamily: SANS, fontSize: 38, color: C.white }}>PostgreSQL owns the work.</div>
        <div style={{ fontFamily: MONO, fontSize: 24, color: C.muted, marginTop: 10 }}>The model sees a bounded projection.</div>
      </div>
      <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
        <Line d="M160 820 H 1520" p={line} />
        <Line d="M840 820 V 740 H 760" p={line} color="#202020" />
        <Line d="M840 740 H 930" p={line} color="#202020" />
        <Line d="M1180 820 V 900 H 160 V 846" p={line} color="#202020" />
        <Arrow x={160} y={846} rot={-90} color={C.line} opacity={line} />
        {nodes.map((n, i) => (
          <g key={n.label} opacity={line}>
            <circle cx={n.x} cy={820} r={3} fill={C.muted} />
            <text x={n.x} y={862} fill={C.dim} fontFamily={MONO} fontSize={18} letterSpacing={1}>{n.label}</text>
            <text x={n.x} y={888} fill={C.quiet} fontFamily={MONO} fontSize={13}>{n.sub}</text>
          </g>
        ))}
        <g opacity={line}>
          <text x={760} y={716} fill={C.quiet} fontFamily={MONO} fontSize={13}>memory / approvals</text>
          <text x={900} y={930} fill={C.quiet} fontFamily={MONO} fontSize={13}>durable state</text>
        </g>
      </svg>
    </AbsoluteFill>
  );
};

/* ---------- 6–22: workbench ---------- */
const Workbench: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const fade = useFade(0, 8, duration - 12, duration);
  const beat = (a: number, b: number, c: number, d: number) => fadeAt(f, a, b, c, d);
  const tui = beat(0, 12, 100, 112);
  const review = beat(116, 130, 220, 232);
  const keys = beat(236, 250, 338, 350);
  const sessions = beat(354, 368, 468, 478);
  const head = useEnter(6, 20, 10);
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <Kicker style={{ position: "absolute", left: 120, top: 80 }}>01 / terminal workbench</Kicker>
      <div style={{ position: "absolute", inset: 0, opacity: tui, display: f < 116 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 150, width: 480 }}>
          <Caption size={64}>Terminal workbench.</Caption>
          <Sub style={{ marginTop: 16 }}>Editor. LSP. Problems. Sessions.</Sub>
          <div style={{ marginTop: 34, fontFamily: MONO, fontSize: 15, lineHeight: 2, color: C.dim }}>
            <div>tabs · session · status</div>
            <div>editor · language intelligence</div>
            <div>changes · keys · activity</div>
          </div>
        </div>
        <Frame style={{ left: 760, top: 92, width: 1000, height: 32 }}><Shot src="tui-tabs-mono.png" fit="contain" pos="50% 50%" /></Frame>
        <Frame style={{ left: 760, top: 190, width: 900, height: 450 }}><Shot src="tui-code-mono.png" fit="contain" pos="50% 50%" /></Frame>
        <Frame style={{ left: 760, top: 674, width: 1000, height: 40 }}><Shot src="tui-status-mono.png" fit="cover" pos="0% 50%" /></Frame>
        <div style={{ position: "absolute", left: 760, top: 730, fontFamily: MONO, fontSize: 15, color: C.dim }}>real mono TUI · internal/evals/ragas_gate.py</div>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: review, display: f >= 116 && f < 236 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 150, width: 480 }}>
          <Caption size={58}>Changes, reviewed.</Caption>
          <Sub style={{ marginTop: 14 }}>Prompt-centric diff · findings.</Sub>
        </div>
        <Frame style={{ left: 560, top: 290, width: 1200, height: 448 }}><Shot src="review-mono.png" fit="contain" pos="50% 50%" /></Frame>
        <div style={{ position: "absolute", left: 560, top: 754, fontFamily: MONO, fontSize: 15, color: C.dim }}>archived terminal review card · demo data</div>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: keys, display: f >= 236 && f < 354 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 150, width: 480 }}>
          <Caption size={64}>Keys.</Caption>
          <Sub style={{ marginTop: 14 }}>The real key map.</Sub>
        </div>
        <Frame style={{ left: 620, top: 240, width: 1100, height: 500, padding: "26px 32px", background: C.black }}>
          <div style={{ fontFamily: MONO, fontSize: 14, letterSpacing: ".16em", color: C.muted }}>KEYBOARD · REAL KEY MAP</div>
          {[
            ["Alt+←/→", "Activity · Chat · Changes"],
            ["Ctrl+P", "Quick open"],
            ["Alt+E", "Files"],
            ["Esc×2", "Stop reply"],
            ["Ctrl+L", "Clear chat"],
          ].map(([k, v]) => (
            <div key={k} style={{ display: "grid", gridTemplateColumns: "300px 1fr", padding: "22px 0", borderBottom: `1px solid ${C.line}`, alignItems: "baseline" }}>
              <span style={{ fontFamily: MONO, fontSize: 32, color: C.white }}>{k}</span>
              <span style={{ fontFamily: SANS, fontSize: 26, color: C.secondary }}>{v}</span>
            </div>
          ))}
        </Frame>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: sessions, display: f >= 354 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 150, width: 480 }}>
          <Caption size={64}>One engine.</Caption>
          <Sub style={{ marginTop: 14 }}>Activity · Chat · Changes · Keys.</Sub>
        </div>
        <Frame style={{ left: 620, top: 260, width: 1100, height: 460, padding: "28px 34px", background: C.black }}>
          {[
            ["SESSIONS", "durable claims · cursors · devices"],
            ["AGENTS", "child sessions · delegation ledger"],
            ["SHELLS", "bounded output · exact retention"],
            ["TOOLS", "canonical actions · approvals"],
          ].map(([k, v], i) => (
            <div key={k} style={{ display: "flex", justifyContent: "space-between", padding: "24px 0", borderBottom: i === 3 ? "none" : `1px solid ${C.line}` }}>
              <span style={{ fontFamily: MONO, fontSize: 22, color: C.white, letterSpacing: ".14em" }}>{k}</span>
              <span style={{ fontFamily: MONO, fontSize: 18, color: C.muted }}>{v}</span>
            </div>
          ))}
        </Frame>
        <div style={{ position: "absolute", left: 620, top: 752, fontFamily: MONO, fontSize: 15, color: C.dim }}>same turn engine · same session</div>
      </div>
    </AbsoluteFill>
  );
};

/* ---------- 22–38: runtime ---------- */
const Runtime: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const fade = useFade(0, 8, duration - 12, duration);
  const phaseA = fadeAt(f, 0, 10, 220, 232);
  const phaseB = fadeAt(f, 238, 252, duration - 12, duration - 2);
  const draw = (a: number, b: number) => interpolate(f, [a, b], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const head = useEnter(4, 20, 10);
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <Kicker style={{ position: "absolute", left: 120, top: 70 }}>02 / agent runtime</Kicker>
      <div style={{ ...head, position: "absolute", left: 116, top: 120 }}>
        <Caption size={58}>PostgreSQL owns the work.</Caption>
        <Sub style={{ marginTop: 10 }}>The model sees a bounded projection.</Sub>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: phaseA, display: f < 236 ? "block" : "none" }}>
        <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
          <g>
            <Line d="M320 500 H 400" p={draw(20, 40)} />
            <Line d="M680 500 H 760" p={draw(35, 55)} />
            <Line d="M980 500 H 1060" p={draw(50, 70)} />
            <Line d="M1220 590 V 650" p={draw(65, 85)} />
            <Line d="M1460 700 H 1540 V 630" p={draw(80, 100)} />
            <Line d="M1740 620 V 850 H 620 V 590" p={draw(90, 130)} color="#202020" />
            <Arrow x={400} y={500} opacity={draw(20, 40) > .9 ? 1 : 0} />
            <Arrow x={760} y={500} opacity={draw(35, 55) > .9 ? 1 : 0} />
            <Arrow x={1060} y={500} opacity={draw(50, 70) > .9 ? 1 : 0} />
            <Arrow x={1220} y={650} rot={90} opacity={draw(65, 85) > .9 ? 1 : 0} />
            <Arrow x={1540} y={630} rot={-90} opacity={draw(80, 100) > .9 ? 1 : 0} />
          </g>
          <text x={960} y={880} fill={C.quiet} fontFamily={MONO} fontSize={14} textAnchor="middle" opacity={draw(90, 130)}>durable state · next projection</text>
        </svg>
        <Node x={100} y={450} w={220} h={100} label="Session" sub="sessions · turn claim" opacity={phaseA} />
        <Node x={400} y={450} w={280} h={100} label="Context" sub="context_chunks · projection" opacity={phaseA} />
        <Node x={760} y={450} w={220} h={100} label="Model" sub="stateless" dashed opacity={phaseA} />
        <Node x={1060} y={450} w={240} h={100} label="Tools" sub="tool_artifacts · effects" opacity={phaseA} />
        <Node x={1060} y={650} w={240} h={100} label="Approval" sub="permission_approvals" amber opacity={phaseA} />
        <Node x={1540} y={560} w={280} h={140} label="PostgreSQL" sub="durable state" opacity={phaseA} />
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: phaseB, transform: "translateY(100px)", display: f >= 236 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 200, fontFamily: MONO, fontSize: 24, color: C.muted }}>Memory, RSI, delegation.</div>
        <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
          <g>
            <Line d="M960 220 V 280 H 600 V 340" p={draw(250, 280)} />
            <Line d="M960 220 V 340" p={draw(250, 280)} />
            <Line d="M960 220 V 280 H 1320 V 340" p={draw(250, 280)} />
            <Line d="M600 420 V 480 H 820 V 520" p={draw(270, 300)} color="#202020" />
            <Line d="M960 420 V 520" p={draw(270, 300)} color="#202020" />
            <Line d="M1320 420 V 480 H 1100 V 520" p={draw(270, 300)} color="#202020" />
            <Line d="M960 610 H 1300 V 600" p={draw(290, 320)} />
            <Line d="M300 610 H 1300" p={draw(300, 330)} color="#202020" />
            <Line d="M720 380 H 840" p={draw(260, 290)} dash="3 5" color="#3a3a3a" />
          </g>
          <text x={720} y={365} fill={C.quiet} fontFamily={MONO} fontSize={13}>peer mailbox</text>
        </svg>
        <Node x={820} y={140} w={280} h={80} label="Parent turn" sub="sessions · own claim" opacity={phaseB} />
        <Node x={500} y={340} w={200} h={80} label="Child A" sub="own turn" opacity={phaseB} />
        <Node x={860} y={340} w={200} h={80} label="Child B" sub="own turn" opacity={phaseB} />
        <Node x={1220} y={340} w={200} h={80} label="Child C" sub="own turn" opacity={phaseB} />
        <Node x={820} y={520} w={280} h={90} label="Ledger" sub="agent_messages · team events" opacity={phaseB} />
        <Node x={1300} y={540} w={280} h={120} label="PostgreSQL" sub="messages · ledger · usage" opacity={phaseB} />
        <Node x={160} y={520} w={280} h={90} label="Memory / RSI" sub="memories · memory_graph" opacity={phaseB} />
        <div style={{ position: "absolute", left: 120, top: 700, width: 700, fontFamily: MONO, fontSize: 16, color: C.dim, lineHeight: 1.8 }}>
          child sessions · delegation_peer_messages<br />delegation_team_events · llm_usage
        </div>
      </div>
    </AbsoluteFill>
  );
};

/* ---------- 38–54: Maki ---------- */
const Maki: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const fade = useFade(0, 8, duration - 12, duration);
  const beat = (a: number, b: number, c: number, d: number) => fadeAt(f, a, b, c, d);
  const now = beat(0, 10, 100, 112);
  const talk = beat(114, 126, 220, 232);
  const world = beat(234, 246, 338, 350);
  const voice = beat(352, 364, duration - 12, duration - 2);
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <Kicker style={{ position: "absolute", left: 120, top: 80 }}>03 / agent surface</Kicker>

      {f < 112 && (<div style={{ position: "absolute", inset: 0 }}>
        <div style={{ position: "absolute", left: 120, top: 240, width: 700 }}>
          <Caption size={62}>The agent is part<br />of the workbench.</Caption>
          <Sub style={{ marginTop: 16 }}>Same engine. Native notch.</Sub>
          <div style={{ marginTop: 26, fontFamily: MONO, fontSize: 16, color: C.dim, lineHeight: 1.9 }}>awake now · spotify · google calendar</div>
        </div>
        <Frame style={{ left: 1100, top: 90, width: 520, height: 750, borderRadius: 24 }}><Shot src="maki-awake-now.png" fit="contain" pos="50% 0%" /></Frame>
      </div>)}

      {f >= 114 && f < 232 && (<div style={{ position: "absolute", inset: 0 }}>
        <div style={{ position: "absolute", left: 120, top: 220 }}>
          <Caption size={62}>Talk. Work.<br />His world.</Caption>
          <Sub style={{ marginTop: 16 }}>One conversation, durable work.</Sub>
        </div>
        <Frame style={{ left: 760, top: 100, width: 460, height: 680, borderRadius: 20 }}><Shot src="maki-talk.png" fit="contain" pos="50% 0%" /></Frame>
        <Frame style={{ left: 1260, top: 100, width: 460, height: 680, borderRadius: 20 }}><Shot src="maki-work-crop.png" fit="contain" pos="50% 0%" /></Frame>
      </div>)}

      {f >= 234 && f < 350 && (<div style={{ position: "absolute", inset: 0 }}>
        <div style={{ position: "absolute", left: 120, top: 220, width: 700 }}>
          <Caption size={60}>Memory,<br />a self-model.</Caption>
          <Sub style={{ marginTop: 16 }}>Approvals hold the exact action.</Sub>
        </div>
        <Frame style={{ left: 1000, top: 90, width: 560, height: 720, borderRadius: 22 }}><Shot src="maki-world.png" fit="contain" pos="50% 0%" /></Frame>
        <Frame style={{ left: 120, top: 700, width: 760, height: 112, borderRadius: 12 }}><Shot src="maki-approvals.png" fit="contain" pos="50% 50%" /></Frame>
      </div>)}

      {f >= 352 && (<div style={{ position: "absolute", inset: 0 }}>
        <div style={{ position: "absolute", left: 120, top: 240, width: 720 }}>
          <Caption size={66}>Voice, when<br />you want it.</Caption>
          <Sub style={{ marginTop: 18 }}>On-device dictation. Same engine.</Sub>
        </div>
        <Frame style={{ left: 1040, top: 300, width: 620, height: 260, borderRadius: 20, padding: "28px 32px" }}>
          <div style={{ fontFamily: MONO, fontSize: 14, letterSpacing: ".14em", color: C.muted }}>PUSH TO TALK</div>
          <div style={{ marginTop: 22, fontFamily: MONO, fontSize: 40, color: C.white }}>Hold ⌘`. Speak. Release.</div>
          <div style={{ marginTop: 20, fontFamily: SANS, fontSize: 22, color: C.secondary }}>The notch is a surface, not a second brain.</div>
        </Frame>
        <Frame style={{ left: 1040, top: 600, width: 620, height: 76, borderRadius: 14 }}><Shot src="maki-awake-compact.png" fit="contain" pos="50% 50%" /></Frame>
        <div style={{ position: "absolute", left: 1040, top: 700, display: "flex", alignItems: "center", gap: 10, fontFamily: MONO, fontSize: 16, color: C.muted }}><span style={{ width: 7, height: 7, borderRadius: 4, background: C.amber }} />LISTENING STATE · AMBER</div>
      </div>)}
    </AbsoluteFill>
  );
};

/* ---------- 54–70: proof ---------- */
const Proof: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const fade = useFade(0, 8, duration - 12, duration);
  const hotel = fadeAt(f, 0, 10, 160, 172);
  const route = fadeAt(f, 176, 190, 300, 306);
  const workers = fadeAt(f, 306, 320, duration - 12, duration - 2);
  const rows = [
    ["Vail sta Takenotsuka", "Double, private bath/kitchenette", "US$155", "booking.com/hotel/jp/vuerusta-zhu-nozhong"],
    ["japan house itabashi", "Standard Twin, private bath/kitchen", "US$160", "booking.com/hotel/jp/japan-house-itabashi"],
    ["Hotel Sting", "Standard King, 38 m²", "US$165", "booking.com/hotel/jp/sting"],
    ["Sleep Inn Gotanda", "Double, private bath", "US$166", "booking.com/hotel/jp/sleep-inn-gotanda"],
    ["Exquisite business hotel Bella", "Double with private bathroom, 15 m²", "US$198", "booking.com/hotel/jp/bella-toshima-city1"],
  ];
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <Kicker style={{ position: "absolute", left: 120, top: 70 }}>04 / real work</Kicker>

      <div style={{ position: "absolute", inset: 0, opacity: hotel, display: f < 176 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 120 }}>
          <Caption size={58}>It actually does the work.</Caption>
          <Sub style={{ marginTop: 10 }}>One worker turn. Five live property pages.</Sub>
        </div>
        <div style={{ position: "absolute", right: 120, top: 130, fontFamily: MONO, fontSize: 16, textAlign: "right", color: C.muted }}>351 S · 5 URLS<br /><span style={{ color: C.dim }}>READ 2026-11-30</span></div>
        <div style={{ position: "absolute", left: 120, top: 240, width: 1680 }}>
          <div style={{ display: "grid", gridTemplateColumns: "56px 1fr 280px", paddingBottom: 10, borderBottom: `1px solid ${C.line}`, fontFamily: MONO, fontSize: 13, letterSpacing: ".16em", color: C.muted }}>
            <div>#</div><div>HOTEL / ROOM</div><div style={{ textAlign: "right" }}>TOTAL · 2 NIGHTS</div>
          </div>
          {rows.map(([name, room, total, src], i) => (
            <div key={name} style={{ display: "grid", gridTemplateColumns: "56px 1fr 280px", padding: "15px 0", borderBottom: `1px solid #202020` }}>
              <div style={{ fontFamily: MONO, fontSize: 12, color: C.dim, paddingTop: 7 }}>{String(i + 1).padStart(2, "0")}</div>
              <div>
                <div style={{ fontFamily: SANS, fontSize: 27, fontWeight: 600, letterSpacing: "-.02em", color: C.white }}>{name}</div>
                <div style={{ fontFamily: MONO, fontSize: 14, color: C.muted, marginTop: 3 }}>{room}</div>
                <div style={{ fontFamily: MONO, fontSize: 12, color: C.dim, marginTop: 5 }}>{src}</div>
              </div>
              <div style={{ fontFamily: MONO, fontSize: 28, textAlign: "right", color: C.white }}>{total}</div>
            </div>
          ))}
        </div>
        <div style={{ position: "absolute", left: 120, top: 870, fontFamily: MONO, fontSize: 14, color: C.dim }}>Prices read 2026-11-30 · live availability · no booking submitted</div>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: route, display: f >= 176 && f < 306 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 150 }}>
          <Caption size={58}>Terminal-first route.</Caption>
          <Sub style={{ marginTop: 12 }}>No browser app. No booking submitted.</Sub>
        </div>
        <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
          <Line d="M380 560 H 620" p={1} /><Line d="M840 560 H 1080" p={1} /><Line d="M1300 560 H 1540" p={1} />
          <Arrow x={620} y={560} /><Arrow x={1080} y={560} /><Arrow x={1540} y={560} />
        </svg>
        {[
          [200, "HTTP", "static / API · 200"],
          [660, "HTTP 202", "bot challenge"],
          [1120, "Chromium", "bounded escalation"],
          [1580, "5 pages", "property totals"],
        ].map(([x, t, s]) => (
          <Node key={String(t)} x={Number(x)} y={510} w={220} h={100} label={String(t)} sub={String(s)} />
        ))}
        <div style={{ position: "absolute", left: 120, top: 720, fontFamily: MONO, fontSize: 16, color: C.dim }}>terminal → headless browser → named hotels → exact totals</div>
      </div>

      <div style={{ position: "absolute", inset: 0, opacity: workers, display: f >= 306 ? "block" : "none" }}>
        <div style={{ position: "absolute", left: 120, top: 150 }}>
          <Caption size={58}>Delegation with a ledger.</Caption>
          <Sub style={{ marginTop: 12 }}>Three workers. One combined report.</Sub>
        </div>
        <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
          <Line d="M960 260 V 330 H 620 V 380" p={1} /><Line d="M960 260 V 380" p={1} /><Line d="M960 260 V 330 H 1300 V 380" p={1} />
          <Line d="M620 460 V 520 H 860 V 560" p={1} /><Line d="M960 460 V 560" p={1} /><Line d="M1300 460 V 520 H 1060 V 560" p={1} />
          <Line d="M960 650 H 1320 V 620" p={1} />
        </svg>
        <Node x={820} y={180} w={280} h={80} label="Parent" sub="own turn" />
        <Node x={520} y={380} w={200} h={80} label="Worker A" sub="agent_messages" />
        <Node x={860} y={380} w={200} h={80} label="Worker B" sub="agent_messages" />
        <Node x={1200} y={380} w={200} h={80} label="Worker C" sub="agent_messages" />
        <Node x={820} y={560} w={280} h={90} label="Ledger" sub="team events · usage" />
        <Node x={1320} y={540} w={280} h={120} label="PostgreSQL" sub="messages · ledger" />
      </div>
    </AbsoluteFill>
  );
};

/* ---------- 70–82: layers ---------- */
const Layers: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const fade = useFade(0, 8, duration - 10, duration);
  const line = interpolate(f, [20, 80], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <Kicker style={{ position: "absolute", left: 120, top: 70 }}>05 / one system</Kicker>
      <div style={{ position: "absolute", left: 120, top: 120 }}>
        <Caption size={56}>Every surface, one engine.</Caption>
        <Sub style={{ marginTop: 10 }}>TUI · CLI · HTTP/SSE · MCP/ACP · mobile · notch</Sub>
      </div>
      <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
        <Line d="M960 390 V 470" p={line} /><Line d="M960 550 V 630" p={line} /><Line d="M960 710 V 790" p={line} />
      </svg>
      <div style={{ position: "absolute", left: 120, top: 330, display: "grid", gridTemplateColumns: "repeat(6, 1fr)", gap: 12, width: 1680 }}>
        {["TUI", "CLI", "HTTP/SSE", "MCP/ACP", "MOBILE", "NOTCH"].map((s) => (
          <div key={s} style={{ height: 60, border: `1px solid ${C.line}`, borderRadius: 10, background: C.card, display: "flex", alignItems: "center", justifyContent: "center", fontFamily: MONO, fontSize: 18, letterSpacing: ".12em", color: C.muted }}>{s}</div>
        ))}
      </div>
      <Node x={120} y={470} w={1680} h={80} label="TurnLifecycle · TurnEngine" sub="claim · project · act · settle · release" opacity={line} />
      <div style={{ position: "absolute", left: 120, top: 630, display: "flex", gap: 14, width: 1680 }}>
        {["Context", "Memory / RSI", "Tools", "Permissions", "Review / OpenSpec"].map((s) => (
          <div key={s} style={{ flex: 1, height: 80, border: `1px solid ${C.line}`, borderRadius: 10, background: C.card, display: "flex", alignItems: "center", justifyContent: "center", fontFamily: MONO, fontSize: 16, color: C.muted }}>{s}</div>
        ))}
      </div>
      <Node x={120} y={790} w={1680} h={80} label="PostgreSQL" sub="durable state · pgvector" opacity={line} />
      <div style={{ position: "absolute", left: 120, top: 910, fontFamily: MONO, fontSize: 15, color: C.dim }}>Problems · review · OpenSpec · hosting edge · operator-run</div>
    </AbsoluteFill>
  );
};

/* ---------- 82–90: recap ---------- */
const CLOSING_X = [120, 540, 960, 1380, 1800];
const CLOSING_LABELS = ["TUI", "engine", "PostgreSQL", "notch", "mobile"];

const Closing: React.FC<{ duration: number }> = ({ duration }) => {
  const f = useCurrentFrame();
  const fade = interpolate(f, [0, 12], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const line = interpolate(f, [20, 90], [0, 1], { easing: easeOut, extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  return (
    <AbsoluteFill style={{ opacity: fade }}>
      <div style={{ position: "absolute", left: 120, top: 220 }}>
        <Caption size={96}>One harness.<br />Every surface.</Caption>
        <Sub style={{ marginTop: 20, fontSize: 26 }}>A durable agent harness.</Sub>
      </div>
      <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
        <Line d="M120 780 H 1800" p={line} />
        {CLOSING_X.map((x) => <circle key={x} cx={x} cy={780} r={3} fill={C.muted} opacity={line} />)}
      </svg>
      <div style={{ position: "absolute", inset: 0, fontFamily: MONO, fontSize: 18, color: C.dim }}>
        {CLOSING_LABELS.map((label, i) => (
          <span key={label} style={{ position: "absolute", left: CLOSING_X[i], top: 810, transform: "translateX(-50%)", opacity: line }}>{label}</span>
        ))}
      </div>
      {/* Stop above line 18 so the inset ends on a complete line, not a crop. */}
      <Frame style={{ left: 1080, top: 240, width: 560, height: 242, borderRadius: 14, opacity: line }}><Shot src="tui-code-mono.png" fit="cover" pos="50% 0%" /></Frame>
      <Frame style={{ left: 1690, top: 270, width: 190, height: 266, borderRadius: 16, opacity: line }}><Shot src="maki-awake-now.png" fit="cover" pos="50% 0%" /></Frame>
    </AbsoluteFill>
  );
};

export const Tour: React.FC = () => (
  <AbsoluteFill style={{ background: C.bg, fontFamily: SANS, color: C.white }}>
    <Fonts />
    <Audio src={staticFile("audio/ambient.m4a")} volume={0.9} />
    <Sequence from={0} durationInFrames={180}><Opening duration={180} /></Sequence>
    <Sequence from={180} durationInFrames={480}><Workbench duration={480} /></Sequence>
    <Sequence from={660} durationInFrames={480}><Runtime duration={480} /></Sequence>
    <Sequence from={1140} durationInFrames={480}><Maki duration={480} /></Sequence>
    <Sequence from={1620} durationInFrames={480}><Proof duration={480} /></Sequence>
    <Sequence from={2100} durationInFrames={360}><Layers duration={360} /></Sequence>
    <Sequence from={2460} durationInFrames={240}><Closing duration={240} /></Sequence>
  </AbsoluteFill>
);
