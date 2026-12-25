"""
Metin Tabanlı PDF Nüfus Kayıt Örneği (e-Devlet / NVİ / MERNİS / UYAP) Okuyucu.
- Orijinal PDF dosyalarını yalnızca salt-okunur ('rb' -> stream) bellekte açar.
- Resmi 10. ve 11. hane TC Kimlik No algoritması ile doğrulama yapar.
- e-Devlet/NVİ yatay (840x595) tablosundaki 'T C NO\\n. .' nokta kaymasını, tablo içi
  Vukuatlar/Olaylar alt tablosu geçişini, y-koordinatlı SAĞ/ÖLÜ durumunu ve tablo dışı
  'İLGİLİ KİŞİNİN YERLEŞİM YERİ' + 'İÇ KAPI NO: 4İLÇE İL' span birleşmesini çözer.
"""

import os
import re
import warnings
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .models import NufusPerson, ParsedNufusDoc
from .tr_gazetteer import deconcatenate_nvi_door_district
from .utils import fix_mojibake, is_valid_tc, tr_ascii_fold, tr_upper

KINSHIP_KEYWORDS = {
    "KENDISI": "Kendisi",
    "ESI": "Eşi",
    "BABASI": "Babası",
    "ANNESI": "Annesi",
    "ANASI": "Annesi",
    "OGLU": "Oğlu",
    "KIZI": "Kızı",
    "COCUGU": "Çocuğu",
    "KARDESI": "Kardeşi",
    "ERKEKKARDESI": "Erkek Kardeşi",
    "KIZKARDESI": "Kız Kardeşi",
    "ESKIESI": "Eski Eşi",
    "UVEYBABASI": "Üvey Babası",
    "UVEYANNESI": "Üvey Annesi",
    "UVEYKARDESI": "Üvey Kardeşi",
    "UVEYOGLU": "Üvey Oğlu",
    "UVEYKIZI": "Üvey Kızı",
    "TORUNU": "Torunu",
    "GELINI": "Gelini",
    "DAMADI": "Damadı",
    "DEDESI": "Dedesi",
    "NINESI": "Ninesi",
    "BABAANNESI": "Babaannesi",
    "ANNEANNESI": "Anneannesi",
    "AMCASI": "Amcası",
    "DAYISI": "Dayısı",
    "HALASI": "Halası",
    "TEYZESI": "Teyzesi",
    "YEGENI": "Yeğeni",
    "KAYINPEDERI": "Kayınpederi",
    "KAYINVALIDESI": "Kayınvalidesi",
}

_DATE_RE = re.compile(r"\b(\d{2}[./-]\d{2}[./-]\d{4})\b")
_ELEVEN_DIGIT_RE = re.compile(r"\b([1-9]\d{10})\b")


def _norm_header_key(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"[^A-Z]", "", tr_ascii_fold(str(val)))


def _clean_multiline_cell(val: Any) -> str:
    if val is None:
        return ""
    s = fix_mojibake(str(val))
    lines = [ln.strip() for ln in s.splitlines() if ln.strip() and set(ln.strip()) != {"."}]
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def _normalize_kinship(raw_val: str) -> str:
    cleaned = _clean_multiline_cell(raw_val)
    if not cleaned:
        return ""
    # 'E Kendisi' veya 'K Annesi' gibi cinsiyet harfi yapışmışsa ayır
    parts = cleaned.split()
    if len(parts) >= 2 and parts[0].upper() in ("E", "K"):
        cand = " ".join(parts[1:])
    else:
        cand = cleaned
    key = re.sub(r"[^A-Z]", "", tr_ascii_fold(cand))
    if key in KINSHIP_KEYWORDS:
        return KINSHIP_KEYWORDS[key]
    for k_asc, k_label in KINSHIP_KEYWORDS.items():
        if key.endswith(k_asc):
            return k_label
    return cand


def _parse_vital_status(text: str) -> str:
    if not text:
        return "Sağ"
    asc = tr_ascii_fold(text)
    if "OLUM:" in asc or "OLUM :" in asc:
        m = re.search(r"OLUM\s*:\s*([^\s\n]+)", asc)
        if m and not m.group(1).startswith("--"):
            return "Ölü"
    if re.search(r"\bOLU\b", asc):
        return "Ölü"
    return "Sağ"


