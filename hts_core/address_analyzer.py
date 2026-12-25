"""
2 Katmanlı Şüpheli / Akraba Adres ↔ En Yakın Baz İstasyonu Karşılaştırma Motoru.
- Katman 1 (%100 Çevrimdışı): Açık adresten 81 İl / 973 İlçe sözlüğüyle çıkarılan
  İl / İlçe / Mahalle bilgisini hedefin fiziksel baz istasyonlarıyla karşılaştırır (% yoğunluk).
- Katman 2 (Koordinat & Google Earth Mesafesi):
  a) Manuel koordinat veya Google Maps linki (!3d...!4d..., @lat,lon, ?q=lat,lon, DMS) çözümü.
  b) İsteğe bağlı butonla CMK 135 / KVKK uyumlu Sıfır-PII (Ad/Soyad/TC/Telefon ASLA gönderilmeden,
     yalnızca temizlenmiş sokak/mahalle/ilçe/il metniyle) HTTPS Nominatim koordinat bulma.
"""

import json
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .geo_utils import IPV4_PORT_REGEX, extract_coordinates, haversine_meters
from .models import AddressEntry, ParsedHtsFile, ParsedNufusDoc
from .tr_gazetteer import match_baz_address_levels, parse_turkish_address
from .utils import clean_meta_text, tr_ascii_fold, tr_upper

# Google Maps URL kalıpları (!3dlat!4dlon gerçek pin konumudur; @lat,lon kamera merkezinden önceliklidir)
_GMAPS_PIN_RE = re.compile(r"!3d([+-]?\d{1,2}\.\d+)!4d([+-]?\d{1,3}\.\d+)")
_GMAPS_AT_RE = re.compile(r"@([+-]?\d{1,2}\.\d+),([+-]?\d{1,3}\.\d+)")
_GMAPS_Q_RE = re.compile(
    r"(?:[?&](?:q|query|ll|center|daddr|saddr)=)([+-]?\d{1,2}\.\d+)(?:,|%2C|\s)+([+-]?\d{1,3}\.\d+)",
    re.IGNORECASE,
)
_PLAIN_DECIMAL_PAIR_RE = re.compile(
    r"^\s*([+-]?\d{1,2}[\.,]\d+)\s*[,;/\s]+\s*([+-]?\d{1,3}[\.,]\d+)\s*$"
)
_PII_LONG_DIGITS_RE = re.compile(r"\b\d{6,}\b")
_PII_FORMATTED_PHONE_RE = re.compile(
    r"(?:\+?90|0)?\s*\(?5\d{2}\)?[\s.\-]?\d{3}[\s.\-]?\d{2}[\s.\-]?\d{2}\b"
)


def parse_manual_coords_or_url(text: str) -> Optional[Tuple[float, float]]:
    """
    Kullanıcının yapıştırdığı ondalık koordinatı ('36.7831, 34.5611'), DMS koordinatını veya
    Google Maps bağlantısını (enlem, boylam) çiftine çevirir.
    """
    if not text:
        return None
    s = urllib.parse.unquote(text.strip())
    if not s:
        return None

    for rx in (_GMAPS_PIN_RE, _GMAPS_Q_RE, _GMAPS_AT_RE):
        m = rx.search(s)
        if m:
            try:
                lat = round(float(m.group(1)), 6)
                lon = round(float(m.group(2)), 6)
                if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                    return lat, lon
            except ValueError:
                pass

    m_pair = _PLAIN_DECIMAL_PAIR_RE.match(s)
    if m_pair:
        try:
            lat = round(float(m_pair.group(1).replace(",", ".")), 6)
            lon = round(float(m_pair.group(2).replace(",", ".")), 6)
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return lat, lon
        except ValueError:
            pass

    lat, lon, _ = extract_coordinates(s)
    if lat is not None and lon is not None:
        return round(lat, 6), round(lon, 6)
    return None


