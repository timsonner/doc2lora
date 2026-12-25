#!/usr/bin/env python3
"""Generate 3 synthetic, 100% PII/infra-free technical PDFs + ground_truth.json
for benchmarking PDF-to-dataset workflows. Uses ReportLab (BSD-3-Clause).
"""
import json
import os
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

OUT_DIR = os.path.dirname(os.path.abspath(__file__))


def styles():
    ss = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("T", parent=ss["Title"], fontSize=18, leading=22, spaceAfter=10, alignment=0),
        "h2": ParagraphStyle("H2", parent=ss["Heading2"], fontSize=13, leading=16, spaceBefore=10, spaceAfter=6),
        "body": ParagraphStyle("B", parent=ss["BodyText"], fontSize=10, leading=14, spaceAfter=6),
        "bullet": ParagraphStyle("BL", parent=ss["BodyText"], fontSize=10, leading=14, leftIndent=16, bulletIndent=6, spaceAfter=4),
        "code": ParagraphStyle("C", parent=ss["Code"], fontName="Courier", fontSize=8.5, leading=11, backColor=colors.whitesmoke, leftIndent=8, rightIndent=8, spaceBefore=4, spaceAfter=8),
    }


def build_pdf_1():
    """blood_wasm_notes.pdf: headings, bullets, code blocks, ruled grid table."""
    st = styles()
    path = os.path.join(OUT_DIR, "blood_wasm_notes.pdf")
    doc = SimpleDocTemplate(path, pagesize=letter, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.8 * inch, bottomMargin=0.8 * inch)
    story = [
        Paragraph("Blood WebAssembly Target Notes", st["title"]),
        Paragraph(
            "This technical note summarizes memory layout, algebraic effect lowering, and build flags for compiling Blood modules to WebAssembly targets.",
            st["body"],
        ),
        Paragraph("1. Memory Model and Linear Heap", st["h2"]),
        Paragraph(
            "WebAssembly modules operate on a contiguous linear memory addressed by 32-bit offsets. Each memory page is fixed at 64 KiB, and the Blood runtime reserves page zero as a null-guard region to trap invalid pointers deterministically.",
            st["body"],
        ),
        Paragraph("&bull; Generational handles are packed into 64-bit values: 32-bit slot index plus 32-bit generation tag.", st["bullet"]),
        Paragraph("&bull; Stack frames for pure functions stay in Wasm locals; values that escape into effect handlers spill to the shadow stack.", st["bullet"]),
        Paragraph("&bull; Maximum addressable linear heap in wasm32 mode is 4 GiB (65536 pages).", st["bullet"]),
        Paragraph("2. Effect Handlers and Host Imports", st["h2"]),
        Paragraph(
            "Blood algebraic effects lower to a continuation-passing state machine when targeting WebAssembly without native stack-switching. Host capabilities such as logging or clocks are imported through a typed module interface.",
            st["body"],
        ),
        Preformatted(
            "effect Console {\n"
            "    op write_line(msg: str) -> unit\n"
            "}\n\n"
            "fn greet(name: str) -> unit / {Console} {\n"
            '    perform Console.write_line("hello " + name)\n'
            "}",
            st["code"],
        ),
        PageBreak(),
        Paragraph("3. Target Feature Comparison", st["h2"]),
        Paragraph(
            "The table below compares the four primary Blood compilation profiles across page size, SIMD width, maximum linear memory, and default optimizer level.",
            st["body"],
        ),
    ]
    tbl_data = [
        ["Profile", "Page Size", "SIMD Width", "Max Heap", "Opt Level"],
        ["wasm32-mvp", "64 KiB", "None", "4 GiB", "O2"],
        ["wasm32-simd", "64 KiB", "128-bit", "4 GiB", "O2"],
        ["wasm32-wasi", "64 KiB", "128-bit", "4 GiB", "O3"],
        ["native-x86_64", "4 KiB", "256-bit", "128 TiB", "O3"],
    ]
    tbl = Table(tbl_data, colWidths=[1.5 * inch, 1.1 * inch, 1.2 * inch, 1.2 * inch, 1.0 * inch])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6ecf5")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.75, colors.grey),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("PADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([
        tbl,
        Spacer(1, 12),
        Paragraph("4. Minimal Build Example", st["h2"]),
        Paragraph(
            "To compile a release WebAssembly binary with dead-code elimination and debug symbols stripped, invoke the compiler with the target triple and release flag:",
            st["body"],
        ),
        Preformatted(
            "blood build --target wasm32-unknown-unknown --release --strip-debug\n"
            "wasm-validate target/wasm32-unknown-unknown/release/app.wasm",
            st["code"],
        ),
        Paragraph(
            "Deterministic builds require pinning the toolchain version and passing --reproducible-paths so source directory prefixes are omitted from panic messages.",
            st["body"],
        ),
    ])
    doc.build(story)
    return path


