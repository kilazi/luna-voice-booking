// Simulated caller for the recorded tests (?test=<scenario>).
// It listens to what the agent asks and injects the matching pre-recorded customer clip
// into the same VAD -> STT -> agent -> TTS path a real microphone uses.
'use strict';
(async () => {
  const name = LV.cfg.test;
  const sc = await (await fetch(`clips/${name}/scenario.json`)).json();
  const ptr = {};
  let lastSlot = 'service', turns = 0, interrupted = false, finished = false;
  const status = (t) => { window.__callerStatus = t; };

  function clipFor(slot) {
    const list = sc.answers[slot] || sc.answers.yes;
    const i = Math.min(ptr[slot] || 0, list.length - 1);
    ptr[slot] = (ptr[slot] || 0) + 1;
    return list[i];
  }

  function classify(text) {
    const t = text.toLowerCase();
    const qs = t.split(/(?<=[.?!])\s+/).filter((x) => x.includes('?'));
    const q = qs.length ? qs[qs.length - 1] : t;
    if (/\brh-?\s?\d{3,}/.test(t) && !/shall i confirm|should i confirm|want me to confirm/.test(t)) return 'done';
    if (/shall i confirm|should i confirm|want me to confirm|ready to confirm|confirm (the|this|your) (test )?booking\?/.test(t)) return 'confirm';
    if (/didn.?t (quite )?catch|repeat|say (that|it) again|unclear|clarify|not sure (i|what|which)|couldn.?t (quite )?(make|hear|understand)|cut off|garbled/.test(t)) return 'repeat';
    if (lastSlot === 'name' && sc.forceNameCorrection && !(ptr.nameconfirm > 0)) return 'nameconfirm';
    if (lastSlot === 'name' && /spell|[a-z]-[a-z]-[a-z]|right|correct|did i get/.test(q)) return 'nameconfirm';
    if (/\bname\b/.test(q)) return 'name';
    if (/address|\bstate\b|street|city|zip/.test(q)) return 'address';
    if (/phone|number/.test(q)) return 'phone';
    if (/\bday\b|time|when|window|morning|afternoon|evening|schedule/.test(q)) return 'time';
    if (/which service|what service|which of|tune-up|drain|inspection|help with/.test(q)) return 'service';
    return 'yes';
  }

  async function say(slot) {
    const clip = clipFor(slot);
    turns++;
    status(`turn ${turns}: ${slot} -> ${clip.file}`);
    LV.events.push({ type: 'caller', slot, file: clip.file, script: clip.text, t: performance.now() });
    await LV.injectClip(`clips/${name}/${clip.file}`);
  }

  LV.onAgentStart = (turn) => {
    // interruption scenario: talk over the agent while it reads the booking back
    if (sc.interrupt && !interrupted && classify(LV.lastAgentText) === sc.interrupt.on) {
      interrupted = true;
      setTimeout(() => {
        LV.events.push({ type: 'caller', slot: 'interrupt', file: sc.interrupt.clip.file, script: sc.interrupt.clip.text, t: performance.now() });
        status('interrupting');
        LV.injectClip(`clips/${name}/${sc.interrupt.clip.file}`);
      }, sc.interrupt.afterMs);
    }
  };

  LV.onAgentDone = async () => {
    if (finished) return;
    const slot = classify(LV.lastAgentText);
    if (slot === 'done' || turns >= (sc.maxTurns || 14)) {
      finished = true;
      status('done');
      setTimeout(() => { window.__testDone = true; }, 2500);
      return;
    }
    let use = slot;
    if (slot === 'repeat') use = lastSlot;
    else if (slot !== 'yes' && slot !== 'nameconfirm' && slot !== 'confirm') lastSlot = slot;
    await new Promise((r) => setTimeout(r, sc.gapMs || 700));
    if (LV.state !== 'listening') return; // something else already moved the call on
    await say(use);
  };

  window.__callerReady = true;
  status('ready');
})();
