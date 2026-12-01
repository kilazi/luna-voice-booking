# luna-voice-booking

A browser voice front end for an [Agentplace](https://agentplace.io) booking agent running on the free **Luna** model. The caller talks, the agent answers out loud, the caller can cut in at any time, and every turn shows where the time went.

- Agent (public, no sign-in): https://2ddxoiq0aop6.run.agentplace.io/
- Live prototype: https://luna-voice.kilazi.com/
- Recorded tests, latency, before/after: https://luna-voice.kilazi.com/results/

The agent is a receptionist for a small home-services company. It books one of three services (AC tune-up, 60 min, $89; drain cleaning, 90 min, $149; electrical safety inspection, 2 h, $199). It collects the name, phone, address, service, and day and time window, spells the name back, reads the whole booking back, and confirms with a reference. Unclear input gets a request to repeat; it never guesses.

The booking reference is built by the agent from the confirmed booking, not made up: `RH-` + the last 4 digits of the phone + the first three letters of the day, e.g. 512-555-0147 on Thursday gives `RH-0147-THU`. (The recordings were made before this rule was added and still show the agent's earlier random-looking `RH-48xx` numbers.)

## How it works

```
mic ─► AudioWorklet (20 ms frames) ─► VAD + endpointing ─► POST /api/stt   (gpt-4o-mini-transcribe, agent's question as context)
                     │                                       └► POST /api/agent (Agentplace MCP: askAgent on the published agent)
                     └─ barge-in: 200 ms of speech while          └► POST /api/tts   (gpt-4o-mini-tts, 24 kHz PCM streamed)
                        the agent talks cuts its audio  ◄──────────── Web Audio plays chunks as they arrive
```

- `web/app.js`: VAD, endpointing (700 ms of silence), barge-in, turn pipeline, streamed PCM playback, per-turn latency and the stats table.
- `web/capture-worklet.js`: mic samples into 20 ms frames.
- `server/app.py`: static files plus three thin routes, each rate-limited per IP (default 30 agent turns, 60 STT and 60 TTS calls per 10 minutes; `RATE_AGENT`, `RATE_STT`, `RATE_TTS`, `RATE_EXEMPT` to change it). It talks to the published agent over its MCP endpoint (`https://<agent>.run.agentplace.io/mcp`, tool `askAgent`, one `sessionId` per call) and strips internal tool output that sometimes leaks into the reply text.
- `web/caller.js` + `web/clips/`: the simulated caller for the recorded tests. It listens to what the agent asks and plays the matching pre-recorded answer (OpenAI TTS, different voice) into the same pipeline a microphone feeds.
- `data/`: the raw per-turn timings, transcripts and the name trial behind every number below (JSON + CSV).
- `tests/`: scenario runner (headless Chromium, records video and the page's own audio, syncs them on a flash and a beep), the name STT trial, and the results page builder.

## Run it

```sh
export OPENAI_API_KEY=sk-...
pip install -r requirements.txt
python server/app.py            # http://localhost:8171
```
Open http://localhost:8171, click **Start the call** and talk (Chrome; the mic needs localhost or HTTPS). Headphones help in a loud room; echo cancellation is on, and the barge-in threshold is raised while the agent talks.

Or with Docker: `docker build -t luna-voice . && docker run -p 8171:8171 -e OPENAI_API_KEY luna-voice`.

To point it at another published Agentplace agent, set `AGENT_MCP_URL=https://<id>.run.agentplace.io/mcp`.

URL switches: `?stt=plain` (no question context, the baseline), `?tts=file` (wait for the whole TTS file), `?endpoint=500` (silence in ms that ends a turn), `?fix=0` (both baselines).

### Recorded tests

```sh
pip install playwright numpy && playwright install chromium     # plus ffmpeg on PATH
python tests/make_clips.py                                       # caller audio (needs OPENAI_API_KEY)
python tests/run_scenario.py normal "stt=ctx&tts=stream" after http://localhost:8171 out
sh tests/run_all.sh http://localhost:8171 out                   # all scenarios + before/after
python tests/name_trial.py http://localhost:8171 5               # the name STT trial
python tests/build_results.py out site                           # results page
```

## Results

31 customer turns across the four scenarios, measured in the browser from the last voiced audio frame to the first agent audio frame:

| Stage | Median | p90 |
|---|---|---|
| End of speech → first agent audio | 3.82 s | 4.48 s |
| Endpointing (silence wait) | 0.70 s | 0.73 s |
| Speech-to-text | 0.62 s | 0.78 s |
| Agent (Luna, MCP askAgent) | 1.64 s | 2.44 s |
| TTS to first audio (streamed) | 0.62 s | 0.86 s |
| Barge-in: caller speech onset → agent audio cut | 218 ms | |

Per scenario (median / p90): normal booking 3.72 / 4.05 s, corrected name 4.15 / 4.87 s, interruption 3.99 / 4.58 s, unclear phrase 3.50 / 3.92 s. Recordings of each are on the results page.

## The fix: names in the wrong alphabet

When the agent asks "What's your full name?" and the caller says only the name, `gpt-4o-mini-transcribe` (with `language=en`) often returns it in another script: Kenji Sato → ケンジ・サトウ, Olga Petrova → Ольга Петрова, Daniel Brooks → 丹尼尔·布鲁克斯, Rahul Mehta → राहुल मेहता, at 0.95+ confidence, so a confidence threshold does not catch it. Luna took the transcript at face value, switched the whole call to Chinese and never came back; the booking never finished.

Fix: send the agent's last question to STT as a context prompt, and if a transcript still contains a non-Latin script, ask the caller to repeat instead of passing it to the agent.

| | Before (plain STT) | After (agent's question as STT context prompt) |
|---|---|---|
| Bare names returned in a non-Latin script (12 names × 2 voices × 5 tries) | 47 / 120 (39%) | 0 / 120 |
| STT time, median / p90 | 421 / 592 ms | 359 / 475 ms |
| Normal booking, recorded | agent switches to Chinese, no booking | booking confirmed |

The trial measures the context prompt alone; the non-Latin guard in the app is an extra backstop. The metric is script only: spelling variants (Rahman/Raman, Wei Zhang heard as Wei John) are normal ear ambiguity, which the agent's spell-back and the caller's correction handle (see the corrected-name test). Raw results: `data/name_trial.json`.

Also measured: streaming the TTS as PCM instead of waiting for the whole file took the normal booking from 5.55 s to 3.72 s median end of speech → first audio (TTS stage 1.77 s → 0.56 s; on the long read-back 4.86 s → 0.64 s).

## Other findings

- The published agent's MCP `askAgent` sometimes appends internal tool output to the reply, for example `[Tool Result: persistToMemoryBank] Visitor context update requested...`. A voice client would read it aloud, so the server strips it.
- A caller who pauses mid-correction ("it's Kathryn with a K ... K, A, T, H, R, Y, N") is split into two turns by a 700 ms endpoint. The prototype holds the first half and merges it with the next utterance instead of answering the fragment.
- The agent turn is the biggest remaining cost (median 1.64 s) and arrives in one piece. Agentplace's own web chat streams tokens over a WebSocket; a streaming endpoint for published agents would let TTS start on the first sentence.

Recorded runs used a shared 6-core VPS for the headless browser, so the numbers include some client-side noise.