def sanitize_address_for_geocoding(
    raw_address: str,
    forbidden_names: Sequence[str] = (),
    forbidden_ids: Sequence[str] = (),
) -> str:
    """
    CMK 135 / KVKK Gizlilik Filtresi:
    Dış harita servisine gönderilecek adres metninden TÜM TC Kimlik Numaralarını,
    telefon numaralarını, 6+ haneli kimlik/barkod rakamlarını ve kişi ad/soyadlarını kazır.
    """
    if not raw_address:
        return ""

    cleaned, _, _, _ = parse_turkish_address(raw_address)
    s = _PII_FORMATTED_PHONE_RE.sub(" ", cleaned)
    s = _PII_LONG_DIGITS_RE.sub(" ", s)

    for fid in forbidden_ids:
        fid_clean = "".join(ch for ch in str(fid or "") if ch.isdigit())
        if len(fid_clean) >= 5:
            s = s.replace(fid_clean, " ")

    # Kişi tam adlarını ve soyadlarını temizle (ancak adres yer adı olan il/ilçe/mahalle kelimesini silme!)
    _, p_il, p_ilce, p_mah = parse_turkish_address(s)
    protected_geo_tokens = {
        tr_ascii_fold(t)
        for part in (p_il, p_ilce, p_mah)
        for t in (part or "").split()
        if t
    }

    for nm in forbidden_names:
        nm_s = (nm or "").strip()
        if not nm_s or tr_upper(nm_s) in ("BİLİNMİYOR", "KAYIT BULUNAMADI"):
            continue
        # Önce tam ad öbeğini sil
        if len(nm_s) >= 4 and tr_ascii_fold(nm_s) not in protected_geo_tokens:
            s = re.sub(re.escape(nm_s), " ", s, flags=re.IGNORECASE)
        for tok in nm_s.split():
            if len(tok) >= 3 and tr_ascii_fold(tok) not in protected_geo_tokens:
                s = re.sub(rf"\b{re.escape(tok)}\b", " ", s, flags=re.IGNORECASE)

    # Son güvenlik doğrulaması: 10 veya 11 haneli hiçbir rakam dizisi kalamaz
    s = _PII_LONG_DIGITS_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" ,/-:")
    if re.search(r"\d{7,}", s):
        raise ValueError("Güvenlik engeli: Adres metninde kimlik/telefon benzeri rakam dizisi tespit edildi.")
    return s


def build_progressive_geocode_queries(sanitized_addr: str) -> List[Tuple[str, str]]:
    """
    Tam bina adresinden başlayarak OSM veritabanında kapı/sokak bulunamaması ihtimaline karşı
    kademeli (Sokak/Bina -> Sokak -> Mahalle/İlçe/İl -> İlçe/İl) sorgu adayları üretir.
    Dönüş: [(sorgu_metni, hassasiyet_etiketi), ...]
    """
    if not sanitized_addr:
        return []
    cleaned, il, ilce, mah = parse_turkish_address(sanitized_addr)
    candidates: List[Tuple[str, str]] = []
    seen: Set[str] = set()

    def _add(q: str, level: str):
        qn = re.sub(r"\s+", " ", q).strip(" ,/-")
        if len(qn) >= 4 and qn.upper() not in seen:
            seen.add(qn.upper())
            candidates.append((qn, level))

    # Kısaltmaları Nominatim'in en iyi tanıdığı standart Türkçe biçime genişlet
    expanded = re.sub(r"\b(?:MH|MAH)\.?\b", "MAHALLESİ", cleaned, flags=re.IGNORECASE)
    expanded = re.sub(r"\b(?:CD|CAD)\.?\b", "CADDESİ", expanded, flags=re.IGNORECASE)
    expanded = re.sub(r"\b(?:SK|SOK)\.?\b", "SOKAK", expanded, flags=re.IGNORECASE)
    expanded = re.sub(r"\bİÇ\s+KAPI\s+NO\s*:\s*\S+", "", expanded, flags=re.IGNORECASE)
    _add(expanded, "Sokak / Bina Düzeyi")

    no_door = re.sub(r"\bNO\s*:\s*[\w/\-]+", "", expanded, flags=re.IGNORECASE)
    _add(no_door, "Cadde / Sokak Düzeyi")

    if mah and ilce and il:
        _add(f"{mah} MAHALLESİ, {ilce}, {il}", "Mahalle Düzeyi")
    elif mah and il:
        _add(f"{mah} MAHALLESİ, {il}", "Mahalle Düzeyi")

    if ilce and il:
        _add(f"{ilce}, {il}", "İlçe Merkezi Düzeyi")
    elif il:
        _add(il, "İl Merkezi Düzeyi")

    return candidates


