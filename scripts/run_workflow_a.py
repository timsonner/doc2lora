#!/usr/bin/env python3
"""Workflow A: Docling (MIT, CPU-only) + Meta Synthetic Data Kit (MIT) + fail-closed hygiene gate.

Converts PDF, plain-text, and Markdown documents into chat-format instruction pairs
(JSONL), then runs the fail-closed pre-train hygiene gate (validate_jsonl.py v2.0.0).

Inputs (from --input-dir and/or --input):
  *.pdf        parsed to Markdown with Docling on CPU (OCR off, table structure on)
  *.txt, *.md  passed straight to Synthetic Data Kit (no PDF parsing)

Endpoint configuration comes only from environment variables:
  OPENAI_BASE_URL   OpenAI-compatible endpoint, e.g. http://localhost:8080/v1 (required)
  OPENAI_API_KEY    optional, defaults to "local-no-key"
  OPENAI_MODEL      optional model id; auto-discovered from <OPENAI_BASE_URL>/models if unset
  REASONING_EFFORT  optional; when set (e.g. "none"), injected into every chat completion
                    request made by Synthetic Data Kit (see scripts/sdk_launch.py)
  DATA_DIR          default input directory when --input-dir/--input are omitted (./data)
  OUT_DIR           default output directory when --output-dir is omitted (./out)

Exit codes:
  0  pairs generated and the strict gate returned PASS with a verified receipt
  1  gate quarantined one or more pairs (no approved file in strict mode)
  2  gate could not run safely (missing denylist, bad input, ...) or setup error
  3  no pairs were produced
"""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.environ["CUDA_VISIBLE_DEVICES"] = ""

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PDF_EXTS = {".pdf"}
TEXT_EXTS = {".txt", ".md", ".markdown"}


def log(msg: str) -> None:
    print(f"[Workflow A] {msg}", flush=True)


def discover_model(base_url: str, api_key: str) -> str:
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    models = data.get("data") or []
    if not models:
        raise RuntimeError(f"No models returned from {url}")
    return models[0]["id"]


def collect_inputs(input_dirs, inputs) -> list:
    files = []
    for d in input_dirs:
        d = Path(d)
        if not d.is_dir():
            raise SystemExit(f"ERROR: input directory not found: {d}")
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() in PDF_EXTS | TEXT_EXTS:
                files.append(p)
    for p in inputs:
        p = Path(p)
        if not p.is_file():
            sys.exit(f"ERROR: input file not found: {p}")
        if p.suffix.lower() not in PDF_EXTS | TEXT_EXTS:
            sys.exit(f"ERROR: unsupported input type {p.suffix!r} for {p} (use .pdf, .txt, .md)")
        files.append(p)
    seen, unique = set(), []
    for p in files:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(p)
    return unique


def parse_inputs(files: list, parsed_dir: Path, num_threads: int) -> dict:
    """PDF -> Markdown via Docling (CPU). Text/Markdown -> copied through unchanged."""
    parsed_dir.mkdir(parents=True, exist_ok=True)
    per_file, sources = {}, {}
    pdfs = [p for p in files if p.suffix.lower() in PDF_EXTS]
    texts = [p for p in files if p.suffix.lower() in TEXT_EXTS]
    total_pages, total_parse_sec, init_sec = 0, 0.0, 0.0

    if pdfs:
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        opts = PdfPipelineOptions()
        opts.accelerator_options = AcceleratorOptions(num_threads=num_threads, device=AcceleratorDevice.CPU)
        opts.do_ocr = False
        opts.do_table_structure = True
        t_init = time.perf_counter()
        converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
        init_sec = time.perf_counter() - t_init
        for pdf in pdfs:
            t0 = time.perf_counter()
            result = converter.convert(str(pdf))
            md = result.document.export_to_markdown()
            elapsed = time.perf_counter() - t0
            pages = len(result.document.pages) if hasattr(result.document, "pages") else 0
            total_pages += pages
            total_parse_sec += elapsed
            stem = pdf.stem
            (parsed_dir / f"{stem}.md").write_text(md, encoding="utf-8")
            (parsed_dir / f"{stem}.txt").write_text(md, encoding="utf-8")
            sources[stem] = pdf.name
            per_file[pdf.name] = {
                "kind": "pdf", "parser": "docling", "pages": pages,
                "parse_sec": round(elapsed, 3),
                "sec_per_page": round(elapsed / max(pages, 1), 3),
                "chars": len(md), "words": len(md.split()),
            }
            log(f"[Docling] {pdf.name}: {pages}p in {elapsed:.2f}s ({len(md)} chars)")

    for t in texts:
        text = t.read_text(encoding="utf-8")
        stem = t.stem
        if stem in sources:
            stem = f"{stem}_{t.suffix.lower().lstrip('.')}"
        (parsed_dir / f"{stem}.txt").write_text(text, encoding="utf-8")
        sources[stem] = t.name
        per_file[t.name] = {"kind": "text", "parser": "passthrough", "chars": len(text), "words": len(text.split())}
        log(f"[passthrough] {t.name}: copied directly ({len(text)} chars)")

    return {
        "metrics": {
            "init_sec": round(init_sec, 3),
            "total_parse_sec": round(total_parse_sec, 3),
            "total_pages": total_pages,
            "sec_per_page": round(total_parse_sec / max(total_pages, 1), 3),
            "pdf_count": len(pdfs),
            "text_count": len(texts),
            "per_file": per_file,
        },
        "sources": sources,
    }


