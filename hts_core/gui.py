import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from typing import Any, Dict, List, Optional, Set, Tuple

from . import __build_date__, __version__
from .address_analyzer import (
    geocode_address_privacy_safe,
    parse_manual_coords_or_url,
)
from .analyzer import AnalysisConfig, run_full_analysis
from .exporter import export_to_excel
from .kmz_exporter import export_kmz_and_html_map
from .models import AddressEntry
from .network_exporter import export_contact_network_html
from .nufus_parser import parse_nufus_pdfs
from .parser import parse_hts_files_parallel
from .resilient_reader import open_rows_resilient_readonly
from .tr_gazetteer import parse_turkish_address
from .updater import apply_patch_file, get_app_base_dir
from .utils import clean_meta_text, fix_mojibake, normalize_phone, tr_ascii_fold, tr_upper

SKIP_DIRS = {".git", ".gemini", "__pycache__", "build", "dist", "updates", "venv", ".venv"}
COMPANION_REPORT_RE = re.compile(r"_ek\d+_", re.IGNORECASE)


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def _format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _quick_peek_addresses_from_files(
    hts_paths: List[str],
    nufus_paths: List[str],
) -> List[AddressEntry]:
    """
    Tüm CDR satırlarını beklemeden yalnızca dosyaların ilk ~160 üst bilgi satırından
    ABONE BİLGİLERİ adreslerini ve Nüfus PDF adreslerini <1 saniyede ön-okur.
    """
    entries: List[AddressEntry] = []
    seen: Set[Tuple[str, str]] = set()

    for fp in hts_paths:
        try:
            row_iter, _ = open_rows_resilient_readonly(fp)
        except Exception:
            continue
        sorgu_no = ""
        in_abone = False
        cols: Dict[str, int] = {}
        for idx, r in enumerate(row_iter):
            if idx > 180:
                break
            non_empty = [
                (ci, val) for ci, val in enumerate(r) if val is not None and str(val).strip() != ""
            ]
            if not non_empty:
                continue
            first = fix_mojibake(str(non_empty[0][1]).strip())
            first_up = tr_upper(first)
            if first_up.startswith("SORGULANAN NO") and len(non_empty) > 1:
                sorgu_no = normalize_phone(non_empty[1][1])
                continue
            if "SORGU SONUÇLARI" in first_up or "SORGU SONUCLARI" in first_up:
                break
            if "ABONE BİLGİLERİ" in first_up or "ABONE BILGILERI" in first_up:
                in_abone = True
                continue
            if first_up in ("SIRA NO", "SİRA NO"):
                cols = {}
                for ci, v in enumerate(r):
                    if v is None:
                        continue
                    vu = tr_upper(str(v).strip())
                    if vu == "NUMARA":
                        cols["numara"] = ci
                    elif vu == "AD":
                        cols["ad"] = ci
                    elif vu == "SOYAD":
                        cols["soyad"] = ci
                    elif vu == "ADRES":
                        cols["adres"] = ci
                    elif "TC KİMLİK" in vu or "TC KIMLIK" in vu:
                        cols["tc"] = ci
                if "adres" in cols:
                    in_abone = True
                continue
            sira_c = first[:-2] if first.endswith(".0") else first
            if in_abone and "adres" in cols and sira_c.isdigit():
                def _g(k: str) -> str:
                    ci = cols.get(k)
                    return fix_mojibake(str(r[ci]).strip()) if (ci is not None and ci < len(r) and r[ci] is not None) else ""

                t_no = normalize_phone(_g("numara")) or sorgu_no
                raw_addr = clean_meta_text(_g("adres"))
                if not raw_addr or len(raw_addr) < 5:
                    continue
                cleaned, p_il, p_ilce, p_mah = parse_turkish_address(raw_addr)
                dk = (t_no, tr_ascii_fold(cleaned))
                if dk in seen:
                    continue
                seen.add(dk)
                nm = f"{_g('ad')} {_g('soyad')}".strip()
                entries.append(
                    AddressEntry(
                        entry_id=f"{t_no}|{tr_ascii_fold(cleaned)}",
                        owner_type="HEDEF_ABONE",
                        target_no=t_no,
                        person_name=nm,
                        person_tc=clean_meta_text(_g("tc")),
                        yakinlik="Hedef Abone (BTK Kayıtlı Adres)",
                        source_label=os.path.basename(fp),
                        raw_address=raw_addr,
                        clean_address=cleaned,
                        parsed_il=p_il,
                        parsed_ilce=p_ilce,
                        parsed_mahalle=p_mah,
                    )
                )

    if nufus_paths:
        for ndoc in parse_nufus_pdfs(nufus_paths):
            for p in ndoc.persons:
                if not p.yerlesim_adresi or len(p.yerlesim_adresi.strip()) < 5:
                    continue
                cleaned, p_il, p_ilce, p_mah = parse_turkish_address(p.yerlesim_adresi)
                dk = ("", tr_ascii_fold(cleaned))
                if dk in seen:
                    continue
                seen.add(dk)
                entries.append(
                    AddressEntry(
                        entry_id=f"|{tr_ascii_fold(cleaned)}",
                        owner_type="NUFUS_KENDISI" if tr_ascii_fold(p.yakinlik) == "KENDISI" else "NUFUS_AKRABA",
                        target_no="",
                        person_name=p.tam_ad,
                        person_tc=p.tc_kimlik_no,
                        yakinlik=f"Nüfus ({p.yakinlik})",
                        source_label=ndoc.file_name,
                        raw_address=p.yerlesim_adresi,
                        clean_address=cleaned,
                        parsed_il=p_il,
                        parsed_ilce=p_ilce,
                        parsed_mahalle=p_mah,
                    )
                )
    return entries


