import React from "react";
import { Composition, Still } from "remotion";
import { Tour } from "./Tour";
import { ReadmeLoop, ReadmePoster } from "./ReadmeLoop";

export const RemotionRoot: React.FC = () => (
  <>
    <Composition id="HarnessTour" component={Tour} durationInFrames={2700} fps={30} width={1920} height={1080} />
    <Composition id="ReadmeLoop" component={ReadmeLoop} durationInFrames={270} fps={30} width={1200} height={675} />
    <Still id="ReadmePoster" component={ReadmePoster} width={1200} height={675} />
  </>
);