def _extract_page_span_lines(page: Any) -> List[Tuple[float, float, str]]:
    """
    Sayfadaki metin satırlarını span koordinat boşluklarına dikkat ederek birleştirir;
    NVİ PDF'lerinde yanyana yapışan span'lar arasına güvenli boşluk ekler ve kapı+ilçe yapışmasını çözer.
    Dönüş: [(y0, y1, birleşik_satır), ...]
    """
    lines_out: List[Tuple[float, float, str]] = []
    pdict = page.get_text("dict")
    for blk in pdict.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            bbox = ln.get("bbox", (0.0, 0.0, 0.0, 0.0))
            spans = ln.get("spans", [])
            if not spans:
                continue
            pieces: List[str] = []
            prev_x1: Optional[float] = None
            prev_text = ""
            for sp in spans:
                t = (sp.get("text", "") or "").replace("\xa0", " ").replace("\u200b", "").replace("\u202f", " ")
                if not t:
                    continue
                sb = sp.get("bbox", (0.0, 0.0, 0.0, 0.0))
                x0 = float(sb[0])
                if prev_x1 is not None:
                    gap = x0 - prev_x1
                    need_space = False
                    if gap > 1.8 and not prev_text.endswith(" ") and not t.startswith(" "):
                        need_space = True
                    elif (
                        prev_text
                        and prev_text[-1].isdigit()
                        and t[0].isalpha()
                    ):
                        need_space = True
                    if need_space:
                        pieces.append(" ")
                pieces.append(t)
                prev_x1 = float(sb[2])
                prev_text = t
            joined = re.sub(
                r"\s+",
                " ",
                deconcatenate_nvi_door_district(fix_mojibake("".join(pieces))),
            ).strip()
            if joined:
                lines_out.append((float(bbox[1]), float(bbox[3]), joined))
    lines_out.sort(key=lambda item: item[0])
    return lines_out


def _extract_kutuk_from_banner_row(row: Sequence[Any]) -> Tuple[str, str, str]:
    kutuk_il = ""
    kutuk_ilce = ""
    kutuk_mah = ""
    for cell in row:
        if not cell:
            continue
        lines = [ln.strip() for ln in fix_mojibake(str(cell)).splitlines() if ln.strip()]
        if len(lines) >= 2:
            hdr = _norm_header_key(lines[0])
            val = " ".join(lines[1:]).strip()
            if hdr == "IL":
                kutuk_il = val
            elif hdr == "ILCE":
                kutuk_ilce = val
            elif "MAHALLE" in hdr or "KOY" in hdr:
                kutuk_mah = val
    return kutuk_il, kutuk_ilce, kutuk_mah


