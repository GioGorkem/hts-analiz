import bisect
import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from .address_analyzer import analyze_addresses_vs_baz, collect_address_entries
from .geo_utils import IPV4_PORT_REGEX, compute_bounding_box_degrees, haversine_meters
from .models import AddressEntry, HtsRecord, ParsedHtsFile, ParsedNufusDoc
from .nufus_parser import parse_nufus_pdfs
from .utils import (
    _PLACEHOLDER_META_TOKENS,
    classify_number_type,
    clean_meta_text,
    extract_multi_phones,
    is_service_or_short_number,
    is_valid_tc,
    parse_date_only_val,
    parse_datetime_val,
    split_excel_dt,
    tr_ascii_fold,
    tr_upper,
)


_DUR_CACHE: Dict[int, str] = {}


def format_duration_human(seconds: int) -> str:
    """Saniyeyi 'X sa Y dk Z sn' formatına çevirir."""
    if seconds <= 0:
        return "0 sn"
    if seconds <= 3600:
        cached = _DUR_CACHE.get(seconds)
        if cached is not None:
            return cached
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    parts = []
    if h > 0:
        parts.append(f"{h} sa")
    if m > 0:
        parts.append(f"{m} dk")
    if s > 0 or not parts:
        parts.append(f"{s} sn")
    out = " ".join(parts)
    if seconds <= 3600:
        _DUR_CACHE[seconds] = out
    return out


class PhoneDirectory:
    """Tüm dosyalardaki numara -> (İsim Soyisim, TC Kimlik No) bilgilerini birleştiren merkezi rehber."""

    def __init__(self, parsed_files: List[ParsedHtsFile]):
        self.names: Dict[str, str] = {}
        self.tcs: Dict[str, str] = {}
        self.target_numbers: Set[str] = set()
        self._build(parsed_files)

    def _is_valid_text(self, val: str) -> bool:
        return bool(clean_meta_text(val))

    def _register(self, num: str, name: str, tc: str, priority: bool = False):
        if not num:
            return
        cleaned_name = clean_meta_text(name)
        cleaned_tc = clean_meta_text(tc)
        if cleaned_name:
            if priority or num not in self.names:
                self.names[num] = cleaned_name
        if cleaned_tc:
            if priority or num not in self.tcs:
                self.tcs[num] = cleaned_tc

    def _build(self, parsed_files: List[ParsedHtsFile]):
        # 1. Önce ABONE BİLGİLERİ tablosundan hedef numaraları yüksek öncelikle kaydet
        for pf in parsed_files:
            if pf.sorgulanan_no:
                self.target_numbers.add(pf.sorgulanan_no)
            for sub in pf.subscribers:
                if sub.numara:
                    self._register(sub.numara, sub.tam_ad, sub.tc_kimlik_no, priority=True)

        # 2. Görüşme satırlarındaki İsim Soyisim ve TC sütunlarından kaydet
        for pf in parsed_files:
            for rec in pf.records:
                if rec.is_internet:
                    continue
                if (
                    "\r" in rec.diger_numara_raw
                    or "\n" in rec.diger_numara_raw
                    or "\r" in rec.numara_raw
                    or "\n" in rec.numara_raw
                    or "YÖNLENDİRME" in tr_upper(rec.tip)
                ):
                    continue
                if pf.file_role == "BAZ":
                    # BAZ dosyasında İsim Soyisim ve TC Kimlik No sütunları DİĞER NUMARA'ya aittir
                    self._register(rec.diger_numara, rec.isim, rec.tc_no, priority=False)
                else:
                    # KBAZ dosyasında İsim Soyisim ve TC Kimlik No sütunları NUMARA'ya aittir
                    self._register(rec.numara, rec.isim, rec.tc_no, priority=False)

    def get_name(self, num: str) -> str:
        return self.names.get(num, "")

    def get_tc(self, num: str) -> str:
        return self.tcs.get(num, "")


@dataclass
class AnalysisConfig:
    max_minutes: float = 5.0
    max_distance_m: float = 500.0
    include_gprs: bool = True
    include_gprs_in_detail: bool = True
    filter_service_numbers: bool = False
    collapse_baz_bursts: bool = True
    compute_cross_baz: bool = False
    only_target_centric_cross_baz: bool = True
    date_start: Optional[datetime] = None
    date_end: Optional[datetime] = None
    # Seçilebilir Rapor Modülleri (v3.1.0: Q20 uyarınca 1-12 tümü varsayılan işaretli)
    run_abone_bildirim: bool = True
    run_ortak_baz_saydirilmis: bool = True
    run_ortak_baz_detay: bool = True
    run_kendi_aralarinda_saydirilmis: bool = True
    run_kendi_aralarinda_detay: bool = True
    run_tum_irtibat_saydirilmis: bool = True
    run_tum_irtibat_detay: bool = True
    run_baglanilan_bazlar: bool = True
    run_hedefler_ortak_imei: bool = True
    run_baz_kbaz_ortak_imei: bool = True
    run_hedef_tum_imeiler: bool = True
    run_ortak_irtibatlar: bool = True
    run_nufus_analiz: bool = True
    run_adres_baz_uyumu: bool = True
    # Görsel Çıktı Modülleri (v3.1.0: Q21-Q24)
    export_network_html: bool = True
    network_top_n: int = 20
    export_kmz: bool = True
    kmz_top_n_baz: int = 20

    def has_any_module(self) -> bool:
        return any((
            self.run_abone_bildirim,
            self.run_ortak_baz_saydirilmis,
            self.run_ortak_baz_detay,
            self.run_kendi_aralarinda_saydirilmis,
            self.run_kendi_aralarinda_detay,
            self.run_tum_irtibat_saydirilmis,
            self.run_tum_irtibat_detay,
            self.run_baglanilan_bazlar,
            self.run_hedefler_ortak_imei,
            self.run_baz_kbaz_ortak_imei,
            self.run_hedef_tum_imeiler,
            self.run_ortak_irtibatlar,
            self.export_network_html,
            self.export_kmz,
        ))


@dataclass
class AnalysisResult:
    config: AnalysisConfig
    parsed_files: List[ParsedHtsFile]
    directory: PhoneDirectory
    subscriber_notifications: List[Dict[str, Any]] = field(default_factory=list)
    target_common_baz: List[Dict[str, Any]] = field(default_factory=list)
    target_common_baz_summary: List[Dict[str, Any]] = field(default_factory=list)
    direct_target_calls_baz: List[Dict[str, Any]] = field(default_factory=list)
    inter_target_contact_rankings: List[Dict[str, Any]] = field(default_factory=list)
    cross_file_common_baz: List[Dict[str, Any]] = field(default_factory=list)
    contact_rankings: List[Dict[str, Any]] = field(default_factory=list)
    common_contacts: List[Dict[str, Any]] = field(default_factory=list)
    target_baz_counts: List[Dict[str, Any]] = field(default_factory=list)
    target_imeis: List[Dict[str, Any]] = field(default_factory=list)
    target_shared_imeis: List[Dict[str, Any]] = field(default_factory=list)
    baz_kbaz_shared_imeis: List[Dict[str, Any]] = field(default_factory=list)
    baz_kbaz_common_imeis: List[Dict[str, Any]] = field(default_factory=list)
    all_shared_imeis: List[Dict[str, Any]] = field(default_factory=list)
    unified_imeis: List[Dict[str, Any]] = field(default_factory=list)
    targets_with_baz_file: Set[str] = field(default_factory=set)
    total_detail_records: int = 0
    generated_files: List[str] = field(default_factory=list)
    nufus_docs: List[ParsedNufusDoc] = field(default_factory=list)
    nufus_cross_analysis: List[Dict[str, Any]] = field(default_factory=list)
    address_entries: List[AddressEntry] = field(default_factory=list)
    address_baz_comparisons: List[Dict[str, Any]] = field(default_factory=list)
    unreadable_files: List[ParsedHtsFile] = field(default_factory=list)
    repaired_files: List[Tuple[str, str]] = field(default_factory=list)
    network_html_path: str = ""
    kmz_path: str = ""
    map_html_path: str = ""


