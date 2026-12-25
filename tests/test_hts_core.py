"""
100% Synthetic Unit & End-to-End Test Suite for HTS Analiz (v3.1.0).
Zero real personal data, phone numbers, IDs, or external files are used.
"""

import io
import hashlib
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, time

import openpyxl

from hts_core.address_analyzer import (
    analyze_addresses_vs_baz,
    build_progressive_geocode_queries,
    geocode_address_privacy_safe,
    parse_manual_coords_or_url,
    sanitize_address_for_geocoding,
)
from hts_core.analyzer import AnalysisConfig, run_full_analysis
from hts_core.exporter import export_to_excel
from hts_core.fast_xlsx import FastXlsxBook
from hts_core.geo_utils import (
    compute_bounding_box_degrees,
    extract_coordinates,
    haversine_meters,
)
from hts_core.kmz_exporter import export_kmz_and_html_map
from hts_core.models import AddressEntry, HtsRecord, ParsedHtsFile, SubscriberInfo
from hts_core.network_exporter import export_contact_network_html
from hts_core.nufus_parser import parse_nufus_pdf
from hts_core.parser import parse_baz_field, parse_hts_file
from hts_core.resilient_reader import (
    UnreadableFileError,
    open_rows_resilient_readonly,
)
from hts_core.tr_gazetteer import (
    deconcatenate_nvi_door_district,
    match_baz_address_levels,
    parse_turkish_address,
)
from hts_core.updater import apply_patch_file
from hts_core.utils import (
    clean_meta_text,
    extract_multi_phones,
    fix_mojibake,
    is_valid_tc,
    normalize_imei,
    normalize_phone,
    parse_duration_seconds,
    split_excel_dt,
    tr_ascii_fold,
    tr_upper,
)


