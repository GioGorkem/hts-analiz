"""
Dağıtım ve Güncelleme Paketi Üretici (build_tools.py)
Kullanım:
  1) Küçük boyutlu sıcak güncelleme paketi (.htspatch) üretmek:
     python build_tools.py --patch

  2) İlk kurulum için taşınabilir tek dosya HTS_Analiz.exe üretmek:
     python build_tools.py --exe
"""

import os
import subprocess
import sys
import argparse
import tempfile

from hts_core.updater import create_patch_package


def build_patch():
    patch_path, ver = create_patch_package()
    size_kb = os.path.getsize(patch_path) / 1024.0
    print("====================================================")
    print(f"✔ Sıcak Güncelleme Paketi Hazır! (Sürüm v{ver})")
    print(f"  Dosya : {patch_path}")
    print(f"  Boyut : {size_kb:.1f} KB")
    print("  Kullanım: Bu küçük dosyayı son kullanıcıyla paylaşabilirsiniz.")
    print("  Kullanıcı programda '🔄 Güncelleme Yükle' butonuna basıp bu dosyayı")
    print("  seçtiğinde (veya klasöre bıraktığında) sil-kur yapmadan anında güncellenir.")
    print("====================================================")


def build_exe():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    work_dir = os.path.join(tempfile.gettempdir(), "hts_analiz_pyi_build")
    excluded = [
        "numpy", "pandas", "scipy", "matplotlib", "cv2", "pygame",
        "PIL", "cryptography", "IPython", "traitlets", "psutil",
        "pytest", "setuptools", "pkg_resources", "zmq", "tornado",
        "onnxruntime", "tensorflow", "torch"
    ]
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--workpath",
        work_dir,
        "--name",
        "HTS_Analiz",
        "--add-data",
        f"hts_core{os.pathsep}hts_core",
        "--hidden-import",
        "openpyxl",
        "--hidden-import",
        "xlrd",
        "--hidden-import",
        "fitz",
        "--hidden-import",
        "pypdf",
    ]
    for mod in excluded:
        cmd.extend(["--exclude-module", mod])
    cmd.append("main.py")
    print("Taşınabilir HTS_Analiz.exe derleniyor...")
    subprocess.run(cmd, cwd=base_dir, check=True)
    exe_path = os.path.join(base_dir, "dist", "HTS_Analiz.exe")
    if os.path.isfile(exe_path):
        import shutil
        root_exe = os.path.join(base_dir, "HTS_Analiz.exe")
        try:
            shutil.copy2(exe_path, root_exe)
        except Exception as e:
            print(f"Uyarı: Kök dizindeki HTS_Analiz.exe güncellenemedi: {e}")
        size_mb = os.path.getsize(exe_path) / (1024 * 1024)
        print("====================================================")
        print(f"✔ Taşınabilir Uygulama Hazır: {exe_path} ({size_mb:.1f} MB)")
        print("====================================================")


def main():
    parser = argparse.ArgumentParser(description="HTS Analiz Dağıtım ve Güncelleme Aracı")
    parser.add_argument("--patch", action="store_true", help="20 KB'lık .htspatch sıcak güncelleme paketi üret")
    parser.add_argument("--exe", action="store_true", help="Taşınabilir HTS_Analiz.exe üret")
    args = parser.parse_args()

    if args.patch:
        build_patch()
    elif args.exe:
        build_exe()
    else:
        build_patch()


if __name__ == "__main__":
    main()