def _find_proximity_pairs(
    records_a: List[HtsRecord],
    records_b: List[HtsRecord],
    max_seconds: float,
    max_distance_m: float,
    directory: PhoneDirectory,
    require_different_numara: bool = True,
    cancel_event=None,
    collapse_bursts: bool = True,
    require_target_in_pair: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """
    İki kayıt listesi arasında ±max_seconds ve ≤max_distance_m koşulunu sağlayan çiftleri
    bisect + Haversine ile hızlıca bulur; isteğe bağlı olarak aynı penceredeki GPRS/sinyal
    patlamalarını tek olayda özetler.
    """
    valid_a = [r for r in records_a if r.has_coords and r.dt is not None]
    valid_b = [r for r in records_b if r.has_coords and r.dt is not None]
    if not valid_a or not valid_b:
        return []

    valid_a.sort(key=lambda x: x.dt)
    valid_b.sort(key=lambda x: x.dt)
    times_b = [r.dt for r in valid_b]

    delta = timedelta(seconds=max_seconds)
    lat_box, lon_box = compute_bounding_box_degrees(max_distance_m)
    seen_keys: Set[Tuple[Any, ...]] = set()
    matches: List[Dict[str, Any]] = []

    for idx_a, ra in enumerate(valid_a):
        if cancel_event is not None and (idx_a & 1023) == 0 and cancel_event.is_set():
            raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")
        ta = ra.dt
        lo = bisect.bisect_left(times_b, ta - delta)
        hi = bisect.bisect_right(times_b, ta + delta)
        for j in range(lo, hi):
            rb = valid_b[j]
            if require_different_numara and ra.numara == rb.numara:
                continue
            if require_target_in_pair is not None:
                if ra.numara not in require_target_in_pair and rb.numara not in require_target_in_pair:
                    continue
            # Dinamik enlem/boylam ön elemesi (BUG-14: büyük yarıçaplarda veri kaybını önler)
            if abs(ra.lat - rb.lat) > lat_box or abs(ra.lon - rb.lon) > lon_box:
                continue
            dist_m = haversine_meters(ra.lat, ra.lon, rb.lat, rb.lon)
            if dist_m <= max_distance_m:
                diff_sec = abs((ta - rb.dt).total_seconds())
                # Simetrik ve GPRS tekrarlarını önleyen tekilleştirme anahtarı
                pair_nums = tuple(sorted([
                    (ra.numara, ra.tarih_str, ra.baz_raw),
                    (rb.numara, rb.tarih_str, rb.baz_raw),
                ]))
                if pair_nums in seen_keys:
                    continue
                seen_keys.add(pair_nums)

                matches.append({
                    "tarih_1": ra.tarih_str,
                    "dt_1": ra.dt,
                    "tarih_2": rb.tarih_str,
                    "dt_2": rb.dt,
                    "zaman_farki_sn": int(round(diff_sec)),
                    "zaman_farki_str": format_duration_human(int(round(diff_sec))),
                    "mesafe_m": round(dist_m, 1),
                    "numara_1": ra.numara,
                    "isim_1": directory.get_name(ra.numara) or (ra.isim if ra.file_role == "KBAZ" else ""),
                    "hedef_dosya_1": f"{ra.target_no} ({ra.file_role})",
                    "tablo_1": ra.section.replace(" SORGU SONUÇLARI", ""),
                    "tip_1": ra.tip,
                    "diger_numara_1": ra.diger_numara,
                    "baz_1": ra.baz_raw,
                    "lat_1": ra.lat,
                    "lon_1": ra.lon,
                    "koordinat_1": f"{ra.lat}, {ra.lon}",
                    "numara_2": rb.numara,
                    "isim_2": directory.get_name(rb.numara) or (rb.isim if rb.file_role == "KBAZ" else ""),
                    "hedef_dosya_2": f"{rb.target_no} ({rb.file_role})",
                    "tablo_2": rb.section.replace(" SORGU SONUÇLARI", ""),
                    "tip_2": rb.tip,
                    "diger_numara_2": rb.diger_numara,
                    "baz_2": rb.baz_raw,
                    "lat_2": rb.lat,
                    "lon_2": rb.lon,
                    "koordinat_2": f"{rb.lat}, {rb.lon}",
                    "pencere_sinyal_sayisi": 1,
                    "_dt": min(ta, rb.dt),
                })

    matches.sort(key=lambda x: (x["_dt"], x["mesafe_m"], x["zaman_farki_sn"]))
    if not collapse_bursts or len(matches) <= 1:
        return matches

    collapsed: List[Dict[str, Any]] = []
    active_windows: Dict[Tuple[str, str], Tuple[datetime, Dict[str, Any], int]] = {}
    for m in matches:
        pair_key = tuple(sorted((m["numara_1"], m["numara_2"])))
        cur_dt = m["_dt"]
        if pair_key not in active_windows:
            active_windows[pair_key] = (cur_dt, m, 1)
            continue

        win_start, best_m, cnt = active_windows[pair_key]
        if (cur_dt - win_start).total_seconds() <= max_seconds:
            cnt += 1
            if (m["mesafe_m"], m["zaman_farki_sn"]) < (best_m["mesafe_m"], best_m["zaman_farki_sn"]):
                best_m = m
            active_windows[pair_key] = (win_start, best_m, cnt)
        else:
            best_m["pencere_sinyal_sayisi"] = cnt
            collapsed.append(best_m)
            active_windows[pair_key] = (cur_dt, m, 1)

    for _, best_m, cnt in active_windows.values():
        best_m["pencere_sinyal_sayisi"] = cnt
        collapsed.append(best_m)

    collapsed.sort(key=lambda x: (x["_dt"], x["mesafe_m"], x["zaman_farki_sn"]))
    return collapsed


def _dedup_target_stream(recs: List[HtsRecord]) -> List[HtsRecord]:
    """
    Aynı 10 saniyelik dilimde ve aynı koordinatta biriken tekrarlı GPRS/BAZ/KBAZ kayıtlarını
    ön-elemeden geçirir (GSM çağrısı ve BAZ dosyası önceliklidir).
    """
    best_by_slot: Dict[Tuple[int, float, float], HtsRecord] = {}
    for rec in recs:
        if rec.dt is None or rec.lat is None or rec.lon is None:
            continue
        slot = (int(rec.dt.timestamp()) // 10, round(rec.lat, 5), round(rec.lon, 5))
        prev = best_by_slot.get(slot)
        if prev is None:
            best_by_slot[slot] = rec
        else:
            cur_prio = (0 if not rec.is_internet else 1, 0 if rec.file_role == "BAZ" else 1)
            prev_prio = (0 if not prev.is_internet else 1, 0 if prev.file_role == "BAZ" else 1)
            if cur_prio < prev_prio:
                best_by_slot[slot] = rec
    return list(best_by_slot.values())


def _format_direct_action_label(tip: str, sure_sn: int) -> str:
    t = (tip or "").upper()
    if "MESAJ" in t or "SMS" in t or "MMS" in t:
        return "SMS / MMS Gönderdi"
    if sure_sn <= 0:
        return "Cevapsız / 0 sn Aradı"
    if "WIFI" in t:
        return "WiFi üzerinden Aradı"
    return "Sesli Aradı"


def _build_proximity_match_dict(
    ra: HtsRecord,
    rb: HtsRecord,
    dist_m: float,
    diff_sec: int,
    directory: PhoneDirectory,
) -> Dict[str, Any]:
    ta = ra.dt
    tb = rb.dt
    return {
        "tarih_1": ra.tarih_str,
        "dt_1": ta,
        "tarih_2": rb.tarih_str,
        "dt_2": tb,
        "zaman_farki_sn": diff_sec,
        "zaman_farki_str": format_duration_human(diff_sec),
        "mesafe_m": round(dist_m, 1),
        "numara_1": ra.numara,
        "isim_1": directory.get_name(ra.numara) or (ra.isim if ra.file_role == "KBAZ" else ""),
        "hedef_dosya_1": f"{ra.target_no} ({ra.file_role})",
        "tablo_1": ra.section.replace(" SORGU SONUÇLARI", ""),
        "tip_1": ra.tip,
        "diger_numara_1": ra.diger_numara,
        "baz_1": ra.baz_raw,
        "lat_1": ra.lat,
        "lon_1": ra.lon,
        "koordinat_1": f"{ra.lat}, {ra.lon}",
        "numara_2": rb.numara,
        "isim_2": directory.get_name(rb.numara) or (rb.isim if rb.file_role == "KBAZ" else ""),
        "hedef_dosya_2": f"{rb.target_no} ({rb.file_role})",
        "tablo_2": rb.section.replace(" SORGU SONUÇLARI", ""),
        "tip_2": rb.tip,
        "diger_numara_2": rb.diger_numara,
        "baz_2": rb.baz_raw,
        "lat_2": rb.lat,
        "lon_2": rb.lon,
        "koordinat_2": f"{rb.lat}, {rb.lon}",
        "pencere_sinyal_sayisi": 1,
        "_dt": ta if tb is None else (ta if ta <= tb else tb),
    }


def _find_multi_target_proximity_fast(
    deduped_by_target: Dict[str, List[HtsRecord]],
    max_seconds: float,
    max_distance_m: float,
    directory: PhoneDirectory,
    collapse_bursts: bool = True,
    cancel_event=None,
    progress_pct_cb: Optional[Callable[[float], None]] = None,
) -> List[Dict[str, Any]]:
    """
    O(N) Mekansal-Zamansal Kayar Pencere & Izgara (Spatial-Temporal Grid) algoritması:
    134+ hedef numaranın tüm ikili kombinasyonlarını (8.911+ çift) tek bir zaman akışında ve
    3x3 coğrafi ızgara komşuluğunda tarar. Matematiksel olarak ikili Haversine karşılaştırması ile
    %100 özdeş sonuç üretir, 17.822x yeniden sıralama ve O(K^2) bellek darboğazını ortadan kaldırır.
    """
    stream: List[Tuple[float, HtsRecord]] = []
    max_abs_lat = 0.0
    for recs in deduped_by_target.values():
        for rec in recs:
            if rec.has_coords and rec.dt is not None:
                stream.append((rec.dt.timestamp(), rec))
                alat = abs(rec.lat)
                if alat > max_abs_lat:
                    max_abs_lat = alat

    if len(stream) < 2:
        return []

    stream.sort(key=lambda item: (item[0], item[1].numara, item[1].tarih_str, item[1].baz_raw))
    ref_lat = min(85.0, max_abs_lat) if max_abs_lat > 0.0 else 42.0
    lat_box, lon_box = compute_bounding_box_degrees(max_distance_m, ref_lat=ref_lat)
    inv_lat_box = 1.0 / lat_box
    inv_lon_box = 1.0 / lon_box
    time_eps = max_seconds + 1e-6

    window: deque = deque()
    grid: Dict[Tuple[int, int], deque] = defaultdict(deque)

    pair_buffers: Dict[Tuple[str, str], List[Tuple[float, float, int, HtsRecord, HtsRecord]]] = defaultdict(list)
    pair_collapsed: Dict[Tuple[str, str], List[Tuple[float, float, int, HtsRecord, HtsRecord, int]]] = defaultdict(list)
    pair_active_win: Dict[Tuple[str, str], Tuple[float, Tuple[float, float, int, HtsRecord, HtsRecord], int]] = {}
    pair_seen: Dict[Tuple[str, str], Dict[Tuple[str, str, str, str], float]] = defaultdict(dict)

    def _flush_pair_buffer(pkey: Tuple[str, str], safe_cutoff_ts: Optional[float]):
        buf = pair_buffers.get(pkey)
        if not buf:
            return
        buf.sort(key=lambda x: (x[0], x[1], x[2]))
        if safe_cutoff_ts is not None:
            cutoff_idx = bisect.bisect_right([x[0] for x in buf], safe_cutoff_ts)
            ready = buf[:cutoff_idx]
            pair_buffers[pkey] = buf[cutoff_idx:]
        else:
            ready = buf
            pair_buffers[pkey] = []

        if not ready:
            return

        if not collapse_bursts:
            out_list = pair_collapsed[pkey]
            for item in ready:
                out_list.append((item[0], item[1], item[2], item[3], item[4], 1))
            return

        active = pair_active_win.get(pkey)
        out_list = pair_collapsed[pkey]
        for item in ready:
            cur_ts, cur_dist, cur_diff, r1, r2 = item
            if active is None:
                active = (cur_ts, item, 1)
                continue
            win_start, best_item, cnt = active
            if (cur_ts - win_start) <= max_seconds + 1e-6:
                cnt += 1
                if (cur_dist, cur_diff) < (best_item[1], best_item[2]):
                    best_item = item
                active = (win_start, best_item, cnt)
            else:
                out_list.append((best_item[0], best_item[1], best_item[2], best_item[3], best_item[4], cnt))
                active = (cur_ts, item, 1)
        pair_active_win[pkey] = active

    total_items = len(stream)
    for idx, (ts, ra) in enumerate(stream):
        if cancel_event is not None and (idx & 4095) == 0 and cancel_event.is_set():
            raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")
        if progress_pct_cb and (idx & 8191) == 0:
            progress_pct_cb(56.0 + 18.0 * (idx / total_items))

        while window and (ts - window[0][0]) > time_eps:
            _, ogy, ogx = window.popleft()
            cell_q = grid.get((ogy, ogx))
            if cell_q:
                cell_q.popleft()
                if not cell_q:
                    del grid[(ogy, ogx)]

        gy = int(math.floor(ra.lat * inv_lat_box))
        gx = int(math.floor(ra.lon * inv_lon_box))
        ra_lat = ra.lat
        ra_lon = ra.lon
        ra_num = ra.numara

        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                cell_recs = grid.get((gy + dy, gx + dx))
                if not cell_recs:
                    continue
                for rb_ts, rb in cell_recs:
                    if ra_num == rb.numara:
                        continue
                    if abs(ra_lat - rb.lat) > lat_box or abs(ra_lon - rb.lon) > lon_box:
                        continue
                    dist_m = haversine_meters(ra_lat, ra_lon, rb.lat, rb.lon)
                    if dist_m <= max_distance_m:
                        if ra_num < rb.numara:
                            r1, r2 = ra, rb
                        else:
                            r1, r2 = rb, ra
                        pkey = (r1.numara, r2.numara)
                        seen_key = (r1.tarih_str, r1.baz_raw, r2.tarih_str, r2.baz_raw)
                        pset = pair_seen[pkey]
                        if seen_key in pset:
                            continue
                        pset[seen_key] = ts

                        min_ts = rb_ts if rb_ts <= ts else ts
                        diff_sec = int(round(ts - rb_ts))
                        dist_r = round(dist_m, 1)
                        pbuf = pair_buffers[pkey]
                        pbuf.append((min_ts, dist_r, diff_sec, r1, r2))
                        if len(pbuf) >= 512:
                            _flush_pair_buffer(pkey, ts - max_seconds - 1.0)
                            if len(pset) > 4096:
                                expired = [k for k, t_seen in pset.items() if ts - t_seen > time_eps]
                                for k in expired:
                                    del pset[k]

        window.append((ts, gy, gx))
        grid[(gy, gx)].append((ts, ra))

    matches: List[Dict[str, Any]] = []
    all_pkeys = set(pair_buffers.keys()) | set(pair_active_win.keys()) | set(pair_collapsed.keys())
    for pkey in all_pkeys:
        _flush_pair_buffer(pkey, None)
        active = pair_active_win.get(pkey)
        if active is not None:
            _, best_item, cnt = active
            pair_collapsed[pkey].append(
                (best_item[0], best_item[1], best_item[2], best_item[3], best_item[4], cnt)
            )
        for _, dist_r, diff_sec, r1, r2, cnt in pair_collapsed[pkey]:
            m = _build_proximity_match_dict(r1, r2, dist_r, diff_sec, directory)
            m["pencere_sinyal_sayisi"] = cnt
            matches.append(m)

    matches.sort(key=lambda x: (x["_dt"], x["mesafe_m"], x["zaman_farki_sn"], x["numara_1"], x["numara_2"]))
    return matches


def summarize_common_baz_pairs(
    target_common_baz: List[Dict[str, Any]],
    directory: PhoneDirectory,
) -> List[Dict[str, Any]]:
    """Ortak baz detay eşleşmelerini hedef çiftleri bazında çoktan aza saydırıp özetler."""
    if not target_common_baz:
        return []

    by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for m in target_common_baz:
        n1, n2 = m["numara_1"], m["numara_2"]
        if n1 > n2:
            n1, n2 = n2, n1
        key = (n1, n2)
        st = by_pair.get(key)
        if st is None:
            st = {
                "numara_1": n1,
                "isim_1": directory.get_name(n1) or m.get("isim_1", ""),
                "numara_2": n2,
                "isim_2": directory.get_name(n2) or m.get("isim_2", ""),
                "pencere_sayisi": 0,
                "ham_sinyal_toplami": 0,
                "ayni_baz_sayisi": 0,
                "gunler": set(),
                "min_mesafe": m["mesafe_m"],
                "toplam_mesafe": 0.0,
                "first_dt": m["_dt"],
                "last_dt": m["_dt"],
                "first_str": m["tarih_1"],
                "last_str": m["tarih_1"],
                "baz_sayac": Counter(),
            }
            by_pair[key] = st

        st["pencere_sayisi"] += 1
        st["ham_sinyal_toplami"] += int(m.get("pencere_sinyal_sayisi", 1))
        dist = float(m["mesafe_m"])
        st["toplam_mesafe"] += dist
        if dist < st["min_mesafe"]:
            st["min_mesafe"] = dist
        if dist == 0.0 or (m["baz_1"] and m["baz_1"] == m["baz_2"]):
            st["ayni_baz_sayisi"] += 1

        dt = m.get("_dt")
        if dt is not None:
            st["gunler"].add(dt.date())
            if st["first_dt"] is None or dt < st["first_dt"]:
                st["first_dt"] = dt
                st["first_str"] = m["tarih_1"]
            if st["last_dt"] is None or dt > st["last_dt"]:
                st["last_dt"] = dt
                st["last_str"] = m["tarih_1"]

        b_label = m.get("baz_1") or m.get("baz_2")
        if b_label:
            short_b = b_label.split(" , ")[0].strip()
            if len(short_b) > 70:
                short_b = short_b[:67] + "..."
            st["baz_sayac"][short_b] += 1

    rows: List[Dict[str, Any]] = []
    for st in by_pair.values():
        cnt = st["pencere_sayisi"]
        top_bazlar = " | ".join(f"{b} ({c} kez)" for b, c in st["baz_sayac"].most_common(3))
        rows.append({
            "numara_1": st["numara_1"],
            "isim_1": st["isim_1"],
            "numara_2": st["numara_2"],
            "isim_2": st["isim_2"],
            "birliktelik_sayisi": cnt,
            "toplam_ham_sinyal": st["ham_sinyal_toplami"],
            "farkli_gun_sayisi": len(st["gunler"]),
            "ayni_baz_sayisi": st["ayni_baz_sayisi"],
            "en_yakin_mesafe_m": round(st["min_mesafe"], 1),
            "ortalama_mesafe_m": round(st["toplam_mesafe"] / cnt, 1) if cnt else 0.0,
            "ilk_tarih": st["first_str"],
            "ilk_dt": st["first_dt"],
            "son_tarih": st["last_str"],
            "son_dt": st["last_dt"],
            "en_sik_bazlar": top_bazlar,
        })

    rows.sort(
        key=lambda x: (
            -x["birliktelik_sayisi"],
            -x["farkli_gun_sayisi"],
            x["en_yakin_mesafe_m"],
            x["numara_1"],
            x["numara_2"],
        )
    )
    return rows


def analyze_common_baz(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
    config: AnalysisConfig,
    cancel_event=None,
    progress_pct_cb: Optional[Callable[[float], None]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    1) Sadece hedef numaraların kendi baz sinyalleri (NUMARA == Hedef) arasındaki <=X dk <=Y m ortak bazları,
    2) Hedef numaraların kendi aralarındaki doğrudan görüşmelerde Arayan->Aranan baz/mesafe karşılaştırmasını,
    3) İsteğe bağlı (compute_cross_baz=True) dosyalar arası yakın baz eşleşmelerini üretir.
    """
    max_sec = config.max_minutes * 60.0
    max_dist = config.max_distance_m

    need_target_common_baz = config.run_ortak_baz_detay or config.run_ortak_baz_saydirilmis
    need_direct_calls = config.run_kendi_aralarinda_detay

    # 1. Hedef numaraların kendi konum kayıtları (SADECE NUMARA == Hedef Numara)
    target_common_baz: List[Dict[str, Any]] = []
    if need_target_common_baz:
        by_target_own: Dict[str, List[HtsRecord]] = defaultdict(list)
        for pf in parsed_files:
            for rec in pf.records:
                if not config.include_gprs and rec.is_internet:
                    continue
                if not rec.has_coords or rec.dt is None:
                    continue
                if rec.numara not in directory.target_numbers:
                    continue
                if "YÖNLENDİRME" in tr_upper(rec.tip):
                    continue
                by_target_own[rec.numara].append(rec)

        if len(by_target_own) >= 2:
            deduped_by_target = {t: _dedup_target_stream(recs) for t, recs in by_target_own.items()}
            target_common_baz = _find_multi_target_proximity_fast(
                deduped_by_target,
                max_seconds=max_sec,
                max_distance_m=max_dist,
                directory=directory,
                collapse_bursts=config.collapse_baz_bursts,
                cancel_event=cancel_event,
                progress_pct_cb=progress_pct_cb,
            )

    # 2. Hedef numaraların birbiriyle yaptığı doğrudan görüşmelerde Arayan -> Aranan baz ve mesafe tablosu
    direct_target_calls_baz: List[Dict[str, Any]] = []
    if need_direct_calls:
        direct_calls_by_time: List[HtsRecord] = []
        for pf in parsed_files:
            for rec in pf.records:
                if rec.is_internet:
                    continue
                if (
                    rec.numara in directory.target_numbers
                    and rec.diger_numara in directory.target_numbers
                    and rec.numara != rec.diger_numara
                ):
                    direct_calls_by_time.append(rec)

        used_indices: Set[int] = set()
        direct_calls_by_time.sort(key=lambda x: (x.dt is None, x.dt or datetime.min))
        n_direct = len(direct_calls_by_time)

        for idx1, r1 in enumerate(direct_calls_by_time):
            if cancel_event is not None and (idx1 & 4095) == 0 and cancel_event.is_set():
                raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")
            if idx1 in used_indices or r1.dt is None:
                continue
            r1_dt = r1.dt
            partner_rec: Optional[HtsRecord] = None
            for idx2 in range(idx1 + 1, n_direct):
                if idx2 in used_indices:
                    continue
                r2 = direct_calls_by_time[idx2]
                if r2.dt is None:
                    break
                if (r2.dt - r1_dt).total_seconds() > 5.0:
                    break
                if {r1.numara, r1.diger_numara} == {r2.numara, r2.diger_numara}:
                    used_indices.add(idx2)
                    if r1.numara != r2.numara and partner_rec is None:
                        partner_rec = r2

            used_indices.add(idx1)

            # Yön netleştirme: Arayan / Gönderen solda, Aranan / Alıcı sağda
            t1_up = (r1.tip or "").upper()
            if "ARANDI" in t1_up or "ALDI" in t1_up:
                caller_no = r1.diger_numara
                callee_no = r1.numara
                caller_rec = partner_rec
                callee_rec = r1
            else:
                caller_no = r1.numara
                callee_no = r1.diger_numara
                caller_rec = r1
                callee_rec = partner_rec

            dist_m = None
            ortak_baz_durumu = "Karşı Taraf Baz Bilgisi Yok"
            caller_loc_ok = bool(caller_rec and "YÖNLENDİRME" not in tr_upper(caller_rec.tip))
            callee_loc_ok = bool(callee_rec and "YÖNLENDİRME" not in tr_upper(callee_rec.tip))
            if (
                caller_loc_ok
                and callee_loc_ok
                and caller_rec.has_coords
                and callee_rec.has_coords
            ):
                dist_m = round(
                    haversine_meters(caller_rec.lat, caller_rec.lon, callee_rec.lat, callee_rec.lon),
                    1,
                )
                if dist_m <= max_dist:
                    ortak_baz_durumu = f"ORTAK BAZ ({dist_m} m <= {int(max_dist)} m)"
                else:
                    ortak_baz_durumu = f"Farklı Konum ({round(dist_m / 1000.0, 2)} km)"

            action_label = _format_direct_action_label(r1.tip, r1.sure_sn)
            caller_baz = (
                caller_rec.baz_raw
                if caller_loc_ok
                else ("(Yönlendirme - Hedefin Baz Bilgisi Yok)" if caller_rec else "(Hedefin BAZ dosyası yüklenmedi)")
            )
            callee_baz = (
                callee_rec.baz_raw
                if callee_loc_ok
                else ("(Yönlendirme - Hedefin Baz Bilgisi Yok)" if callee_rec else "(Hedefin BAZ dosyası yüklenmedi)")
            )
            caller_lat = caller_rec.lat if (caller_loc_ok and caller_rec.has_coords) else None
            caller_lon = caller_rec.lon if (caller_loc_ok and caller_rec.has_coords) else None
            callee_lat = callee_rec.lat if (callee_loc_ok and callee_rec.has_coords) else None
            callee_lon = callee_rec.lon if (callee_loc_ok and callee_rec.has_coords) else None
            caller_coord = (
                f"{caller_lat}, {caller_lon}"
                if (caller_lat is not None and caller_lon is not None)
                else ""
            )
            callee_coord = (
                f"{callee_lat}, {callee_lon}"
                if (callee_lat is not None and callee_lon is not None)
                else ""
            )
            caller_imei = caller_rec.imei if caller_loc_ok else ""
            callee_imei = callee_rec.imei if callee_loc_ok else ""

            direct_target_calls_baz.append({
                "tarih": r1.tarih_str,
                "dt": r1.dt,
                "islem_yonu": action_label,
                "sure": r1.sure_str,
                "sure_sn": r1.sure_sn,
                "arayan_no": caller_no,
                "arayan_isim": directory.get_name(caller_no),
                "arayan_imei": caller_imei,
                "arayan_baz": caller_baz,
                "arayan_lat": caller_lat,
                "arayan_lon": caller_lon,
                "arayan_koordinat": caller_coord,
                "aranan_no": callee_no,
                "aranan_isim": directory.get_name(callee_no),
                "aranan_imei": callee_imei,
                "aranan_baz": callee_baz,
                "aranan_lat": callee_lat,
                "aranan_lon": callee_lon,
                "aranan_koordinat": callee_coord,
                "hedef_1": caller_no,
                "isim_1": directory.get_name(caller_no),
                "tip_1": action_label,
                "imei_1": caller_imei,
                "baz_1": caller_baz,
                "koordinat_1": caller_coord,
                "hedef_2": callee_no,
                "isim_2": directory.get_name(callee_no),
                "imei_2": callee_imei,
                "baz_2": callee_baz,
                "koordinat_2": callee_coord,
                "mesafe_m": dist_m if dist_m is not None else "",
                "durum": ortak_baz_durumu,
            })

        # Q7 Sıralama Kuralı: Önce Hedef Numara (Arayan), sonra Tarih (Eskiden Yeniye)
        direct_target_calls_baz.sort(
            key=lambda x: (
                x["arayan_no"],
                x["dt"] is None,
                x["dt"] or datetime.min,
                x["aranan_no"],
            )
        )

    # 3. İsteğe bağlı dosyalar arası (BAZ/KBAZ) yakın baz eşleşmeleri (varsayılan: kapalı)
    cross_file_common_baz: List[Dict[str, Any]] = []
    if config.compute_cross_baz:
        by_file_target: Dict[str, List[HtsRecord]] = defaultdict(list)
        for pf in parsed_files:
            for rec in pf.records:
                if not config.include_gprs and rec.is_internet:
                    continue
                if "YÖNLENDİRME" in tr_upper(rec.tip):
                    continue
                if rec.has_coords and rec.dt is not None:
                    key = rec.target_no or rec.source_file
                    by_file_target[key].append(rec)

        file_targets = sorted(by_file_target.keys())
        for i in range(len(file_targets)):
            for j in range(i + 1, len(file_targets)):
                ft1, ft2 = file_targets[i], file_targets[j]
                pairs = _find_proximity_pairs(
                    by_file_target[ft1],
                    by_file_target[ft2],
                    max_sec,
                    max_dist,
                    directory,
                    require_different_numara=False,
                    collapse_bursts=config.collapse_baz_bursts,
                    require_target_in_pair=(
                        directory.target_numbers if config.only_target_centric_cross_baz else None
                    ),
                )
                cross_file_common_baz.extend(pairs)

        cross_file_common_baz.sort(key=lambda x: (x["_dt"], x["mesafe_m"]))

    return target_common_baz, direct_target_calls_baz, cross_file_common_baz


def _classify_call_direction(tip: str, is_kbaz_inverted: bool) -> str:
    """
    İşlem tipini Hedef Numara açısından sınıflandırır:
    'giden_arama', 'gelen_arama', 'mesaj', 'sth_diger'
    Not: KBAZ dosyasında NUMARA karşı taraf, DİĞER NUMARA hedef olduğu için
    '507... Arandı 534...' kaydı aslında 534... hedefinin 507...'yi ARADIĞI (giden_arama) anlamına gelir.
    """
    t = tip.upper()
    if "MESAJ" in t or "SMS" in t or "MMS" in t:
        return "mesaj"
    if "ARANDI" in t:
        return "giden_arama" if is_kbaz_inverted else "gelen_arama"
    if "ARADI" in t:
        return "gelen_arama" if is_kbaz_inverted else "giden_arama"
    return "sth_diger"


def _clean_forwarding_party_meta(
    raw_meta: str,
    cands: List[str],
    directory: PhoneDirectory,
    is_tc: bool = False,
) -> str:
    """
    Yönlendirme satırlarındaki ('Kayıt Bulunamadı - ÖRNEK KİŞİ' gibi) bileşik isim/TC
    bilgilerinden anlamsız yer tutucuları temizler; boş kalırsa rehberden tamamlar.
    """
    cleaned = clean_meta_text(raw_meta)
    if cleaned:
        if " - " in cleaned:
            parts = [
                p.strip()
                for p in cleaned.split(" - ")
                if tr_upper(p.strip()) not in _PLACEHOLDER_META_TOKENS
            ]
            if parts:
                return " / ".join(parts)
        else:
            return cleaned

    fallback_parts: List[str] = []
    seen_vals: Set[str] = set()
    for c in cands:
        val = directory.get_tc(c) if is_tc else directory.get_name(c)
        if val and val not in seen_vals:
            seen_vals.add(val)
            fallback_parts.append(val)
    return " / ".join(fallback_parts)


def analyze_contacts(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
    config: Optional[AnalysisConfig] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Hedef numaraların iletişim kurduğu numaraları BTK/Excel Özet Tablo (Pivot) mantığıyla
    birebir uyumlu şekilde çoktan aza saydırır ve sıralar:
    - Dosya içi hiçbir satır (LTE CSFB / handover vb.) silinmez; ham CDR satır sayısı korunur.
    - Hedefin BAZ dosyası yüklüyse yalnızca BAZ dosyası sayılır (KBAZ tekrar eklenmez);
      yalnızca KBAZ yüklüyse KBAZ dosyasından sayılır.
    - Yönlendirme satırlarındaki çift numaralar (örn. 5001112233\\r5004445566) santral numarası
      altında yığılmadan kendi çift etiketiyle ayrıştırılır.
    """
    filter_service = config.filter_service_numbers if config is not None else False

    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }

    # (target_no, counterparty_key) -> istatistikler
    stats: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for pf in parsed_files:
        # Hedefin kendi BAZ dosyası mevcutsa aynı hedefin KBAZ ayna dosyasını çift sayımı önlemek için atla
        if pf.file_role == "KBAZ" and pf.sorgulanan_no in targets_with_baz_file:
            continue

        t_file = pf.sorgulanan_no
        for rec in pf.records:
            if rec.is_internet:
                continue

            tip_up = tr_upper(rec.tip)
            if pf.file_role == "BAZ":
                if t_file:
                    if rec.numara == t_file:
                        target_no = t_file
                        cp_raw = rec.diger_numara_raw
                        cp_norm = rec.diger_numara
                        inverted = False
                    elif (
                        rec.diger_numara == t_file
                        and "YÖNLENDİRME" not in tip_up
                        and "\r" not in rec.diger_numara_raw
                        and "\n" not in rec.diger_numara_raw
                    ):
                        target_no = t_file
                        cp_raw = rec.numara_raw
                        cp_norm = rec.numara
                        inverted = True
                    else:
                        continue
                else:
                    target_no = rec.numara
                    cp_raw = rec.diger_numara_raw
                    cp_norm = rec.diger_numara
                    inverted = False
            else:
                if t_file:
                    if rec.diger_numara == t_file:
                        target_no = t_file
                        cp_raw = rec.numara_raw
                        cp_norm = rec.numara
                        inverted = True
                    elif (
                        rec.numara == t_file
                        and "YÖNLENDİRME" not in tip_up
                        and "\r" not in rec.numara_raw
                        and "\n" not in rec.numara_raw
                    ):
                        target_no = t_file
                        cp_raw = rec.diger_numara_raw
                        cp_norm = rec.diger_numara
                        inverted = False
                    else:
                        continue
                else:
                    target_no = rec.diger_numara
                    cp_raw = rec.numara_raw
                    cp_norm = rec.numara
                    inverted = True

            is_forwarding_pair = False
            cands: List[str] = []
            if "\r" in cp_raw or "\n" in cp_raw:
                cands = extract_multi_phones(cp_raw)
                if len(cands) >= 2:
                    counterparty = f"{cands[0]} -> {cands[1]} (Yönlendirme)"
                    is_forwarding_pair = True
                else:
                    counterparty = cp_norm
            else:
                counterparty = cp_norm

            if not target_no or not counterparty:
                continue
            if not is_forwarding_pair and target_no == counterparty:
                continue

            cat = _classify_call_direction(rec.tip, inverted)

            key = (target_no, counterparty)
            if key not in stats:
                stats[key] = {
                    "target_no": target_no,
                    "counterparty": counterparty,
                    "is_forwarding_pair": is_forwarding_pair,
                    "custom_name": "",
                    "custom_tc": "",
                    "fallback_name": "",
                    "fallback_tc": "",
                    "total_count": 0,
                    "sesli_gorusme": 0,
                    "cevapsiz_arama": 0,
                    "giden_arama": 0,
                    "gelen_arama": 0,
                    "mesaj": 0,
                    "sth_sabit": 0,
                    "total_sure_sn": 0,
                    "first_dt": rec.dt,
                    "last_dt": rec.dt,
                    "first_str": rec.tarih_str,
                    "last_str": rec.tarih_str,
                    "sections": set(),
                }

            st = stats[key]
            st["total_count"] += 1
            st["total_sure_sn"] += rec.sure_sn

            if is_forwarding_pair:
                if not st["custom_name"]:
                    st["custom_name"] = _clean_forwarding_party_meta(
                        rec.isim, cands, directory, is_tc=False
                    )
                if not st["custom_tc"]:
                    st["custom_tc"] = _clean_forwarding_party_meta(
                        rec.tc_no, cands, directory, is_tc=True
                    )
            else:
                if not st["fallback_name"] and rec.isim:
                    st["fallback_name"] = rec.isim
                if not st["fallback_tc"] and rec.tc_no:
                    st["fallback_tc"] = rec.tc_no

            sec_short = rec.section.replace(" SORGU SONUÇLARI", "").replace("GÖRÜŞME", "").strip()
            st["sections"].add(sec_short)

            if cat == "mesaj":
                st["mesaj"] += 1
            else:
                if rec.sure_sn > 0:
                    st["sesli_gorusme"] += 1
                else:
                    st["cevapsiz_arama"] += 1

                if "STH" in rec.section.upper() or "SABİT" in rec.section.upper():
                    st["sth_sabit"] += 1
                elif cat == "giden_arama":
                    st["giden_arama"] += 1
                elif cat == "gelen_arama":
                    st["gelen_arama"] += 1
                else:
                    st["sth_sabit"] += 1

            if rec.dt is not None:
                if st["first_dt"] is None or rec.dt < st["first_dt"]:
                    st["first_dt"] = rec.dt
                    st["first_str"] = rec.tarih_str
                if st["last_dt"] is None or rec.dt > st["last_dt"]:
                    st["last_dt"] = rec.dt
                    st["last_str"] = rec.tarih_str

    # Hedef bazında gruplayıp her hedefin irtibatlarını çoktan aza sırala
    by_target: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for st in stats.values():
        cp = st["counterparty"]
        if not st["is_forwarding_pair"] and filter_service and is_service_or_short_number(
            cp, directory.get_tc(cp), st["total_sure_sn"], for_bridge=False
        ):
            continue
        by_target[st["target_no"]].append(st)

    contact_rankings: List[Dict[str, Any]] = []
    for target_no in sorted(by_target.keys()):
        t_list = by_target[target_no]
        t_list.sort(key=lambda x: (-x["total_count"], -x["total_sure_sn"], x["counterparty"]))
        target_name = directory.get_name(target_no)
        for rank_idx, item in enumerate(t_list, start=1):
            cp = item["counterparty"]
            if item["is_forwarding_pair"]:
                isim_cp = item["custom_name"]
                tc_cp = item["custom_tc"]
                num_turu = "Yönlendirme Kaydı"
            else:
                isim_cp = directory.get_name(cp) or item["fallback_name"]
                tc_cp = directory.get_tc(cp) or item["fallback_tc"]
                num_turu = classify_number_type(cp, tc_cp, directory.target_numbers)

            contact_rankings.append({
                "sira_no": rank_idx,
                "hedef_numara": target_no,
                "hedef_isim": target_name,
                "karsi_numara": cp,
                "karsi_isim": isim_cp,
                "karsi_tc": tc_cp,
                "numara_turu": num_turu,
                "hedef_mi": "EVET (Hedef Numara)" if cp in directory.target_numbers else "",
                "sesli_gorusme": item["sesli_gorusme"],
                "cevapsiz_arama": item["cevapsiz_arama"],
                "toplam_iletisim": item["total_count"],
                "giden_arama": item["giden_arama"],
                "gelen_arama": item["gelen_arama"],
                "mesaj_sms_mms": item["mesaj"],
                "sabit_sth": item["sth_sabit"],
                "toplam_sure_sn": item["total_sure_sn"],
                "toplam_sure_okunakli": format_duration_human(item["total_sure_sn"]),
                "ilk_iletisim": item["first_str"],
                "ilk_dt": item["first_dt"],
                "son_iletisim": item["last_str"],
                "son_dt": item["last_dt"],
                "kaynak_tablolar": ", ".join(sorted(item["sections"])),
            })

    # Ortak İrtibat (Köprü Numara) Analizi: Yalnızca en az 2 farklı hedef numarayla görüşen 3. şahıs numaralar
    cp_to_targets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for st in stats.values():
        if st["is_forwarding_pair"]:
            continue
        cp_to_targets[st["counterparty"]].append(st)

    common_contacts: List[Dict[str, Any]] = []
    for cp, t_items in cp_to_targets.items():
        if cp in directory.target_numbers:
            continue
        distinct_targets = {x["target_no"] for x in t_items}
        if len(distinct_targets) < 2:
            continue

        total_calls = sum(x["total_count"] for x in t_items)
        total_dur = sum(x["total_sure_sn"] for x in t_items)
        if filter_service and is_service_or_short_number(
            cp, directory.get_tc(cp), total_dur, for_bridge=True
        ):
            continue

        detay_parts = []
        first_dt_cp: Optional[datetime] = None
        last_dt_cp: Optional[datetime] = None
        first_str_cp = ""
        last_str_cp = ""
        for x in sorted(t_items, key=lambda i: i["target_no"]):
            t_name = directory.get_name(x["target_no"])
            t_label = f"{x['target_no']} ({t_name})" if t_name else x["target_no"]
            detay_parts.append(
                f"{t_label}: {x['total_count']} kez ({x['total_sure_sn']} sn)"
            )
            if x["first_dt"] is not None and (first_dt_cp is None or x["first_dt"] < first_dt_cp):
                first_dt_cp = x["first_dt"]
                first_str_cp = x["first_str"]
            if x["last_dt"] is not None and (last_dt_cp is None or x["last_dt"] > last_dt_cp):
                last_dt_cp = x["last_dt"]
                last_str_cp = x["last_str"]
        common_contacts.append({
            "ortak_numara": cp,
            "isim": directory.get_name(cp),
            "tc_no": directory.get_tc(cp),
            "nitelik": f"{len(distinct_targets)} Hedefin Ortak İrtibatı (Köprü)",
            "gorustugu_hedef_sayisi": len(distinct_targets),
            "toplam_iletisim": total_calls,
            "toplam_sure_sn": total_dur,
            "toplam_sure_okunakli": format_duration_human(total_dur),
            "ilk_iletisim": first_str_cp,
            "ilk_dt": first_dt_cp,
            "son_iletisim": last_str_cp,
            "son_dt": last_dt_cp,
            "hedef_bazli_detay": " | ".join(detay_parts),
        })

    common_contacts.sort(
        key=lambda x: (
            -x["gorustugu_hedef_sayisi"],
            -x["toplam_iletisim"],
            -x["toplam_sure_sn"],
        )
    )
    return contact_rankings, common_contacts


