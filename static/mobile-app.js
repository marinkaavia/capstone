// ── Global state ─────────────────────────────────────────────────────
const SERVER_URL = window.location.origin;

let socket        = null;
let mediaStream   = null;
let studentId     = null;
let isMonitoring  = false;
let frameInterval = null;
let serverAlertPollTimer = null;
let lastSeenServerAlertId = null;
let lastPipelineAlertAt = 0;

let streamDebugPanelTimer = null;
const streamDebug = {
  framesSent: 0,
  frameStampWindow: [],
  lastFrameTs: 0,
  lastAiOneLiner: '—',
  modelReachHint: '—',
  socketConnected: false,
  lastPipelineEvent: '—',
};

function markFrameSent() {
  streamDebug.framesSent += 1;
  const t = Date.now();
  streamDebug.lastFrameTs = t;
  streamDebug.frameStampWindow.push(t);
  if (streamDebug.frameStampWindow.length > 24) streamDebug.frameStampWindow.shift();
}

function estimateClientStreamFps() {
  const w = streamDebug.frameStampWindow;
  if (w.length < 2) return 0;
  const dt = (w[w.length - 1] - w[0]) / 1000;
  if (dt <= 0) return 0;
  return (w.length - 1) / dt;
}

function updateStreamDebugPanel() {
  const el = document.getElementById('streamDebugPanel');
  if (!el) return;
  if (!isMonitoring) {
    el.textContent = '';
    return;
  }
  const fps = estimateClientStreamFps().toFixed(1);
  const ageMs = streamDebug.lastFrameTs ? Date.now() - streamDebug.lastFrameTs : null;
  const sock = streamDebug.socketConnected ? 'connected' : 'disconnected';
  el.textContent = [
    'MOBILE PIPELINE DEBUG',
    `client stream FPS ≈ ${fps} | frames sent: ${streamDebug.framesSent}`,
    `last frame sent: ${ageMs == null ? '—' : `${ageMs} ms ago`}`,
    `Socket.IO: ${sock}`,
    `frames → model (server hint): ${streamDebug.modelReachHint}`,
    `last AI tick: ${streamDebug.lastAiOneLiner}`,
    `last critical / poll event: ${streamDebug.lastPipelineEvent}`,
  ].join('\n');
}

// MediaPipe models
let mpHands = null;
let mpPose  = null;

// TF.js COCO-SSD
let cocoModel = null;

// Counters shown in UI
const counts = { hand: 0, phone: 0, object: 0, pose: 0, appSwitch: 0 };

// Detector load status
let debugMode = false;

function setDetectorStatus(id, state) {
  // state: 'loading' | 'ok' | 'error'
  const el = document.getElementById('st-' + id);
  if (!el) return;
  const labels = { hands: 'Hands', pose: 'Pose', coco: 'Objects' };
  const cfg = {
    loading: { icon: '⏳', bg: 'rgba(255,255,255,.08)', color: '#aaa' },
    ok:      { icon: '✅', bg: 'rgba(46,213,115,.18)',  color: '#2ed573' },
    error:   { icon: '❌', bg: 'rgba(255,71,87,.18)',   color: '#ff6b81' },
  }[state] || {};
  el.textContent  = `${cfg.icon} ${labels[id]}`;
  el.style.background = cfg.bg;
  el.style.color      = cfg.color;
}

function debugLog(msg) {
  if (!debugMode) return;
  const el = document.getElementById('debugLog');
  if (el) el.textContent = msg;
}

function toggleDebug() {
  debugMode = !debugMode;
  const row = document.getElementById('debugRow');
  if (row) row.style.display = debugMode ? 'flex' : 'none';
  const btn = document.querySelector('#monitoringSection .btn[onclick="toggleDebug()"]');
  if (btn) btn.textContent = debugMode ? 'Hide Debug Info' : 'Show Debug Info';
}

// Sources that mirror Cheating-Surveillance-System / Flask ``source`` field
const SERVER_ALERT_SOURCES = new Set(['detector', 'gaze_tracking', 'webcam', 'cctv', 'camera', 'cv', 'iot', 'mobile_stream', 'online_monitor', 'object_detector', 'screen_monitor', 'os_monitor', 'screen_monitoring']);
const COOLDOWNS = {
  hand_detected:      3000,
  phone_detected:     5000,
  extra_person:       6000,
  suspicious_object:  8000,
  head_down:          7000,
  head_turned:        6000,
  arms_under_table:   5000,
  app_switch:            0,
};
const lastAlertAt = {};