class HtsAnalyzerApp:
    # Q20: Açılışta 1-12 tüm kutucuklar varsayılan olarak İŞARETLİ (True) gelir
    MODULE_DEFS: List[Tuple[str, str, bool]] = [
        ("run_abone_bildirim", "1. Abone Bildirim (İletişim Var/Yok)", True),
        ("run_ortak_baz_saydirilmis", "2. Ortak Baz — Saydırılmış", True),
        ("run_ortak_baz_detay", "3. Ortak Baz — Detaylı", True),
        ("run_kendi_aralarinda_saydirilmis", "4. Kendi Aralarında — Saydırılmış", True),
        ("run_kendi_aralarinda_detay", "5. Kendi Aralarında — Detaylı", True),
        ("run_tum_irtibat_saydirilmis", "6. Tüm İrtibat — Saydırılmış", True),
        ("run_tum_irtibat_detay", "7. Tüm İrtibat — Detaylı (GPRS Dahil)", True),
        ("run_baglanilan_bazlar", "8. Bağlanılan Bazlar — Saydırılmış", True),
        ("run_hedefler_ortak_imei", "9. Hedefler Arası Ortak IMEI", True),
        ("run_baz_kbaz_ortak_imei", "10. BAZ - Karşı BAZ Ortak IMEI", True),
        ("run_hedef_tum_imeiler", "11. Hedeflerin Tüm IMEI Cihazları", True),
        ("run_ortak_irtibatlar", "12. Ortak İrtibatlar (Köprü 3. Şahıs)", True),
    ]

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"Bilirkişi HTS Analiz Programı - v{__version__}")
        self.root.geometry("1120x815")
        self.root.minsize(980, 720)
        self.root.configure(bg="#F3F6FA")

        self.selected_files: List[str] = []
        self._selected_keys: Set[str] = set()
        self.nufus_pdf_files: List[str] = []
        self._nufus_keys: Set[str] = set()

        # Adres koordinat geçersiz kılmaları ve manuel eklenen adresler
        self.manual_address_overrides: Dict[str, Tuple[Optional[float], Optional[float], str, str]] = {}
        self.extra_manual_addresses: List[AddressEntry] = []

        self.last_output_path: Optional[str] = None
        self.last_network_path: Optional[str] = None
        self.last_kmz_path: Optional[str] = None
        self.last_map_html_path: Optional[str] = None

        self.is_running = False
        self.cancel_event = threading.Event()
        self._run_start_time: Optional[float] = None
        self._ui_queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()
        self.module_vars: Dict[str, tk.BooleanVar] = {}

        self._setup_styles()
        self._build_ui()
        self.root.after(120, self._poll_ui_queue)

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background="#F3F6FA")
        style.configure(
            "Card.TLabelframe",
            background="#FFFFFF",
            foreground="#1F4E78",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "Card.TLabelframe.Label",
            background="#FFFFFF",
            foreground="#1F4E78",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure("TLabel", background="#FFFFFF", foreground="#1E293B", font=("Segoe UI", 9))
        style.configure(
            "TCheckbutton", background="#FFFFFF", foreground="#1E293B", font=("Segoe UI", 9)
        )
        style.configure(
            "Primary.TButton",
            font=("Segoe UI", 10, "bold"),
            background="#1F4E78",
            foreground="#FFFFFF",
            padding=(14, 9),
        )
        style.map(
            "Primary.TButton", background=[("active", "#163A5C"), ("disabled", "#94A3B8")]
        )
        style.configure(
            "Danger.TButton",
            font=("Segoe UI", 9, "bold"),
            background="#DC2626",
            foreground="#FFFFFF",
            padding=(12, 8),
        )
        style.map(
            "Danger.TButton", background=[("active", "#B91C1C"), ("disabled", "#CBD5E1")]
        )
        style.configure("Action.TButton", font=("Segoe UI", 9, "bold"), padding=(8, 5))
        style.configure("Mini.TButton", font=("Segoe UI", 8, "bold"), padding=(7, 3))
        style.configure(
            "Treeview.Heading",
            font=("Segoe UI", 9, "bold"),
            background="#E2E8F0",
            foreground="#1E293B",
        )
        style.configure("Treeview", font=("Segoe UI", 9), rowheight=22)

    def _build_ui(self):
        header = tk.Frame(self.root, bg="#1F4E78", height=62)
        header.pack(fill=tk.X, side=tk.TOP)

        title_box = tk.Frame(header, bg="#1F4E78")
        title_box.pack(side=tk.LEFT, padx=16, pady=9)

        tk.Label(
            title_box,
            text="BİLİRKİŞİ HTS ANALİZ PROGRAMI",
            font=("Segoe UI", 14, "bold"),
            fg="#FFFFFF",
            bg="#1F4E78",
        ).pack(anchor="w")

        self.version_lbl = tk.Label(
            title_box,
            text=(
                f"Sürüm v{__version__} ({__build_date__})  •  Salt-Okunur Otomatik Onarım, "
                "İrtibat Ağı (.html), Google Earth (.kmz) ve Nüfus/Adres Çapraz Analiz"
            ),
            font=("Segoe UI", 9),
            fg="#CBD5E1",
            bg="#1F4E78",
        )
        self.version_lbl.pack(anchor="w")

        update_btn = tk.Button(
            header,
            text="🔄 Güncelleme Yükle (.htspatch)",
            font=("Segoe UI", 9, "bold"),
            bg="#F59E0B",
            fg="#1E293B",
            activebackground="#D97706",
            relief=tk.FLAT,
            padx=12,
            pady=6,
            cursor="hand2",
            command=self._on_apply_patch,
        )
        update_btn.pack(side=tk.RIGHT, padx=16, pady=13)

        main_frame = ttk.Frame(self.root, padding=11)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 1. Bölüm: İncelenecek HTS Dosyaları + Nüfus Kayıt PDF + Adres Yönetimi
        self.files_card = ttk.LabelFrame(
            main_frame,
            text=" 1. İncelenecek HTS Dosyaları (.xlsx, .xls, .pdf) — Seçili: 0 Dosya ",
            style="Card.TLabelframe",
            padding=8,
        )
        self.files_card.pack(fill=tk.X, expand=False, pady=(0, 7))

        btn_row = tk.Frame(self.files_card, bg="#FFFFFF")
        btn_row.pack(fill=tk.X, pady=(0, 6))

        ttk.Button(
            btn_row,
            text="➕ Dosya Ekle (.xlsx / .xls / .pdf)",
            style="Action.TButton",
            command=self._add_files,
        ).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(
            btn_row,
            text="📁 Klasör Seç",
            style="Action.TButton",
            command=self._scan_folder_dialog,
        ).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(
            btn_row,
            text="🗑️ Seçiliyi Çıkar",
            style="Action.TButton",
            command=self._remove_selected_file,
        ).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(
            btn_row,
            text="🧹 Temizle",
            style="Action.TButton",
            command=self._clear_files,
        ).pack(side=tk.LEFT)

        # Sağ taraf: PDF Nüfus Kayıt Örneği ve Adres/Koordinat Yönetimi
        ttk.Button(
            btn_row,
            text="📍 Adres / Koordinat Yönetimi",
            style="Action.TButton",
            command=self._open_address_manager_dialog,
        ).pack(side=tk.RIGHT)

        self.clear_nufus_btn = ttk.Button(
            btn_row,
            text="✖",
            style="Mini.TButton",
            command=self._clear_nufus_files,
        )
        self.clear_nufus_btn.pack(side=tk.RIGHT, padx=(2, 6))

        self.nufus_btn = ttk.Button(
            btn_row,
            text="📄 Nüfus Kayıt PDF Ekle (0)",
            style="Action.TButton",
            command=self._add_nufus_pdfs,
        )
        self.nufus_btn.pack(side=tk.RIGHT)

        tree_frame = tk.Frame(self.files_card, bg="#FFFFFF")
        tree_frame.pack(fill=tk.BOTH, expand=True)

        cols = ("sira", "dosya_adi", "tur_tahmin", "boyut", "tam_yol")
        self.file_tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=5)
        self.file_tree.heading("sira", text="#")
        self.file_tree.heading("dosya_adi", text="Dosya Adı")
        self.file_tree.heading("tur_tahmin", text="Algılanan Tür")
        self.file_tree.heading("boyut", text="Boyut")
        self.file_tree.heading("tam_yol", text="Konum")

        self.file_tree.column("sira", width=42, anchor="center", stretch=False)
        self.file_tree.column("dosya_adi", width=250, anchor="w")
        self.file_tree.column("tur_tahmin", width=155, anchor="center", stretch=False)
        self.file_tree.column("boyut", width=85, anchor="e", stretch=False)
        self.file_tree.column("tam_yol", width=460, anchor="w")

        tree_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=tree_scroll.set)
        self.file_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # 2. Bölüm: Yapılacak Analizler (Çentikler), Görsel Çıktılar ve Kriterler
        modules_card = ttk.LabelFrame(
            main_frame,
            text=" 2. Yapılacak Analizler (Çentik Seçimi), Görsel Şema/Harita ve Ortak Baz Kriteri ",
            style="Card.TLabelframe",
            padding=8,
        )
        modules_card.pack(fill=tk.X, pady=(0, 7))

        mod_top = tk.Frame(modules_card, bg="#FFFFFF")
        mod_top.pack(fill=tk.X, pady=(0, 5))

        tk.Label(
            mod_top,
            text="İşaretlediğiniz tablolar hesaplanır ve gerçek Excel Tarih/Saat formatıyla aktarılır:",
            font=("Segoe UI", 9, "bold"),
            fg="#334155",
            bg="#FFFFFF",
        ).pack(side=tk.LEFT)

        ttk.Button(
            mod_top,
            text="☐ Tümünü Kaldır",
            style="Mini.TButton",
            command=lambda: self._apply_module_preset("none"),
        ).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(
            mod_top,
            text="⚡ Hızlı Özet (7 Hariç)",
            style="Mini.TButton",
            command=lambda: self._apply_module_preset("fast"),
        ).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(
            mod_top,
            text="☑ Tümünü Seç (12)",
            style="Mini.TButton",
            command=lambda: self._apply_module_preset("all"),
        ).pack(side=tk.RIGHT)

        chk_grid = tk.Frame(modules_card, bg="#FFFFFF")
        chk_grid.pack(fill=tk.X, pady=(0, 6))
        for col_i in range(3):
            chk_grid.columnconfigure(col_i, weight=1)

        for idx, (attr, label, default_val) in enumerate(self.MODULE_DEFS):
            var = tk.BooleanVar(value=default_val)
            self.module_vars[attr] = var
            r_i = idx // 3
            c_i = idx % 3
            ttk.Checkbutton(chk_grid, text=label, variable=var).grid(
                row=r_i, column=c_i, sticky="w", padx=6, pady=2
            )

        ttk.Separator(modules_card, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(2, 6))

        # Görsel Çıktı ve Yeni Modül Satırı
        vis_row = tk.Frame(modules_card, bg="#FFFFFF")
        vis_row.pack(fill=tk.X, pady=(0, 6))

        self.export_network_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            vis_row,
            text="🕸️ Ok İşaretli İrtibat Ağı Şeması (.html) — İlk Kişi:",
            variable=self.export_network_var,
        ).pack(side=tk.LEFT)
        self.net_topn_var = tk.StringVar(value="20")
        ttk.Combobox(
            vis_row,
            textvariable=self.net_topn_var,
            values=("10", "20", "30", "50", "100"),
            width=4,
            state="readonly",
        ).pack(side=tk.LEFT, padx=(4, 18))

        self.export_kmz_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            vis_row,
            text="🌍 Google Earth (.kmz) + Uydu Harita (.html) — Hedef Başı İlk Baz:",
            variable=self.export_kmz_var,
        ).pack(side=tk.LEFT)
        self.kmz_topn_var = tk.StringVar(value="20")
        ttk.Combobox(
            vis_row,
            textvariable=self.kmz_topn_var,
            values=("10", "20", "50", "100", "Tümü"),
            width=6,
            state="readonly",
        ).pack(side=tk.LEFT, padx=(4, 18))

        self.run_adres_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            vis_row,
            text="🏠 Adres ↔ Baz Uyumu Tablosu",
            variable=self.run_adres_var,
        ).pack(side=tk.LEFT)

        # Ortak Baz Kriter Satırı
        p_row = tk.Frame(modules_card, bg="#FFFFFF")
        p_row.pack(fill=tk.X)

        ttk.Label(p_row, text="Ortak Baz Zaman Aralığı (Dakika ±):").pack(side=tk.LEFT, padx=(0, 5))
        self.minutes_var = tk.StringVar(value="5")
        ttk.Entry(p_row, textvariable=self.minutes_var, width=5, font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT, padx=(0, 16)
        )

        ttk.Label(p_row, text="Yakınlık Mesafesi (Metre <=):").pack(side=tk.LEFT, padx=(0, 5))
        self.distance_var = tk.StringVar(value="500")
        ttk.Entry(p_row, textvariable=self.distance_var, width=6, font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT, padx=(0, 18)
        )

        self.include_gprs_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            p_row,
            text="GPRS / İnternet Baz Kayıtlarını Ortak Baz ve Bağlanılan Baz Analizine Dahil Et",
            variable=self.include_gprs_var,
        ).pack(side=tk.LEFT)

        tk.Label(
            modules_card,
            text=(
                "Güvence: Orijinal delil dosyalarına asla dokunulmaz (salt-okunur). Bozuk/onarılmamış Excel dosyaları bellekte onarılır; "
                "1.000.000 satırı aşan tablolar otomatik _1, _2 sekmelerine ve _EK1 ciltlerine bölünür."
            ),
            font=("Segoe UI", 8),
            fg="#64748B",
            bg="#FFFFFF",
        ).pack(anchor="w", pady=(5, 0))

        # 3. Bölüm: Çalıştırma ve Tek Tık Açma Çubuğu
        action_bar = tk.Frame(main_frame, bg="#F3F6FA")
        action_bar.pack(fill=tk.X, pady=(0, 7))

        self.run_btn = ttk.Button(
            action_bar,
            text="🚀 ANALİZ ET VE RAPORLARI OLUŞTUR",
            style="Primary.TButton",
            command=self._start_analysis,
        )
        self.run_btn.pack(side=tk.LEFT)

        self.cancel_btn = ttk.Button(
            action_bar,
            text="⏹️ İptal",
            style="Danger.TButton",
            command=self._cancel_analysis,
            state=tk.DISABLED,
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(6, 0))

        self.open_excel_btn = ttk.Button(
            action_bar,
            text="📂 Excel Aç",
            style="Action.TButton",
            command=self._open_last_report,
            state=tk.DISABLED,
        )
        self.open_excel_btn.pack(side=tk.LEFT, padx=(8, 3))

        self.open_net_btn = ttk.Button(
            action_bar,
            text="🕸️ İrtibat Ağı Aç",
            style="Action.TButton",
            command=self._open_last_network,
            state=tk.DISABLED,
        )
        self.open_net_btn.pack(side=tk.LEFT, padx=3)

        self.open_kmz_btn = ttk.Button(
            action_bar,
            text="🌍 Google Earth'te Aç",
            style="Action.TButton",
            command=self._open_last_kmz,
            state=tk.DISABLED,
        )
        self.open_kmz_btn.pack(side=tk.LEFT, padx=3)

        self.open_map_btn = ttk.Button(
            action_bar,
            text="🗺️ Uydu Harita Aç",
            style="Action.TButton",
            command=self._open_last_html_map,
            state=tk.DISABLED,
        )
        self.open_map_btn.pack(side=tk.LEFT, padx=3)

        self.open_folder_btn = ttk.Button(
            action_bar,
            text="📁 Klasör",
            style="Action.TButton",
            command=self._open_last_folder,
            state=tk.DISABLED,
        )
        self.open_folder_btn.pack(side=tk.LEFT, padx=3)

        prog_box = tk.Frame(action_bar, bg="#F3F6FA")
        prog_box.pack(side=tk.RIGHT, pady=4)

        self.elapsed_lbl = tk.Label(
            prog_box, text="⏱️ 00:00", font=("Segoe UI", 9, "bold"), fg="#475569", bg="#F3F6FA"
        )
        self.elapsed_lbl.pack(side=tk.RIGHT, padx=(5, 0))

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_pct_lbl = tk.Label(
            prog_box, text="%0", font=("Segoe UI", 10, "bold"), fg="#1F4E78", bg="#F3F6FA", width=5
        )
        self.progress_pct_lbl.pack(side=tk.RIGHT)

        self.progress = ttk.Progressbar(
            prog_box, mode="determinate", maximum=100, variable=self.progress_var, length=135
        )
        self.progress.pack(side=tk.RIGHT, padx=(0, 3))

        log_card = ttk.LabelFrame(
            main_frame,
            text=" 3. İşlem Akışı ve Sonuç Özeti ",
            style="Card.TLabelframe",
            padding=8,
        )
        log_card.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(
            log_card,
            height=8,
            font=("Segoe UI", 9),
            bg="#F8FAFC",
            fg="#0F172A",
            insertbackground="#0F172A",
            relief=tk.SOLID,
            bd=1,
            padx=10,
            pady=8,
        )
        log_scroll = ttk.Scrollbar(log_card, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._log(f"Bilirkişi HTS Analiz Programı v{__version__} hazır.")
        self._log("1) Dosya Ekle veya Klasör Seç ile BTK dosyalarını (ve isteğe bağlı PDF Nüfus Kayıt Örneğini) ekleyin.")
        self._log("2) 'ANALİZ ET VE RAPORLARI OLUŞTUR' butonuyla Excel + Ok İşaretli İrtibat Ağı + Google Earth (.kmz) üretin.")

    def _apply_module_preset(self, preset: str):
        for attr, _, _ in self.MODULE_DEFS:
            if preset == "all":
                self.module_vars[attr].set(True)
            elif preset == "none":
                self.module_vars[attr].set(False)
            elif preset == "fast":
                self.module_vars[attr].set(attr != "run_tum_irtibat_detay")

    def _poll_ui_queue(self):
        logs_to_append: List[str] = []
        latest_pct: Optional[float] = None
        done_payload: Optional[Tuple[str, object]] = None

        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                logs_to_append.append(str(payload))
            elif kind == "pct":
                latest_pct = float(payload)  # type: ignore[arg-type]
            elif kind in ("done", "cancel", "error"):
                done_payload = (kind, payload)

        if logs_to_append:
            self.log_text.insert(tk.END, "".join(logs_to_append))
            self.log_text.see(tk.END)

        if latest_pct is not None:
            val = max(0.0, min(100.0, latest_pct))
            self.progress_var.set(val)
            self.progress_pct_lbl.configure(text=f"%{int(round(val))}")

        if self.is_running and self._run_start_time is not None:
            self.elapsed_lbl.configure(
                text=f"⏱️ {_format_elapsed(time.perf_counter() - self._run_start_time)}"
            )

        if done_payload is not None:
            kind, payload = done_payload
            if kind == "done":
                info = payload  # type: ignore[assignment]
                assert isinstance(info, dict)
                self.last_output_path = info.get("excel_path")
                self.last_network_path = info.get("network_path")
                self.last_kmz_path = info.get("kmz_path")
                self.last_map_html_path = info.get("map_html_path")
                self.is_running = False
                self.run_btn.configure(state=tk.NORMAL)
                self.cancel_btn.configure(state=tk.DISABLED)
                self.open_excel_btn.configure(
                    state=tk.NORMAL if (self.last_output_path and os.path.isfile(self.last_output_path)) else tk.DISABLED
                )
                self.open_net_btn.configure(
                    state=tk.NORMAL if (self.last_network_path and os.path.isfile(self.last_network_path)) else tk.DISABLED
                )
                self.open_kmz_btn.configure(
                    state=tk.NORMAL if (self.last_kmz_path and os.path.isfile(self.last_kmz_path)) else tk.DISABLED
                )
                self.open_map_btn.configure(
                    state=tk.NORMAL if (self.last_map_html_path and os.path.isfile(self.last_map_html_path)) else tk.DISABLED
                )
                self.open_folder_btn.configure(state=tk.NORMAL)
                if messagebox.askyesno(
                    "Analiz Tamamlandı",
                    f"{info['summary']}\n\nAna Excel raporunu şimdi açmak ister misiniz?",
                ):
                    self._open_last_report()
            elif kind == "cancel":
                self.progress_var.set(0.0)
                self.progress_pct_lbl.configure(text="%0")
                self.is_running = False
                self.run_btn.configure(state=tk.NORMAL)
                self.cancel_btn.configure(state=tk.DISABLED)
                self._log(f"🛑 {payload}")
            elif kind == "error":
                self.progress_var.set(0.0)
                self.progress_pct_lbl.configure(text="%0")
                self.is_running = False
                self.run_btn.configure(state=tk.NORMAL)
                self.cancel_btn.configure(state=tk.DISABLED)
                self._log(f"❌ HATA: {payload}")
                messagebox.showerror("Analiz Hatası", str(payload))

        self.root.after(120, self._poll_ui_queue)

    def _enqueue_log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._ui_queue.put(("log", f"[{ts}] {msg}\n"))

    def _enqueue_pct(self, pct: float):
        self._ui_queue.put(("pct", pct))

    def _set_progress(self, pct: float):
        val = max(0.0, min(100.0, float(pct)))
        self.progress_var.set(val)
        self.progress_pct_lbl.configure(text=f"%{int(round(val))}")
        self.root.update_idletasks()

    def _log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{ts}] {msg}\n")
        self.log_text.see(tk.END)

    def _add_unique_file(self, path: str) -> bool:
        if not path or not os.path.isfile(path):
            return False
        abs_p = os.path.abspath(path)
        key = _norm_path(abs_p)
        if key in self._selected_keys or key in self._nufus_keys:
            return False
        self._selected_keys.add(key)
        self.selected_files.append(abs_p)
        return True

    def _add_nufus_pdfs(self):
        paths = filedialog.askopenfilenames(
            title="e-Devlet / MERNİS / UYAP PDF Nüfus Kayıt Örneği Seçin",
            filetypes=[("PDF Dosyaları (*.pdf)", "*.pdf"), ("Tüm Dosyalar", "*.*")],
        )
        added = 0
        for p in paths:
            if not p or not os.path.isfile(p):
                continue
            abs_p = os.path.abspath(p)
            key = _norm_path(abs_p)
            if key not in self._nufus_keys:
                self._nufus_keys.add(key)
                self.nufus_pdf_files.append(abs_p)
                added += 1
        self._update_nufus_button_label()
        if added:
            self._log(f"📄 {added} adet PDF Nüfus Kayıt Örneği eklendi (Toplam: {len(self.nufus_pdf_files)}).")

    def _clear_nufus_files(self):
        if not self.nufus_pdf_files:
            return
        self.nufus_pdf_files.clear()
        self._nufus_keys.clear()
        self._update_nufus_button_label()
        self._log("Seçili Nüfus Kayıt Örneği PDF listesi temizlendi.")

    def _update_nufus_button_label(self):
        self.nufus_btn.configure(text=f"📄 Nüfus Kayıt PDF Ekle ({len(self.nufus_pdf_files)})")

    def _is_candidate_hts_file(self, filename: str) -> bool:
        low = filename.lower()
        if low.startswith(("~$", "ornek_", "rapor", "hts_")):
            return False
        if COMPANION_REPORT_RE.search(low):
            return False
        if any(k in low for k in ("rapor", "analiz_sonuc", "test_out", "stage1_test", "_irtibat_agi", "_harita")):
            return False
        return low.endswith((".xlsx", ".xls", ".pdf"))

    def _scan_directory(self, folder_path: str, recursive: bool = True) -> int:
        added = 0
        if not os.path.isdir(folder_path):
            return 0
        if recursive:
            for root_dir, dirs, files in os.walk(folder_path):
                dirs[:] = [d for d in sorted(dirs) if d.lower() not in SKIP_DIRS]
                for f in sorted(files):
                    if self._is_candidate_hts_file(f):
                        if self._add_unique_file(os.path.join(root_dir, f)):
                            added += 1
        else:
            for f in sorted(os.listdir(folder_path)):
                if self._is_candidate_hts_file(f):
                    if self._add_unique_file(os.path.join(folder_path, f)):
                        added += 1
        return added

    def _refresh_file_tree(self):
        for item in self.file_tree.get_children():
            self.file_tree.delete(item)
        total_bytes = 0
        for idx, p in enumerate(self.selected_files, start=1):
            fname = os.path.basename(p)
            try:
                sz = os.path.getsize(p)
                total_bytes += sz
                size_str = f"{sz / (1024 * 1024):.2f} MB"
            except Exception:
                size_str = "-"
            up = tr_upper(fname)
            if "NÜFUS" in up or "NUFUS" in up:
                tur = "NÜFUS KAYIT PDF"
            elif any(k in up for k in ("KBAZ", "KARŞI", "KARSI", "KARSİ", "KARŞİ")):
                tur = "KARŞI BAZ (KBAZ)"
            elif "BAZ" in up:
                tur = "HEDEF BAZ (BAZ)"
            else:
                tur = "Otomatik Algılanacak"
            self.file_tree.insert("", tk.END, values=(idx, fname, tur, size_str, p))

        total_mb = total_bytes / (1024 * 1024)
        self.files_card.configure(
            text=f" 1. İncelenecek HTS Dosyaları (.xlsx, .xls, .pdf) — Seçili: {len(self.selected_files)} Dosya ({total_mb:.1f} MB) "
        )

    def _scan_folder_dialog(self):
        folder = filedialog.askdirectory(
            title="HTS Dosyalarının Bulunduğu Klasörü Seçin",
            initialdir=get_app_base_dir(),
        )
        if not folder:
            return
        added = self._scan_directory(folder, recursive=True)
        self._refresh_file_tree()
        self._log(f"Seçilen klasörden {added} yeni dosya listeye eklendi.")

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="BTK / HTS Dosyalarını Seçin",
            filetypes=[
                ("Desteklenen HTS Dosyaları", "*.xlsx *.xls *.pdf *.csv *.xml *.html *.htm"),
                ("Excel Dosyaları", "*.xlsx *.xls"),
                ("PDF Dosyaları", "*.pdf"),
                ("Tüm Dosyalar", "*.*"),
            ],
        )
        for p in paths:
            self._add_unique_file(p)
        self._refresh_file_tree()

    def _remove_selected_file(self):
        sel = self.file_tree.selection()
        if not sel:
            return
        indices = sorted([self.file_tree.index(s) for s in sel], reverse=True)
        for i in indices:
            if 0 <= i < len(self.selected_files):
                removed = self.selected_files.pop(i)
                self._selected_keys.discard(_norm_path(removed))
        self._refresh_file_tree()

    def _clear_files(self):
        self.selected_files.clear()
        self._selected_keys.clear()
        self._refresh_file_tree()

    # ------------------------------------------------------------------
    # ADRES / KOORDİNAT YÖNETİMİ PENCERESİ (Q25: Hem Buton Arama Hem Google Maps Yapıştırma)
    # ------------------------------------------------------------------
    def _open_address_manager_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("📍 Şüpheli / Akraba Adres ve Koordinat Yönetimi (Google Earth & Baz Mesafesi)")
        dlg.geometry("940x540")
        dlg.configure(bg="#F3F6FA")
        dlg.transient(self.root)
        dlg.grab_set()

        top_note = tk.Label(
            dlg,
            text=(
                "Gizlilik Güvencesi (CMK 135): 'Adresten Koordinat Bul' butonuna bastığınızda dışarıya ASLA İsim, Soyisim, TC veya Telefon gönderilmez; "
                "yalnızca sokak/mahalle/ilçe/il metni aranır. Ayrıca Google Maps linki veya koordinat (36.7831, 34.5611) doğrudan yapıştırabilirsiniz."
            ),
            font=("Segoe UI", 8, "bold"),
            fg="#1E3A8A",
            bg="#DBEAFE",
            padx=10,
            pady=7,
            wraplength=900,
            justify="left",
        )
        top_note.pack(fill=tk.X, padx=10, pady=(10, 6))

        preview_entries = _quick_peek_addresses_from_files(self.selected_files, self.nufus_pdf_files)
        all_rows: List[AddressEntry] = list(preview_entries) + list(self.extra_manual_addresses)
        for ent in all_rows:
            ov = self.manual_address_overrides.get(ent.entry_id) or self.manual_address_overrides.get(
                f"{ent.target_no}|{tr_ascii_fold(ent.clean_address)}"
            )
            if ov:
                ent.lat, ent.lon, ent.coord_source, ent.geocode_display = ov

        t_frame = tk.Frame(dlg, bg="#FFFFFF")
        t_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        cols = ("hedef", "kisi", "yakinlik", "adres", "il_ilce", "koordinat", "kaynak")
        tv = ttk.Treeview(t_frame, columns=cols, show="headings", height=10)
        tv.heading("hedef", text="Hedef No")
        tv.heading("kisi", text="Kişi / Etiket")
        tv.heading("yakinlik", text="Nitelik")
        tv.heading("adres", text="Açık Adres")
        tv.heading("il_ilce", text="İl / İlçe")
        tv.heading("koordinat", text="Enlem, Boylam")
        tv.heading("kaynak", text="Durum")

        tv.column("hedef", width=92, anchor="center")
        tv.column("kisi", width=130, anchor="w")
        tv.column("yakinlik", width=135, anchor="w")
        tv.column("adres", width=250, anchor="w")
        tv.column("il_ilce", width=115, anchor="w")
        tv.column("koordinat", width=125, anchor="center")
        tv.column("kaynak", width=120, anchor="w")
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb = ttk.Scrollbar(t_frame, orient=tk.VERTICAL, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        def _refresh_tv():
            for ch in tv.get_children():
                tv.delete(ch)
            for idx, e in enumerate(all_rows):
                c_str = f"{e.lat}, {e.lon}" if e.has_coords else "-"
                tv.insert(
                    "",
                    tk.END,
                    iid=str(idx),
                    values=(
                        e.target_no or "Tümü",
                        e.person_name or "-",
                        e.yakinlik,
                        e.clean_address,
                        f"{e.parsed_il} / {e.parsed_ilce}".strip(" /"),
                        c_str,
                        e.coord_source or "Metin Uyumu Hazır",
                    ),
                )

        _refresh_tv()

        edit_box = ttk.LabelFrame(
            dlg,
            text=" Seçili Adres İçin Koordinat Yapıştır veya Otomatik Bul / Yeni Olay Yeri Ekle ",
            style="Card.TLabelframe",
            padding=8,
        )
        edit_box.pack(fill=tk.X, padx=10, pady=(4, 10))

        r1 = tk.Frame(edit_box, bg="#FFFFFF")
        r1.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(r1, text="Google Maps Linki veya Koordinat (Enlem, Boylam):").pack(side=tk.LEFT)
        coord_var = tk.StringVar()
        ttk.Entry(r1, textvariable=coord_var, width=42).pack(side=tk.LEFT, padx=6)

        status_var = tk.StringVar(value="Listeden bir adres seçin veya yeni olay yeri ekleyin.")

        def _save_override(ent: AddressEntry, lat: float, lon: float, src: str, disp: str):
            ent.lat = lat
            ent.lon = lon
            ent.coord_source = src
            ent.geocode_display = disp
            key = f"{ent.target_no}|{tr_ascii_fold(ent.clean_address)}"
            self.manual_address_overrides[key] = (lat, lon, src, disp)
            self.manual_address_overrides[ent.entry_id] = (lat, lon, src, disp)
            _refresh_tv()

        def _apply_pasted_coord():
            sel = tv.selection()
            if not sel:
                messagebox.showwarning("Seçim Yok", "Lütfen önce üstteki listeden bir adres satırı seçin.", parent=dlg)
                return
            parsed = parse_manual_coords_or_url(coord_var.get())
            if not parsed:
                messagebox.showerror(
                    "Geçersiz Koordinat",
                    "Koordinat veya Google Maps linki çözümlenemedi.\nÖrnek: 36.7831, 34.5611 veya Google Maps bağlantısı.",
                    parent=dlg,
                )
                return
            ent = all_rows[int(sel[0])]
            _save_override(ent, parsed[0], parsed[1], "Manuel / Google Maps", "")
            status_var.set(f"✔ Koordinat uygulandı: {parsed[0]}, {parsed[1]}")

        def _geocode_selected(only_selected: bool = True):
            targets_idx: List[int] = []
            if only_selected:
                sel = tv.selection()
                if not sel:
                    messagebox.showwarning("Seçim Yok", "Lütfen önce listeden bir adres satırı seçin.", parent=dlg)
                    return
                targets_idx = [int(s) for s in sel]
            else:
                targets_idx = [i for i, e in enumerate(all_rows) if not e.has_coords]
                if not targets_idx:
                    status_var.set("Tüm adreslerin koordinatı zaten mevcut.")
                    return

            status_var.set("🔍 Adres metni üzerinden koordinat aranıyor (kimlik bilgileri gönderilmez)...")
            dlg.update_idletasks()

            def _bg():
                found_cnt = 0
                for idx_e in targets_idx:
                    ent = all_rows[idx_e]
                    res = geocode_address_privacy_safe(
                        ent.raw_address or ent.clean_address,
                        forbidden_names=[ent.person_name],
                        forbidden_ids=[ent.person_tc, ent.target_no],
                    )
                    if res is not None:
                        lat, lon, disp, prec = res
                        found_cnt += 1
                        self.root.after(
                            0,
                            lambda e=ent, la=lat, lo=lon, p=prec, d=disp: (
                                _save_override(e, la, lo, f"Otomatik ({p})", d),
                                coord_var.set(f"{la}, {lo}"),
                            ),
                        )
                self.root.after(
                    0,
                    lambda: status_var.set(
                        f"✔ Arama tamamlandı: {found_cnt}/{len(targets_idx)} adres için koordinat bulundu (kontrol edip düzeltebilirsiniz)."
                    ),
                )

            threading.Thread(target=_bg, daemon=True).start()

        ttk.Button(r1, text="📌 Koordinatı Uygula", style="Action.TButton", command=_apply_pasted_coord).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(
            r1,
            text="🔍 Seçili Adresten Koordinat Bul",
            style="Action.TButton",
            command=lambda: _geocode_selected(True),
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            r1,
            text="⚡ Tüm Adresleri Otomatik Bul",
            style="Mini.TButton",
            command=lambda: _geocode_selected(False),
        ).pack(side=tk.LEFT)

        r2 = tk.Frame(edit_box, bg="#FFFFFF")
        r2.pack(fill=tk.X, pady=(2, 0))
        ttk.Label(r2, text="Yeni Olay/İş Yeri Ekle — Etiket:").pack(side=tk.LEFT)
        new_lbl_var = tk.StringVar(value="Olay Yeri")
        ttk.Entry(r2, textvariable=new_lbl_var, width=14).pack(side=tk.LEFT, padx=4)
        ttk.Label(r2, text="Açık Adres:").pack(side=tk.LEFT)
        new_addr_var = tk.StringVar()
        ttk.Entry(r2, textvariable=new_addr_var, width=32).pack(side=tk.LEFT, padx=4)
        ttk.Label(r2, text="Koordinat/Link (İsteğe Bağlı):").pack(side=tk.LEFT)
        new_coord_var = tk.StringVar()
        ttk.Entry(r2, textvariable=new_coord_var, width=20).pack(side=tk.LEFT, padx=4)

        def _add_manual_entry():
            addr_s = new_addr_var.get().strip()
            c_pair = parse_manual_coords_or_url(new_coord_var.get())
            if not addr_s and not c_pair:
                messagebox.showwarning("Eksik Bilgi", "Lütfen açık adres veya koordinat girin.", parent=dlg)
                return
            cleaned, p_il, p_ilce, p_mah = parse_turkish_address(addr_s)
            ent = AddressEntry(
                entry_id=f"MANUEL:{len(self.extra_manual_addresses) + 1}",
                owner_type="MANUEL",
                target_no="",
                person_name=new_lbl_var.get().strip() or "Olay Yeri",
                yakinlik="Manuel Eklenen Konum",
                source_label="Kullanıcı Girişi",
                raw_address=addr_s or (f"{c_pair[0]}, {c_pair[1]}" if c_pair else ""),
                clean_address=cleaned or (f"{c_pair[0]}, {c_pair[1]}" if c_pair else ""),
                parsed_il=p_il,
                parsed_ilce=p_ilce,
                parsed_mahalle=p_mah,
                lat=c_pair[0] if c_pair else None,
                lon=c_pair[1] if c_pair else None,
                coord_source="Manuel / Google Maps" if c_pair else "",
            )
            self.extra_manual_addresses.append(ent)
            all_rows.append(ent)
            new_addr_var.set("")
            new_coord_var.set("")
            _refresh_tv()
            status_var.set("✔ Yeni konum listeye eklendi.")

        ttk.Button(r2, text="➕ Listeye Ekle", style="Mini.TButton", command=_add_manual_entry).pack(
            side=tk.LEFT, padx=4
        )
        ttk.Button(r2, text="✔ Tamam", style="Action.TButton", command=dlg.destroy).pack(side=tk.RIGHT)

        tk.Label(edit_box, textvariable=status_var, font=("Segoe UI", 8, "bold"), fg="#0F766E", bg="#FFFFFF").pack(
            anchor="w", pady=(5, 0)
        )

    def _cancel_analysis(self):
        if not self.is_running:
            return
        self.cancel_event.set()
        self.cancel_btn.configure(state=tk.DISABLED)
        self._log("⚠️ İptal talebi alındı; işlem güvenli şekilde durduruluyor...")

    def _on_apply_patch(self):
        patch_path = filedialog.askopenfilename(
            title="Güncelleme Dosyasını (.htspatch) Seçin",
            filetypes=[("HTS Güncelleme Paketi", "*.htspatch *.zip"), ("Tüm Dosyalar", "*.*")],
        )
        if not patch_path:
            return
        ok, new_ver, msg = apply_patch_file(patch_path)
        if ok:
            self._log(msg)
            messagebox.showinfo(
                "Güncelleme Tamamlandı",
                f"{msg}\n\nYeni sürümün devreye girmesi için program şimdi yeniden başlatılacak.",
            )
            self._restart_app()
        else:
            messagebox.showerror("Güncelleme Hatası", msg)

    def _restart_app(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        os.execl(sys.executable, sys.executable, *sys.argv)

    def _open_file_safe(self, path: Optional[str], label: str):
        if path and os.path.isfile(path):
            try:
                os.startfile(path)
            except Exception as e:
                messagebox.showerror("Hata", f"{label} açılamadı: {e}")

    def _open_last_report(self):
        self._open_file_safe(self.last_output_path, "Excel raporu")

    def _open_last_network(self):
        self._open_file_safe(self.last_network_path, "İrtibat ağı şeması")

    def _open_last_kmz(self):
        self._open_file_safe(self.last_kmz_path, "Google Earth (.kmz) dosyası")

    def _open_last_html_map(self):
        self._open_file_safe(self.last_map_html_path, "Harita (.html) dosyası")

    def _open_last_folder(self):
        ref = self.last_output_path or self.last_network_path or self.last_kmz_path
        if ref:
            folder = os.path.dirname(os.path.abspath(ref))
            if os.path.isdir(folder):
                try:
                    os.startfile(folder)
                except Exception as e:
                    messagebox.showerror("Hata", f"Klasör açılamadı: {e}")

    def _start_analysis(self):
        if self.is_running:
            return
        if not self.selected_files:
            messagebox.showwarning(
                "Uyarı", "Lütfen önce incelenecek en az 1 adet HTS dosyası ekleyin."
            )
            return

        cfg_kwargs = {attr: self.module_vars[attr].get() for attr, _, _ in self.MODULE_DEFS}
        exp_net = self.export_network_var.get()
        exp_kmz = self.export_kmz_var.get()
        if not any(cfg_kwargs.values()) and not exp_net and not exp_kmz:
            messagebox.showwarning(
                "Modül Seçilmedi",
                "Lütfen en az 1 Excel analiz kutucuğunu veya görsel şema/harita seçeneğini işaretleyin.",
            )
            return

        try:
            max_min = float(self.minutes_var.get().replace(",", ".").strip())
            max_dist = float(self.distance_var.get().replace(",", ".").strip())
        except ValueError:
            messagebox.showerror(
                "Hatalı Giriş", "Lütfen dakika ve metre alanlarına geçerli bir sayı girin."
            )
            return

        try:
            net_top_n = int(self.net_topn_var.get())
        except ValueError:
            net_top_n = 20

        kmz_raw = self.kmz_topn_var.get().strip()
        kmz_top_n = 0 if kmz_raw == "Tümü" else int(kmz_raw or "20")

        default_name = (
            f"HTS_Bilirkişi_Analiz_Raporu_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        )
        out_path = filedialog.asksaveasfilename(
            title="Excel Analiz Raporunun Kaydedileceği Yeri Seçin",
            initialdir=get_app_base_dir(),
            initialfile=default_name,
            defaultextension=".xlsx",
            filetypes=[("Excel Çalışma Kitabı (*.xlsx)", "*.xlsx")],
        )
        if not out_path:
            return

        cfg = AnalysisConfig(
            max_minutes=max_min,
            max_distance_m=max_dist,
            include_gprs=self.include_gprs_var.get(),
            include_gprs_in_detail=True,
            filter_service_numbers=False,
            collapse_baz_bursts=True,
            compute_cross_baz=False,
            run_nufus_analiz=True,
            run_adres_baz_uyumu=self.run_adres_var.get(),
            export_network_html=exp_net,
            network_top_n=net_top_n,
            export_kmz=exp_kmz,
            kmz_top_n_baz=kmz_top_n,
            **cfg_kwargs,
        )

        self.is_running = True
        self.cancel_event.clear()
        self._run_start_time = time.perf_counter()
        self.run_btn.configure(state=tk.DISABLED)
        self.cancel_btn.configure(state=tk.NORMAL)
        self.elapsed_lbl.configure(text="⏱️ 00:00")
        self._set_progress(2)

        t = threading.Thread(
            target=self._worker_run,
            args=(
                list(self.selected_files),
                list(self.nufus_pdf_files),
                dict(self.manual_address_overrides),
                list(self.extra_manual_addresses),
                cfg,
                out_path,
            ),
            daemon=True,
        )
        t.start()

    def _worker_run(
        self,
        file_paths: List[str],
        nufus_paths: List[str],
        addr_overrides: Dict[str, Tuple[Optional[float], Optional[float], str, str]],
        extra_addrs: List[AddressEntry],
        cfg: AnalysisConfig,
        out_path: str,
    ):
        try:
            t0 = time.perf_counter()
            self._enqueue_log("------------------------------------------")
            self._enqueue_log(f"{len(file_paths)} dosya salt-okunur paralel olarak okunuyor...")

            parsed_files = parse_hts_files_parallel(
                file_paths,
                progress_cb=self._enqueue_log,
                cancel_event=self.cancel_event,
                progress_pct_cb=self._enqueue_pct,
                isolate_errors=True,
            )

            valid_pfs = [pf for pf in parsed_files if not pf.load_error and not pf.is_nufus_pdf]
            total_rec_cnt = sum(len(pf.records) for pf in valid_pfs)
            total_coord_cnt = sum(1 for pf in valid_pfs for r in pf.records if r.has_coords)
            if len(valid_pfs) <= 25:
                for pf in valid_pfs:
                    coord_count = sum(1 for r in pf.records if r.has_coords)
                    self._enqueue_log(
                        f"  ✔ {pf.file_name} [{pf.file_role}] -> Hedef: {pf.sorgulanan_no} ({pf.target_name}) | "
                        f"Kayıt: {len(pf.records):,} | Koordinatlı Baz: {coord_count:,}"
                    )
            else:
                self._enqueue_log(
                    f"  ✔ {len(valid_pfs)} HTS dosyası okundu | Toplam Kayıt: {total_rec_cnt:,} | Koordinatlı Baz: {total_coord_cnt:,}"
                )
            self._enqueue_pct(55.0)

            res = run_full_analysis(
                parsed_files,
                config=cfg,
                progress_cb=self._enqueue_log,
                cancel_event=self.cancel_event,
                progress_pct_cb=self._enqueue_pct,
                nufus_pdf_paths=nufus_paths,
                manual_address_overrides=addr_overrides,
                extra_manual_addresses=extra_addrs,
            )
            if self.cancel_event.is_set():
                raise InterruptedError("Analiz işlemi kullanıcı tarafından iptal edildi.")

            self._enqueue_pct(88.0)
            export_to_excel(
                res,
                out_path,
                progress_cb=self._enqueue_log,
                cancel_event=self.cancel_event,
            )

            stem_path = os.path.splitext(out_path)[0]
            net_path = ""
            kmz_path = ""
            map_html_path = ""

            if cfg.export_network_html:
                self._enqueue_pct(94.0)
                net_path = f"{stem_path}_Irtibat_Agi.html"
                export_contact_network_html(res, net_path, progress_cb=self._enqueue_log)

            if cfg.export_kmz:
                self._enqueue_pct(97.0)
                kmz_path = f"{stem_path}_Harita.kmz"
                map_html_path = f"{stem_path}_Harita.html"
                export_kmz_and_html_map(
                    res, kmz_path, html_map_output_path=map_html_path, progress_cb=self._enqueue_log
                )

            self._enqueue_pct(100.0)
            elapsed_str = _format_elapsed(time.perf_counter() - t0)

            lines = [f"ANALİZ TAMAMLANDI (Süre: {elapsed_str}):"]
            if res.repaired_files:
                lines.append(
                    f"  🔧 Bellek İçi Otomatik Onarılan Dosya: {len(res.repaired_files)} adet (orijinal dosyalara dokunulmadı)"
                )
            if res.unreadable_files:
                bad_names = ", ".join(p.file_name for p in res.unreadable_files[:5])
                lines.append(
                    f"  ⚠️ OKUNAMAYAN DOSYA UYARISI ({len(res.unreadable_files)} adet — 1_ABONE_BILDIRIM'e işlendi): {bad_names}"
                )
            if cfg.run_abone_bildirim:
                var_cnt = sum(1 for x in res.subscriber_notifications if x["iletisim_durumu"] == "İLETİŞİM VAR")
                yok_cnt = sum(1 for x in res.subscriber_notifications if x["iletisim_durumu"] == "İLETİŞİM YOK")
                lines.append(f"  • Abone Bildirim: {len(res.subscriber_notifications)} satır (Var: {var_cnt}, Yok: {yok_cnt})")
            if cfg.run_ortak_baz_saydirilmis:
                lines.append(f"  • Ortak Baz Saydırılmış: {len(res.target_common_baz_summary)} hedef çifti")
            if cfg.run_ortak_baz_detay:
                lines.append(f"  • Ortak Baz Detaylı: {len(res.target_common_baz):,} eşleşme")
            if cfg.run_kendi_aralarinda_saydirilmis:
                lines.append(f"  • Kendi Aralarında İrtibat (Sayd.): {len(res.inter_target_contact_rankings)} satır")
            if cfg.run_kendi_aralarinda_detay:
                lines.append(f"  • Kendi Aralarında İrtibat (Detay): {len(res.direct_target_calls_baz):,} görüşme")
            if cfg.run_tum_irtibat_saydirilmis:
                lines.append(f"  • Tüm İrtibat Saydırılmış: {len(res.contact_rankings):,} satır")
            if cfg.run_tum_irtibat_detay:
                lines.append(f"  • Tüm İrtibat Detaylı (GPRS Dahil): {res.total_detail_records:,} kayıt")
            if cfg.run_baglanilan_bazlar:
                real_baz = sum(1 for x in res.target_baz_counts if x.get("baz_id") != "KAYIT YOK")
                lines.append(f"  • Bağlanılan Tekil Baz: {real_baz:,}")
            if cfg.run_hedefler_ortak_imei:
                imei_t_cnt = len({x["imei"] for x in res.target_shared_imeis})
                lines.append(f"  • Hedefler Arası Ortak IMEI: {imei_t_cnt} tekil cihaz")
            if cfg.run_baz_kbaz_ortak_imei:
                imei_bk_cnt = len({x["imei"] for x in res.baz_kbaz_shared_imeis})
                lines.append(f"  • BAZ - Karşı BAZ Ortak IMEI: {imei_bk_cnt} tekil cihaz")
            if cfg.run_ortak_irtibatlar:
                lines.append(f"  • Ortak İrtibat (Köprü 3. Şahıs): {len(res.common_contacts)}")
            if res.nufus_cross_analysis:
                lines.append(f"  • Nüfus Kaydı Akraba Çapraz Sorgu: {len(res.nufus_cross_analysis)} aile bireyi")
            if res.address_baz_comparisons:
                lines.append(f"  • Adres ↔ Baz Uyumu Karşılaştırması: {len(res.address_baz_comparisons)} kayıt")
            if net_path:
                lines.append(f"  • İrtibat Ağı Şeması: {os.path.basename(net_path)}")
            if kmz_path:
                lines.append(f"  • Google Earth & Uydu Harita: {os.path.basename(kmz_path)} + {os.path.basename(map_html_path)}")

            summary_msg = "\n".join(lines)
            self._enqueue_log(summary_msg)
            self._ui_queue.put(
                (
                    "done",
                    {
                        "summary": summary_msg,
                        "excel_path": out_path,
                        "network_path": net_path,
                        "kmz_path": kmz_path,
                        "map_html_path": map_html_path,
                    },
                )
            )

        except InterruptedError as ie:
            self._ui_queue.put(("cancel", str(ie)))
        except Exception as e:
            self._ui_queue.put(("error", str(e)))


def launch_gui():
    root = tk.Tk()
    app = HtsAnalyzerApp(root)
    root.mainloop()