def parse_nufus_pdf(file_path: str) -> ParsedNufusDoc:
    """
    e-Devlet / NVİ / MERNİS / UYAP PDF Nüfus Kayıt Örneği belgesini salt-okunur ayrıştırır.
    """
    fname = os.path.basename(file_path)
    doc_res = ParsedNufusDoc(file_path=file_path, file_name=fname)

    if not os.path.isfile(file_path):
        doc_res.warnings.append(f"Nüfus PDF dosyası bulunamadı: {fname}")
        return doc_res

    with open(file_path, "rb") as fp:
        raw_bytes = fp.read()

    if not raw_bytes:
        doc_res.warnings.append(f"Nüfus PDF dosyası boş (0 bayt): {fname}")
        return doc_res

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            import pymupdf as fitz  # type: ignore[import-not-found]
        except ImportError:
            import fitz  # type: ignore[no-redef]

    pdf = fitz.open(stream=raw_bytes, filetype="pdf")
    try:
        total_text_chars = 0
        all_page_span_lines: List[List[Tuple[float, float, str]]] = []
        persons_by_tc: Dict[str, NufusPerson] = {}
        person_order: List[str] = []

        for page in pdf:
            raw_txt = page.get_text("text") or ""
            total_text_chars += len(raw_txt.strip())
            span_lines = _extract_page_span_lines(page)
            all_page_span_lines.append(span_lines)

            # Sağ kenardaki OLAYLAR / DURUM bloklarını y-aralığına göre indeksle
            right_status_blocks: List[Tuple[float, float, str]] = []
            for blk in page.get_text("blocks"):
                if len(blk) >= 5 and isinstance(blk[4], str) and float(blk[0]) >= 580.0:
                    right_status_blocks.append((float(blk[1]), float(blk[3]), blk[4]))

            tabs = page.find_tables()
            for tab in tabs.tables:
                rows = tab.extract()
                if not rows:
                    continue

                col_map: Dict[str, int] = {}
                in_person_grid = False

                for ri, row in enumerate(rows):
                    norm_cells = [_norm_header_key(c) for c in row]

                    # Üst Nüfus Kütük Bandı (R00: NÜFUS KAYIT ÖRNEĞİ | İL | İLÇE | MAHALLE-KÖY)
                    if any("NUFUSKAYIT" in nc for nc in norm_cells[:3]):
                        kil, kilce, kmah = _extract_kutuk_from_banner_row(row)
                        if kil and not doc_res.kutuk_il:
                            doc_res.kutuk_il = kil
                        if kilce and not doc_res.kutuk_ilce:
                            doc_res.kutuk_ilce = kilce
                        if kmah and not doc_res.kutuk_mahalle:
                            doc_res.kutuk_mahalle = kmah
                        continue

                    # Tablo içi Vukuatlar / Düşünceler alt tablosuna geçiş kontrolü
                    if (
                        any(nc in ("BSN", "BIREYSIRANO") for nc in norm_cells[:3])
                        and any("DUSUNCELER" in nc or "ACIKLAMA" in nc or "OLAY" in nc for nc in norm_cells)
                        and not any("YAKINLIK" in nc or "TCNO" in nc or "TCKIMLIK" in nc for nc in norm_cells)
                    ):
                        in_person_grid = False
                        col_map = {}
                        continue

                    # Ana Kişi Tablosu Başlık Satırı ('SIRA', 'YAKINLIK', 'T C NO\n. .', 'ADI', 'SOYADI')
                    has_tc_hdr = any(
                        nc in ("TCNO", "TCKIMLIKNO", "KIMLIKNO", "TC") or "TCKIMLIK" in nc
                        for nc in norm_cells
                    )
                    has_name_hdr = any(nc in ("ADI", "AD", "ADISOYADI", "ADSOYAD") for nc in norm_cells)
                    if has_tc_hdr and has_name_hdr:
                        col_map = {}
                        for ci, nc in enumerate(norm_cells):
                            if not nc:
                                continue
                            if nc in ("SIRA", "SIRANO") and "sira" not in col_map:
                                col_map["sira"] = ci
                            elif nc in ("BSN", "BIREYSIRANO"):
                                col_map["bsn"] = ci
                            elif nc in ("C", "CINSIYET", "CINSIYETI"):
                                col_map["cinsiyet"] = ci
                            elif "YAKINLIK" in nc or nc == "YD":
                                col_map["yakinlik"] = ci
                            elif nc in ("TCNO", "TCKIMLIKNO", "KIMLIKNO", "TC") or "TCKIMLIK" in nc:
                                col_map["tc"] = ci
                            elif nc in ("ADI", "AD"):
                                col_map["ad"] = ci
                            elif nc in ("SOYADI", "SOYAD"):
                                col_map["soyad"] = ci
                            elif nc in ("ADISOYADI", "ADSOYAD"):
                                col_map["ad_soyad"] = ci
                            elif "BABA" in nc:
                                col_map["baba"] = ci
                            elif "ANA" in nc or "ANNE" in nc:
                                col_map["ana"] = ci
                            elif "DOGUM" in nc:
                                if "YER" in nc and "TARIH" in nc:
                                    col_map["dogum_birlesik"] = ci
                                elif "YER" in nc:
                                    col_map["dogum_yeri"] = ci
                                else:
                                    col_map["dogum_tarihi"] = ci
                            elif "HALI" in nc or "MEDENI" in nc:
                                col_map["medeni"] = ci
                            elif "OLAYLAR" in nc or "DURUM" in nc:
                                col_map["olaylar"] = ci
                            elif "ADRES" in nc or "YERLESIM" in nc:
                                col_map["adres"] = ci
                        in_person_grid = True
                        continue

                    if not in_person_grid:
                        continue

                    # Satırda resmi 10-11. hane doğrulamalı TC Kimlik No ara
                    tc_val = ""
                    tc_ci = col_map.get("tc")
                    if tc_ci is not None and tc_ci < len(row) and row[tc_ci] is not None:
                        cand_digits = re.sub(r"\D", "", str(row[tc_ci]))
                        if is_valid_tc(cand_digits):
                            tc_val = cand_digits
                    if not tc_val:
                        for cell in row:
                            if cell is None:
                                continue
                            for m_tc in _ELEVEN_DIGIT_RE.finditer(str(cell)):
                                if is_valid_tc(m_tc.group(1)):
                                    tc_val = m_tc.group(1)
                                    break
                            if tc_val:
                                break

                    if not tc_val:
                        continue

                    def _cell_str(key: str) -> str:
                        idx_c = col_map.get(key)
                        if idx_c is None or idx_c >= len(row):
                            return ""
                        return _clean_multiline_cell(row[idx_c])

                    ad_val = _cell_str("ad")
                    soyad_val = _cell_str("soyad")
                    if not ad_val and "ad_soyad" in col_map:
                        full_nm = _cell_str("ad_soyad")
                        toks = full_nm.split()
                        if len(toks) >= 2:
                            ad_val = " ".join(toks[:-1])
                            soyad_val = toks[-1]
                        else:
                            ad_val = full_nm

                    yakinlik_val = _normalize_kinship(_cell_str("yakinlik"))
                    if not yakinlik_val:
                        for cell in row:
                            if cell:
                                cand_k = _normalize_kinship(str(cell))
                                if cand_k in KINSHIP_KEYWORDS.values():
                                    yakinlik_val = cand_k
                                    break

                    dogum_yeri = _cell_str("dogum_yeri")
                    dogum_tarihi = _cell_str("dogum_tarihi")
                    if "dogum_birlesik" in col_map:
                        raw_db = row[col_map["dogum_birlesik"]] if col_map["dogum_birlesik"] < len(row) else ""
                        db_str = fix_mojibake(str(raw_db or ""))
                        dm = _DATE_RE.search(db_str)
                        if dm:
                            dogum_tarihi = dm.group(1)
                            dogum_yeri = _clean_multiline_cell(db_str.replace(dm.group(1), ""))
                        else:
                            dogum_yeri = _clean_multiline_cell(db_str)

                    olay_raw = _cell_str("olaylar")
                    durum_val = _parse_vital_status(olay_raw)

                    # Y-hizalı sağ blok kontrolü (tablo üst çizgisinde kalan ÖLÜ / Ölüm satırını kaçırmamak için)
                    try:
                        row_cells_obj = tab.rows[ri].cells
                        ys = [c[1] for c in row_cells_obj if c is not None]
                        ye = [c[3] for c in row_cells_obj if c is not None]
                        if ys and ye:
                            ry0, ry1 = min(ys) - 14.0, max(ye) + 4.0
                            for by0, by1, btxt in right_status_blocks:
                                if by1 >= ry0 and by0 <= ry1:
                                    if _parse_vital_status(btxt) == "Ölü":
                                        durum_val = "Ölü"
                    except Exception:
                        pass

                    person = persons_by_tc.get(tc_val)
                    if person is None:
                        person = NufusPerson(
                            doc_source=fname,
                            sira_no=_cell_str("sira"),
                            bsn=_cell_str("bsn"),
                            cinsiyet=_cell_str("cinsiyet"),
                            yakinlik=yakinlik_val or "Akraba / Aile Bireyi",
                            tc_kimlik_no=tc_val,
                            ad=ad_val,
                            soyad=soyad_val,
                            baba_adi=_cell_str("baba"),
                            ana_adi=_cell_str("ana"),
                            dogum_yeri=dogum_yeri,
                            dogum_tarihi=dogum_tarihi,
                            medeni_hal=_cell_str("medeni").split()[0] if _cell_str("medeni") else "",
                            durum=durum_val,
                            kutuk_il=doc_res.kutuk_il,
                            kutuk_ilce=doc_res.kutuk_ilce,
                            kutuk_mahalle=doc_res.kutuk_mahalle,
                            yerlesim_adresi=_cell_str("adres"),
                        )
                        persons_by_tc[tc_val] = person
                        person_order.append(tc_val)
                    else:
                        if not person.yerlesim_adresi and _cell_str("adres"):
                            person.yerlesim_adresi = _cell_str("adres")

        if total_text_chars < 20 and not persons_by_tc:
            doc_res.is_scanned_image_pdf = True
            doc_res.warnings.append(
                f"'{fname}' taranmış görüntü (resim/OCR'sız) PDF formatındadır; metin okunamadı. "
                "Lütfen e-Devlet veya UYAP'tan doğrudan indirilen metin tabanlı PDF yükleyin."
            )
            return doc_res

        # Tablosuz (anahtar: değer biçimli) MERNİS / UYAP metin dökümü yedeği
        if not persons_by_tc:
            _fallback_parse_freeform_nufus(all_page_span_lines, fname, doc_res, persons_by_tc, person_order)

        # Belge sahibi ('Kendisi') tespiti
        owner_person: Optional[NufusPerson] = None
        for tc_k in person_order:
            p = persons_by_tc[tc_k]
            if tr_ascii_fold(p.yakinlik) == "KENDISI":
                owner_person = p
                break
        if owner_person is None and person_order:
            owner_person = persons_by_tc[person_order[0]]

        if owner_person is not None:
            doc_res.owner_tc = owner_person.tc_kimlik_no
            doc_res.owner_name = owner_person.tam_ad

        # Sayfa span satırlarından tablo dışı 'İLGİLİ KİŞİNİN YERLEŞİM YERİ' ve adres satırlarını yakala
        _extract_yerlesim_addresses_from_spans(all_page_span_lines, doc_res, persons_by_tc, owner_person)

        for tc_k in person_order:
            p = persons_by_tc[tc_k]
            p.owner_tc = doc_res.owner_tc
            p.owner_name = doc_res.owner_name
            doc_res.persons.append(p)

        if not doc_res.persons:
            doc_res.warnings.append(
                f"'{fname}' içinde geçerli TC Kimlik Numarasına sahip nüfus kaydı satırı bulunamadı."
            )

        return doc_res
    finally:
        pdf.close()