def _is_placeholder_baz(baz_raw: str, has_coords: bool) -> bool:
    """Boş, 'Kayıt Bulunamadı', '::Bulunamadı' ve salt VoWiFi IP ifadelerini ayırt eder."""
    b = (baz_raw or "").strip()
    if not b:
        return True
    b_up = tr_upper(b)
    if b_up in ("NONE", "YOK", "KAYIT BULUNAMADI", "BULUNAMADI", "-", "NULL", "NAN"):
        return True
    if ":" in b_up and all(
        seg.strip() in ("", "BULUNAMADI", "KAYIT BULUNAMADI", "YOK") for seg in b_up.split(":")
    ):
        return True
    if not has_coords and IPV4_PORT_REGEX.fullmatch(b):
        return True
    return False


def analyze_target_baz_counts(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
    config: Optional[AnalysisConfig] = None,
) -> List[Dict[str, Any]]:
    """
    Hedef numaraların bağlandığı baz istasyonlarını (SADECE NUMARA == Hedef) hiçbir satırı
    silmeden BTK Özet Tablo (Pivot) mantığıyla çoktan aza saydırır ve sıralar.
    CMK 135 uyarınca KBAZ dosyalarındaki karşı tarafa ait baz istasyonlarını hedefe mal etmez.
    """
    include_gprs = config.include_gprs if config is not None else True
    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }

    # (target_no, baz_raw) -> sayaçlar ve meta veriler
    baz_stats: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for pf in parsed_files:
        for rec in pf.records:
            num = rec.numara
            if num not in directory.target_numbers:
                continue
            if num in targets_with_baz_file and pf.file_role != "BAZ":
                continue
            if not include_gprs and rec.is_internet:
                continue
            if _is_placeholder_baz(rec.baz_raw, rec.has_coords):
                continue

            key = (num, rec.baz_raw)
            if key not in baz_stats:
                baz_stats[key] = {
                    "target_no": num,
                    "baz_tam": rec.baz_raw,
                    "baz_id": rec.baz_id,
                    "baz_adres": rec.baz_adres,
                    "lat": rec.lat if rec.has_coords else None,
                    "lon": rec.lon if rec.has_coords else None,
                    "koordinat": f"{rec.lat}, {rec.lon}" if rec.has_coords else "",
                    "toplam_sinyal": 0,
                    "gsm_sinyal": 0,
                    "gprs_sinyal": 0,
                    "first_dt": rec.dt,
                    "last_dt": rec.dt,
                    "first_str": rec.tarih_str,
                    "last_str": rec.tarih_str,
                }
            st = baz_stats[key]
            st["toplam_sinyal"] += 1
            if rec.is_internet:
                st["gprs_sinyal"] += 1
            else:
                st["gsm_sinyal"] += 1
            if rec.dt is not None:
                if st["first_dt"] is None or rec.dt < st["first_dt"]:
                    st["first_dt"] = rec.dt
                    st["first_str"] = rec.tarih_str
                if st["last_dt"] is None or rec.dt > st["last_dt"]:
                    st["last_dt"] = rec.dt
                    st["last_str"] = rec.tarih_str

    by_target: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for st in baz_stats.values():
        by_target[st["target_no"]].append(st)

    rows: List[Dict[str, Any]] = []
    for target_no in sorted(directory.target_numbers):
        t_name = directory.get_name(target_no)
        t_list = by_target.get(target_no, [])
        if t_list:
            t_list.sort(key=lambda x: (-x["toplam_sinyal"], -x["gsm_sinyal"], x["baz_tam"]))
            partial_note = (
                ""
                if target_no in targets_with_baz_file
                else " [Not: Hedefin kendi BAZ dosyası yüklü değil; başka hedefin KBAZ dosyasından kısmi tespit]"
            )
            for rank_idx, item in enumerate(t_list, start=1):
                rows.append({
                    "sira_no": rank_idx,
                    "hedef_numara": target_no,
                    "hedef_isim": t_name,
                    "toplam_sinyal": item["toplam_sinyal"],
                    "gsm_sinyal": item["gsm_sinyal"],
                    "gprs_sinyal": item["gprs_sinyal"],
                    "baz_id": item["baz_id"] or item["baz_tam"],
                    "baz_adres": (item["baz_adres"] + partial_note).strip(),
                    "lat": item["lat"],
                    "lon": item["lon"],
                    "koordinat": item["koordinat"],
                    "ilk_tarih": item["first_str"],
                    "ilk_dt": item["first_dt"],
                    "son_tarih": item["last_str"],
                    "son_dt": item["last_dt"],
                    "baz_tam": item["baz_tam"],
                })
        else:
            rows.append({
                "sira_no": 1,
                "hedef_numara": target_no,
                "hedef_isim": t_name,
                "toplam_sinyal": 0,
                "gsm_sinyal": 0,
                "gprs_sinyal": 0,
                "baz_id": "KAYIT YOK",
                "baz_adres": "Hedefe Ait BAZ Dosyası Yüklenmedi (KBAZ dosyası karşı tarafın baz istasyonunu içerir)",
                "lat": None,
                "lon": None,
                "koordinat": "-",
                "ilk_tarih": "-",
                "ilk_dt": None,
                "son_tarih": "-",
                "son_dt": None,
                "baz_tam": "KAYIT YOK",
            })

    return rows


