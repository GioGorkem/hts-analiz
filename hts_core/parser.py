import dis
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import openpyxl

from .geo_utils import COORD_REGEX, DMS_REGEX, extract_coordinates
from .models import HtsRecord, ParsedHtsFile, SubscriberInfo
from .resilient_reader import (
    EXCEL_EPOCH,
    SHEET_BREAK_SENTINEL,
    STANDARD_DATE_FMT_IDS,
    UnreadableFileError,
    iter_rows_from_pdf_bytes,
    iter_rows_from_valid_zip,
    open_rows_resilient_readonly,
)
from .utils import (
    SURE_REGEX,
    clean_meta_text,
    fix_mojibake,
    normalize_imei,
    normalize_phone,
    parse_datetime_val,
    parse_duration_seconds,
    tr_lower,
    tr_upper,
)


class BazParseResult(tuple):
    """
    Hem 5'li (baz_raw, baz_id, baz_adres, lat, lon) hem de 3'lü (lat, lon, baz_adres)
    tuple unpacking çağrılarını destekleyen hibrit dönüş sınıfı.
    """

    def __iter__(self):
        try:
            f = sys._getframe(1)
            code = f.f_code.co_code
            idx = f.f_lasti
            for offset in (0, 2, -2, 4):
                pos = idx + offset
                if 0 <= pos < len(code) - 1:
                    op = code[pos]
                    arg = code[pos + 1]
                    if dis.opname[op] == "UNPACK_SEQUENCE" and arg == 3:
                        return iter((self[3], self[4], self[2]))
        except Exception:
            pass
        return super().__iter__()


_BAZ_CACHE: Dict[str, Tuple[str, str, str, Optional[float], Optional[float]]] = {}


def _parse_baz_field_5(baz_val: Any) -> Tuple[str, str, str, Optional[float], Optional[float]]:
    """
    BAZ (Numara) sütununu ayrıştırır:
    Örn: '100000000001 - opr:Operator(ORNEK01L) - ANKARA CANKAYA ... , 39.9208- 32.8541'
    Dönüş: (baz_raw, baz_id, baz_adres, lat, lon)
    """
    if baz_val is None:
        return "", "", "", None, None
    raw_in = str(baz_val).strip()
    if not raw_in:
        return "", "", "", None, None

    cached = _BAZ_CACHE.get(raw_in)
    if cached is not None:
        return cached

    raw = fix_mojibake(raw_in)
    if not raw or raw in ("Kayıt Bulunamadı", "YOK", "::Bulunamadı"):
        res = (raw, "", "", None, None)
        if len(_BAZ_CACHE) < 30000:
            _BAZ_CACHE[raw_in] = res
        return res

    lat, lon, match_idx = extract_coordinates(raw)
    if lat is not None and lon is not None and match_idx >= 0:
        body = raw[:match_idx].rstrip(" ,-")
    else:
        body = raw

    # Hücre ID / Operatör ve Adres ayrımı
    parts = [p.strip() for p in body.split(" - ") if p.strip()]
    if len(parts) >= 3:
        baz_id = f"{parts[0]} - {parts[1]}"
        baz_adres = " - ".join(parts[2:])
    elif len(parts) == 2:
        baz_id = parts[0]
        baz_adres = parts[1]
    else:
        baz_id = ""
        baz_adres = body

    res = (
        sys.intern(raw),
        sys.intern(baz_id) if baz_id else "",
        sys.intern(baz_adres) if baz_adres else "",
        lat,
        lon,
    )
    if len(_BAZ_CACHE) < 150000:
        _BAZ_CACHE[raw_in] = res
    return res


def parse_baz_field(baz_val: Any) -> BazParseResult:
    """BAZ sütununu ayrıştırır ve BazParseResult döner."""
    return BazParseResult(_parse_baz_field_5(baz_val))