def _extract_yerlesim_addresses_from_spans(
    all_page_span_lines: List[List[Tuple[float, float, str]]],
    doc_res: ParsedNufusDoc,
    persons_by_tc: Dict[str, NufusPerson],
    owner_person: Optional[NufusPerson],
):
    stop_markers = (
        "ACIKLAMALAR",
        "BELGE SONU",
        "BARKODLU BELGE",
        "DOGRULAMA KODU",
        "BU BELGE",
        "NUFUS KAYIT ORNEGI",
    )

    for page_lines in all_page_span_lines:
        capture_for_owner = False
        captured_owner_lines: List[str] = []

        for _, _, line in page_lines:
            asc = tr_ascii_fold(line)

            if "YERLESIM YERI" in asc or re.search(r"YERLE.{1,3}M\s+YER", asc):
                # Aynı satırda iki nokta üst üste sonrasında adres varsa hemen al
                if ":" in line:
                    after = line.split(":", 1)[1].strip()
                    if len(after) >= 8 and any(
                        tok in tr_ascii_fold(after) for tok in ("MAH", "SK", "SOK", "CAD", "CD", "NO", "KOY")
                    ):
                        captured_owner_lines.append(deconcatenate_nvi_door_district(after))
                        capture_for_owner = False
                        continue
                capture_for_owner = True
                continue

            if capture_for_owner:
                if any(asc.startswith(sm) or f"{sm}:" in asc for sm in stop_markers):
                    capture_for_owner = False
                    continue

                # Satırda başka bir aile bireyinin TC'si varsa o bireye bağla
                tc_in_line = None
                for m_tc in _ELEVEN_DIGIT_RE.finditer(line):
                    if is_valid_tc(m_tc.group(1)) and m_tc.group(1) in persons_by_tc:
                        tc_in_line = m_tc.group(1)
                        break

                clean_ln = deconcatenate_nvi_door_district(line)
                if tc_in_line:
                    addr_part = clean_ln.replace(tc_in_line, "").strip(" -:,|")
                    p_match = persons_by_tc[tc_in_line]
                    if p_match.tam_ad:
                        addr_part = re.sub(re.escape(p_match.tam_ad), "", addr_part, flags=re.IGNORECASE).strip(" -:,|")
                    if len(addr_part) >= 6:
                        p_match.yerlesim_adresi = addr_part
                else:
                    if len(clean_ln) >= 6:
                        captured_owner_lines.append(clean_ln)
                    if len(captured_owner_lines) >= 2:
                        capture_for_owner = False

        if captured_owner_lines:
            full_addr = " ".join(captured_owner_lines).strip()
            if not doc_res.yerlesim_adresi:
                doc_res.yerlesim_adresi = full_addr
            if owner_person is not None and not owner_person.yerlesim_adresi:
                owner_person.yerlesim_adresi = full_addr


