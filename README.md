# doc2lora

Workflow A: a PDF-to-dataset pipeline that turns documents into chat-format instruction pairs for LoRA fine-tuning.

- **Docling** (MIT) parses PDFs to Markdown on the CPU.
- **Meta Synthetic Data Kit** (MIT) generates and rates question-answer pairs with any OpenAI-compatible chat endpoint.
- **`validate_jsonl.py` v2.0.0**, a fail-closed hygiene gate, checks every pair before it can be used for training.

Plain-text and Markdown inputs skip Docling and go straight to Synthetic Data Kit. The pipeline is configured only through environment variables and files in `config/`, so it runs on any machine without a particular host layout.

## Why Workflow A

Two permissively licensed workflows were benchmarked side by side on 2026-12-23 against three synthetic technical PDFs (6 pages):

| Metric | Workflow A (Docling + Synthetic Data Kit) | Workflow B (pdfplumber + Augmentoolkit) |
|---|---|---|
| Heading recall | **100.0%** | 60.0% |
| Ruled-table cell recall | 100.0% | 100.0% |
| Borderless-table cell recall | **100.0%** (Markdown pipe table) | 72.2% (flattened) |
| Lexical grounding overlap | **88.7%** | 68.0% |
| Pairs kept | **12 / 12** unique | 8 raw, 1 verified |
| Warm parse speed | 0.88 s/page | **0.03 s/page** |
| LLM-judge groundedness | 2.0 / 2.0 | 2.0 / 2.0 |
| Hygiene gate | PASS (12/12) | PASS (1/1) |

Workflow A was locked in as the default because it preserved document structure better and kept more grounded pairs. Workflow B is faster to parse and remains a reasonable fallback for simple, clean layouts; it is not included in this repository. Details: [docs/LABNOTE_CONTEXT.md](docs/LABNOTE_CONTEXT.md) and [docs/benchmark_comparison.json](docs/benchmark_comparison.json).

## Prerequisites

- Linux or macOS, Python 3.12 (3.10+ should work)
- About 4 GB of disk for the CPU-only PyTorch wheels and Docling model weights
- An OpenAI-compatible chat endpoint (for example a local llama.cpp, vLLM, or similar server) reachable at a `/v1` base URL
- No GPU is required. The scripts set `CUDA_VISIBLE_DEVICES=""` so parsing never allocates GPU memory.

## Setup

```bash
git clone https://github.com/timsonner/doc2lora.git
cd doc2lora

python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt          # direct pins, CPU-only torch
# or, for the exact verified environment:
# pip install -r requirements.lock.txt

cp config/denylist.example.json config/denylist.local.json
chmod 600 config/denylist.local.json
# Edit config/denylist.local.json and replace the placeholder terms with your own
# private hostnames, domains, usernames, and names. It is git-ignored.

export OPENAI_BASE_URL=http://localhost:8080/v1
export OPENAI_API_KEY=local-no-key
# Optional: export OPENAI_MODEL=local-model   (otherwise the first id from /v1/models is used)
export REASONING_EFFORT=none               # recommended for local reasoning models
export HF_HOME="$PWD/.hf_cache"            # optional: keep Docling weights inside the checkout
```

On the first PDF run, Docling downloads its layout and table-structure model weights from Hugging Face (Apache-2.0 / MIT).

## Run

### PDF inputs

```bash
python scripts/run_workflow_a.py \
  --input-dir examples/sample_pdfs \
  --output-dir out \
  --ground-truth examples/sample_pdfs/ground_truth.json \
  --num-pairs 4 --curate-threshold 7.0
```

### Plain-text or Markdown inputs

Put `.txt` or `.md` files in `data/` (or pass them with `--input`). They are copied through unchanged and handed directly to Synthetic Data Kit:

```bash
mkdir -p data
cp notes.md data/
python scripts/run_workflow_a.py --input-dir data --output-dir out
python scripts/run_workflow_a.py --input notes.md --input manual.txt --output-dir out
```

