# Lab note context

Scrubbed summary of the lab notes behind this repository. Hostnames, private paths, and machine-specific unit names from the original notes are replaced with generic descriptions.

## 6. Weekday automated training schedule

A small LoRA training job runs on a single GPU host that also serves the daily chat model. The two cannot share the GPU, so training borrows the GPU inside a fixed window and serving is restored afterward.

### 6.1 Layout and timers

- Pipeline root holds `config/` (pipeline config, taxonomy, local denylist with mode `0600`), `bin/` (gate, trainer, runner, stop, and restore scripts), `inbox/`, `approved/`, `quarantine/`, `runs/`, `checkpoints/`, `logs/`, `state/`, and `alerts/`.
- Two systemd user timers, with lingering enabled for the service user:
  - training timer: `OnCalendar=Mon..Fri *-*-* 03:00:00 <timezone>`, `Persistent=false`, `AccuracySec=1min`
  - stop timer: `OnCalendar=Mon..Fri *-*-* 15:00:00 <timezone>`, `Persistent=false`, `AccuracySec=1min`
- `Persistent=false` stops a reboot or downtime from catching up a missed early-morning run during interactive hours and interrupting serving.

### 6.2 Window, cutoff, and unconditional serving restore

- Window: weekdays 03:00 to 15:00 in the configured timezone.
- Fail-closed gate before touching the GPU: the runner takes a non-blocking `flock`, then validates the dataset and verifies its PASS receipt before stopping any serving unit. A gate failure, a missing daily inbox file, or a start after the late cutoff aborts without touching serving or GPU memory.
- Once cleared, the runner installs `trap restore_serving EXIT`, stops the active serving unit, and waits up to 60 s for GPU memory to drop below 1000 MiB.
- Soft cutoff at 14:50: the trainer checks the cutoff and termination signals after each step, writes a checkpoint, records `CHECKPOINTED_CUTOFF`, and exits cleanly so serving is back before 15:00.
- Hard stop at 15:00: the stop timer gracefully stops the training service if it is still active, then runs the restore script.
- Restore is guaranteed by three layers: the bash `EXIT` trap, systemd `ExecStopPost`, and the 15:00 stop timer. The restore script starts the target serving unit if needed, polls the health URL for up to 180 s for HTTP 200, and records `CRITICAL_SERVING_DOWN` if recovery fails.

### 6.3 First scheduled job

- A small proof-run model was used only to prove the capture, gate, train, eval, and restore loop end to end.
- The approved 31-pair sample was split deterministically (seed 42) into 26 train and 5 eval pairs. LoRA settings: r=16, alpha=32, dropout=0.05, lr=2e-4, 3 epochs, batch size 1, gradient accumulation 4, max sequence length 1024.
- After a clean proof pass, later weekday runs look for that day's inbox JSONL and apply the strict gate with no partial approval.

### 6.4 Failure notification

- Status is written atomically to `state/last_status.json`, and redacted alert records are appended to `alerts/pending.jsonl` and `alerts/history.jsonl` for `FAILED_GATE`, `SKIPPED_NO_DATA`, `SKIPPED_PAST_CUTOFF`, `FAILED_VRAM_WAIT`, `TRAIN_FAILED`, `CHECKPOINTED_CUTOFF`, and `CRITICAL_SERVING_DOWN`.

### 6.7 Update: timer re-enabled and switching back to the training-target model

