// OMORAY PITWALL — Electron main process
// 最重要設定：backgroundThrottling:false
//   → iRacingがフルスクリーンで前面に来てウィンドウが裏に回っても、
//     タイマー・音声・JSが絞られず動き続ける（=ブラウザの「裏で死ぬ」問題の解決）
const { app, BrowserWindow, session, shell, ipcMain, screen, globalShortcut, Menu, dialog } = require('electron');
const path = require('path');
const fs = require('fs');
const net = require('net');
const https = require('https');
const { spawn, execFile } = require('child_process');

const LATEST_EXE_URL = 'https://github.com/eebei/english-voice-app/releases/download/desktop-latest/OMORAY-PITWALL-Setup-latest.exe';
const RELEASE_API_URL = 'https://api.github.com/repos/eebei/english-voice-app/releases/tags/desktop-latest';
// Store/MSIX版の更新はMicrosoft Storeが管理する。GitHubの未署名NSISへ誘導すると
// Smart App Control対策を壊すため、Store実行時は独自更新ゲートを使わない。
const IS_WINDOWS_STORE = process.windowsStore === true;

// ★音声の自動再生を常に許可：TTSはfetch後の非同期コールバックで鳴らすため、
//   デフォルト（ユーザー操作直後のみ許可）だとブロックされ無音になる。
app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');

// ── 多重起動を禁止（2つ目のexe＝bridgeポート8765の奪い合い→接続エラー・オーバーレイのダブりの元）──
//   すでに動いていたら、この新しいプロセスは即終了し、既存の窓を前に出す。
const gotSingleLock = app.requestSingleInstanceLock();
if (!gotSingleLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (win && !win.isDestroyed()) { if (win.isMinimized()) win.restore(); win.show(); win.focus(); }
  });
}

// 既にbridgeがport8765で動いているか確認（重複起動＝点滅の原因を防ぐ）
// 古い/ゾンビのbridgeを掃除（前回のアプリ実行残り・昔の手動起動・スケジューラ起動を一掃）
function killStaleBridges() {
  return new Promise((resolve) => {
    if (process.platform !== 'win32') return resolve();
    try {
      const k = spawn('taskkill', ['/F', '/IM', 'OMORAY-PITWALL-Bridge.exe', '/T'], { windowsHide: true });
      k.on('exit', () => { log('killed stale bridges (if any)'); setTimeout(resolve, 600); });
      k.on('error', () => resolve());
    } catch (e) { resolve(); }
  });
}

let win;
let overlayWin = null;
let bridgeProc = null;
let SETTINGS_FILE = '';
let desktopSettings = {};
let settingsSaveTimer = null;

function loadDesktopSettings() {
  try {
    SETTINGS_FILE = path.join(app.getPath('userData'), 'desktop-settings.json');
    desktopSettings = fs.existsSync(SETTINGS_FILE)
      ? JSON.parse(fs.readFileSync(SETTINGS_FILE, 'utf8')) : {};
  } catch (e) {
    desktopSettings = {};
    log('loadDesktopSettings failed: ' + e.message);
  }
}
function saveDesktopSettings() {
  try {
    if (SETTINGS_FILE) fs.writeFileSync(SETTINGS_FILE, JSON.stringify(desktopSettings, null, 2));
  } catch (e) { log('saveDesktopSettings failed: ' + e.message); }
}
function scheduleDesktopSettingsSave() {
  if (settingsSaveTimer) clearTimeout(settingsSaveTimer);
  settingsSaveTimer = setTimeout(() => {
    settingsSaveTimer = null;
    saveDesktopSettings();
  }, 150);
}
function ipcDesktopSettingsSetup() {
  ipcMain.on('settings:getAll', (event) => { event.returnValue = desktopSettings; });
  ipcMain.on('settings:set', (_event, key, value) => {
    if (typeof key !== 'string' || !key.startsWith('pw_')) return;
    if (value === null || value === undefined) delete desktopSettings[key];
    else desktopSettings[key] = value;
    scheduleDesktopSettingsSave();
  });
}

