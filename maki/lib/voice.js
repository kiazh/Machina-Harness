'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { homeDirectory } = require('./gateway');
const { spawnCollect } = require('./desktop');

const VOICE_ACCELERATOR = 'CommandOrControl+Shift+M';

function shortcutLabel(platform) {
  return platform === 'darwin' ? '⌘⇧M' : 'Ctrl+Shift+M';
}

function infoPlist() {
  return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleExecutable</key><string>MakiVoice</string>
  <key>CFBundleIdentifier</key><string>com.machina.maki.voice</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>Maki Voice</string>
  <key>CFBundleDisplayName</key><string>Maki Voice</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Maki listens only while you use the voice shortcut.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Maki turns your speech into text on this Mac.</string>
</dict>
</plist>
`;
}

function createVoiceManager({
  platform = process.platform,
  sourceRoot,
  env = process.env,
  onChange = () => {},
  onComplete = () => {},
  log = () => {},
  build = spawnCollect,
  spawnImpl = spawn,
} = {}) {
  const root = sourceRoot || path.resolve(__dirname, '..');
  const home = homeDirectory(env);
  const supported = platform === 'darwin' || platform === 'win32';
  const label = shortcutLabel(platform);
  const state = {
    active: false,
    starting: false,
    finishing: false,
    transcript: '',
    error: '',
    permission: '',
  };
  let session = null;
  let pendingStart = null;
  let cancelRequested = false;
  let readyPromise = null;
  let disposed = false;

  function snapshot() {
    return {
      supported,
      accelerator: VOICE_ACCELERATOR,
      shortcut: label,
      active: state.active,
      starting: state.starting,
      finishing: state.finishing,
      transcript: state.transcript,
      error: state.error,
      permission: state.permission,
    };
  }

  function emit() {
    try {
      onChange(snapshot());
    } catch {
      // UI subscribers must never break voice state
    }
  }

  function resetState() {
    state.active = false;
    state.starting = false;
    state.finishing = false;
    state.transcript = '';
    state.permission = '';
  }

  function macAppPaths() {
    const appDir = path.join(home, 'maki-bin', 'MakiVoice.app');
    return {
      appDir,
      binary: path.join(appDir, 'Contents', 'MacOS', 'MakiVoice'),
      plist: path.join(appDir, 'Contents', 'Info.plist'),
      signature: path.join(appDir, 'Contents', '_CodeSignature', 'CodeResources'),
    };
  }

  async function ensureMacApp() {
    const source = path.join(root, 'native', 'macos', 'MakiVoice.swift');
    const { appDir, binary, plist, signature } = macAppPaths();
    fs.mkdirSync(path.dirname(binary), { recursive: true, mode: 0o700 });
    const wantedPlist = infoPlist();
    let currentPlist = '';
    try {
      currentPlist = fs.readFileSync(plist, 'utf8');
    } catch {
      currentPlist = '';
    }
    if (currentPlist !== wantedPlist) fs.writeFileSync(plist, wantedPlist, { mode: 0o600 });
    let rebuild = currentPlist !== wantedPlist || !fs.existsSync(signature);
    try {
      const sourceStat = fs.statSync(source);
      const binaryStat = fs.statSync(binary);
      if (binaryStat.mtimeMs < sourceStat.mtimeMs || binaryStat.size < 10_000) rebuild = true;
    } catch {
      rebuild = true;
    }
    if (rebuild) {
      const buildResult = await build(
        '/usr/bin/swiftc',
        [
          '-O',
          '-swift-version',
          '5',
          '-framework',
          'Speech',
          '-framework',
          'AVFoundation',
          '-framework',
          'AppKit',
          source,
          '-o',
          binary,
        ],
        '',
        { timeoutMs: 120000 },
      );
      if (buildResult.code !== 0) {
        throw new Error(`swiftc failed: ${String(buildResult.stderr || buildResult.stdout).slice(-300)}`);
      }
      fs.chmodSync(binary, 0o755);
      const signResult = await build(
        '/usr/bin/codesign',
        ['--force', '--sign', '-', appDir],
        '',
        { timeoutMs: 30000 },
      );
      if (signResult.code !== 0) {
        log(`voice helper signing failed: ${String(signResult.stderr || '').slice(-160)}`);
      }
    }
    return { appDir, binary };
  }

  async function ensureReady() {
    if (!supported) throw new Error('Voice input is not supported on this platform.');
    if (!readyPromise) {
      readyPromise = (platform === 'darwin' ? ensureMacApp() : Promise.resolve({})).catch((error) => {
        readyPromise = null;
        throw error;
      });
    }
    return readyPromise;
  }

  function writeStopFlag(activeSession) {
    try {
      fs.writeFileSync(activeSession.stopPath, 'stop\n', { mode: 0o600 });
      return true;
    } catch {
      return false;
    }
  }

  function killHelper(activeSession) {
    if (!activeSession) return;
    try {
      if (platform === 'darwin') {
        const killer = spawnImpl('/usr/bin/pkill', ['-f', activeSession.outPath], { stdio: 'ignore' });
        killer.on?.('error', () => {});
      } else if (activeSession.child && !activeSession.child.killed) {
        activeSession.child.kill();
      }
    } catch {
      // best effort
    }
  }

  function cleanupSession(activeSession) {
    if (!activeSession) return;
    clearInterval(activeSession.pollTimer);
    clearTimeout(activeSession.timeoutTimer);
    clearTimeout(activeSession.stopTimer);
    try {
      fs.rmSync(activeSession.dir, { recursive: true, force: true });
    } catch {
      // optional cleanup
    }
  }

  function finish(result) {
    const activeSession = session;
    session = null;
    cleanupSession(activeSession);
    resetState();
    state.error = result.error || '';
    emit();
    try {
      onComplete({ ...result });
    } catch (error) {
      log(`voice complete handler failed: ${error.message}`);
    }
  }

  function readState(activeSession) {
    if (!fs.existsSync(activeSession.outPath)) return null;
    try {
      return JSON.parse(fs.readFileSync(activeSession.outPath, 'utf8'));
    } catch {
      return null;
    }
  }

  function poll(activeSession) {
    if (session !== activeSession) return;
    const now = Date.now();
    const payload = readState(activeSession);
    if (!payload) {
      if (now - activeSession.startedAt > 45000) {
        killHelper(activeSession);
        finish({ error: 'Voice helper did not start.', permission: '', transcript: '' });
      }
      return;
    }
    if (now - activeSession.startedAt > 55000) {
      killHelper(activeSession);
      finish({ transcript: state.transcript, error: state.transcript ? '' : 'Voice input timed out.' });
      return;
    }
    const text = typeof payload.transcript === 'string' ? payload.transcript.trim() : '';
    const previous = JSON.stringify([state.starting, state.finishing, state.transcript]);
    if (payload.state === 'starting') {
      state.starting = true;
    } else if (payload.state === 'listening') {
      state.starting = false;
      if (text) state.transcript = text;
    } else if (payload.state === 'finishing') {
      state.starting = false;
      state.finishing = true;
      if (text) state.transcript = text;
    } else if (payload.state === 'done') {
      if (text) state.transcript = text;
      finish({ transcript: state.transcript, error: '', permission: '' });
      return;
    } else if (payload.state === 'error') {
      const error = typeof payload.error === 'string' && payload.error ? payload.error : 'Voice input failed.';
      const permission = typeof payload.permission === 'string' ? payload.permission : '';
      finish({ transcript: state.transcript, error, permission });
      return;
    }
    if (JSON.stringify([state.starting, state.finishing, state.transcript]) !== previous) emit();
  }

  async function start() {
    if (!supported) {
      state.error = 'Voice input is not available on this platform.';
      emit();
      onComplete({ error: state.error, transcript: '', permission: '' });
      return snapshot();
    }
    if (state.active) return snapshot();
    cancelRequested = false;
    resetState();
    state.active = true;
    state.starting = true;
    state.error = '';
    emit();
    pendingStart = (async () => {
      try {
        await ensureReady();
      } catch (error) {
        log(`voice build failed: ${error.message}`);
        pendingStart = null;
        if (!cancelRequested) finish({ error: 'Voice input is not available on this device.', transcript: '', permission: '' });
        return;
      }
      if (cancelRequested || disposed) {
        pendingStart = null;
        resetState();
        emit();
        return;
      }
      const id = `${Date.now()}-${process.pid}`;
      const dir = path.join(home, 'voice', id);
      try {
        fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
      } catch {
        pendingStart = null;
        finish({ error: 'Could not start voice input.', transcript: '', permission: '' });
        return;
      }
      const outPath = path.join(dir, 'out.json');
      const stopPath = path.join(dir, 'stop.flag');
      const activeSession = {
        dir,
        outPath,
        stopPath,
        startedAt: Date.now(),
        child: null,
        pollTimer: null,
        timeoutTimer: null,
        stopTimer: null,
      };
      session = activeSession;
      pendingStart = null;
      if (platform === 'darwin') {
        const { appDir } = macAppPaths();
        const child = spawnImpl(
          '/usr/bin/open',
          [
            '-n',
            '-a',
            appDir,
            '--args',
            '--out',
            outPath,
            '--stop',
            stopPath,
            '--max-seconds',
            '30',
            '--silence',
            '1.5',
          ],
          { stdio: 'ignore' },
        );
        child?.on?.('error', (error) => {
          if (session === activeSession) {
            killHelper(activeSession);
            finish({ error: `Could not open voice helper: ${error.message}`, transcript: '' });
          }
        });
      } else if (platform === 'win32') {
        const script = path.join(root, 'native', 'windows', 'MakiVoice.ps1');
        const child = spawnImpl(
          'powershell.exe',
          [
            '-NoProfile',
            '-NonInteractive',
            '-ExecutionPolicy',
            'Bypass',
            '-File',
            script,
            '-Out',
            outPath,
            '-Stop',
            stopPath,
            '-MaxSeconds',
            '30',
            '-SilenceSeconds',
            '1.5',
          ],
          { stdio: 'ignore', windowsHide: true },
        );
        activeSession.child = child;
        child?.on?.('error', (error) => {
          if (session === activeSession) {
            killHelper(activeSession);
            finish({ error: `Could not start voice input: ${error.message}`, transcript: '' });
          }
        });
      }
      activeSession.pollTimer = setInterval(() => poll(activeSession), 120);
    })();
    return snapshot();
  }

  function stop() {
    if (!state.active) return snapshot();
    if (state.starting && !session) {
      cancelRequested = true;
      resetState();
      emit();
      onComplete({ cancelled: true, transcript: '', error: '' });
      return snapshot();
    }
    const activeSession = session;
    if (!activeSession) return snapshot();
    if (!state.finishing) {
      state.finishing = true;
      emit();
    }
    writeStopFlag(activeSession);
    clearTimeout(activeSession.stopTimer);
    activeSession.stopTimer = setTimeout(() => {
      if (session !== activeSession) return;
      killHelper(activeSession);
      const transcript = state.transcript;
      finish({
        transcript,
        error: transcript ? '' : 'Voice input timed out.',
        permission: '',
      });
    }, 4000);
    return snapshot();
  }

  function cancel() {
    cancelRequested = true;
    const activeSession = session;
    if (activeSession) {
      killHelper(activeSession);
      session = null;
      cleanupSession(activeSession);
    }
    resetState();
    emit();
    onComplete({ cancelled: true, transcript: '', error: '' });
    return snapshot();
  }

  function dispose() {
    disposed = true;
    cancelRequested = true;
    const activeSession = session;
    if (activeSession) {
      killHelper(activeSession);
      session = null;
      cleanupSession(activeSession);
    }
    resetState();
  }

  return {
    supported,
    accelerator: VOICE_ACCELERATOR,
    label,
    snapshot,
    start,
    stop,
    cancel,
    dispose,
    ensureReady,
    isActive: () => state.active,
    isStarting: () => state.starting,
  };
}

module.exports = { VOICE_ACCELERATOR, createVoiceManager, shortcutLabel };