- **Missed run:** one weekday run did not happen because the training timer was stopped and disabled by a `systemctl --user` call from an SSH session about two and a half hours before the 03:00 start. The proof run stayed pending.
- **Serving change:** shortly before that, the training-target serving unit was stopped and a different daily-model serving unit was started on the same port. The serving units had no `Conflicts=` between them, so nothing prevented two of them from competing for the port and GPU memory.
- **Re-enabled:** the training timer was re-enabled later that morning. Because `Persistent=false`, it did not fire immediately.
- **Config:** the pipeline config keeps `serving_unit` as the restore target and adds `known_serving_units` (every serving unit that may hold the port), `target_model_id`, and `serving_port`. See `config/pipeline.example.json`.
- **Runner:** after the gate and cutoff checks pass, it records the date in a marker file, finds every active known or discovered serving unit (helper and watch units excluded), records them in `state/previous_serving_units.json`, stops each one, and waits until GPU memory is below 1000 MiB **and** the serving port is free. The `EXIT` trap calls the restore script.
- **Restore script:** if another serving unit is active, it logs `MODEL_SWITCH`, stops that unit, waits for the port and GPU memory to clear, and only then starts the target. It never starts the target on top of another serving unit. If the target is already active, returns HTTP 200, and serves `target_model_id`, it leaves it alone. After starting, it requires HTTP 200 **and** the expected model id, and records `CRITICAL_SERVING_DOWN` otherwise. `--dry-run` and command overrides allow mock testing. The portable version is `scripts/restore_serving.example.sh`.
- **Stop script:** it still stops the training service if active. It calls the switching restore only if training was active at the hard stop or a training run paused serving earlier that day (marker dated today). If no training ran that day, it leaves the current serving model alone.
- **Tests (mock, no live services touched):** 7/7 passed: alternate model to target, second alternate to target, target already healthy (no-op), nothing running (starts target), target serving the wrong model id (restart), failed restore (exit 1 plus `CRITICAL_SERVING_DOWN`), and `--dry-run` with an alternate active (no changes).
- **Consequence to plan for:** clients configured for the daily model will reach the training-target model after a training day, and whichever serving unit is enabled at boot comes back after a reboot.

## 7. Parallel permissive PDF-to-dataset workflows and benchmark

- **License policy:** permissive open source only. `pymupdf` / `pymupdf4llm` (AGPL-3.0) was excluded and verified absent from both isolated virtualenvs. Workflow A uses Docling (MIT, CPU-only, Apache-2.0/MIT layout and table-structure weights) plus Meta Synthetic Data Kit (MIT). Workflow B used pdfplumber (MIT) plus the MIT Augmentoolkit factual QA and answerability prompts, skipping Augmentoolkit's own requirements file because it lists AGPL PyMuPDF and web UI extras.
- **Fail-closed gate:** both workflows normalize into the `validate_jsonl.py` v2.0.0 schema and pass through the strict gate with a local `0600` denylist and receipt verification.
- **Benchmark (3 synthetic technical PDFs, 6 pages, one local chat model, no extra GPU memory):**
  - **Workflow A:** 0.88 s/page warm CPU parse (the first PDF also paid a one-time model download), 100% heading, ruled-table, and borderless-table recall (borderless tables rendered as Markdown pipe tables), 12/12 unique grounded pairs, 88.7% lexical overlap, 2.0/2.0 LLM judge, strict gate PASS (12/12) with verified receipt. The `curate -o` single-file quirk was noted.
  - **Workflow B:** 0.03 s/page parse, 100% ruled-table recall, 60% heading recall, 72.2% borderless-table recall (flattened), 8 raw pairs reduced to 1 verified pair, 2.0/2.0 LLM judge, strict gate PASS (1/1) with verified receipt.
  - **Serving takeaway:** `reasoning_effort: "none"` cut a sanity request from about 2.25 s to 0.29 s and avoided truncation inside reasoning output.

### 7.1 Standing tooling and workflow licensing rule

- Prioritize MIT-licensed (and comparably permissive Apache-2.0 / BSD) open source for new tooling and pipelines.
- Closed-source tooling is disallowed in pipelines.
- GPL/AGPL or other copyleft licenses are not automatically banned, but require an explicit documented evaluation of restrictions (network-use clauses, source-sharing obligations, and stack compatibility) before adoption.
- Applied here: AGPL-3.0 PyMuPDF was evaluated and excluded in favor of MIT Docling, avoiding AGPL network-use and source-sharing obligations.

### 7.2 Locked-in default selection

- **Default:** Workflow A (Docling MIT on CPU + Meta Synthetic Data Kit MIT).
- **Fast fallback:** Workflow B (pdfplumber MIT + Augmentoolkit MIT prompts) for simple, clean-layout documents.
- **Rationale:** Workflow A wins on heading recall (100.0% vs 60.0%), borderless-table handling (100.0% cell recall vs 72.2% flattened), lexical grounding (88.7% vs 68.0%), and pair yield (12/12 kept vs 8 to 1 verified). Workflow B wins on parse speed (0.03 vs 0.88 s/page warm) and generation wall time, though Workflow B ran with `reasoning_effort: "none"` while Workflow A ran with default reasoning.
- **Plain text / Markdown inputs:** skip PDF parsing and point Synthetic Data Kit directly at the `.txt` or `.md` files. `scripts/run_workflow_a.py` does this automatically for text inputs.