EXCEL_EPOCH = datetime(1899, 12, 30)
STANDARD_DATE_FMT_IDS = set(range(14, 23)) | set(range(45, 48))


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _is_date_format_code(code: str) -> bool:
    cleaned = re.sub(r'"[^"]*"', "", code or "")
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned).lower()
    return any(tok in cleaned for tok in ("yy", "dd", "mm", "hh"))


def _parse_xlsx_date_xf_indices(zf: zipfile.ZipFile) -> Set[int]:
    """xl/styles.xml üzerinden tarih biçimli hücre stil (xf) indekslerini çıkarır."""
    date_xfs: Set[int] = set()
    if "xl/styles.xml" not in zf.namelist():
        return date_xfs
    try:
        root = ET.fromstring(zf.read("xl/styles.xml"))
        custom_date_fmts: Set[int] = set()
        for el in root.iter():
            if _local_tag(el.tag) == "numFmt":
                try:
                    fid = int(el.attrib.get("numFmtId", "-1"))
                except ValueError:
                    continue
                if _is_date_format_code(el.attrib.get("formatCode", "")):
                    custom_date_fmts.add(fid)

        for el in root.iter():
            if _local_tag(el.tag) == "cellXfs":
                idx = 0
                for xf in el:
                    if _local_tag(xf.tag) == "xf":
                        try:
                            fid = int(xf.attrib.get("numFmtId", "0"))
                        except ValueError:
                            fid = 0
                        if fid in STANDARD_DATE_FMT_IDS or fid in custom_date_fmts:
                            date_xfs.add(idx)
                        idx += 1
                break
    except Exception:
        pass
    return date_xfs


def _resolve_xlsx_sheet_paths(zf: zipfile.ZipFile) -> List[str]:
    """Workbook ilişkilerinden çalışma sayfalarını gerçek sekme sırasıyla çözer."""
    names_set = set(zf.namelist())
    if "xl/workbook.xml" in names_set and "xl/_rels/workbook.xml.rels" in names_set:
        try:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rid_to_target: Dict[str, str] = {}
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if rid and tgt:
                    if not tgt.startswith("xl/"):
                        tgt = f"xl/{tgt}"
                    rid_to_target[rid] = tgt

            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            ordered: List[str] = []
            for el in wb_root.iter():
                if _local_tag(el.tag) == "sheet":
                    rid = None
                    for k, v in el.attrib.items():
                        if k == "id" or k.endswith("}id"):
                            rid = v
                            break
                    if rid and rid in rid_to_target and rid_to_target[rid] in names_set:
                        ordered.append(rid_to_target[rid])
            if ordered:
                return ordered
        except Exception:
            pass

    return sorted(
        n for n in names_set if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
    )


def _extract_si_text(si_el: ET.Element) -> str:
    """SharedString <si> elemanından fonetik (<rPh>) etiketlerini hariç tutarak metni birleştirir."""
    parts: List[str] = []
    for child in si_el:
        lt = _local_tag(child.tag)
        if lt == "t":
            if child.text:
                parts.append(child.text)
        elif lt == "r":
            for sub in child:
                if _local_tag(sub.tag) == "t" and sub.text:
                    parts.append(sub.text)
    return "".join(parts)


def _col_ref_to_index(ref: str) -> int:
    col_idx = 0
    for ch in ref:
        if ch.isalpha():
            col_idx = col_idx * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return col_idx


def _iter_rows_from_xlsx_fast(file_path: str) -> Iterator[Sequence[Any]]:
    """
    C tabanlı XML iterparse kullanarak .xlsx dosyalarını salt-okunur ('rb') akışla ~6x hızlı okur.
    Bozuk <dimension ref="A1"/> etiketlerinden etkilenmez (BUG-08).
    """
    with open(file_path, "rb") as fp:
        with zipfile.ZipFile(fp, "r") as zf:
            yield from iter_rows_from_valid_zip(zf)


def _iter_rows_from_xlsx(file_path: str) -> Iterator[Sequence[Any]]:
    """
    Excel (.xlsx) dosyasını orijinal dosyaya dokunmadan 7 katmanlı bellek-içi onarım ve
    format algılama motoru üzerinden okur ('File is not a zip file' / Excel 'Onar' korumalı).
    """
    row_iter, _ = open_rows_resilient_readonly(file_path)
    yield from row_iter


