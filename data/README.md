Raw data behind the numbers on the results page and in the main README. All names, phones and addresses are fictional (scripted test caller).

- `<scenario>-<run>.json`: one recorded call. `turns` has every turn with its latency split in ms (endpoint, stt, agent, tts, total = end of speech to first agent audio), the transcript and the agent reply; `events` has the caller clips and barge-ins. `after` = STT with question context + streamed TTS, `before` = plain STT, `ttsfile` = whole-file TTS.
- `turns.csv`: the same turns flattened, one row per turn.
- `name_trial.json`: the bare-name STT trial (12 names x 2 voices x 5 tries per mode), with every distinct transcript seen.

Summary numbers are computed from the `after` runs, excluding the greeting and held half-turns (`superseded: true`).
