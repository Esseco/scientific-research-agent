# Scientific Research Agent

[简体中文](README.zh-CN.md) · [Skill](SKILL.md) · [Example vault](examples/demo-vault/projects/README.md) · [MIT](LICENSE)

Keep research decisions in Obsidian between conversations. A new assistant can read a short project overview, find the evidence and pick up where the last session stopped.

**Try asking** “Should we choose group B? What changed in the analysis tool?”

The [battery study](examples/demo-vault/projects/Research/BatteryResearch/Overview.md) defers the decision because one reading is missing. The [tool project](examples/demo-vault/projects/Other/MaterialsToolkit/Overview.md) explains how the calculation treats a missing value and a measured zero. Both decisions came from [one conversation](examples/demo-vault/projects/Conversation.md).

## Try the example

Open `examples/demo-vault` as a vault in Obsidian and start at `projects/README.md`. The example data is fictional. An assistant with local file access can also follow this instruction directly.

> Read SKILL.md and examples/demo-vault/projects/README.md. Resume Battery. Give the latest decision, the supporting measurements and the next step. Stay read-only.

Optional commands from the repository root use Python 3.11+ and the standard library. They read only the example notes.

```sh
python -X utf8 -B scripts/project_context.py examples/demo-vault/projects --check
python -X utf8 -B scripts/project_context.py examples/demo-vault/projects --project Battery --section "Current status"
python -X utf8 -B scripts/project_context.py examples/demo-vault/projects --project Toolkit
```

Expect two projects. Battery should report 92% for A (3/3 readings) and 93% for B (2/3). Toolkit should explain why a measured zero still counts. The [daily log](examples/demo-vault/projects/Research/BatteryResearch/logs/2026-06-18.md) links to the source.

## Connect an existing vault to Codex

Keep this repository outside the vault. From the repository root, replace `../notes` with an existing Obsidian vault. Use Python 3.11+ to preview, install and verify the binding.

```sh
python -X utf8 -B install.py --vault "../notes" --record auto --dry-run
python -X utf8 -B install.py --vault "../notes" --record auto
python -X utf8 -B install.py --check
```

| Vault | Installer behavior |
| --- | --- |
| Existing project table | Reuse private settings or `projects/README.md`. Check aliases and links. Add missing configuration only. For another top-level folder use `--projects-dir Lab`. |
| Empty except for optional `.obsidian` | Add only a blank `projects/README.md` and `scientific-research-agent/config.local.toml` in the vault. Wait for the first approved project before adding folders. |
| Notes without a recognized index | Bind the location read-only and report `unindexed`. Run setup again when the intended index is available. |

The first install defaults to manual recording. With `auto` a short rule in the active global Codex instructions asks the assistant to record new verified facts for registered projects at task completion. New interpretations, plan changes and uncertain assignments need confirmation. Read-only work, questions, opt-outs and unchanged facts leave no record. Expect one line after a verified write. Start a fresh session to pick up the rule. It depends on instruction loading and write access. There is no background service or automatic history scan.

The installer reuses an existing gateway or defaults to `~/.agents/skills`. Project Connect and [Scientific Research Agent](SKILL.md) share this checkout. Private paths and progress stay local. Reruns keep the chosen mode. Run `python -X utf8 -B install.py --record manual` to remove the managed trigger. `--check` exits nonzero for drift, broken project links or an unrecognized index. Other assistants can use the same instructions and project index.

## Introduce your projects

Keep existing categories. New studies can live under `Research/` and tools or tests under `Other/`. Keep peer studies directly under a group with navigation and shared methods. Optional overview properties `type: research` and `type: toolkit` describe purpose. The assistant can maintain `workspaces` for confirmed stable roots. The deliverable determines ownership even in a shared working directory.

For specialized work, an optional `skills/README.md` can point to private methods. Skip it for routine recall and recording. Try a read-only summary first. For edits, connect an Obsidian writer to the intended vault. Without write access, the assistant can suggest a patch.

A project index at `notes/projects/README.md` might contain this table. The escaped pipe is required inside an Obsidian table.