// Sustained-detection timers
let armsLowSince  = 0;  // timestamp wrists first dropped low
let headDownSince = 0;  // timestamp head first bowed

// ── Boot ─────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  const saved = localStorage.getItem('examshield_student_id');
  if (saved) document.getElementById('studentId').value = saved;

  document.addEventListener('visibilitychange', handleVisibilityChange);

  if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission();
  }
});

// ── Helpers ──────────────────────────────────────────────────────────
function updateStatus(text, active = false) {
  document.getElementById('statusText').textContent = text;
  document.getElementById('statusDot').classList.toggle('active', active);
}

function canAlert(type) {
  const cooldown = COOLDOWNS[type] ?? 3000;
  const now = Date.now();
  if (!lastAlertAt[type] || now - lastAlertAt[type] >= cooldown) {
    lastAlertAt[type] = now;
    return true;
  }
  return false;
}

function sendAlert(type, detail, confidence = 0.9) {
  if (!socket) return;
  socket.emit('mobile_alert', {
    student_id: studentId,
    type,
    detail: JSON.stringify(detail),
    confidence,
    timestamp: new Date().toISOString(),
  });
}

function showAlert(message) {
  document.getElementById('alertMessage').textContent = message;
  const banner = document.getElementById('alertBanner');
  banner.classList.add('show');
  clearTimeout(banner._hideTimer);
  banner._hideTimer = setTimeout(() => banner.classList.remove('show'), 5000);
}

// Prominent full-screen alarm for serious cheating events
const ALARM_ICONS = {
  phone_detected:     '📵',
  extra_person:       '👥',
  suspicious_object:  '📄',
  head_down:          '👀',
  no_face:            '👤',
  camera_hidden:      '📷',
  extra_device:       '📟',
  looking_away:       '👁️',
  head_turned:        '↔️',
  arms_under_table:   '🙈',
  app_switch:         '⛔',
};

const PIPELINE_FULLSCREEN_ALERT_TYPES = new Set([
  'NO_FACE', 'NO_FACE_CONFIRMED', 'CAMERA_HIDDEN', 'MULTI_FACE', 'EXTRA_DEVICE',
  'MOBILE_DEVICE', 'TABLET_DEVICE', 'GAZE_AWAY', 'LOOKING_AWAY', 'LOOKING_AWAY_LONG',
]);

const SERVER_OVERLAY_MIN_MS = 4000;
const SERVER_OVERLAY_DEBOUNCE_MS = 420;
const SERVER_SOUND_VIBRATE_COOLDOWN_MS = 5000;

let alarmDismissTimer = null;
let serverOverlayHideAfter = 0;
let serverOverlayArmTimer = null;
let pipelinePulseClearTimer = null;
let lastServerSoundAt = 0;
let lastServerVibrateAt = 0;
let lastServerCriticalSig = '';

function logMobileIntegrity(tag, detail) {
  try {
    console.info('[mobile-integrity]', tag, detail || '');
  } catch (_) {}
}

function clearServerIntegrityTimers() {
  clearTimeout(serverOverlayArmTimer);
  clearTimeout(pipelinePulseClearTimer);
  serverOverlayArmTimer = null;
  pipelinePulseClearTimer = null;
}

function armServerOverlayDismiss() {
  clearTimeout(serverOverlayArmTimer);
  const ms = serverOverlayHideAfter - Date.now();
  serverOverlayArmTimer = setTimeout(() => {
    const el = document.getElementById('alarmOverlay');
    if (el) el.classList.remove('show');
    serverOverlayArmTimer = null;
  }, Math.max(120, ms));
}

function maybeServerSound(alertTypeUpper) {
  const now = Date.now();
  if (now - lastServerSoundAt < SERVER_SOUND_VIBRATE_COOLDOWN_MS) {
    logMobileIntegrity('sound_suppressed_cooldown', {
      type: alertTypeUpper,
      msLeft: SERVER_SOUND_VIBRATE_COOLDOWN_MS - (now - lastServerSoundAt),
    });
    return;
  }
  lastServerSoundAt = now;
  playServerCriticalBeep();
  logMobileIntegrity('sound_played', { type: alertTypeUpper });
}

