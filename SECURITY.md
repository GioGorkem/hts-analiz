# Security & Privacy Policy

## Security Guarantees Built into HTS Analiz

Because HTS Analiz processes sensitive telecommunications and civil-registry files in local environments, the codebase enforces the following security invariants:

1. **Strict Read-Only Input Processing:** All input `.xlsx`, `.xls`, and `.pdf` files are opened strictly in read-only binary mode (`"rb"`). In-memory repair (`hts_core/resilient_reader.py`) never writes to or alters original evidence files.
2. **Local-First Execution & Zero-PII Opt-In Geocoding:** All parsing, analysis, Excel generation, offline contact network graphs, and offline province/district matching run 100% locally with zero network egress. The optional address-to-coordinate lookup (`geocode_address_privacy_safe` in `hts_core/address_analyzer.py`) runs **only** on explicit user click and strips personal names, national IDs, phone numbers, and 10–11 digit identifiers before issuing a cleaned street/district query.
3. **Zip-Slip Protection in Hot-Patches:** Both `main.py` and `hts_core/updater.py` validate every archive member path inside `.htspatch` packages against the target directory boundary before extraction, rejecting path-traversal attempts (`../`).
4. **Offline Self-Contained HTML Network Output:** Generated contact network graphs (`network_exporter.py`) embed zero external scripts, fonts, or trackers.

## Supported Versions

| Version | Supported |
|---|---|
| `3.1.x` | Yes |
| `< 3.1.0` | Please upgrade to `3.1.x` |

## Reporting a Vulnerability

If you discover a security vulnerability (e.g., archive extraction flaw, PII leakage in geocoding, parser DoS, or XSS in generated HTML/KML exports):

- **Do not** open a public issue containing exploit details or real personal data.
- Report it privately via GitHub's **Security Advisories** (*Security → Report a vulnerability*) on this repository (`GioGorkem/hts-analiz`).
- Include a minimal **synthetic** reproduction and affected module/version. We aim to acknowledge reports within 72 hours.
