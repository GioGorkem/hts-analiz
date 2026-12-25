import os
import sys
import json
import shutil
import zipfile
import argparse
import traceback
from datetime import datetime

# PyInstaller'ın tüm gerekli kütüphaneleri tek .exe içine gömmesi için bildirimler
if False:  # pragma: no cover
    import openpyxl
    import xlrd
    import fitz
    import pypdf
    import tkinter
    from tkinter import ttk, filedialog, messagebox


def _get_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _log_crash(exc_type, exc_value, exc_tb):
    """Beklenmeyen hataları hts_crash.log dosyasına kaydeder."""
    try:
        log_path = os.path.join(_get_base_dir(), "hts_crash.log")
        with open(log_path, "a", encoding="utf-8", errors="replace") as f:
            f.write(f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] UNHANDLED EXCEPTION:\n")
            traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
    except Exception:
        pass
    if sys.__stderr__ is not None:
        try:
            traceback.print_exception(exc_type, exc_value, exc_tb, file=sys.__stderr__)
        except Exception:
            pass


sys.excepthook = _log_crash


def _safe_console_print(msg: str):
    """Windows CP1254 dahil her türlü konsol kodlamasında çökmeden güvenli çıktı yazar."""
    text = str(msg)
    if sys.stdout is None:
        return
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "cp1254"
        safe_text = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe_text, flush=True)
    except Exception:
        pass


def _bootstrap_hot_updates():
    """
    hts_core paketi import edilmeden ÖNCE çalışır:
    1) Ana klasöre bırakılmış yeni bir *.htspatch varsa Zip Slip kontrolü yaparak updates/active_core'a açar.
    2) updates/active_core klasörünü sys.path[0] konumuna yerleştirir; böylece .exe yeniden
       derlenmeden en güncel hts_core kodları çalışır.
    """
    base_dir = _get_base_dir()
    updates_dir = os.path.join(base_dir, "updates")
    active_dir = os.path.join(updates_dir, "active_core")

    try:
        patch_files = [
            os.path.join(base_dir, f)
            for f in os.listdir(base_dir)
            if f.lower().endswith(".htspatch")
        ]
        if patch_files:
            newest_patch = max(patch_files, key=os.path.getmtime)
            active_manifest = os.path.join(active_dir, "manifest.json")
            should_apply = True
            if os.path.isfile(active_manifest):
                if os.path.getmtime(newest_patch) <= os.path.getmtime(active_manifest):
                    should_apply = False
            if should_apply:
                with zipfile.ZipFile(newest_patch, "r") as zf:
                    names = zf.namelist()
                    if "manifest.json" in names and any(n.startswith("hts_core/") for n in names):
                        if os.path.exists(active_dir):
                            shutil.rmtree(active_dir, ignore_errors=True)
                        os.makedirs(active_dir, exist_ok=True)
                        target_base = os.path.abspath(active_dir)
                        for member in zf.infolist():
                            target_path = os.path.abspath(os.path.join(target_base, member.filename))
                            if not (target_path == target_base or target_path.startswith(target_base + os.sep)):
                                raise ValueError(f"Güvenlik ihlali: Geçersiz yama dosya yolu: {member.filename}")
                            zf.extract(member, target_base)
                        os.makedirs(updates_dir, exist_ok=True)
                        shutil.copy2(newest_patch, os.path.join(updates_dir, "latest.htspatch"))
    except Exception:
        pass

    # Yalnızca frozen (.exe) modunda veya açıkça etkinleştirilmişse active_core'u sys.path başına ekle
    if os.path.isfile(os.path.join(active_dir, "hts_core", "__init__.py")):
        # Kaynak kod dizinindeki hts_core daha yeniyse geliştirme ortamında kaynak kodu ezme
        src_init = os.path.join(base_dir, "hts_core", "__init__.py")
        act_init = os.path.join(active_dir, "hts_core", "__init__.py")
        use_active = True
        if not getattr(sys, "frozen", False) and os.path.isfile(src_init):
            try:
                src_files = [
                    os.path.join(base_dir, "hts_core", fn)
                    for fn in os.listdir(os.path.join(base_dir, "hts_core"))
                    if fn.endswith(".py")
                ]
                act_files = [
                    os.path.join(active_dir, "hts_core", fn)
                    for fn in os.listdir(os.path.join(active_dir, "hts_core"))
                    if fn.endswith(".py")
                ]
                if max(os.path.getmtime(p) for p in src_files) > max(os.path.getmtime(p) for p in act_files):
                    use_active = False
            except Exception:
                pass
        if use_active:
            if active_dir not in sys.path:
                sys.path.insert(0, active_dir)
            for mod_name in list(sys.modules.keys()):
                if mod_name == "hts_core" or mod_name.startswith("hts_core."):
                    del sys.modules[mod_name]