def _deduplicate_parsed_files(parsed_files: List[ParsedHtsFile]) -> List[ParsedHtsFile]:
    """
    Aynı BTK dışa aktarımının yanlışlıkla farklı klasörlerden iki kez eklenmesi durumunda
    çift sayımı önler; içerik veya tarih aralığı farklı olan bölünmüş dosyalara dokunmaz.
    """
    def _rec_sig(r: HtsRecord) -> Tuple[str, ...]:
        return (r.sira_no, r.numara_raw, r.tip, r.diger_numara_raw, r.tarih_str, r.sure_str, r.baz_raw)

    unique_files: List[ParsedHtsFile] = []
    seen_sigs: Set[Tuple[Any, ...]] = set()
    for pf in parsed_files:
        sub_sig = tuple(
            (s.numara, s.tc_kimlik_no, s.tam_ad, s.operator, s.abone_baslangic, s.sorgu_araligi)
            for s in pf.subscribers
        )
        if pf.records:
            sig: Tuple[Any, ...] = (
                pf.file_role,
                pf.sorgulanan_no,
                pf.sorgu_baslangic,
                pf.sorgu_bitis,
                pf.tespit_turu,
                len(pf.records),
                tuple(sorted(pf.section_counts.items())),
                _rec_sig(pf.records[0]),
                _rec_sig(pf.records[-1]),
            )
        else:
            sig = (
                pf.file_role,
                pf.sorgulanan_no,
                pf.sorgu_baslangic,
                pf.sorgu_bitis,
                pf.tespit_turu,
                0,
                sub_sig,
            )
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        unique_files.append(pf)
    return unique_files


