import React, { useEffect, useState } from "react";
import { cancelRender, continueRender, delayRender, staticFile } from "remotion";

const faces = [
  ["Machina Sans", "inter-400.woff2", "400"],
  ["Machina Sans", "inter-500.woff2", "500"],
  ["Machina Sans", "inter-600.woff2", "600"],
  ["Machina Sans", "inter-700.woff2", "700"],
  ["Machina Mono", "plex-mono-400.woff2", "400"],
  ["Machina Mono", "plex-mono-500.woff2", "500"],
] as const;

export const Fonts: React.FC = () => {
  const [handle] = useState(() => delayRender("Loading local fonts"));

  useEffect(() => {
    let cancelled = false;
    Promise.all(
      faces.map(async ([family, file, weight]) => {
        const data = await fetch(staticFile(`fonts/${file}`)).then((r) =>
          r.arrayBuffer(),
        );
        const face = new FontFace(family, data, { weight });
        await face.load();
        (document.fonts as unknown as { add: (f: FontFace) => void }).add(face);
      }),
    )
      .then(() => {
        if (!cancelled) continueRender(handle);
      })
      .catch((err) => cancelRender(err));
    return () => {
      cancelled = true;
    };
  }, [handle]);

  return null;
};
