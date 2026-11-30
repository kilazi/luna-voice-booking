"""Bare-name answers through STT: plain vs with the agent's question as context (the fix).

Generates "<First Last>." clips for 12 names x 2 caller voices (cached in tests/name_clips/),
sends each N times to /api/stt in both modes and counts transcripts that come back in a
non-Latin script (the failure that made the agent switch the call to Chinese).
usage: OPENAI_API_KEY=... python tests/name_trial.py [base_url] [N]
"""
import json, re, statistics, subprocess, sys, urllib.parse, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_clips import tts  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://luna-voice.kilazi.com"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 5
DIR = Path(__file__).resolve().parent / "name_clips"
NAMES = ["Daniel Brooks", "Priya Raman", "Wei Zhang", "Kenji Sato", "Min-jun Park", "Nguyen Thi Lan",
         "Olga Petrova", "Aisha Bello", "Liam O'Connor", "Sofia Marquez", "Rahul Mehta", "Emma Schultz"]
VOICES = ["ash", "sage"]
NON_LATIN = re.compile("[^\\u0000-\\u024F\\u1E00-\\u1EFF\\u2000-\\u206F\\s]")
CTX = "Phone call to Ringhand Home Services, a US home-services company. The agent just asked: What is your full name?"


def wav(path):
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-ar", "16000", "-ac", "1", "-f", "wav", "-"],
                          capture_output=True, check=True).stdout


def stt(audio, prompt=None):
    url = BASE + "/api/stt" + ("?prompt=" + urllib.parse.quote(prompt) if prompt else "")
    req = urllib.request.Request(url, data=audio, headers={"Content-Type": "audio/wav"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def main():
    DIR.mkdir(exist_ok=True)
    rows, tot = [], {"plain": [0, 0, []], "ctx": [0, 0, []]}
    for name in NAMES:
        for v in VOICES:
            p = DIR / f"{v}-{re.sub(r'[^a-z]+', '-', name.lower())}.mp3"
            if not p.exists():
                tts(name + ".", v, p)
            audio = wav(p)
            row = {"name": name, "voice": v}
            for mode in ("plain", "ctx"):
                bad, seen = 0, set()
                for _ in range(N):
                    r = stt(audio, CTX if mode == "ctx" else None)
                    seen.add(r["text"]); tot[mode][2].append(r["ms"])
                    bad += bool(NON_LATIN.search(r["text"])) or not r["text"].strip()
                row[mode] = {"non_latin": bad, "seen": sorted(seen)}
                tot[mode][0] += bad; tot[mode][1] += N
            rows.append(row)
            print(f"{name:16} {v:5} plain {row['plain']['non_latin']}/{N} {row['plain']['seen']}  |  ctx {row['ctx']['non_latin']}/{N} {row['ctx']['seen']}", flush=True)
    summary = {m: {"non_latin": t[0], "n": t[1], "stt_median_ms": statistics.median(t[2]),
                   "stt_p90_ms": sorted(t[2])[int(0.9 * (len(t[2]) - 1))]} for m, t in tot.items()}
    print(json.dumps(summary))
    out = Path(__file__).resolve().parent.parent / "out"
    out.mkdir(exist_ok=True)
    (out / "name_trial.json").write_text(json.dumps({"rows": rows, "summary": summary}, indent=1, ensure_ascii=False))


main()