def _setup_console_streams():
    """
    Windows'ta --windowed (.exe) olarak derlenmiş ikili CLI modunda çağrıldığında:
    - Eğer stdout bir dosyaya veya pipe'a yönlendirilmemişse üst konsola (AttachConsole) bağlanır.
    - Yönlendirme varsa mevcut dosya/pipe akışını korur ve UTF-8 / replace moduna yapılandırır (BUG-01 & BUG-10).
    """
    cli_requested = any(a in sys.argv for a in ("--cli", "-h", "--help"))
    if cli_requested and sys.platform == "win32":
        import ctypes
        has_valid_stdout = False
        if sys.stdout is not None:
            try:
                fd = sys.stdout.fileno()
                if fd >= 0:
                    # Windows'ta geçerli bir OS handle var mı kontrol et
                    import msvcrt
                    handle = msvcrt.get_osfhandle(fd)
                    if handle and handle not in (-1, -2):
                        has_valid_stdout = True
            except Exception:
                has_valid_stdout = False

        if not has_valid_stdout:
            if ctypes.windll.kernel32.AttachConsole(-1):
                try:
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                except Exception:
                    pass

    for stream_name in ("stdout", "stderr"):
        st = getattr(sys, stream_name, None)
        if st is not None and hasattr(st, "reconfigure"):
            try:
                st.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                try:
                    st.reconfigure(errors="replace")
                except Exception:
                    pass


def run_cli(args):
    from hts_core.analyzer import AnalysisConfig, run_full_analysis
    from hts_core.exporter import export_to_excel
    from hts_core.kmz_exporter import export_kmz_and_html_map
    from hts_core.network_exporter import export_contact_network_html
    from hts_core.parser import parse_hts_files_parallel

    base_dir = _get_base_dir()
    files = args.files
    if not files:
        files = [
            os.path.join(base_dir, f)
            for f in sorted(os.listdir(base_dir))
            if f.lower().endswith((".xlsx", ".xls", ".pdf"))
            and not f.lower().startswith(("~$", "ornek_", "hts_"))
            and "rapor" not in f.lower()
            and "test_out" not in f.lower()
        ]

    _safe_console_print(f"İncelenecek dosya sayısı: {len(files)}")
    parsed_list = parse_hts_files_parallel(files, progress_cb=_safe_console_print)
    for pf in parsed_list:
        if pf.load_error:
            _safe_console_print(f"  -> [HATA] {pf.file_name}: {pf.load_error}")
        elif pf.is_nufus_pdf:
            _safe_console_print(f"  -> [NÜFUS PDF] {pf.file_name}")
        else:
            coord_cnt = sum(1 for r in pf.records if r.has_coords)
            _safe_console_print(
                f"  -> {pf.file_name} [{pf.file_role}] | Hedef: {pf.sorgulanan_no} ({pf.target_name}) | "
                f"Kayıt: {len(pf.records)} | Koordinatlı: {coord_cnt}"
            )

    run_detail = not args.no_all_detail
    if args.include_all_detail:
        run_detail = True

    cfg = AnalysisConfig(
        max_minutes=args.minutes,
        max_distance_m=args.distance,
        include_gprs=not args.no_gprs,
        include_gprs_in_detail=True,
        filter_service_numbers=False,
        collapse_baz_bursts=True,
        compute_cross_baz=False,
        run_tum_irtibat_detay=run_detail,
        export_network_html=not args.no_network_html,
        network_top_n=args.network_top_n,
        export_kmz=not args.no_kmz,
        kmz_top_n_baz=args.kmz_top_n,
    )
    res = run_full_analysis(
        parsed_list,
        config=cfg,
        progress_cb=_safe_console_print,
        nufus_pdf_paths=args.nufus_pdf or None,
    )

    default_name = f"HTS_Analiz_Raporu_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    out_path = args.output or os.path.join(base_dir, default_name)
    export_to_excel(res, out_path, progress_cb=_safe_console_print)

    stem_path = os.path.splitext(out_path)[0]
    if cfg.export_network_html:
        export_contact_network_html(res, f"{stem_path}_Irtibat_Agi.html", progress_cb=_safe_console_print)
    if cfg.export_kmz:
        export_kmz_and_html_map(
            res,
            f"{stem_path}_Harita.kmz",
            html_map_output_path=f"{stem_path}_Harita.html",
            progress_cb=_safe_console_print,
        )

    t_imei_cnt = len({x["imei"] for x in res.target_shared_imeis})
    bk_imei_cnt = len({x["imei"] for x in res.baz_kbaz_shared_imeis})
    real_baz_cnt = sum(1 for x in res.target_baz_counts if x.get("baz_id") != "KAYIT YOK")
    _safe_console_print("\n=== ANALİZ SONUÇ ÖZETİ (v3.1.0) ===")
    _safe_console_print(f"1. Abone Bildirim (İletişim Var/Yok)  : {len(res.subscriber_notifications)}")
    _safe_console_print(f"2. Ortak Baz Saydırılmış (Hedef Çift) : {len(res.target_common_baz_summary)}")
    _safe_console_print(f"3. Ortak Baz Detaylı Eşleşme         : {len(res.target_common_baz)}")
    _safe_console_print(f"4. Kendi Aralarında Saydırılmış      : {len(res.inter_target_contact_rankings)}")
    _safe_console_print(f"5. Kendi Aralarında Detaylı Görüşme  : {len(res.direct_target_calls_baz)}")
    _safe_console_print(f"6. Tüm İrtibat Saydırılmış           : {len(res.contact_rankings)}")
    if cfg.run_tum_irtibat_detay:
        _safe_console_print(f"7. Tüm İrtibat Detaylı (GPRS Dahil)  : {res.total_detail_records}")
    _safe_console_print(f"8. Bağlanılan Tekil Baz İstasyonu    : {real_baz_cnt}")
    _safe_console_print(f"9. Hedefler Arası Ortak IMEI         : {t_imei_cnt}")
    _safe_console_print(f"10. BAZ - Karşı BAZ Ortak IMEI       : {bk_imei_cnt}")
    _safe_console_print(f"11. Hedeflerin Tüm IMEI Kayıtları    : {len(res.target_imeis)}")
    _safe_console_print(f"12. Ortak İrtibat (Köprü 3. Şahıs)   : {len(res.common_contacts)}")
    if res.nufus_cross_analysis:
        _safe_console_print(f"13. Nüfus Kaydı Akraba Çapraz Sorgu  : {len(res.nufus_cross_analysis)}")
    if res.address_baz_comparisons:
        _safe_console_print(f"14. Adres <-> Baz Uyumu              : {len(res.address_baz_comparisons)}")
    extra_outs = [p for p in (res.network_html_path, res.kmz_path, res.map_html_path) if p]
    _safe_console_print(f"Üretilen Dosya(lar)                  : {', '.join(res.generated_files + extra_outs)}")