def analyze_subscriber_notifications(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
    unreadable_files: Optional[List[ParsedHtsFile]] = None,
) -> List[Dict[str, Any]]:
    """
    Modül 1: Yüklenen tüm hedef numaralar için Abone Bildirim ve İletişim Var / Yok özeti üretir.
    0 kayıtlı boş BTK dosyaları da dahil tüm hedefleri raporlar; aynı abonenin parçalı sorgu
    aralıklarını tek satırda birleştirir, hat el değiştirdiyse devir dönemlerini korur.
    Okunamayan (0 bayt / şifreli) dosyalar varsa en üstte kırmızı uyarı satırı olarak gösterir.
    """
    warning_rows: List[Dict[str, Any]] = []
    for bad_pf in (unreadable_files or []):
        warning_rows.append({
            "hedef_numara": "OKUMA UYARISI",
            "ad_soyad": bad_pf.file_name,
            "tc_no": "",
            "abone_durumu": "HATA",
            "operator": "",
            "abone_baslangic": "",
            "abone_bitis": "",
            "iletisim_durumu": "DOSYA OKUNAMADI",
            "iletisim_notu": bad_pf.load_error or "Dosya okunamadı.",
            "yuklu_dosya_turleri": "Okunamayan Dosya",
            "gsm_sayisi": 0,
            "mesaj_sayisi": 0,
            "sabit_sth_sayisi": 0,
            "gprs_sayisi": 0,
            "kbaz_sayisi": 0,
            "toplam_kayit": 0,
            "ilk_iletisim": "",
            "ilk_dt": None,
            "son_iletisim": "",
            "son_dt": None,
            "sorgu_baslangic": "",
            "sorgu_baslangic_dt": None,
            "sorgu_bitis": "",
            "sorgu_bitis_dt": None,
            "anne_baba": "",
            "dogum_bilgisi": "",
            "adres": "",
            "talep_eden_makam": "",
            "dosyalar": bad_pf.file_name,
        })

    all_targets: Set[str] = set(directory.target_numbers)
    for pf in parsed_files:
        if pf.sorgulanan_no:
            all_targets.add(pf.sorgulanan_no)

    if not all_targets:
        return warning_rows

    by_target_files: Dict[str, List[ParsedHtsFile]] = defaultdict(list)
    for pf in parsed_files:
        t_no = pf.sorgulanan_no
        if t_no:
            by_target_files[t_no].append(pf)

    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }

    rows: List[Dict[str, Any]] = []
    for t_no in sorted(all_targets):
        t_files = by_target_files.get(t_no, [])
        has_baz = any(f.file_role == "BAZ" for f in t_files)
        has_kbaz = any(f.file_role == "KBAZ" for f in t_files)
        if has_baz and has_kbaz:
            dosya_turleri = "BAZ + KBAZ"
        elif has_baz:
            dosya_turleri = "Sadece BAZ"
        elif has_kbaz:
            dosya_turleri = "Sadece KBAZ"
        else:
            dosya_turleri = "Diğer Dosyalardan Tespit"

        makam_list: List[str] = []
        baslangic_list: List[str] = []
        bitis_list: List[str] = []
        sorgu_bas_dt: Optional[datetime] = None
        sorgu_bit_dt: Optional[datetime] = None
        file_names: List[str] = []

        gsm_cnt = 0
        sms_cnt = 0
        sth_cnt = 0
        gprs_cnt = 0
        baz_total = 0
        kbaz_total = 0
        first_dt: Optional[datetime] = None
        last_dt: Optional[datetime] = None
        first_str = ""
        last_str = ""

        # Abone bilgilerini kimlik/devir bazında tekilleştir
        merged_subs: Dict[Tuple[str, str, str, str, str, str], Dict[str, Any]] = {}

        for pf in t_files:
            file_names.append(pf.file_name)
            if pf.talep_eden_makam and pf.talep_eden_makam not in makam_list:
                makam_list.append(pf.talep_eden_makam)
            if pf.sorgu_baslangic and pf.sorgu_baslangic not in baslangic_list:
                baslangic_list.append(pf.sorgu_baslangic)
            if pf.sorgu_baslangic:
                _, sb_dt = parse_datetime_val(pf.sorgu_baslangic)
                if sb_dt is not None and (sorgu_bas_dt is None or sb_dt < sorgu_bas_dt):
                    sorgu_bas_dt = sb_dt
            if pf.sorgu_bitis and pf.sorgu_bitis not in bitis_list:
                bitis_list.append(pf.sorgu_bitis)
            if pf.sorgu_bitis:
                _, se_dt = parse_datetime_val(pf.sorgu_bitis)
                if se_dt is not None and (sorgu_bit_dt is None or se_dt > sorgu_bit_dt):
                    sorgu_bit_dt = se_dt

            for sub in pf.subscribers:
                s_num = sub.numara or t_no
                if s_num != t_no:
                    continue
                s_key = (
                    sub.tam_ad,
                    sub.tc_kimlik_no,
                    sub.operator,
                    sub.abone_baslangic,
                    sub.abone_bitis,
                    sub.durum,
                )
                ms = merged_subs.get(s_key)
                if ms is None:
                    merged_subs[s_key] = {
                        "numara": t_no,
                        "durum": sub.durum,
                        "ad_soyad": sub.tam_ad,
                        "tc_no": sub.tc_kimlik_no,
                        "anne_baba": " / ".join(p for p in (sub.anne_adi, sub.baba_adi) if p),
                        "dogum": " - ".join(p for p in (sub.dogum_tarihi, sub.dogum_yeri) if p),
                        "adres": sub.adres or " ".join(p for p in (sub.ilce, sub.il) if p),
                        "operator": sub.operator,
                        "abone_baslangic": sub.abone_baslangic,
                        "abone_bitis": sub.abone_bitis,
                        "sorgu_araliklari": [sub.sorgu_araligi] if sub.sorgu_araligi else [],
                    }
                else:
                    if sub.sorgu_araligi and sub.sorgu_araligi not in ms["sorgu_araliklari"]:
                        ms["sorgu_araliklari"].append(sub.sorgu_araligi)

            rec_count = len(pf.records)
            if pf.file_role == "BAZ":
                baz_total += rec_count
            else:
                kbaz_total += rec_count

            use_for_breakdown = (pf.file_role == "BAZ") or (t_no not in targets_with_baz_file)
            for rec in pf.records:
                if rec.dt is not None:
                    if first_dt is None or rec.dt < first_dt:
                        first_dt = rec.dt
                        first_str = rec.tarih_str
                    if last_dt is None or rec.dt > last_dt:
                        last_dt = rec.dt
                        last_str = rec.tarih_str
                if not use_for_breakdown:
                    continue
                sec_up = rec.section.upper()
                tip_up = rec.tip.upper()
                if rec.is_internet:
                    gprs_cnt += 1
                elif "MESAJ" in sec_up or "SMS" in tip_up or "MMS" in tip_up:
                    sms_cnt += 1
                elif "STH" in sec_up or "SABİT" in sec_up or "ULUSLARARASI" in sec_up:
                    sth_cnt += 1
                else:
                    gsm_cnt += 1

        total_any = baz_total + kbaz_total
        if total_any > 0:
            iletisim_durumu = "İLETİŞİM VAR"
            if has_baz and baz_total == 0 and kbaz_total > 0:
                iletisim_notu = "BAZ Boş; Yalnızca KBAZ Dosyasında Kayıt Mevcut"
            elif (gsm_cnt + sms_cnt + sth_cnt) == 0 and gprs_cnt > 0:
                iletisim_notu = "Yalnızca GPRS / İnternet Kaydı Mevcut"
            elif not has_baz and kbaz_total > 0:
                iletisim_notu = "Yalnızca KBAZ Dosyası Yüklü (Kayıt Mevcut)"
            else:
                iletisim_notu = "Ses / Mesaj / İletişim Kaydı Mevcut"
        else:
            iletisim_durumu = "İLETİŞİM YOK"
            iletisim_notu = "Sorgu Aralığında Hiçbir İletişim Kaydı Yok"

        sub_entries = list(merged_subs.values())
        if not sub_entries:
            sub_entries = [{
                "numara": t_no,
                "durum": "-",
                "ad_soyad": directory.get_name(t_no) or "Abone Kaydı Bulunamadı",
                "tc_no": directory.get_tc(t_no),
                "anne_baba": "",
                "dogum": "",
                "adres": "",
                "operator": "",
                "abone_baslangic": "",
                "abone_bitis": "",
                "sorgu_araliklari": [],
            }]

        for sub_idx, s_item in enumerate(sub_entries):
            rows.append({
                "hedef_numara": t_no,
                "ad_soyad": s_item["ad_soyad"],
                "tc_no": s_item["tc_no"],
                "abone_durumu": s_item["durum"],
                "operator": s_item["operator"],
                "abone_baslangic": s_item["abone_baslangic"],
                "abone_bitis": s_item["abone_bitis"],
                "iletisim_durumu": iletisim_durumu,
                "iletisim_notu": iletisim_notu if sub_idx == 0 else "Ek Abonelik / Devir Dönemi Kaydı",
                "yuklu_dosya_turleri": dosya_turleri,
                "gsm_sayisi": gsm_cnt,
                "mesaj_sayisi": sms_cnt,
                "sabit_sth_sayisi": sth_cnt,
                "gprs_sayisi": gprs_cnt,
                "kbaz_sayisi": kbaz_total,
                "toplam_kayit": total_any,
                "ilk_iletisim": first_str or "-",
                "ilk_dt": first_dt,
                "son_iletisim": last_str or "-",
                "son_dt": last_dt,
                "sorgu_baslangic": ", ".join(baslangic_list),
                "sorgu_baslangic_dt": sorgu_bas_dt,
                "sorgu_bitis": ", ".join(bitis_list),
                "sorgu_bitis_dt": sorgu_bit_dt,
                "anne_baba": s_item["anne_baba"],
                "dogum_bilgisi": s_item["dogum"],
                "adres": s_item["adres"],
                "talep_eden_makam": " | ".join(makam_list),
                "dosyalar": ", ".join(file_names),
            })

    rows.sort(
        key=lambda x: (
            0 if x["iletisim_durumu"] == "İLETİŞİM VAR" else 1,
            -x["toplam_kayit"],
            x["hedef_numara"],
        )
    )
    return warning_rows + rows


def build_inter_target_contact_rankings(
    contact_rankings: List[Dict[str, Any]],
    directory: PhoneDirectory,
) -> List[Dict[str, Any]]:
    """
    Modül 4: Tüm iletişim sıralamasından yalnızca hedef numaraların kendi aralarındaki
    iletişimlerini süzerek ayrı ve Pivot ile %100 tutarlı saydırılmış liste üretir.
    Q6 Sıralama Kuralı: Önce Hedef Numara, sonra o hedefin içinde Toplam İletişim (Çok->Az).
    """
    filtered: List[Dict[str, Any]] = []
    for item in contact_rankings:
        is_target_pair = bool(item.get("hedef_mi"))
        if not is_target_pair and item.get("numara_turu") == "Yönlendirme Kaydı":
            cands = extract_multi_phones(item.get("karsi_numara", "").replace(" (Yönlendirme)", "").replace(" -> ", "\n"))
            if any(c in directory.target_numbers and c != item["hedef_numara"] for c in cands):
                is_target_pair = True
        if is_target_pair:
            copy_item = dict(item)
            filtered.append(copy_item)

    filtered.sort(
        key=lambda x: (
            x["hedef_numara"],
            -x["toplam_iletisim"],
            -x["toplam_sure_sn"],
            x["karsi_numara"],
        )
    )
    per_target_rank: Dict[str, int] = defaultdict(int)
    for row in filtered:
        per_target_rank[row["hedef_numara"]] += 1
        row["sira_no"] = per_target_rank[row["hedef_numara"]]
    return filtered


def count_all_records_detail(
    parsed_files: List[ParsedHtsFile],
    include_gprs: bool = True,
) -> int:
    """Tüm İrtibat Detaylı tablosunda üretilecek tam kayıt sayısını RAM kullanmadan sayar."""
    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }
    total = 0
    for pf in parsed_files:
        if pf.file_role == "KBAZ" and pf.sorgulanan_no in targets_with_baz_file:
            continue
        if include_gprs:
            total += len(pf.records)
        else:
            total += sum(1 for r in pf.records if not r.is_internet)
    return total


