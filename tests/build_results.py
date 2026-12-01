"""Build the static results page (recordings + latency tables) from out/*.json.

usage: python tests/build_results.py <out_dir> <site_dir>
Copies the MP4s next to index.html. Scenario notes come from tests/notes.json.
"""
import html, json, re, shutil, statistics, subprocess, sys
from pathlib import Path

OUT, SITE = Path(sys.argv[1]), Path(sys.argv[2])
SITE.mkdir(parents=True, exist_ok=True)
NOTES = json.loads((Path(__file__).resolve().parent / "notes.json").read_text())
AGENT = "https://2ddxoiq0aop6.run.agentplace.io/"
REPO = "https://github.com/kilazi/luna-voice-booking"
TITLES = {"normal": "Normal booking", "corrected-name": "Corrected name", "interruption": "Interruption (barge-in)",
          "unclear": "Unclear phrase"}


def pct(v, p):
    v = sorted(v)
    if not v:
        return None
    i = (len(v) - 1) * p
    lo, hi = int(i), min(int(i) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (i - lo)


def s(ms):
    return "-" if ms is None else f"{int(ms / 10 + 0.5) / 100:.2f} s"  # round half up, same as the README


def load(tag):
    p = OUT / f"{tag}.json"
    return json.loads(p.read_text()) if p.exists() else None


def turns(d):
    return [t for t in d["turns"] if t.get("total") and not t.get("greeting")]


def lat_rows(d):
    ts = turns(d)
    out = {}
    for k in ("total", "endpoint", "stt", "agent", "tts"):
        v = [t[k] for t in ts if t.get(k) is not None]
        out[k] = (pct(v, .5), pct(v, .9))
    return out, len(ts)


def table(rows):
    head = "<tr><th>Scenario</th><th>Turns</th><th>End of speech → first audio<br><small>median / p90</small></th><th>Endpoint</th><th>STT</th><th>Agent (Luna)</th><th>TTS first audio</th></tr>"
    body = ""
    for label, d in rows:
        r, n = lat_rows(d)
        body += (f"<tr><td>{label}</td><td>{n}</td><td><b>{s(r['total'][0])}</b> / {s(r['total'][1])}</td>"
                 f"<td>{s(r['endpoint'][0])}</td><td>{s(r['stt'][0])}</td><td>{s(r['agent'][0])}</td><td>{s(r['tts'][0])}</td></tr>")
    return f"<div class='scroll'><table>{head}{body}</table></div>"


def video(tag):
    src = OUT / f"{tag}.mp4"
    if not src.exists():
        return "<p class='muted'>(recording missing)</p>"
    shutil.copy2(src, SITE / src.name)
    poster = SITE / f"{tag}.jpg"
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                               capture_output=True, text=True).stdout or 60)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{dur * 0.85:.1f}", "-i", str(src), "-frames:v", "1",
                    "-vf", "scale=960:-2", "-q:v", "4", str(poster)], check=True)
    return f"<video controls preload='none' poster='{poster.name}' src='{src.name}'></video>"


def convo(d):
    out = []
    for t in d["turns"]:
        if t.get("superseded"):
            continue  # half-turn held back and merged into the next one (shown there in full)
        if t.get("text"):
            out.append(f"<li class='c'>{html.escape(t['text'])}</li>")
        if t.get("reply"):
            out.append(f"<li class='a'>{html.escape(t['reply'])}</li>")
    return "<details><summary>Transcript</summary><ol class='convo'>" + "".join(out) + "</ol></details>"