def _make_valid_synthetic_tc(first_9: str) -> str:
    """Computes a mathematically valid synthetic 11-digit Turkish ID checksum."""
    d = [int(c) for c in first_9]
    d10 = ((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10
    d11 = (sum(d) + d10) % 10
    return f"{first_9}{d10}{d11}"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_synthetic_btk_xlsx(
    path: str,
    target_no: str,
    target_name: str,
    target_surname: str,
    target_tc: str,
    role: str = "BAZ",
    other_no: str = "5009998877",
    other_name: str = "MEHMET KAYA",
    other_tc: str = "",
    imei: str = "351111222233334",
    baz_text: str = "100001 - opr:Operator(ANK01L) - ANKARA CANKAYA KIZILAY , 39.920800- 32.854100",
    call_dt: str = "15.06.2025 14:30:10",
    address: str = "KIZILAY MAH. ATATURK BLV. NO: 10 CANKAYA / ANKARA",
) -> None:
    """Builds a minimal synthetic BTK-formatted .xlsx file on disk."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "HTS"
    ws.append(["T.C. BİLGİ TEKNOLOJİLERİ VE İLETİŞİM KURUMU"])
    ws.append(["Talep Eden Makam : ÖRNEK CUMHURİYET BAŞSAVCILIĞI"])
    ws.append([f"Sorgulanan Numara : {target_no}"])
    ws.append(["Sorgu Aralığı : 01.06.2025 00:00:00 - 30.06.2025 23:59:59"])
    ws.append([f"Tespit : {'BAZ' if role == 'BAZ' else 'KARŞI BAZ'}"])
    ws.append([])
    ws.append(["ABONE BİLGİLERİ"])
    ws.append([
        "SIRA NO", "NUMARA", "DURUM", "AD", "SOYAD", "ADRES",
        "DOĞUM TARİHİ", "DOĞUM YERİ", "İLÇE", "İL", "TC KİMLİK NO",
        "ANNE ADI", "BABA ADI", "OPERATÖR",
    ])
    ws.append([
        "1", target_no, "AKTİF", target_name, target_surname, address,
        "01.01.1990", "ANKARA", "MERKEZ", "BOLU", target_tc,
        "AYŞE", "ALİ", "TEST-OP",
    ])
    ws.append([])
    ws.append(["GSM GÖRÜŞME SORGU SONUÇLARI"])
    name_col = "İsim Soyisim (Diğer Numara)" if role == "BAZ" else "İsim Soyisim (Numara)"
    ws.append([
        "SIRA NO", "NUMARA", "TİP", "DİĞER NUMARA", "TARİH", "SÜRE",
        name_col, "TC KİMLİK NO", "IMEI", "BAZ (Numara)",
    ])
    if role == "BAZ":
        ws.append(["1", target_no, "Aradı", other_no, call_dt, "45 sn", other_name, other_tc, imei, baz_text])
        ws.append(["2", target_no, "Arandı", other_no, "15.06.2025 14:35:00", "0 sn", other_name, other_tc, imei, baz_text])
    else:
        ws.append(["1", other_no, "Aradı", target_no, call_dt, "45 sn", other_name, other_tc, imei, baz_text])
    wb.save(path)


class TestUtilsAndGeo(unittest.TestCase):
    def test_turkish_and_mojibake(self):
        self.assertEqual(tr_upper("istanbul ığdır"), "İSTANBUL IĞDIR")
        self.assertEqual(tr_ascii_fold("Çankaya / İstanbul / Şişli"), "CANKAYA / ISTANBUL / SISLI")
        # Double-encoded UTF-8 mojibake repair
        broken = "ÇANKAYA İSTANBUL".encode("utf-8").decode("latin1")
        self.assertEqual(fix_mojibake(broken), "ÇANKAYA İSTANBUL")

    def test_phone_imei_tc_and_duration(self):
        self.assertEqual(normalize_phone("5001234567.0"), "5001234567")
        self.assertEqual(normalize_phone("5.001234567E9"), "5001234567")
        self.assertEqual(normalize_phone("+90 (500) 123 45 67"), "5001234567")
        self.assertEqual(extract_multi_phones("5001112233\r5004445566"), ["5001112233", "5004445566"])
        self.assertEqual(normalize_imei("351111222233339"), "35111122223333")
        self.assertEqual(clean_meta_text("Kayıt Bulunamadı - Kayıt Bulunamadı"), "")

        valid_tc = _make_valid_synthetic_tc("100000001")
        self.assertTrue(is_valid_tc(valid_tc))
        self.assertFalse(is_valid_tc("10000000100"))
        self.assertFalse(is_valid_tc("01234567890"))

        self.assertEqual(parse_duration_seconds("04:40")[1], 280)
        self.assertEqual(parse_duration_seconds("1 saat 2 dk 5 sn")[1], 3725)

        d_val, t_val = split_excel_dt("15.06.2025 09:21:05")
        self.assertEqual(d_val, date(2025, 6, 15))
        self.assertEqual(t_val, time(9, 21, 5))

    def test_geo_utils_coords_vowifi_and_haversine(self):
        # Decimal & comma coordinates
        lat, lon, _ = extract_coordinates("ANK01L - ANKARA , 39,9208, 32,8541 (4G)")
        self.assertAlmostEqual(lat, 39.9208, places=4)
        self.assertAlmostEqual(lon, 32.8541, places=4)
        # DMS coordinates
        lat_d, lon_d, _ = extract_coordinates('SITE 39°55\'14.9"N 32°51\'14.8"E')
        self.assertAlmostEqual(lat_d, 39.9208, places=3)
        self.assertAlmostEqual(lon_d, 32.8541, places=3)
        # VoWiFi IPv4 masking must not be misread as GPS coordinates
        lat_ip, lon_ip, _ = extract_coordinates("VoWiFi 46.155.27.68:39071")
        self.assertIsNone(lat_ip)
        self.assertIsNone(lon_ip)
        # Antipodal clamp protection
        dist = haversine_meters(45.0, 45.0, -45.0, -135.0)
        self.assertGreater(dist, 20_000_000)
        dlat, dlon = compute_bounding_box_degrees(500.0, 39.9)
        self.assertGreater(dlat, 0.004)
        self.assertGreater(dlon, 0.005)


class TestResilientReaderAndImmutability(unittest.TestCase):
    def test_seven_layer_recovery_and_zero_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tc1 = _make_valid_synthetic_tc("200000001")
            valid_xlsx = os.path.join(tmp, "5001112233_BAZ.xlsx")
            _create_synthetic_btk_xlsx(valid_xlsx, "5001112233", "AHMET", "YILMAZ", tc1)
            with open(valid_xlsx, "rb") as fh:
                orig_bytes = fh.read()
            orig_hash = _sha256(valid_xlsx)

            # 1) Truncated ZIP (EOCD stripped -> simulates 'File is not a zip file')
            eocd_pos = orig_bytes.rfind(b"PK\x05\x06")
            self.assertGreater(eocd_pos, 0)
            no_eocd = os.path.join(tmp, "no_eocd.xlsx")
            with open(no_eocd, "wb") as f:
                f.write(orig_bytes[:eocd_pos])
            h_before = _sha256(no_eocd)
            pf_salvaged = parse_hts_file(no_eocd)
            self.assertEqual(pf_salvaged.load_error, "")
            self.assertEqual(len(pf_salvaged.records), 2)
            self.assertEqual(_sha256(no_eocd), h_before)

            # 2) Trailing 80 KB junk bytes
            junk_tail = os.path.join(tmp, "junk_tail.xlsx")
            with open(junk_tail, "wb") as f:
                f.write(orig_bytes + (b"\x00" * 81920))
            pf_tail = parse_hts_file(junk_tail)
            self.assertEqual(pf_tail.load_error, "")
            self.assertEqual(len(pf_tail.records), 2)

            # 3) HTML table disguised as .xlsx
            html_xls = os.path.join(tmp, "5001112233_html.xlsx")
            with open(html_xls, "w", encoding="utf-8") as f:
                f.write(
                    "<html><body><table>"
                    "<tr><td>Sorgulanan Numara : 5001112233</td></tr>"
                    "<tr><td>GSM GÖRÜŞME SORGU SONUÇLARI</td></tr>"
                    "<tr><th>SIRA NO</th><th>NUMARA</th><th>TİP</th><th>DİĞER NUMARA</th>"
                    "<th>TARİH</th><th>SÜRE</th><th>İsim Soyisim (Diğer Numara)</th>"
                    "<th>TC KİMLİK NO</th><th>IMEI</th><th>BAZ (Numara)</th></tr>"
                    "<tr><td>1</td><td>5001112233</td><td>Aradı</td><td>5004445566</td>"
                    "<td>15.06.2025 10:00:00</td><td>30 sn</td><td>VELİ DEMİR</td>"
                    "<td></td><td>351111222233334</td><td>ANK01L - ANKARA 39.9208, 32.8541</td></tr>"
                    "</table></body></html>"
                )
            pf_html = parse_hts_file(html_xls)
            self.assertEqual(pf_html.load_error, "")
            self.assertEqual(len(pf_html.records), 1)

            # 4) Excel 2003 SpreadsheetML XML disguised as .xlsx
            xml_xls = os.path.join(tmp, "5001112233_xml.xlsx")
            with open(xml_xls, "w", encoding="utf-8") as f:
                f.write(
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet">'
                    '<Worksheet Name="S1"><Table>'
                    '<Row><Cell><Data>Sorgulanan Numara : 5001112233</Data></Cell></Row>'
                    '<Row><Cell><Data>GSM GÖRÜŞME SORGU SONUÇLARI</Data></Cell></Row>'
                    '<Row><Cell><Data>SIRA NO</Data></Cell><Cell><Data>NUMARA</Data></Cell>'
                    '<Cell><Data>TİP</Data></Cell><Cell><Data>DİĞER NUMARA</Data></Cell>'
                    '<Cell><Data>TARİH</Data></Cell><Cell><Data>SÜRE</Data></Cell>'
                    '<Cell><Data>İsim Soyisim (Diğer Numara)</Data></Cell><Cell><Data>TC KİMLİK NO</Data></Cell>'
                    '<Cell><Data>IMEI</Data></Cell><Cell><Data>BAZ (Numara)</Data></Cell></Row>'
                    '<Row><Cell><Data>1</Data></Cell><Cell><Data>5001112233</Data></Cell>'
                    '<Cell><Data>Aradı</Data></Cell><Cell><Data>5004445566</Data></Cell>'
                    '<Cell><Data>15.06.2025 11:00:00</Data></Cell><Cell><Data>20 sn</Data></Cell>'
                    '<Cell><Data>VELİ DEMİR</Data></Cell><Cell><Data></Data></Cell>'
                    '<Cell><Data>351111222233334</Data></Cell><Cell><Data>ANK01L - ANKARA 39.9208, 32.8541</Data></Cell></Row>'
                    '</Table></Worksheet></Workbook>'
                )
            pf_xml = parse_hts_file(xml_xls)
            self.assertEqual(pf_xml.load_error, "")
            self.assertEqual(len(pf_xml.records), 1)

            # 5) 0-byte empty file must raise cleanly / isolate without crashing
            empty_f = os.path.join(tmp, "empty.xlsx")
            open(empty_f, "wb").close()
            with self.assertRaises(UnreadableFileError):
                open_rows_resilient_readonly(empty_f)
            pf_err = parse_hts_file(empty_f, isolate_errors=True)
            self.assertTrue(bool(pf_err.load_error))

            # Original valid file hash completely unchanged
            self.assertEqual(_sha256(valid_xlsx), orig_hash)


class TestFastXlsxAndSplitting(unittest.TestCase):
    def test_true_excel_date_time_and_sheet_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "stream_test.xlsx")
            book = FastXlsxBook(out_path)
            try:
                book.write_sheet(
                    "TEST_SHEET",
                    "SYNTHETIC TITLE",
                    ["Tarih", "Saat", "Sayi", "Metin"],
                    [
                        ((date(2025, 6, 15), time(9, 21, 5), 42, "OK"), "normal"),
                        ((date(2025, 12, 31), time(23, 59, 59), 100, "END"), "bold"),
                    ],
                    subtitle="Subtitle",
                )
            finally:
                book.close()

            wb = openpyxl.load_workbook(out_path)
            ws = wb["TEST_SHEET"]
            # Row 4 is first data row (rows 1=title, 2=subtitle, 3=header)
            c_date = ws["A4"]
            c_time = ws["B4"]
            self.assertEqual(c_date.number_format, "dd.mm.yyyy")
            self.assertEqual(c_time.number_format, "hh:mm:ss")
            self.assertEqual(c_date.value.date(), date(2025, 6, 15))
            self.assertEqual(c_time.value, time(9, 21, 5))
            self.assertEqual(ws["C4"].value, 42)
            wb.close()


class TestGazetteerAndZeroPiiGeocoding(unittest.TestCase):
    def test_gazetteer_and_door_deconcatenation(self):
        fixed = deconcatenate_nvi_door_district("KIZILAY MAH. İÇ KAPI NO: 1ÇANKAYA ANKARA")
        self.assertIn("1 ÇANKAYA", fixed)
        _, il, ilce, mah = parse_turkish_address(fixed)
        self.assertEqual(il, "ANKARA")
        self.assertEqual(ilce, "ÇANKAYA")
        self.assertEqual(mah, "KIZILAY")

        il_m, ilce_m, mah_m = match_baz_address_levels(
            "ANKARA CANKAYA KIZILAY MEYDANI",
            tr_ascii_fold(il),
            tr_ascii_fold(ilce),
            tr_ascii_fold(mah),
        )
        self.assertTrue(il_m)
        self.assertTrue(ilce_m)
        self.assertTrue(mah_m)

    def test_manual_coords_and_zero_pii_sanitizer(self):
        # Google Maps !3d!4d pin takes priority over @ viewport center
        lat, lon = parse_manual_coords_or_url(
            "https://www.google.com/maps/place/Test/@39.9000,32.8000,15z/data=!3m1!4b1!4m5!3m4!1s0x0:0x0!8m2!3d39.920812!4d32.854123"
        )
        self.assertAlmostEqual(lat, 39.920812, places=5)
        self.assertAlmostEqual(lon, 32.854123, places=5)

        fake_tc = _make_valid_synthetic_tc("300000001")
        raw = f"AHMET YILMAZ TC:{fake_tc} TEL:5001112233 KIZILAY MAH. ATATURK BLV. NO: 10 CANKAYA ANKARA"
        sanitized = sanitize_address_for_geocoding(
            raw,
            forbidden_names=["AHMET YILMAZ"],
            forbidden_ids=[fake_tc, "5001112233"],
        )
        self.assertNotIn("AHMET", sanitized.upper())
        self.assertNotIn("YILMAZ", sanitized.upper())
        self.assertNotIn(fake_tc, sanitized)
        self.assertNotIn("5001112233", sanitized)

        # Verify actual outbound HTTP request URL contains ZERO PII using a mock opener
        captured_urls = []

        class _MockResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _mock_opener(req, timeout=8.0):
            captured_urls.append(req.full_url)
            return _MockResp(b'[{"lat":"39.920800","lon":"32.854100","display_name":"Kizilay, Cankaya, Ankara"}]')

        res = geocode_address_privacy_safe(
            raw,
            forbidden_names=["AHMET YILMAZ"],
            forbidden_ids=[fake_tc, "5001112233"],
            opener=_mock_opener,
        )
        self.assertIsNotNone(res)
        self.assertTrue(len(captured_urls) >= 1)
        for u in captured_urls:
            self.assertNotIn("AHMET", u.upper())
            self.assertNotIn("YILMAZ", u.upper())
            self.assertNotIn(fake_tc, u)
            self.assertNotIn("5001112233", u)


class TestEndToEndSyntheticForensicPipeline(unittest.TestCase):
    def test_full_pipeline_excel_network_kmz_and_zipslip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tc_a = _make_valid_synthetic_tc("400000001")
            tc_b = _make_valid_synthetic_tc("400000002")
            shared_imei = "359999888877771"

            f_a = os.path.join(tmp, "5001112233_BAZ.xlsx")
            f_b = os.path.join(tmp, "5004445566_BAZ.xlsx")
            f_b_kbaz = os.path.join(tmp, "5004445566_KBAZ.xlsx")

            _create_synthetic_btk_xlsx(
                f_a, "5001112233", "AHMET", "YILMAZ", tc_a,
                role="BAZ", other_no="5004445566", other_name="VELİ DEMİR", other_tc=tc_b,
                imei=shared_imei,
                baz_text="100001 - opr:Operator(ANK01L) - ANKARA CANKAYA KIZILAY , 39.920800- 32.854100",
                call_dt="15.06.2025 14:30:10",
            )
            _create_synthetic_btk_xlsx(
                f_b, "5004445566", "VELİ", "DEMİR", tc_b,
                role="BAZ", other_no="5001112233", other_name="AHMET YILMAZ", other_tc=tc_a,
                imei=shared_imei,
                baz_text="100002 - opr:Operator(ANK02L) - ANKARA CANKAYA KIZILAY , 39.921200- 32.854500",
                call_dt="15.06.2025 14:31:00",
            )
            # Counterparty KBAZ with a 3rd-party IMEI that must NOT be misattributed to target
            _create_synthetic_btk_xlsx(
                f_b_kbaz, "5004445566", "VELİ", "DEMİR", tc_b,
                role="KBAZ", other_no="5007776655", other_name="ÜÇÜNCÜ ŞAHIS", other_tc="",
                imei="860000111122223",
                baz_text="999999 - opr:Operator(IST99L) - ISTANBUL KADIKOY , 40.990000- 29.020000",
                call_dt="16.06.2025 08:00:00",
            )

            parsed = [parse_hts_file(p) for p in (f_a, f_b, f_b_kbaz)]
            cfg = AnalysisConfig(max_minutes=5.0, max_distance_m=500.0)
            res = run_full_analysis(parsed, config=cfg)

            # 1) Common BAZ match between Target A & Target B (within ~56m and 50s)
            self.assertGreaterEqual(len(res.target_common_baz), 1)
            self.assertGreaterEqual(len(res.target_common_baz_summary), 1)

            # 2) CMK 135: 3rd-party KBAZ IMEI (86000011112222) must NOT be in Target B's own IMEIs
            target_b_own_imeis = {
                x["imei"] for x in res.target_imeis if x["hedef_numara"] == "5004445566"
            }
            self.assertIn("35999988887777", target_b_own_imeis)
            self.assertNotIn("86000011112222", target_b_own_imeis)

            # 3) Shared target IMEI detected
            self.assertTrue(any(x["imei"] == "35999988887777" for x in res.target_shared_imeis))

            # 4) Address <-> BAZ offline matching resolves CANKAYA / ANKARA (not BOLU registry)
            self.assertGreaterEqual(len(res.address_baz_comparisons), 1)
            self.assertTrue(any(r["adres_il"] == "ANKARA" and r["il_uyum_yuzde"] == 100.0 for r in res.address_baz_comparisons))

            # 5) Export Excel, Offline Network HTML, and KMZ + HTML Map
            xlsx_out = os.path.join(tmp, "synthetic_report.xlsx")
            net_out = os.path.join(tmp, "synthetic_network.html")
            kmz_out = os.path.join(tmp, "synthetic_map.kmz")
            map_out = os.path.join(tmp, "synthetic_map.html")

            export_to_excel(res, xlsx_out)
            export_contact_network_html(res, net_out)
            export_kmz_and_html_map(res, kmz_out, html_map_output_path=map_out)

            self.assertTrue(os.path.isfile(xlsx_out))
            self.assertTrue(os.path.isfile(net_out))
            self.assertTrue(os.path.isfile(kmz_out))
            self.assertTrue(os.path.isfile(map_out))

            # Verify valid XML inside KMZ
            with zipfile.ZipFile(kmz_out, "r") as zf:
                kml_bytes = zf.read("doc.kml")
            root = ET.fromstring(kml_bytes)
            self.assertTrue(root.tag.endswith("kml"))

            # Verify Zip-Slip rejection in updater.py
            evil_patch = os.path.join(tmp, "evil.htspatch")
            with zipfile.ZipFile(evil_patch, "w") as zf:
                zf.writestr("manifest.json", '{"version":"9.9.9"}')
                zf.writestr("hts_core/__init__.py", "")
                zf.writestr("../../escaped.txt", "blocked")
            ok, _, msg = apply_patch_file(evil_patch)
            self.assertFalse(ok)
            self.assertIn("Güvenlik", msg)


class TestNufusPdfSynthetic(unittest.TestCase):
    def test_text_and_scanned_nufus_pdf(self):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Blank/scanned PDF (0 text characters) triggers explicit scanned-PDF warning
            scanned_pdf = os.path.join(tmp, "scanned.pdf")
            d1 = fitz.open()
            d1.new_page(width=595, height=842)
            d1.save(scanned_pdf)
            d1.close()

            res_scan = parse_nufus_pdf(scanned_pdf)
            self.assertTrue(res_scan.is_scanned_image_pdf)
            self.assertGreaterEqual(len(res_scan.warnings), 1)

            # 2) Synthetic text-based Nufus PDF (key-value format) with valid synthetic TC checksum
            tc_self = _make_valid_synthetic_tc("500000001")
            tc_rel = _make_valid_synthetic_tc("500000002")
            text_pdf = os.path.join(tmp, "synthetic_nufus.pdf")
            d2 = fitz.open()
            p = d2.new_page(width=595, height=842)
            lines = [
                "NÜFUS KAYIT ÖRNEĞİ BELGESİ",
                f"Kendisi  T.C. Kimlik No: {tc_self}  Adı Soyadı: AHMET YILMAZ",
                f"Eşi      T.C. Kimlik No: {tc_rel}   Adı Soyadı: AYŞE YILMAZ",
                "İLGİLİ KİŞİNİN YERLEŞİM YERİ",
                "KIZILAY MAH. ATATURK BLV. NO: 10 CANKAYA / ANKARA",
            ]
            y = 72
            for line in lines:
                p.insert_text((50, y), line, fontsize=11)
                y += 22
            d2.save(text_pdf)
            d2.close()

            res_txt = parse_nufus_pdf(text_pdf)
            self.assertFalse(res_txt.is_scanned_image_pdf)
            tcs = {per.tc_kimlik_no for per in res_txt.persons}
            self.assertIn(tc_self, tcs)
            self.assertIn(tc_rel, tcs)


if __name__ == "__main__":
    unittest.main()