def iter_all_records_detail(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
    include_gprs: bool = True,
    cancel_event=None,
) -> Iterator[Tuple[Tuple[Any, ...], str]]:
    """
    Modül 7: Hedeflerin tüm GSM, SMS/MMS, Sabit/STH ve isteğe bağlı GPRS/WAP kayıtlarını
    RAM'de yeni kopya biriktirmeden akışkan (streaming) üreteç olarak sunar.
    """
    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }
    by_target: Dict[str, List[ParsedHtsFile]] = defaultdict(list)
    for pf in parsed_files:
        if pf.file_role == "KBAZ" and pf.sorgulanan_no in targets_with_baz_file:
            continue
        key = pf.sorgulanan_no or pf.file_name
        by_target[key].append(pf)

    sira = 0
    for t_key in sorted(by_target.keys()):
        t_records: List[HtsRecord] = []
        for pf in by_target[t_key]:
            for rec in pf.records:
                if not include_gprs and rec.is_internet:
                    continue
                t_records.append(rec)

        t_records.sort(key=lambda r: (r.dt is None, r.dt or datetime.min, r.row_no))
        t_name_default = directory.get_name(t_key)

        for rec in t_records:
            sira += 1
            if cancel_event is not None and (sira & 8191) == 0 and cancel_event.is_set():
                raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")

            hedef_no = rec.target_no or t_key
            hedef_isim = directory.get_name(hedef_no) or t_name_default

            if rec.is_internet:
                karsi_no = ""
                karsi_isim = ""
                karsi_tc = ""
            else:
                cp_num = rec.diger_numara if rec.file_role == "BAZ" else rec.numara
                karsi_no = rec.diger_numara_raw if ("\r" in rec.diger_numara_raw or "\n" in rec.diger_numara_raw) else (rec.diger_numara or rec.diger_numara_raw)
                if rec.file_role == "KBAZ":
                    karsi_no = rec.numara_raw if ("\r" in rec.numara_raw or "\n" in rec.numara_raw) else (rec.numara or rec.numara_raw)
                karsi_isim = rec.isim or (directory.get_name(cp_num) if "YÖNLENDİRME" not in tr_upper(rec.tip) else "")
                karsi_tc = rec.tc_no or (directory.get_tc(cp_num) if "YÖNLENDİRME" not in tr_upper(rec.tip) else "")

            extra_ip = ""
            if rec.kaynak_ip or rec.hedef_ip or rec.erisilen_sayfa:
                ip_part = " -> ".join(p for p in (rec.kaynak_ip, rec.hedef_ip) if p)
                extra_ip = " | ".join(p for p in (ip_part, rec.erisilen_sayfa) if p)

            tarih_d, tarih_t = split_excel_dt(rec.dt if rec.dt is not None else rec.tarih_str)
            lat_val = round(rec.lat, 6) if rec.has_coords else None
            lon_val = round(rec.lon, 6) if rec.has_coords else None
            sec_short = rec.section.replace(" SORGU SONUÇLARI", "")

            style_kind = "normal"
            if not rec.is_internet and (
                rec.numara in directory.target_numbers and rec.diger_numara in directory.target_numbers and rec.numara != rec.diger_numara
            ):
                style_kind = "highlight"

            row_vals = (
                sira,
                hedef_no,
                hedef_isim,
                rec.file_role,
                sec_short,
                rec.numara_raw or rec.numara,
                rec.tip,
                karsi_no.replace("\r", " / ").replace("\n", " / ") if karsi_no else "",
                karsi_isim,
                karsi_tc,
                tarih_d,
                tarih_t,
                rec.sure_sn,
                rec.imei,
                rec.baz_raw,
                lat_val,
                lon_val,
                extra_ip,
                rec.source_file,
            )
            yield row_vals, style_kind


def analyze_imeis(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Üç katmanlı IMEI analizi:
    1) Hedef numaraların kullandığı IMEI'ler ve hedeflerin kendi aralarındaki ortak IMEI'ler
    2) Hedef (BAZ) ile Karşı Baz (KBAZ) ortak IMEI eşleşmeleri
    3) KBAZ ve tüm dosyalarda birden fazla farklı telefon numarasının ortak kullandığı tüm IMEI'ler
    """
    # (imei, numara) -> kullanım istatistikleri
    usage: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for pf in parsed_files:
        for rec in pf.records:
            if not rec.imei or not rec.numara:
                continue
            if "YÖNLENDİRME" in tr_upper(rec.tip):
                continue
            key = (rec.imei, rec.numara)
            if key not in usage:
                usage[key] = {
                    "imei": rec.imei,
                    "numara": rec.numara,
                    "count": 0,
                    "gsm_count": 0,
                    "gprs_count": 0,
                    "first_dt": rec.dt,
                    "last_dt": rec.dt,
                    "first_str": rec.tarih_str,
                    "last_str": rec.tarih_str,
                    "files": set(),
                    "roles": set(),
                }
            u = usage[key]
            u["count"] += 1
            if rec.is_internet:
                u["gprs_count"] += 1
            else:
                u["gsm_count"] += 1
            u["files"].add(rec.source_file)
            u["roles"].add(pf.file_role)
            if rec.dt is not None:
                if u["first_dt"] is None or rec.dt < u["first_dt"]:
                    u["first_dt"] = rec.dt
                    u["first_str"] = rec.tarih_str
                if u["last_dt"] is None or rec.dt > u["last_dt"]:
                    u["last_dt"] = rec.dt
                    u["last_str"] = rec.tarih_str

    # IMEI -> kullanan numaraların listesi
    imei_to_users: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for u in usage.values():
        imei_to_users[u["imei"]].append(u)

    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }

    # 1. Tablo: Hedef numaraların kullandığı IMEI cihazları ve ortak kullanım durumu
    target_imeis: List[Dict[str, Any]] = []
    for (imei, num), u in usage.items():
        if num in directory.target_numbers:
            other_users = [x for x in imei_to_users[imei] if x["numara"] != num]
            other_targets = [x for x in other_users if x["numara"] in directory.target_numbers]
            if other_targets:
                durum = "HEDEFLER ARASI ORTAK IMEI"
            elif other_users:
                durum = "BAZ - KBAZ ORTAK IMEI (Başka Numara da Kullanmış)"
            else:
                durum = "Sadece Bu Hedef Kullanmış"

            if num not in targets_with_baz_file:
                durum += " (Not: Hedefin kendi BAZ dosyası yüklü değil, karşı KBAZ'dan tespit edildi)"

            diger_kullananlar_str = ", ".join(
                f"{x['numara']} ({directory.get_name(x['numara']) or 'Bilinmiyor'})"
                for x in other_users
            )
            target_imeis.append({
                "hedef_numara": num,
                "hedef_isim": directory.get_name(num),
                "imei": imei,
                "ortak_durum": durum,
                "toplam_kullanim": u["count"],
                "gsm_kullanim": u["gsm_count"],
                "gprs_kullanim": u["gprs_count"],
                "ilk_tarih": u["first_str"],
                "ilk_dt": u["first_dt"],
                "son_tarih": u["last_str"],
                "son_dt": u["last_dt"],
                "diger_kullanan_numaralar": diger_kullananlar_str,
                "gectigi_dosyalar": ", ".join(sorted(u["files"])),
            })

    # Adım 9 (BUG-06 / CMK 135 Sıfır Adli Risk):
    # Yalnızca KBAZ dosyası yüklenmiş ve kendi BAZ/IMEI kaydı bulunmayan hedefler için
    # yanıltıcı sessiz/sıfır sonuç yerine açık adli bilgi satırı ekle.
    detected_targets = {x["hedef_numara"] for x in target_imeis}
    for t_num in sorted(directory.target_numbers):
        if t_num not in detected_targets:
            target_imeis.append({
                "hedef_numara": t_num,
                "hedef_isim": directory.get_name(t_num),
                "imei": "KAYIT YOK",
                "ortak_durum": "Hedefe Ait BAZ Dosyası Yüklenmedi (KBAZ dosyası karşı taraf IMEI kaydeder)",
                "toplam_kullanim": 0,
                "gsm_kullanim": 0,
                "gprs_kullanim": 0,
                "ilk_tarih": "-",
                "ilk_dt": None,
                "son_tarih": "-",
                "son_dt": None,
                "diger_kullanan_numaralar": "-",
                "gectigi_dosyalar": ", ".join(
                    sorted(pf.file_name for pf in parsed_files if pf.sorgulanan_no == t_num)
                ),
            })

    target_imeis.sort(
        key=lambda x: (
            0 if "ORTAK" in x["ortak_durum"] else (2 if x["imei"] == "KAYIT YOK" else 1),
            x["hedef_numara"],
            -x["toplam_kullanim"],
        )
    )

    # 2. Tablo: Hedef (BAZ) ile Karşı Baz (KBAZ) ortak IMEI incelemesi
    # Hem BAZ hem KBAZ dosyalarında geçen veya bir hedef numara ile başka bir numaranın ortak kullandığı IMEI'ler
    baz_kbaz_common_imeis: List[Dict[str, Any]] = []
    for imei, u_list in imei_to_users.items():
        all_roles = set().union(*(x["roles"] for x in u_list))
        has_target = any(x["numara"] in directory.target_numbers for x in u_list)
        distinct_nums = {x["numara"] for x in u_list}

        if ("BAZ" in all_roles and "KBAZ" in all_roles) or (has_target and len(distinct_nums) > 1):
            for x in sorted(u_list, key=lambda i: (-i["count"], i["numara"])):
                baz_kbaz_common_imeis.append({
                    "imei": imei,
                    "kullanan_numara": x["numara"],
                    "isim": directory.get_name(x["numara"]),
                    "tc_no": directory.get_tc(x["numara"]),
                    "kullanici_tipi": "HEDEF NUMARA" if x["numara"] in directory.target_numbers else "KARŞI TARAF (KBAZ)",
                    "farkli_numara_sayisi": len(distinct_nums),
                    "kullanim_sayisi": x["count"],
                    "ilk_tarih": x["first_str"],
                    "son_tarih": x["last_str"],
                    "gectigi_dosyalar": ", ".join(sorted(x["files"])),
                })

    baz_kbaz_common_imeis.sort(key=lambda x: (-x["farkli_numara_sayisi"], x["imei"], -x["kullanim_sayisi"]))

    # 3. Tablo: Tüm dosyalarda (KBAZ içi ve KBAZ'lar arası dahil) >1 farklı numaranın ortak kullandığı tüm IMEI'ler
    all_shared_imeis: List[Dict[str, Any]] = []
    for imei, u_list in imei_to_users.items():
        distinct_nums = {x["numara"] for x in u_list}
        if len(distinct_nums) > 1:
            distinct_files = set().union(*(x["files"] for x in u_list))
            kapsam = (
                "Farklı Dosyalar Arası Ortak IMEI"
                if len(distinct_files) > 1
                else "Aynı Dosya (KBAZ) İçi Ortak IMEI"
            )
            for x in sorted(u_list, key=lambda i: (-i["count"], i["numara"])):
                all_shared_imeis.append({
                    "imei": imei,
                    "ortak_numara_sayisi": len(distinct_nums),
                    "kapsam": kapsam,
                    "numara": x["numara"],
                    "isim": directory.get_name(x["numara"]),
                    "tc_no": directory.get_tc(x["numara"]),
                    "kullanim_sayisi": x["count"],
                    "ilk_tarih": x["first_str"],
                    "son_tarih": x["last_str"],
                    "gectigi_dosyalar": ", ".join(sorted(x["files"])),
                })

    all_shared_imeis.sort(
        key=lambda x: (
            0 if "Farklı Dosyalar" in x["kapsam"] else 1,
            -x["ortak_numara_sayisi"],
            x["imei"],
            -x["kullanim_sayisi"],
        )
    )

    return target_imeis, baz_kbaz_common_imeis, all_shared_imeis


def analyze_unified_imeis(
    parsed_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
) -> List[Dict[str, Any]]:
    """
    Sekme 4 için birleşik Hedef ve BAZ-KBAZ Ortak IMEI tablosu üretir (ilk 14 hane esaslı).
    Hedeflerle ilgisi olmayan tekil KBAZ içi 3. şahıs cihaz tekrarlarını hariç tutar.
    """
    usage: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for pf in parsed_files:
        for rec in pf.records:
            if not rec.imei or not rec.numara:
                continue
            if "YÖNLENDİRME" in tr_upper(rec.tip):
                continue
            key = (rec.imei, rec.numara)
            if key not in usage:
                usage[key] = {
                    "imei": rec.imei,
                    "numara": rec.numara,
                    "count": 0,
                    "gsm_count": 0,
                    "gprs_count": 0,
                    "first_dt": rec.dt,
                    "last_dt": rec.dt,
                    "first_str": rec.tarih_str,
                    "last_str": rec.tarih_str,
                    "files": set(),
                }
            u = usage[key]
            u["count"] += 1
            if rec.is_internet:
                u["gprs_count"] += 1
            else:
                u["gsm_count"] += 1
            u["files"].add(rec.source_file)
            if rec.dt is not None:
                if u["first_dt"] is None or rec.dt < u["first_dt"]:
                    u["first_dt"] = rec.dt
                    u["first_str"] = rec.tarih_str
                if u["last_dt"] is None or rec.dt > u["last_dt"]:
                    u["last_dt"] = rec.dt
                    u["last_str"] = rec.tarih_str

    imei_to_users: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for u in usage.values():
        imei_to_users[u["imei"]].append(u)

    targets_with_baz_file: Set[str] = {
        pf.sorgulanan_no for pf in parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }

    unified_rows: List[Dict[str, Any]] = []
    detected_targets: Set[str] = set()

    for imei, u_list in imei_to_users.items():
        used_by_targets = {x["numara"] for x in u_list if x["numara"] in directory.target_numbers}
        distinct_nums = {x["numara"] for x in u_list}
        distinct_files = set().union(*(x["files"] for x in u_list))

        if len(used_by_targets) >= 2:
            oncelik = 1
            ortak_durum = "HEDEFLER ARASI ORTAK IMEI"
        elif len(used_by_targets) == 1 and len(distinct_nums) >= 2:
            oncelik = 2
            ortak_durum = "BAZ - KARŞI BAZ ORTAK IMEI"
        elif len(used_by_targets) == 0 and len(distinct_nums) >= 2 and len(distinct_files) >= 2:
            oncelik = 3
            ortak_durum = "FARKLI DOSYALAR ARASI (KBAZ) ORTAK IMEI"
        elif len(used_by_targets) == 1 and len(distinct_nums) == 1:
            oncelik = 4
            t_only = next(iter(used_by_targets))
            ortak_durum = "Sadece Bu Hedef Kullanmış"
            if t_only not in targets_with_baz_file:
                ortak_durum += " (Karşı KBAZ dosyasından tespit)"
        else:
            continue

        for x in u_list:
            num = x["numara"]
            is_target = num in directory.target_numbers
            if is_target:
                detected_targets.add(num)
            unified_rows.append({
                "imei": imei,
                "ortak_durum": ortak_durum,
                "farkli_numara_sayisi": len(distinct_nums),
                "numara": num,
                "isim": directory.get_name(num),
                "tc_no": directory.get_tc(num),
                "rol": "HEDEF ŞÜPHELİ" if is_target else "KARŞI TARAF (KBAZ)",
                "toplam_kullanim": x["count"],
                "gsm_kullanim": x["gsm_count"],
                "gprs_kullanim": x["gprs_count"],
                "ilk_tarih": x["first_str"],
                "ilk_dt": x["first_dt"],
                "son_tarih": x["last_str"],
                "son_dt": x["last_dt"],
                "gectigi_dosyalar": ", ".join(sorted(x["files"])),
                "_oncelik": oncelik,
            })

    for t_num in sorted(directory.target_numbers):
        if t_num not in detected_targets:
            unified_rows.append({
                "imei": "KAYIT YOK",
                "ortak_durum": "Hedefe Ait BAZ Dosyası Yüklenmedi (KBAZ karşı taraf IMEI tutar)",
                "farkli_numara_sayisi": 0,
                "numara": t_num,
                "isim": directory.get_name(t_num),
                "tc_no": directory.get_tc(t_num),
                "rol": "HEDEF ŞÜPHELİ",
                "toplam_kullanim": 0,
                "gsm_kullanim": 0,
                "gprs_kullanim": 0,
                "ilk_tarih": "-",
                "ilk_dt": None,
                "son_tarih": "-",
                "son_dt": None,
                "gectigi_dosyalar": ", ".join(
                    sorted(pf.file_name for pf in parsed_files if pf.sorgulanan_no == t_num)
                ),
                "_oncelik": 5,
            })

    unified_rows.sort(
        key=lambda x: (
            x["_oncelik"],
            -x["farkli_numara_sayisi"],
            x["imei"],
            0 if x["rol"] == "HEDEF ŞÜPHELİ" else 1,
            -x["toplam_kullanim"],
        )
    )
    return unified_rows


def split_shared_imeis(
    unified_imeis: List[Dict[str, Any]],
    directory: PhoneDirectory,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Birleşik ortak IMEI listesini iki net adli tabloya ayırır:
    - Modül 9 (target_shared_imeis): En az 2 farklı HEDEF şüpheli arasında ortak kullanılan IMEI'ler.
    - Modül 10 (baz_kbaz_shared_imeis): Hedef (BAZ) ile 3. şahıs (KBAZ) veya farklı KBAZ dosyaları arası ortak IMEI'ler.
    """
    by_imei: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in unified_imeis:
        if row["imei"] == "KAYIT YOK":
            continue
        by_imei[row["imei"]].append(row)

    target_shared: List[Dict[str, Any]] = []
    baz_kbaz_shared: List[Dict[str, Any]] = []

    for imei, group in by_imei.items():
        targets_in_group = [r for r in group if r["rol"] == "HEDEF ŞÜPHELİ"]
        others_in_group = [r for r in group if r["rol"] != "HEDEF ŞÜPHELİ"]

        if len(targets_in_group) >= 2:
            target_labels = [
                f"{r['numara']} ({r['isim']})" if r["isim"] else r["numara"]
                for r in targets_in_group
            ]
            other_labels = ", ".join(
                f"{r['numara']} ({r['isim'] or 'Bilinmiyor'})" for r in others_in_group
            )
            for r in targets_in_group:
                others_t = ", ".join(
                    lbl for r2, lbl in zip(targets_in_group, target_labels) if r2["numara"] != r["numara"]
                )
                target_shared.append({
                    "imei": imei,
                    "ortak_hedef_sayisi": len(targets_in_group),
                    "hedef_numara": r["numara"],
                    "hedef_isim": r["isim"],
                    "hedef_tc": r["tc_no"],
                    "ortak_kullanan_diger_hedefler": others_t,
                    "ayni_cihazi_kullanan_3_sahislar": other_labels,
                    "toplam_kullanim": r["toplam_kullanim"],
                    "gsm_kullanim": r["gsm_kullanim"],
                    "gprs_kullanim": r["gprs_kullanim"],
                    "ilk_tarih": r["ilk_tarih"],
                    "ilk_dt": r.get("ilk_dt"),
                    "son_tarih": r["son_tarih"],
                    "son_dt": r.get("son_dt"),
                    "gectigi_dosyalar": r["gectigi_dosyalar"],
                })

        if (len(targets_in_group) >= 1 and len(others_in_group) >= 1) or (
            len(targets_in_group) == 0 and len(group) >= 2
        ):
            for r in group:
                item = dict(r)
                item["_baz_kbaz_prio"] = 1 if len(targets_in_group) >= 1 else 2
                baz_kbaz_shared.append(item)

    target_shared.sort(
        key=lambda x: (-x["ortak_hedef_sayisi"], x["imei"], -x["toplam_kullanim"], x["hedef_numara"])
    )
    baz_kbaz_shared.sort(
        key=lambda x: (
            x["_baz_kbaz_prio"],
            -x["farkli_numara_sayisi"],
            x["imei"],
            0 if x["rol"] == "HEDEF ŞÜPHELİ" else 1,
            -x["toplam_kullanim"],
        )
    )
    return target_shared, baz_kbaz_shared