def _iter_rows_from_xls(file_path: str) -> Iterator[Sequence[Any]]:
    """Eski tip .xls (veya yanlış uzantılı HTML/XML/OOXML) dosyalarını salt-okunur üretir."""
    row_iter, _ = open_rows_resilient_readonly(file_path)
    yield from row_iter


def _iter_rows_from_pdf(file_path: str) -> Iterator[Sequence[Any]]:
    """BTK PDF dökümlerinden tablo ve üst bilgi satırlarını salt-okunur dikey (y0) sırayla üretir."""
    with open(file_path, "rb") as fp:
        raw_bytes = fp.read()
    yield from iter_rows_from_pdf_bytes(raw_bytes, os.path.basename(file_path))


def _extract_rows_from_xlsx(file_path: str) -> List[List[Any]]:
    return [list(r) for r in _iter_rows_from_xlsx(file_path)]


def _extract_rows_from_xls(file_path: str) -> List[List[Any]]:
    return [list(r) for r in _iter_rows_from_xls(file_path)]


def _extract_rows_from_pdf(file_path: str) -> List[List[Any]]:
    return [list(r) for r in _iter_rows_from_pdf(file_path)]


SUPPORTED_HTS_EXTENSIONS = (".xlsx", ".xls", ".pdf", ".csv", ".xml", ".htm", ".html", ".mht", ".mhtml")