// サポートへ渡すログは、利用者に手作業で探させない。一方でアクセストークン等を
// そのまま複製しないよう、現在セッションのログだけを最小限に伏せ字化してDesktopへ出す。
function diagnosticFileStamp() {
  const now = new Date();
  return now.getFullYear() + String(now.getMonth() + 1).padStart(2, '0') + String(now.getDate()).padStart(2, '0')
    + '-' + String(now.getHours()).padStart(2, '0') + String(now.getMinutes()).padStart(2, '0');
}
function redactDiagnosticText(value) {
  return String(value || '')
    .replace(/Bearer\s+[A-Za-z0-9._-]+/gi, 'Bearer [REDACTED]')
    .replace(/(X-Pitwall-(?:Access-Code|Device-Id)\s*[:=]\s*)\S+/gi, '$1[REDACTED]')
    .replace(/\bPITWALL-[A-Z0-9-]{6,}\b/g, 'PITWALL-[REDACTED]');
}
function ipcDiagnosticsSetup() {
  ipcMain.handle('diagnostics:export', async (_event, observability) => {
    try {
      const desktop = app.getPath('desktop');
      const destination = path.join(desktop, 'OMORAY-PITWALL-support-' + diagnosticFileStamp() + '.txt');
      const raw = (LOG_FILE && fs.existsSync(LOG_FILE)) ? fs.readFileSync(LOG_FILE, 'utf8') : '';
      const header = [
        'OMORAY PITWALL support package',
        'Created: ' + new Date().toISOString(),
        'Build: ' + (currentBuildLabel() || 'unknown'),
        'This package contains the current local diagnostic log with access credentials redacted.',
        '',
      ].join('\n');
      // WO020: allowlisted trace/queue metrics (renderer snapshot re-sanitized here + Bridge
      // `[TRACE]` lines from this same log). Ids/enums/numbers only, no conversation text.
      let observabilitySection = '';
      try { observabilitySection = require('./observability-trace.js').buildSupportSection({ renderer: observability, bridgeLogText: raw }); }
      catch (e) { observabilitySection = '\n=== PITWALL OBSERVABILITY unavailable: ' + String(e && e.message || e).slice(0, 120) + ' ===\n'; }
      // U1：全車snapshot記録の所在と大きさ（本文は載せない。サイズが大きいため。ファイル自体は同フォルダから回収する）。
      let fieldSection = '';
      try {
        const fdir = fieldLogDir();
        const names = fs.existsSync(fdir) ? fs.readdirSync(fdir).filter(n => /^OMORAY-field-.*\.jsonl$/.test(n)).sort() : [];
        fieldSection = '\n=== FIELD LOGS dir=' + fdir + ' files=' + names.length + ' ===\n' +
          names.slice(-40).map(n => { let sz = -1; try { sz = fs.statSync(path.join(fdir, n)).size; } catch (_) {} return n + ' ' + sz + 'B'; }).join('\n') + '\n';
      } catch (e) { fieldSection = '\n=== FIELD LOGS unavailable ===\n'; }
      observabilitySection += fieldSection;   // 既存の書出し行は変えない（WO019 K23 anchor）
      try { observabilitySection += fieldRunSection(fieldLogDir(), fieldLogStamp()); } catch (_) {}   // 対応表の失敗でサポート出力を落とさない
      fs.writeFileSync(destination, header + redactDiagnosticText(raw) + redactDiagnosticText(observabilitySection));
      try { shell.showItemInFolder(destination); } catch (_) {}
      log('diagnostic package exported: ' + destination);
      return { ok: true, fileName: path.basename(destination) };
    } catch (e) {
      log('diagnostic package export failed: ' + e.message);
      return { ok: false, reason: 'export_failed' };
    }
  });
}