```markdown
# Projects

| Project | Aliases | Purpose |
| --- | --- | --- |
| [[projects/Research/Film/Overview\|Film study]] | Film, 薄膜测试 | Compare two groups of samples |
```

Create the matching note at `notes/projects/Research/Film/Overview.md`. The heading below also works with the section command.

```markdown
# Film study

Compare film thickness across two groups of samples.

## 当前进展 · Current status

On 2026-06-18 the first group was measured. The second still has only two readings.
Collect the missing replicate before comparing the groups.
```

With `notes` beside the tool directory, run these from the tool directory.

```sh
python -X utf8 -B scripts/project_context.py ../notes/projects --check
python -X utf8 -B scripts/project_context.py ../notes/projects --project Film
python -X utf8 -B scripts/project_context.py ../notes/projects --project Film --section "当前进展"
```

The first command checks aliases and overview paths. Project names match exactly after Unicode normalization and case folding. The reader returns up to 1,600 characters by default. For long notes use `--outline`, `--section`, `--from-line` or `--max-chars`. It does not follow links automatically.

## Connect in a new conversation

Use [Project Connect](skills/project-connect/SKILL.md) in a conversation.

- `$project-connect Film` selects an exact project name or alias, overriding the current directory.
- `$project-connect Battery, Toolkit` loads both demo projects in one call. The first project is the focus and the others provide references. Aliases of the same project share one entry.
- `$project-connect` matches the current workspace or project notes folder. If there is no unique match, the assistant offers a choice.
- `$project-connect --menu` always opens the picker. It reads only the index and groups project names by top-level folder.

Pick a project or reply with names or numbers from that menu. For several choices, type `1,2`. All names must resolve before switching. Cancelling or failing to resolve a name preserves the previous scope.

All selected projects share an 800-character limit for overview paths, purpose, key entries and workspaces. Nearby paths are relative to each overview. Related paths start at the project index. The connection stays in this chat. Fetch specific resources only when the task needs them. Selection order never decides where to record a result.

```sh
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --connect --project Film
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --connect --menu
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --connect --project Battery --project Toolkit
```

Start the overview with a sentence about what the project does. Put current status, decisions, evidence and next steps before longer reference material. An optional standalone `<!-- more -->` ends the default summary. Explicit sections and outlines still work. Keep project registration rows above this break.

### Match by path

In the overview's front matter, list only stable project-specific local roots. Replace the example with an existing absolute directory, using forward slashes on Windows.

```yaml
type: research
workspaces:
  - "/work/film"
```

`--workspace` matches the most specific directory by path components. Avoid shared parents, scratch folders and tools used by several projects. A disconnected drive leaves other workspaces usable. `install.py --check` warns about unavailable workspace paths or a missing `.obsidian` directory. For a strict workspace check run `project_context.py --config ... --check`.

### Record a verified local result

The assistant checks the fact, date and ownership. Preview a result from a registered workspace with [record_task.py](scripts/record_task.py). Substitute your real artifact, date and verified observation.

```sh
python -X utf8 -B scripts/record_task.py --config ../notes/scientific-research-agent/config.local.toml --project Film --date 2026-06-18 --artifact "/work/film/r2/output.csv" --title "Second measurement" --fact "Checked two readings."
```

Add `--write` only for authorized work. The helper reuses the existing `日志`, `log` or `logs` folder and stops on conflicts. When none exists it creates one on the first write, using `日志` for a project or overview filename containing Chinese characters and `logs` otherwise.

The helper verifies the note and deduplicates by project, local date, file and optional `--run` for independent runs. It checks file existence and ownership. The assistant verifies content and protects scientific decisions. Current tasks leave chat checkpoints unchanged. Other sources use the bound Obsidian writer. Suggest proven cross-project methods for approval before changing personal skills.

### Resume a task across chats

Match the project, deliverable and run. Submission, completion and verification are separate milestones. The task ends when its original goal has been met. A pause or a new chat does not close it.

