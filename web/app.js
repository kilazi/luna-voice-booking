// luna-voice: mic -> VAD -> STT -> Agentplace agent (Luna) -> TTS, with barge-in and per-turn latency.
'use strict';

const Q = new URLSearchParams(location.search);
const BASE = Q.get('fix') === '0';
const CFG = {
  // stt=ctx (default): send the agent's last question to STT as context + reject non-Latin transcripts (the fix)
  // stt=plain: raw transcription, what we started with
  sttMode: Q.get('stt') || (BASE ? 'plain' : 'ctx'),
  // tts=stream (default): play 24 kHz PCM as it arrives; tts=file: wait for the whole mp3
  ttsMode: Q.get('tts') || (BASE ? 'file' : 'stream'),
  endpointMs: +(Q.get('endpoint') || 700), // silence that ends a customer turn
  bargeMs: +(Q.get('barge') || 200),       // speech needed while the agent talks before we cut it off
  prerollMs: 300,
  test: Q.get('test') || '',
};

const $ = (s) => document.querySelector(s);
const now = () => performance.now();
const log = (...a) => console.log('[lv]', ...a);

const LV = (window.LV = {
  cfg: CFG, turns: [], events: [], state: 'off', session: crypto.randomUUID(),
  lastAgentText: '', onAgentDone: null, onAgentStart: null, onTurnText: null,
});

let ctx, workletNode, inject, agentOut, recDest, recorder, recChunks = [];

// ---------- UI ----------
function setState(s) {
  LV.state = s;
  const el = $('#state');
  if (el) { el.textContent = { off: 'Not started', listening: 'Listening', thinking: 'Thinking', speaking: 'Agent speaking' }[s] || s; el.dataset.s = s; }
}
function addMsg(who, text, extra) {
  const box = $('#transcript');
  const d = document.createElement('div');
  d.className = 'msg ' + who;
  const t = document.createElement('div');
  t.className = 'bubble';
  t.textContent = text;
  d.appendChild(t);
  const m = document.createElement('div'); m.className = 'meta'; m.innerHTML = extra || ''; d.appendChild(m);
  box.appendChild(d);
  box.scrollTop = box.scrollHeight;
  return d;
}
function addNote(text, cls) {
  const box = $('#transcript');
  const d = document.createElement('div');
  d.className = 'note ' + (cls || '');
  d.textContent = text;
  box.appendChild(d);
  box.scrollTop = box.scrollHeight;
}
const s1 = (ms) => (ms / 1000).toFixed(2) + ' s';
function pct(arr, p) {
  if (!arr.length) return NaN;
  const a = [...arr].sort((x, y) => x - y);
  const i = (a.length - 1) * p, lo = Math.floor(i), hi = Math.ceil(i);
  return a[lo] + (a[hi] - a[lo]) * (i - lo);
}
function renderStats() {
  const done = LV.turns.filter((t) => t.total != null);
  const el = $('#stats');
  if (!el || !done.length) return;
  const row = (label, key) => {
    const v = done.map((t) => t[key]).filter((x) => x != null);
    return `<tr><td>${label}</td><td>${s1(pct(v, 0.5))}</td><td>${s1(pct(v, 0.9))}</td></tr>`;
  };
  const barges = LV.events.filter((e) => e.type === 'barge-in').map((e) => e.cutMs);
  el.innerHTML = `<table><thead><tr><th>${done.length} turns · STT ${CFG.sttMode} · TTS ${CFG.ttsMode}</th><th>median</th><th>p90</th></tr></thead><tbody>
    ${row('End of speech → first agent audio', 'total')}
    ${row('Endpointing (silence wait)', 'endpoint')}
    ${row('Speech-to-text', 'stt')}
    ${row('Agent (Luna via MCP)', 'agent')}
    ${row('TTS to first audio', 'tts')}
    ${barges.length ? `<tr><td>Barge-in: speech onset → agent audio cut</td><td>${Math.round(pct(barges, 0.5))} ms</td><td>${Math.round(pct(barges, 0.9))} ms</td></tr>` : ''}
    </tbody></table>`;
}