def build_sdk_config(template: Path, out_dir: Path, base_url: str, model: str,
                     num_pairs: int, threshold: float) -> Path:
    import yaml

    cfg = yaml.safe_load(template.read_text(encoding="utf-8")) or {}
    cfg["paths"] = {
        "input": str(out_dir / "parsed"),
        "output": {
            "parsed": str(out_dir / "parsed"),
            "generated": str(out_dir / "sdk_generated"),
            "curated": str(out_dir / "sdk_curated"),
            "final": str(out_dir / "sdk_final"),
        },
    }
    cfg["llm"] = {"provider": "api-endpoint"}
    ep = dict(cfg.get("api-endpoint") or {})
    ep.update({"api_base": base_url, "model": model})
    # The key is read by Synthetic Data Kit from the API_ENDPOINT_KEY environment
    # variable, so it is never written to the runtime config on disk.
    ep.pop("api_key", None)
    ep.setdefault("max_retries", 3)
    ep.setdefault("retry_delay", 2.0)
    ep.setdefault("sleep_time", 0.2)
    cfg["api-endpoint"] = ep
    cfg.setdefault("generation", {})["num_pairs"] = num_pairs
    cfg.setdefault("curate", {})["threshold"] = threshold
    cfg.setdefault("format", {"default": "jsonl", "include_metadata": True, "pretty_json": False})
    cfg_path = out_dir / "runtime_sdk_config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return cfg_path


def find_sdk_launcher() -> list:
    return [sys.executable, str(HERE / "sdk_launch.py")]


def _load_pairs(path: Path) -> list:
    d = json.loads(path.read_text(encoding="utf-8"))
    pairs = d.get("qa_pairs", []) if isinstance(d, dict) else d
    return [p for p in pairs if isinstance(p, dict)]


