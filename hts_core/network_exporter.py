"""
%100 Çevrimdışı Etkileşimli Ok İşaretli İrtibat Ağı Şeması (.html) Üreteci (Q21 & Q22).
- Harici CDN / internet bağlantısı gerektirmez; tek bir .html dosyası olarak çalışır.
- Varsayılan İlk 20 kişi (5-100 ve Tümü sürgüsü), Giden/Gelen ayrı kavisli oklar ve üzerinde arama sayısı,
- Banka/Operatör/Kısa Kod ve Yönlendirme kayıtlarını tek tıkla gizleme,
- Yalnızca Hedefler Arası ve Köprü 3. Şahıs görünüm modları,
- Nüfus Kayıt Örneğinden tespit edilen akrabalar için yakınlık etiketli özel renk vurgusu,
- Bilirkişi raporuna eklemek için tek tıkla Yüksek Çözünürlüklü (3x) PNG ve Vektörel SVG indirme.
"""

import json
import os
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from .analyzer import AnalysisResult


def _short_name(full_name: str, fallback: str) -> str:
    nm = (full_name or "").strip()
    if not nm or nm.upper() in ("BİLİNMİYOR", "BILINMIYOR", "KAYIT BULUNAMADI"):
        return fallback
    parts = nm.split()
    if len(parts) >= 2:
        return f"{' '.join(parts[:-1])} {parts[-1]}"
    return nm


def _build_network_payload(
    result: AnalysisResult,
    default_top_n: int = 20,
    max_per_target_cap: int = 120,
) -> Dict[str, Any]:
    directory = result.directory
    target_set: Set[str] = set(directory.target_numbers)

    # Köprü 3. şahıslar
    bridge_set: Set[str] = {
        str(item["ortak_numara"])
        for item in result.common_contacts
        if item.get("ortak_numara")
    }

    # Nüfus kaydından tespit edilen akraba numaraları: numara -> yakınlık bilgisi
    relative_info: Dict[str, str] = {}
    for nf in result.nufus_cross_analysis:
        yak = str(nf.get("yakinlik", "")).strip()
        ad = str(nf.get("ad_soyad", "")).strip()
        raw_phones = str(nf.get("tespit_edilen_hatlar", ""))
        if not raw_phones or "Rastlanmadı" in raw_phones:
            continue
        for chunk in raw_phones.split(","):
            ph = chunk.strip().split()[0] if chunk.strip() else ""
            if ph and ph not in target_set:
                relative_info[ph] = f"{yak}" + (f" ({ad})" if ad else "")

    # Hedef başına ilk max_per_target_cap + tüm hedef-hedef + tüm köprü + tüm akraba kenarlarını seç
    per_target_count: Dict[str, int] = defaultdict(int)
    raw_selected: List[Dict[str, Any]] = []

    for cr in result.contact_rankings:
        t_no = str(cr["hedef_numara"])
        cp_no = str(cr["karsi_numara"])
        is_target_cp = cp_no in target_set
        is_bridge_cp = cp_no in bridge_set
        is_rel_cp = cp_no in relative_info

        per_target_count[t_no] += 1
        rank_in_target = int(cr.get("sira_no", per_target_count[t_no]))
        if (
            rank_in_target <= max_per_target_cap
            or is_target_cp
            or is_bridge_cp
            or is_rel_cp
        ):
            raw_selected.append(cr)

    # Hedef <-> Hedef çiftlerinde (A,B) ve (B,A) ayna satırlarını çift ok çizmemek için tek kenarda birleştir
    inter_target_pairs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []
    nodes_map: Dict[str, Dict[str, Any]] = {}

    def _ensure_node(num: str, name_hint: str = "", tc_hint: str = "", num_type: str = ""):
        if num in nodes_map:
            if name_hint and not nodes_map[num]["name"]:
                nodes_map[num]["name"] = name_hint
            if tc_hint and not nodes_map[num]["tc"]:
                nodes_map[num]["tc"] = tc_hint
            return
        nm = directory.get_name(num) or name_hint
        tc = directory.get_tc(num) or tc_hint
        if num in target_set:
            role = "target"
        elif num in relative_info:
            role = "relative"
        elif num in bridge_set:
            role = "bridge"
        elif num_type == "Servis / Kurumsal / Kısa Kod":
            role = "service"
        elif num_type == "Yönlendirme Kaydı":
            role = "forwarding"
        else:
            role = "normal"

        nodes_map[num] = {
            "id": num,
            "name": nm,
            "tc": tc,
            "role": role,
            "kinship": relative_info.get(num, ""),
            "total_weight": 0,
        }

    for t_no in sorted(target_set):
        _ensure_node(t_no, directory.get_name(t_no), directory.get_tc(t_no), "Hedef Şüpheli")

    for cr in raw_selected:
        t_no = str(cr["hedef_numara"])
        cp_no = str(cr["karsi_numara"])
        num_turu = str(cr.get("numara_turu", "Normal Abone Hattı"))
        is_service = num_turu == "Servis / Kurumsal / Kısa Kod"
        is_fwd = num_turu == "Yönlendirme Kaydı"

        _ensure_node(t_no, str(cr.get("hedef_isim", "")), "", "Hedef Şüpheli")
        _ensure_node(cp_no, str(cr.get("karsi_isim", "")), str(cr.get("karsi_tc", "")), num_turu)

        giden = int(cr.get("giden_arama", 0))
        gelen = int(cr.get("gelen_arama", 0))
        sms = int(cr.get("mesaj_sms_mms", 0))
        sth = int(cr.get("sabit_sth", 0))
        total = int(cr.get("toplam_iletisim", 0))
        dur_sn = int(cr.get("toplam_sure_sn", 0))
        rank_idx = int(cr.get("sira_no", 1))

        # Sadece SMS/STH varsa giden/gelen okta görünür olması için yön ata
        out_cnt = giden + (sms + sth if (giden == 0 and gelen == 0) else 0)
        in_cnt = gelen

        if cp_no in target_set and not is_fwd and t_no != cp_no:
            n1, n2 = (t_no, cp_no) if t_no < cp_no else (cp_no, t_no)
            pkey = (n1, n2)
            slot = inter_target_pairs.get(pkey)
            if slot is None:
                slot = {
                    "source": n1,
                    "target": n2,
                    "out_1to2": 0,
                    "out_2to1": 0,
                    "sms": sms,
                    "total": total,
                    "dur_sn": dur_sn,
                    "rank_1": 9999,
                    "rank_2": 9999,
                    "first_str": str(cr.get("ilk_iletisim", "")),
                    "last_str": str(cr.get("son_iletisim", "")),
                }
                inter_target_pairs[pkey] = slot

            if t_no == n1:
                slot["out_1to2"] = max(slot["out_1to2"], out_cnt)
                slot["out_2to1"] = max(slot["out_2to1"], in_cnt)
                slot["rank_1"] = min(slot["rank_1"], rank_idx)
            else:
                slot["out_2to1"] = max(slot["out_2to1"], out_cnt)
                slot["out_1to2"] = max(slot["out_1to2"], in_cnt)
                slot["rank_2"] = min(slot["rank_2"], rank_idx)
            slot["total"] = max(slot["total"], slot["out_1to2"] + slot["out_2to1"])
            slot["dur_sn"] = max(slot["dur_sn"], dur_sn)
            continue

        edges.append(
            {
                "source": t_no,
                "target": cp_no,
                "out_cnt": out_cnt,
                "in_cnt": in_cnt,
                "giden_ses": giden,
                "gelen_ses": gelen,
                "sms": sms,
                "total": total,
                "dur_sn": dur_sn,
                "rank": rank_idx,
                "is_service": is_service,
                "is_forwarding": is_fwd,
                "is_inter_target": False,
                "is_bridge": cp_no in bridge_set,
                "is_relative": cp_no in relative_info,
                "first_str": str(cr.get("ilk_iletisim", "")),
                "last_str": str(cr.get("son_iletisim", "")),
            }
        )

    for (n1, n2), slot in inter_target_pairs.items():
        edges.append(
            {
                "source": n1,
                "target": n2,
                "out_cnt": slot["out_1to2"],
                "in_cnt": slot["out_2to1"],
                "giden_ses": slot["out_1to2"],
                "gelen_ses": slot["out_2to1"],
                "sms": slot["sms"],
                "total": slot["total"],
                "dur_sn": slot["dur_sn"],
                "rank": min(slot["rank_1"], slot["rank_2"]),
                "is_service": False,
                "is_forwarding": False,
                "is_inter_target": True,
                "is_bridge": False,
                "is_relative": (n1 in relative_info or n2 in relative_info),
                "first_str": slot["first_str"],
                "last_str": slot["last_str"],
            }
        )

    for e in edges:
        if e["source"] in nodes_map:
            nodes_map[e["source"]]["total_weight"] += e["total"]
        if e["target"] in nodes_map:
            nodes_map[e["target"]]["total_weight"] += e["total"]

    targets_meta = [
        {"id": t, "label": f"{t} ({_short_name(directory.get_name(t), 'Bilinmiyor')})"}
        for t in sorted(target_set)
    ]

    return {
        "generated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "default_top_n": max(5, int(default_top_n)),
        "targets": targets_meta,
        "nodes": list(nodes_map.values()),
        "edges": edges,
    }


