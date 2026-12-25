import os
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .analyzer import AnalysisResult, iter_all_records_detail
from .fast_xlsx import FastXlsxBook
from .geo_utils import extract_coordinates
from .utils import parse_date_only_val, split_excel_dt

DEFAULT_MAX_ROWS_PER_SHEET = 1_000_000
DEFAULT_MAX_WORKBOOK_ROWS = 1_500_000


def _resolve_lat_lon(
    lat_val: Any,
    lon_val: Any,
    coord_text: str = "",
) -> Tuple[Optional[float], Optional[float]]:
    if lat_val is not None and lon_val is not None:
        try:
            return round(float(lat_val), 6), round(float(lon_val), 6)
        except (TypeError, ValueError):
            pass
    if coord_text and coord_text != "-":
        lat, lon, _ = extract_coordinates(coord_text)
        if lat is not None and lon is not None:
            return round(lat, 6), round(lon, 6)
    return None, None


class _WorkbookManager:
    """
    Ana Excel çalışma kitabını yönetir; herhangi bir tablo 1.000.000 satırı aştığında
    otomatik olarak _1, _2, _3 sayfalarına böler ve toplam satır sayısı 1.500.000'i
    geçtiğinde 32-bit Excel bellek taşmasını önlemek için ek cilt (.xlsx) dosyaları açar.
    """

    def __init__(
        self,
        main_output_path: str,
        max_rows_per_sheet: int = DEFAULT_MAX_ROWS_PER_SHEET,
        max_workbook_rows: int = DEFAULT_MAX_WORKBOOK_ROWS,
        progress_cb: Optional[Callable[[str], None]] = None,
    ):
        self.main_output_path = main_output_path
        self.max_rows_per_sheet = max(10, int(max_rows_per_sheet))
        self.max_workbook_rows = max(self.max_rows_per_sheet, int(max_workbook_rows))
        self.progress_cb = progress_cb

        self.main_book = FastXlsxBook(main_output_path)
        self.main_rows = 0
        self.main_sheet_count = 0

        self.generated_files: List[str] = [main_output_path]
        self._ek_counter = 0

        base_dir = os.path.dirname(os.path.abspath(main_output_path))
        stem = os.path.splitext(os.path.basename(main_output_path))[0]
        self._base_dir = base_dir
        self._stem = stem

    def _new_companion_path(self, base_name: str) -> str:
        self._ek_counter += 1
        fname = f"{self._stem}_EK{self._ek_counter}_{base_name}.xlsx"
        return os.path.join(self._base_dir, fname)

    def write_paginated_table(
        self,
        base_sheet_name: str,
        title: str,
        headers: Sequence[str],
        rows_iter: Iterable[Tuple[Sequence[Any], str]],
        empty_message: str,
        bold_cols: Optional[Set[int]] = None,
        subtitle: str = "",
        allow_companion_split: bool = True,
    ) -> int:
        it = iter(rows_iter)
        chunk_idx = 0
        total_written = 0
        companion_book: Optional[FastXlsxBook] = None
        companion_rows = 0
        spilled_files: List[str] = []
        wrote_to_main = False

        peek_item: Optional[Tuple[Sequence[Any], str]] = None
        has_peek = False
        try:
            peek_item = next(it)
            has_peek = True
        except StopIteration:
            has_peek = False

        if not has_peek:
            _, cnt = self.main_book.write_sheet(
                sheet_name=base_sheet_name,
                title=title,
                headers=headers,
                rows_iter=[],
                subtitle=subtitle,
                bold_cols=bold_cols,
                empty_message=empty_message,
            )
            self.main_sheet_count += 1
            return cnt

        while has_peek:
            chunk: List[Tuple[Sequence[Any], str]] = [peek_item]  # type: ignore[list-item]
            has_peek = False
            while len(chunk) < self.max_rows_per_sheet:
                try:
                    chunk.append(next(it))
                except StopIteration:
                    break

            if len(chunk) == self.max_rows_per_sheet:
                try:
                    peek_item = next(it)
                    has_peek = True
                except StopIteration:
                    has_peek = False

            chunk_idx += 1
            is_multi = (chunk_idx > 1) or has_peek
            sh_name = f"{base_sheet_name}_{chunk_idx}" if is_multi else base_sheet_name
            sh_title = f"{title} (Sayfa {chunk_idx})" if is_multi else title

            use_main = (
                companion_book is None
                and (
                    self.main_sheet_count == 0
                    or not allow_companion_split
                    or (self.main_rows + len(chunk) <= self.max_workbook_rows)
                )
            )

            if use_main:
                self.main_book.write_sheet(
                    sheet_name=sh_name,
                    title=sh_title,
                    headers=headers,
                    rows_iter=chunk,
                    subtitle=subtitle,
                    bold_cols=bold_cols,
                    empty_message=empty_message,
                )
                self.main_rows += len(chunk)
                self.main_sheet_count += 1
                wrote_to_main = True
            else:
                if companion_book is None or (companion_rows + len(chunk) > self.max_workbook_rows):
                    if companion_book is not None:
                        companion_book.close()
                    comp_path = self._new_companion_path(base_sheet_name)
                    if self.progress_cb:
                        self.progress_cb(
                            f"Büyük veri koruması: Ek Excel cildi oluşturuluyor -> {os.path.basename(comp_path)}"
                        )
                    companion_book = FastXlsxBook(comp_path)
                    companion_rows = 0
                    self.generated_files.append(comp_path)
                    spilled_files.append(os.path.basename(comp_path))

                companion_book.write_sheet(
                    sheet_name=sh_name,
                    title=sh_title,
                    headers=headers,
                    rows_iter=chunk,
                    subtitle=subtitle,
                    bold_cols=bold_cols,
                    empty_message=empty_message,
                )
                companion_rows += len(chunk)

            total_written += len(chunk)
            if self.progress_cb and chunk_idx >= 1 and has_peek:
                self.progress_cb(
                    f"  -> {sh_name} yazıldı ({len(chunk):,} satır); sonraki sayfaya geçiliyor..."
                )

        if companion_book is not None:
            companion_book.close()

        if spilled_files and not wrote_to_main:
            info_name = f"{base_sheet_name[:28]}_EK"
            info_rows = [
                (
                    (
                        idx,
                        fname,
                        f"Bu tablo {total_written:,} satır içerdiğinden performans ve Excel sınırı "
                        f"nedeniyle aynı klasördeki bu ek dosyaya bölünmüştür.",
                    ),
                    "alert" if idx == 1 else "normal",
                )
                for idx, fname in enumerate(spilled_files, start=1)
            ]
            self.main_book.write_sheet(
                sheet_name=info_name,
                title=f"{title} — EK CİLT YÖNLENDİRMESİ",
                headers=["Cilt No", "Ek Excel Dosya Adı", "Açıklama"],
                rows_iter=info_rows,
                empty_message="",
            )
            self.main_sheet_count += 1

        return total_written

    def close(self):
        self.main_book.close()