function maybeServerVibrate(alertTypeUpper) {
  if (!('vibrate' in navigator)) {
    logMobileIntegrity('vibrate_unsupported', { type: alertTypeUpper });
    return;
  }
  const now = Date.now();
  if (now - lastServerVibrateAt < SERVER_SOUND_VIBRATE_COOLDOWN_MS) {
    logMobileIntegrity('vibrate_suppressed_cooldown', {
      type: alertTypeUpper,
      msLeft: SERVER_SOUND_VIBRATE_COOLDOWN_MS - (now - lastServerVibrateAt),
    });
    return;
  }
  lastServerVibrateAt = now;
  navigator.vibrate([200, 100, 200]);
  logMobileIntegrity('vibrate_triggered', { type: alertTypeUpper });
}

function playServerCriticalBeep() {
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || /** @type {any} */(window).webkitAudioContext)();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.frequency.value = 620;
    osc.type = 'sine';
    gain.gain.setValueAtTime(0.045, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.18);
    osc.start(audioCtx.currentTime);
    osc.stop(audioCtx.currentTime + 0.2);
  } catch (e) {
    logMobileIntegrity('sound_error', { err: String(e) });
  }
}

function showAlarm(type, message) {
  clearServerIntegrityTimers();
  serverOverlayHideAfter = 0;
  const overlay = document.getElementById('alarmOverlay');
  document.getElementById('alarmIcon').textContent  = ALARM_ICONS[type] || '⚠️';
  document.getElementById('alarmTitle').textContent = alarmTitle(type);
  document.getElementById('alarmMsg').textContent   = message;
  overlay.classList.add('show');

  playBeep(type);
  vibrate(alarmPattern(type));

  // Auto-dismiss after 8 s so monitoring continues
  clearTimeout(alarmDismissTimer);
  alarmDismissTimer = setTimeout(dismissAlarm, 8000);
}

function dismissAlarm() {
  document.getElementById('alarmOverlay').classList.remove('show');
  clearTimeout(alarmDismissTimer);
  clearServerIntegrityTimers();
  serverOverlayHideAfter = 0;
  document.body.classList.remove('pipeline-alert-active');
}

function alarmTitle(type) {
  return {
    phone_detected:    'Phone Detected!',
    extra_person:      'Extra Person Detected!',
    suspicious_object: 'Suspicious Object!',
    head_down:         'Keep Your Head Up!',
    no_face:           'Face Not Visible!',
    camera_hidden:     'Camera Blocked!',
    extra_device:      'Unauthorized Object!',
    looking_away:      'Eyes On Screen!',
    head_turned:       'Look At Your Screen!',
    arms_under_table:  'Arms Under Table!',
    app_switch:        'Return to ExamShield!',
    hand_detected:     'Hands Detected!',
  }[type] || 'Warning!';
}

function alarmPattern(type) {
  if (['phone_detected', 'extra_person', 'no_face', 'camera_hidden'].includes(type)) {
    return [400, 100, 400, 100, 400];
  }
  return [250, 100, 250];
}

// Web Audio API beep — works without any audio file
let audioCtx = null;
function playBeep(type) {
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || /** @type {any} */(window).webkitAudioContext)();
    const osc   = audioCtx.createOscillator();
    const gain  = audioCtx.createGain();
    osc.connect(gain);
    gain.connect(audioCtx.destination);

    const serious = ['phone_detected', 'extra_person', 'no_face', 'camera_hidden'].includes(type);
    osc.frequency.value = serious ? 880 : 660;
    osc.type = 'square';
    gain.gain.setValueAtTime(0.3, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + (serious ? 1.0 : 0.5));
    osc.start(audioCtx.currentTime);
    osc.stop(audioCtx.currentTime + (serious ? 1.0 : 0.5));
  } catch (_) {}
}

function vibrate(pattern) {
  if ('vibrate' in navigator) navigator.vibrate(pattern);
}

function bumpCounter(key, elId) {
  counts[key]++;
  document.getElementById(elId).textContent = counts[key];
}

