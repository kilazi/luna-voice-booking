"""Run one recorded test scenario in headless Chromium and produce an MP4 + metrics JSON.

usage: python tests/run_scenario.py <scenario> <query> <tag> [base_url] [out_dir]
  e.g.  python tests/run_scenario.py normal "stt=plain&tts=stream" before
The page runs the real pipeline (VAD -> STT -> agent -> TTS); only the microphone is replaced by the
simulated caller's clips (web/caller.js). Video = Playwright screen capture, audio = the page's own mix
(caller + agent) recorded with MediaRecorder; both are aligned on a magenta flash + 1 kHz beep.
"""
import asyncio, base64, json, subprocess, sys, time
from pathlib import Path
import numpy as np
from playwright.async_api import async_playwright

SC, QUERY, TAG = sys.argv[1], sys.argv[2], sys.argv[3]
BASE = sys.argv[4] if len(sys.argv) > 4 else "https://luna-voice.kilazi.com"
OUT = Path(sys.argv[5] if len(sys.argv) > 5 else "out")
OUT.mkdir(parents=True, exist_ok=True)
tag = f"{SC}-{TAG}"
W, H = 1280, 800


async def run():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required",
                                          "--use-fake-ui-for-media-stream"])
        ctx = await b.new_context(viewport={"width": W, "height": H}, color_scheme="light",
                                  record_video_dir=str(OUT / f"raw-{tag}"), record_video_size={"width": W, "height": H})
        pg = await ctx.new_page()
        console = []
        pg.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
        pg.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
        await pg.goto(f"{BASE}/?test={SC}&{QUERY}", wait_until="networkidle", timeout=120000)
        print("loaded", flush=True)
        await pg.evaluate("LV.start(false, {greet: false})")
        await pg.wait_for_function("window.__callerReady === true", timeout=60000)
        await pg.evaluate("""async () => {
            LV.startRecording();
            await new Promise(r => setTimeout(r, 500));
            const ov = document.createElement('div');
            ov.style = 'position:fixed;inset:0;background:#ff00ff;z-index:99999';
            document.body.appendChild(ov); LV.beep();
            await new Promise(r => setTimeout(r, 300)); ov.remove();
            LV.greet();
        }""")
        t0 = time.time()
        print("call started", flush=True)
        try:
            await pg.wait_for_function("window.__testDone === true", timeout=240000, polling=500)
        except Exception:
            print("TIMEOUT: call did not finish; keeping what was recorded")
        print("call finished", round(time.time() - t0), "s", flush=True)
        audio_b64 = await pg.evaluate("LV.stopRecording()")
        print("audio fetched", len(audio_b64), flush=True)
        data = await pg.evaluate("""() => ({
            turns: LV.turns.map(t => ({id: t.id, text: t.text, reply: t.reply, greeting: !!t.greeting, local: !!t.local,
                    superseded: !!t.superseded, endpoint: t.endpoint, stt: t.stt, agent: t.agent, tts: t.tts, total: t.total,
                    conf: t.conf, minConf: t.minConf})),
            events: LV.events.filter(e => e.type !== 'speech-start'),
            cfg: LV.cfg,
        })""")
        await pg.wait_for_timeout(800)
        vid = await pg.video.path()
        await ctx.close()
        await b.close()
    (OUT / f"{tag}.webm.b64").write_text(audio_b64)
    audio = OUT / f"{tag}-audio.webm"
    audio.write_bytes(base64.b64decode(audio_b64))
    (OUT / f"{tag}-audio.webm.b64").unlink(missing_ok=True)
    (OUT / f"{tag}.webm.b64").unlink(missing_ok=True)
    data["console"] = console
    data["wall_s"] = round(time.time() - t0, 1)
    return vid, audio, data


def flash_time(video):
    # only the first seconds matter: the sync flash comes right after the page loads
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-t", "60", "-i", str(video), "-vf", "fps=25,scale=16:10",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, 10, 16, 3).astype(int)
    m = fr.mean(axis=(1, 2))
    idx = np.where((m[:, 0] > 200) & (m[:, 1] < 80) & (m[:, 2] > 200))[0]
    return idx[0] / 25.0, (idx[-1] + 1) / 25.0


def beep_time(audio):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(audio), "-ac", "1", "-ar", "48000",
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32)
    return np.where(np.abs(a) > 0.2)[0][0] / 48000.0


def main():
    vid, audio, data = asyncio.run(run())
    f_on, f_off = flash_time(vid)
    b_on = beep_time(audio)
    start_v = f_off + 0.04
    start_a = b_on + (start_v - f_on)
    mp4 = OUT / f"{tag}.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start_v:.3f}", "-i", str(vid),
                    "-ss", f"{start_a:.3f}", "-i", str(audio), "-map", "0:v", "-map", "1:a",
                    "-r", "25", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(mp4)], check=True)
    data["sync"] = {"flash_on": f_on, "beep_on": b_on}
    (OUT / f"{tag}.json").write_text(json.dumps(data, indent=1))
    t = [x["total"] for x in data["turns"] if x.get("total") and not x["greeting"]]
    print(tag, "turns", len(t), "median", np.median(t) if t else None, "file", mp4)
    for x in data["turns"]:
        print(f"  #{x['id']} total={x['total']} ep={x['endpoint']} stt={x['stt']} agent={x['agent']} tts={x['tts']} conf={x['conf']} | {x['text']!r} -> {(x['reply'] or '')[:110]!r}")
    for e in data["events"]:
        if e["type"] == "barge-in":
            print("  BARGE", e)
    for c in data["console"]:
        if "error" in c.lower():
            print("  CONSOLE", c)


main()