function ipcPracticeProfileSetup() {
  ipcMain.handle('practice-profile:import', async () => {
    const ibt = await dialog.showOpenDialog(win, { title: 'Select your iRacing practice telemetry', properties: ['openFile'], filters: [{ name: 'iRacing telemetry', extensions: ['ibt'] }] });
    if (ibt.canceled || !ibt.filePaths[0]) return { ok: false, reason: 'cancelled' };
    const setup = await dialog.showOpenDialog(win, { title: 'Optional: select the matching iRacing setup', properties: ['openFile'], filters: [{ name: 'iRacing setup', extensions: ['sto'] }] });
    const setupPath = (!setup.canceled && setup.filePaths[0]) ? setup.filePaths[0] : '';
    const bridgeExe = [path.join(process.resourcesPath || '', 'OMORAY-PITWALL-Bridge.exe'), path.join(__dirname, 'OMORAY-PITWALL-Bridge.exe'), path.join(__dirname, 'bridge', 'OMORAY-PITWALL-Bridge.exe')].find(p => p && fs.existsSync(p));
    const command = (process.platform === 'win32' && bridgeExe) ? bridgeExe : 'python3';
    const args = (process.platform === 'win32' && bridgeExe)
      ? ['--practice-profile-json', ibt.filePaths[0]]
      : [path.join(__dirname, '..', '..', 'irsdk-bridge', 'practice_profile.py'), '--json', ibt.filePaths[0]];
    if (setupPath) args.push('--setup', setupPath);
    return await new Promise(resolve => execFile(command, args, { timeout: 20000, maxBuffer: 256 * 1024 }, (error, stdout) => {
      try { const parsed = JSON.parse(String(stdout || '').trim()); if (typeof parsed.ok === 'boolean') return resolve(parsed); } catch (_) {}
      log('practice profile import failed: ' + (error && error.message || 'invalid importer response'));
      resolve({ ok: false, reason: 'import_failed' });
    }));
  });
}

// ── レースオーバーレイの設定（位置/透明度/スケール/ロック）を永続化 ──
let OVL_CFG_FILE = '';
let ovlCfg = { bounds:null, opacity:1, scale:1, locked:true, enabled:false, lang:'en' };
function loadOvlCfg() {
  try {
    OVL_CFG_FILE = path.join(app.getPath('userData'), 'overlay-config.json');
    if (fs.existsSync(OVL_CFG_FILE)) {
      ovlCfg = Object.assign(ovlCfg, JSON.parse(fs.readFileSync(OVL_CFG_FILE, 'utf8')));
    }
  } catch (e) { log('loadOvlCfg failed: ' + e.message); }
}
function saveOvlCfg() {
  try { if (OVL_CFG_FILE) fs.writeFileSync(OVL_CFG_FILE, JSON.stringify(ovlCfg)); } catch (e) {}
}

