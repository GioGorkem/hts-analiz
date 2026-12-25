"""
Google Earth Pro (.kmz / doc.kml) ve Etkileşimli Uydu/Sokak Tarayıcı Haritası (.html) Üreteci (Q23 & Q24).
- Katman 1: Her hedef numara farklı renkte ayrı açılıp kapatılabilir klasörde, İlk N baz,
            bağlanma sayısına göre büyüyen pin ve sade etiket ('AHMET Y. (1.245)').
- Katman 2: Ortak Baz Eşleşmeleri (<= X dk, <= Y m) + iki baz arası bağlantı çizgisi + yarıçap çemberi.
- Katman 3: Zaman Çizgisi Sürgüsü (<TimeStamp> kronolojik hareket ve ortak baz anları).
- Katman 4: Şüpheli / Akraba Adres Pinleri + En Yakın ve En Sık Bazlara kuş uçuşu mesafe çizgileri.
"""

import html
import json
import math
import os
import zipfile
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .analyzer import AnalysisResult
from .geo_utils import extract_coordinates

# Yüksek kontrastlı hedef renk paleti (#RRGGBB)
TARGET_HEX_COLORS: Tuple[str, ...] = (
    "#DC2626",  # Kırmızı
    "#2563EB",  # Mavi
    "#059669",  # Zümrüt Yeşili
    "#D97706",  # Kehribar Turuncu
    "#7C3AED",  # Mor
    "#0891B2",  # Camgöbeği
    "#DB2777",  # Fuşya
    "#65A30D",  # Zeytin Yeşili
    "#EA580C",  # Koyu Turuncu
    "#4F46E5",  # İndigo
    "#0D9488",  # Turkuaz
    "#9333EA",  # Eflatun
    "#B91C1C",  # Bordo
    "#1D4ED8",  # Kraliyet Mavisi
    "#15803D",  # Orman Yeşili
    "#B45309",  # Kahve-Turuncu
)


def _rgb_to_kml_abgr(hex_rgb: str, alpha: str = "ff") -> str:
    """#RRGGBB rengini KML 2.2 'aabbggrr' biçimine çevirir."""
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        return f"{alpha}0000ff"
    rr, gg, bb = h[0:2], h[2:4], h[4:6]
    return f"{alpha}{bb}{gg}{rr}".lower()


def _xml_esc(text: Any) -> str:
    if text is None:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _short_pin_name(full_name: str, phone: str) -> str:
    """Hedef Kısa Adı + Baş Harf (sade görünüm) -> Örn. 'AHMET Y.'"""
    nm = (full_name or "").strip()
    if not nm or nm.upper() in ("BİLİNMİYOR", "BILINMIYOR", "KAYIT BULUNAMADI"):
        return phone
    parts = nm.split()
    if len(parts) >= 2:
        return f"{parts[0]} {parts[-1][0]}."
    return parts[0]


def _pin_scale_for_count(count: int, max_count: int) -> float:
    if count <= 1 or max_count <= 1:
        return 0.90
    ratio = math.log10(count + 1) / max(1.0, math.log10(max_count + 1))
    return round(0.85 + 1.00 * min(1.0, max(0.0, ratio)), 2)


def _circle_polygon_kml_coords(lat: float, lon: float, radius_m: float, segments: int = 36) -> str:
    """Merkez (lat, lon) etrafında radius_m yarıçaplı jeodezik çember KML 'lon,lat,0' koordinat dizisi."""
    R = 6371000.0
    lat_r = math.radians(lat)
    lon_r = math.radians(lon)
    ang_dist = radius_m / R
    pts: List[str] = []
    for i in range(segments + 1):
        brng = 2.0 * math.pi * (i % segments) / segments
        lat2 = math.asin(
            math.sin(lat_r) * math.cos(ang_dist)
            + math.cos(lat_r) * math.sin(ang_dist) * math.cos(brng)
        )
        lon2 = lon_r + math.atan2(
            math.sin(brng) * math.sin(ang_dist) * math.cos(lat_r),
            math.cos(ang_dist) - math.sin(lat_r) * math.sin(lat2),
        )
        pts.append(f"{math.degrees(lon2):.6f},{math.degrees(lat2):.6f},0")
    return " ".join(pts)


def _resolve_coords_pair(lat_v: Any, lon_v: Any, coord_str: str = "") -> Optional[Tuple[float, float]]:
    if lat_v is not None and lon_v is not None:
        try:
            return round(float(lat_v), 6), round(float(lon_v), 6)
        except (TypeError, ValueError):
            pass
    if coord_str and coord_str != "-":
        la, lo, _ = extract_coordinates(coord_str)
        if la is not None and lo is not None:
            return round(la, 6), round(lo, 6)
    return None