def export_contact_network_html(
    result: AnalysisResult,
    output_html_path: str,
    progress_cb=None,
) -> str:
    """
    Seçilen analiz sonuçlarından %100 çevrimdışı ok işaretli etkileşimli irtibat ağı
    HTML şemasını oluşturur ve dosya yolunu döner.
    """
    if progress_cb:
        progress_cb("Ok işaretli etkileşimli İrtibat Ağı Şeması (.html) oluşturuluyor...")

    payload = _build_network_payload(
        result,
        default_top_n=result.config.network_top_n,
    )
    json_safe = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    html_doc = _NETWORK_HTML_TEMPLATE.replace("__HTS_NETWORK_JSON__", json_safe)
    parent = os.path.dirname(os.path.abspath(output_html_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_html_path, "w", encoding="utf-8") as f:
        f.write(html_doc)

    result.network_html_path = output_html_path
    return output_html_path


_NETWORK_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Bilirkişi HTS Ok İşaretli İrtibat Ağı Şeması</title>
<style>
  :root {
    --navy: #1F4E78;
    --navy-dark: #153654;
    --bg: #F3F6FA;
    --card: #FFFFFF;
    --border: #CBD5E1;
    --text: #0F172A;
    --muted: #475569;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: "Segoe UI", system-ui, -apple-system, sans-serif; }
  body { background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
  header {
    background: var(--navy); color: #fff; padding: 10px 18px;
    display: flex; align-items: center; justify-content: space-between; flex-shrink: 0;
    box-shadow: 0 2px 6px rgba(15,23,42,0.15);
  }
  header h1 { font-size: 16px; font-weight: 700; letter-spacing: 0.2px; }
  header .sub { font-size: 12px; color: #CBD5E1; margin-top: 2px; }
  .export-btns { display: flex; gap: 8px; }
  button.btn {
    border: 1px solid rgba(255,255,255,0.25); background: #2563EB; color: #fff;
    padding: 6px 12px; border-radius: 6px; font-size: 12px; font-weight: 600; cursor: pointer;
    transition: background 0.15s;
  }
  button.btn:hover { background: #1D4ED8; }
  button.btn-amber { background: #D97706; border-color: #B45309; }
  button.btn-amber:hover { background: #B45309; }
  button.btn-light { background: #FFFFFF; color: var(--navy); border: 1px solid var(--border); }
  button.btn-light:hover { background: #F1F5F9; }

  .toolbar {
    background: var(--card); border-bottom: 1px solid var(--border);
    padding: 8px 16px; display: flex; flex-wrap: wrap; gap: 14px; align-items: center; flex-shrink: 0;
    font-size: 12.5px;
  }
  .ctrl-group { display: flex; align-items: center; gap: 6px; }
  .ctrl-group label { font-weight: 600; color: #334155; }
  select, input[type="number"], input[type="text"] {
    padding: 4px 8px; border: 1px solid var(--border); border-radius: 5px; font-size: 12.5px; background: #fff;
  }
  input[type="range"] { width: 120px; accent-color: var(--navy); cursor: pointer; }
  .badge-n {
    background: var(--navy); color: #fff; font-weight: 700; padding: 2px 8px;
    border-radius: 10px; min-width: 34px; text-align: center; font-size: 12px;
  }
  .chk-lbl { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; font-weight: 500; color: #1E293B; user-select: none; }

  .workspace { flex: 1; display: flex; position: relative; overflow: hidden; }
  #canvas-wrap { flex: 1; background: #FFFFFF; position: relative; overflow: hidden; cursor: grab; }
  #canvas-wrap:active { cursor: grabbing; }
  svg#net-svg { width: 100%; height: 100%; display: block; user-select: none; }

  .legend-bar {
    position: absolute; left: 14px; bottom: 14px; background: rgba(255,255,255,0.95);
    border: 1px solid var(--border); border-radius: 8px; padding: 9px 13px;
    box-shadow: 0 4px 12px rgba(15,23,42,0.08); font-size: 11.5px; display: flex; flex-wrap: wrap; gap: 12px;
  }
  .leg-item { display: flex; align-items: center; gap: 5px; font-weight: 600; color: #1E293B; }
  .dot { width: 12px; height: 12px; border-radius: 50%; display: inline-block; }
  .line-out { width: 18px; height: 3px; background: #1D4ED8; display: inline-block; }
  .line-in { width: 18px; height: 3px; background: #059669; display: inline-block; }

  .side-panel {
    width: 320px; background: var(--card); border-left: 1px solid var(--border);
    display: flex; flex-direction: column; flex-shrink: 0;
  }
  .side-hdr { padding: 10px 14px; background: #F8FAFC; border-bottom: 1px solid var(--border); font-weight: 700; font-size: 13px; color: var(--navy); }
  .side-body { padding: 12px 14px; overflow-y: auto; flex: 1; font-size: 12.5px; line-height: 1.5; }
  .stat-card { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; padding: 9px 11px; margin-bottom: 10px; }
  .stat-row { display: flex; justify-content: space-between; padding: 3px 0; border-bottom: 1px dashed #E2E8F0; }
  .stat-row:last-child { border-bottom: none; }
  .mini-table { width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 11.5px; }
  .mini-table th { background: var(--navy); color: #fff; padding: 5px 6px; text-align: left; }
  .mini-table td { padding: 4px 6px; border-bottom: 1px solid #E2E8F0; }
  .mini-table tr:nth-child(even) { background: #F8FAFC; }

  @media print {
    header, .toolbar, .side-panel { display: none !important; }
    body, .workspace, #canvas-wrap { height: 100vh; width: 100vw; background: #fff; }
  }
</style>
</head>
<body>
<header>
  <div>
    <h1>BİLİRKİŞİ HTS ANALİZİ — OK İŞARETLİ İRTİBAT AĞI ŞEMASI</h1>
    <div class="sub" id="hdr-meta">Yönlü İletişim Yoğunluğu, Hedefler Arası İrtibat ve Ortak 3. Şahıs (Köprü) Şeması</div>
  </div>
  <div class="export-btns">
    <button class="btn btn-light" onclick="resetLayout()">🎯 Merkezle / Düzenle</button>
    <button class="btn btn-amber" onclick="downloadPNG()">📸 PNG Resim İndir (Rapor İçin)</button>
    <button class="btn" onclick="downloadSVG()">📐 SVG Vektörel İndir</button>
    <button class="btn btn-light" onclick="window.print()">🖨️ Yazdır / PDF</button>
  </div>
</header>

<div class="toolbar">
  <div class="ctrl-group">
    <label for="mode-sel">Görünüm:</label>
    <select id="mode-sel" onchange="rebuildGraph()">
      <option value="topn">Tüm İrtibatlar (İlk N Kişi)</option>
      <option value="targets_only">Yalnızca Hedefler Arası Ağ</option>
      <option value="bridges">Hedefler + Ortak 3. Şahıs (Köprüler)</option>
      <option value="relatives">Hedefler + Nüfus Kaydı Akrabaları</option>
    </select>
  </div>

  <div class="ctrl-group">
    <label for="target-sel">Hedef:</label>
    <select id="target-sel" onchange="rebuildGraph()">
      <option value="ALL">Tüm Hedef Numaralar</option>
    </select>
  </div>

  <div class="ctrl-group">
    <label for="topn-range">İlk N Kişi:</label>
    <input type="range" id="topn-range" min="5" max="105" step="5" value="20" oninput="onTopNInput()">
    <span class="badge-n" id="topn-lbl">20</span>
  </div>

  <div class="ctrl-group">
    <label for="min-calls">Min. İletişim:</label>
    <input type="number" id="min-calls" min="1" max="10000" value="1" style="width:62px" onchange="rebuildGraph()">
  </div>

  <label class="chk-lbl"><input type="checkbox" id="hide-service" checked onchange="rebuildGraph()"> Kısa Kod / Servisleri Gizle</label>
  <label class="chk-lbl"><input type="checkbox" id="hide-fwd" checked onchange="rebuildGraph()"> Yönlendirmeleri Gizle</label>
  <label class="chk-lbl"><input type="checkbox" id="show-dur" onchange="renderSVG()"> Süreyi de Yaz</label>

  <div class="ctrl-group">
    <input type="text" id="search-box" placeholder="🔍 İsim veya Numara Ara..." style="width:165px" oninput="renderSVG()">
  </div>
</div>

<div class="workspace">
  <div id="canvas-wrap">
    <svg id="net-svg" xmlns="http://www.w3.org/2000/svg"></svg>
    <div class="legend-bar">
      <div class="leg-item"><span class="dot" style="background:#1F4E78;border:2.5px solid #DC2626"></span> Hedef Şüpheli</div>
      <div class="leg-item"><span class="dot" style="background:#D97706;border:2px solid #FEF3C7"></span> Ortak 3. Şahıs (Köprü)</div>
      <div class="leg-item"><span class="dot" style="background:#7C3AED"></span> Nüfus Akrabası</div>
      <div class="leg-item"><span class="dot" style="background:#2563EB"></span> Normal Abone</div>
      <div class="leg-item"><span class="line-out"></span> Giden Ok (Aradı/SMS)</div>
      <div class="leg-item"><span class="line-in"></span> Gelen Ok (Arandı)</div>
    </div>
  </div>
  <div class="side-panel">
    <div class="side-hdr">📊 Seçili Düğüm / İrtibat Detayı</div>
    <div class="side-body" id="inspector"></div>
  </div>
</div>

<script>
const RAW = __HTS_NETWORK_JSON__;

const svg = document.getElementById("net-svg");
const inspector = document.getElementById("inspector");
let activeNodes = [];
let activeEdges = [];
let nodeById = {};
let viewTransform = { x: 0, y: 0, k: 1.0 };
let dragNode = null;
let isPanning = false;
let panStart = { x: 0, y: 0 };
let selectedNodeId = null;

function initControls() {
  const tSel = document.getElementById("target-sel");
  RAW.targets.forEach(t => {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.label;
    tSel.appendChild(opt);
  });
  const range = document.getElementById("topn-range");
  range.value = Math.min(100, Math.max(5, RAW.default_top_n || 20));
  document.getElementById("topn-lbl").textContent = range.value;
  document.getElementById("hdr-meta").textContent =
    `Oluşturulma: ${RAW.generated_at} • Toplam Hedef: ${RAW.targets.length} • Düğümleri fareyle sürükleyip düzenleyebilir, tekerlekle yakınlaştırabilirsiniz.`;
}

function onTopNInput() {
  const v = parseInt(document.getElementById("topn-range").value, 10);
  document.getElementById("topn-lbl").textContent = v > 100 ? "Tümü" : String(v);
  rebuildGraph();
}

function formatSec(sn) {
  if (!sn || sn <= 0) return "0 sn";
  return sn.toLocaleString("tr-TR") + " sn";
}

function shortNodeTitle(n) {
  const nm = (n.name || "").trim();
  if (!nm) return n.id;
  const parts = nm.split(/\s+/);
  const disp = parts.length > 2 ? (parts[0] + " " + parts[parts.length - 1]) : nm;
  return disp.length > 22 ? disp.slice(0, 20) + "…" : disp;
}

function rebuildGraph() {
  const mode = document.getElementById("mode-sel").value;
  const targetFilter = document.getElementById("target-sel").value;
  const topRaw = parseInt(document.getElementById("topn-range").value, 10);
  const topLimit = topRaw > 100 ? 999999 : topRaw;
  const minCalls = Math.max(1, parseInt(document.getElementById("min-calls").value || "1", 10));
  const hideService = document.getElementById("hide-service").checked;
  const hideFwd = document.getElementById("hide-fwd").checked;

  const prevPos = {};
  activeNodes.forEach(n => { prevPos[n.id] = { x: n.x, y: n.y, pinned: n.pinned }; });

  const allNodesMap = {};
  RAW.nodes.forEach(n => { allNodesMap[n.id] = Object.assign({}, n); });

  // Her hedef için görünür sıra sayacı (servis gizlendiğinde gerçek ilk N kişiyi tam doldurması için!)
  const perTargetRank = {};
  const filteredEdges = [];

  const sortedEdges = RAW.edges.slice().sort((a, b) => b.total - a.total);
  // Önce hedef bazlı sıralamayı korumak için orijinal rank'a göre değerlendir
  const byOriginalOrder = RAW.edges.slice().sort((a, b) => (a.rank - b.rank) || (b.total - a.total));

  byOriginalOrder.forEach(e => {
    if (e.total < minCalls) return;
    if (hideService && e.is_service) return;
    if (hideFwd && e.is_forwarding) return;
    if (targetFilter !== "ALL" && e.source !== targetFilter && e.target !== targetFilter) return;

    if (mode === "targets_only" && !e.is_inter_target) return;
    if (mode === "bridges" && !e.is_inter_target && !e.is_bridge) return;
    if (mode === "relatives" && !e.is_inter_target && !e.is_relative) return;

    if (mode === "topn" && !e.is_inter_target) {
      const cnt = (perTargetRank[e.source] || 0) + 1;
      if (cnt > topLimit && !e.is_bridge && !e.is_relative) return;
      perTargetRank[e.source] = cnt;
    }
    filteredEdges.push(e);
  });

  const usedIds = new Set();
  if (targetFilter === "ALL") {
    RAW.targets.forEach(t => usedIds.add(t.id));
  } else {
    usedIds.add(targetFilter);
  }
  filteredEdges.forEach(e => { usedIds.add(e.source); usedIds.add(e.target); });

  activeNodes = [];
  nodeById = {};
  usedIds.forEach(id => {
    if (allNodesMap[id]) {
      const nd = allNodesMap[id];
      if (prevPos[id]) {
        nd.x = prevPos[id].x;
        nd.y = prevPos[id].y;
        nd.pinned = prevPos[id].pinned;
      }
      activeNodes.push(nd);
      nodeById[id] = nd;
    }
  });
  activeEdges = filteredEdges;

  layoutNodes(Object.keys(prevPos).length === 0);
  renderSVG();
  updateInspector();
}

function layoutNodes(forceFresh) {
  const rect = svg.getBoundingClientRect();
  const W = Math.max(820, rect.width || 1100);
  const H = Math.max(560, rect.height || 700);
  const cx = W / 2;
  const cy = H / 2;

  const targets = activeNodes.filter(n => n.role === "target");
  const bridges = activeNodes.filter(n => n.role === "bridge" || n.role === "relative");
  const others = activeNodes.filter(n => n.role !== "target" && n.role !== "bridge" && n.role !== "relative");

  // 1. Hedefleri merkeze dengeli yerleştir
  targets.forEach((t, idx) => {
    if (!forceFresh && typeof t.x === "number" && t.pinned) return;
    if (targets.length === 1) {
      t.x = cx; t.y = cy;
    } else {
      const rT = Math.min(W, H) * (targets.length === 2 ? 0.20 : 0.24);
      const ang = (2 * Math.PI * idx) / targets.length - Math.PI / 2;
      t.x = cx + rT * Math.cos(ang);
      t.y = cy + rT * Math.sin(ang);
    }
  });

  // 2. Köprüleri bağlı olduğu hedeflerin ağırlık merkezine yerleştir
  const adjTargets = {};
  activeEdges.forEach(e => {
    if (nodeById[e.source] && nodeById[e.target]) {
      if (nodeById[e.source].role === "target") {
        (adjTargets[e.target] = adjTargets[e.target] || []).push(nodeById[e.source]);
      }
      if (nodeById[e.target].role === "target") {
        (adjTargets[e.source] = adjTargets[e.source] || []).push(nodeById[e.target]);
      }
    }
  });

  bridges.forEach((b, idx) => {
    if (!forceFresh && typeof b.x === "number" && b.pinned) return;
    const tList = adjTargets[b.id] || targets;
    if (tList.length >= 2) {
      let sx = 0, sy = 0;
      tList.forEach(t => { sx += t.x; sy += t.y; });
      const ang = (2 * Math.PI * idx) / Math.max(1, bridges.length);
      const jitter = 45 + (idx % 3) * 26;
      b.x = (sx / tList.length) + jitter * Math.cos(ang);
      b.y = (sy / tList.length) + jitter * Math.sin(ang);
    } else if (tList.length === 1) {
      const ang = (2 * Math.PI * idx) / Math.max(1, bridges.length);
      b.x = tList[0].x + 150 * Math.cos(ang);
      b.y = tList[0].y + 150 * Math.sin(ang);
    } else {
      b.x = cx; b.y = cy;
    }
  });

  // 3. Diğer kişileri bağlı olduğu hedefin dış yayına diz
  const byHub = {};
  others.forEach(o => {
    const hub = (adjTargets[o.id] && adjTargets[o.id][0]) ? adjTargets[o.id][0].id : "CENTER";
    (byHub[hub] = byHub[hub] || []).push(o);
  });

  Object.keys(byHub).forEach(hubId => {
    const group = byHub[hubId];
    const hubNode = nodeById[hubId] || { x: cx, y: cy };
    const outAngleBase = (targets.length <= 1) ? 0 : Math.atan2(hubNode.y - cy, hubNode.x - cx);
    const spread = (targets.length <= 1) ? (2 * Math.PI) : Math.min(2 * Math.PI, Math.PI * 1.25);

    group.forEach((nd, i) => {
      if (!forceFresh && typeof nd.x === "number" && nd.pinned) return;
      const ring = Math.floor(i / 18);
      const radius = (targets.length <= 1 ? 215 : 165) + ring * 82 + (i % 2) * 22;
      let ang;
      if (targets.length <= 1) {
        ang = (2 * Math.PI * i) / group.length - Math.PI / 2;
      } else {
        const frac = group.length === 1 ? 0.5 : (i / (group.length - 1));
        ang = outAngleBase - spread / 2 + frac * spread;
      }
      nd.x = hubNode.x + radius * Math.cos(ang);
      nd.y = hubNode.y + radius * Math.sin(ang);
    });
  });

  // 4. Hafif itme (düğüm üst üste binmesini önleyen hızlı fizik adımı)
  for (let iter = 0; iter < 42; iter++) {
    for (let i = 0; i < activeNodes.length; i++) {
      for (let j = i + 1; j < activeNodes.length; j++) {
        const a = activeNodes[i], b = activeNodes[j];
        let dx = b.x - a.x, dy = b.y - a.y;
        let d2 = dx * dx + dy * dy;
        const minDist = (a.role === "target" || b.role === "target") ? 92 : 68;
        if (d2 < 1) { dx = 1; dy = 0; d2 = 1; }
        const d = Math.sqrt(d2);
        if (d < minDist) {
          const push = (minDist - d) * 0.42;
          const ux = dx / d, uy = dy / d;
          if (!a.pinned && a.role !== "target") { a.x -= ux * push; a.y -= uy * push; }
          if (!b.pinned && b.role !== "target") { b.x += ux * push; b.y += uy * push; }
        }
      }
    }
  }
}

function resetLayout() {
  activeNodes.forEach(n => { n.pinned = false; });
  viewTransform = { x: 0, y: 0, k: 1.0 };
  layoutNodes(true);
  renderSVG();
}

function nodeColors(n) {
  if (n.role === "target") return { fill: "#1F4E78", stroke: "#DC2626", sw: 3.5, r: 24 };
  if (n.role === "bridge") return { fill: "#D97706", stroke: "#FEF3C7", sw: 3.0, r: 18 };
  if (n.role === "relative") return { fill: "#7C3AED", stroke: "#EDE9FE", sw: 2.8, r: 18 };
  if (n.role === "service") return { fill: "#64748B", stroke: "#E2E8F0", sw: 1.8, r: 14 };
  return { fill: "#2563EB", stroke: "#DBEAFE", sw: 2.0, r: 15 };
}

function edgeWidth(cnt) {
  if (cnt <= 1) return 1.5;
  return Math.min(6.2, 1.4 + Math.log10(cnt + 1) * 2.1);
}

function escapeXml(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function buildDirectedCurve(x1, y1, x2, y2, r1, r2, bendOffset) {
  const dx = x2 - x1, dy = y2 - y1;
  const dist = Math.hypot(dx, dy) || 1;
  const ux = dx / dist, uy = dy / dist;
  const nx = -uy, ny = ux;

  const mx = (x1 + x2) / 2 + nx * bendOffset;
  const my = (y1 + y2) / 2 + ny * bendOffset;

  // Başlangıç ve bitişi düğüm yarıçapı dışına kırp (ok ucu net görünsün)
  const sDist = Math.hypot(mx - x1, my - y1) || 1;
  const sx = x1 + ((mx - x1) / sDist) * (r1 + 2);
  const sy = y1 + ((my - y1) / sDist) * (r1 + 2);

  const eDist = Math.hypot(x2 - mx, y2 - my) || 1;
  const ex = x2 - ((x2 - mx) / eDist) * (r2 + 7);
  const ey = y2 - ((y2 - my) / eDist) * (r2 + 7);

  // Etiket konumu (kuadratik Bezier t=0.5 noktası)
  const lx = 0.25 * sx + 0.5 * mx + 0.25 * ex;
  const ly = 0.25 * sy + 0.5 * my + 0.25 * ey;
  return { d: `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${mx.toFixed(1)} ${my.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`, lx, ly };
}

function renderSVG() {
  const showDur = document.getElementById("show-dur").checked;
  const q = (document.getElementById("search-box").value || "").trim().toUpperCase();

  let parts = [];
  parts.push(`<defs>
    <marker id="arrow-out" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#1D4ED8"/>
    </marker>
    <marker id="arrow-in" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto-start-reverse">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#059669"/>
    </marker>
    <marker id="arrow-target" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#DC2626"/>
    </marker>
  </defs>`);

  parts.push(`<g id="viewport" transform="translate(${viewTransform.x.toFixed(1)},${viewTransform.y.toFixed(1)}) scale(${viewTransform.k.toFixed(3)})">`);

  const labelBadges = [];

  // Kenarlar (Giden ve Gelen ayrı yönlü oklar)
  activeEdges.forEach(e => {
    const src = nodeById[e.source];
    const tgt = nodeById[e.target];
    if (!src || !tgt) return;

    const cSrc = nodeColors(src), cTgt = nodeColors(tgt);
    const hasBoth = (e.out_cnt > 0 && e.in_cnt > 0);
    const bend = hasBoth ? 22 : 0;
    const dim = (selectedNodeId && selectedNodeId !== src.id && selectedNodeId !== tgt.id) ? 0.20 : 0.88;

    if (e.out_cnt > 0) {
      const curve = buildDirectedCurve(src.x, src.y, tgt.x, tgt.y, cSrc.r, cTgt.r, bend);
      const col = e.is_inter_target ? "#DC2626" : "#1D4ED8";
      const mk = e.is_inter_target ? "url(#arrow-target)" : "url(#arrow-out)";
      const w = edgeWidth(e.out_cnt);
      parts.push(`<path d="${curve.d}" fill="none" stroke="${col}" stroke-width="${w.toFixed(2)}" stroke-opacity="${dim}" marker-end="${mk}"/>`);
      if (dim > 0.3) {
        const lbl = showDur && e.dur_sn > 0 ? `${e.out_cnt} (${e.dur_sn} sn)` : `${e.out_cnt}`;
        labelBadges.push({ x: curve.lx, y: curve.ly, text: lbl, color: col });
      }
    }

    if (e.in_cnt > 0) {
      const curve = buildDirectedCurve(tgt.x, tgt.y, src.x, src.y, cTgt.r, cSrc.r, bend);
      const col = e.is_inter_target ? "#B91C1C" : "#059669";
      const mk = e.is_inter_target ? "url(#arrow-target)" : "url(#arrow-in)";
      const w = edgeWidth(e.in_cnt);
      parts.push(`<path d="${curve.d}" fill="none" stroke="${col}" stroke-width="${w.toFixed(2)}" stroke-opacity="${dim}" marker-end="${mk}"/>`);
      if (dim > 0.3) {
        const lbl = `${e.in_cnt}`;
        labelBadges.push({ x: curve.lx, y: curve.ly, text: lbl, color: col });
      }
    }
  });

  // Ok üzeri arama sayısı rozetleri
  labelBadges.forEach(b => {
    const tw = Math.max(20, b.text.length * 6.4 + 8);
    parts.push(`<g transform="translate(${b.x.toFixed(1)},${b.y.toFixed(1)})">
      <rect x="${(-tw/2).toFixed(1)}" y="-8.5" width="${tw.toFixed(1)}" height="16" rx="4" fill="#FFFFFF" fill-opacity="0.93" stroke="${b.color}" stroke-width="1"/>
      <text x="0" y="3.5" text-anchor="middle" font-size="10.5" font-weight="700" fill="${b.color}">${escapeXml(b.text)}</text>
    </g>`);
  });

  // Düğümler
  activeNodes.forEach(n => {
    const st = nodeColors(n);
    const matched = q && ((n.id || "").toUpperCase().includes(q) || (n.name || "").toUpperCase().includes(q));
    const isSel = selectedNodeId === n.id;
    let op = 1.0;
    if (q && !matched) op = 0.25;

    parts.push(`<g class="node-g" data-id="${escapeXml(n.id)}" transform="translate(${n.x.toFixed(1)},${n.y.toFixed(1)})" opacity="${op}" style="cursor:pointer">`);
    if (isSel || matched) {
      parts.push(`<circle r="${st.r + 6}" fill="none" stroke="#F59E0B" stroke-width="3.2" stroke-dasharray="4,2"/>`);
    }
    if (n.role === "bridge") {
      parts.push(`<circle r="${st.r + 3}" fill="none" stroke="#D97706" stroke-width="1.6"/>`);
    }
    parts.push(`<circle r="${st.r}" fill="${st.fill}" stroke="${st.stroke}" stroke-width="${st.sw}"/>`);

    const iconTxt = n.role === "target" ? "HEDEF" : (n.role === "bridge" ? "KÖPRÜ" : (n.role === "relative" ? "AKRABA" : ""));
    if (iconTxt) {
      parts.push(`<text x="0" y="3.5" text-anchor="middle" font-size="8.5" font-weight="700" fill="#FFFFFF">${iconTxt}</text>`);
    }

    const title = shortNodeTitle(n);
    const subLine = n.name ? n.id : "";
    const kinLine = n.kinship ? `[${n.kinship}]` : "";

    parts.push(`<text x="0" y="${st.r + 14}" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0F172A" stroke="#FFFFFF" stroke-width="3" paint-order="stroke">${escapeXml(title)}</text>`);
    if (subLine) {
      parts.push(`<text x="0" y="${st.r + 26}" text-anchor="middle" font-size="10" font-weight="600" fill="#475569" stroke="#FFFFFF" stroke-width="2.5" paint-order="stroke">${escapeXml(subLine)}</text>`);
    }
    if (kinLine) {
      parts.push(`<text x="0" y="${st.r + 38}" text-anchor="middle" font-size="10" font-weight="700" fill="#6D28D9" stroke="#FFFFFF" stroke-width="2.5" paint-order="stroke">${escapeXml(kinLine)}</text>`);
    }
    parts.push(`</g>`);
  });

  parts.push(`</g>`);
  svg.innerHTML = parts.join("");

  svg.querySelectorAll(".node-g").forEach(el => {
    el.addEventListener("mousedown", onNodeMouseDown);
    el.addEventListener("click", onNodeClick);
  });
}

function onNodeMouseDown(ev) {
  ev.stopPropagation();
  const id = ev.currentTarget.getAttribute("data-id");
  dragNode = nodeById[id] || null;
  if (dragNode) dragNode.pinned = true;
}

function onNodeClick(ev) {
  ev.stopPropagation();
  const id = ev.currentTarget.getAttribute("data-id");
  selectedNodeId = (selectedNodeId === id) ? null : id;
  renderSVG();
  updateInspector();
}

const wrap = document.getElementById("canvas-wrap");
wrap.addEventListener("mousedown", ev => {
  if (ev.target === svg || ev.target === wrap) {
    isPanning = true;
    panStart = { x: ev.clientX - viewTransform.x, y: ev.clientY - viewTransform.y };
  }
});
window.addEventListener("mousemove", ev => {
  if (dragNode) {
    const rect = svg.getBoundingClientRect();
    dragNode.x = (ev.clientX - rect.left - viewTransform.x) / viewTransform.k;
    dragNode.y = (ev.clientY - rect.top - viewTransform.y) / viewTransform.k;
    renderSVG();
  } else if (isPanning) {
    viewTransform.x = ev.clientX - panStart.x;
    viewTransform.y = ev.clientY - panStart.y;
    renderSVG();
  }
});
window.addEventListener("mouseup", () => {
  if (dragNode) { dragNode = null; return; }
  isPanning = false;
});
wrap.addEventListener("dblclick", ev => {
  if (ev.target === svg) {
    selectedNodeId = null;
    renderSVG();
    updateInspector();
  }
});
wrap.addEventListener("wheel", ev => {
  ev.preventDefault();
  const rect = svg.getBoundingClientRect();
  const mx = ev.clientX - rect.left;
  const my = ev.clientY - rect.top;
  const factor = ev.deltaY < 0 ? 1.12 : 0.89;
  const newK = Math.min(3.5, Math.max(0.25, viewTransform.k * factor));
  viewTransform.x = mx - (mx - viewTransform.x) * (newK / viewTransform.k);
  viewTransform.y = my - (my - viewTransform.y) * (newK / viewTransform.k);
  viewTransform.k = newK;
  renderSVG();
}, { passive: false });

function updateInspector() {
  if (!selectedNodeId || !nodeById[selectedNodeId]) {
    const bridgeCnt = activeNodes.filter(n => n.role === "bridge").length;
    const relCnt = activeNodes.filter(n => n.role === "relative").length;
    inspector.innerHTML = `
      <div class="stat-card">
        <div class="stat-row"><span>Görünür Kişi / Düğüm:</span><b>${activeNodes.length}</b></div>
        <div class="stat-row"><span>Görünür İletişim Bağı:</span><b>${activeEdges.length}</b></div>
        <div class="stat-row"><span>Ortak 3. Şahıs (Köprü):</span><b>${bridgeCnt}</b></div>
        <div class="stat-row"><span>Nüfus Kaydı Akrabası:</span><b>${relCnt}</b></div>
      </div>
      <p style="color:#475569;font-size:12px;">
        💡 <b>İpucu:</b> Herhangi bir kişinin üzerine tıklayarak sadece onun bağlantılarını vurgulayabilir;
        düğümleri fareyle sürükleyip istediğiniz düzene getirdikten sonra sağ üstten <b>PNG Resim İndir</b>
        butonuyla doğrudan bilirkişi raporunuza ekleyebilirsiniz. Seçimi kaldırmak için boş alana çift tıklayın.
      </p>`;
    return;
  }

  const nd = nodeById[selectedNodeId];
  const relEdges = activeEdges.filter(e => e.source === nd.id || e.target === nd.id)
    .sort((a, b) => b.total - a.total);

  let rowsHtml = relEdges.map(e => {
    const otherId = e.source === nd.id ? e.target : e.source;
    const other = nodeById[otherId] || { id: otherId, name: "" };
    const outC = e.source === nd.id ? e.out_cnt : e.in_cnt;
    const inC = e.source === nd.id ? e.in_cnt : e.out_cnt;
    return `<tr>
      <td><b>${escapeXml(other.name || other.id)}</b><br><span style="color:#64748B">${escapeXml(other.id)}</span></td>
      <td style="color:#1D4ED8;font-weight:700">${outC}</td>
      <td style="color:#059669;font-weight:700">${inC}</td>
      <td><b>${e.total}</b></td>
      <td>${formatSec(e.dur_sn)}</td>
    </tr>`;
  }).join("");

  inspector.innerHTML = `
    <div class="stat-card">
      <div style="font-weight:700;font-size:13.5px;color:#1F4E78;margin-bottom:4px">${escapeXml(nd.name || "İsimsiz Abone")}</div>
      <div class="stat-row"><span>Numara:</span><b>${escapeXml(nd.id)}</b></div>
      ${nd.tc ? `<div class="stat-row"><span>TC / Vergi No:</span><b>${escapeXml(nd.tc)}</b></div>` : ""}
      ${nd.kinship ? `<div class="stat-row"><span>Nüfus Yakınlığı:</span><b style="color:#6D28D9">${escapeXml(nd.kinship)}</b></div>` : ""}
      <div class="stat-row"><span>Bağlantı Sayısı:</span><b>${relEdges.length}</b></div>
    </div>
    <table class="mini-table">
      <thead><tr><th>Karşı Taraf</th><th>Giden</th><th>Gelen</th><th>Top.</th><th>Süre</th></tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;
}

function buildStandaloneSvgString() {
  const rect = svg.getBoundingClientRect();
  const W = Math.max(1200, Math.round(rect.width || 1280));
  const H = Math.max(820, Math.round(rect.height || 860));
  const clone = svg.cloneNode(true);
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  clone.setAttribute("width", W);
  clone.setAttribute("height", H);
  clone.setAttribute("viewBox", `0 0 ${W} ${H}`);

  const bg = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  bg.setAttribute("x", "0"); bg.setAttribute("y", "0");
  bg.setAttribute("width", W); bg.setAttribute("height", H);
  bg.setAttribute("fill", "#FFFFFF");
  clone.insertBefore(bg, clone.firstChild);

  const hdr = document.createElementNS("http://www.w3.org/2000/svg", "g");
  hdr.innerHTML = `
    <rect x="0" y="0" width="${W}" height="44" fill="#1F4E78"/>
    <text x="18" y="27" font-family="Segoe UI, Arial" font-size="15" font-weight="700" fill="#FFFFFF">BİLİRKİŞİ HTS ANALİZİ — OK İŞARETLİ İRTİBAT AĞI ŞEMASI (${escapeXml(RAW.generated_at)})</text>
    <rect x="14" y="${H - 42}" width="690" height="30" rx="6" fill="#F8FAFC" stroke="#CBD5E1"/>
    <circle cx="30" cy="${H - 27}" r="6" fill="#1F4E78" stroke="#DC2626" stroke-width="2"/><text x="42" y="${H - 23}" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="#0F172A">Hedef Şüpheli</text>
    <circle cx="145" cy="${H - 27}" r="6" fill="#D97706"/><text x="157" y="${H - 23}" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="#0F172A">Ortak 3. Şahıs (Köprü)</text>
    <circle cx="310" cy="${H - 27}" r="6" fill="#7C3AED"/><text x="322" y="${H - 23}" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="#0F172A">Nüfus Akrabası</text>
    <line x1="430" y1="${H - 27}" x2="452" y2="${H - 27}" stroke="#1D4ED8" stroke-width="3"/><text x="458" y="${H - 23}" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="#1D4ED8">Giden Ok</text>
    <line x1="530" y1="${H - 27}" x2="552" y2="${H - 27}" stroke="#059669" stroke-width="3"/><text x="558" y="${H - 23}" font-family="Segoe UI, Arial" font-size="11" font-weight="700" fill="#059669">Gelen Ok</text>
  `;
  clone.appendChild(hdr);
  return { xml: new XMLSerializer().serializeToString(clone), width: W, height: H };
}

function downloadSVG() {
  const { xml } = buildStandaloneSvgString();
  const blob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "HTS_Irtibat_Agi_Semasi.svg";
  a.click();
}

function downloadPNG() {
  const { xml, width, height } = buildStandaloneSvgString();
  const scale = 2.5;
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  const img = new Image();
  const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(svgBlob);
  img.onload = function() {
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    URL.revokeObjectURL(url);
    const a = document.createElement("a");
    a.href = canvas.toDataURL("image/png");
    a.download = "HTS_Irtibat_Agi_Semasi.png";
    a.click();
  };
  img.src = url;
}

initControls();
rebuildGraph();
</script>
</body>
</html>
"""