Use a lookup only when there may be overlap. It returns up to 600 characters of flat topic filenames and matching task locations for the specified day. All terms must match. Omit the date to check topics only. Omit the search terms to list candidates.

```sh
python -X utf8 -B scripts/project_context.py --config ../notes/scientific-research-agent/config.local.toml --project Film --lookup "Film" --date 2026-06-18
```

Verify candidates against an artifact, job, version or explicit reference. Skip repeated facts. Attach corroborating sources to the original event. For a new same-day stage, pass `--append-to "Original task heading"` to `record_task.py` and name the stage with `--title`. It adds a level-three heading inside one unique, sourced level-two task. Across days link back and record the change. Separate independent runs. After a concurrent edit, reread the affected section.

### One topic per question

Keep operational facts in the daily log and file locations in the index. Create a topic on request or when a reusable question deserves a separate answer and rationale. Repetition alone is insufficient. Check filenames in the existing `主题/` or `topics/` folder, then read the closest match only if necessary.

For example, a completed measurement belongs in the log. A method for comparing films at different temperatures can deserve a topic. When the grouping rule changes, revise that same topic after approval. Instrument calibration is a separate question. Keep manuscript-specific ideas with their paper. When uncertain, preserve the log and avoid a speculative merge.

Put the current answer and its scope first, followed by dated turning points and evidence links. Keep the reasons for rejected alternatives that matter for future work. Link to stable task headings with vault-relative paths. Get approval for new interpretations and plan changes.

## Keep the record small

| Request | What the assistant does |
| --- | --- |
| “Resume Film.” | Reads the index, the overview and one relevant source if needed. |
| “Record this task.” | Updates changed conclusions and records the dated evidence. Keeps files and data in place. |
| “Why did we change the plan?” | Follows the relevant daily logs. Keeps earlier decisions and dates intact. |
| “Which project owns this?” | Separates reusable code and tests from study-specific settings and results. |

Use a data index or a feature page when it makes a file easier to find. Add daily logs only for work worth tracing. To switch assistants, share the same index. When moving to a new computer, preserve the vault layout and reconnect external data paths.

## Optional Codex history import

The [Codex workflow](examples/codex-workflow.md) reads a **specified local, uncompressed JSONL session**. The assistant selects the facts and drafts the entries. The script validates the draft and writes daily notes directly in the configured vault. Overview and index edits remain the assistant’s responsibility.

- If the installer has not created a configuration, copy [config.example.toml](config.example.toml) to `notes/scientific-research-agent/config.local.toml` outside the repository. Relative paths start at the configuration file. Set the time zone used to group entries by day.
- Use `preview` to read the next turn, then `archive --dry-run` with the draft to see proposed note changes. The dry run creates no notes, locks or checkpoints. Run `archive` on the same draft to apply an authorized batch.
- The standard Codex layout supports moves between `sessions` and `archived_sessions`. Duplicate copies or a changed identity or prefix stop processing.
- For an older note with a session reference but no message IDs, verify the existing results using [`covered_by`](examples/codex-workflow.md#a-daily-note-that-cites-only-the-session). A verified match preserves the note and advances only the reviewed range.
- A preview shows up to 4,000 message characters total, plus metadata. It folds consecutive repetitions and fenced code, then samples if needed. The assistant uses `--excerpt ID START END` to inspect gaps, with zero-based offsets and an exclusive end. Account for all substantive gaps before adding the shortened message IDs to `reviewed`. Source validation still covers whole turns.
- With `vault_root` configured, register each overview first and target its project log folder. Older configurations without this key retain their directory checks. Preserve the original destinations, sources, titles and bodies on retry.
- Keep session files, drafts, local configuration and progress private. Preserve both the session and its progress when migrating. Other assistants can share the Markdown without access to this history.

The optional adapter uses the system time zone database or the Python `tzdata` package for named regions. Explicit `UTC` works without either. Choose the correct local day for your project.

## Development

```sh
python -X utf8 -B -m unittest discover -s tests
```

Tests use synthetic records in temporary directories and read the bundled example. A real vault, account and API key are unnecessary.