// ── オーバーレイ窓を生成（透明・フレームレス・常時最前面・非アクティブ）──
//   肝：focusable:false + setIgnoreMouseEvents（ロック時）で iRacing からフォーカスを
//   一切奪わない → SimuCube等のFFB(路面フィードバック)が生きたまま。
function createOverlay() {
  if (overlayWin && !overlayWin.isDestroyed()) return overlayWin;
  const disp = screen.getPrimaryDisplay();
  const wa = disp.workArea;
  const defBounds = { width: 500, height: 440, x: Math.round(wa.x + wa.width/2 - 250), y: Math.round(wa.y + wa.height - 480) };
  const b = ovlCfg.bounds || defBounds;
  // 以前の小さい保存サイズ（2〜3行しか映らない）を最低限まで引き上げる。位置は尊重。
  if (b.height < 400) { b.y = Math.max(wa.y, b.y - (400 - b.height)); b.height = 440; }
  if (b.width  < 460) b.width = 500;

  overlayWin = new BrowserWindow({
    ...b,
    show: false,
    frame: false,
    transparent: true,
    resizable: true,
    skipTaskbar: true,
    hasShadow: false,
    focusable: false,               // ★ WS_EX_NOACTIVATE 相当：クリックで前に出ない＝フォーカスを奪わない
    alwaysOnTop: true,
    fullscreenable: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      backgroundThrottling: false,  // 裏でも止めない（メイン窓と同じ肝）
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  overlayWin.setAlwaysOnTop(true, 'screen-saver');   // フルスクリーンのiRacingより上
  overlayWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  overlayWin.loadFile(path.join(__dirname, 'overlay.html'));

  overlayWin.webContents.on('did-finish-load', () => applyOverlayCfgToWindow());

  // 位置/サイズ変更を永続化（ロック解除中にドラッグで動かした結果を覚える）
  const persist = () => {
    if (overlayWin && !overlayWin.isDestroyed()) { ovlCfg.bounds = overlayWin.getBounds(); saveOvlCfg(); }
  };
  overlayWin.on('move', persist);
  overlayWin.on('resize', persist);
  overlayWin.on('closed', () => { overlayWin = null; });
  return overlayWin;
}

// ロック状態を窓に反映：ロック中はクリックスルー＆非フォーカス（走行中／FFB保護）。
// 解除中はマウス操作可＆掴んで移動できる（配置調整）。
function applyOverlayCfgToWindow() {
  if (!overlayWin || overlayWin.isDestroyed()) return;
  const locked = ovlCfg.locked !== false;
  try {
    overlayWin.setIgnoreMouseEvents(locked, { forward: true });
    overlayWin.setFocusable(!locked);
  } catch (e) {}
  overlayWin.webContents.send('overlay:config', { locked, opacity: ovlCfg.opacity, scale: ovlCfg.scale, lang: ovlCfg.lang });
  // ホットキーでロックが変わった時、メイン窓のパネル(チェックボックス)も合わせる
  try { if (win && !win.isDestroyed()) win.webContents.send('overlay:lockstate', { locked, enabled: ovlCfg.enabled }); } catch (e) {}
}

// ── グローバルホットキー（Ctrl+Alt+O）でその場ロック解除／再ロック ──
//   走行中に本体窓へ戻らず、オーバーレイの上で移動＆設定できるようにする。
//   ロック中＝クリックスルー(FFB安全)、解除中＝掴んで移動＋スライダー表示＋矢印キー微調整。
function toggleOverlayLockHotkey() {
  if (!overlayWin || overlayWin.isDestroyed() || !ovlCfg.enabled) {
    // まだ出てない/OFFなら、表示して即・解除状態に（設定を出す）
    ovlCfg.enabled = true; createOverlay(); try { overlayWin.showInactive(); } catch (e) {}
    ovlCfg.locked = false;
  } else {
    ovlCfg.locked = !ovlCfg.locked;
  }
  saveOvlCfg();
  applyOverlayCfgToWindow();
  // 解除中は矢印キー操作のためフォーカスを持たせる（配置作業中なのでFFBは問題にならない）
  if (!ovlCfg.locked && overlayWin && !overlayWin.isDestroyed()) {
    try { overlayWin.setFocusable(true); overlayWin.focus(); } catch (e) {}
  }
}

function ipcOverlaySetup() {
  ipcMain.on('overlay:push', (_e, line) => {
    if (overlayWin && !overlayWin.isDestroyed()) overlayWin.webContents.send('overlay:data', line);
  });
  ipcMain.on('overlay:show', (_e, on) => {
    ovlCfg.enabled = !!on; saveOvlCfg();
    if (on) { createOverlay(); overlayWin.showInactive(); applyOverlayCfgToWindow(); }
    else if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
  });
  ipcMain.on('overlay:lock', (_e, locked) => {
    ovlCfg.locked = !!locked; saveOvlCfg(); applyOverlayCfgToWindow();
  });
  ipcMain.on('overlay:opacity', (_e, v) => {
    ovlCfg.opacity = Math.max(0.2, Math.min(1, +v || 1)); saveOvlCfg();
    if (overlayWin && !overlayWin.isDestroyed()) overlayWin.webContents.send('overlay:config', { opacity: ovlCfg.opacity });
  });
  ipcMain.on('overlay:scale', (_e, v) => {
    ovlCfg.scale = Math.max(0.6, Math.min(2, +v || 1)); saveOvlCfg();
    if (overlayWin && !overlayWin.isDestroyed()) overlayWin.webContents.send('overlay:config', { scale: ovlCfg.scale });
  });
  ipcMain.on('overlay:clear', () => {
    if (overlayWin && !overlayWin.isDestroyed()) overlayWin.webContents.send('overlay:config', { __clear: true });
  });
  ipcMain.on('overlay:setLang', (_e, lang) => setOverlayLang(lang));
  ipcMain.on('overlay:nudge', (_e, d) => {
    if (!overlayWin || overlayWin.isDestroyed() || ovlCfg.locked) return;
    const b = overlayWin.getBounds();
    overlayWin.setBounds({ ...b, x: b.x + (d.dx|0), y: b.y + (d.dy|0) });
  });
  ipcMain.handle('overlay:getState', () => ovlCfg);
}

// 字幕の表示言語を切替（en⇄ja）。overlay(字幕描画)とメイン窓(翻訳先の判断)の両方へ配る。
function setOverlayLang(lang) {
  ovlCfg.lang = (lang === 'ja') ? 'ja' : 'en';
  saveOvlCfg();
  const msg = { lang: ovlCfg.lang };
  try { if (overlayWin && !overlayWin.isDestroyed()) overlayWin.webContents.send('overlay:config', msg); } catch (e) {}
  try { if (win && !win.isDestroyed()) win.webContents.send('overlay:config', msg); } catch (e) {}
}
function toggleOverlayLangHotkey() { setOverlayLang(ovlCfg.lang === 'en' ? 'ja' : 'en'); }

// ホットキー登録（Borderless前提。排他フルスクリーンだとOSが握って発火しない場合がある）
function registerOverlayShortcuts() {
  try {
    globalShortcut.register('Control+Alt+O', toggleOverlayLockHotkey);
    globalShortcut.register('Control+Alt+L', toggleOverlayLangHotkey);   // 字幕 EN⇄JP
  } catch (e) { log('shortcut register failed: ' + e.message); }
}

// ── テレメトリbridgeを自動起動（ユーザーが手動でexeを立ち上げる必要をなくす）──
// 必ず「古いbridgeを掃除→最新の同梱bridgeを起動」する。古い壊れたbridgeを再利用しない。
// U1：全車snapshot記録の保存先。Desktopのログと同じ場所（デスクトップ）の専用フォルダ＋起動ごとのstamp。
//   フォルダ名・stampは固定規則（診断エクスポートが同じ規則で一覧する）。容量上限・ローテーションはBridge側(field_snapshot.py)。
function fieldLogDir() { return path.join(app.getPath('desktop'), 'OMORAY-field-logs'); }
// このデバッグログと同じ起動の全車記録を並べる（ファイル名の起動時刻が同じもの）。
function fieldRunSection(dir, stamp) {
  if (!stamp) return '';
  let names = [];
  try { names = fs.readdirSync(dir).filter(n => n.startsWith('OMORAY-field-' + stamp + '-') && n.endsWith('.jsonl')).sort(); } catch (_) {}
  return 'debug log OMORAY-bridge-debug-' + stamp + '.log -> field logs of this run=' + names.length + '\n' + names.map(n => '  ' + n).join('\n') + (names.length ? '\n' : '');
}
function fieldLogStamp() { return (LOG_FILE.match(/OMORAY-bridge-debug-(.+)\.log$/) || [])[1] || ''; }
function bridgeEnv() {
  const env = Object.assign({}, process.env);
  try { env.PITWALL_FIELD_LOG_DIR = fieldLogDir(); const st = fieldLogStamp(); if (st) env.PITWALL_FIELD_LOG_STAMP = st; } catch (e) {}
  return env;
}

async function startBridge() {
  try {
    await killStaleBridges();   // ★まず古いbridgeを全部消す（前回ゾンビ・旧バージョンの再利用を防ぐ）
    const exeName = 'OMORAY-PITWALL-Bridge.exe';
    // 配布時は resources、開発時は app直下/隣の irsdk-bridge を探す
    const candidates = [
      path.join(process.resourcesPath || '', exeName),
      path.join(__dirname, exeName),
      path.join(__dirname, 'bridge', exeName),
    ];
    const exePath = candidates.find(p => p && fs.existsSync(p));

    if (process.platform === 'win32' && exePath) {
      bridgeProc = spawn(exePath, [], { windowsHide: true, env: bridgeEnv() });
      log('bridge started (exe): ' + exePath);
    } else {
      // 開発フォールバック：bridge.py を探して python3 で起動
      const pyCandidates = [
        path.join(__dirname, 'bridge.py'),
        path.join(__dirname, '..', '..', 'irsdk-bridge', 'bridge.py'),
      ];
      const py = pyCandidates.find(p => fs.existsSync(p));
      if (py) {
        bridgeProc = spawn('python3', [py], { env: bridgeEnv() });
        log('bridge started (py dev): ' + py);
      } else {
        log('bridge not found — telemetry disabled (expected on Mac dev)');
        return;
      }
    }
    // bridgeの出力をデスクトップのログに書き出す（実態把握用・ユーザーがすぐ見つけられる場所）
    if (bridgeProc.stdout) bridgeProc.stdout.on('data', d => log('[bridge] ' + d.toString().trim()));
    if (bridgeProc.stderr) bridgeProc.stderr.on('data', d => log('[bridge-err] ' + d.toString().trim()));
    bridgeProc.on('exit', (code) => log('bridge exited code=' + code));
    bridgeProc.on('error', (e) => log('bridge spawn error: ' + e.message));
  } catch (e) {
    log('startBridge failed: ' + e.message);
  }
}

function stopBridge() {
  if (bridgeProc) { try { bridgeProc.kill(); } catch (e) {} bridgeProc = null; }
  // 念のためimage名でも掃除（ゾンビ残り防止）
  if (process.platform === 'win32') {
    try { spawn('taskkill', ['/F', '/IM', 'OMORAY-PITWALL-Bridge.exe', '/T'], { windowsHide: true }); } catch (e) {}
  }
}

// ログをデスクトップのファイルに残す（SIM PCで実態を確認するため）。app ready後にwhenReadyで設定。
let LOG_FILE = '';
function log(msg) {
  const line = '[' + new Date().toLocaleTimeString() + '][main] ' + msg;
  console.log(line);
  try { if (LOG_FILE) fs.appendFileSync(LOG_FILE, line + '\n'); } catch (e) {}
}

// build-info.json から「Build N」ラベルを作る（無ければ空）。タイトルバー・Support log用。
// WO021：rendererと同じreader。未Buildのsource（buildTag 'dev'）は「Build N (unbuilt source)」。
function currentBuildLabel() {
  try {
    const info = JSON.parse(fs.readFileSync(path.join(__dirname, 'build-info.json'), 'utf8'));
    return require('./build-identity.js').describe(info).label;
  } catch (e) { return ''; }
}

function createWindow() {
  win = new BrowserWindow({
    width: 760,
    height: 900,
    title: 'OMORAY PITWALL',
    backgroundColor: '#07080f',
    alwaysOnTop: true,   // ★ 走行中もチャット欄を見られるよう常に最前面（Yuji要望2026-07-15）
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),   // window.pitwall（オーバーレイIPC）
      backgroundThrottling: false,   // ★ 裏に回っても止めない（このプロジェクトの肝）
      autoplayPolicy: 'no-user-gesture-required',  // ★ TTS音声を確実に再生
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  // ★ 走行開始や画面操作でiRacingが前面を奪っても、PITWALLの窓が裏に隠れないよう最前面を固定する。
  //   'screen-saver'は最も高いレベルで、borderless/windowed のiRacingより前に居続ける。
  //   ⚠️iRacingを"排他的フルスクリーン"で動かしているとWindowsの仕様でどんなオーバーレイも隠れる——
  //     その場合はiRacingの表示設定を「Borderless(枠なしウィンドウ)」にする必要がある（コードでは回避不可）。
  try { win.setAlwaysOnTop(true, 'screen-saver'); } catch (e) {}

  // ── ウィンドウのタイトルバー(exeの一番上)に必ず Build番号 を出す ──
  //   利用者が「今どの版か」を一目で分かるように。renderer.htmlの<title>が上書きするのを止めて固定する。
  const _bl = currentBuildLabel();
  const _winTitle = 'OMORAY PITWALL' + (_bl ? '  ·  ' + _bl : '');
  try { win.setTitle(_winTitle); } catch (e) {}
  win.on('page-title-updated', (e) => { e.preventDefault(); try { win.setTitle(_winTitle); } catch (_) {} });

  // 外部リンク（更新通知バナー等）はOSの既定ブラウザで開く。アプリ内に新ウィンドウを作らない。
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('http')) shell.openExternal(url);
    return { action: 'deny' };
  });

  // GitHub API待ちとrenderer読込を並列化する。renderer側は結果確定まで起動シールドを表示し、
  // 旧buildを操作できる窓を0秒にする。executeJavaScript()だけはdid-finish-load後に行う。
  let resolveRendererReady;
  const rendererReady = new Promise((resolve) => { resolveRendererReady = resolve; });
  win.webContents.once('did-finish-load', resolveRendererReady);
  checkForUpdate(rendererReady);
  win.loadFile(path.join(__dirname, 'renderer.html'));

  // メイン窓を閉じたら、オーバーレイ窓も必ず閉じる。
  //   ★これが無いと、隠れたオーバーレイ窓がプロセスを生かし続け（window-all-closedが発火せず）、
  //     アプリが終了しない＝「アイコンが残る」「再起動でダブる」の原因になっていた。
  win.on('closed', () => {
    if (overlayWin && !overlayWin.isDestroyed()) { try { overlayWin.destroy(); } catch (e) {} }
    overlayWin = null;
  });

  // 開発中はDevToolsを開く（あとで消す）
  // win.webContents.openDevTools();
}

