# Codex incremental workflow

Use Python 3.11+ and a private configuration. Read only requested local, uncompressed sessions. Run from the repository root or use the absolute script path. Keep the scripts together. Replace the placeholders below with real, quoted paths and a session UUID. UTF-8 files with or without a BOM work for both configuration and drafts.

For Obsidian, set `vault_root` to the directory containing `.obsidian` and `notes_root` to its projects folder. The adapter validates the configured vault before writing daily logs. Older configurations without `vault_root` retain their original directory check. Use the vault connection for overview, topic and index edits. The adapter formats daily tasks through `obsidian_notes.py` and writes them directly into the same vault. Do not append a second copy through a plugin.

## Preview the next unprocessed turn

When the configured directory is named `sessions`, the reader also checks its sibling `archived_sessions` for the requested UUID. Keep just one copy. For a move between these locations, the filename, internal session ID and previously processed bytes must match. Preview leaves the checkpoint untouched. The next successful archive saves the new path for that track.

```text
python -X utf8 -B scripts/codex_incremental.py preview --config "<config>" --session "<UUID>" --track live
```

- The cursor moves forward from the saved offset. One turn means the **next** turn. The latest task may be several turns away. Never advance past unrelated work to reach it.
- Use the configured `[limits]`. Adjust `--max-turns` and `--max-chars` only for a related task or a pending retry. A complete turn stays intact for source validation and progress. The display has a separate cap.
- On first use, an optional nonzero `--start` must point at a `task_started` line. Repeat that start on the initial archive command. Earlier history remains available through `--track backfill`. Use the same track for preview and archive.
- Backfill stops at live coverage. Process any returned turns before stopping. An empty preview with `backfill_complete` means no earlier turns remain in the selected range. In other cases an empty preview may mean the next turn is still open. Never archive a zero-length range.
- After an interrupted write, preview exposes `pending_targets` even for one file. Use the original budget or a larger one. Keep the original range, destinations, source IDs, titles, bodies and reuse flags. A new turn appended later belongs to the next batch.
- Text replies with no phase are marked `unspecified`. Inspect them before drafting. Progress commentary is excluded.

## Read only the necessary passages

The first preview shows at most 4,000 characters of message text across the batch, or the smaller requested budget. Metadata is extra. Short messages stay intact where possible. For each shortened message, `spans` contains start, end and original text. `omitted` lists the missing ranges. All positions use zero-based Python characters in that message with the end excluded. They are independent of the byte checkpoint.

- In `folded` mode the reader hides consecutive duplicate lines and fenced code bodies. Check what the folds contain. Skip repetitive output or recoverable implementation details only when the evidence supports that choice.
- In `sampled` mode the reader returns limited windows. Cues are navigation hints. Read omitted decisions, corrections, research reasoning and unique results. When uncertain, read the entire gap in consecutive pieces, even if that costs more. Inspect the context of short replies such as “the second one”.

Use the same session, track and batch options. Request up to 4,000 characters per call. Verify that the returned `sha256` still matches the preview, or refresh the batch.

```text
python -X utf8 -B scripts/codex_incremental.py preview --config "<config>" --session "<UUID>" --excerpt "<message-id>" 1200 2400
```

The assistant adds the IDs in `review_required` to the draft's `reviewed` list **after** accounting for omissions. This is an assistant check, independent of the user's archive approval. It cannot prove semantic completeness. If any substantive gap remains, stop before advancing. Dry run and archive both validate the list against the original messages. Repeated previews and excerpts never change progress.

## Route and document

Read only relevant current notes. Separate repository changes from application results, even within a single reply. Stop if any substantive content has unclear ownership or lies outside the authorized scope. Verify necessary overview, topic, feature and index updates before advancing.

Use a temporary private JSON draft. Copy `start`, `end` and `sha256` from preview. This illustrative draft uses one result in two projects.

```json
{
  "start": 0, "end": 123, "sha256": "preview hash",
  "entries": [
    {"date": "2026-01-01", "log_dir": "<repo log directory>", "title": "Workflow", "body": "Added a validation step.", "sources": ["user-id", "reply-id"]},
    {"date": "2026-01-01", "log_dir": "<study log directory>", "title": "Study", "body": "Verified the selected calculation round.", "sources": ["reply-id"]}
  ],
  "ignored": []
}
```