function mapPipelineTypeToLocal(serverType) {
  const u = String(serverType || '').toUpperCase();
  if (u === 'MOBILE_DEVICE') return 'phone_detected';
  if (u === 'MULTI_FACE') return 'extra_person';
  if (u === 'NO_FACE' || u === 'NO_FACE_CONFIRMED') return 'no_face';
  if (u === 'CAMERA_HIDDEN') return 'camera_hidden';
  if (u === 'EXTRA_DEVICE' || u === 'TABLET_DEVICE') return 'extra_device';
  if (u === 'GAZE_AWAY' || u === 'LOOKING_AWAY' || u === 'LOOKING_AWAY_LONG') return 'looking_away';
  return 'suspicious_object';
}

function onCriticalServerAlert(data) {
  const typ = String((data && data.type) || '').toUpperCase();
  const tier = String((data && data.severity_tier) || '').toUpperCase();
  const dispTier = String((data && data.display_severity_tier) || '').toUpperCase();
  const sev = String((data && data.severity) || '').toLowerCase();
  logMobileIntegrity('critical_alert_received', { type: typ, tier, severity: sev, dispTier });

  const tierOk =
    tier === 'CRITICAL' ||
    tier === 'HIGH' ||
    dispTier === 'CRITICAL' ||
    dispTier === 'HIGH' ||
    sev === 'critical' ||
    sev === 'high' ||
    sev === 'medium';
  if (!PIPELINE_FULLSCREEN_ALERT_TYPES.has(typ) && !tierOk) {
    logMobileIntegrity('overlay_suppressed_low_priority', { type: typ, tier, sev, dispTier });
    return;
  }

  const now = Date.now();
  const msg =
    (data && (data.display_description || data.message || data.detail)) ||
    'Exam integrity alert';
  const sig = `${typ}|${String(msg).slice(0, 96)}`;
  if (sig === lastServerCriticalSig && now - lastPipelineAlertAt < SERVER_OVERLAY_DEBOUNCE_MS) {
    serverOverlayHideAfter = Math.max(serverOverlayHideAfter, now + SERVER_OVERLAY_MIN_MS);
    armServerOverlayDismiss();
    logMobileIntegrity('overlay_extended_debounce', { type: typ });
    return;
  }
  lastServerCriticalSig = sig;
  lastPipelineAlertAt = now;

  clearTimeout(alarmDismissTimer);
  const local = mapPipelineTypeToLocal(typ);
  const overlay = document.getElementById('alarmOverlay');
  document.getElementById('alarmIcon').textContent  = ALARM_ICONS[local] || '⚠️';
  const headline =
    (data && data.display_title && String(data.display_title).trim()) || alarmTitle(local);
  document.getElementById('alarmTitle').textContent = headline;
  const sub =
    (data && data.display_action && String(data.display_action).trim()) || '';
  document.getElementById('alarmMsg').textContent = sub
    ? `${String(msg)}\n\n${sub}`
    : String(msg);

  overlay.classList.add('show');
  serverOverlayHideAfter = Math.max(serverOverlayHideAfter, now + SERVER_OVERLAY_MIN_MS);
  armServerOverlayDismiss();

  document.body.classList.add('pipeline-alert-active');
  clearTimeout(pipelinePulseClearTimer);
  pipelinePulseClearTimer = setTimeout(() => {
    document.body.classList.remove('pipeline-alert-active');
    pipelinePulseClearTimer = null;
  }, SERVER_OVERLAY_MIN_MS + 500);

  maybeServerVibrate(typ);
  maybeServerSound(typ);
  streamDebug.lastPipelineEvent = typ;
  logMobileIntegrity('overlay_shown', { type: typ, tier: tier || null });
}