def build_pdf_2():
    """gpu_lora_cookbook.pdf: two-column page 1, formulas, numbered steps, ruled parameter table."""
    st = styles()
    path = os.path.join(OUT_DIR, "gpu_lora_cookbook.pdf")
    doc = BaseDocTemplate(path, pagesize=letter, leftMargin=0.7 * inch, rightMargin=0.7 * inch, topMargin=0.75 * inch, bottomMargin=0.75 * inch)
    col_w = (letter[0] - 1.4 * inch - 0.3 * inch) / 2.0
    col_h = letter[1] - 1.5 * inch
    two_col_frames = [
        Frame(0.7 * inch, 0.75 * inch, col_w, col_h, id="left"),
        Frame(0.7 * inch + col_w + 0.3 * inch, 0.75 * inch, col_w, col_h, id="right"),
    ]
    one_col_frame = [Frame(0.7 * inch, 0.75 * inch, letter[0] - 1.4 * inch, col_h, id="full")]
    doc.addPageTemplates([
        PageTemplate(id="TwoCol", frames=two_col_frames),
        PageTemplate(id="OneCol", frames=one_col_frame),
    ])

    story = [
        Paragraph("QLoRA Fine-Tuning Cookbook", st["title"]),
        Paragraph("1. Rank and Alpha Scaling", st["h2"]),
        Paragraph(
            "Low-Rank Adaptation freezes base weights W0 and trains two low-rank matrices A and B of inner rank r. The effective weight update scales by alpha divided by r:",
            st["body"],
        ),
        Preformatted("DeltaW = (alpha / r) * B * A\nLR_eff = LR_base * sqrt(batch_size / 32)", st["code"]),
        Paragraph(
            "Setting alpha equal to 2 * r provides a strong default gradient scale for instruction tuning without destabilizing attention projections. For small datasets under 500 pairs, keep rank r at 8 or 16 to avoid overfitting.",
            st["body"],
        ),
        Paragraph("2. Memory Budgeting for 4-Bit QLoRA", st["h2"]),
        Paragraph(
            "NF4 quantization reduces base model weights to roughly 0.55 bytes per parameter including double-quantization constants. On a 12 GB GPU, a 7B model occupies approximately 4.2 GB for quantized weights, leaving headroom for paged AdamW 8-bit states and gradient checkpointing.",
            st["body"],
        ),
        Paragraph("Troubleshooting OOM Errors:", st["h2"]),
        Paragraph("1. Enable gradient checkpointing before reducing sequence length.", st["bullet"]),
        Paragraph("2. Drop per-device micro-batch size to 1 and compensate with gradient accumulation steps.", st["bullet"]),
        Paragraph("3. Switch optimizer to paged_adamw_8bit to offload spike allocations cleanly.", st["bullet"]),
        Paragraph("4. Cap max_seq_len at 2048 tokens when most instruction pairs are under 1024 tokens.", st["bullet"]),
        NextPageTemplate("OneCol"),
        PageBreak(),
        Paragraph("3. Recommended Hyperparameter Presets", st["h2"]),
        Paragraph(
            "Use the preset table below as a starting point based on dataset size and target GPU memory budget.",
            st["body"],
        ),
    ]
    tbl_data = [
        ["Preset", "Rank (r)", "Alpha", "Dropout", "Learning Rate", "Est. VRAM"],
        ["smoke-1.5b", "8", "16", "0.05", "2e-4", "4.8 GB"],
        ["daily-7b", "16", "32", "0.05", "1e-4", "9.6 GB"],
        ["deep-14b", "32", "64", "0.10", "5e-5", "19.5 GB"],
        ["full-35b", "32", "64", "0.05", "3e-5", "42.0 GB"],
    ]
    tbl = Table(tbl_data, colWidths=[1.2 * inch, 0.9 * inch, 0.8 * inch, 0.9 * inch, 1.2 * inch, 1.1 * inch])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f3ea")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.75, colors.grey),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("PADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([
        tbl,
        Spacer(1, 12),
        Paragraph("4. Evaluation Gate Checklist", st["h2"]),
        Paragraph(
            "Never promote a new LoRA checkpoint automatically without running a held-out validation pass. Check three criteria before merging: held-out perplexity must not regress by more than 2 percent, format-compliance rate must stay above 98 percent, and refusal-drift on benign technical prompts must remain zero.",
            st["body"],
        ),
    ])
    doc.build(story)
    return path


