#!/bin/sh
# Every recorded scenario with the fix on, then the before/after pairs. Slow: these are real calls.
# usage: sh tests/run_all.sh [base_url] [out_dir]
BASE=${1:-https://luna-voice.kilazi.com}
OUT=${2:-out}
PY=${PY:-python3}
for sc in normal corrected-name interruption unclear; do
  $PY -u tests/run_scenario.py "$sc" "stt=ctx&tts=stream" after "$BASE" "$OUT"
done
# the fix: STT without the question context (before) vs with it (after)
$PY -u tests/run_scenario.py normal "stt=plain&tts=stream" before "$BASE" "$OUT"
# latency side-by-side: whole-file TTS vs streamed TTS (after, above)
$PY -u tests/run_scenario.py normal "stt=ctx&tts=file" ttsfile "$BASE" "$OUT"