async function pollPipelineAlertsFromApi() {
  if (!isMonitoring || !studentId) return;
  try {
    const r = await fetch(
      `${SERVER_URL}/api/alerts?student_id=${encodeURIComponent(studentId)}&limit=25`,
      { cache: 'no-store' }
    );
    if (!r.ok) return;
    const j = await r.json();
    const rows = j.alerts || [];
    const maxId = rows.reduce((m, x) => Math.max(m, Number(x.id) || 0), 0);
    if (lastSeenServerAlertId === null) {
      lastSeenServerAlertId = maxId;
      return;
    }
    const fresh = rows.filter((a) => (Number(a.id) || 0) > lastSeenServerAlertId);
    lastSeenServerAlertId = maxId;
    fresh.forEach((a) => {
      const src = String(a.source || '').toLowerCase();
      if (!SERVER_ALERT_SOURCES.has(src)) return;
      const sev = String(a.severity || '').toLowerCase();
      if (!['critical', 'high', 'medium'].includes(sev)) return;
      const dispTier = String(a.display_severity_tier || '').toUpperCase();
      onCriticalServerAlert({
        type: a.type,
        severity: a.severity,
        severity_tier: dispTier || undefined,
        display_severity_tier: a.display_severity_tier,
        display_title: a.display_title,
        display_description: a.display_description,
        display_action: a.display_action,
        message: a.display_description || `${a.type} (${a.severity})`,
        detail: typeof a.detail === 'string' ? a.detail.slice(0, 400) : '',
      });
    });
  } catch (e) {
    if (debugMode) debugLog('poll alerts: ' + (e && e.message));
  }
}

// ── Start / Stop ─────────────────────────────────────────────────────
async function startMonitoring() {
  const input = document.getElementById('studentId').value.trim();
  if (!input) { alert('Please enter your Student ID'); return; }

  studentId = input;
  localStorage.setItem('examshield_student_id', studentId);

  streamDebug.framesSent = 0;
  streamDebug.frameStampWindow.length = 0;
  streamDebug.lastFrameTs = 0;
  streamDebug.lastAiOneLiner = '—';
  streamDebug.modelReachHint = '—';
  streamDebug.lastPipelineEvent = '—';
  streamDebug.socketConnected = false;

  const btn = document.querySelector('#loginSection .btn');
  btn.disabled = true;
  btn.textContent = 'Connecting…';

  try {
    await initWebSocket();
    await startCamera();

    // Phone + obstruction detection runs server-side via webcam_model_share on streamed frames.
    document.getElementById('loginSection').classList.remove('active');
    document.getElementById('monitoringSection').classList.add('active');
    document.getElementById('displayStudentId').textContent = studentId;
    isMonitoring = true;

    frameInterval = setInterval(sendFrame, 280);
    serverAlertPollTimer = setInterval(pollPipelineAlertsFromApi, 3500);
    if (streamDebugPanelTimer) clearInterval(streamDebugPanelTimer);
    streamDebugPanelTimer = setInterval(updateStreamDebugPanel, 450);
    pollPipelineAlertsFromApi();

    updateStatus('Monitoring', true);
  } catch (err) {
    console.error('Failed to start:', err);
    alert('Failed to start monitoring: ' + err.message);
    btn.disabled = false;
    btn.textContent = 'Start Monitoring';
  }
}

function stopMonitoring() {
  isMonitoring = false;

  if (mediaStream)   { mediaStream.getTracks().forEach(t => t.stop()); mediaStream = null; }
  if (mpHands)       { mpHands.close(); mpHands = null; }
  if (mpPose)        { mpPose.close();  mpPose  = null; }
  if (frameInterval) { clearInterval(frameInterval); frameInterval = null; }
  if (serverAlertPollTimer) { clearInterval(serverAlertPollTimer); serverAlertPollTimer = null; }
  if (streamDebugPanelTimer) { clearInterval(streamDebugPanelTimer); streamDebugPanelTimer = null; }
  lastSeenServerAlertId = null;
  if (socket)        { socket.disconnect(); socket = null; }

  document.getElementById('monitoringSection').classList.remove('active');
  document.getElementById('loginSection').classList.add('active');
  document.querySelector('#loginSection .btn').disabled = false;
  document.querySelector('#loginSection .btn').textContent = 'Start Monitoring';
  updateStatus('Disconnected', false);
}

