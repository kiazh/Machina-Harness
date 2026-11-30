import React from "react";
import { Composition, Still } from "remotion";
import { Trailer } from "./Trailer";
import { Poster } from "./Poster";
import { Loop } from "./Loop";

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="Trailer"
        component={Trailer}
        durationInFrames={1350}
        fps={30}
        width={1920}
        height={1080}
      />
      <Still id="Poster" component={Poster} width={1200} height={630} />
      <Composition
        id="Loop"
        component={Loop}
        durationInFrames={210}
        fps={30}
        width={1200}
        height={675}
      />
    </>
  );
};
