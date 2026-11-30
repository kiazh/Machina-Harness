import React from "react";
import { Fonts } from "./fonts";
import { AbsoluteFill, Sequence, staticFile } from "remotion";
import { Audio } from "@remotion/media";
import { Opening } from "./scenes/Opening";
import { Notch } from "./scenes/Notch";
import { Work } from "./scenes/Work";
import { Architecture } from "./scenes/Architecture";
import { End } from "./scenes/End";
import { C, SANS } from "./theme";

export const Trailer: React.FC = () => {
  return (
    <AbsoluteFill style={{ background: C.black, fontFamily: SANS }}>
      <Fonts />
      <Audio src={staticFile("audio/ambient.m4a")} volume={1} />
      <Sequence from={0} durationInFrames={150}>
        <Opening duration={150} />
      </Sequence>
      <Sequence from={150} durationInFrames={210}>
        <Notch duration={210} />
      </Sequence>
      <Sequence from={360} durationInFrames={240}>
        <Work duration={240} />
      </Sequence>
      <Sequence from={600} durationInFrames={480}>
        <Architecture duration={480} />
      </Sequence>
      <Sequence from={1080} durationInFrames={270}>
        <End duration={270} />
      </Sequence>
    </AbsoluteFill>
  );
};