// ── WebSocket ─────────────────────────────────────────────────────────
function initWebSocket() {
  return new Promise((resolve, reject) => {
    socket = io(SERVER_URL, { transports: ['websocket', 'polling'] });
    socket.on('connect', () => {
      streamDebug.socketConnected = true;
      updateStatus('Connected', true);
      socket.emit('mobile_connect', {
        student_id: studentId,
        device_info: { userAgent: navigator.userAgent, platform: navigator.platform },
      });
      socket.emit('join', { student_id: studentId });
      resolve();
    });
    socket.on('disconnect', () => {
      streamDebug.socketConnected = false;
      updateStatus('Disconnected', false);
    });
    socket.on('critical_alert', onCriticalServerAlert);
    socket.on('mobile_ai_debug', (msg) => {
      try {
        const fts = msg && msg.face_track_state;
        const faces = msg && msg.mediapipe_face_count;
        const buf = msg && msg.buffer;
        const hasBuf = buf && buf.has_frame;
        const yms = msg && msg.yolo_ms != null ? ` yolo_ms=${msg.yolo_ms}` : '';
        streamDebug.lastAiOneLiner = `state=${fts} faces=${faces}${yms}`.slice(0, 160);
        if (msg && msg.frame_reaching_model) {
          streamDebug.modelReachHint = 'yes (worker loop)';
        } else if (hasBuf) {
          streamDebug.modelReachHint = 'buffer has frame';
        } else {
          streamDebug.modelReachHint = buf ? 'buffer empty/stale' : 'no buffer snapshot';
        }
      } catch (_) {
        streamDebug.lastAiOneLiner = '(parse err)';
      }
      const el = document.getElementById('aiDebugOverlay');
      if (!el) return;
      el.classList.add('show');
      try {
        el.textContent = JSON.stringify(msg, null, 2);
      } catch (_) {
        el.textContent = String(msg);
      }
    });
    socket.on('connect_error', reject);
  });
}

// ── Camera ────────────────────────────────────────────────────────────
async function startCamera() {
  mediaStream = await navigator.mediaDevices.getUserMedia({
    video: { facingMode: 'user', width: { ideal: 1280 }, height: { ideal: 720 } },
    audio: false,
  });
  const video = document.getElementById('videoPreview');
  video.srcObject = mediaStream;
  await video.play();
  document.getElementById('cameraStatus').textContent = 'Active (Front)';
}

// ── Frame streaming ───────────────────────────────────────────────────
function sendFrame() {
  if (!isMonitoring || !socket) return;
  const video = document.getElementById('videoPreview');
  if (!video.videoWidth) return;

  const canvas = document.getElementById('canvas');
  canvas.width  = video.videoWidth;
  canvas.height = video.videoHeight;
  canvas.getContext('2d').drawImage(video, 0, 0);

  socket.emit('mobile_frame', {
    student_id: studentId,
    frame: canvas.toDataURL('image/jpeg', 0.92),
    timestamp: new Date().toISOString(),
  });
  markFrameSent();
}

// ════════════════════════════════════════════════════════════════════
//  DETECTOR 1 — MediaPipe Hands
// ════════════════════════════════════════════════════════════════════
async function initHandDetection() {
  setDetectorStatus('hands', 'loading');
  const HandsClass = window.Hands;
  if (!HandsClass) {
    setDetectorStatus('hands', 'error');
    console.warn('MediaPipe Hands not available');
    return;
  }

  try {
    mpHands = new HandsClass({ locateFile: f => `https://cdn.jsdelivr.net/npm/@mediapipe/hands/${f}` });
    mpHands.setOptions({ maxNumHands: 2, modelComplexity: 0, minDetectionConfidence: 0.5, minTrackingConfidence: 0.4 });
    mpHands.onResults(onHandResults);

    const video = document.getElementById('videoPreview');
    // Warm up — first send initialises the WASM model
    await mpHands.send({ image: video });
    setDetectorStatus('hands', 'ok');

    async function loop() {
      if (!isMonitoring || !mpHands) return;
      try { await mpHands.send({ image: video }); } catch (_) {}
      setTimeout(loop, 200);
    }
    loop();
  } catch (e) {
    setDetectorStatus('hands', 'error');
    console.warn('Hands init failed:', e);
  }
}

function onHandResults(results) {
  if (!results.multiHandLandmarks?.length) return;
  if (!canAlert('hand_detected')) return;

  const num = results.multiHandLandmarks.length;
  bumpCounter('hand', 'handCount');
  sendAlert('hand_detected', { num_hands: num }, 0.92);
  showAlarm('hand_detected', `${num} hand(s) visible in camera view.`);
}