def _fallback_parse_freeform_nufus(
    all_page_span_lines: List[List[Tuple[float, float, str]]],
    fname: str,
    doc_res: ParsedNufusDoc,
    persons_by_tc: Dict[str, NufusPerson],
    person_order: List[str],
):
    """Tablo çizgisi olmayan düz metin MERNİS / UYAP PDF çıktıları için yedek ayrıştırıcı."""
    flat_lines = [ln for page in all_page_span_lines for _, _, ln in page]
    cur_kinship = ""
    for idx, ln in enumerate(flat_lines):
        for k_asc, k_lbl in KINSHIP_KEYWORDS.items():
            if re.search(rf"\b{k_asc}\b", tr_ascii_fold(ln)):
                cur_kinship = k_lbl
                break
        for m_tc in _ELEVEN_DIGIT_RE.finditer(ln):
            tc = m_tc.group(1)
            if not is_valid_tc(tc) or tc in persons_by_tc:
                continue
            # TC satırı veya hemen sonraki satırdan ad/soyad tahmini
            rest = re.sub(r"\b\d+\b", " ", ln.replace(tc, " ")).strip()
            words = [
                w for w in rest.split()
                if tr_ascii_fold(w.strip(".:-")) not in KINSHIP_KEYWORDS
                and tr_ascii_fold(w.strip(".:-")) not in ("TC", "KIMLIK", "NO", "SAG", "OLU", "E", "K")
            ]
            if not words and idx + 1 < len(flat_lines):
                nxt = flat_lines[idx + 1]
                if not _ELEVEN_DIGIT_RE.search(nxt):
                    words = [w for w in nxt.split() if w.isalpha()]
            ad = " ".join(words[:-1]) if len(words) >= 2 else (" ".join(words) if words else "")
            soyad = words[-1] if len(words) >= 2 else ""
            persons_by_tc[tc] = NufusPerson(
                doc_source=fname,
                yakinlik=cur_kinship or ("Kendisi" if not person_order else "Aile Bireyi"),
                tc_kimlik_no=tc,
                ad=ad,
                soyad=soyad,
            )
            person_order.append(tc)


def parse_nufus_pdfs(file_paths: Sequence[str], progress_cb=None) -> List[ParsedNufusDoc]:
    docs: List[ParsedNufusDoc] = []
    seen: Set[str] = set()
    for fp in file_paths:
        if not fp:
            continue
        norm = os.path.normcase(os.path.abspath(fp))
        if norm in seen:
            continue
        seen.add(norm)
        if progress_cb:
            progress_cb(f"Nüfus Kayıt Örneği PDF okunuyor: {os.path.basename(fp)} ...")
        doc = parse_nufus_pdf(fp)
        for w in doc.warnings:
            if progress_cb:
                progress_cb(f"  ⚠️ {w}")
        if doc.persons and progress_cb:
            progress_cb(
                f"  ✔ {doc.file_name}: {len(doc.persons)} aile bireyi (Belge Sahibi: {doc.owner_name or 'Tespit Edildi'})"
                + (" + Yerleşim Yeri Adresi çıkarıldı." if doc.yerlesim_adresi else " çıkarıldı.")
            )
        docs.append(doc)
    return docs
