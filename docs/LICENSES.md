# Dependency licenses

License metadata was read from the installed package metadata of the verified Workflow A virtualenv (Python 3.12).

## Direct dependencies (requirements.txt)

| Package | Version | License |
|---|---|---|
| docling | 2.159.2 | MIT |
| synthetic-data-kit | 0.0.5 | MIT |
| torch (CPU wheel) | 2.16.0+cpu | BSD-3-Clause / Apache-2.0 |
| torchvision (CPU wheel) | 0.29.2+cpu | BSD-3-Clause |
| PyYAML | 6.0.5 | MIT |

Docling pulls in docling-core 2.110.0, docling-ibm-models 4.0.6, docling-parse 7.29.1, and docling-slim 2.159.2, all MIT. Docling layout and table-structure model weights are Apache-2.0 / MIT per the Docling model cards.

Excluded on purpose: `pymupdf` and `pymupdf4llm` (AGPL-3.0).

## Resolved environment (requirements.lock.txt)

Every resolved package is under MIT, BSD, Apache-2.0, ISC, PSF/PSFL, Unlicense, Zlib, BSL-1.0, MIT-CMU, or similar permissive terms, with these notes:

- **certifi 2026.11.20** is MPL-2.0, and **tqdm 4.70.2** is MPL-2.0 AND MIT. Both are unmodified transitive dependencies (certifi via HTTP clients, tqdm via progress reporting). MPL-2.0 is file-level copyleft: it requires sharing modifications to the MPL-covered files themselves and has no network-use clause and no effect on this repository's MIT license. Evaluation: acceptable as unmodified dependencies; do not vendor or modify them.
- **regex** is Apache-2.0 AND CNRI-Python, **numpy** and **torch** bundle permissive components (0BSD, Zlib, CC0-1.0, ISC, LLVM-exception). All permissive.
- **pypdfium2** is BSD-3-Clause / Apache-2.0 (plus bundled dependency licenses reported by its metadata).

Optional, only to regenerate the example PDFs: reportlab 5.2.0 (BSD-3-Clause).