// ════════════════════════════════════════════════════════════════════
//  DETECTOR 2 — TensorFlow.js COCO-SSD  (phone / extra person / objects)
// ════════════════════════════════════════════════════════════════════
async function initObjectDetection() {
  setDetectorStatus('coco', 'loading');
  if (!window.cocoSsd) {
    setDetectorStatus('coco', 'error');
    console.warn('COCO-SSD script not loaded');
    return;
  }
  try {
    cocoModel = await window.cocoSsd.load({ base: 'lite_mobilenet_v2' });
    setDetectorStatus('coco', 'ok');
    console.log('COCO-SSD ready');
    startObjectDetectionLoop();
  } catch (e) {
    setDetectorStatus('coco', 'error');
    console.warn('COCO-SSD load failed:', e);
  }
}

function startObjectDetectionLoop() {
  const video = document.getElementById('videoPreview');

  async function loop() {
    if (!isMonitoring || !cocoModel) return;
    try {
      const preds = await cocoModel.detect(video);
      // Always log raw detections in debug mode
      if (preds.length) {
        debugLog(preds.map(p => `${p.class} ${(p.score * 100).toFixed(0)}%`).join(', '));
      } else {
        debugLog('No objects detected');
      }
      processObjects(preds);
    } catch (e) {
      debugLog('COCO error: ' + e.message);
    }
    setTimeout(loop, 2000);  // every 2 s
  }
  loop();
}

function processObjects(predictions) {
  if (!predictions?.length) return;

  const phones  = predictions.filter(p => p.class === 'cell phone'  && p.score > 0.30);
  const persons = predictions.filter(p => p.class === 'person'      && p.score > 0.50);
  const books   = predictions.filter(p => p.class === 'book'        && p.score > 0.30);

  // Phone in frame
  if (phones.length && canAlert('phone_detected')) {
    bumpCounter('phone', 'phoneCount');
    sendAlert('phone_detected', { count: phones.length, confidence: phones[0].score }, phones[0].score);
    showAlarm('phone_detected', `A phone was detected in your camera view. Put it away immediately.`);
  }

  // Extra person beside student
  if (persons.length > 1 && canAlert('extra_person')) {
    bumpCounter('object', 'objectCount');
    sendAlert('extra_person', { persons_detected: persons.length }, 0.85);
    showAlarm('extra_person', `${persons.length} people detected. Only you should be visible.`);
  }

  // Book/paper (possible cheat sheet)
  if (books.length && canAlert('suspicious_object')) {
    bumpCounter('object', 'objectCount');
    sendAlert('suspicious_object', { object: 'book/paper', confidence: books[0].score }, books[0].score);
    showAlarm('suspicious_object', `A book or paper was detected. No materials are allowed.`);
  }
}

// ════════════════════════════════════════════════════════════════════
//  DETECTOR 3 — MediaPipe Pose  (arms under table / head down / head turned)
// ════════════════════════════════════════════════════════════════════
async function initPoseDetection() {
  setDetectorStatus('pose', 'loading');
  const PoseClass = window.Pose;
  if (!PoseClass) {
    setDetectorStatus('pose', 'error');
    console.warn('MediaPipe Pose not available');
    return;
  }

  try {
    mpPose = new PoseClass({ locateFile: f => `https://cdn.jsdelivr.net/npm/@mediapipe/pose/${f}` });
    mpPose.setOptions({
      modelComplexity: 0,          // 0 = lite, fastest on mobile
      smoothLandmarks: true,
      enableSegmentation: false,
      minDetectionConfidence: 0.4,
      minTrackingConfidence: 0.4,
    });
    mpPose.onResults(onPoseResults);

    const video = document.getElementById('videoPreview');
    await mpPose.send({ image: video });  // warm up
    setDetectorStatus('pose', 'ok');

    async function loop() {
      if (!isMonitoring || !mpPose) return;
      try { await mpPose.send({ image: video }); } catch (_) {}
      setTimeout(loop, 300);
    }
    loop();
  } catch (e) {
    setDetectorStatus('pose', 'error');
    console.warn('Pose init failed:', e);
  }
}