def export_to_excel(
    result: AnalysisResult,
    output_path: str,
    progress_cb=None,
    cancel_event=None,
    max_rows_per_sheet: int = DEFAULT_MAX_ROWS_PER_SHEET,
    max_workbook_rows: int = DEFAULT_MAX_WORKBOOK_ROWS,
) -> str:
    """
    v3.1.0 standart tablo düzenine göre:
    - Tüm özet ve detay tablolarda Tarih (dd.mm.yyyy) ve Saat (hh:mm:ss) 2 ayrı gerçek Excel sütunu,
    - Yalnızca sayısal Süre (sn) / Toplam Süre (sn),
    - Enlem ve Boylam 2 ayrı sayısal sütun,
    - 13_NUFUS_AKRABA_ANALIZ ve 14_ADRES_BAZ_UYUMU yeni adli analiz sekmeleri.
    """
    cfg = result.config
    if progress_cb:
        progress_cb("Excel raporu akışkan yazıcı ile hazırlanıyor...")

    mgr = _WorkbookManager(
        output_path,
        max_rows_per_sheet=max_rows_per_sheet,
        max_workbook_rows=max_workbook_rows,
        progress_cb=progress_cb,
    )

    try:
        # 1. HEDEF ABONE BİLDİRİM (İLETİŞİM VAR / YOK — Q18 Ön Planda Düzen)
        if cfg.run_abone_bildirim:
            headers_ab = [
                "Sıra No",
                "Hedef Numara",
                "Abone Adı Soyadı",
                "TC Kimlik No",
                "Operatör",
                "İletişim Durumu (Var / Yok)",
                "İletişim Açıklaması",
                "Yüklü Dosya Türleri",
                "GSM Kaydı",
                "Mesaj (SMS/MMS)",
                "Sabit / STH",
                "GPRS / İnternet",
                "KBAZ Kaydı",
                "Toplam Kayıt",
                "İlk İletişim Tarihi",
                "İlk İletişim Saati",
                "Son İletişim Tarihi",
                "Son İletişim Saati",
                "Sorgu Başlangıç Tarihi",
                "Sorgu Başlangıç Saati",
                "Sorgu Bitiş Tarihi",
                "Sorgu Bitiş Saati",
                "Abone Durumu",
                "Abonelik Başlangıç Tarihi",
                "Abonelik Bitiş Tarihi",
                "Anne / Baba Adı",
                "Doğum Tarihi / Yeri",
                "Kayıtlı Adres",
                "Talep Eden Makam",
                "Kaynak Dosyalar",
            ]

            def _iter_abone():
                for idx, item in enumerate(result.subscriber_notifications, start=1):
                    st_lbl = item["iletisim_durumu"]
                    style = "alert" if st_lbl in ("İLETİŞİM YOK", "DOSYA OKUNAMADI") else "normal"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_iletisim"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_iletisim"))
                    sb_d, sb_t = split_excel_dt(item.get("sorgu_baslangic_dt") or item.get("sorgu_baslangic"))
                    se_d, se_t = split_excel_dt(item.get("sorgu_bitis_dt") or item.get("sorgu_bitis"))
                    ab_bas = parse_date_only_val(item.get("abone_baslangic")) or item.get("abone_baslangic", "")
                    ab_bit = parse_date_only_val(item.get("abone_bitis")) or item.get("abone_bitis", "")
                    yield (
                        (
                            idx,
                            item["hedef_numara"],
                            item["ad_soyad"],
                            item["tc_no"],
                            item["operator"],
                            st_lbl,
                            item["iletisim_notu"],
                            item["yuklu_dosya_turleri"],
                            item["gsm_sayisi"],
                            item["mesaj_sayisi"],
                            item["sabit_sth_sayisi"],
                            item["gprs_sayisi"],
                            item["kbaz_sayisi"],
                            item["toplam_kayit"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            sb_d,
                            sb_t,
                            se_d,
                            se_t,
                            item["abone_durumu"],
                            ab_bas,
                            ab_bit,
                            item["anne_baba"],
                            item["dogum_bilgisi"],
                            item["adres"],
                            item["talep_eden_makam"],
                            item["dosyalar"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "1_ABONE_BILDIRIM",
                "HEDEF NUMARALAR İÇİN ABONE BİLDİRİM VE İLETİŞİM (VAR / YOK) ÖZETİ",
                headers_ab,
                _iter_abone(),
                empty_message="Yüklenen dosyalarda hedef numara kaydı bulunmamaktadır.",
                bold_cols={2, 6},
            )

        # 2. ORTAK BAZ SAYDIRILMIŞ
        if cfg.run_ortak_baz_saydirilmis:
            headers_obs = [
                "Sıra No",
                "1. Hedef Numara",
                "1. Hedef Adı Soyadı",
                "2. Hedef Numara",
                "2. Hedef Adı Soyadı",
                "Ortak Baz Birliktelik Sayısı (Çoktan Aza)",
                "Toplam Ham Sinyal",
                "Farklı Gün Sayısı",
                "Aynı Baz (0 m) Sayısı",
                "En Yakın Mesafe (Metre)",
                "Ortalama Mesafe (Metre)",
                "İlk Ortak Baz Tarihi",
                "İlk Ortak Baz Saati",
                "Son Ortak Baz Tarihi",
                "Son Ortak Baz Saati",
                "En Sık Ortak Baz İstasyonları",
            ]

            def _iter_obs():
                for idx, item in enumerate(result.target_common_baz_summary, start=1):
                    style = "highlight_bold" if item["en_yakin_mesafe_m"] <= 100 else "normal"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_tarih"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_tarih"))
                    yield (
                        (
                            idx,
                            item["numara_1"],
                            item["isim_1"],
                            item["numara_2"],
                            item["isim_2"],
                            item["birliktelik_sayisi"],
                            item["toplam_ham_sinyal"],
                            item["farkli_gun_sayisi"],
                            item["ayni_baz_sayisi"],
                            item["en_yakin_mesafe_m"],
                            item["ortalama_mesafe_m"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["en_sik_bazlar"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "2_ORTAK_BAZ_SAYDIRILMIS",
                f"HEDEF ŞÜPHELİLERİN ORTAK BAZ SAYILARI (<= {cfg.max_minutes:g} Dakika ve <= {cfg.max_distance_m:g} Metre — ÇOKTAN AZA)",
                headers_obs,
                _iter_obs(),
                empty_message="Kriteri sağlayan hedef çiftler arası ortak baz eşleşmesi tespit edilmemiştir.",
                bold_cols={6},
            )

        # 3. ORTAK BAZ DETAYLI
        if cfg.run_ortak_baz_detay:
            headers_obd = [
                "Sıra No",
                "1. Hedef Numara",
                "1. Hedef Adı Soyadı",
                "1. Sinyal Tarihi",
                "1. Sinyal Saati",
                "1. İşlem Tipi",
                "1. Baz İstasyonu",
                "1. Enlem",
                "1. Boylam",
                "2. Hedef Numara",
                "2. Hedef Adı Soyadı",
                "2. Sinyal Tarihi",
                "2. Sinyal Saati",
                "2. İşlem Tipi",
                "2. Baz İstasyonu",
                "2. Enlem",
                "2. Boylam",
                "Zaman Farkı (sn)",
                "Mesafe (Metre)",
                "Penceredeki Sinyal Adedi",
            ]
            missing_baz_targets = sorted(
                t for t in result.directory.target_numbers if t not in result.targets_with_baz_file
            )
            empty_obd = (
                f"Hedef numaraların kendi konum kayıtları arasında <= {cfg.max_minutes:g} dk ve "
                f"<= {cfg.max_distance_m:g} m kriterini sağlayan ortak baz eşleşmesi tespit edilmemiştir."
            )
            if len(result.targets_with_baz_file) < 2 and missing_baz_targets:
                miss_lbl = ", ".join(missing_baz_targets[:8])
                if len(missing_baz_targets) > 8:
                    miss_lbl += f" (+{len(missing_baz_targets) - 8} numara)"
                empty_obd += f" (Not: {miss_lbl} için kendi BAZ dosyası yüklenmemiştir.)"

            def _iter_obd():
                for idx, m in enumerate(result.target_common_baz, start=1):
                    style = "highlight" if m["mesafe_m"] <= 100 else "normal"
                    d1, t1 = split_excel_dt(m.get("dt_1") or m.get("tarih_1"))
                    d2, t2 = split_excel_dt(m.get("dt_2") or m.get("tarih_2"))
                    lat1, lon1 = _resolve_lat_lon(m.get("lat_1"), m.get("lon_1"), m.get("koordinat_1", ""))
                    lat2, lon2 = _resolve_lat_lon(m.get("lat_2"), m.get("lon_2"), m.get("koordinat_2", ""))
                    yield (
                        (
                            idx,
                            m["numara_1"],
                            m["isim_1"],
                            d1,
                            t1,
                            f"{m['tablo_1']} ({m['tip_1']})",
                            m["baz_1"],
                            lat1,
                            lon1,
                            m["numara_2"],
                            m["isim_2"],
                            d2,
                            t2,
                            f"{m['tablo_2']} ({m['tip_2']})",
                            m["baz_2"],
                            lat2,
                            lon2,
                            int(m.get("zaman_farki_sn", 0)),
                            m["mesafe_m"],
                            m.get("pencere_sinyal_sayisi", 1),
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "3_ORTAK_BAZ_DETAY",
                f"HEDEF ŞÜPHELİLERİN ORTAK BAZ İNCELEMESİ (<= {cfg.max_minutes:g} Dakika ve <= {cfg.max_distance_m:g} Metre — Sadece Hedef Numaralar)",
                headers_obd,
                _iter_obd(),
                empty_message=empty_obd,
            )

        # 4. KENDİ ARALARINDA İRTİBAT SAYDIRILMIŞ (Q5: Yalnızca Süre (sn); Q6: Hedef -> Çoktan Aza)
        if cfg.run_kendi_aralarinda_saydirilmis:
            headers_ks = [
                "Hedef İçi Sıra No",
                "Hedef Numara",
                "Hedef Adı Soyadı",
                "Karşı Hedef Numara",
                "Karşı Hedef Adı Soyadı",
                "Numara Türü",
                "Toplam İletişim (Çoktan Aza)",
                "Gerçekleşen Konuşma (>0 sn)",
                "Cevapsız / 0 sn Çağrı",
                "Giden Arama",
                "Gelen Arama",
                "Mesaj (SMS/MMS)",
                "Sabit / STH",
                "Toplam Süre (sn)",
                "İlk İletişim Tarihi",
                "İlk İletişim Saati",
                "Son İletişim Tarihi",
                "Son İletişim Saati",
            ]

            def _iter_ks():
                for item in result.inter_target_contact_rankings:
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_iletisim"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_iletisim"))
                    yield (
                        (
                            item["sira_no"],
                            item["hedef_numara"],
                            item["hedef_isim"],
                            item["karsi_numara"],
                            item["karsi_isim"],
                            item.get("numara_turu", "Diğer Hedef Şüpheli"),
                            item["toplam_iletisim"],
                            item.get("sesli_gorusme", 0),
                            item.get("cevapsiz_arama", 0),
                            item["giden_arama"],
                            item["gelen_arama"],
                            item["mesaj_sms_mms"],
                            item["sabit_sth"],
                            item["toplam_sure_sn"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                        ),
                        "normal",
                    )

            mgr.write_paginated_table(
                "4_KENDI_ARALARINDA_SAYD",
                "HEDEF ŞÜPHELİLERİN KENDİ ARALARINDAKİ İLETİŞİM SAYILARI (HEDEF BAZLI — ÇOKTAN AZA)",
                headers_ks,
                _iter_ks(),
                empty_message="Yüklenen hedef numaraların kendi arasında iletişim kaydı bulunmamaktadır.",
                bold_cols={7},
            )

        # 5. KENDİ ARALARINDA İRTİBAT DETAYLI (Q1: Tarih+Saat; Q5: Sayısal Süre (sn); Q13: Ayrı Enlem/Boylam)
        if cfg.run_kendi_aralarinda_detay:
            headers_kd = [
                "Sıra No",
                "Görüşme Tarihi",
                "Görüşme Saati",
                "İşlem Yönü",
                "Süre (sn)",
                "Arayan / Gönderen Hedef No",
                "Arayan Adı Soyadı",
                "Arayan IMEI (14 Hane)",
                "Arayan Baz İstasyonu",
                "Arayan Enlem",
                "Arayan Boylam",
                "Aranan / Alıcı Hedef No",
                "Aranan Adı Soyadı",
                "Aranan IMEI (14 Hane)",
                "Aranan Baz İstasyonu",
                "Aranan Enlem",
                "Aranan Boylam",
                "Aralarındaki Mesafe (Metre)",
                "Ortak Baz Değerlendirmesi",
            ]

            def _iter_kd():
                for idx, d in enumerate(result.direct_target_calls_baz, start=1):
                    style = "highlight_bold" if "ORTAK BAZ" in str(d["durum"]) else "normal"
                    gd, gt = split_excel_dt(d.get("dt") or d.get("tarih"))
                    alat, alon = _resolve_lat_lon(
                        d.get("arayan_lat"), d.get("arayan_lon"), d.get("arayan_koordinat", d.get("koordinat_1", ""))
                    )
                    blat, blon = _resolve_lat_lon(
                        d.get("aranan_lat"), d.get("aranan_lon"), d.get("aranan_koordinat", d.get("koordinat_2", ""))
                    )
                    yield (
                        (
                            idx,
                            gd,
                            gt,
                            d.get("islem_yonu", d["tip_1"]),
                            int(d.get("sure_sn", 0)),
                            d.get("arayan_no", d["hedef_1"]),
                            d.get("arayan_isim", d["isim_1"]),
                            d.get("arayan_imei", d["imei_1"]),
                            d.get("arayan_baz", d["baz_1"]),
                            alat,
                            alon,
                            d.get("aranan_no", d["hedef_2"]),
                            d.get("aranan_isim", d["isim_2"]),
                            d.get("aranan_imei", d["imei_2"]),
                            d.get("aranan_baz", d["baz_2"]),
                            blat,
                            blon,
                            d["mesafe_m"],
                            d["durum"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "5_KENDI_ARALARINDA_DETAY",
                "HEDEF ŞÜPHELİLERİN KENDİ ARALARINDAKİ DOĞRUDAN GÖRÜŞMELER VE BAZ MESAFELERİ",
                headers_kd,
                _iter_kd(),
                empty_message="Yüklenen hedef numaralar arasında doğrudan görüşme/mesaj kaydı bulunmamaktadır.",
            )

        # 6. TÜM İRTİBAT SAYDIRILMIŞ (Q1-Q4: Tarih + Saat; Q5: Yalnızca Toplam Süre (sn))
        if cfg.run_tum_irtibat_saydirilmis:
            headers_c = [
                "Hedef İçi Sıra No",
                "Hedef Numara",
                "Hedef Adı Soyadı",
                "Karşı Numara",
                "Karşı İsim Soyisim",
                "Karşı TC / Vergi No",
                "Numara Türü",
                "Toplam İletişim (Çoktan Aza)",
                "Gerçekleşen Konuşma (>0 sn)",
                "Cevapsız / 0 sn Çağrı",
                "Giden Arama",
                "Gelen Arama",
                "Mesaj (SMS/MMS)",
                "Sabit / STH",
                "Toplam Süre (sn)",
                "İlk İletişim Tarihi",
                "İlk İletişim Saati",
                "Son İletişim Tarihi",
                "Son İletişim Saati",
            ]

            def _iter_c():
                for item in result.contact_rankings:
                    style = "highlight_bold" if item.get("hedef_mi") else "normal"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_iletisim"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_iletisim"))
                    yield (
                        (
                            item["sira_no"],
                            item["hedef_numara"],
                            item["hedef_isim"],
                            item["karsi_numara"],
                            item["karsi_isim"],
                            item["karsi_tc"],
                            item.get("numara_turu", "Normal Abone Hattı"),
                            item["toplam_iletisim"],
                            item.get("sesli_gorusme", 0),
                            item.get("cevapsiz_arama", 0),
                            item["giden_arama"],
                            item["gelen_arama"],
                            item["mesaj_sms_mms"],
                            item["sabit_sth"],
                            item["toplam_sure_sn"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "6_TUM_IRTIBAT_SAYDIRILMIS",
                "HEDEF NUMARALARIN İLETİŞİM KURDUĞU TÜM NUMARALAR (ÇOKTAN AZA SIRALI — FİLTRELİ)",
                headers_c,
                _iter_c(),
                empty_message="İletişim kaydı bulunmamaktadır.",
                bold_cols={8},
            )

        # 7. TÜM İRTİBAT DETAYLI (GPRS DAHİL — AKIŞKAN + 1M BÖLÜCÜ; Tarih+Saat ve Enlem+Boylam Ayrı)
        if cfg.run_tum_irtibat_detay:
            headers_td = [
                "Sıra No",
                "Hedef Numara",
                "Hedef Adı Soyadı",
                "Dosya Türü",
                "Tablo / Bölüm",
                "Numara",
                "İşlem Tipi",
                "Diğer Numara",
                "Karşı İsim Soyisim",
                "TC / Vergi No",
                "Tarih",
                "Saat",
                "Süre (sn)",
                "IMEI (14 Hane)",
                "BAZ İstasyonu",
                "Enlem",
                "Boylam",
                "IP / Erişilen Sayfa",
                "Kaynak Dosya",
            ]
            if progress_cb:
                progress_cb("Tüm İrtibat Detaylı (GPRS Dahil) akışkan sayfaları yazılıyor...")

            detail_iter = iter_all_records_detail(
                result.parsed_files,
                result.directory,
                include_gprs=cfg.include_gprs_in_detail,
                cancel_event=cancel_event,
            )
            mgr.write_paginated_table(
                "7_TUM_IRTIBAT_DETAY",
                "HEDEF NUMARALARIN TÜM İRTİBAT DÖKÜMÜ (GSM + MESAJ + STH + GPRS DAHİL)",
                headers_td,
                detail_iter,
                empty_message="Detay döküm için kayıt bulunmamaktadır.",
            )

        # 8. BAĞLANILAN BAZ İSTASYONLARI (Enlem + Boylam ve İlk/Son Tarih + Saat Ayrı)
        if cfg.run_baglanilan_bazlar:
            headers_baz = [
                "Hedef İçi Sıra No",
                "Hedef Numara",
                "Hedef Adı Soyadı",
                "Toplam Bağlanma Sayısı (Çoktan Aza)",
                "GSM (Arama / Mesaj) Sayısı",
                "GPRS (İnternet) Sayısı",
                "Baz Hücre ID / Kod",
                "Baz İstasyonu Açık Adresi",
                "Enlem",
                "Boylam",
                "İlk Bağlanma Tarihi",
                "İlk Bağlanma Saati",
                "Son Bağlanma Tarihi",
                "Son Bağlanma Saati",
                "BAZ (Numara) Tam Metni",
            ]

            def _iter_baz():
                for item in result.target_baz_counts:
                    style = "alert" if item["baz_id"] == "KAYIT YOK" else "normal"
                    lat_v, lon_v = _resolve_lat_lon(item.get("lat"), item.get("lon"), item.get("koordinat", ""))
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_tarih"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_tarih"))
                    yield (
                        (
                            item["sira_no"],
                            item["hedef_numara"],
                            item["hedef_isim"],
                            item["toplam_sinyal"],
                            item["gsm_sinyal"],
                            item["gprs_sinyal"],
                            item["baz_id"],
                            item["baz_adres"],
                            lat_v,
                            lon_v,
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["baz_tam"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "8_BAGLANILAN_BAZLAR",
                "HEDEF NUMARALARIN BAĞLANDIĞI BAZ İSTASYONLARI (ÇOKTAN AZA SIRALI — FİLTRELİ)",
                headers_baz,
                _iter_baz(),
                empty_message="Bağlanılan baz istasyonu kaydı bulunmamaktadır.",
                bold_cols={4},
            )

        # 9. HEDEFLER ARASI ORTAK IMEI
        if cfg.run_hedefler_ortak_imei:
            headers_ti = [
                "Sıra No",
                "IMEI Numarası (İlk 14 Hane)",
                "Ortak Hedef Sayısı",
                "Hedef Numara",
                "Hedef Adı Soyadı",
                "TC Kimlik No",
                "Aynı IMEI'yi Kullanan Diğer Hedefler",
                "Aynı IMEI'yi Kullanan 3. Şahıslar",
                "Toplam Kayıt Sayısı",
                "GSM Kaydı",
                "GPRS Kaydı",
                "İlk Kullanım Tarihi",
                "İlk Kullanım Saati",
                "Son Kullanım Tarihi",
                "Son Kullanım Saati",
                "Geçtiği Dosyalar",
            ]

            def _iter_ti():
                for idx, item in enumerate(result.target_shared_imeis, start=1):
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_tarih"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_tarih"))
                    yield (
                        (
                            idx,
                            item["imei"],
                            item["ortak_hedef_sayisi"],
                            item["hedef_numara"],
                            item["hedef_isim"],
                            item["hedef_tc"],
                            item["ortak_kullanan_diger_hedefler"],
                            item["ayni_cihazi_kullanan_3_sahislar"],
                            item["toplam_kullanim"],
                            item["gsm_kullanim"],
                            item["gprs_kullanim"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["gectigi_dosyalar"],
                        ),
                        "alert",
                    )

            mgr.write_paginated_table(
                "9_HEDEFLER_ORTAK_IMEI",
                "HEDEFLER ARASI ORTAK KULLANILAN IMEI CİHAZLARI (SADECE HEDEF ŞÜPHELİLER — İLK 14 HANE)",
                headers_ti,
                _iter_ti(),
                empty_message="Birden fazla hedef şüphelinin ortak kullandığı IMEI cihazı tespit edilmemiştir.",
            )

        # 10. BAZ - KARŞI BAZ ORTAK IMEI
        if cfg.run_baz_kbaz_ortak_imei:
            headers_bi = [
                "Sıra No",
                "IMEI Numarası (İlk 14 Hane)",
                "Ortaklık Durumu",
                "Cihazı Kullanan Numara Sayısı",
                "Kullanan Telefon Numarası",
                "Abone Adı Soyadı",
                "TC Kimlik No",
                "Kullanıcı Rolü",
                "Toplam Kayıt Sayısı",
                "GSM Kaydı",
                "GPRS Kaydı",
                "İlk Kullanım Tarihi",
                "İlk Kullanım Saati",
                "Son Kullanım Tarihi",
                "Son Kullanım Saati",
                "Geçtiği Dosyalar",
            ]

            def _iter_bi():
                for idx, item in enumerate(result.baz_kbaz_shared_imeis, start=1):
                    style = "highlight_bold" if item["rol"] == "HEDEF ŞÜPHELİ" else "highlight"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_tarih"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_tarih"))
                    yield (
                        (
                            idx,
                            item["imei"],
                            item["ortak_durum"],
                            item["farkli_numara_sayisi"],
                            item["numara"],
                            item["isim"],
                            item["tc_no"],
                            item["rol"],
                            item["toplam_kullanim"],
                            item["gsm_kullanim"],
                            item["gprs_kullanim"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["gectigi_dosyalar"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "10_BAZ_KBAZ_ORTAK_IMEI",
                "HEDEF (BAZ) İLE KARŞI TARAF (KBAZ) ORTAK IMEI EŞLEŞMELERİ (İLK 14 HANE)",
                headers_bi,
                _iter_bi(),
                empty_message="Hedef (BAZ) ile karşı taraf (KBAZ) veya dosyalar arası ortak IMEI eşleşmesi tespit edilmemiştir.",
            )

        # 11. HEDEF NUMARALARIN KULLANDIĞI TÜM IMEI CİHAZLARI
        if cfg.run_hedef_tum_imeiler:
            headers_hi = [
                "Sıra No",
                "Hedef Numara",
                "Hedef Adı Soyadı",
                "IMEI Numarası (İlk 14 Hane)",
                "Ortak Kullanım Durumu",
                "Toplam Kayıt Sayısı",
                "GSM Kaydı",
                "GPRS Kaydı",
                "İlk Kullanım Tarihi",
                "İlk Kullanım Saati",
                "Son Kullanım Tarihi",
                "Son Kullanım Saati",
                "Aynı IMEI'yi Kullanan Diğer Numaralar",
                "Geçtiği Dosyalar",
            ]

            def _iter_hi():
                for idx, item in enumerate(result.target_imeis, start=1):
                    if item["imei"] == "KAYIT YOK":
                        style = "alert"
                    elif "ORTAK" in item["ortak_durum"]:
                        style = "highlight_bold"
                    else:
                        style = "normal"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_tarih"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_tarih"))
                    yield (
                        (
                            idx,
                            item["hedef_numara"],
                            item["hedef_isim"],
                            item["imei"],
                            item["ortak_durum"],
                            item["toplam_kullanim"],
                            item["gsm_kullanim"],
                            item["gprs_kullanim"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["diger_kullanan_numaralar"],
                            item["gectigi_dosyalar"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "11_HEDEF_IMEILERI",
                "HEDEF NUMARALARIN KULLANDIĞI TÜM IMEI CİHAZLARI (İLK 14 HANE ESASLI)",
                headers_hi,
                _iter_hi(),
                empty_message="Hedef numaralara ait IMEI kaydı tespit edilmemiştir.",
            )

        # 12. ORTAK İRTİBATLAR (KÖPRÜ 3. ŞAHISLAR — Q5: Sayısal Toplam Süre (sn); İlk/Son Tarih+Saat)
        if cfg.run_ortak_irtibatlar:
            headers_oi = [
                "Sıra No",
                "Ortak Numara (Köprü 3. Şahıs)",
                "Adı Soyadı",
                "TC Kimlik No",
                "Nitelik",
                "Görüştüğü Hedef Sayısı",
                "Toplam İletişim",
                "Toplam Süre (sn)",
                "İlk İletişim Tarihi",
                "İlk İletişim Saati",
                "Son İletişim Tarihi",
                "Son İletişim Saati",
                "Hedef Bazlı Görüşme Detayı",
            ]

            def _iter_oi():
                for idx, item in enumerate(result.common_contacts, start=1):
                    style = "highlight_bold" if item["gorustugu_hedef_sayisi"] >= 3 else "normal"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt") or item.get("ilk_iletisim"))
                    son_d, son_t = split_excel_dt(item.get("son_dt") or item.get("son_iletisim"))
                    yield (
                        (
                            idx,
                            item["ortak_numara"],
                            item["isim"],
                            item["tc_no"],
                            item["nitelik"],
                            item["gorustugu_hedef_sayisi"],
                            item["toplam_iletisim"],
                            item["toplam_sure_sn"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["hedef_bazli_detay"],
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "12_ORTAK_IRTIBATLAR",
                "EN AZ 2 HEDEF ŞÜPHELİYLE GÖRÜŞEN ORTAK 3. ŞAHIS NUMARALAR (KÖPRÜ İRTİBATLAR)",
                headers_oi,
                _iter_oi(),
                empty_message="Birden fazla hedefle görüşen ortak 3. şahıs numara tespit edilmemiştir.",
                bold_cols={6, 7},
            )

        # 13. PDF NÜFUS KAYIT ÖRNEĞİ x HTS AKRABA ÇAPRAZ ANALİZİ (Yüklendiğinde Üretilir — Q26)
        if cfg.run_nufus_analiz and (result.nufus_docs or result.nufus_cross_analysis):
            headers_nf = [
                "Sıra No",
                "Nüfus Belgesi Sahibi",
                "Yakınlık Derecesi",
                "TC Kimlik No",
                "Adı Soyadı",
                "Baba / Ana Adı",
                "Doğum Tarihi / Yeri",
                "Sağ / Ölü",
                "HTS'de Tespit Edilen Hat Sayısı",
                "Tespit Edilen Telefon Numaraları",
                "Hedeflerle İletişim Durumu",
                "Toplam İletişim",
                "Gerçekleşen Konuşma (>0 sn)",
                "Cevapsız / 0 sn Çağrı",
                "Giden Arama",
                "Gelen Arama",
                "Mesaj (SMS/MMS)",
                "Toplam Süre (sn)",
                "İlk İletişim Tarihi",
                "İlk İletişim Saati",
                "Son İletişim Tarihi",
                "Son İletişim Saati",
                "Hedef Bazlı Görüşme Detayı",
                "Akraba ile Ortak IMEI Eşleşmesi",
                "Ortak 3. Şahıs / Köprü Teması",
                "Yerleşim Yeri Adresi",
                "Adres ↔ Baz Uyum Özeti",
                "Kaynak PDF",
            ]

            def _iter_nf():
                for idx, item in enumerate(result.nufus_cross_analysis, start=1):
                    st = item["iletisim_durumu"]
                    if "ORTAK IMEI" in st:
                        style = "alert"
                    elif st == "İLETİŞİM VAR":
                        style = "highlight_bold"
                    else:
                        style = "normal"
                    ilk_d, ilk_t = split_excel_dt(item.get("ilk_dt"))
                    son_d, son_t = split_excel_dt(item.get("son_dt"))
                    yield (
                        (
                            idx,
                            item["belge_sahibi"],
                            item["yakinlik"],
                            item["tc_no"],
                            item["ad_soyad"],
                            item["baba_ana"],
                            item["dogum_bilgisi"],
                            item["hayat_durumu"],
                            item["tespit_edilen_hat_sayisi"],
                            item["tespit_edilen_hatlar"],
                            st,
                            item["toplam_iletisim"],
                            item["sesli_gorusme"],
                            item["cevapsiz_arama"],
                            item["giden_arama"],
                            item["gelen_arama"],
                            item["mesaj_sms_mms"],
                            item["toplam_sure_sn"],
                            ilk_d,
                            ilk_t,
                            son_d,
                            son_t,
                            item["hedef_bazli_detay"],
                            item["ortak_imei"],
                            item["kopru_temasi"],
                            item["yerlesim_adresi"],
                            item["adres_baz_uyumu"],
                            item["belge_adi"],
                        ),
                        style,
                    )

            empty_nf = "Nüfus kayıt örneğinde doğrulanabilir TC Kimlik No satırı bulunamadı."
            if result.nufus_docs and all(d.is_scanned_image_pdf for d in result.nufus_docs):
                empty_nf = (
                    "Yüklenen Nüfus PDF dosyası taranmış görüntü (resim) formatındadır; "
                    "lütfen e-Devlet veya UYAP'tan doğrudan indirilen metin tabanlı PDF yükleyin."
                )

            mgr.write_paginated_table(
                "13_NUFUS_AKRABA_ANALIZ",
                "PDF NÜFUS KAYIT ÖRNEĞİ (TC + YAKINLIK) İLE HTS İRTİBAT, ORTAK IMEI VE KÖPRÜ ÇAPRAZ ANALİZİ",
                headers_nf,
                _iter_nf(),
                empty_message=empty_nf,
                bold_cols={3, 11, 12},
            )

        # 14. KAYITLI ADRES ↔ EN YAKIN VE EN YOĞUN BAZ İSTASYONU KARŞILAŞTIRMASI (Q25 & Q26)
        if cfg.run_adres_baz_uyumu and result.address_baz_comparisons:
            headers_ad = [
                "Sıra No",
                "İncelenen Hedef Numara",
                "Hedef Adı Soyadı",
                "Adres Sahibi Adı Soyadı",
                "Adres Sahibi TC",
                "Adres Niteliği / Yakınlık",
                "Kayıtlı Açık Adres",
                "Çözümlenen İl",
                "Çözümlenen İlçe",
                "Çözümlenen Mahalle",
                "Hedefin Toplam Fiziksel Baz Sinyali",
                "Aynı İl Sinyal Sayısı",
                "İl Uyumu (%)",
                "Aynı İlçe Sinyal Sayısı",
                "İlçe Uyumu (%)",
                "Aynı Mahalle Sinyal Sayısı",
                "Mahalle Uyumu (%)",
                "Adres Bölgesindeki En Yoğun Baz",
                "Adres Enlem",
                "Adres Boylam",
                "Koordinat Kaynağı",
                "En Yakın Baz Hücre ID",
                "En Yakın Baz Adresi",
                "En Yakın Baz Enlem",
                "En Yakın Baz Boylam",
                "En Yakın Baz Mesafesi (Metre)",
                "En Çok Bağlanılan 1. Baza Mesafe (Metre)",
                "<= 1 km İçindeki Sinyal Sayısı",
                "<= 3 km İçindeki Sinyal Sayısı",
                "<= 3 km Yoğunluk (%)",
                "Adli Konum Değerlendirmesi",
            ]

            def _iter_ad():
                for idx, ac in enumerate(result.address_baz_comparisons, start=1):
                    deg = ac["degerlendirme"]
                    if "YÜKSEK UYUM" in deg:
                        style = "highlight_bold"
                    elif "UYUM YOK" in deg:
                        style = "alert"
                    else:
                        style = "normal"
                    yield (
                        (
                            idx,
                            ac["hedef_numara"],
                            ac["hedef_isim"],
                            ac["kisi_adi"],
                            ac["kisi_tc"],
                            ac["yakinlik"],
                            ac["acik_adres"],
                            ac["adres_il"],
                            ac["adres_ilce"],
                            ac["adres_mahalle"],
                            ac["toplam_fiziksel_baz_sinyali"],
                            ac["il_eslesen_sinyal"],
                            ac["il_uyum_yuzde"],
                            ac["ilce_eslesen_sinyal"],
                            ac["ilce_uyum_yuzde"],
                            ac["mahalle_eslesen_sinyal"],
                            ac["mahalle_uyum_yuzde"],
                            ac["bolgedeki_en_yogun_baz"],
                            ac["adres_lat"],
                            ac["adres_lon"],
                            ac["koordinat_kaynagi"],
                            ac["en_yakin_baz_id"],
                            ac["en_yakin_baz_adres"],
                            ac["en_yakin_baz_lat"],
                            ac["en_yakin_baz_lon"],
                            ac["en_yakin_mesafe_m"],
                            ac["en_sik_1_baza_mesafe_m"],
                            ac["ilk_1km_sinyal"],
                            ac["ilk_3km_sinyal"],
                            ac["ilk_3km_yuzde"],
                            deg,
                        ),
                        style,
                    )

            mgr.write_paginated_table(
                "14_ADRES_BAZ_UYUMU",
                "ŞÜPHELİ VE AKRABA ADRESLERİ İLE BAĞLANILAN BAZ İSTASYONLARI UYUM VE MESAFE ANALİZİ",
                headers_ad,
                _iter_ad(),
                empty_message="Karşılaştırılacak kayıtlı adres bulunmamaktadır.",
                bold_cols={2, 15, 26, 31},
            )

        if mgr.main_sheet_count == 0:
            mgr.write_paginated_table(
                "BILGI",
                "SEÇİLİ EXCEL ANALİZ MODÜLÜ BULUNAMADI",
                ["Durum", "Açıklama"],
                [((("Bilgi", "Yalnızca görsel şema/harita seçildiği veya hiçbir Excel modülü işaretlenmediği için bilgi sayfası oluşturuldu.")), "normal")],
                empty_message="",
            )

        if progress_cb:
            progress_cb(f"Excel dosyası kaydediliyor: {output_path}")
    finally:
        mgr.close()

    result.generated_files = mgr.generated_files
    return output_path
