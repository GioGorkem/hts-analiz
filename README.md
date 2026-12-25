# HTS Analiz — Open-Source Telecommunications CDR / HTS Forensic Analysis Toolkit

[![CI](https://github.com/GioGorkem/hts-analiz/actions/workflows/ci.yml/badge.svg)](https://github.com/GioGorkem/hts-analiz/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/GioGorkem/hts-analiz)](https://github.com/GioGorkem/hts-analiz/releases)

**HTS Analiz** is a high-performance, local-first desktop and CLI forensic toolkit built in Python for analyzing Turkish telecom **HTS (Historical Traffic Search) / Call Detail Record (CDR)** exports (`BAZ` / `KBAZ`), generating multi-million-row structured Excel reports, offline directed communication network graphs, Google Earth Pro `.kmz` spatiotemporal maps, civil registry PDF cross-references, and privacy-preserving address-to-cell-tower correlation.

> **[Türkçe Özet için aşağıya kaydırın / Scroll down for Turkish Summary](#türkçe-özet)**

---

## Why HTS Analiz?

Telecommunications forensic analysis in real-world investigations often involves hundreds of target numbers, years of records, millions of rows, and malformed automated exports from operator/judicial portals:

1. **Corrupt / "Repair Required" Excel Exports:** Portal exports frequently ship truncated ZIP archives (missing EOCD headers causing `BadZipFile: File is not a zip file`), OLE2 `.xls` files disguised as `.xlsx`, or HTML/XML tables. Practitioners cannot modify original evidence files.
2. **Scale & 32-Bit Excel Crashes:** Standard DOM-based Excel writers (`openpyxl` write mode) consume gigabytes of RAM and crash when tables exceed Excel's `1,048,576`-row sheet ceiling.
3. **Forensic Attribution Pitfalls (CMK 135):** Mixing `BAZ` (target subscriber's own tower/IMEI) with `KBAZ` (counterparty's tower/IMEI) or call-forwarding (`Arandı Yönlendirme`) rows can falsely attribute a third party's physical location or device to a subject.
4. **Offline Privacy Requirements:** Sensitive investigative data must stay strictly on the local workstation—never uploaded to third-party cloud dashboards.

**HTS Analiz** solves all four problems in a clean, modular, locally executed Python package (`hts_core`) with both a Tkinter GUI and a full CLI.

---

## Key Technical Highlights

### 1. 7-Layer Read-Only In-Memory File Recovery (`hts_core/resilient_reader.py`)
- Opens every input strictly in read-only binary mode (`open(path, "rb")`)—**zero bytes are ever written to original evidence files** (verified via SHA-256 + `mtime` invariance tests).
- Inspects magic bytes instead of trusting file extensions:
  1. Streaming C-expat XML `.xlsx` reader (immune to broken `<dimension ref="A1"/>` tags),
  2. Leading/trailing junk-byte boundary trimmer (`io.BytesIO`),
  3. **In-memory ZIP local-header (`PK\x03\x04`) + raw `zlib` (`-15`) deflate salvager** with truncated-XML `<row>` recovery (mirrors Excel's "Repair" completely in RAM),
  4. In-memory `openpyxl` fallback,
  5. Disguised `OLE2` `.xls` (`xlrd`) + `EncryptedPackage` detection,
  6. HTML / MHTML `<table>` streaming parser,
  7. Excel 2003 `SpreadsheetML` XML, CSV/TSV, and misnamed PDF fallback.
- **Per-file error isolation:** A single corrupt or `0`-byte file in a large batch never aborts analysis; it is clearly surfaced at the top of `1_ABONE_BILDIRIM`.

### 2. Zero-Dependency Streaming OOXML Engine (`hts_core/fast_xlsx.py`)
- Custom streaming `.xlsx` generator built solely on Python's standard library (`zipfile`), sustaining **< 40 MB RAM** while writing millions of formatted cells.
- Emits **true numeric Excel Date (`dd.mm.yyyy`, `numFmtId=164`) and Time (`hh:mm:ss`, `numFmtId=165`) cells** with zero rounding drift, native `AutoFilter`, frozen header panes (`A4`), zebra striping, and alert highlighting.
- **Automatic Overflow Protection:** Splits any sheet exceeding `1,000,000` rows into `_1`, `_2`, `_3` sheets, and automatically rolls multi-million-row detail dumps (`> 1,500,000` total rows) into companion `_EK1_...xlsx` workbook volumes to prevent 32-bit Excel out-of-memory crashes.

### 3. $O(N)$ Spatial-Temporal Grid Co-Location Engine (`hts_core/analyzer.py`, `hts_core/geo_utils.py`)
- Replaces naive $O(T^2)$ pairwise target comparisons with a single chronological sweep combined with a dynamic 3×3 geographic grid index and clamped Haversine distance (`haversine_meters`).
- Collapses redundant GPRS burst pings within the configured time window while preserving exact raw CDR counts (100% Excel Pivot parity) for contact and tower frequency tables.
- Masks VoWiFi `IPv4:Port` strings so IP addresses are never mistaken for GPS coordinates, and supports decimal comma/dot and DMS (`39°55'14.9"N 32°51'14.8"E`) formats.

### 4. Interactive Visualizations & Cross-Reference Modules
- **100% Offline Directed Contact Network (`hts_core/network_exporter.py`):** Self-contained `.html` SVG graph with dynamic Top-N slider, curved incoming/outgoing weighted arrows, bridge/relative/target color coding, service/short-code & forwarding filters, drag-and-drop layout, and high-DPI PNG / vector SVG export.
- **Google Earth Pro `.kmz` + Interactive `.html` Map (`hts_core/kmz_exporter.py`):** Per-target toggleable color-coded folders, frequency-scaled pins, co-location polylines + geodesic radius rings, `<TimeStamp>` timeline slider, address-to-nearest-tower distance vectors, and satellite/street HTML map.
- **Civil Registry PDF Cross-Analysis (`hts_core/nufus_parser.py`):** Read-only PyMuPDF parser with official 10th/11th-digit Turkish National ID checksum verification, family relation extraction, unknown phone discovery, relative shared-IMEI detection, and scanned-PDF warning.
- **2-Layer Address ↔ Cell-Tower Correlation (`hts_core/tr_gazetteer.py`, `hts_core/address_analyzer.py`):**
  - *Layer 1 (100% Offline):* Embedded 81-province / 973-district gazetteer with Turkish/ASCII folding and NVİ door-district deconcatenation—avoids the common registry (`kütük`) vs. actual residence trap.
  - *Layer 2 (Opt-In Zero-PII Geocoding):* Parses manual coordinates & Google Maps URLs (`@lat,lon`, `!3d!4d`, DMS) and offers opt-in OpenStreetMap Nominatim lookup that strictly strips all names, national IDs, and phone numbers before sending any address query.

---

## Architecture

```mermaid
flowchart TD
    IN["Input Files (.xlsx / .xls / .pdf)\nStrict Read-Only ('rb')"] --> RR["hts_core/resilient_reader.py\n7-Layer In-Memory Recovery & Magic-Byte Detection"]
    NPDF["Civil Registry PDF (.pdf)"] --> NP["hts_core/nufus_parser.py\nTC Checksum + Relations + Residence"]
    RR --> PR["hts_core/parser.py\nParallel Parsing + Per-File Error Isolation"]
    PR --> AN["hts_core/analyzer.py\n12 Core Modules + O(N) Spatial-Temporal Grid + Cross-Analysis"]
    NP --> AN
    AN --> AD["hts_core/address_analyzer.py & tr_gazetteer.py\n81-Province/973-District Offline Match + Zero-PII Geocoding"]
    AD --> EX["hts_core/exporter.py & fast_xlsx.py\nStreaming OOXML (1M Sheet / 1.5M Volume Splitter)"]
    AD --> NW["hts_core/network_exporter.py\n100% Offline Directed Contact Graph (.html)"]
    AD --> KM["hts_core/kmz_exporter.py\nGoogle Earth Pro (.kmz) + Satellite/Street Map (.html)"]
```

---

## Generated Excel Report Structure (Up to 14 Selectable Sheets)

| # | Sheet Name | Description |
|---|---|---|
| **1** | `1_ABONE_BILDIRIM` | Target subscriber overview, `İLETİŞİM VAR / YOK` status (including 0-record files), file roles, record counts, query period, and per-file error alerts. |
| **2** | `2_ORTAK_BAZ_SAYDIRILMIS` | Target-pair co-location summary (total meetings, distinct days, 0 m same-tower hits, minimum distance, top 3 shared towers). |
| **3** | `3_ORTAK_BAZ_DETAY` | Chronological target-only co-location matches (`<= X min`, `<= Y m`) with split `Enlem`/`Boylam` and `Date`/`Time` columns. |
| **4** | `4_KENDI_ARALARINDA_SAYD` | Inter-target communication frequency summary (ranked per target, descending). |
| **5** | `5_KENDI_ARALARINDA_DETAY` | Detailed inter-target call/SMS log with caller→callee direction, both IMEIs, towers, coordinates, and Haversine distance. |
| **6** | `6_TUM_IRTIBAT_SAYDIRILMIS` | All contacted numbers ranked descending (100% Excel Pivot parity, with `Numara Türü` filter column). |
| **7** | `7_TUM_IRTIBAT_DETAY` | Unified chronological detail dump (GSM + SMS + Fixed + STH + GPRS/WAP) with automatic `_1`/`_2` & `_EK1_` splitting. |
| **8** | `8_BAGLANILAN_BAZLAR` | Most frequently connected cell towers per target (Total, GSM, GPRS breakdown, CMK 135 compliant). |
| **9** | `9_HEDEFLER_ORTAK_IMEI` | 14-digit IMEIs shared across 2+ target numbers. |
| **10** | `10_BAZ_KBAZ_ORTAK_IMEI` | 14-digit IMEIs shared between target (`BAZ`) and counterparty (`KBAZ`) records. |
| **11** | `11_HEDEF_IMEILERI` | Complete inventory of 14-digit IMEIs used by each target with GSM/GPRS counts and date spans. |
| **12** | `12_ORTAK_IRTIBATLAR` | Bridge third-party numbers communicating with 2+ distinct targets. |
| **13** | `13_NUFUS_AKRABA_ANALIZ` | Civil registry PDF × HTS cross-analysis (unknown lines, contact status, relative shared IMEI, bridge contact). |
| **14** | `14_ADRES_BAZ_UYUMU` | Registered/manual address vs. cell-tower province/district/neighborhood (%) match & distance analysis. |

---

## Verified Performance Benchmarks

Measured on a standard Windows desktop (Python 3.13) with synthetic & stress-test workloads:

| Benchmark Workload | Runtime | Notes |
|---|---|---|
| **134 Targets** (`294,800` records, `146,300` co-locations + Excel + HTML + KMZ) | **10.80 s** | $O(N)$ Spatial-Temporal Grid + streaming writer |
| **1,050,000 Rows** streaming `.xlsx` write (true Date/Time styles + `_1`/`_2` auto-split) | **12.63 s** | `< 40 MB` peak writer memory |
| **11 Corrupt / Disguised File Formats** (missing EOCD, 85 KB junk tail, HTML, XML 2003, CSV, etc.) | **100% pass** | `0` bytes mutated on source files (SHA-256 verified) |

---

## Quickstart

### Option 1: Prebuilt Windows Executable (No Python Required)
Download `HTS_Analiz.exe` (and future small `.htspatch` hot-updates) from the **[GitHub Releases](https://github.com/GioGorkem/hts-analiz/releases)** page.

### Option 2: Run from Source (Python 3.11+)
```bash
git clone https://github.com/GioGorkem/hts-analiz.git
cd hts-analiz
pip install -r requirements.txt

# Launch Desktop GUI
python main.py

# Or run headless CLI
python main.py --cli --files path/to/file1_BAZ.xlsx path/to/file2_BAZ.xlsx --output report.xlsx
```

#### Common CLI Flags
```text
--cli                    Run without GUI
--files [PATHS ...]      Input .xlsx / .xls / .pdf files
--output PATH            Output .xlsx report path
--minutes FLOAT          Co-location time tolerance in minutes (default: 5.0)
--distance FLOAT         Co-location radius in meters (default: 500.0)
--no-gprs                Exclude GPRS/Internet pings from co-location matching
--no-all-detail          Skip sheet 7_TUM_IRTIBAT_DETAY
--nufus-pdf [PATHS ...]  Civil registry PDF file(s) for cross-analysis
--no-network-html        Skip offline contact network HTML generation
--no-kmz                 Skip Google Earth .kmz and HTML map generation
--network-top-n INT      Default Top-N contacts in network graph (default: 20)
--kmz-top-n INT          Default Top-N towers per target in KMZ (0=All, default: 20)
```

### Building Standalone Executable & Hot-Patch Packages
```bash
# Build cumulative ~130 KB hot-update package (.htspatch)
python build_tools.py --patch

# Build standalone portable Windows binary (dist/HTS_Analiz.exe)
pip install pyinstaller
python build_tools.py --exe
```

### Running the Synthetic Test Suite
All repository tests run on **100% synthetic data** (no real personal records):
```bash
python -m unittest discover -s tests -v
```

---

## Roadmap

Development is focused on making **HTS Analiz** a transparent, auditable alternative to closed-source forensic tools, with particular emphasis on geospatial accuracy and reusable Python building blocks:

- [ ] **Directional Cell-Tower Sector & Azimuth Coverage Cones:** Model directional antenna azimuths, beamwidths, and cell types (macro/micro/indoor) instead of circular radius rings in both `.kmz` and interactive `.html` maps.
- [ ] **Synchronized Multi-Target Route Playback & Convoy Detection:** Chronological movement animation (`<gx:Track>` in Google Earth + timeline scrubber in Leaflet), inter-city transition logs, convoy/co-travel detection across correlated tower sequences, and impossible-travel / tower ping-pong / communication blackout anomaly alerts.
- [ ] **Incident-Scene Geofence Analysis:** Pre-event, during-event, and post-event spatial queries around custom polygons or coordinates to identify devices entering/exiting a target area.
- [ ] **Auditable Probable-User Correlation & Court-Ready Export:** Transparent, mathematically documented scoring across shared IMEIs, synchronized movement, and contact overlaps, plus direct PDF, DOCX, and UYAP (`.udf`) report generation with embedded maps and tables.
- [ ] **Standalone PyPI Extraction & International CDR Adapters:** Publish `fast_xlsx` (stdlib streaming OOXML writer) and `resilient_reader` (read-only malformed spreadsheet/ZIP salvager) as standalone PyPI packages with property-based fuzz tests, and add configurable schema profiles beyond Turkish BTK exports.

See open [GitHub Issues](https://github.com/GioGorkem/hts-analiz/issues) for technical specs and progress.

---

## Privacy, Evidence Integrity & Legal Notice

- **Zero Personal Data in Repository:** This repository contains **only source code, documentation, and synthetic unit tests**. No real CDR/HTS datasets, phone numbers, national IDs, or case reports are ever stored or tracked here.
- **Forensic Immutability:** Input files are never modified on disk.
- **Intended Use:** This software is designed as a general-purpose analytical tool for authorized digital forensics experts, legal professionals, and researchers processing lawful telecommunications records. Users are solely responsible for complying with applicable data protection and procedural laws (e.g., KVKK / GDPR / CMK 135).

---

## Türkçe Özet

**HTS Analiz**, BTK / operatör kaynaklı HTS (Baz / Karşı Baz) kayıtlarını yerel bilgisayarda tamamen çevrimdışı ve delil bütünlüğünü koruyarak analiz eden açık kaynaklı bir Python masaüstü ve komut satırı aracıdır.

- **Salt-Okunur Bellek-İçi Kurtarma (`resilient_reader.py`):** İlk açılışta *"Excel Onarın"* / `File is not a zip file` hatası veren bozuk ZIP, `.xlsx` uzantılı `.xls`, HTML, XML 2003 ve CSV dosyalarını orijinal dosyaya tek bir bayt bile yazmadan RAM'de kurtarır.
- **Milyonluk Veri ve Otomatik Bölme (`fast_xlsx.py`):** `< 40 MB` RAM ile gerçek Excel Tarih/Saat (`dd.mm.yyyy` / `hh:mm:ss`) hücreleri yazar; `1.000.000` satırda `_1/_2` sekme, `1.500.000` satırda `_EK1_` ek dosya böler.
- **$O(N)$ Ortak Baz Motoru:** 134+ hedef numarada saatler süren ikili karşılaştırmalar yerine coğrafi ızgara + kayar pencere ile saniyeler içinde sonuç üretir.
- **Görselleştirme & Çapraz Sorgu:** `%100` çevrimdışı ok işaretli **İrtibat Ağı Şeması (`.html`)**, **Google Earth Pro (`.kmz`)** + uydu haritası (`.html`), metin tabanlı **PDF Nüfus Kayıt Örneği** çapraz analizi ve **81 İl / 973 İlçe** sözlüklü, CMK 135 sıfır-kimlik korumalı **Adres ↔ Baz Uyumu** analizi sunar.
- **Sıcak Güncelleme (`.htspatch`):** Taşınabilir `HTS_Analiz.exe` üzerinde yeniden kurulum gerektirmeden küçük boyutlu `.htspatch` paketleriyle güncellenebilir.

---

## License

Released under the [MIT License](LICENSE).