def main():
    after = {sc: load(f"{sc}-after") for sc in TITLES}
    before = load("normal-before")
    fixafter = after["normal"]
    ttsfile = load("normal-ttsfile")
    allturns = [t for d in after.values() if d for t in turns(d)]
    tot = [t["total"] for t in allturns]
    barges = [e for d in after.values() if d for e in d["events"] if e["type"] == "barge-in"]
    nt = json.loads((OUT / "name_trial.json").read_text()) if (OUT / "name_trial.json").exists() else None

    scen_html = ""
    for sc, title in TITLES.items():
        d = after[sc]
        if not d:
            continue
        r, n = lat_rows(d)
        extra = ""
        b = [e for e in d["events"] if e["type"] == "barge-in"]
        if b:
            extra = f" · barge-in cut the agent {b[0]['cutMs']} ms after the caller started talking"
        scen_html += f"""<article class="scen">
  <h3>{title}</h3>
  {video(f'{sc}-after')}
  <p class="kpi">{n} customer turns · median <b>{s(r['total'][0])}</b> end of speech → first agent audio · p90 {s(r['total'][1])}{extra}</p>
  <p>{NOTES.get(sc, '')}</p>
  {convo(d)}
</article>"""

    fix_rows = ""
    if nt:
        p, c = nt["summary"]["plain"], nt["summary"]["ctx"]
        fix_rows = (f"<tr><td>Bare-name answers returned in a non-Latin script<br><small>12 names × 2 voices × 5 tries</small></td>"
                    f"<td><b>{p['non_latin']}/{p['n']}</b> ({100 * p['non_latin'] / p['n']:.0f}%)</td><td><b>{c['non_latin']}/{c['n']}</b> ({100 * c['non_latin'] / c['n']:.0f}%)</td></tr>"
                    f"<tr><td>STT time, median / p90</td><td>{int(p['stt_median_ms'] + .5)} / {int(p['stt_p90_ms'] + .5)} ms</td><td>{int(c['stt_median_ms'] + .5)} / {int(c['stt_p90_ms'] + .5)} ms</td></tr>")
        nl = re.compile("[^\\u0000-\\u024F\\u1E00-\\u1EFF\\u2000-\\u206F\\s]")
        ex, seen_names = [], set()
        for x in nt["rows"]:
            bad = [y for y in x["plain"]["seen"] if nl.search(y)]
            fixed = x["ctx"]["seen"][-1].rstrip(".").lower() == x["name"].lower()
            if bad and fixed and x["name"] not in seen_names:
                seen_names.add(x["name"])
                ex.append(f"{html.escape(x['name'])}: {html.escape(bad[0])} → {html.escape(x['ctx']['seen'][-1])}")
        fix_rows += "<tr><td>Examples (plain → with context)</td><td colspan=2>" + "<br>".join(ex[:8]) + "</td></tr>"

    lat_before_after = ""
    if ttsfile and after["normal"]:
        lat_before_after = table([("Whole-file TTS (normal booking)", ttsfile), ("Streamed TTS (normal booking)", after["normal"])])

    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Luna Voice Results</title><meta name="description" content="Recorded tests of a voice prototype for an Agentplace booking agent on the Luna model.">
<meta name="robots" content="noindex"><link rel="stylesheet" href="results.css"></head><body><main>
<p class="eyebrow">Agentplace · Luna model · voice prototype · test results</p>
<h1>Voice booking agent: recorded tests</h1>
<p class="lead">A home-services booking agent built on Agentplace with the free Luna model, given a voice in the browser:
mic → voice activity detection → speech-to-text → the published agent (over its MCP endpoint) → streamed text-to-speech, with barge-in.
Every recording below is the real pipeline running in headless Chromium; only the microphone is replaced by pre-recorded caller audio in a different voice, so the runs are reproducible.</p>
<nav class="links"><a href="/">Try it live</a><a href="{AGENT}">The agent on Agentplace</a><a href="{REPO}">Code on GitHub</a></nav>

<section><h2>Latency</h2>
<p>Measured in the browser for every customer turn: from the last voiced audio frame to the first agent audio frame. Endpoint = the silence we wait to decide the caller finished (700 ms setting). Medians per stage.</p>
{table([(TITLES[k], d) for k, d in after.items() if d])}
<p class="kpi">All four scenarios: {len(tot)} turns, median <b>{s(pct(tot, .5))}</b>, p90 <b>{s(pct(tot, .9))}</b>.
{f"Barge-in: agent audio cut {', '.join(str(e['cutMs']) + ' ms' for e in barges)} after the caller started talking." if barges else ""}</p>
<p>{NOTES.get('latency', '')}</p>
</section>

<section><h2>The four tests</h2>{scen_html}</section>

<section id="fix"><h2>The fix: names coming back in the wrong alphabet</h2>
<p>{NOTES.get('fix', '')}</p>
<div class="scroll"><table><tr><th></th><th>Before (plain STT)</th><th>After (agent's question as STT context prompt)</th></tr>{fix_rows}</table></div>
<p class="muted">The trial measures the context prompt alone; the app also refuses any transcript still in a non-Latin script and asks the caller to repeat, as a backstop. The metric is script only: spelling variants such as Rahman/Raman or Wei Zhang/Wei John are normal ear ambiguity and are handled by the agent spelling the name back and the caller correcting it (see the corrected-name test).</p>
<div class="pair"><div><h3>Before</h3>{video('normal-before') if before else ''}<p>{NOTES.get('fix_before', '')}</p></div>
<div><h3>After</h3>{video('normal-after') if fixafter else ''}<p>{NOTES.get('fix_after', '')}</p></div></div>
</section>

<section><h2>Also measured: whole-file vs streamed TTS</h2>
<p>{NOTES.get('tts', '')}</p>
{lat_before_after}
<details><summary>Recording with whole-file TTS</summary>{video('normal-ttsfile') if ttsfile else ''}</details>
</section>

<section><h2>Other findings</h2><ul>{''.join(f'<li>{x}</li>' for x in NOTES.get('findings', []))}</ul></section>
<footer>Prototype by Max Sergeev · <a href="{REPO}">source and run instructions</a></footer>
</main></body></html>"""
    (SITE / "index.html").write_text(page)
    shutil.copy2(Path(__file__).resolve().parent / "results.css", SITE / "results.css")
    print("built", SITE / "index.html")


main()