// ── 軽量アップデート通知（自動インストールはしない。CIが焼き込むbuild-info.jsonの日時 vs GitHub最新版）──
// electron-updaterのような裏側での自動差し替えではなく、「新しいのがあるよ」とバナーで知らせるだけ。
// ダウンロードしたNSIS installerを実行して固定インストール先を更新する。
function fetchJson(url) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, {
      headers: { 'User-Agent': 'omoray-pitwall-updatecheck' },
      timeout: 8000,
    }, (res) => {
      let body = '';
      res.on('data', (d) => { body += d; });
      res.on('end', () => {
        try { resolve(JSON.parse(body)); } catch (e) { reject(e); }
      });
    });
    // 起動シールド導入後は無期限hangがアプリ永久ロックになるため、必ず失敗へ確定させる。
    // destroy(error)で既存error handler→checkForUpdate catchへ流れ、シールドを外して通常起動する。
    req.on('timeout', () => req.destroy(new Error('update check timeout')));
    req.on('error', reject);
  });
}

async function dismissUpdateCheckShield(rendererReady) {
  await rendererReady;
  if (!win || win.isDestroyed()) return;
  await win.webContents.executeJavaScript(`
    (function(){
      var s = document.getElementById('omoray-update-check-shield');
      if (s) s.remove();
    })();
  `);
}