function onPoseResults(results) {
  const lm = results.poseLandmarks;
  if (!lm) return;

  const now = Date.now();

  // Landmarks (normalized 0-1, y increases downward)
  const nose        = lm[0];
  const leftEar     = lm[7];
  const rightEar    = lm[8];
  const leftShoulder  = lm[11];
  const rightShoulder = lm[12];
  const leftWrist   = lm[15];
  const rightWrist  = lm[16];
  const leftHip     = lm[23];
  const rightHip    = lm[24];

  // ── Arms under table ────────────────────────────────────────────
  // Wrists visible AND significantly below hips in the frame
  const hipMidY = (leftHip.y + rightHip.y) / 2;
  const wristVisible = (leftWrist.visibility > 0.4 || rightWrist.visibility > 0.4);
  const wristBelowHip = (leftWrist.y > hipMidY + 0.12 || rightWrist.y > hipMidY + 0.12);

  if (wristVisible && wristBelowHip) {
    if (!armsLowSince) armsLowSince = now;
    if (now - armsLowSince > 2500 && canAlert('arms_under_table')) {
      bumpCounter('pose', 'poseCount');
      sendAlert('arms_under_table', { detail: 'wrists below hip level for 2.5s' }, 0.80);
      showAlarm('arms_under_table', `Your hands are not visible. Keep them on the desk.`);
    }
  } else {
    armsLowSince = 0;
  }

  // ── Head down (reading notes on desk) ───────────────────────────
  const shoulderMidY = (leftShoulder.y + rightShoulder.y) / 2;
  const headDown = nose.visibility > 0.5 && nose.y > shoulderMidY - 0.08;

  if (headDown) {
    if (!headDownSince) headDownSince = now;
    if (now - headDownSince > 3000 && canAlert('head_down')) {
      bumpCounter('pose', 'poseCount');
      sendAlert('head_down', { detail: 'head bowed below shoulder level for 3s' }, 0.78);
      showAlarm('head_down', `You have been looking down for too long. Look at your screen.`);
    }
  } else {
    headDownSince = 0;
  }

  // ── Head turned sideways (looking at neighbor) ───────────────────
  // When head turns, one ear becomes much less visible than the other
  const earVisibilityDiff = Math.abs((leftEar.visibility || 0) - (rightEar.visibility || 0));
  // Also: nose deviates far from the midpoint between the two ears
  const earMidX = (leftEar.x + rightEar.x) / 2;
  const noseDrift = Math.abs(nose.x - earMidX);

  if (earVisibilityDiff > 0.55 && noseDrift > 0.08 && canAlert('head_turned')) {
    bumpCounter('pose', 'poseCount');
    const dir = leftEar.visibility > rightEar.visibility ? 'right' : 'left';
    sendAlert('head_turned', { direction: dir, ear_diff: earVisibilityDiff.toFixed(2) }, 0.75);
    showAlarm('head_turned', `You are looking to the ${dir}. Face your screen.`);
  }
}

// ── App switching ─────────────────────────────────────────────────────
function handleVisibilityChange() {
  if (!document.hidden || !isMonitoring) return;
  // App-switch alerts disabled — server webcam_model_share handles proctoring.
}

// ── QR Scanner ───────────────────────────────────────────────────────
async function showQRScanner() {
  const overlay = document.getElementById('qrOverlay');
  const video   = document.getElementById('qrVideo');
  overlay.classList.add('active');

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
    video.srcObject = stream;

    const codeReader = new ZXing.BrowserQRCodeReader();
    const result = await codeReader.decodeOnceFromVideoElement(video);
    const pairing = JSON.parse(result.text);

    document.getElementById('studentId').value = pairing.student_id;
    localStorage.setItem('examshield_student_id', pairing.student_id);

    stream.getTracks().forEach(t => t.stop());
    overlay.classList.remove('active');
    alert('QR scanned! Student ID: ' + pairing.student_id);
  } catch (err) {
    console.error('QR scan error:', err);
    alert('QR scan failed: ' + err.message);
    closeQRScanner();
  }
}

function closeQRScanner() {
  const video = document.getElementById('qrVideo');
  if (video.srcObject) video.srcObject.getTracks().forEach(t => t.stop());
  document.getElementById('qrOverlay').classList.remove('active');
}
