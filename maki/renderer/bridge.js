'use strict';

(() => {
  const tauri = window.__TAURI__;
  if (!tauri || !tauri.core || !tauri.event) return;

  const platformText = String(navigator.platform || '').toLowerCase();
  const platform = platformText.includes('win') ? 'win32' : (platformText.includes('mac') ? 'darwin' : 'linux');

  function subscribe(event, callback) {
    let active = true;
    let unlisten = null;
    tauri.event.listen(event, (message) => {
      if (active) callback(message.payload);
    }).then((fn) => {
      unlisten = fn;
      if (!active) fn();
    }).catch(() => {});
    return () => {
      active = false;
      if (unlisten) unlisten();
    };
  }

  function report(message) {
    try {
      tauri.core.invoke('maki_log', { message: String(message).slice(0, 700) }).catch(() => {});
    } catch {
      // logging is best-effort
    }
  }
  window.addEventListener('error', (event) => report(`error: ${event.message || 'script error'}`));
  window.addEventListener('unhandledrejection', (event) => report(`rejection: ${event.reason && event.reason.message ? event.reason.message : event.reason}`));

  window.maki = {
    platform,
    invoke: (channel, payload) => tauri.core.invoke('maki_invoke', { channel, payload: payload ?? {} }),
    send: (channel, payload) => {
      tauri.core.invoke('maki_send', { channel, payload: payload ?? {} }).catch(() => {});
    },
    onState: (callback) => subscribe('maki:state', callback),
    onShell: (callback) => subscribe('maki:shell', callback),
    onPointer: (callback) => subscribe('maki:pointer', callback),
    onOverlayCommand: (callback) => subscribe('maki:overlay', callback),
    onOverlayAck: (callback) => subscribe('maki:overlay-ack', callback),
    onEffect: (callback) => subscribe('maki:effect', callback),
  };
})();