def parse_hts_file(
    file_path: str,
    progress_cb=None,
    cancel_event=None,
    isolate_errors: bool = False,
) -> ParsedHtsFile:
    """
    Verilen .xlsx, .xls veya .pdf BTK HTS dosyasını orijinal dosyaya dokunmadan ('rb' salt-okunur)
    tek geçişli olarak ayrıştırır ve ParsedHtsFile nesnesi döner.
    """
    ext = os.path.splitext(file_path)[1].lower()
    fname = sys.intern(os.path.basename(file_path))

    if progress_cb:
        progress_cb(f"Dosya okunuyor: {fname} ...")

    if ext not in SUPPORTED_HTS_EXTENSIONS:
        raise ValueError(f"Desteklenmeyen dosya uzantısı: {ext}")

    parsed = ParsedHtsFile(file_path=file_path, file_name=fname)

    try:
        row_iter, repair_note = open_rows_resilient_readonly(file_path)
        parsed.repair_note = repair_note
        if repair_note and progress_cb:
            progress_cb(f"  🔧 {fname}: {repair_note}")
    except Exception as exc:
        if isolate_errors:
            parsed.load_error = str(exc)
            if progress_cb:
                progress_cb(f"  ⚠️ UYARI — Dosya okunamadı ({fname}): {exc}")
            return parsed
        raise

    # Dosya adından Türkçe duyarlı ön rol tahmini (Adım 2)
    fname_up = tr_upper(fname)
    if any(k in fname_up for k in ("KBAZ", "KARŞI", "KARSI", "KARSİ", "KARŞİ")):
        parsed.file_role = sys.intern("KBAZ")
    else:
        parsed.file_role = sys.intern("BAZ")

    current_section: Optional[str] = None
    cols: Dict[str, int] = {}
    role_detected_from_header = False
    saw_nufus_marker = False
    saw_hts_marker = False

    try:
        for idx, r in enumerate(row_iter):
            if cancel_event is not None and (idx & 4095) == 0 and cancel_event.is_set():
                raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")

            if len(r) == 1 and r[0] == SHEET_BREAK_SENTINEL:
                current_section = None
                cols = {}
                continue

            non_empty = [
                (ci, val)
                for ci, val in enumerate(r)
                if val is not None and str(val).strip() != ""
            ]
            if not non_empty:
                continue

            first_str = fix_mojibake(str(non_empty[0][1]).strip())
            second_str = fix_mojibake(str(non_empty[1][1]).strip()) if len(non_empty) > 1 else ""
            first_up = tr_upper(first_str)

            if not saw_hts_marker and idx < 40:
                joined_up = " ".join(tr_upper(str(v)) for _, v in non_empty[:8])
                if any(
                    k in joined_up
                    for k in ("NÜFUS KAYIT ÖRNEĞİ", "NUFUS KAYIT ORNEGI", "YAKINLIK", "YERLEŞİM YERİ")
                ):
                    saw_nufus_marker = True

            # Üst bilgi satırları
            if first_up.startswith("TALEP EDEN MAKAM"):
                parsed.talep_eden_makam = second_str
                saw_hts_marker = True
                continue
            elif first_up.startswith("SORGULANAN NO"):
                parsed.sorgulanan_no_raw = second_str
                parsed.sorgulanan_no = normalize_phone(second_str)
                saw_hts_marker = True
                continue
            elif first_up.startswith("DİĞER NO") or first_up.startswith("DIGER NO"):
                parsed.diger_no = normalize_phone(second_str)
                saw_hts_marker = True
                continue
            elif first_up.startswith("SORGU BAŞLANGIÇ") or first_up.startswith("SORGU BASLANGIC"):
                parsed.sorgu_baslangic = second_str
                saw_hts_marker = True
                continue
            elif first_up.startswith("SORGU BİTİŞ") or first_up.startswith("SORGU BITIS"):
                parsed.sorgu_bitis = second_str
                saw_hts_marker = True
                continue
            elif first_up.startswith("TESPİT") or first_up.startswith("TESPIT"):
                parsed.tespit_turu = second_str
                saw_hts_marker = True
                if not role_detected_from_header:
                    sec_up = tr_upper(second_str)
                    if any(tok in sec_up for tok in ("ARANMA - ARAMA", "KARŞI BAZ", "KARSI BAZ", "KBAZ")):
                        parsed.file_role = sys.intern("KBAZ")
                    elif "ARAMA - ARANMA" in sec_up:
                        parsed.file_role = sys.intern("BAZ")
                continue

            # Bölüm başlığı kontrolü
            if len(non_empty) <= 2 and ":" not in first_str and (
                "ABONE BİLGİLERİ" in first_up
                or "ABONE BILGILERI" in first_up
                or "SORGU SONUÇLARI" in first_up
                or "SORGU SONUCLARI" in first_up
            ):
                saw_hts_marker = True
                current_section = sys.intern(first_str.strip())
                cols = {}
                if current_section not in parsed.section_counts:
                    parsed.section_counts[current_section] = 0
                continue

            # Tablo sütun başlığı satırı ('SIRA NO')
            if first_up in ("SIRA NO", "SİRA NO"):
                cols = {}
                for ci, val in enumerate(r):
                    if val is None:
                        continue
                    v = str(val).strip()
                    v_up = tr_upper(v)
                    if v_up in ("SIRA NO", "SİRA NO"):
                        cols["sira_no"] = ci
                    elif v_up == "NUMARA":
                        cols["numara"] = ci
                    elif v_up == "DURUM":
                        cols["durum"] = ci
                    elif v_up == "AD":
                        cols["ad"] = ci
                    elif v_up == "SOYAD":
                        cols["soyad"] = ci
                    elif v_up == "ADRES":
                        cols["adres"] = ci
                    elif "DOGUM TAR" in v_up or "DOĞUM TAR" in v_up:
                        cols["dogum_tarihi"] = ci
                    elif "DOGUM YER" in v_up or "DOĞUM YER" in v_up:
                        cols["dogum_yeri"] = ci
                    elif v_up in ("İLÇE", "ILCE", "İLCE", "ILÇE"):
                        cols["ilce"] = ci
                    elif v_up in ("İL", "IL"):
                        cols["il"] = ci
                    elif v_up in ("TC KİMLİK NO", "TC KIMLIK NO"):
                        cols["tc_abone"] = ci
                    elif v_up in ("ANNE ADI", "ANNE ADİ"):
                        cols["anne_adi"] = ci
                    elif v_up in ("BABA ADI", "BABA ADİ"):
                        cols["baba_adi"] = ci
                    elif "SORGU ARALIĞI" in v_up or "SORGU ARALIGI" in v_up:
                        cols["sorgu_araligi"] = ci
                    elif "BASLANGIÇ" in v_up or "BAŞLANGIÇ" in v_up or "BASLANGIC" in v_up:
                        cols["abone_baslangic"] = ci
                    elif "BİTİŞ" in v_up or "BITIS" in v_up or "BİTİS" in v_up:
                        cols["abone_bitis"] = ci
                    elif v_up in ("OPERATÖR", "OPERATOR"):
                        cols["operator"] = ci
                    elif v_up in ("TİP", "TIP"):
                        cols["tip"] = ci
                    elif v_up in ("DİĞER NUMARA", "DIGER NUMARA", "DİGER NUMARA", "DIĞER NUMARA"):
                        cols["diger_numara"] = ci
                    elif v_up in ("TARİH", "TARIH"):
                        cols["tarih"] = ci
                    elif v_up in ("SÜRE", "SURE"):
                        cols["sure"] = ci
                    elif "İSİM SOYİSİM" in v_up or "ISIM SOYISIM" in v_up:
                        cols["isim"] = ci
                        if "DİĞER" in v_up or "DIGER" in v_up or "DİGER" in v_up:
                            parsed.file_role = sys.intern("BAZ")
                            role_detected_from_header = True
                        elif "NUMARA" in v_up:
                            parsed.file_role = sys.intern("KBAZ")
                            role_detected_from_header = True
                    elif "TC KİMLİK NO (" in v_up or "TC KIMLIK NO (" in v_up:
                        cols["tc_no"] = ci
                    elif v_up == "IMEI":
                        cols["imei"] = ci
                    elif "BAZ" in v_up:
                        cols["baz"] = ci
                    elif v_up == "KAYNAK IP":
                        cols["kaynak_ip"] = ci
                    elif v_up == "HEDEF IP":
                        cols["hedef_ip"] = ci
                    elif "ERİŞİLEN SAYFA" in v_up or "ERISILEN SAYFA" in v_up:
                        cols["erisilen_sayfa"] = ci
                    elif "GÖNDERME BOYUTU" in v_up or "GONDERME BOYUTU" in v_up:
                        cols["gonderme_byte"] = ci
                    elif "İNDİRME BOYUTU" in v_up or "INDIRME BOYUTU" in v_up:
                        cols["indirme_byte"] = ci
                    elif v_up in ("DATA TİP", "DATA TIP"):
                        cols["data_tip"] = ci
                if "numara" in cols or "diger_numara" in cols or "gonderme_byte" in cols:
                    saw_hts_marker = True
                if "ad" in cols and "soyad" in cols:
                    current_section = "ABONE BİLGİLERİ"
                elif not current_section or "ABONE" in tr_upper(current_section):
                    if "gonderme_byte" in cols and "diger_numara" not in cols:
                        current_section = "İNTERNET BAĞLANTI (GPRS) İLETİŞİM SORGU SONUÇLARI"
                    else:
                        current_section = "GSM GÖRÜŞME SORGU SONUÇLARI"
                parsed.section_counts.setdefault(current_section, 0)
                continue

            # Veri satırı kontrolü
            sira_clean = first_str[:-2] if first_str.endswith(".0") else first_str
            if not sira_clean.isdigit() and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", sira_clean):
                sira_clean = sira_clean.replace(".", "")
            if current_section and cols and sira_clean.isdigit():
                def get_col(key: str) -> str:
                    ci = cols.get(key)
                    if ci is None or ci >= len(r) or r[ci] is None:
                        return ""
                    return fix_mojibake(str(r[ci]).strip())

                def get_raw(key: str) -> Any:
                    ci = cols.get(key)
                    if ci is None or ci >= len(r):
                        return None
                    return r[ci]

                if current_section == "ABONE BİLGİLERİ" or "ABONE" in tr_upper(current_section):
                    sub = SubscriberInfo(
                        sira_no=sira_clean,
                        numara=normalize_phone(get_raw("numara")),
                        durum=get_col("durum"),
                        ad=get_col("ad"),
                        soyad=get_col("soyad"),
                        adres=get_col("adres"),
                        dogum_tarihi=get_col("dogum_tarihi"),
                        dogum_yeri=get_col("dogum_yeri"),
                        ilce=get_col("ilce"),
                        il=get_col("il"),
                        tc_kimlik_no=clean_meta_text(get_raw("tc_abone")),
                        anne_adi=get_col("anne_adi"),
                        baba_adi=get_col("baba_adi"),
                        sorgu_araligi=get_col("sorgu_araligi"),
                        abone_baslangic=get_col("abone_baslangic"),
                        abone_bitis=get_col("abone_bitis"),
                        operator=get_col("operator"),
                    )
                    parsed.subscribers.append(sub)
                    if not parsed.sorgulanan_no and sub.numara:
                        parsed.sorgulanan_no = sub.numara
                    parsed.section_counts[current_section] = (
                        parsed.section_counts.get(current_section, 0) + 1
                    )
                else:
                    num_norm = normalize_phone(get_raw("numara"))
                    num_raw = get_col("numara")
                    if num_norm:
                        num_norm = sys.intern(num_norm)
                    if num_raw == num_norm:
                        num_raw = num_norm

                    diger_norm = normalize_phone(get_raw("diger_numara"))
                    diger_raw = get_col("diger_numara")
                    if diger_norm:
                        diger_norm = sys.intern(diger_norm)
                    if diger_raw == diger_norm:
                        diger_raw = diger_norm

                    tarih_str, dt = parse_datetime_val(get_raw("tarih"))
                    sure_str, sure_sn = parse_duration_seconds(get_raw("sure"))
                    baz_raw, baz_id, baz_adres, lat, lon = _parse_baz_field_5(get_raw("baz"))
                    imei_clean = normalize_imei(get_raw("imei"))
                    if imei_clean:
                        imei_clean = sys.intern(imei_clean)
                    tip_val = get_col("tip")
                    if tip_val:
                        tip_val = sys.intern(tip_val)
                    t_no = sys.intern(parsed.sorgulanan_no) if parsed.sorgulanan_no else ""

                    g_byte_s = get_col("gonderme_byte")
                    i_byte_s = get_col("indirme_byte")
                    if g_byte_s.endswith(".0"):
                        g_byte_s = g_byte_s[:-2]
                    if i_byte_s.endswith(".0"):
                        i_byte_s = i_byte_s[:-2]
                    g_byte = int(g_byte_s) if g_byte_s.isdigit() else 0
                    i_byte = int(i_byte_s) if i_byte_s.isdigit() else 0

                    rec = HtsRecord(
                        source_file=fname,
                        file_role=parsed.file_role,
                        target_no=t_no,
                        section=current_section,
                        row_no=idx + 1,
                        sira_no=sira_clean,
                        numara=num_norm,
                        numara_raw=num_raw,
                        tip=tip_val,
                        diger_numara=diger_norm,
                        diger_numara_raw=diger_raw,
                        tarih_str=tarih_str,
                        dt=dt,
                        sure_str=sure_str,
                        sure_sn=sure_sn,
                        isim=clean_meta_text(get_raw("isim")),
                        tc_no=clean_meta_text(get_raw("tc_no")),
                        imei=imei_clean,
                        baz_raw=baz_raw,
                        baz_id=baz_id,
                        baz_adres=baz_adres,
                        lat=lat,
                        lon=lon,
                        kaynak_ip=get_col("kaynak_ip"),
                        hedef_ip=get_col("hedef_ip"),
                        erisilen_sayfa=get_col("erisilen_sayfa"),
                        gonderme_byte=g_byte,
                        indirme_byte=i_byte,
                        operator_sth=get_col("operator"),
                        data_tip_sth=get_col("data_tip"),
                    )
                    parsed.records.append(rec)
                    parsed.section_counts[current_section] = (
                        parsed.section_counts.get(current_section, 0) + 1
                    )
    except InterruptedError:
        raise
    except Exception as exc:
        if isolate_errors and not parsed.records and not parsed.subscribers:
            parsed.load_error = str(exc)
            if progress_cb:
                progress_cb(f"  ⚠️ UYARI — Dosya ayrıştırılamadı ({fname}): {exc}")
            return parsed
        raise

    if (
        ext == ".pdf"
        and saw_nufus_marker
        and not saw_hts_marker
        and not parsed.records
        and not parsed.subscribers
        and not parsed.sorgulanan_no
    ):
        parsed.is_nufus_pdf = True
        if progress_cb:
            progress_cb(
                f"  📄 {fname}: Nüfus Kayıt Örneği PDF olarak algılandı (Akraba/Adres modülüne yönlendirilecek)."
            )
        return parsed

    # Üst bilgisi veya ABONE BİLGİLERİ eksik dosyalarda güvenli hedef numara çıkarımı
    if not parsed.sorgulanan_no:
        fname_m = re.search(r"(?:0)?(5\d{9})", fname)
        if fname_m:
            parsed.sorgulanan_no = fname_m.group(1)
        elif parsed.records:
            cand_counts: Counter = Counter()
            for r in parsed.records:
                cand = r.numara if parsed.file_role == "BAZ" else r.diger_numara
                if cand and len(cand) == 10 and cand.isdigit():
                    cand_counts[cand] += 1
            if cand_counts:
                parsed.sorgulanan_no = cand_counts.most_common(1)[0][0]

    if parsed.sorgulanan_no:
        t_no_intern = sys.intern(parsed.sorgulanan_no)
        parsed.sorgulanan_no = t_no_intern
        for r in parsed.records:
            if not r.target_no:
                r.target_no = t_no_intern

    return parsed


