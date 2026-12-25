import os
import sys
import json
import shutil
import zipfile
from datetime import datetime
from typing import Optional, Tuple


def get_app_base_dir() -> str:
    """Çalışan .exe veya main.py dosyasının bulunduğu ana klasörü döner."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_updates_dir() -> str:
    d = os.path.join(get_app_base_dir(), "updates")
    os.makedirs(d, exist_ok=True)
    return d


def get_active_core_dir() -> str:
    return os.path.join(get_updates_dir(), "active_core")


def create_patch_package(output_dir: Optional[str] = None) -> Tuple[str, str]:
    """
    Mevcut hts_core klasöründeki tüm .py dosyalarını sıkıştırarak kolayca
    paylaşılabilen küçük boyutlu bir .htspatch güncelleme dosyası üretir.
    Dönüş: (patch_file_path, version_str)
    """
    from . import __version__, __build_date__

    base_dir = get_app_base_dir()
    core_src = os.path.join(base_dir, "hts_core")
    if output_dir is None:
        output_dir = base_dir

    patch_name = f"HTS_Guncelleme_v{__version__}.htspatch"
    patch_path = os.path.join(output_dir, patch_name)

    manifest = {
        "version": __version__,
        "build_date": __build_date__,
        "created_at": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
    }

    with zipfile.ZipFile(patch_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for root, _, files in os.walk(core_src):
            for f in files:
                if f.endswith(".py"):
                    full_p = os.path.join(root, f)
                    rel_p = os.path.relpath(full_p, base_dir)
                    zf.write(full_p, rel_p)

    return patch_path, __version__


def apply_patch_file(patch_path: str) -> Tuple[bool, str, str]:
    """
    Seçilen .htspatch dosyasını doğrular ve updates/active_core klasörüne açar.
    Dönüş: (başarılı_mı, yeni_versiyon, mesaj)
    """
    if not os.path.isfile(patch_path):
        return False, "", f"Dosya bulunamadı: {patch_path}"

    try:
        with zipfile.ZipFile(patch_path, "r") as zf:
            names = zf.namelist()
            if "manifest.json" not in names or not any(n.startswith("hts_core/") for n in names):
                return False, "", "Geçersiz güncelleme paketi (.htspatch formatı doğrulanamadı)."
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            version = manifest.get("version", "Bilinmiyor")

            active_dir = get_active_core_dir()
            target_base = os.path.abspath(active_dir)
            for member in zf.infolist():
                target_path = os.path.abspath(os.path.join(target_base, member.filename))
                if not (target_path == target_base or target_path.startswith(target_base + os.sep)):
                    raise ValueError(f"Güvenlik ihlali: Geçersiz yama dosya yolu: {member.filename}")

            if os.path.exists(active_dir):
                shutil.rmtree(active_dir, ignore_errors=True)
            os.makedirs(active_dir, exist_ok=True)
            for member in zf.infolist():
                zf.extract(member, target_base)

        # Yedeğini updates/latest.htspatch olarak sakla
        latest_copy = os.path.join(get_updates_dir(), "latest.htspatch")
        if os.path.abspath(patch_path) != os.path.abspath(latest_copy):
            shutil.copy2(patch_path, latest_copy)

        return True, version, f"Güncelleme başarıyla yüklendi (Sürüm v{version})."
    except Exception as e:
        return False, "", f"Güncelleme yüklenirken hata oluştu: {e}"


def auto_discover_and_activate_updates() -> Optional[str]:
    """
    Program açılışında:
    1) Ana klasöre bırakılmış yeni bir *.htspatch dosyası varsa otomatik kurar.
    2) updates/active_core mevcutsa sys.path'in en başına ekler.
    """
    base_dir = get_app_base_dir()
    # Ana klasörde .htspatch var mı kontrol et
    try:
        patch_files = [
            os.path.join(base_dir, f)
            for f in os.listdir(base_dir)
            if f.lower().endswith(".htspatch")
        ]
        if patch_files:
            # En yeni değiştirilme tarihli olanı al
            newest_patch = max(patch_files, key=os.path.getmtime)
            active_manifest = os.path.join(get_active_core_dir(), "manifest.json")
            should_apply = True
            if os.path.isfile(active_manifest):
                if os.path.getmtime(newest_patch) <= os.path.getmtime(active_manifest):
                    should_apply = False
            if should_apply:
                apply_patch_file(newest_patch)
    except Exception:
        pass

    active_dir = get_active_core_dir()
    active_core_pkg = os.path.join(active_dir, "hts_core", "__init__.py")
    if os.path.isfile(active_core_pkg):
        if active_dir not in sys.path:
            sys.path.insert(0, active_dir)
        return active_dir
    return None