def build_pdf_3():
    """linux_diag_guide.pdf: diagnostic flow + borderless/horizontal-rule CLI flags table."""
    st = styles()
    path = os.path.join(OUT_DIR, "linux_diag_guide.pdf")
    doc = SimpleDocTemplate(path, pagesize=letter, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.8 * inch, bottomMargin=0.8 * inch)
    story = [
        Paragraph("Linux Service Diagnostics Guide", st["title"]),
        Paragraph(
            "A repeatable triage playbook for diagnosing degraded background services on headless Linux nodes without disrupting healthy workloads.",
            st["body"],
        ),
        Paragraph("1. Triage Order: CPU, Memory, Disk, Network", st["h2"]),
        Paragraph(
            "Follow the USE method (Utilization, Saturation, Errors) in fixed order so root causes are not masked by secondary symptoms:",
            st["body"],
        ),
        Paragraph("1. CPU: check 1-minute load average against logical core count and inspect run-queue wait with vmstat 1.", st["bullet"]),
        Paragraph("2. Memory: inspect MemAvailable rather than MemFree, and check dmesg for OOM killer events.", st["bullet"]),
        Paragraph("3. Disk: verify filesystem usage with df -h and I/O wait latency with iostat -xz 1.", st["bullet"]),
        Paragraph("4. Network: confirm interface carrier and drop counters on eth0 using ip -s link show eth0.", st["bullet"]),
        Paragraph("2. Systemd Unit Health Checks", st["h2"]),
        Paragraph(
            "When a user-level daemon fails to restart or stalls on startup, inspect unit state and recent journal lines before editing any unit file:",
            st["body"],
        ),
        Preformatted(
            "systemctl --user status example-worker.service --no-pager\n"
            "journalctl --user -u example-worker.service -n 50 --no-pager",
            st["code"],
        ),
        PageBreak(),
        Paragraph("3. Essential CLI Flags Reference", st["h2"]),
        Paragraph(
            "The table below uses horizontal rules only (no vertical borders) to list high-signal diagnostic commands and their primary purpose.",
            st["body"],
        ),
    ]
    tbl_data = [
        ["Command", "Key Flags", "Metric Captured", "Overhead"],
        ["vmstat", "1 5", "Run queue, swap, CPU steal", "Very low"],
        ["iostat", "-xz 1", "Device await and queue depth", "Low"],
        ["journalctl", "-u UNIT -p err", "Error-level unit logs only", "Low"],
        ["ss", "-tulnp", "Listening TCP/UDP sockets", "Very low"],
        ["perf stat", "-d COMMAND", "IPC, cache misses, branches", "Medium"],
    ]
    tbl = Table(tbl_data, colWidths=[1.1 * inch, 1.3 * inch, 2.7 * inch, 1.0 * inch])
    tbl.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("LINEABOVE", (0, 0), (-1, 0), 1.2, colors.black),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
        ("LINEBELOW", (0, -1), (-1, -1), 1.2, colors.black),
        ("PADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([
        tbl,
        Spacer(1, 12),
        Paragraph("4. Safe Rollback Rule", st["h2"]),
        Paragraph(
            "Always snapshot the previous working unit file and verify syntax with systemd-analyze verify before running daemon-reload. If a service enters a restart loop exceeding five restarts in 60 seconds, pause the timer instead of forcing repeated restarts.",
            st["body"],
        ),
    ])
    doc.build(story)
    return path


