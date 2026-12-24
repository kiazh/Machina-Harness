'use strict';

const { contextBridge, ipcRenderer } = require('electron');

function subscribe(channel, callback) {
  const listener = (_event, payload) => callback(payload);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
}

contextBridge.exposeInMainWorld('maki', {
  platform: process.platform,
  versions: { electron: process.versions.electron, chrome: process.versions.chrome },
  invoke: (channel, payload) => ipcRenderer.invoke(channel, payload),
  send: (channel, payload) => ipcRenderer.send(channel, payload),
  onState: (callback) => subscribe('maki:state', callback),
  onShell: (callback) => subscribe('maki:shell', callback),
  onPointer: (callback) => subscribe('maki:pointer', callback),
  onOverlayCommand: (callback) => subscribe('maki:overlay', callback),
  onOverlayAck: (callback) => subscribe('maki:overlay-ack', callback),
  onEffect: (callback) => subscribe('maki:effect', callback),
});