PDF and text inputs can be mixed in one run.

### Outputs

| File | Meaning |
|---|---|
| `out/parsed/*.md` | Docling Markdown (PDFs) |
| `out/parsed/*.txt` | Text handed to Synthetic Data Kit |
| `out/sdk_generated/`, `out/sdk_curated/` | Raw and curated Synthetic Data Kit JSON |
| `out/dataset_raw.jsonl` | Normalized chat-format pairs before the gate |
| `out/approved.jsonl` + `out/approved.jsonl.gate.json` | Written only on a strict PASS, with the PASS receipt |
| `out/approved_partial.jsonl` | Only with `--allow-partial`; receipt is PARTIAL and is rejected before training |
| `out/quarantine_report.{json,md}` | Redacted quarantine report (matched values are never written) |
| `out/metrics.json` | Parse, generation, and gate metrics |

Exit codes: `0` strict PASS with verified receipt, `1` one or more pairs quarantined, `2` gate or setup error (for example a missing denylist), `3` no pairs produced. Any non-zero exit means the output is not cleared for training.

## Hygiene gate

The runner always finishes by calling `scripts/validate_jsonl.py` in strict mode and then verifying the receipt. The gate is fail-closed: if the local denylist is missing or unreadable, or any pair trips a rule, no approved file is written.

Rules cover denylisted hostnames, domains, usernames, and personal names; internal host suffixes; IPv4 and IPv6 addresses (including loopback and CGNAT/overlay ranges); MAC addresses; secrets and tokens; high-entropy strings; internal filesystem paths; emails, phone numbers, and other personal data; canned refusals; duplicates; and schema, role, quality, and length checks.

Run the gate by itself:

```bash
python scripts/validate_jsonl.py out/dataset_raw.jsonl \
  --denylist config/denylist.local.json --types config/taxonomy.json \
  --approved-out out/approved.jsonl \
  --quarantine-out out/quarantine_report.json --report-out out/quarantine_report.md

# Before training, confirm the approved file still matches its PASS receipt
python scripts/validate_jsonl.py --verify-receipt out/approved.jsonl
```

`config/taxonomy.json` lists the allowed `source_type` values. Set a default with `--source-type`, or map files with `--ground-truth`.

## Known behavior

- **`curate -o` quirk (synthetic-data-kit 0.0.5):** for a single input file, `curate` treats `-o` as an output file path rather than a directory. The runner passes an explicit file path (`<name>_qa_pairs_cleaned.json`). If curation keeps zero pairs, the runner falls back to the raw `create` pairs, and the hygiene gate still decides what is approved.
- **Reasoning models:** some local models emit reasoning tokens before the answer, and if `max_tokens` runs out first the visible content is empty. Synthetic Data Kit has no setting for `reasoning_effort`, so set `REASONING_EFFORT=none`; `scripts/sdk_launch.py` injects it into each chat completion request.

## Optional: scheduled training and model switching

[docs/LABNOTE_CONTEXT.md](docs/LABNOTE_CONTEXT.md) describes the weekday training schedule and the mutually exclusive model-switching restore pattern used on the original GPU host. `scripts/restore_serving.example.sh` is a portable version of that restore step, driven by `config/pipeline.example.json` with placeholder systemd unit names:

```bash
PIPELINE_CONFIG=config/pipeline.example.json scripts/restore_serving.example.sh --dry-run
```

## Examples

`examples/sample_pdfs/` contains three synthetic technical PDFs, their ground truth, and the ReportLab (BSD-3-Clause) generator script. ReportLab is only needed to regenerate the PDFs (`pip install reportlab==5.2.0`).

## License

This repository is MIT licensed; see [LICENSE](LICENSE). Direct dependencies are MIT, BSD, or Apache-2.0. AGPL-licensed PDF libraries (`pymupdf`, `pymupdf4llm`) are deliberately not used. See [docs/LICENSES.md](docs/LICENSES.md) for the resolved dependency licenses, including two transitive packages that carry MPL-2.0 terms.