Each entry needs a supported local date and an absolute log directory inside `notes_root`. With `vault_root` set, use the same registered project and log folder as the current-task recorder. A missing registration, a conflicting folder or a typo stops the whole batch. An entry's `log_dir` overrides the optional CLI default `--log-dir`. Combine repeated uses of an ID within one daily note. Account for every message in the entries or once in `ignored`, never both. Only exact acknowledgements in the helper's whitelist can be ignored. Preserve acknowledgements that carry a decision.

For a second chat confirming the **same event** in the same project on the same local day, compare the system, run, model or code version, outcome and verification limits. If all agree, copy the original title and body exactly and add `"reuse_existing": true`. Include all relevant IDs from the preview. Only missing IDs are added to the unique matching task. A missing, ambiguous or edited match stops the batch. Independent runs, changed conditions or new results need a separate entry. Across days, link to the earlier task and describe only what changed.

For a **new stage of the same task**, use `"append_to": "exact existing task title"` and put the stage name in `title`. This adds a third-level heading with independent evidence inside one unique, sourced task on that day. For more evidence on the same stage, keep the parent, title and body and set `reuse_existing`. Never infer sameness from a similar title or a shared workspace. To locate candidates, use the project reader with `--project "<name>" --lookup "<terms>" --date YYYY-MM-DD`. Read just the matching section when needed.

### A daily note that cites only the session

Check the existing section against each complete turn. Use this route only when the same session is listed under the note's `sources` as `- "agent:codex/<UUID>"`, the section has a unique level-two title, and the entire event is already recorded. Check the run, conditions, outcome and limits. A shared identifier alone cannot establish that a later result is covered.

Copy the exact title and whole section body locally, including any evidence details. Keep the usual `date`, `log_dir` and `sources` in the draft entry. For each assistant reply supply two literal strings found in both that reply and the visible section. Use a specific run or artifact and a separate result. For instance, a draft entry for a single turn could contain the following fields.

```json
{
  "date": "2026-01-01",
  "log_dir": "<study log directory>",
  "title": "Calibration",
  "body": "Run B17 produced 12 files.",
  "sources": ["user-id", "reply-id"],
  "covered_by": {"reply-id": ["B17", "12 files"]}
}
```

Use `covered_by` on its own. Omit `reuse_existing` and `append_to`. The assistant checks meaning. The helper checks literal evidence, exact section text and session identity. Preview must show the existing log under `unchanged` for a coverage-only batch. A successful archive then advances progress without adding any text or message IDs to that note. For a new result, keep the existing record and write just the new fact under a distinct heading.

## Check a draft without writing

```text
python -X utf8 -B scripts/codex_incremental.py archive --dry-run --config "<config>" --session "<UUID>" --track live --draft "<draft.json>"
```

Compare `would_create`, `would_update` and `unchanged` with the intended daily logs. The script checks the current snapshot without creating directories, notes, locks or checkpoints. It cannot reserve a future write. A real archive repeats the checks under the write safeguards. Overview, data index and feature edits belong to the assistant and are outside this report.

- If only some IDs are present, the error lists the missing IDs. Use explicit reuse only after checking the original event. Never move an ID between tasks.
- If the source is already linked to a different title or body, inspect that task. Preserve later decisions and manual edits. For a verified correction, revise the relevant note through the authorized vault writer, then match the draft to the corrected task and repeat the check.
- Older inline citations without a task heading can only be matched by session and ID. Verify their meaning directly before running an archive.

## Archive and recover

```text
python -X utf8 -B scripts/codex_incremental.py archive --config "<config>" --session "<UUID>" --track live --draft "<draft.json>"
```

Use the same limits and starting point as the preview. Check `archived` and `unchanged` against the expected notes. A recognized Codex source line must contain the same session and exact message ID. Check the existing summary for semantic coverage.

The helper checks the frozen source range, writes changed notes, verifies them and then advances the checkpoint. A local OS lock coordinates helper writes sharing a state directory. Avoid simultaneous external edits. Multiple files cannot be replaced atomically.

On failure, inspect the cause and retry the original approved batch. The private manifest contains offsets, paths, IDs and hashes, including a digest of the approved entries. It cannot restore the original wording. Recover that wording from the approved draft or conversation. The manifest clears after a successful retry. Never discard a pending destination or reset progress to bypass an error. Clean up temporary drafts on exit. No command updates overviews or indexes for you.
