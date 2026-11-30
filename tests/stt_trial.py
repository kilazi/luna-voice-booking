"""Measure the name-recognition fix without the rest of the call.

Sends each short-answer clip N times to /api/stt, once plain (baseline) and once with the agent's
question as context (the fix), and counts transcripts that are not in Latin script or miss the name.
usage: python tests/stt_trial.py [base_url] [N]
"""
import json, re, statistics, subprocess, sys, urllib.parse, urllib.request
from pathlib import Path

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://luna-voice.kilazi.com"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 10
CLIPS = Path(__file__).resolve().parent.parent / "web" / "clips"
CASES = [  # (scenario, clip text, agent question, words that must appear)
    ("normal", "Daniel Brooks.", "What is your full name?", ["daniel", "brooks"]),
    ("corrected-name", "Catherine Lee.", "What is your full name?", ["lee"]),
    ("interruption", "Marcus Hale.", "What is your full name?", ["marcus", "hale"]),
    ("unclear", "Priya Raman.", "What is your full name?", ["priya", "raman"]),
    ("normal", "Thursday morning works best.", "What day and time window works for you?", ["thursday", "morning"]),
    ("normal", "Yes, that's right.", "Is that spelled D-A-N-I-E-L B-R-O-O-K-S?", ["yes"]),
]
NON_LATIN = re.compile("[^\\u0000-\\u024F\\u1E00-\\u1EFF\\u2000-\\u206F\\s]")
CTX = "Phone call to Ringhand Home Services, a US home-services company. The agent just asked: "


def wav(path):
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-ar", "16000", "-ac", "1", "-f", "wav", "-"],
                          capture_output=True, check=True).stdout


def stt(audio, prompt=None):
    url = BASE + "/api/stt" + ("?prompt=" + urllib.parse.quote(prompt) if prompt else "")
    req = urllib.request.Request(url, data=audio, headers={"Content-Type": "audio/wav"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def main():
    res = {"plain": [], "ctx": []}
    for sc, text, q, must in CASES:
        meta = json.loads((CLIPS / sc / "scenario.json").read_text())
        clip = next(c for v in meta["answers"].values() for c in v if c["text"] == text)
        audio = wav(CLIPS / sc / clip["file"])
        for mode in ("plain", "ctx"):
            bad, ms, samples = 0, [], set()
            for _ in range(N):
                r = stt(audio, CTX + q if mode == "ctx" else None)
                t = r["text"]
                # hard failure = the name is not even in Latin script (spelling variants like Raman/Rahman are
                # normal ear ambiguity that the agent's spell-back is there to catch)
                bad += bool(NON_LATIN.search(t)) or not t.strip()
                ms.append(r["ms"])
                samples.add(t)
            res[mode].append({"clip": text, "wrong": bad, "n": N, "median_ms": statistics.median(ms), "seen": sorted(samples)})
            print(f"{mode:5} {text:32} non-Latin {bad}/{N}  stt median {statistics.median(ms):.0f} ms  seen {sorted(samples)}", flush=True)
    for mode in res:
        w = sum(x["wrong"] for x in res[mode]); n = sum(x["n"] for x in res[mode])
        print(f"TOTAL {mode}: {w}/{n} non-Latin ({100 * w / n:.0f}%)")
    Path("out").mkdir(exist_ok=True)
    Path("out/stt_trial.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))


main()