def parse_hts_files_parallel(
    file_paths: List[str],
    progress_cb=None,
    cancel_event=None,
    progress_pct_cb=None,
    isolate_errors: bool = True,
) -> List[ParsedHtsFile]:
    """
    Birden fazla BTK/HTS dosyasını girdi sırasını koruyarak paralel ayrıştırır.
    isolate_errors=True olduğunda tek bir bozuk/0 bayt/şifreli dosya diğer dosyaların
    analizini çökertmez; sorunlu dosya load_error ile işaretlenerek rapora taşınır.
    """
    total = len(file_paths)
    if total == 0:
        return []
    if total == 1:
        pf = parse_hts_file(
            file_paths[0],
            progress_cb=progress_cb,
            cancel_event=cancel_event,
            isolate_errors=False,
        )
        if progress_pct_cb:
            progress_pct_cb(55.0)
        return [pf]

    workers = min(8, os.cpu_count() or 4, total)
    results: List[Optional[ParsedHtsFile]] = [None] * total
    quiet_per_file = total > 40

    def _run_one(item_idx: int, fp: str) -> ParsedHtsFile:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")
        per_file_cb = None
        if progress_cb:
            if not quiet_per_file or (item_idx % 10 == 0):
                per_file_cb = progress_cb
        return parse_hts_file(
            fp,
            progress_cb=per_file_cb,
            cancel_event=cancel_event,
            isolate_errors=isolate_errors,
        )

    done_cnt = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(_run_one, i, fp): i for i, fp in enumerate(file_paths)}
        for fut in as_completed(futures):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")
            idx = futures[fut]
            results[idx] = fut.result()
            done_cnt += 1
            if progress_pct_cb:
                progress_pct_cb(2.0 + 53.0 * (done_cnt / total))

    final_list = [r for r in results if r is not None]
    if final_list and all(bool(r.load_error) for r in final_list):
        details = "\n".join(f"• {r.file_name}: {r.load_error}" for r in final_list[:10])
        raise UnreadableFileError(f"Seçilen dosyaların hiçbiri okunamadı:\n{details}")
    return final_list