// ---------- audio graph ----------
async function initAudio(useMic) {
  ctx = new AudioContext({ latencyHint: 'interactive' });
  await ctx.audioWorklet.addModule('capture-worklet.js');
  workletNode = new AudioWorkletNode(ctx, 'capture-processor', { numberOfInputs: 1, numberOfOutputs: 0 });
  workletNode.port.onmessage = (e) => onFrame(e.data.samples);
  agentOut = ctx.createGain();
  agentOut.connect(ctx.destination);
  recDest = ctx.createMediaStreamDestination();
  agentOut.connect(recDest);
  if (useMic) {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    ctx.createMediaStreamSource(stream).connect(workletNode);
  } else {
    // test mode: the simulated caller's audio is injected here, through the same VAD/STT path as a mic
    inject = ctx.createGain();
    inject.connect(workletNode);
    inject.connect(recDest);
    inject.connect(ctx.destination);
  }
  if (ctx.state !== 'running') await ctx.resume();
}

// ---------- VAD + endpointing ----------
const FRAME_MS = 20;
let noiseFloor = 0.003, voicedRun = 0, silentRun = 0, inSpeech = false;
let preroll = [], utter = [], speechStartAt = 0, lastVoicedAt = 0, bargeArmed = false;

LV.dbg = () => ({ noiseFloor, inSpeech, voicedRun, silentRun, utter: utter.length, ctxState: ctx && ctx.state, ctxTime: ctx && ctx.currentTime });
function rms(a) { let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * a[i]; return Math.sqrt(s / a.length); }

function onFrame(samples) {
  const t = now();
  const level = rms(samples);
  const meter = $('#meter i');
  if (meter) meter.style.width = Math.min(100, level * 900) + '%';
  // while the agent talks in a live room, echo leaks in; demand more energy before it counts as speech
  const thr = Math.max(0.012, noiseFloor * 3.5) * (LV.state === 'speaking' && !inject ? 2.2 : 1);
  const voiced = level > thr;
  if (!inSpeech && !voiced) noiseFloor = noiseFloor * 0.97 + level * 0.03;

  preroll.push(samples);
  if (preroll.length > CFG.prerollMs / FRAME_MS) preroll.shift();

  if (voiced) { voicedRun++; silentRun = 0; lastVoicedAt = t; } else { silentRun++; voicedRun = 0; }

  if (!inSpeech) {
    if (voicedRun >= 3) { // 60 ms of energy = speech onset
      inSpeech = true;
      speechStartAt = t - 60;
      utter = preroll.slice();
      bargeArmed = LV.state === 'speaking';
      LV.events.push({ type: 'speech-start', t: speechStartAt, during: LV.state });
      if (LV.state === 'thinking') supersedePending();
    }
    return;
  }
  utter.push(samples);
  // barge-in: customer keeps talking over the agent -> cut the agent audio now
  if (bargeArmed && LV.state === 'speaking' && t - speechStartAt >= CFG.bargeMs) {
    bargeArmed = false;
    const cutAt = stopPlayback();
    const ev = { type: 'barge-in', t: cutAt, cutMs: Math.round(cutAt - speechStartAt), heard: playback.heardText() };
    LV.events.push(ev);
    addNote(`Barge-in: customer started talking, agent audio cut ${ev.cutMs} ms after speech onset`, 'barge');
    setState('listening');
  }
  if (silentRun * FRAME_MS >= CFG.endpointMs) {
    inSpeech = false;
    const samplesAll = utter; utter = [];
    const dur = samplesAll.length * FRAME_MS;
    if (dur - CFG.endpointMs < 250) return; // a click or a cough, not a turn
    handleUtterance(samplesAll, lastVoicedAt, t);
  }
}