def _filter_parsed_files_by_date(
    parsed_files: List[ParsedHtsFile],
    date_start: Optional[datetime],
    date_end: Optional[datetime],
) -> List[ParsedHtsFile]:
    if date_start is None and date_end is None:
        return parsed_files
    filtered_list: List[ParsedHtsFile] = []
    for pf in parsed_files:
        recs = [
            rec for rec in pf.records
            if rec.dt is not None
            and (date_start is None or rec.dt >= date_start)
            and (date_end is None or rec.dt <= date_end)
        ]
        filtered_list.append(
            ParsedHtsFile(
                file_path=pf.file_path,
                file_name=pf.file_name,
                file_role=pf.file_role,
                talep_eden_makam=pf.talep_eden_makam,
                sorgulanan_no=pf.sorgulanan_no,
                sorgulanan_no_raw=pf.sorgulanan_no_raw,
                diger_no=pf.diger_no,
                sorgu_baslangic=pf.sorgu_baslangic,
                sorgu_bitis=pf.sorgu_bitis,
                tespit_turu=pf.tespit_turu,
                subscribers=pf.subscribers,
                records=recs,
                section_counts=pf.section_counts,
            )
        )
    return filtered_list


def analyze_nufus_cross_hts(
    working_files: List[ParsedHtsFile],
    directory: PhoneDirectory,
    nufus_docs: List[ParsedNufusDoc],
    contact_rankings: List[Dict[str, Any]],
    address_baz_comparisons: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Modül 13 (Q26 — 6 Çıktının Tamamı):
    PDF Nüfus Kayıt Örneğindeki tüm aile bireylerinin TC'lerini HTS kayıtlarıyla çapraz sorgular:
    1) Bilinmeyen / yeni keşfedilen hatlar dahil tüm telefon numaralarını bulur,
    2) Yakınlık derecesiyle birlikte İLETİŞİM VAR / YOK, adet, süre (sn) ve ilk/son tarih+saat üretir,
    3) Akraba TC'sine kayıtlı hatlarla Hedeflerin Ortak IMEI (14 hane) eşleşmesini yakalar,
    4) Doğrudan görüşme yoksa bile ortak 3. şahıs / diğer hedef (köprü) temasını tespit eder,
    5) Nüfus kaydındaki Yerleşim Yeri Adresi ↔ Hedefin en çok bağlandığı İl/İlçe/Baz uyum yüzdesini ekler.
    """
    if not nufus_docs:
        return []

    # 1. Tüm HTS verisinden TC -> Telefon Numaraları indeksi (yönlendirme satırları hariç)
    tc_to_phones: Dict[str, Set[str]] = defaultdict(set)
    for num, tc_val in directory.tcs.items():
        tc_digits = "".join(ch for ch in tc_val if ch.isdigit())
        if is_valid_tc(tc_digits) and num:
            tc_to_phones[tc_digits].add(num)

    for pf in working_files:
        for sub in pf.subscribers:
            s_num = sub.numara or pf.sorgulanan_no
            tc_d = "".join(ch for ch in (sub.tc_kimlik_no or "") if ch.isdigit())
            if is_valid_tc(tc_d) and s_num:
                tc_to_phones[tc_d].add(s_num)
        for rec in pf.records:
            if rec.is_internet or not rec.tc_no:
                continue
            if (
                "YÖNLENDİRME" in tr_upper(rec.tip)
                or "\r" in rec.diger_numara_raw
                or "\n" in rec.diger_numara_raw
                or "\r" in rec.numara_raw
                or "\n" in rec.numara_raw
            ):
                continue
            tc_d = "".join(ch for ch in rec.tc_no if ch.isdigit())
            if not is_valid_tc(tc_d):
                continue
            owner_num = rec.diger_numara if pf.file_role == "BAZ" else rec.numara
            if owner_num:
                tc_to_phones[tc_d].add(owner_num)

    # 2. IMEI (14 hane) -> Kullanan Numaralar indeksi
    num_to_imeis: Dict[str, Set[str]] = defaultdict(set)
    imei_to_targets: Dict[str, Set[str]] = defaultdict(set)
    for pf in working_files:
        for rec in pf.records:
            if not rec.imei or not rec.numara:
                continue
            if "YÖNLENDİRME" in tr_upper(rec.tip):
                continue
            num_to_imeis[rec.numara].add(rec.imei)
            if rec.numara in directory.target_numbers:
                imei_to_targets[rec.imei].add(rec.numara)

    # 3. İletişim kenarları: (target_no, counterparty_no) -> ranking satırı ve target -> tüm karşı numaralar
    edge_by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
    contacts_of_target: Dict[str, Set[str]] = defaultdict(set)
    targets_of_counterparty: Dict[str, Set[str]] = defaultdict(set)
    for cr in contact_rankings:
        if cr.get("numara_turu") in ("Yönlendirme Kaydı", "Servis / Kurumsal / Kısa Kod"):
            continue
        t_no = cr["hedef_numara"]
        cp_no = cr["karsi_numara"]
        edge_by_pair[(t_no, cp_no)] = cr
        contacts_of_target[t_no].add(cp_no)
        targets_of_counterparty[cp_no].add(t_no)

    # 4. Adres uyum özeti haritası: (tc, target_no) -> özet metin
    addr_summary_by_tc: Dict[str, str] = {}
    for ac in address_baz_comparisons:
        k_tc = ac.get("kisi_tc", "")
        if k_tc and k_tc not in addr_summary_by_tc:
            part = (
                f"İl ({ac['adres_il'] or '-'}): %{ac['il_uyum_yuzde']} | "
                f"İlçe ({ac['adres_ilce'] or '-'}): %{ac['ilce_uyum_yuzde']} | "
                f"Mahalle ({ac['adres_mahalle'] or '-'}): %{ac['mahalle_uyum_yuzde']}"
            )
            if ac.get("en_yakin_mesafe_m") is not None:
                part += f" | En Yakın Baz: {ac['en_yakin_mesafe_m']} m"
            addr_summary_by_tc[k_tc] = part

    # Hedef Ad -> Numara eşleşmesi (belge sahibini hedefe bağlamak için)
    name_to_targets: Dict[str, Set[str]] = defaultdict(set)
    for t_no in directory.target_numbers:
        nm = directory.get_name(t_no)
        if nm:
            name_to_targets[tr_ascii_fold(nm)].add(t_no)

    out_rows: List[Dict[str, Any]] = []
    for ndoc in nufus_docs:
        owner_targets: Set[str] = set()
        if ndoc.owner_tc and ndoc.owner_tc in tc_to_phones:
            owner_targets.update(p for p in tc_to_phones[ndoc.owner_tc] if p in directory.target_numbers)
        if not owner_targets and ndoc.owner_name:
            owner_targets.update(name_to_targets.get(tr_ascii_fold(ndoc.owner_name), set()))

        for p in ndoc.persons:
            discovered_phones = sorted(tc_to_phones.get(p.tc_kimlik_no, set()))
            phone_labels: List[str] = []
            for ph in discovered_phones:
                if ph in directory.target_numbers:
                    phone_labels.append(f"{ph} [Hedef Hat]")
                else:
                    phone_labels.append(f"{ph} [Tespit Edilen Hat]")

            # Tüm yüklü hedeflerle iletişim özeti (kendi hattıyla olan self-edge hariç)
            total_cnt = 0
            sesli_cnt = 0
            cevapsiz_cnt = 0
            giden_cnt = 0
            gelen_cnt = 0
            sms_cnt = 0
            total_dur_sn = 0
            first_dt: Optional[datetime] = None
            last_dt: Optional[datetime] = None
            contacted_targets_set: Set[str] = set()
            target_breakdown: List[str] = []

            for t_no in sorted(directory.target_numbers):
                for ph in discovered_phones:
                    if ph == t_no:
                        continue
                    cr = edge_by_pair.get((t_no, ph))
                    if cr is None:
                        continue
                    contacted_targets_set.add(t_no)
                    cnt = int(cr["toplam_iletisim"])
                    dur = int(cr["toplam_sure_sn"])
                    total_cnt += cnt
                    sesli_cnt += int(cr.get("sesli_gorusme", 0))
                    cevapsiz_cnt += int(cr.get("cevapsiz_arama", 0))
                    giden_cnt += int(cr.get("giden_arama", 0))
                    gelen_cnt += int(cr.get("gelen_arama", 0))
                    sms_cnt += int(cr.get("mesaj_sms_mms", 0))
                    total_dur_sn += dur
                    c_fdt = cr.get("ilk_dt")
                    c_ldt = cr.get("son_dt")
                    if c_fdt is not None and (first_dt is None or c_fdt < first_dt):
                        first_dt = c_fdt
                    if c_ldt is not None and (last_dt is None or c_ldt > last_dt):
                        last_dt = c_ldt
                    t_nm = directory.get_name(t_no)
                    t_lbl = f"{t_no} ({t_nm})" if t_nm else t_no
                    target_breakdown.append(f"{t_lbl} <-> {ph}: {cnt} kez ({dur} sn)")

            # Akraba ile Ortak IMEI kontrolü
            shared_imei_notes: List[str] = []
            for ph in discovered_phones:
                for im in sorted(num_to_imeis.get(ph, set())):
                    other_t = sorted(t for t in imei_to_targets.get(im, set()) if t != ph)
                    if other_t:
                        ot_lbl = ", ".join(
                            f"{t} ({directory.get_name(t)})" if directory.get_name(t) else t
                            for t in other_t
                        )
                        shared_imei_notes.append(f"{im} ({ph} <-> {ot_lbl})")
            ortak_imei_str = " | ".join(shared_imei_notes) if shared_imei_notes else "Yok"

            # Köprü / Dolaylı 3. Şahıs Teması kontrolü
            bridge_notes: List[str] = []
            if len(contacted_targets_set) >= 2:
                bridge_notes.append(f"KÖPRÜ AKRABA ({len(contacted_targets_set)} farklı hedefle doğrudan görüşmüş)")

            # Eğer akrabanın kendi HTS dosyası da yüklüyse (discovered_phones içinde hedef varsa) ortak 3. şahısları bul
            rel_loaded_targets = [ph for ph in discovered_phones if ph in contacts_of_target]
            if rel_loaded_targets and owner_targets:
                for rt in rel_loaded_targets:
                    for ot in sorted(owner_targets):
                        if rt == ot:
                            continue
                        common_3rd = sorted(
                            (contacts_of_target[rt] & contacts_of_target[ot]) - {rt, ot}
                        )
                        if common_3rd:
                            sample_3rd = ", ".join(
                                f"{c} ({directory.get_name(c)})" if directory.get_name(c) else c
                                for c in common_3rd[:4]
                            )
                            extra = f" (+{len(common_3rd) - 4})" if len(common_3rd) > 4 else ""
                            bridge_notes.append(f"Ortak 3. Şahıs ({len(common_3rd)} kişi): {sample_3rd}{extra}")

            # Belge sahibi hedefle doğrudan görüşmemiş ama başka bir hedefle görüşmüşse dolaylı temas
            if owner_targets and not (contacted_targets_set & owner_targets) and contacted_targets_set:
                via_lbl = ", ".join(
                    f"{t} ({directory.get_name(t)})" if directory.get_name(t) else t
                    for t in sorted(contacted_targets_set)
                )
                bridge_notes.append(f"Belge Sahibi Hedefle Doğrudan Yok; Diğer Hedef Üzerinden Temas: {via_lbl}")

            kopru_str = " | ".join(bridge_notes) if bridge_notes else "Yok"

            is_self_target = any(ph in directory.target_numbers for ph in discovered_phones)
            if total_cnt > 0:
                iletisim_durumu = "İLETİŞİM VAR"
            elif shared_imei_notes:
                iletisim_durumu = "İLETİŞİM YOK (ORTAK IMEI VAR!)"
            elif is_self_target and tr_ascii_fold(p.yakinlik) == "KENDISI":
                iletisim_durumu = "HEDEF ŞÜPHELİNİN KENDİSİ"
            else:
                iletisim_durumu = "İLETİŞİM YOK"

            out_rows.append({
                "belge_adi": ndoc.file_name,
                "belge_sahibi": f"{ndoc.owner_name} ({ndoc.owner_tc})".strip(" ()"),
                "yakinlik": p.yakinlik,
                "tc_no": p.tc_kimlik_no,
                "ad_soyad": p.tam_ad,
                "baba_ana": " / ".join(x for x in (p.baba_adi, p.ana_adi) if x),
                "dogum_bilgisi": " - ".join(x for x in (p.dogum_tarihi, p.dogum_yeri) if x),
                "hayat_durumu": p.durum,
                "tespit_edilen_hat_sayisi": len(discovered_phones),
                "tespit_edilen_hatlar": ", ".join(phone_labels) if phone_labels else "HTS Kayıtlarında Rastlanmadı",
                "iletisim_durumu": iletisim_durumu,
                "toplam_iletisim": total_cnt,
                "sesli_gorusme": sesli_cnt,
                "cevapsiz_arama": cevapsiz_cnt,
                "giden_arama": giden_cnt,
                "gelen_arama": gelen_cnt,
                "mesaj_sms_mms": sms_cnt,
                "toplam_sure_sn": total_dur_sn,
                "ilk_dt": first_dt,
                "son_dt": last_dt,
                "hedef_bazli_detay": " | ".join(target_breakdown) if target_breakdown else "-",
                "ortak_imei": ortak_imei_str,
                "kopru_temasi": kopru_str,
                "yerlesim_adresi": p.yerlesim_adresi,
                "adres_baz_uyumu": addr_summary_by_tc.get(p.tc_kimlik_no, "-"),
            })

    def _nufus_sort_prio(item: Dict[str, Any]) -> Tuple[Any, ...]:
        st = item["iletisim_durumu"]
        if st == "İLETİŞİM VAR":
            p_rank = 0
        elif "ORTAK IMEI" in st:
            p_rank = 1
        elif st == "HEDEF ŞÜPHELİNİN KENDİSİ":
            p_rank = 2
        else:
            p_rank = 3
        return (item["belge_sahibi"], p_rank, -item["toplam_iletisim"], item["ad_soyad"])

    out_rows.sort(key=_nufus_sort_prio)
    return out_rows


def run_full_analysis(
    parsed_files: List[ParsedHtsFile],
    config: Optional[AnalysisConfig] = None,
    progress_cb=None,
    cancel_event=None,
    progress_pct_cb: Optional[Callable[[float], None]] = None,
    nufus_pdf_paths: Optional[List[str]] = None,
    manual_address_overrides: Optional[Dict[str, Tuple[Optional[float], Optional[float], str, str]]] = None,
    extra_manual_addresses: Optional[List[AddressEntry]] = None,
) -> AnalysisResult:
    """Seçilen analiz modüllerini (çentikleri) sırasıyla çalıştırır ve AnalysisResult döner."""
    if config is None:
        config = AnalysisConfig()

    def _check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")

    _check_cancel()

    unreadable_files = [pf for pf in parsed_files if pf.load_error]
    auto_nufus_paths = [pf.file_path for pf in parsed_files if pf.is_nufus_pdf and not pf.load_error]
    repaired_files = [
        (pf.file_name, pf.repair_note)
        for pf in parsed_files
        if pf.repair_note and not pf.load_error
    ]
    valid_hts_inputs = [
        pf for pf in parsed_files if not pf.load_error and not pf.is_nufus_pdf
    ]

    unique_files = _deduplicate_parsed_files(valid_hts_inputs)

    if progress_cb:
        progress_cb("Abone ve numara rehberi oluşturuluyor...")
    directory = PhoneDirectory(unique_files)
    working_files = _filter_parsed_files_by_date(unique_files, config.date_start, config.date_end)
    targets_with_baz_file = {
        pf.sorgulanan_no for pf in working_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }
    _check_cancel()
    if progress_pct_cb:
        progress_pct_cb(56.0)

    all_nufus_paths: List[str] = []
    if nufus_pdf_paths:
        all_nufus_paths.extend(nufus_pdf_paths)
    if auto_nufus_paths:
        all_nufus_paths.extend(auto_nufus_paths)

    nufus_docs: List[ParsedNufusDoc] = []
    if all_nufus_paths:
        nufus_docs = parse_nufus_pdfs(all_nufus_paths, progress_cb=progress_cb)
    _check_cancel()

    # Modül 1: Hedef Abone Bildirim (İletişim Var / Yok + Okuma Uyarıları)
    subscriber_notifications: List[Dict[str, Any]] = []
    if config.run_abone_bildirim:
        if progress_cb:
            progress_cb("Hedef numaralar için Abone Bildirim (İletişim Var/Yok) tablosu hazırlanıyor...")
        subscriber_notifications = analyze_subscriber_notifications(
            working_files, directory, unreadable_files=unreadable_files
        )
    _check_cancel()

    # Modül 2, 3, 5: Ortak Baz ve Hedefler Arası Doğrudan Görüşmeler
    target_common_baz: List[Dict[str, Any]] = []
    target_common_baz_summary: List[Dict[str, Any]] = []
    direct_target_calls_baz: List[Dict[str, Any]] = []
    cross_file_common_baz: List[Dict[str, Any]] = []

    if (
        config.run_ortak_baz_detay
        or config.run_ortak_baz_saydirilmis
        or config.run_kendi_aralarinda_detay
        or config.export_kmz
        or config.compute_cross_baz
    ):
        if progress_cb:
            progress_cb(
                f"Ortak Baz / Hedefler Arası Görüşme analizi yapılıyor (<= {config.max_minutes:g} dk, <= {config.max_distance_m:g} m)..."
            )
        # KMZ haritası için ortak baz seçili değilse bile ortak baz katmanı verisini hesapla
        eff_cfg = config
        if config.export_kmz and not (config.run_ortak_baz_detay or config.run_ortak_baz_saydirilmis):
            from dataclasses import replace
            eff_cfg = replace(config, run_ortak_baz_detay=True)
        target_common_baz, direct_target_calls_baz, cross_file_common_baz = analyze_common_baz(
            working_files,
            directory,
            eff_cfg,
            cancel_event=cancel_event,
            progress_pct_cb=progress_pct_cb,
        )
        if config.run_ortak_baz_saydirilmis or config.export_kmz:
            target_common_baz_summary = summarize_common_baz_pairs(target_common_baz, directory)
    _check_cancel()
    if progress_pct_cb:
        progress_pct_cb(75.0)

    # Modül 4, 6, 12 (veya İrtibat Ağı HTML / Nüfus Çapraz Sorgu için gerekli olduğunda):
    contact_rankings: List[Dict[str, Any]] = []
    inter_target_contact_rankings: List[Dict[str, Any]] = []
    common_contacts: List[Dict[str, Any]] = []
    if (
        config.run_tum_irtibat_saydirilmis
        or config.run_kendi_aralarinda_saydirilmis
        or config.run_ortak_irtibatlar
        or config.export_network_html
        or bool(nufus_docs)
    ):
        if progress_cb:
            progress_cb("İletişim kurulan numaralar çoktan aza sıralanıyor...")
        contact_rankings, common_contacts = analyze_contacts(working_files, directory, config)
        if config.run_kendi_aralarinda_saydirilmis or config.export_network_html:
            inter_target_contact_rankings = build_inter_target_contact_rankings(
                contact_rankings, directory
            )
    _check_cancel()
    if progress_pct_cb:
        progress_pct_cb(80.0)

    # Modül 8 (veya KMZ Harita / Adres-Baz Uyumu için gerekli olduğunda):
    target_baz_counts: List[Dict[str, Any]] = []
    if (
        config.run_baglanilan_bazlar
        or config.export_kmz
        or config.run_adres_baz_uyumu
        or bool(nufus_docs)
    ):
        if progress_cb:
            progress_cb("Bağlanılan baz istasyonları çoktan aza sıralanıyor...")
        target_baz_counts = analyze_target_baz_counts(working_files, directory, config)
    _check_cancel()
    if progress_pct_cb:
        progress_pct_cb(83.0)

    # Modül 9, 10, 11: Ortak IMEI ve Hedef IMEI Analizi
    target_imeis: List[Dict[str, Any]] = []
    baz_kbaz_common_imeis: List[Dict[str, Any]] = []
    all_shared_imeis: List[Dict[str, Any]] = []
    unified_imeis: List[Dict[str, Any]] = []
    target_shared_imeis: List[Dict[str, Any]] = []
    baz_kbaz_shared_imeis: List[Dict[str, Any]] = []

    if (
        config.run_hedefler_ortak_imei
        or config.run_baz_kbaz_ortak_imei
        or config.run_hedef_tum_imeiler
    ):
        if progress_cb:
            progress_cb("Ortak IMEI (Hedefler Arası & BAZ-KBAZ) analizi yapılıyor...")
        if config.run_hedef_tum_imeiler:
            target_imeis, baz_kbaz_common_imeis, all_shared_imeis = analyze_imeis(
                working_files, directory
            )
        if config.run_hedefler_ortak_imei or config.run_baz_kbaz_ortak_imei:
            unified_imeis = analyze_unified_imeis(working_files, directory)
            target_shared_imeis, baz_kbaz_shared_imeis = split_shared_imeis(
                unified_imeis, directory
            )
    _check_cancel()

    # Modül 14: 2 Katmanlı Adres <-> En Yakın Baz Karşılaştırması
    address_entries: List[AddressEntry] = []
    address_baz_comparisons: List[Dict[str, Any]] = []
    if config.run_adres_baz_uyumu or config.export_kmz or bool(nufus_docs) or bool(extra_manual_addresses):
        address_entries = collect_address_entries(
            working_files,
            directory,
            nufus_docs=nufus_docs,
            manual_overrides=manual_address_overrides,
            extra_manual_entries=extra_manual_addresses or (),
        )
        if address_entries:
            if progress_cb:
                progress_cb("Kayıtlı adresler ile bağlanılan baz istasyonları karşılaştırılıyor...")
            address_baz_comparisons = analyze_addresses_vs_baz(
                address_entries, target_baz_counts, directory
            )
    _check_cancel()

    # Modül 13: PDF Nüfus Kayıt Örneği x HTS Çapraz Sorgusu
    nufus_cross_analysis: List[Dict[str, Any]] = []
    if nufus_docs and config.run_nufus_analiz:
        if progress_cb:
            progress_cb("PDF Nüfus Kayıt Örneği aile bireyleri tüm HTS kayıtlarıyla çaprazlanıyor...")
        nufus_cross_analysis = analyze_nufus_cross_hts(
            working_files,
            directory,
            nufus_docs,
            contact_rankings,
            address_baz_comparisons,
        )
    _check_cancel()

    total_detail_records = 0
    if config.run_tum_irtibat_detay:
        total_detail_records = count_all_records_detail(
            working_files, include_gprs=config.include_gprs_in_detail
        )

    if progress_pct_cb:
        progress_pct_cb(86.0)

    return AnalysisResult(
        config=config,
        parsed_files=working_files,
        directory=directory,
        subscriber_notifications=subscriber_notifications,
        target_common_baz=target_common_baz,
        target_common_baz_summary=target_common_baz_summary,
        direct_target_calls_baz=direct_target_calls_baz,
        inter_target_contact_rankings=inter_target_contact_rankings,
        cross_file_common_baz=cross_file_common_baz,
        contact_rankings=contact_rankings,
        common_contacts=common_contacts,
        target_baz_counts=target_baz_counts,
        target_imeis=target_imeis,
        target_shared_imeis=target_shared_imeis,
        baz_kbaz_shared_imeis=baz_kbaz_shared_imeis,
        baz_kbaz_common_imeis=baz_kbaz_common_imeis,
        all_shared_imeis=all_shared_imeis,
        unified_imeis=unified_imeis,
        targets_with_baz_file=targets_with_baz_file,
        total_detail_records=total_detail_records,
        nufus_docs=nufus_docs,
        nufus_cross_analysis=nufus_cross_analysis,
        address_entries=address_entries,
        address_baz_comparisons=address_baz_comparisons,
        unreadable_files=unreadable_files,
        repaired_files=repaired_files,
    )