def _iso_kml_when(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%dT%H:%M:%S+03:00")


def _build_map_dataset(result: AnalysisResult) -> Dict[str, Any]:
    cfg = result.config
    directory = result.directory
    top_n = int(cfg.kmz_top_n_baz) if cfg.kmz_top_n_baz and cfg.kmz_top_n_baz > 0 else 999999

    targets_sorted = sorted(directory.target_numbers)
    target_color_map: Dict[str, str] = {
        t: TARGET_HEX_COLORS[idx % len(TARGET_HEX_COLORS)]
        for idx, t in enumerate(targets_sorted)
    }

    # 1. Hedef baz istasyonları
    baz_by_target: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    max_sig_global = 1
    for item in result.target_baz_counts:
        if item.get("baz_id") == "KAYIT YOK":
            continue
        coords = _resolve_coords_pair(item.get("lat"), item.get("lon"), str(item.get("koordinat", "")))
        if coords is None:
            continue
        t_no = str(item["hedef_numara"])
        if len(baz_by_target[t_no]) >= max(top_n, 100):
            continue
        sig = int(item.get("toplam_sinyal", 0))
        if sig > max_sig_global:
            max_sig_global = sig
        baz_by_target[t_no].append(
            {
                "rank": int(item.get("sira_no", len(baz_by_target[t_no]) + 1)),
                "target_no": t_no,
                "target_name": str(item.get("hedef_isim", "")),
                "short_name": _short_pin_name(str(item.get("hedef_isim", "")), t_no),
                "baz_id": str(item.get("baz_id", "")),
                "baz_adres": str(item.get("baz_adres", "")),
                "lat": coords[0],
                "lon": coords[1],
                "total": sig,
                "gsm": int(item.get("gsm_sinyal", 0)),
                "gprs": int(item.get("gprs_sinyal", 0)),
                "first_str": str(item.get("ilk_tarih", "")),
                "last_str": str(item.get("son_tarih", "")),
            }
        )

    # 2. Ortak Baz Eşleşmeleri (en yakın / kronolojik ilk 1200 olay harita akıcılığı için)
    co_locations: List[Dict[str, Any]] = []
    for m in result.target_common_baz[:1200]:
        c1 = _resolve_coords_pair(m.get("lat_1"), m.get("lon_1"), str(m.get("koordinat_1", "")))
        c2 = _resolve_coords_pair(m.get("lat_2"), m.get("lon_2"), str(m.get("koordinat_2", "")))
        if c1 is None or c2 is None:
            continue
        dt_obj = m.get("_dt") or m.get("dt_1")
        n1, n2 = str(m["numara_1"]), str(m["numara_2"])
        nm1, nm2 = str(m.get("isim_1", "")), str(m.get("isim_2", ""))
        co_locations.append(
            {
                "num1": n1,
                "name1": nm1,
                "short1": _short_pin_name(nm1, n1),
                "tarih1": str(m.get("tarih_1", "")),
                "baz1": str(m.get("baz_1", "")),
                "lat1": c1[0],
                "lon1": c1[1],
                "num2": n2,
                "name2": nm2,
                "short2": _short_pin_name(nm2, n2),
                "tarih2": str(m.get("tarih_2", "")),
                "baz2": str(m.get("baz_2", "")),
                "lat2": c2[0],
                "lon2": c2[1],
                "mid_lat": round((c1[0] + c2[0]) / 2.0, 6),
                "mid_lon": round((c1[1] + c2[1]) / 2.0, 6),
                "dist_m": float(m.get("mesafe_m", 0.0)),
                "diff_sn": int(m.get("zaman_farki_sn", 0)),
                "when_iso": _iso_kml_when(dt_obj),
                "epoch_ms": int(dt_obj.timestamp() * 1000) if dt_obj is not None else 0,
            }
        )

    # 3. Zaman çizgisi sinyalleri (hedef başına dengeli örnekleme ile kronolojik hareket izi)
    timeline_points: List[Dict[str, Any]] = []
    targets_with_baz = {
        pf.sorgulanan_no for pf in result.parsed_files if pf.file_role == "BAZ" and pf.sorgulanan_no
    }
    raw_tl_by_target: Dict[str, List[Tuple[datetime, Any]]] = defaultdict(list)
    for pf in result.parsed_files:
        for rec in pf.records:
            if not rec.has_coords or rec.dt is None:
                continue
            if rec.numara not in directory.target_numbers:
                continue
            if rec.numara in targets_with_baz and pf.file_role != "BAZ":
                continue
            if not cfg.include_gprs and rec.is_internet:
                continue
            if "YÖNLENDİRME" in rec.tip.upper():
                continue
            raw_tl_by_target[rec.numara].append((rec.dt, rec))

    max_tl_per_target = max(60, min(400, 1600 // max(1, len(raw_tl_by_target))))
    for t_no, t_recs in raw_tl_by_target.items():
        t_recs.sort(key=lambda x: x[0])
        step = max(1, len(t_recs) // max_tl_per_target)
        t_nm = directory.get_name(t_no)
        s_nm = _short_pin_name(t_nm, t_no)
        for dt_v, rec in t_recs[::step]:
            timeline_points.append(
                {
                    "target_no": t_no,
                    "target_name": t_nm,
                    "short_name": s_nm,
                    "lat": round(float(rec.lat), 6),
                    "lon": round(float(rec.lon), 6),
                    "tarih": rec.tarih_str,
                    "tip": rec.tip,
                    "baz": rec.baz_adres or rec.baz_raw,
                    "when_iso": _iso_kml_when(dt_v),
                    "epoch_ms": int(dt_v.timestamp() * 1000),
                }
            )
    timeline_points.sort(key=lambda x: x["epoch_ms"])

    # 4. Şüpheli / Akraba Adres Pinleri ve Baz Mesafe Çizgileri
    address_pins: List[Dict[str, Any]] = []
    for ac in result.address_baz_comparisons:
        if ac.get("adres_lat") is None or ac.get("adres_lon") is None:
            continue
        address_pins.append(
            {
                "target_no": str(ac.get("hedef_numara", "")),
                "target_name": str(ac.get("hedef_isim", "")),
                "person_name": str(ac.get("kisi_adi", "")),
                "yakinlik": str(ac.get("yakinlik", "")),
                "address": str(ac.get("acik_adres", "")),
                "il": str(ac.get("adres_il", "")),
                "ilce": str(ac.get("adres_ilce", "")),
                "il_pct": float(ac.get("il_uyum_yuzde", 0.0)),
                "ilce_pct": float(ac.get("ilce_uyum_yuzde", 0.0)),
                "mah_pct": float(ac.get("mahalle_uyum_yuzde", 0.0)),
                "lat": round(float(ac["adres_lat"]), 6),
                "lon": round(float(ac["adres_lon"]), 6),
                "nearest_baz_id": str(ac.get("en_yakin_baz_id", "")),
                "nearest_baz_adres": str(ac.get("en_yakin_baz_adres", "")),
                "nearest_lat": ac.get("en_yakin_baz_lat"),
                "nearest_lon": ac.get("en_yakin_baz_lon"),
                "nearest_dist_m": ac.get("en_yakin_mesafe_m"),
                "top1_baz_id": str(ac.get("en_sik_1_baz_id", "")),
                "top1_lat": ac.get("en_sik_1_baz_lat"),
                "top1_lon": ac.get("en_sik_1_baz_lon"),
                "top1_dist_m": ac.get("en_sik_1_baza_mesafe_m"),
                "degerlendirme": str(ac.get("degerlendirme", "")),
            }
        )

    return {
        "generated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "default_top_n_baz": int(cfg.kmz_top_n_baz) if cfg.kmz_top_n_baz else 20,
        "max_minutes": float(cfg.max_minutes),
        "max_distance_m": float(cfg.max_distance_m),
        "max_sig_global": max_sig_global,
        "target_colors": target_color_map,
        "targets": [
            {
                "id": t,
                "name": directory.get_name(t),
                "short_name": _short_pin_name(directory.get_name(t), t),
                "color": target_color_map[t],
            }
            for t in targets_sorted
        ],
        "baz_by_target": dict(baz_by_target),
        "co_locations": co_locations,
        "timeline_points": timeline_points,
        "address_pins": address_pins,
    }


def _build_kml_xml(data: Dict[str, Any]) -> str:
    top_n = data["default_top_n_baz"] if data["default_top_n_baz"] > 0 else 999999
    max_sig = data["max_sig_global"]
    radius_m = float(data["max_distance_m"])

    kml: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "<Document>",
        f"<name>Bilirkişi HTS Baz ve Ortak Konum Analizi ({_xml_esc(data['generated_at'])})</name>",
        "<open>1</open>",
    ]

    # Ortak stiller
    kml.append(
        '<Style id="coLocLine"><LineStyle><color>ff00ffff</color><width>3.2</width></LineStyle></Style>'
        '<Style id="coLocCircle"><LineStyle><color>ff00aaff</color><width>1.8</width></LineStyle>'
        '<PolyStyle><color>2800ccff</color><fill>1</fill><outline>1</outline></PolyStyle></Style>'
        '<Style id="addrPin"><IconStyle><color>ff16a34a</color><scale>1.35</scale>'
        '<Icon><href>http://maps.google.com/mapfiles/kml/shapes/homegardenbusiness.png</href></Icon>'
        '</IconStyle><LabelStyle><scale>0.95</scale></LabelStyle></Style>'
        '<Style id="addrLineNearest"><LineStyle><color>ff22c55e</color><width>3.0</width></LineStyle></Style>'
        '<Style id="addrLineTop1"><LineStyle><color>ff0088ff</color><width>2.4</width></LineStyle></Style>'
    )

    # 1. KLASÖR: HEDEF NUMARALAR — EN ÇOK BAĞLANILAN BAZLAR
    top_lbl = f"İlk {top_n}" if top_n < 999999 else "Tümü"
    kml.append("<Folder>")
    kml.append(f"<name>1. Hedef Numaralar — Sık Bağlanılan Bazlar ({top_lbl})</name>")
    kml.append("<open>1</open>")

    for t_meta in data["targets"]:
        t_id = t_meta["id"]
        t_name = t_meta["name"] or "Bilinmiyor"
        kml_col = _rgb_to_kml_abgr(t_meta["color"], "ff")
        t_stations = data["baz_by_target"].get(t_id, [])[:top_n]

        kml.append("<Folder>")
        kml.append(f"<name>{_xml_esc(t_id)} — {_xml_esc(t_name)} ({len(t_stations)} Baz)</name>")
        for st in t_stations:
            scale = _pin_scale_for_count(st["total"], max_sig)
            # Q24: Sadece Hedef Kısa Adı + Bağlanma Sayısı
            pin_lbl = f"{st['short_name']} ({st['total']:,})".replace(",", ".")
            desc_html = (
                f'<div style="font-family:Segoe UI,Arial;font-size:12.5px;min-width:280px">'
                f'<h3 style="margin:0 0 6px 0;color:#1F4E78">{html.escape(t_name)} ({html.escape(t_id)})</h3>'
                f'<table border="1" cellpadding="5" cellspacing="0" style="border-collapse:collapse;border-color:#CBD5E1;width:100%">'
                f'<tr><td><b>Hedef İçi Sıra</b></td><td>#{st["rank"]}</td></tr>'
                f'<tr><td><b>Toplam Bağlanma</b></td><td><b>{st["total"]}</b> (GSM: {st["gsm"]} | GPRS: {st["gprs"]})</td></tr>'
                f'<tr><td><b>Baz Hücre ID</b></td><td>{html.escape(st["baz_id"])}</td></tr>'
                f'<tr><td><b>Açık Adres</b></td><td>{html.escape(st["baz_adres"])}</td></tr>'
                f'<tr><td><b>Enlem / Boylam</b></td><td>{st["lat"]}, {st["lon"]}</td></tr>'
                f'<tr><td><b>İlk Bağlanma</b></td><td>{html.escape(st["first_str"])}</td></tr>'
                f'<tr><td><b>Son Bağlanma</b></td><td>{html.escape(st["last_str"])}</td></tr>'
                f"</table></div>"
            )
            kml.append(
                "<Placemark>"
                f"<name>{_xml_esc(pin_lbl)}</name>"
                f"<description><![CDATA[{desc_html}]]></description>"
                f"<Style><IconStyle><color>{kml_col}</color><scale>{scale}</scale>"
                "<Icon><href>http://maps.google.com/mapfiles/kml/paddle/wht-blank.png</href></Icon>"
                "</IconStyle><LabelStyle><scale>0.88</scale></LabelStyle></Style>"
                f"<Point><coordinates>{st['lon']},{st['lat']},0</coordinates></Point>"
                "</Placemark>"
            )
        kml.append("</Folder>")
    kml.append("</Folder>")

    # 2. KLASÖR: ORTAK BAZ EŞLEŞMELERİ + ÇİZGİLER + YARIÇAP ÇEMBERLERİ
    co_locs = data["co_locations"]
    kml.append("<Folder>")
    kml.append(
        f"<name>2. Ortak Baz Eşleşmeleri (&lt;= {data['max_minutes']:g} dk, &lt;= {radius_m:g} m) [{len(co_locs)}]</name>"
    )
    if co_locs:
        kml.append("<Folder><name>Ortak Baz Bağlantı Noktaları ve Çizgileri</name>")
        seen_circle_centers = set()
        circle_placemarks: List[str] = []

        for idx, c in enumerate(co_locs, start=1):
            lbl = f"{c['short1']} & {c['short2']} ({c['dist_m']:g} m)"
            desc = (
                f'<div style="font-family:Segoe UI,Arial;font-size:12.5px;min-width:300px">'
                f'<h3 style="margin:0 0 6px 0;color:#B91C1C">ORTAK BAZ EŞLEŞMESİ #{idx}</h3>'
                f'<p><b>Mesafe:</b> {c["dist_m"]} m &nbsp;|&nbsp; <b>Zaman Farkı:</b> {c["diff_sn"]} sn</p>'
                f'<hr/><b>1. Hedef:</b> {html.escape(c["name1"])} ({html.escape(c["num1"])})<br/>'
                f'<b>Tarih:</b> {html.escape(c["tarih1"])}<br/><b>Baz:</b> {html.escape(c["baz1"])}<hr/>'
                f'<b>2. Hedef:</b> {html.escape(c["name2"])} ({html.escape(c["num2"])})<br/>'
                f'<b>Tarih:</b> {html.escape(c["tarih2"])}<br/><b>Baz:</b> {html.escape(c["baz2"])}'
                f"</div>"
            )
            kml.append(
                "<Placemark>"
                f"<name>{_xml_esc(lbl)}</name>"
                f"<description><![CDATA[{desc}]]></description>"
                "<Style><IconStyle><color>ff00ffff</color><scale>1.05</scale>"
                "<Icon><href>http://maps.google.com/mapfiles/kml/shapes/placemark_circle_highlight.png</href></Icon>"
                "</IconStyle><LabelStyle><scale>0.82</scale></LabelStyle></Style>"
                f"<Point><coordinates>{c['mid_lon']},{c['mid_lat']},0</coordinates></Point>"
                "</Placemark>"
            )
            if c["dist_m"] > 0.5:
                kml.append(
                    "<Placemark>"
                    f"<name>Bağlantı #{idx} ({c['dist_m']:g} m)</name>"
                    "<styleUrl>#coLocLine</styleUrl>"
                    "<LineString><tessellate>1</tessellate>"
                    f"<coordinates>{c['lon1']},{c['lat1']},0 {c['lon2']},{c['lat2']},0</coordinates>"
                    "</LineString></Placemark>"
                )

            ckey = (round(c["mid_lat"], 4), round(c["mid_lon"], 4))
            if ckey not in seen_circle_centers and len(seen_circle_centers) < 250:
                seen_circle_centers.add(ckey)
                ring_coords = _circle_polygon_kml_coords(c["mid_lat"], c["mid_lon"], radius_m)
                circle_placemarks.append(
                    "<Placemark>"
                    f"<name>{radius_m:g} m Ortak Baz Yarıçapı</name>"
                    "<styleUrl>#coLocCircle</styleUrl>"
                    "<Polygon><tessellate>1</tessellate><outerBoundaryIs><LinearRing>"
                    f"<coordinates>{ring_coords}</coordinates>"
                    "</LinearRing></outerBoundaryIs></Polygon></Placemark>"
                )
        kml.append("</Folder>")

        kml.append(f"<Folder><name>Ortak Baz Yarıçap Çemberleri ({radius_m:g} m)</name>")
        kml.extend(circle_placemarks)
        kml.append("</Folder>")
    kml.append("</Folder>")

    # 3. KLASÖR: ZAMAN ÇİZGİSİ SÜRGÜSÜ (<TimeStamp> — Google Earth Üst Zaman Oynatıcısı)
    tl_pts = data["timeline_points"]
    kml.append("<Folder>")
    kml.append(f"<name>3. Zaman Çizgisi Sürgüsü (Kronolojik Hareket) [{len(tl_pts)}]</name>")
    kml.append("<visibility>0</visibility>")
    for pt in tl_pts:
        t_col = _rgb_to_kml_abgr(data["target_colors"].get(pt["target_no"], "#2563EB"), "ff")
        when_tag = f"<TimeStamp><when>{pt['when_iso']}</when></TimeStamp>" if pt["when_iso"] else ""
        kml.append(
            "<Placemark>"
            "<visibility>0</visibility>"
            f"<name>{_xml_esc(pt['short_name'])} ({_xml_esc(pt['tarih'][11:16] if len(pt['tarih']) >= 16 else pt['tarih'])})</name>"
            f"{when_tag}"
            f"<description><![CDATA[<b>{html.escape(pt['target_name'] or pt['target_no'])}</b><br/>"
            f"Tarih: {html.escape(pt['tarih'])}<br/>İşlem: {html.escape(pt['tip'])}<br/>Baz: {html.escape(pt['baz'])}]]></description>"
            f"<Style><IconStyle><color>{t_col}</color><scale>0.85</scale>"
            "<Icon><href>http://maps.google.com/mapfiles/kml/shapes/shaded_dot.png</href></Icon></IconStyle></Style>"
            f"<Point><coordinates>{pt['lon']},{pt['lat']},0</coordinates></Point>"
            "</Placemark>"
        )
    kml.append("</Folder>")

    # 4. KLASÖR: ŞÜPHELİ VE AKRABA ADRESLERİ <-> EN YAKIN BAZ MESAFE ÇİZGİLERİ
    addr_pins = data["address_pins"]
    kml.append("<Folder>")
    kml.append(f"<name>4. Şüpheli / Akraba Adresleri ve En Yakın Baz Mesafeleri [{len(addr_pins)}]</name>")
    for idx, ap in enumerate(addr_pins, start=1):
        lbl = f"🏠 {_short_pin_name(ap['person_name'], ap['target_no'])} ({ap['ilce'] or ap['il']})"
        desc = (
            f'<div style="font-family:Segoe UI,Arial;font-size:12.5px;min-width:290px">'
            f'<h3 style="margin:0 0 6px 0;color:#15803D">{html.escape(ap["person_name"] or ap["target_no"])}</h3>'
            f'<b>Nitelik:</b> {html.escape(ap["yakinlik"])}<br/>'
            f'<b>İncelenen Hedef:</b> {html.escape(ap["target_no"])} ({html.escape(ap["target_name"])})<br/>'
            f'<b>Açık Adres:</b> {html.escape(ap["address"])}<hr/>'
            f'<b>Metin Uyumu:</b> İl %{ap["il_pct"]} | İlçe %{ap["ilce_pct"]} | Mahalle %{ap["mah_pct"]}<br/>'
            f'<b>En Yakın Baz Mesafesi:</b> {ap["nearest_dist_m"] if ap["nearest_dist_m"] is not None else "-"} m<br/>'
            f'<b>En Sık 1. Baza Mesafe:</b> {ap["top1_dist_m"] if ap["top1_dist_m"] is not None else "-"} m<br/>'
            f'<b>Değerlendirme:</b> <b>{html.escape(ap["degerlendirme"])}</b></div>'
        )
        kml.append(
            "<Placemark>"
            f"<name>{_xml_esc(lbl)}</name>"
            f"<description><![CDATA[{desc}]]></description>"
            "<styleUrl>#addrPin</styleUrl>"
            f"<Point><coordinates>{ap['lon']},{ap['lat']},0</coordinates></Point>"
            "</Placemark>"
        )
        if ap.get("nearest_lat") is not None and ap.get("nearest_lon") is not None:
            kml.append(
                "<Placemark>"
                f"<name>Adres ↔ En Yakın Baz ({ap['nearest_dist_m']} m)</name>"
                "<styleUrl>#addrLineNearest</styleUrl>"
                "<LineString><tessellate>1</tessellate>"
                f"<coordinates>{ap['lon']},{ap['lat']},0 {ap['nearest_lon']},{ap['nearest_lat']},0</coordinates>"
                "</LineString></Placemark>"
            )
        if ap.get("top1_lat") is not None and ap.get("top1_lon") is not None:
            kml.append(
                "<Placemark>"
                f"<name>Adres ↔ En Sık 1. Baz ({ap['top1_dist_m']} m)</name>"
                "<styleUrl>#addrLineTop1</styleUrl>"
                "<LineString><tessellate>1</tessellate>"
                f"<coordinates>{ap['lon']},{ap['lat']},0 {ap['top1_lon']},{ap['top1_lat']},0</coordinates>"
                "</LineString></Placemark>"
            )
    kml.append("</Folder>")

    kml.append("</Document></kml>")
    return "\n".join(kml)


def export_kmz_and_html_map(
    result: AnalysisResult,
    kmz_output_path: str,
    html_map_output_path: Optional[str] = None,
    progress_cb=None,
) -> Tuple[str, str]:
    """
    Hem Google Earth Pro (.kmz) dosyasını hem de tarayıcıda canlı uydu/sokak görüntüsüyle
    açılan etkileşimli .html haritayı oluşturur.
    Dönüş: (kmz_dosya_yolu, html_harita_dosya_yolu)
    """
    if progress_cb:
        progress_cb("Google Earth Pro (.kmz) ve Uydu/Sokak (.html) haritaları hazırlanıyor...")

    data = _build_map_dataset(result)
    kml_xml = _build_kml_xml(data)

    parent = os.path.dirname(os.path.abspath(kmz_output_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    with zipfile.ZipFile(kmz_output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("doc.kml", kml_xml.encode("utf-8"))

    result.kmz_path = kmz_output_path

    out_html = html_map_output_path or (os.path.splitext(kmz_output_path)[0] + ".html")
    json_safe = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html_doc = _MAP_HTML_TEMPLATE.replace("__HTS_MAP_JSON__", json_safe)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(html_doc)

    result.map_html_path = out_html
    return kmz_output_path, out_html


_MAP_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Bilirkişi HTS Uydu ve Baz İstasyonu Haritası</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" crossorigin=""/>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: "Segoe UI", system-ui, sans-serif; }
  body { height: 100vh; display: flex; flex-direction: column; background: #0F172A; color: #0F172A; overflow: hidden; }
  header {
    background: #1F4E78; color: #fff; padding: 10px 18px;
    display: flex; justify-content: space-between; align-items: center; flex-shrink: 0;
  }
  header h1 { font-size: 15.5px; font-weight: 700; }
  header .sub { font-size: 11.5px; color: #CBD5E1; margin-top: 2px; }
  .main { flex: 1; display: flex; overflow: hidden; }
  .sidebar {
    width: 310px; background: #FFFFFF; border-right: 1px solid #CBD5E1;
    padding: 12px 14px; overflow-y: auto; flex-shrink: 0; font-size: 12.5px;
  }
  .sec-title { font-weight: 700; color: #1F4E78; margin: 10px 0 6px 0; padding-bottom: 4px; border-bottom: 1px solid #E2E8F0; }
  .sec-title:first-child { margin-top: 0; }
  .chk-row { display: flex; align-items: center; gap: 7px; padding: 4px 0; cursor: pointer; user-select: none; }
  .color-swatch { width: 13px; height: 13px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
  #map { flex: 1; height: 100%; background: #E2E8F0; }
  .pin-lbl {
    background: rgba(15,23,42,0.82); color: #fff; border: 1px solid rgba(255,255,255,0.4);
    border-radius: 4px; padding: 1px 5px; font-size: 10.5px; font-weight: 700; white-space: nowrap;
  }
  input[type="range"] { width: 100%; accent-color: #1F4E78; margin-top: 4px; }
</style>
</head>
<body>
<header>
  <div>
    <h1>BİLİRKİŞİ HTS ANALİZİ — ETKİLEŞİMLİ UYDU VE BAZ HARİTASI</h1>
    <div class="sub" id="hdr-info">Google Earth (.kmz) ile Eşlenik Canlı Uydu / Sokak Haritası</div>
  </div>
</header>
<div class="main">
  <div class="sidebar">
    <div class="sec-title">1. Harita Altlığı</div>
    <label class="chk-row"><input type="radio" name="basemap" value="sat" checked onchange="switchBase(this.value)"> 🛰️ Canlı Uydu Görüntüsü (Esri)</label>
    <label class="chk-row"><input type="radio" name="basemap" value="osm" onchange="switchBase(this.value)"> 🗺️ Sokak ve Cadde Haritası (OSM)</label>

    <div class="sec-title">2. Hedef Başına Gösterilecek Baz</div>
    <div>İlk <b id="topn-val">20</b> Baz İstasyonu</div>
    <input type="range" id="topn-slider" min="5" max="105" step="5" value="20" oninput="onTopChange()">

    <div class="sec-title">3. Özel Adli Katmanlar</div>
    <label class="chk-row"><input type="checkbox" id="chk-coloc" checked onchange="redrawLayers()"> ⚡ Ortak Baz Eşleşmeleri & Çizgiler</label>
    <label class="chk-row"><input type="checkbox" id="chk-circles" checked onchange="redrawLayers()"> ⭕ Ortak Baz Yarıçap Halkası</label>
    <label class="chk-row"><input type="checkbox" id="chk-addr" checked onchange="redrawLayers()"> 🏠 Şüpheli/Akraba Adres & Mesafeler</label>

    <div class="sec-title">4. Hedef Numara Klasörleri</div>
    <div id="target-list"></div>

    <div class="sec-title">5. Zaman Çizgisi Filtresi</div>
    <label class="chk-row"><input type="checkbox" id="chk-time" onchange="onTimeToggle()"> ⏱️ Zaman Sürgüsünü Etkinleştir</label>
    <div id="time-box" style="display:none;margin-top:6px">
      <div id="time-lbl" style="font-size:11.5px;font-weight:700;color:#B91C1C">Tüm Zamanlar</div>
      <input type="range" id="time-slider" min="0" max="100" value="100" oninput="redrawLayers()">
    </div>
  </div>
  <div id="map"></div>
</div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" crossorigin=""></script>
<script>
const DATA = __HTS_MAP_JSON__;
let map, satLayer, osmLayer, layerGroup;
const enabledTargets = new Set(DATA.targets.map(t => t.id));

function initApp() {
  document.getElementById("hdr-info").textContent =
    `Oluşturulma: ${DATA.generated_at} • Hedef Sayısı: ${DATA.targets.length} • Ortak Baz Kriteri: <= ${DATA.max_minutes} dk, <= ${DATA.max_distance_m} m`;

  const sl = document.getElementById("topn-slider");
  sl.value = Math.min(100, Math.max(5, DATA.default_top_n_baz || 20));
  document.getElementById("topn-val").textContent = sl.value;

  const tDiv = document.getElementById("target-list");
  DATA.targets.forEach(t => {
    const cnt = (DATA.baz_by_target[t.id] || []).length;
    const lbl = document.createElement("label");
    lbl.className = "chk-row";
    lbl.innerHTML = `<input type="checkbox" checked data-tid="${t.id}">
      <span class="color-swatch" style="background:${t.color}"></span>
      <span><b>${t.short_name}</b> <span style="color:#64748B">(${t.id} • ${cnt})</span></span>`;
    lbl.querySelector("input").addEventListener("change", ev => {
      if (ev.target.checked) enabledTargets.add(t.id); else enabledTargets.delete(t.id);
      redrawLayers();
    });
    tDiv.appendChild(lbl);
  });

  if (typeof L === "undefined") {
    document.getElementById("map").innerHTML =
      "<div style='padding:30px;font-size:14px'>İnternet harita kütüphanesi yüklenemedi; çevrimdışı inceleme için yanındaki <b>.kmz</b> dosyasını Google Earth Pro'da açabilirsiniz.</div>";
    return;
  }

  map = L.map("map").setView([39.0, 35.2], 6);
  satLayer = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
    maxZoom: 19, attribution: "Esri World Imagery"
  });
  osmLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: "&copy; OpenStreetMap"
  });
  satLayer.addTo(map);
  layerGroup = L.layerGroup().addTo(map);

  redrawLayers(true);
}

function switchBase(val) {
  if (!map) return;
  if (val === "sat") { map.removeLayer(osmLayer); satLayer.addTo(map); }
  else { map.removeLayer(satLayer); osmLayer.addTo(map); }
}

function onTopChange() {
  const v = parseInt(document.getElementById("topn-slider").value, 10);
  document.getElementById("topn-val").textContent = v > 100 ? "Tümü" : String(v);
  redrawLayers(false);
}

function onTimeToggle() {
  const on = document.getElementById("chk-time").checked;
  document.getElementById("time-box").style.display = on ? "block" : "none";
  redrawLayers(false);
}

function redrawLayers(fitBounds) {
  if (!map || !layerGroup) return;
  layerGroup.clearLayers();
  const bounds = [];

  const topRaw = parseInt(document.getElementById("topn-slider").value, 10);
  const topN = topRaw > 100 ? 999999 : topRaw;
  const maxSig = Math.max(1, DATA.max_sig_global || 1);
  const timeActive = document.getElementById("chk-time").checked;

  let cutoffMs = Infinity;
  if (timeActive && DATA.timeline_points.length > 0) {
    const minMs = DATA.timeline_points[0].epoch_ms;
    const maxMs = DATA.timeline_points[DATA.timeline_points.length - 1].epoch_ms;
    const pct = parseInt(document.getElementById("time-slider").value, 10) / 100.0;
    cutoffMs = minMs + (maxMs - minMs) * pct;
    const dStr = new Date(cutoffMs).toLocaleString("tr-TR");
    document.getElementById("time-lbl").textContent = "<= " + dStr;
  }

  // 1. Hedef baz pinleri
  DATA.targets.forEach(t => {
    if (!enabledTargets.has(t.id)) return;
    const list = (DATA.baz_by_target[t.id] || []).slice(0, topN);
    list.forEach(st => {
      const r = 6 + 11 * (Math.log10(st.total + 1) / Math.max(1, Math.log10(maxSig + 1)));
      const marker = L.circleMarker([st.lat, st.lon], {
        radius: r, color: "#FFFFFF", weight: 1.8, fillColor: t.color, fillOpacity: 0.88
      });
      marker.bindTooltip(`${st.short_name} (${st.total})`, { permanent: false, className: "pin-lbl", direction: "top" });
      marker.bindPopup(
        `<b>${t.name || t.id} (${t.id})</b><br>` +
        `Sıra: #${st.rank} | Bağlanma: <b>${st.total}</b> (GSM: ${st.gsm}, GPRS: ${st.gprs})<br>` +
        `Baz ID: ${st.baz_id}<br>Adres: ${st.baz_adres}<br>` +
        `İlk: ${st.first_str}<br>Son: ${st.last_str}`
      );
      marker.addTo(layerGroup);
      bounds.push([st.lat, st.lon]);
    });
  });

  // 2. Ortak Baz Eşleşmeleri
  const showCoLoc = document.getElementById("chk-coloc").checked;
  const showCircles = document.getElementById("chk-circles").checked;
  const drawnCircles = new Set();

  if (showCoLoc || showCircles) {
    DATA.co_locations.forEach(c => {
      if (!enabledTargets.has(c.num1) && !enabledTargets.has(c.num2)) return;
      if (timeActive && c.epoch_ms > cutoffMs) return;

      if (showCoLoc) {
        L.polyline([[c.lat1, c.lon1], [c.lat2, c.lon2]], {
          color: "#FACC15", weight: 3, dashArray: "5,4"
        }).bindPopup(
          `<b>ORTAK BAZ (${c.dist_m} m | ${c.diff_sn} sn)</b><br>` +
          `1) ${c.short1}: ${c.tarih1} — ${c.baz1}<br>` +
          `2) ${c.short2}: ${c.tarih2} — ${c.baz2}`
        ).addTo(layerGroup);
      }

      if (showCircles) {
        const ck = `${c.mid_lat.toFixed(4)}_${c.mid_lon.toFixed(4)}`;
        if (!drawnCircles.has(ck) && drawnCircles.size < 200) {
          drawnCircles.add(ck);
          L.circle([c.mid_lat, c.mid_lon], {
            radius: DATA.max_distance_m, color: "#38BDF8", weight: 1.5, fillColor: "#38BDF8", fillOpacity: 0.12
          }).addTo(layerGroup);
        }
      }
      bounds.push([c.mid_lat, c.mid_lon]);
    });
  }

  // 3. Adres pinleri ve en yakın baz çizgileri
  if (document.getElementById("chk-addr").checked) {
    DATA.address_pins.forEach(ap => {
      const m = L.circleMarker([ap.lat, ap.lon], {
        radius: 9, color: "#FEF08A", weight: 2.5, fillColor: "#16A34A", fillOpacity: 0.95
      });
      m.bindTooltip(`🏠 ${ap.person_name || ap.target_no}`, { permanent: true, className: "pin-lbl", direction: "right" });
      m.bindPopup(
        `<b>🏠 ${ap.person_name || ap.target_no}</b> (${ap.yakinlik})<br>` +
        `Adres: ${ap.address}<br>` +
        `Metin Uyumu: İl %${ap.il_pct} | İlçe %${ap.ilce_pct} | Mahalle %${ap.mah_pct}<br>` +
        `En Yakın Baz: <b>${ap.nearest_dist_m !== null ? ap.nearest_dist_m + " m" : "-"}</b><br>` +
        `En Sık 1. Baz: <b>${ap.top1_dist_m !== null ? ap.top1_dist_m + " m" : "-"}</b><br>` +
        `<b>${ap.degerlendirme}</b>`
      );
      m.addTo(layerGroup);
      bounds.push([ap.lat, ap.lon]);

      if (ap.nearest_lat !== null && ap.nearest_lon !== null) {
        L.polyline([[ap.lat, ap.lon], [ap.nearest_lat, ap.nearest_lon]], {
          color: "#22C55E", weight: 2.8
        }).addTo(layerGroup);
      }
      if (ap.top1_lat !== null && ap.top1_lon !== null) {
        L.polyline([[ap.lat, ap.lon], [ap.top1_lat, ap.top1_lon]], {
          color: "#FB923C", weight: 2.2, dashArray: "6,4"
        }).addTo(layerGroup);
      }
    });
  }

  if (fitBounds && bounds.length > 0) {
    map.fitBounds(bounds, { padding: [32, 32], maxZoom: 15 });
  }
}

initApp();
</script>
</body>
</html>
"""