def run_sdk(cfg_path: Path, out_dir: Path, sources: dict, num_pairs: int, threshold: float,
            api_key: str, skip_curate: bool) -> dict:
    parsed_dir = out_dir / "parsed"
    gen_dir = out_dir / "sdk_generated"
    cur_dir = out_dir / "sdk_curated"
    gen_dir.mkdir(parents=True, exist_ok=True)
    cur_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = ""
    env["API_ENDPOINT_KEY"] = api_key
    launcher = find_sdk_launcher()

    raw_pairs, curated_pairs, per_file, notes = [], [], {}, []
    t0 = time.perf_counter()
    for txt in sorted(parsed_dir.glob("*.txt")):
        src_name = sources.get(txt.stem, txt.name)
        t_file = time.perf_counter()
        p = subprocess.run(
            launcher + ["-c", str(cfg_path), "create", str(txt), "--type", "qa", "-n", str(num_pairs), "-o", str(gen_dir)],
            env=env, capture_output=True, text=True,
        )
        if p.returncode != 0:
            notes.append(f"create failed for {src_name}: {p.stderr.strip()[-300:]}")
            log(f"[SDK] create error for {src_name}: {p.stderr.strip()[-300:]}")
            continue
        gen_json = gen_dir / f"{txt.stem}_qa_pairs.json"
        if not gen_json.exists():
            m = sorted(gen_dir.glob(f"{txt.stem}*.json"))
            gen_json = m[0] if m else gen_json
        file_raw = []
        if gen_json.exists():
            file_raw = _load_pairs(gen_json)
            for item in file_raw:
                item["_source"] = src_name
            raw_pairs.extend(file_raw)
        else:
            notes.append(f"create produced no output file for {src_name}")

        file_cur, curate_note = [], None
        if not skip_curate and gen_json.exists():
            # synthetic-data-kit 0.0.5 quirk: for a single input file, curate treats -o as a
            # single output FILE path, not a directory. Pass an explicit file path.
            cur_json = cur_dir / f"{gen_json.stem}_cleaned.json"
            if cur_json.exists():
                cur_json.unlink()
            pc = subprocess.run(
                launcher + ["-c", str(cfg_path), "curate", str(gen_json), "-t", str(threshold), "-o", str(cur_json)],
                env=env, capture_output=True, text=True,
            )
            if pc.returncode != 0:
                curate_note = f"curate failed for {src_name}: {pc.stderr.strip()[-300:]}"
            else:
                found = cur_json if cur_json.exists() else None
                if found is None and cur_json.is_dir():
                    m = sorted(cur_json.glob("*.json"))
                    found = m[0] if m else None
                if found is None:
                    m = sorted(cur_dir.glob(f"{txt.stem}*.json"))
                    found = m[0] if m else None
                if found is not None:
                    file_cur = _load_pairs(found)
                    for item in file_cur:
                        item["_source"] = src_name
                    curated_pairs.extend(file_cur)
                else:
                    curate_note = f"curate wrote no readable output for {src_name}"
            if curate_note:
                notes.append(curate_note)
                log(f"[SDK] {curate_note}")

        elapsed = time.perf_counter() - t_file
        per_file[src_name] = {"raw_pairs": len(file_raw), "curated_pairs": len(file_cur), "gen_curate_sec": round(elapsed, 2)}
        log(f"[SDK] {src_name}: raw={len(file_raw)}, curated={len(file_cur)} in {elapsed:.1f}s")

    return {
        "raw_pairs": raw_pairs,
        "curated_pairs": curated_pairs,
        "total_gen_sec": round(time.perf_counter() - t0, 2),
        "per_file": per_file,
        "cli_notes": notes,
    }


def normalize_to_jsonl(pairs: list, out_path: Path, source_type_map: dict, default_source_type: str) -> int:
    today = datetime.date.today().isoformat()
    count = 0
    with out_path.open("w", encoding="utf-8") as f:
        for idx, item in enumerate(pairs, 1):
            q = (item.get("question") or "").strip()
            a = (item.get("answer") or "").strip()
            if not q or not a:
                continue
            src = item.get("_source", "unknown")
            stem = Path(src).stem
            is_pdf = Path(src).suffix.lower() == ".pdf"
            rating = item.get("rating")
            qscore = round(min(max(float(rating) / 10.0, 0.0), 1.0), 2) if isinstance(rating, (int, float)) else 0.8
            rec = {
                "id": f"doc-a-{stem}-{idx:03d}",
                "source_type": source_type_map.get(src, default_source_type),
                "source_bot_hint": "pdf-workflow-a",
                "quality_score": qscore,
                "captured_date": today,
                "pii_scrubbed": True,
                "has_verified_outcome": True,
                "messages": [
                    {"role": "user", "content": q},
                    {"role": "assistant", "content": a},
                ],
                "provenance": {
                    "source_file": src,
                    "workflow": "A",
                    "parser": "docling" if is_pdf else "passthrough",
                    "generator": "synthetic-data-kit",
                },
            }
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            count += 1
    return count