def geocode_address_privacy_safe(
    raw_address: str,
    forbidden_names: Sequence[str] = (),
    forbidden_ids: Sequence[str] = (),
    timeout_sec: float = 8.0,
    opener=None,
) -> Optional[Tuple[float, float, str, str]]:
    """
    Kullanıcı onayıyla tetiklenen CMK 135 uyumlu adres -> koordinat çözücü.
    Yalnızca kimliksizleştirilmiş adres metnini gönderir.
    Dönüş: (lat, lon, eşleşen_açık_konum, hassasiyet_düzeyi) veya None.
    """
    safe_q_base = sanitize_address_for_geocoding(
        raw_address,
        forbidden_names=forbidden_names,
        forbidden_ids=forbidden_ids,
    )
    queries = build_progressive_geocode_queries(safe_q_base)
    if not queries:
        return None

    headers = {
        "User-Agent": "HTSAnalizForensicTool/3.1 (Local Desktop; Address-Only Geocode)",
        "Accept": "application/json",
        "Accept-Language": "tr",
    }

    for idx, (q_str, precision_lbl) in enumerate(queries):
        if idx > 0 and opener is None:
            time.sleep(1.05)  # Nominatim 1 istek/sn politikası
        params = urllib.parse.urlencode(
            {
                "q": q_str,
                "format": "json",
                "limit": "1",
                "countrycodes": "tr",
            }
        )
        url = f"https://nominatim.openstreetmap.org/search?{params}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            if opener is not None:
                resp_ctx = opener(req, timeout=timeout_sec)
            else:
                resp_ctx = urllib.request.urlopen(req, timeout=timeout_sec)
            with resp_ctx as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(payload, list) and payload:
                top = payload[0]
                lat = round(float(top["lat"]), 6)
                lon = round(float(top["lon"]), 6)
                disp = str(top.get("display_name", q_str))
                return lat, lon, disp, precision_lbl
        except Exception:
            continue

    return None


