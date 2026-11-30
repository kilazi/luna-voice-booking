"""Generate the simulated caller's audio clips with OpenAI TTS (a different voice from the agent).

usage: OPENAI_API_KEY=... python tests/make_clips.py   -> web/clips/<scenario>/*.mp3 + scenario.json
Clips marked "@garbled:" are degraded on purpose (phone band-pass, noise, dropouts) with ffmpeg.
"""
import hashlib, json, os, subprocess, sys, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "clips"
KEY = os.environ["OPENAI_API_KEY"]
STYLE = "A customer calling a home-services company on the phone. Natural, relaxed, conversational."


def tts(text, voice, path, style=STYLE):
    body = json.dumps({"model": "gpt-4o-mini-tts", "voice": voice, "input": text,
                       "instructions": style, "response_format": "mp3"}).encode()
    req = urllib.request.Request("https://api.openai.com/v1/audio/speech", data=body,
                                 headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    path.write_bytes(urllib.request.urlopen(req, timeout=120).read())


def garble(src, dst):
    # bad cell line: 300-2400 Hz band, background noise, two short dropouts, lower level
    flt = ("[0:a]highpass=f=300,lowpass=f=2400,volume=0.8,"
           "volume=enable='between(t,1.1,1.45)+between(t,2.6,2.9)':volume=0.05[v];"
           "anoisesrc=color=pink:amplitude=0.06:r=24000[n];[v][n]amix=inputs=2:duration=first:normalize=0[o]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter_complex", flt,
                    "-map", "[o]", "-ar", "24000", "-ac", "1", "-b:a", "64k", str(dst)], check=True)


def main():
    scen = json.loads((ROOT / "tests" / "scenarios.json").read_text())
    only = sys.argv[1:]
    for name, sc in scen.items():
        if only and name not in only:
            continue
        d = OUT / name
        d.mkdir(parents=True, exist_ok=True)
        out = {k: v for k, v in sc.items() if k not in ("answers", "interrupt")}
        out["answers"] = {}

        def make(text):
            garbled = text.startswith("@garbled:")
            clean = text.split(":", 1)[1] if garbled else text
            fn = hashlib.sha1(f"{sc['voice']}|{text}".encode()).hexdigest()[:10] + ".mp3"
            p = d / fn
            if not p.exists():
                style = STYLE + (" Hesitant, trailing off, mumbling." if garbled else "")
                if garbled:
                    raw = d / ("raw-" + fn)
                    tts(clean, sc["voice"], raw, style)
                    garble(raw, p)
                    raw.unlink()
                else:
                    tts(clean, sc["voice"], p, style)
                print("made", name, fn, clean)
            return {"file": fn, "text": clean, "garbled": garbled}

        for slot, texts in sc["answers"].items():
            out["answers"][slot] = [make(t) for t in texts]
        if "interrupt" in sc:
            it = dict(sc["interrupt"])
            it["clip"] = make(it["clip"])
            out["interrupt"] = it
        (d / "scenario.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