// ---------- WAV ----------
function toWav16k(frames) {
  const total = frames.reduce((n, f) => n + f.length, 0);
  const all = new Float32Array(total);
  let o = 0; for (const f of frames) { all.set(f, o); o += f.length; }
  const ratio = ctx.sampleRate / 16000;
  const n = Math.floor(total / ratio);
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const w = (p, s) => { for (let i = 0; i < s.length; i++) v.setUint8(p + i, s.charCodeAt(i)); };
  w(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); w(8, 'WAVE'); w(12, 'fmt ');
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, 'data'); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    let acc = 0; const a = Math.floor(i * ratio), b = Math.max(a + 1, Math.floor((i + 1) * ratio));
    for (let j = a; j < b; j++) acc += all[j];
    const s = Math.max(-1, Math.min(1, acc / (b - a)));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buf], { type: 'audio/wav' });
}

// ---------- turn pipeline ----------
let turnSeq = 0, pendingTurn = null;

let carryText = ''; // words of a turn the caller kept talking over: sent together with the next utterance
function supersedePending() {
  if (pendingTurn && !pendingTurn.spoken) {
    pendingTurn.superseded = true;
    if (pendingTurn.text) carryText = (carryText + ' ' + pendingTurn.text).trim();
    else pendingTurn.carryLater = true; // STT still running: its text is carried when it lands
    addNote('Caller kept talking before the agent answered: holding that reply and merging both parts', 'barge');
  }
}

async function postJSON(url, body) {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error(url + ' ' + r.status + ' ' + (await r.text()).slice(0, 200));
  return r.json();
}

async function handleUtterance(frames, speechEnd, endpointAt) {
  const turn = { id: ++turnSeq, speechEnd, endpoint: Math.round(endpointAt - speechEnd) };
  pendingTurn = turn;
  LV.turns.push(turn);
  setState('thinking');
  try {
    const wav = toWav16k(frames);
    let t0 = now();
    let sttUrl = '/api/stt';
    if (CFG.sttMode === 'ctx') {
      // tell the recogniser what the customer is answering: short answers (a bare name) are where it slips
      const lastQ = (LV.lastAgentText.match(/[^.!?]*\?/g) || [LV.lastAgentText]).pop().trim().slice(-200);
      sttUrl += '?prompt=' + encodeURIComponent('Phone call to Ringhand Home Services, a US home-services company. The agent just asked: ' + lastQ);
    }
    const r = await fetch(sttUrl, { method: 'POST', body: wav });
    if (!r.ok) throw new Error(r.status === 429 ? (await r.text()) : 'stt ' + r.status);
    const sttRes = await r.json();
    turn.stt = Math.round(now() - t0);
    turn.text = sttRes.text; turn.conf = sttRes.conf; turn.minConf = sttRes.min_conf;
    const confTxt = sttRes.conf != null ? ` · conf ${Math.round(sttRes.conf * 100)}%` : '';
    turn.userEl = addMsg('user', turn.text || '(nothing recognised)', `heard by STT in ${s1(turn.stt)}${confTxt}`);
    if (LV.onTurnText) LV.onTurnText(turn);
    if (turn.superseded) { if (turn.carryLater && turn.text) carryText = (carryText + ' ' + turn.text).trim(); return; }
    if (carryText) {
      turn.text = carryText + ' ' + turn.text; carryText = ''; turn.merged = true;
      turn.userEl.querySelector('.bubble').textContent = turn.text;
      turn.userEl.querySelector('.meta').textContent += ' · merged with the part before the pause';
    }
    const nonLatin = /[^\u0000-\u024F\u1E00-\u1EFF\u2000-\u206F\s]/.test(turn.text || '');
    if (!turn.text || (CFG.sttMode === 'ctx' && (nonLatin || turn.text.replace(/[^a-z0-9]/gi, '').length < 2))) {
      // nothing usable: do not bother the agent, ask again locally
      turn.local = true;
      await speak("Sorry, I didn't catch that. Could you say it again?", turn);
      return;
    }
    t0 = now();
    const a = await postJSON('/api/agent', { session: LV.session, text: turn.text });
    turn.agent = Math.round(now() - t0);
    turn.reply = a.reply || "Sorry, could you say that once more?";
    if (turn.superseded) { addNote('(dropped reply: ' + a.reply.slice(0, 80) + '…)'); return; }
    await speak(turn.reply, turn);
  } catch (e) {
    console.error(e);
    addNote('Error: ' + e.message, 'err');
    setState('listening');
  }
}