def collect_address_entries(
    parsed_files: Sequence[ParsedHtsFile],
    directory: Any,
    nufus_docs: Sequence[ParsedNufusDoc] = (),
    manual_overrides: Optional[Dict[str, Tuple[Optional[float], Optional[float], str, str]]] = None,
    extra_manual_entries: Sequence[AddressEntry] = (),
) -> List[AddressEntry]:
    """
    1) BTK ABONE BİLGİLERİ tablosundaki hedef kayıtlı adreslerini,
    2) Yüklenen PDF Nüfus Kayıt Örneği yerleşim yeri adreslerini,
    3) Kullanıcının eklediği manuel (Olay Yeri / İş Yeri vb.) adresleri
    tekilleştirerek birleştirir ve varsa kullanıcı koordinatlarını uygular.
    """
    entries: List[AddressEntry] = []
    seen_keys: Set[Tuple[str, str, str]] = set()
    overrides = manual_overrides or {}

    # TC -> Hedef Numara(lar) haritası (Nüfus belgesini ilgili hedefe bağlamak için)
    tc_to_targets: Dict[str, List[str]] = {}
    name_to_targets: Dict[str, List[str]] = {}
    for pf in parsed_files:
        if pf.load_error or pf.is_nufus_pdf:
            continue
        t_no = pf.sorgulanan_no
        for sub in pf.subscribers:
            s_no = sub.numara or t_no
            s_tc = clean_meta_text(sub.tc_kimlik_no)
            if s_no and s_tc:
                lst = tc_to_targets.setdefault(s_tc, [])
                if s_no not in lst:
                    lst.append(s_no)
            if s_no and sub.tam_ad and sub.tam_ad != "Bilinmiyor":
                nm_k = tr_ascii_fold(sub.tam_ad)
                lst_n = name_to_targets.setdefault(nm_k, [])
                if s_no not in lst_n:
                    lst_n.append(s_no)

    # 1. BTK Abone Bilgileri adresleri
    for pf in parsed_files:
        if pf.load_error or pf.is_nufus_pdf:
            continue
        for sub in pf.subscribers:
            t_no = sub.numara or pf.sorgulanan_no
            raw_addr = clean_meta_text(sub.adres)
            if not t_no or not raw_addr or len(raw_addr) < 5:
                continue
            cleaned, p_il, p_ilce, p_mah = parse_turkish_address(raw_addr)
            dedup_k = (t_no, tr_ascii_fold(cleaned), "BTK")
            if dedup_k in seen_keys:
                continue
            seen_keys.add(dedup_k)
            eid = f"BTK:{t_no}:{len(entries) + 1}"
            entry = AddressEntry(
                entry_id=eid,
                owner_type="HEDEF_ABONE",
                target_no=t_no,
                person_name=sub.tam_ad if sub.tam_ad != "Bilinmiyor" else directory.get_name(t_no),
                person_tc=clean_meta_text(sub.tc_kimlik_no) or directory.get_tc(t_no),
                yakinlik="Hedef Abone (BTK Kayıtlı Adres)",
                source_label=f"BTK Abone Bilgisi ({pf.file_name})",
                raw_address=raw_addr,
                clean_address=cleaned,
                parsed_il=p_il,
                parsed_ilce=p_ilce,
                parsed_mahalle=p_mah,
            )
            entries.append(entry)

    # 2. PDF Nüfus Kayıt Örneği adresleri
    for ndoc in nufus_docs:
        # Belge sahibinin hangi hedef(ler) ile ilişkili olduğunu bul
        linked_targets: List[str] = []
        if ndoc.owner_tc and ndoc.owner_tc in tc_to_targets:
            linked_targets.extend(tc_to_targets[ndoc.owner_tc])
        elif ndoc.owner_name and tr_ascii_fold(ndoc.owner_name) in name_to_targets:
            linked_targets.extend(name_to_targets[tr_ascii_fold(ndoc.owner_name)])

        # Eğer belge sahibi değil de akrabalarından biri hedefse onu da bağla
        if not linked_targets:
            for p in ndoc.persons:
                if p.tc_kimlik_no in tc_to_targets:
                    for t_cand in tc_to_targets[p.tc_kimlik_no]:
                        if t_cand not in linked_targets:
                            linked_targets.append(t_cand)

        if not linked_targets and directory.target_numbers:
            linked_targets = sorted(directory.target_numbers)

        for p in ndoc.persons:
            if not p.yerlesim_adresi or len(p.yerlesim_adresi.strip()) < 5:
                continue
            cleaned, p_il, p_ilce, p_mah = parse_turkish_address(p.yerlesim_adresi)
            p_targets = tc_to_targets.get(p.tc_kimlik_no) or linked_targets or [""]
            for t_no in p_targets:
                dedup_k = (t_no, tr_ascii_fold(cleaned), f"NUFUS:{p.tc_kimlik_no}")
                if dedup_k in seen_keys:
                    continue
                seen_keys.add(dedup_k)
                eid = f"NUFUS:{p.tc_kimlik_no}:{t_no or 'GENEL'}:{len(entries) + 1}"
                is_owner = tr_ascii_fold(p.yakinlik) == "KENDISI"
                yakinlik_lbl = (
                    "Nüfus Kaydı — Kendisi (Yerleşim Yeri)"
                    if is_owner
                    else f"Nüfus Kaydı — {ndoc.owner_name or 'Belge Sahibi'} -> {p.yakinlik}"
                )
                entries.append(
                    AddressEntry(
                        entry_id=eid,
                        owner_type="NUFUS_KENDISI" if is_owner else "NUFUS_AKRABA",
                        target_no=t_no,
                        person_name=p.tam_ad,
                        person_tc=p.tc_kimlik_no,
                        yakinlik=yakinlik_lbl,
                        source_label=f"Nüfus PDF ({ndoc.file_name})",
                        raw_address=p.yerlesim_adresi,
                        clean_address=cleaned,
                        parsed_il=p_il,
                        parsed_ilce=p_ilce,
                        parsed_mahalle=p_mah,
                    )
                )

    # 3. Manuel eklenen adresler (Olay Yeri, İş Yeri vb.)
    for m_ent in extra_manual_entries:
        entries.append(m_ent)

    # Koordinat geçersiz kılmaları (override) uygula: anahtar olarak entry_id veya (target_no|clean_address) desteklenir
    for ent in entries:
        ov = overrides.get(ent.entry_id) or overrides.get(f"{ent.target_no}|{tr_ascii_fold(ent.clean_address)}")
        if ov is not None:
            lat, lon, src, disp = ov
            ent.lat = lat
            ent.lon = lon
            ent.coord_source = src
            ent.geocode_display = disp

    return entries