async function checkForUpdate(rendererReady = Promise.resolve()) {
  try {
    if (IS_WINDOWS_STORE) {
      await dismissUpdateCheckShield(rendererReady);
      return log('update check skipped (Microsoft Store manages updates)');
    }
    const infoPath = path.join(__dirname, 'build-info.json');
    if (!fs.existsSync(infoPath)) {
      await dismissUpdateCheckShield(rendererReady);
      return;
    }
    const info = JSON.parse(fs.readFileSync(infoPath, 'utf8'));
    const buildTag = info.buildTag;
    if (!buildTag || buildTag === 'dev') {
      await dismissUpdateCheckShield(rendererReady);
      return log('update check skipped (dev build)');
    }

    const release = await fetchJson(RELEASE_API_URL);
    // 最新ビルドのタグを「バージョン付きexe名 (…-YYYYMMDD-HHmm.exe)」から取得して、自分のタグと比較する。
    // ⚠️latest.exe の updated_at(アップロード時刻)はビルド時刻より必ず後になるため、時刻比較だと
    //    最新版exeでも毎回「古い」と誤判定して無限ループになる。だから“タグ同士”で厳密比較する。
    // NSIS移行後はversioned assetがSetup-*、旧portable時代はDesktop-*。
    // 両方を認識しないとBuild 230以前がBuild 231を検出できない。
    const re = /OMORAY-PITWALL-(?:Desktop|Setup)-(\d{8}-\d{4})\.exe$/;
    let latestTag = null;
    for (const a of (release.assets || [])) {
      const m = a && a.name && a.name.match(re);
      if (m && (!latestTag || m[1] > latestTag)) latestTag = m[1];
    }
    if (!latestTag) {
      await dismissUpdateCheckShield(rendererReady);
      return log('update check: no versioned asset found');
    }

    const localN = parseInt(buildTag.replace('-', ''), 10);
    const remoteN = parseInt(latestTag.replace('-', ''), 10);
    if (remoteN > localN) {
      log('update available: local=' + buildTag + ' remote=' + latestTag);
      // 利用者を止めない。更新は次のセッション前に選べる任意の案内にする。
      const localBuild = (info.buildNum != null) ? String(info.buildNum) : buildTag;
      const remoteMatch = (release.name || '').match(/Build\s+(\d+(?:\.\d+)?)(?![\d.])/i);
      const remoteBuild = remoteMatch ? remoteMatch[1] : latestTag;
      const buildLine = 'Current: Build ' + localBuild + '   →   Latest: Build ' + remoteBuild;
      await rendererReady;
      if (win && !win.isDestroyed()) win.webContents.executeJavaScript(`
        (function(){
          if (document.getElementById('omoray-update-note')) return;
          var g = document.createElement('div');
          g.id = 'omoray-update-note';
          g.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:99999;width:min(360px,calc(100vw - 36px));' +
            'background:#131625;color:#eee;border:1px solid #41476a;border-radius:12px;box-shadow:0 14px 40px rgba(0,0,0,.45);' +
            'font-family:system-ui,sans-serif;padding:16px';
          g.innerHTML =
            '<button id="omoray-update-later" aria-label="Close" style="position:absolute;right:9px;top:7px;border:0;background:transparent;color:#aab;font-size:22px;cursor:pointer">×</button>' +
            '<div style="font-size:15px;font-weight:700;margin-bottom:6px">Update available</div>' +
            '<div style="font-size:13px;color:#bbc3da;margin-bottom:14px">${buildLine}<br>次のセッション前に、都合のよい時に更新できます。</div>' +
            '<a href="${LATEST_EXE_URL}" target="_blank" style="display:inline-block;background:#9D4EDD;color:#fff;font-weight:700;padding:10px 16px;border-radius:8px;text-decoration:none;font-size:14px">Update when ready</a>';
          document.body.appendChild(g);
          document.getElementById('omoray-update-later').onclick = function(){ g.remove(); };
          var s = document.getElementById('omoray-update-check-shield');
          if (s) s.remove();
        })();
      `).catch((e) => log('update note inject failed: ' + e.message));
    } else {
      await dismissUpdateCheckShield(rendererReady);
      log('up to date (local=' + buildTag + ')');
    }
  } catch (e) {
    try { await dismissUpdateCheckShield(rendererReady); } catch (_) {}
    log('checkForUpdate failed: ' + e.message);
  }
}

