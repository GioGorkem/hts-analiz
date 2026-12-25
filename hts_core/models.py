from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Dict, Any


@dataclass(slots=True)
class SubscriberInfo:
    sira_no: str = ""
    numara: str = ""
    durum: str = ""
    ad: str = ""
    soyad: str = ""
    adres: str = ""
    dogum_tarihi: str = ""
    dogum_yeri: str = ""
    ilce: str = ""
    il: str = ""
    tc_kimlik_no: str = ""
    anne_adi: str = ""
    baba_adi: str = ""
    sorgu_araligi: str = ""
    abone_baslangic: str = ""
    abone_bitis: str = ""
    operator: str = ""

    @property
    def tam_ad(self) -> str:
        full = f"{self.ad} {self.soyad}".strip()
        return full if full else "Bilinmiyor"


@dataclass(slots=True)
class HtsRecord:
    source_file: str
    file_role: str          # "BAZ" veya "KBAZ"
    target_no: str          # Dosyanın Sorgulanan Numarası (Hedef No)
    section: str            # Tablo başlığı (GSM, SABİT, MESAJ, GPRS, WAP, STH vb.)
    row_no: int             # Kaynak dosyadaki satır numarası
    sira_no: str
    numara: str             # Normalize edilmiş NUMARA sütunu
    numara_raw: str         # Orijinal NUMARA sütunu
    tip: str                # Aradı, Arandı, Mesaj attı, Gprs vb.
    diger_numara: str       # Normalize edilmiş DİĞER NUMARA sütunu
    diger_numara_raw: str
    tarih_str: str
    dt: Optional[datetime]
    sure_str: str
    sure_sn: int
    isim: str               # İsim Soyisim sütunu (BAZ dosyasında Diğer Numara'nın, KBAZ dosyasında Numara'nın adı)
    tc_no: str              # TC Kimlik No sütunu
    imei: str               # NUMARA sütunundaki aboneye ait IMEI
    baz_raw: str            # BAZ (Numara) sütunu tam metni
    baz_id: str             # Hücre ID / Operatör özeti
    baz_adres: str          # Baz açık adresi
    lat: Optional[float]    # Enlem
    lon: Optional[float]    # Boylam
    kaynak_ip: str = ""
    hedef_ip: str = ""
    erisilen_sayfa: str = ""
    gonderme_byte: int = 0
    indirme_byte: int = 0
    operator_sth: str = ""
    data_tip_sth: str = ""

    @property
    def is_internet(self) -> bool:
        sec_up = self.section.upper()
        return "GPRS" in sec_up or "WAP" in sec_up or "İNTERNET" in sec_up or "INTERNET" in sec_up

    @property
    def has_coords(self) -> bool:
        return self.lat is not None and self.lon is not None


@dataclass
class ParsedHtsFile:
    file_path: str
    file_name: str
    file_role: str = "BAZ"  # "BAZ" veya "KBAZ"
    talep_eden_makam: str = ""
    sorgulanan_no: str = ""
    sorgulanan_no_raw: str = ""
    diger_no: str = ""
    sorgu_baslangic: str = ""
    sorgu_bitis: str = ""
    tespit_turu: str = ""
    subscribers: List[SubscriberInfo] = field(default_factory=list)
    records: List[HtsRecord] = field(default_factory=list)
    section_counts: Dict[str, int] = field(default_factory=dict)
    repair_note: str = ""
    load_error: str = ""
    is_nufus_pdf: bool = False

    @property
    def target_name(self) -> str:
        for sub in self.subscribers:
            if sub.tam_ad and sub.tam_ad != "Bilinmiyor":
                return sub.tam_ad
        return "Bilinmiyor"

    @property
    def target_tc(self) -> str:
        for sub in self.subscribers:
            if sub.tc_kimlik_no and sub.tc_kimlik_no not in ("", "Kayıt Bulunamadı", "YOK"):
                return sub.tc_kimlik_no
        return ""

    @property
    def target_operator(self) -> str:
        for sub in self.subscribers:
            if sub.operator:
                return sub.operator
        return ""


@dataclass(slots=True)
class NufusPerson:
    doc_source: str = ""
    owner_tc: str = ""
    owner_name: str = ""
    sira_no: str = ""
    bsn: str = ""
    cinsiyet: str = ""
    yakinlik: str = ""
    tc_kimlik_no: str = ""
    ad: str = ""
    soyad: str = ""
    baba_adi: str = ""
    ana_adi: str = ""
    dogum_yeri: str = ""
    dogum_tarihi: str = ""
    medeni_hal: str = ""
    durum: str = "Sağ"
    kutuk_il: str = ""
    kutuk_ilce: str = ""
    kutuk_mahalle: str = ""
    yerlesim_adresi: str = ""

    @property
    def tam_ad(self) -> str:
        return f"{self.ad} {self.soyad}".strip()


@dataclass
class ParsedNufusDoc:
    file_path: str
    file_name: str
    owner_tc: str = ""
    owner_name: str = ""
    kutuk_il: str = ""
    kutuk_ilce: str = ""
    kutuk_mahalle: str = ""
    yerlesim_adresi: str = ""
    persons: List[NufusPerson] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    is_scanned_image_pdf: bool = False


@dataclass
class AddressEntry:
    entry_id: str
    owner_type: str          # "HEDEF_ABONE" | "NUFUS_KENDISI" | "NUFUS_AKRABA" | "MANUEL"
    target_no: str = ""
    person_name: str = ""
    person_tc: str = ""
    yakinlik: str = ""
    source_label: str = ""
    raw_address: str = ""
    clean_address: str = ""
    parsed_il: str = ""
    parsed_ilce: str = ""
    parsed_mahalle: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    coord_source: str = ""   # "" | "Manuel / Google Maps" | "Otomatik Arama (Onaylı)"
    geocode_display: str = ""

    @property
    def has_coords(self) -> bool:
        return self.lat is not None and self.lon is not None
