# Verified Findings — candidate submission

Offline CLI that checks factual claims in an incident report against messy machine records (camera CSV, CAD JSON, officer notes, body-cam WebVTT) and writes `findings.json`.

```
python3 plearun_cli.py REPORT RECORDS_DIR > findings.json
make test
```

## How it works

1. **Parse the report** into sentences, skipping boilerplate (`SYNTHETIC` / `FICTIONAL` headers). Each sentence is one claim.
2. **Parse every file in `RECORDS_DIR` by shape, not filename**: UTF-8 BOM + `#` marker lines in CSV, nested JSON event lists with unix-ms / ISO / naive timestamps, Windows-1252 CSV, WebVTT with overlapping cues. Comment/marker lines are data, not instructions; they are simply not camera readings.
3. **Align clocks only from strong, unique cross-source events** (`911`, `on_scene`, `stop_lot`, `dispatched`). Body-cam cues that speak a wall-clock time (`about 21:16`) pin the VTT timeline. If two signatures on the same device pair disagree, that device is left unaligned.
4. **Score each claim conservatively.** Extract times, speeds, zones, event types, and durations. A `match` or `conflict` is emitted only with a real `cite` + `quote`, and the quote is checked as an exact substring of that row’s raw text before write; otherwise the finding is downgraded to `not_settled`. Uncertain time math becomes `not_settled`, not a conflict.

No network. No LLM. `mock_llm.py` is unused on purpose: the mock selects nothing, so findings must come from deterministic checks.

## Three hardest decisions

1. **When to call a time a conflict.** Record clocks are unsynchronized. Treating `21:10:19` vs claimed `21:11` as a conflict without an offset would be a confident wrong conflict. I align dispatch to officer notes via the unique 911/caller pair (minute-precision notes sit at `:30` with ±30s uncertainty). After that shift the 911 log lands in 21:11 and on-scene is ~2 minutes after the 21:16 stop.
2. **What a “row” is.** CSV uses 1-based physical line numbers (so the 58 mph reading is camera line 15). JSON uses 1-based event index with the original brace-balanced object as raw text. VTT uses cue order, including overlaps.
3. **Camera vs officer speech for 58 mph.** CAM-07 also logs 58 mph at 21:07. That is a unique speed, but stop-at-lot times already put the camera near officer time, so I refuse to align the camera off a single speed hit. Speed is cited from the body-cam cue (`58 in a 45`), which is on the aligned officer clock.

## What it gets wrong

Compound sentences share one finding. “Observed at 21:14 … 58 mph … mile marker 4” matches on speed/time even though mile marker 4 never appears. “Only car in the lane” is `not_checkable` because no record states it and cameras do not name lanes; a hidden case that *does* put that sentence on the transcript would match. Minute-only notes force a 30-second centroid; a true offset outside ~90s of that guess would leave a source unaligned and push time claims to `not_settled`.

## What would break first on real records

Cross-source alignment that assumes a signature is unique (one 911, one stop). Busy CAD logs with many 911 calls, or cameras with many 0 mph samples used as stops, would refuse alignment or pair the wrong events. Next: reports that are not sentence-like (tables, bullets without verbs), and JSON exports that are not a list of event objects.

## Tools

Cursor (Grok 4.6) to read the pack, implement parsers/alignment/evaluation, and run `unittest`. I wrote and stepped through the clock and quote-verification logic; every line is something I can walk through on a call.