def _is_physical_baz_row(baz_item: Dict[str, Any]) -> bool:
    baz_id = str(baz_item.get("baz_id", ""))
    if baz_id in ("", "KAYIT YOK"):
        return False
    baz_tam = str(baz_item.get("baz_tam", ""))
    has_coord = baz_item.get("lat") is not None and baz_item.get("lon") is not None
    if not has_coord and IPV4_PORT_REGEX.search(baz_tam):
        return False
    return True


def analyze_addresses_vs_baz(
    address_entries: Sequence[AddressEntry],
    target_baz_counts: Sequence[Dict[str, Any]],
    directory: Any,
) -> List[Dict[str, Any]]:
    """
    Her adres kaydını ilgili hedefin bağlandığı fiziksel baz istasyonlarıyla hem
    Katman 1 (%100 çevrimdışı İl/İlçe/Mahalle metin uyumu) hem de Katman 2
    (koordinat varsa kuş uçuşu Haversine metre/km mesafesi) üzerinden karşılaştırır.
    """
    if not address_entries:
        return []

    baz_by_target: Dict[str, List[Dict[str, Any]]] = {}
    for b in target_baz_counts:
        if not _is_physical_baz_row(b):
            continue
        baz_by_target.setdefault(b["hedef_numara"], []).append(b)

    results: List[Dict[str, Any]] = []
    for ent in address_entries:
        target_candidates = [ent.target_no] if ent.target_no else sorted(directory.target_numbers)
        if not target_candidates:
            target_candidates = [""]

        il_asc = tr_ascii_fold(ent.parsed_il)
        ilce_asc = tr_ascii_fold(ent.parsed_ilce)
        mah_asc = tr_ascii_fold(ent.parsed_mahalle)

        for t_no in target_candidates:
            t_baz_list = baz_by_target.get(t_no, [])
            total_phys_signals = sum(int(b.get("toplam_sinyal", 0)) for b in t_baz_list)

            il_sig = 0
            ilce_sig = 0
            mah_sig = 0
            top_matched_baz = ""
            top_matched_cnt = 0

            nearest_baz: Optional[Dict[str, Any]] = None
            nearest_dist_m: Optional[float] = None
            top1_baz: Optional[Dict[str, Any]] = t_baz_list[0] if t_baz_list else None
            top1_dist_m: Optional[float] = None
            within_1km_sig = 0
            within_3km_sig = 0

            for b in t_baz_list:
                sig = int(b.get("toplam_sinyal", 0))
                b_addr = str(b.get("baz_adres", "")) or str(b.get("baz_tam", ""))
                il_ok, ilce_ok, mah_ok = match_baz_address_levels(b_addr, il_asc, ilce_asc, mah_asc)
                if il_ok:
                    il_sig += sig
                if ilce_ok:
                    ilce_sig += sig
                    if sig > top_matched_cnt:
                        top_matched_cnt = sig
                        top_matched_baz = f"{b.get('baz_id', '')} — {b.get('baz_adres', '')} ({sig} kez)"
                if mah_ok:
                    mah_sig += sig

                if ent.has_coords and b.get("lat") is not None and b.get("lon") is not None:
                    d_m = haversine_meters(ent.lat, ent.lon, float(b["lat"]), float(b["lon"]))
                    if nearest_dist_m is None or d_m < nearest_dist_m:
                        nearest_dist_m = d_m
                        nearest_baz = b
                    if d_m <= 1000.0:
                        within_1km_sig += sig
                    if d_m <= 3000.0:
                        within_3km_sig += sig

            if not top_matched_baz and il_sig > 0:
                for b in t_baz_list:
                    b_addr = str(b.get("baz_adres", "")) or str(b.get("baz_tam", ""))
                    il_ok, _, _ = match_baz_address_levels(b_addr, il_asc, "", "")
                    if il_ok:
                        sig = int(b.get("toplam_sinyal", 0))
                        top_matched_baz = f"{b.get('baz_id', '')} — {b.get('baz_adres', '')} ({sig} kez)"
                        break

            if (
                ent.has_coords
                and top1_baz is not None
                and top1_baz.get("lat") is not None
                and top1_baz.get("lon") is not None
            ):
                top1_dist_m = round(
                    haversine_meters(ent.lat, ent.lon, float(top1_baz["lat"]), float(top1_baz["lon"])),
                    1,
                )

            il_pct = round(100.0 * il_sig / total_phys_signals, 2) if total_phys_signals > 0 else 0.0
            ilce_pct = round(100.0 * ilce_sig / total_phys_signals, 2) if total_phys_signals > 0 else 0.0
            mah_pct = round(100.0 * mah_sig / total_phys_signals, 2) if total_phys_signals > 0 else 0.0
            w3km_pct = round(100.0 * within_3km_sig / total_phys_signals, 2) if (ent.has_coords and total_phys_signals > 0) else None

            if total_phys_signals == 0:
                degerlendirme = "Hedefe Ait Fiziksel BAZ Dosyası Yok"
            elif (w3km_pct is not None and w3km_pct >= 20.0) or mah_pct >= 5.0 or ilce_pct >= 25.0:
                degerlendirme = "YÜKSEK UYUM (İkamet / Faaliyet Baz Bölgesi)"
            elif (nearest_dist_m is not None and nearest_dist_m <= 2000.0) or ilce_pct > 0.0:
                degerlendirme = "KISMİ / İLÇE DÜZEYİNDE UYUM"
            elif il_pct > 0.0:
                degerlendirme = "AYNI İL / FARKLI İLÇE YOĞUNLUĞU"
            else:
                degerlendirme = "UYUM YOK (Kayıtlı Adres Dışı Baz Kullanımı)"

            results.append(
                {
                    "entry_id": ent.entry_id,
                    "owner_type": ent.owner_type,
                    "hedef_numara": t_no,
                    "hedef_isim": directory.get_name(t_no) if t_no else "",
                    "kisi_adi": ent.person_name,
                    "kisi_tc": ent.person_tc,
                    "yakinlik": ent.yakinlik,
                    "kaynak": ent.source_label,
                    "acik_adres": ent.clean_address,
                    "adres_il": ent.parsed_il,
                    "adres_ilce": ent.parsed_ilce,
                    "adres_mahalle": ent.parsed_mahalle,
                    "toplam_fiziksel_baz_sinyali": total_phys_signals,
                    "il_eslesen_sinyal": il_sig,
                    "il_uyum_yuzde": il_pct,
                    "ilce_eslesen_sinyal": ilce_sig,
                    "ilce_uyum_yuzde": ilce_pct,
                    "mahalle_eslesen_sinyal": mah_sig,
                    "mahalle_uyum_yuzde": mah_pct,
                    "bolgedeki_en_yogun_baz": top_matched_baz,
                    "adres_lat": ent.lat,
                    "adres_lon": ent.lon,
                    "koordinat_kaynagi": ent.coord_source or ("Girilmedi (Salt Metin Uyumu)" if not ent.has_coords else ""),
                    "en_yakin_baz_id": nearest_baz.get("baz_id", "") if nearest_baz else "",
                    "en_yakin_baz_adres": nearest_baz.get("baz_adres", "") if nearest_baz else "",
                    "en_yakin_baz_sinyal": nearest_baz.get("toplam_sinyal", "") if nearest_baz else "",
                    "en_yakin_baz_lat": nearest_baz.get("lat") if nearest_baz else None,
                    "en_yakin_baz_lon": nearest_baz.get("lon") if nearest_baz else None,
                    "en_yakin_mesafe_m": round(nearest_dist_m, 1) if nearest_dist_m is not None else None,
                    "en_sik_1_baz_id": top1_baz.get("baz_id", "") if top1_baz else "",
                    "en_sik_1_baz_lat": top1_baz.get("lat") if top1_baz else None,
                    "en_sik_1_baz_lon": top1_baz.get("lon") if top1_baz else None,
                    "en_sik_1_baza_mesafe_m": top1_dist_m,
                    "ilk_1km_sinyal": within_1km_sig if ent.has_coords else None,
                    "ilk_3km_sinyal": within_3km_sig if ent.has_coords else None,
                    "ilk_3km_yuzde": w3km_pct,
                    "degerlendirme": degerlendirme,
                }
            )

    return results
