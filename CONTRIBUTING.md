# Contributing to HTS Analiz

Thank you for your interest in contributing to **HTS Analiz**! Contributions—bug reports, performance improvements, parser edge cases, localization, and documentation—are very welcome.

## Critical Rule: Zero Real Data / Zero PII

**Never** upload, paste, or commit real telecommunications records (HTS/CDR `.xlsx`/`.xls`/`.pdf`), real phone numbers, Turkish National IDs (TCKN), IMEIs, real personal names, real home addresses, or case files in:
- Pull requests or commit history,
- Unit tests or test fixtures,
- GitHub Issues or discussion screenshots.

All bug reproductions and tests **must use 100% synthetic/anonymized data** (e.g., `5001112233`, `AHMET YILMAZ`, synthetic coordinates).

## Development Setup

```bash
git clone https://github.com/GioGorkem/hts-analiz.git
cd hts-analiz
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

## Running Tests

Before opening a pull request, ensure all synthetic tests pass and all modules compile cleanly:

```bash
python -m unittest discover -s tests -v
python -m compileall -q main.py build_tools.py hts_core
```

## Core Design Principles to Preserve

1. **Read-Only Evidence Handling:** Input files must strictly be opened read-only (`"rb"`). Never modify user input files on disk.
2. **CMK 135 Attribution Accuracy:** Never attribute counterparty (`KBAZ`) cell towers or IMEIs to a target subscriber, and keep `Arandı Yönlendirme` (forwarded call) metadata isolated from target location/device tables.
3. **Zero Extra Dependencies for Core Engines:** Keep `fast_xlsx.py`, `resilient_reader.py`, `network_exporter.py`, `kmz_exporter.py`, `tr_gazetteer.py`, and `address_analyzer.py` compatible with the standard library + existing bundled packages so `.htspatch` hot-updates remain lightweight and self-contained.
4. **Streaming Memory Discipline:** Large tables must remain memory-bounded and respect Excel's `1,048,576`-row sheet limit via `FastXlsxBook`.

## Submitting Changes

1. Fork the repository and create a feature branch (`git checkout -b feat/your-feature`).
2. Add synthetic unit tests covering your change in `tests/`.
3. Verify `python -m unittest discover -s tests -v` passes without warnings or regressions.
4. Open a Pull Request describing the motivation, technical approach, and verification steps.
