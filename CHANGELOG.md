# Changelog

All notable changes to **HTS Analiz** are documented in this file.

## [3.1.0] - 2026-12-26

### Added
- **7-Layer Read-Only In-Memory File Recovery (`hts_core/resilient_reader.py`):** Resolves `BadZipFile: File is not a zip file` / Excel "Repair" errors strictly in RAM (`open(..., "rb")`) without modifying original evidence files. Handles missing/truncated ZIP Central Directory headers via `PK\x03\x04` local header + raw `zlib` deflate salvage, trailing/leading junk bytes, disguised OLE2 `.xls` (plus encrypted file detection), HTML/MHTML tables, SpreadsheetML XML 2003, CSV/TSV, and misnamed PDFs.
- **Per-File Batch Error Isolation:** Corrupt or 0-byte files in multi-file batches no longer abort analysis and are surfaced at the top of `1_ABONE_BILDIRIM`.
- **True Excel Date & Time Columns (`hts_core/fast_xlsx.py`, `hts_core/exporter.py`):** Split all date-time fields across summary and detail sheets into native numeric Excel Date (`dd.mm.yyyy`, `numFmtId=164`) and Time (`hh:mm:ss`, `numFmtId=165`) columns with zero second drift.
- **Split Coordinates & Standardized Numeric Durations:** Separated `Enlem` (Latitude) and `Boylam` (Longitude) into numeric columns across location sheets; standardized all duration columns to numeric `Süre (sn)` / `Toplam Süre (sn)`.
- **100% Offline Directed Contact Network (`hts_core/network_exporter.py`):** Interactive self-contained `.html` SVG graph with dynamic Top-N slider, curved incoming/outgoing weighted arrows, bridge/relative/target highlighting, service & forwarding filters, and high-resolution PNG / vector SVG export.
- **Google Earth Pro `.kmz` & Interactive Map (`hts_core/kmz_exporter.py`):** Per-target color-coded folders, frequency-scaled pins, co-location polylines + geodesic radius rings, `<TimeStamp>` timeline slider, address-to-nearest-tower distance lines, and Leaflet satellite/street HTML map.
- **Civil Registry PDF Cross-Analysis (`hts_core/nufus_parser.py`):** Text-based e-Devlet/NVİ/MERNİS/UYAP PDF reader with 10th/11th-digit Turkish ID checksum validation, `13_NUFUS_AKRABA_ANALIZ` sheet (unknown lines, contact status, relative shared IMEI, bridge links), and scanned-PDF detection.
- **2-Layer Address ↔ Cell-Tower Correlation (`hts_core/tr_gazetteer.py`, `hts_core/address_analyzer.py`):** Embedded 81-province / 973-district gazetteer solving registry (`kütük`) vs. residence confusion, Google Maps URL/DMS coordinate parser, opt-in zero-PII Nominatim geocoding, and `14_ADRES_BAZ_UYUMU` sheet.
- **Open-Source Packaging & CI:** Added synthetic unit test suite (`tests/test_hts_core.py`), GitHub Actions multi-OS CI, MIT license, security policy, and contributor guidelines.

### Changed
- Aligned `4_KENDI_ARALARINDA_SAYD` (`target -> total_contacts desc`) and `5_KENDI_ARALARINDA_DETAY` (`target -> datetime asc`) sort orders; enabled all 12 core module checkboxes by default on GUI startup.

---

## [3.0.0] - 2026-12-04

### Added
- **Streaming OOXML Excel Writer (`hts_core/fast_xlsx.py`):** Zero-dependency `zipfile`-based writer using `< 40 MB` RAM with automatic `_1`, `_2` sheet splitting at `1,000,000` rows and companion `_EK1_...xlsx` volume splitting at `1,500,000` rows.
- **$O(N)$ Spatial-Temporal Grid Co-Location Engine:** Replaced $O(T^2)$ pairwise target sorting with single-sweep temporal windowing + 3×3 spatial grid indexing, reducing 134-target multi-year workloads from hours to seconds.
- **12 Selectable Checkbox Analysis Modules:** Added `1_ABONE_BILDIRIM` (`İLETİŞİM VAR / YOK` including 0-record files), `2_ORTAK_BAZ_SAYDIRILMIS`, `4_KENDI_ARALARINDA_SAYD`, `7_TUM_IRTIBAT_DETAY` (GPRS included), split `9_HEDEFLER_ORTAK_IMEI` and `10_BAZ_KBAZ_ORTAK_IMEI`, and `12_ORTAK_IRTIBATLAR`.
- **GUI Enhancements:** Added 3×4 module selector with quick presets, live elapsed timer, responsive cancellation, and `sys.intern` string deduplication during parallel parsing.

### Fixed
- Resolved missing early-exit `break` in inter-target call matching that caused severe slowdowns on 100+ target datasets.

---

## [2.1.0] - 2026-12-01

### Added
- `4_BAGLANILAN_BAZLAR` sheet ranking each target's connected cell towers (Total / GSM / GPRS breakdown, excluding placeholders and VoWiFi IPs).
- Multi-sheet Pivot leakage guard (`SHEET_BREAK_SENTINEL`), headerless `SIRA NO` table detection, and duplicate input file deduplication.

### Fixed
- Removed intra-file handover/CSFB row deletion so contact counts match raw BTK / Excel Pivot tables with 0 discrepancy.
- Split multi-number `Arandı Yönlendirme` cells into distinct forwarding pair labels instead of aggregating under switchboard numbers.
- Prevented call-forwarding caller tower/IMEI metadata from leaking into target co-location analysis and phone directory.

---

## [2.0.0] & [2.0.1] - 2026-11-25

### Added
- Target-only co-location analysis excluding third-party BAZ–KBAZ noise.
- Dedicated `HEDEF_IMEILERI` sheet separating target device inventories from shared IMEI matches (`v2.0.1`).
- `Numara Türü` classification filter column on contact rankings.

---

## [1.2.0] - 2026-11-25

### Added
- Streaming XML `.xlsx` parser reducing 164k-row runtime from ~54 s to ~20 s.
- Turkish double-encoding (`fix_mojibake`) cleanup, VoWiFi IPv4 coordinate masking, GPRS burst collapsing, answered (`>0 s`) vs. unanswered (`0 s`) call split, and single-table `AutoFilter` + `Freeze Panes` formatting.
- Removed automatic startup folder scanning from GUI.

---

## [1.0.0] & [1.1.0] - 2026-11-14

### Added
- Initial release of desktop Tkinter GUI, CLI runner (`main.py`), core forensic modules (`hts_core/`), PyInstaller build pipeline (`build_tools.py`), and `.htspatch` cumulative hot-update system.
- Forensic hardening pass (`BUG-01`..`BUG-14`): Windows CP1254 console safety, strict CMK 135 BAZ/KBAZ ownership separation, Zip-Slip validation in `.htspatch`, Haversine domain clamping, dynamic bounding box, DMS coordinate parsing, float/scientific phone normalization, corrupt `<dimension>` protection, and `@dataclass(slots=True)` optimization.