app.whenReady().then(() => {
  // マイク権限を自動許可（PTT用。Electronなので毎回ダイアログを出さない）
  session.defaultSession.setPermissionRequestHandler((wc, permission, cb) => {
    cb(permission === 'media' ? true : true);
  });
  // ログファイルを準備（起動ごとに新規ファイル・タイムスタンプ付き）。
  // ★2026-07-12改修：以前は固定ファイル名で毎回上書きしていたため、問題が起きたセッションの
  //   ログを退避する前にアプリを開き直すと証拠が消えてしまっていた（テスター報告の実害）。
  //   起動時刻をファイル名に入れることで、過去のログが自然に残るようにする。
  try {
    const now = new Date();
    const stamp = now.getFullYear() + String(now.getMonth() + 1).padStart(2, '0') + String(now.getDate()).padStart(2, '0')
      + '-' + String(now.getHours()).padStart(2, '0') + String(now.getMinutes()).padStart(2, '0');
    LOG_FILE = path.join(app.getPath('desktop'), 'OMORAY-bridge-debug-' + stamp + '.log');
    fs.writeFileSync(LOG_FILE, '=== OMORAY PITWALL debug log ' + now.toISOString() + ' ===\n');
  } catch (e) {}
  Menu.setApplicationMenu(null);   // File/Edit/View/Window/Help の無意味な既定メニューを消す（Windows）
  loadDesktopSettings(); // installer更新後も保持される本体設定
  ipcDesktopSettingsSetup();
  require('./critical-journal-store').setupIPC(ipcMain,app,event=>!!win&&!win.isDestroyed()&&event.sender===win.webContents&&event.senderFrame===win.webContents.mainFrame);
  ipcDiagnosticsSetup();
  ipcPracticeProfileSetup();
  loadOvlCfg();       // オーバーレイの保存済み設定を読む
  ipcOverlaySetup();  // オーバーレイ制御IPCを登録
  startBridge();      // アプリ起動と同時にテレメトリbridgeも起動
  createWindow();
  registerOverlayShortcuts();   // Ctrl+Alt+O でオーバーレイのロック解除／再ロック
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  stopBridge();       // アプリ終了でbridgeも止める（ゾンビ防止）
  if (process.platform !== 'darwin') app.quit();
});

app.on('before-quit', () => {
  if (settingsSaveTimer) { clearTimeout(settingsSaveTimer); settingsSaveTimer = null; saveDesktopSettings(); }
  stopBridge();
});
app.on('will-quit', () => { try { globalShortcut.unregisterAll(); } catch (e) {} });