def write_ground_truth():
    gt = {
        "version": "1.0",
        "description": "Synthetic technical PDF ground truth for objective structure preservation and factual answerability scoring.",
        "pdfs": {
            "blood_wasm_notes.pdf": {
                "source_type": "software_dev",
                "pages": 2,
                "headings": [
                    "Blood WebAssembly Target Notes",
                    "1. Memory Model and Linear Heap",
                    "2. Effect Handlers and Host Imports",
                    "3. Target Feature Comparison",
                    "4. Minimal Build Example",
                ],
                "ruled_table_cells": [
                    "wasm32-mvp", "64 KiB", "None", "4 GiB", "O2",
                    "wasm32-simd", "128-bit",
                    "wasm32-wasi", "O3",
                    "native-x86_64", "4 KiB", "256-bit", "128 TiB",
                ],
                "borderless_table_cells": [],
                "code_tokens": [
                    "effect Console",
                    "write_line",
                    "wasm32-unknown-unknown",
                    "--strip-debug",
                    "wasm-validate",
                    "--reproducible-paths",
                ],
                "key_facts": [
                    "Each WebAssembly memory page is fixed at 64 KiB",
                    "Maximum addressable linear heap in wasm32 mode is 4 GiB (65536 pages)",
                    "Generational handles pack a 32-bit slot index and 32-bit generation tag into 64 bits",
                    "native-x86_64 uses 4 KiB pages and 256-bit SIMD width",
                ],
            },
            "gpu_lora_cookbook.pdf": {
                "source_type": "model_training",
                "pages": 2,
                "headings": [
                    "QLoRA Fine-Tuning Cookbook",
                    "1. Rank and Alpha Scaling",
                    "2. Memory Budgeting for 4-Bit QLoRA",
                    "3. Recommended Hyperparameter Presets",
                    "4. Evaluation Gate Checklist",
                ],
                "ruled_table_cells": [
                    "smoke-1.5b", "8", "16", "0.05", "2e-4", "4.8 GB",
                    "daily-7b", "32", "1e-4", "9.6 GB",
                    "deep-14b", "64", "0.10", "5e-5", "19.5 GB",
                    "full-35b", "3e-5", "42.0 GB",
                ],
                "borderless_table_cells": [],
                "code_tokens": [
                    "DeltaW = (alpha / r) * B * A",
                    "LR_eff = LR_base * sqrt(batch_size / 32)",
                    "paged_adamw_8bit",
                    "max_seq_len",
                ],
                "key_facts": [
                    "DeltaW scales by alpha divided by r",
                    "NF4 quantization uses roughly 0.55 bytes per parameter",
                    "daily-7b preset uses rank 16, alpha 32, learning rate 1e-4, and estimated 9.6 GB VRAM",
                    "Held-out perplexity must not regress by more than 2 percent and format compliance must stay above 98 percent",
                ],
            },
            "linux_diag_guide.pdf": {
                "source_type": "homelab_ops",
                "pages": 2,
                "headings": [
                    "Linux Service Diagnostics Guide",
                    "1. Triage Order: CPU, Memory, Disk, Network",
                    "2. Systemd Unit Health Checks",
                    "3. Essential CLI Flags Reference",
                    "4. Safe Rollback Rule",
                ],
                "ruled_table_cells": [],
                "borderless_table_cells": [
                    "vmstat", "1 5", "Run queue, swap, CPU steal", "Very low",
                    "iostat", "-xz 1", "Device await and queue depth", "Low",
                    "journalctl", "-u UNIT -p err", "Error-level unit logs only",
                    "ss", "-tulnp", "Listening TCP/UDP sockets",
                    "perf stat", "-d COMMAND", "IPC, cache misses, branches", "Medium",
                ],
                "code_tokens": [
                    "systemctl --user status example-worker.service --no-pager",
                    "journalctl --user -u example-worker.service -n 50 --no-pager",
                    "systemd-analyze verify",
                ],
                "key_facts": [
                    "Follow the USE method (Utilization, Saturation, Errors) in order: CPU, Memory, Disk, Network",
                    "Inspect MemAvailable rather than MemFree",
                    "iostat -xz 1 measures device await and queue depth",
                    "Verify unit file syntax with systemd-analyze verify before daemon-reload",
                ],
            },
        },
    }
    gt_path = os.path.join(OUT_DIR, "ground_truth.json")
    with open(gt_path, "w", encoding="utf-8") as f:
        json.dump(gt, f, indent=2)
    return gt_path


if __name__ == "__main__":
    p1 = build_pdf_1()
    p2 = build_pdf_2()
    p3 = build_pdf_3()
    gt = write_ground_truth()
    for p in (p1, p2, p3, gt):
        print(f"Wrote {p} ({os.path.getsize(p)} bytes)")