// ---------- playback ----------
const playback = {
  sources: [], abort: null, startedAt: 0, totalSec: 0, text: '', active: false,
  heardText() {
    if (!this.text || !this.totalSec) return '';
    const frac = Math.min(1, (now() - this.startedAt) / 1000 / this.totalSec);
    return this.text.slice(0, Math.round(this.text.length * frac));
  },
};

function stopPlayback() {
  const t = now();
  for (const s of playback.sources) { try { s.stop(); } catch (_) {} }
  playback.sources = [];
  if (playback.abort) playback.abort.abort();
  playback.active = false;
  if (playback.done) { const d = playback.done; playback.done = null; d('cut'); }
  return t;
}

function speak(text, turn) {
  return new Promise(async (resolve) => {
    stopPlayback();
    LV.lastAgentText = text;
    setState('speaking');
    playback.text = text; playback.totalSec = 0; playback.active = true;
    playback.done = (how) => { resolve(how); };
    const meta = addMsg('agent', text, '');
    const ac = new AbortController(); playback.abort = ac;
    const t0 = now();
    let firstAt = null;
    const markFirst = (when) => {
      if (firstAt != null) return;
      firstAt = when; playback.startedAt = when; turn.spoken = true;
      turn.tts = Math.round(when - t0);
      turn.total = Math.round(when - turn.speechEnd);
      const parts = [`endpoint ${s1(turn.endpoint)}`, `STT ${s1(turn.stt)}`];
      if (turn.agent != null) parts.push(`agent ${s1(turn.agent)}`);
      parts.push(`TTS ${s1(turn.tts)}`);
      meta.querySelector('.meta').innerHTML = turn.greeting
        ? `greeting · agent ${s1(turn.agent)} · TTS ${s1(turn.tts)}`
        : `<b>${s1(turn.total)}</b> end of speech → first audio &nbsp;·&nbsp; ${parts.join(' · ')}`;
      renderStats();
      if (LV.onAgentStart) LV.onAgentStart(turn);
    };
    const finish = () => {
      if (!playback.active) return;
      playback.active = false;
      if (LV.state === 'speaking') setState('listening');
      const d = playback.done; playback.done = null; if (d) d('done');
      if (LV.onAgentDone) LV.onAgentDone(turn);
    };
    try {
      const res = await fetch('/api/tts', {
        method: 'POST', signal: ac.signal, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, mode: CFG.ttsMode }),
      });
      if (!res.ok) throw new Error(res.status === 429 ? (await res.text()) : 'tts ' + res.status);
      if (CFG.ttsMode === 'file') {
        const ab = await res.arrayBuffer();
        const buf = await ctx.decodeAudioData(ab);
        if (!playback.active) return;
        const src = ctx.createBufferSource();
        src.buffer = buf; src.connect(agentOut);
        const when = ctx.currentTime + 0.02;
        src.start(when);
        playback.sources.push(src); playback.totalSec = buf.duration;
        markFirst(now() + 20);
        src.onended = finish;
      } else {
        // PCM 24 kHz s16le, scheduled chunk by chunk as it arrives
        const reader = res.body.getReader();
        let nextTime = 0, carry = new Uint8Array(0), lastSrc = null, first = true;
        for (;;) {
          const { done, value } = await reader.read();
          if (!playback.active) return;
          if (value) {
            const joined = new Uint8Array(carry.length + value.length);
            joined.set(carry); joined.set(value, carry.length);
            const minBytes = first ? 2400 : 4800; // 50 ms for the first chunk, then 100 ms
            if (joined.length < minBytes && !done) { carry = joined; continue; }
            const usable = joined.length - (joined.length % 2);
            carry = joined.slice(usable);
            const n = usable / 2;
            if (n > 0) {
              const dv = new DataView(joined.buffer, joined.byteOffset, usable);
              const ab = ctx.createBuffer(1, n, 24000);
              const ch = ab.getChannelData(0);
              for (let i = 0; i < n; i++) ch[i] = dv.getInt16(i * 2, true) / 32768;
              const src = ctx.createBufferSource();
              src.buffer = ab; src.connect(agentOut);
              const lead = first ? 0.06 : 0.02; // small jitter buffer
              const when = Math.max(nextTime, ctx.currentTime + lead);
              src.start(when);
              nextTime = when + ab.duration;
              playback.sources.push(src); playback.totalSec += ab.duration; lastSrc = src;
              if (first) { first = false; markFirst(now() + (when - ctx.currentTime) * 1000); }
            }
          }
          if (done) break;
        }
        if (lastSrc) lastSrc.onended = finish; else finish();
      }
    } catch (e) {
      if (e.name !== 'AbortError') { console.error(e); addNote('TTS error: ' + e.message, 'err'); }
      if (playback.active) finish();
    }
  });
}