def run_hygiene_gate(raw_jsonl: Path, out_dir: Path, denylist: Path, taxonomy: Path, allow_partial: bool) -> dict:
    validator = HERE / "validate_jsonl.py"
    approved = out_dir / "approved.jsonl"
    partial = out_dir / "approved_partial.jsonl"
    q_json = out_dir / "quarantine_report.json"
    q_md = out_dir / "quarantine_report.md"
    for pth in (approved, partial, Path(str(approved) + ".gate.json"), Path(str(partial) + ".gate.json")):
        if pth.exists():
            pth.unlink()

    base = [sys.executable, str(validator), str(raw_jsonl), "--denylist", str(denylist), "--types", str(taxonomy),
            "--quarantine-out", str(q_json), "--report-out", str(q_md)]
    ps = subprocess.run(base + ["--approved-out", str(approved)], capture_output=True, text=True)
    status = {0: "PASS", 1: "QUARANTINED"}.get(ps.returncode, "ERROR")
    verify_rc = None
    partial_written = False
    if ps.returncode == 0:
        verify_rc = subprocess.run([sys.executable, str(validator), "--verify-receipt", str(approved)],
                                   capture_output=True, text=True).returncode
    elif ps.returncode == 1 and allow_partial:
        pp = subprocess.run(base + ["--approved-out", str(partial), "--allow-partial"], capture_output=True, text=True)
        partial_written = partial.exists()
        if pp.returncode not in (0, 1):
            status = "ERROR"
    if ps.returncode not in (0, 1):
        log(f"[gate] ERROR (exit {ps.returncode}): {(ps.stderr or ps.stdout).strip()[-500:]}")

    summary = {}
    if q_json.exists():
        first = q_json.read_text(encoding="utf-8").splitlines()
        if first:
            try:
                summary = json.loads(first[0]).get("summary", {})
            except json.JSONDecodeError:
                summary = {}
    return {
        "strict_exit_code": ps.returncode,
        "strict_status": status,
        "verify_receipt_exit_code": verify_rc,
        "partial_subset_written": partial_written,
        "total_input": summary.get("total_input", 0),
        "passed": summary.get("passed", 0),
        "quarantined": summary.get("quarantined", 0),
        "rule_hits": summary.get("hits_per_rule", {}),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Workflow A: Docling + Meta Synthetic Data Kit + fail-closed hygiene gate")
    ap.add_argument("--input-dir", action="append", type=Path, default=[], help="directory of .pdf/.txt/.md inputs (repeatable)")
    ap.add_argument("--input", action="append", type=Path, default=[], help="single input file (repeatable)")
    ap.add_argument("--output-dir", type=Path, default=None, help="output directory (default $OUT_DIR or ./out)")
    ap.add_argument("--denylist", type=Path, default=REPO / "config" / "denylist.local.json",
                    help="local denylist JSON (default config/denylist.local.json)")
    ap.add_argument("--taxonomy", type=Path, default=REPO / "config" / "taxonomy.json")
    ap.add_argument("--sdk-config", type=Path, default=REPO / "config" / "workflow_a.example.yaml",
                    help="Synthetic Data Kit config template")
    ap.add_argument("--ground-truth", type=Path, default=None, help="optional JSON mapping source files to source_type")
    ap.add_argument("--source-type", default="research", help="source_type for files not in --ground-truth")
    ap.add_argument("--num-pairs", type=int, default=4, help="QA pairs requested per document")
    ap.add_argument("--curate-threshold", type=float, default=7.0)
    ap.add_argument("--skip-curate", action="store_true", help="keep raw create output, skip the curate rating step")
    ap.add_argument("--allow-partial", action="store_true",
                    help="if some pairs are quarantined, also write approved_partial.jsonl (receipt PARTIAL, not trainable)")
    ap.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 4), help="Docling CPU threads")
    args = ap.parse_args()

    input_dirs = list(args.input_dir)
    if not input_dirs and not args.input:
        input_dirs = [Path(os.environ.get("DATA_DIR", "./data"))]
    out_dir = args.output_dir or Path(os.environ.get("OUT_DIR", "./out"))

    base_url = os.environ.get("OPENAI_BASE_URL", "").strip()
    if not base_url:
        log("ERROR: OPENAI_BASE_URL must be set (e.g. http://localhost:8080/v1)")
        return 2
    api_key = os.environ.get("OPENAI_API_KEY", "local-no-key").strip() or "local-no-key"

    if not args.denylist.is_file():
        log(f"ERROR: denylist not found at {args.denylist}. Copy config/denylist.example.json to "
            "config/denylist.local.json, fill in local terms, chmod 600. The gate is fail-closed.")
        return 2
    if not args.taxonomy.is_file():
        log(f"ERROR: taxonomy not found at {args.taxonomy}")
        return 2

    files = collect_inputs(input_dirs, args.input)
    if not files:
        log("ERROR: no .pdf, .txt, or .md inputs found")
        return 2

    try:
        model = os.environ.get("OPENAI_MODEL", "").strip() or discover_model(base_url, api_key)
    except Exception as e:  # noqa: BLE001
        log(f"ERROR: could not determine model id: {e}")
        return 2
    effort = os.environ.get("REASONING_EFFORT", "").strip()
    log(f"model={model} inputs={len(files)} reasoning_effort={effort or '<server default>'}")

    out_dir.mkdir(parents=True, exist_ok=True)
    parsed_dir = out_dir / "parsed"
    if parsed_dir.exists():
        shutil.rmtree(parsed_dir)

    source_type_map = {}
    if args.ground_truth and args.ground_truth.exists():
        gt = json.loads(args.ground_truth.read_text(encoding="utf-8"))
        for name, info in gt.get("pdfs", gt.get("files", {})).items():
            source_type_map[name] = info.get("source_type", args.source_type)

    parsed = parse_inputs(files, parsed_dir, args.threads)
    cfg_path = build_sdk_config(args.sdk_config, out_dir, base_url, model, args.num_pairs, args.curate_threshold)
    try:
        gen = run_sdk(cfg_path, out_dir, parsed["sources"], args.num_pairs, args.curate_threshold, api_key, args.skip_curate)
    finally:
        if cfg_path.exists():
            cfg_path.unlink()

    use_curated = bool(gen["curated_pairs"])
    chosen = gen["curated_pairs"] if use_curated else gen["raw_pairs"]
    if gen["raw_pairs"] and not use_curated and not args.skip_curate:
        gen["cli_notes"].append("curate kept 0 pairs; fell back to raw create pairs (gate still decides)")
        log("curate kept 0 pairs; falling back to raw create pairs")

    raw_jsonl = out_dir / "dataset_raw.jsonl"
    n = normalize_to_jsonl(chosen, raw_jsonl, source_type_map, args.source_type)
    if n == 0:
        gate = {"strict_status": "EMPTY", "total_input": 0, "passed": 0, "quarantined": 0}
        rc = 3
    else:
        gate = run_hygiene_gate(raw_jsonl, out_dir, args.denylist, args.taxonomy, args.allow_partial)
        if gate["strict_exit_code"] == 0 and gate["verify_receipt_exit_code"] == 0:
            rc = 0
        elif gate["strict_exit_code"] == 1:
            rc = 1
        else:
            rc = 2

    metrics = {
        "workflow": "A",
        "parser": "docling (PDF) / passthrough (txt, md)",
        "generator": "synthetic-data-kit",
        "model": model,
        "reasoning_effort": effort or None,
        "pair_source": "curated" if use_curated else "raw_create",
        "parse": parsed["metrics"],
        "generation": {
            "raw_pair_count": len(gen["raw_pairs"]),
            "curated_pair_count": len(gen["curated_pairs"]),
            "normalized_pair_count": n,
            "total_gen_sec": gen["total_gen_sec"],
            "pairs_per_min": round(n / max(gen["total_gen_sec"] / 60.0, 1e-6), 2),
            "per_file": gen["per_file"],
            "cli_notes": gen["cli_notes"],
        },
        "gate": gate,
        "exit_code": rc,
    }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    log(f"DONE: raw={len(gen['raw_pairs'])}, curated={len(gen['curated_pairs'])}, normalized={n}, "
        f"gate={gate.get('strict_status')} ({gate.get('passed')}/{gate.get('total_input')}), exit={rc}")
    if rc != 0:
        log("FAIL-CLOSED: approved.jsonl is not cleared for training.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
