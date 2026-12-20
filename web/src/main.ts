import "./styles.css";
import { MachinaApp } from "./app.ts";

declare global {
  interface Window {
    __machinaApp?: MachinaApp;
  }
}

const root = document.getElementById("app");
if (root) {
  const app = new MachinaApp(root);
  // Expose for debugging and browser-driven acceptance checks; carries no secrets.
  window.__machinaApp = app;
  if (import.meta.env.PROD && "serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => {
        // Installability is optional; the app works without a service worker.
      });
    });
  }
}