// ---------- start ----------
async function greet() {
  const turn = { id: ++turnSeq, speechEnd: now(), endpoint: 0, stt: 0, greeting: true };
  setState('thinking');
  const a = await postJSON('/api/agent', { session: LV.session, text: 'Hello?' });
  turn.agent = a.ms;
  await speak(a.reply, turn);
  turn.total = null; // the greeting is not a measured customer turn
  renderStats();
}

LV.start = async function (useMic = true, opts = {}) {
  const howto = $('#howto'); if (howto) howto.remove();
  await initAudio(useMic);
  setState('listening');
  addNote(`Session started · STT ${CFG.sttMode === 'ctx' ? 'with question context (fix on)' : 'plain (baseline)'} · TTS ${CFG.ttsMode === 'stream' ? 'streamed' : 'whole file'} · endpoint ${CFG.endpointMs} ms`);
  if (opts.greet !== false) await greet();
};
LV.greet = greet;
LV.beep = function () { // sync mark for the recordings: 120 ms 1 kHz tone into the recording bus
  const o = ctx.createOscillator(), g = ctx.createGain();
  o.frequency.value = 1000; g.gain.value = 0.5; o.connect(g); g.connect(recDest);
  o.start(); o.stop(ctx.currentTime + 0.12);
};

// ---------- test hooks (used by the recorded scenarios) ----------
LV.injectClip = async function (url) {
  const ab = await (await fetch(url)).arrayBuffer();
  const buf = await ctx.decodeAudioData(ab);
  const src = ctx.createBufferSource();
  src.buffer = buf; src.connect(inject);
  src.start();
  return new Promise((res) => { src.onended = () => res(buf.duration); });
};
LV.startRecording = function () {
  recChunks = [];
  recorder = new MediaRecorder(recDest.stream, { mimeType: 'audio/webm;codecs=opus' });
  recorder.ondataavailable = (e) => e.data.size && recChunks.push(e.data);
  recorder.start(250);
  return now();
};
LV.stopRecording = function () {
  return new Promise((res) => {
    recorder.onstop = async () => {
      const b = new Blob(recChunks, { type: 'audio/webm' });
      const bytes = new Uint8Array(await b.arrayBuffer());
      let s = ''; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
      res(btoa(s));
    };
    recorder.stop();
  });
};

document.addEventListener('DOMContentLoaded', () => {
  const btn = $('#start');
  $('#mode').textContent = `STT: ${CFG.sttMode === 'ctx' ? 'question context' : 'plain'} · TTS: ${CFG.ttsMode === 'stream' ? 'streamed' : 'whole file'}`;
  if (CFG.test) {
    btn.hidden = true;
    const sc = document.createElement('script'); sc.src = 'caller.js'; document.body.appendChild(sc);
    return;
  }
  btn.addEventListener('click', async () => {
    btn.disabled = true;
    try { await LV.start(true); btn.hidden = true; $('#hint').hidden = false; }
    catch (e) { btn.disabled = false; addNote('Could not start: ' + e.message, 'err'); }
  });
});