def main():
    _setup_console_streams()
    _bootstrap_hot_updates()

    parser = argparse.ArgumentParser(description="Bilirkişi HTS Analiz ve Raporlama Programı")
    parser.add_argument("--cli", action="store_true", help="Arayüz açmadan komut satırından analiz çalıştırır")
    parser.add_argument("--files", nargs="*", help="İncelenecek dosya yolları")
    parser.add_argument("--output", type=str, default="", help="Çıktı Excel (.xlsx) dosya yolu")
    parser.add_argument("--minutes", type=float, default=5.0, help="Ortak baz zaman toleransı (dakika, varsayılan: 5)")
    parser.add_argument("--distance", type=float, default=500.0, help="Ortak baz mesafe toleransı (metre, varsayılan: 500)")
    parser.add_argument("--no-gprs", action="store_true", help="GPRS/İnternet kayıtlarını ortak baza dahil etme")
    parser.add_argument("--include-all-detail", action="store_true", help="7_TUM_IRTIBAT_DETAY dökümünü oluştur (varsayılan açık)")
    parser.add_argument("--no-all-detail", action="store_true", help="7_TUM_IRTIBAT_DETAY dökümünü atla")
    parser.add_argument("--nufus-pdf", nargs="*", help="Çapraz sorgulanacak PDF Nüfus Kayıt Örneği dosya yolları")
    parser.add_argument("--no-network-html", action="store_true", help="Ok işaretli irtibat ağı (.html) şemasını üretme")
    parser.add_argument("--no-kmz", action="store_true", help="Google Earth (.kmz) ve uydu haritasını (.html) üretme")
    parser.add_argument("--network-top-n", type=int, default=20, help="İrtibat ağında varsayılan ilk N kişi (varsayılan: 20)")
    parser.add_argument("--kmz-top-n", type=int, default=20, help="Haritada hedef başına ilk N baz (0=Tümü, varsayılan: 20)")
    args = parser.parse_args()

    try:
        if args.cli:
            run_cli(args)
        else:
            from hts_core.gui import launch_gui
            launch_gui()
    except Exception as e:
        _log_crash(type(e), e, e.__traceback__)
        raise


if __name__ == "__main__":
    main()
