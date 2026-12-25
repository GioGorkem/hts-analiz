import re
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

SURE_REGEX = re.compile(r"(\d+)")
HMS_REGEX = re.compile(r"^(\d{1,3}):(\d{1,2})(?::(\d{1,2}))?$")
SAAT_REGEX = re.compile(r"(\d+)\s*(?:saat|sa\b|hr\b|h\b)", re.IGNORECASE)
DAKIKA_REGEX = re.compile(r"(\d+)\s*(?:dakika|dk\b|min\b|m\b)", re.IGNORECASE)
SANIYE_REGEX = re.compile(r"(\d+)\s*(?:saniye|sn\b|sec\b|s\b)", re.IGNORECASE)
SCI_PHONE_REGEX = re.compile(r"^[+-]?\d+(?:[\.,]\d+)?[eE][+-]?\d+$")
MULTI_PHONE_SPLIT_REGEX = re.compile(r"[\r\n;|]+")

_MOJIBAKE_CACHE: Dict[str, str] = {}
_PHONE_CACHE: Dict[Any, str] = {}
_IMEI_CACHE: Dict[Any, str] = {}

OPERATOR_VOICEMAIL_PREFIXES = (
    "532757",
    "5327532",
    "535757",
    "5427542",
    "5427543",
    "542757",
    "5057555",
    "5557555",
    "5017555",
)


def fix_mojibake(s: str) -> str:
    """UTF-8 metnin Latin1/CP1252 olarak okunmasından kaynaklanan bozuk Türkçe karakterleri (Ãœ, Ä°, ÅŸ vb.) onarır."""
    if not s or not any(marker in s for marker in ("Ã", "Ä", "Å")):
        return s

    cached = _MOJIBAKE_CACHE.get(s)
    if cached is not None:
        return cached

    res = s
    resolved = False
    for enc in ("latin1", "cp1252"):
        try:
            fixed = s.encode(enc).decode("utf-8")
            if fixed != s:
                res = fixed
                resolved = True
                break
        except UnicodeError:
            pass

    if not resolved:
        parts = re.split(r"(\s+)", s)
        out = []
        changed = False
        for tok in parts:
            if tok and not tok.isspace() and any(m in tok for m in ("Ã", "Ä", "Å")):
                for enc in ("latin1", "cp1252"):
                    try:
                        ft = tok.encode(enc).decode("utf-8")
                        if ft != tok:
                            tok = ft
                            changed = True
                            break
                    except UnicodeError:
                        pass
            out.append(tok)
        if changed:
            res = "".join(out)

    if len(_MOJIBAKE_CACHE) < 50000:
        _MOJIBAKE_CACHE[s] = res
    return res


def is_operator_voicemail_number(digits: str) -> bool:
    """Operatör sesli mesaj / telesekreter / yönlendirme servis numaralarını tespit eder."""
    if not digits:
        return False
    clean = "".join(ch for ch in digits if ch.isdigit())
    return clean.startswith(OPERATOR_VOICEMAIL_PREFIXES)


_TR_ASCII_MAP = str.maketrans(
    "ÇĞİÖŞÜçğıöşüÂÎÛâîû",
    "CGIOSUcgiosuAIUaiu",
)


def tr_upper(s: str) -> str:
    """Türkçe karakter duyarlı (i -> İ, ı -> I) büyük harfe çevirme."""
    if not s:
        return ""
    return s.replace("i", "İ").replace("ı", "I").upper()


def tr_lower(s: str) -> str:
    """Türkçe karakter duyarlı (İ -> i, I -> ı) küçük harfe çevirme."""
    if not s:
        return ""
    return s.replace("İ", "i").replace("I", "ı").lower()


def tr_ascii_fold(s: str) -> str:
    """Türkçe karakterleri büyük harf ASCII karşılıklarına katlar (örn. 'Bağcılar / İstanbul' -> 'BAGCILAR / ISTANBUL')."""
    if not s:
        return ""
    return s.translate(_TR_ASCII_MAP).upper()


def is_valid_tc(val: Any) -> bool:
    """
    Resmi Türkiye Cumhuriyeti 11 Haneli TC Kimlik Numarası (10. ve 11. hane) doğrulama algoritması.
    Barkod, belge numarası, hücre ID ve telefon numaralarını sıfır hata ile eler.
    """
    if val is None:
        return False
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    if len(s) != 11 or not s.isdigit() or s[0] == "0":
        return False
    d0 = ord(s[0]) - 48
    d1 = ord(s[1]) - 48
    d2 = ord(s[2]) - 48
    d3 = ord(s[3]) - 48
    d4 = ord(s[4]) - 48
    d5 = ord(s[5]) - 48
    d6 = ord(s[6]) - 48
    d7 = ord(s[7]) - 48
    d8 = ord(s[8]) - 48
    d9 = ord(s[9]) - 48
    d10 = ord(s[10]) - 48
    odd_sum = d0 + d2 + d4 + d6 + d8
    even_sum = d1 + d3 + d5 + d7
    if ((7 * odd_sum - even_sum) % 10) != d9:
        return False
    if ((odd_sum + even_sum + d9) % 10) != d10:
        return False
    return True


def _normalize_single_phone(val: Any) -> str:
    """Tek bir telefon numarası değerini 10 haneli standart formata dönüştürür."""
    if val is None:
        return ""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        try:
            s = str(int(round(float(val))))
        except (ValueError, OverflowError):
            s = str(val).strip()
    else:
        s = fix_mojibake(str(val).strip())
        if s.endswith(".0"):
            s = s[:-2]
        elif SCI_PHONE_REGEX.match(s):
            try:
                s = str(int(round(float(s.replace(",", ".")))))
            except (ValueError, OverflowError):
                pass

    if not s or tr_upper(s) in ("NONE", "YOK", "KAYIT BULUNAMADI", "NAN", "NULL"):
        return ""

    # Eğer harf içeriyorsa (örn: FACEBOOK, TURKCELL, BIP)
    if any(ch.isalpha() for ch in s):
        return s.strip()

    # Sadece rakamları al
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return s.strip()

    if len(digits) == 14 and digits.startswith("0090"):
        digits = digits[4:]
    elif len(digits) == 12 and digits.startswith("90"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits


_PLACEHOLDER_META_TOKENS = {
    "",
    "NONE",
    "YOK",
    "KAYIT BULUNAMADI",
    "BILINMIYOR",
    "BİLİNMİYOR",
    "NAN",
    "NULL",
    "-",
    "--",
}


def clean_meta_text(val: Any) -> str:
    """
    İsim Soyisim ve TC Kimlik No gibi alanlardaki mojibake bozulmalarını düzeltir ve
    'Kayıt Bulunamadı - Kayıt Bulunamadı', 'YOK' gibi anlamsız yer tutucuları temizler.
    """
    if val is None:
        return ""
    s = fix_mojibake(str(val).strip())
    if not s:
        return ""
    if tr_upper(s) in _PLACEHOLDER_META_TOKENS:
        return ""
    if " - " in s:
        parts = [p.strip() for p in s.split(" - ")]
        if all(tr_upper(p) in _PLACEHOLDER_META_TOKENS for p in parts):
            return ""
    return s


def extract_multi_phones(val: Any) -> List[str]:
    """
    Yönlendirme satırları gibi alt alta (\\r, \\n, ;, |) birden fazla numara barındıran hücrelerden
    sırasıyla normalize edilmiş tüm telefon numaralarını çıkarır.
    """
    if val is None:
        return []
    if isinstance(val, str) and any(sep in val for sep in ("\r", "\n", ";", "|")):
        out: List[str] = []
        seen: Set[str] = set()
        for part in MULTI_PHONE_SPLIT_REGEX.split(val):
            norm = _normalize_single_phone(part)
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
        return out
    norm = _normalize_single_phone(val)
    return [norm] if norm else []


def normalize_phone(val: Any) -> str:
    """
    Telefon numarasını 10 haneli standart formata (örn. 5001234567) dönüştürür.
    - Excel'den float olarak gelen '5001234567.0' veya bilimsel gösterim '5.001234567E9' ifadelerini bozulmadan çözer (BUG-03).
    - Yönlendirme satırlarında iki numaranın alt alta (\\r, \\n, ;, |) gelmesi durumunda numaraları birleştirmeden ayırır;
      operatör telesekreter/santral numarası yerine varsa gerçek GSM mobil aboneyi (5XXXXXXXXX) seçer.
    - Alfabetik servis numaralarını (TEB, TURKCELL, BIP vb.) olduğu gibi korur.
    """
    if val is None:
        return ""

    cache_key = None
    if isinstance(val, str):
        cache_key = val
    elif isinstance(val, (int, float)) and not isinstance(val, bool):
        cache_key = (type(val), val)

    if cache_key is not None:
        cached = _PHONE_CACHE.get(cache_key)
        if cached is not None:
            return cached

    if isinstance(val, str) and any(sep in val for sep in ("\r", "\n", ";", "|")):
        candidates = extract_multi_phones(val)
        if not candidates:
            res = ""
        else:
            res = ""
            for cand in candidates:
                if (
                    len(cand) == 10
                    and cand.isdigit()
                    and cand.startswith("5")
                    and not is_operator_voicemail_number(cand)
                ):
                    res = cand
                    break
            if not res:
                for cand in candidates:
                    if not is_operator_voicemail_number(cand):
                        res = cand
                        break
            if not res:
                res = candidates[0]
    else:
        res = _normalize_single_phone(val)

    if cache_key is not None and len(_PHONE_CACHE) < 100000:
        _PHONE_CACHE[cache_key] = res
    return res


def is_service_or_short_number(
    num: str,
    tc_no: str = "",
    total_sure_sn: int = 0,
    for_bridge: bool = False,
) -> bool:
    """Banka, operatör, kısa kod ve kurumsal toplu SMS/servis numaralarını ayırt eder."""
    if not num:
        return True
    if any(ch.isalpha() for ch in num):
        return True

    digits = "".join(ch for ch in num if ch.isdigit())
    if len(digits) < 7 or len(digits) > 13:
        return True
    if is_operator_voicemail_number(digits):
        return True
    if digits.startswith("444") and (for_bridge or total_sure_sn == 0):
        return True

    tc_clean = str(tc_no or "").strip().upper()
    if digits.startswith("850") or tc_clean.endswith("-V"):
        if for_bridge:
            return True
        return total_sure_sn == 0

    return False


def classify_number_type(
    num: str,
    tc_no: str = "",
    target_numbers: Optional[Set[str]] = None,
) -> str:
    """Excel'de tek tıkla filtreleme için numara türünü sınıflandırır."""
    if "->" in (num or "") or "YÖNLENDİRME" in tr_upper(num or ""):
        return "Yönlendirme Kaydı"
    if target_numbers and num in target_numbers:
        return "Diğer Hedef Şüpheli"
    if is_service_or_short_number(num, tc_no, total_sure_sn=0, for_bridge=True):
        return "Servis / Kurumsal / Kısa Kod"
    return "Normal Abone Hattı"


def normalize_imei(val: Any) -> str:
    """
    IMEI numarasını temizler ve BTK adli standardına göre ilk 14 rakamını (TAC + SNR) baz alır.
    15. hane (Luhn kontrol hanesi) veya 16 haneli IMEISV farklılıklarının aynı cihazı farklı göstermesini önler.
    14 karakterden kısa veya tamamen '0' olanları boş döner.
    """
    if val is None:
        return ""

    cache_key = None
    if isinstance(val, str):
        cache_key = val
    elif isinstance(val, (int, float)) and not isinstance(val, bool):
        cache_key = (type(val), val)

    if cache_key is not None:
        cached = _IMEI_CACHE.get(cache_key)
        if cached is not None:
            return cached

    if isinstance(val, (int, float)) and not isinstance(val, bool):
        try:
            s = str(int(round(float(val))))
        except (ValueError, OverflowError):
            s = str(val).strip()
    else:
        s = str(val).strip()
        if s.endswith(".0"):
            s = s[:-2]
        elif SCI_PHONE_REGEX.match(s):
            try:
                s = str(int(round(float(s.replace(",", ".")))))
            except (ValueError, OverflowError):
                pass

    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) < 14:
        res = ""
    else:
        imei_14 = digits[:14]
        res = "" if set(imei_14) == {"0"} else imei_14

    if cache_key is not None and len(_IMEI_CACHE) < 50000:
        _IMEI_CACHE[cache_key] = res
    return res


def parse_duration_seconds(val: Any) -> Tuple[str, int]:
    """
    '280 sn.', '00:04:40', '04:40', '4 dk 40 sn', datetime.time veya sayısal süre ifadelerini
    (orijinal_metin, toplam_saniye) olarak ayrıştırır (BUG-04).
    """
    if val is None:
        return "", 0
    if isinstance(val, timedelta):
        sec = int(round(val.total_seconds()))
        return f"{sec} sn.", max(0, sec)
    if isinstance(val, time):
        sec = val.hour * 3600 + val.minute * 60 + val.second
        return val.strftime("%H:%M:%S"), sec
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        sec = int(round(float(val)))
        return str(val), max(0, sec)

    s = str(val).strip()
    if not s:
        return "", 0

    # HH:MM:SS veya MM:SS formatı
    if ":" in s:
        m_hms = HMS_REGEX.match(s)
        if m_hms:
            g1, g2, g3 = m_hms.groups()
            if g3 is not None:
                return s, int(g1) * 3600 + int(g2) * 60 + int(g3)
            return s, int(g1) * 60 + int(g2)

    # Çoklu birim kontrolü (örn: "1 saat 5 dk 12 sn" veya "4 dk 20 sn")
    h_match = SAAT_REGEX.search(s)
    m_match = DAKIKA_REGEX.search(s)
    s_match = SANIYE_REGEX.search(s)
    if h_match or m_match:
        total_sec = 0
        if h_match:
            total_sec += int(h_match.group(1)) * 3600
        if m_match:
            total_sec += int(m_match.group(1)) * 60
        if s_match:
            total_sec += int(s_match.group(1))
        return s, total_sec

    m = SURE_REGEX.search(s)
    if m:
        return s, int(m.group(1))
    return s, 0


def parse_datetime_val(val: Any) -> Tuple[str, Optional[datetime]]:
    """
    BTK tarih/saat değerini ('01.06.2022 09:21:00', datetime) olarak ayrıştırır.
    Standart BTK formatlarını hızlı dilimleme ile çözer; ISO-8601 ve milisaniyeli formatları da destekler (BUG-12).
    """
    if val is None:
        return "", None
    if isinstance(val, datetime):
        return val.strftime("%d.%m.%Y %H:%M:%S"), val
    s = str(val).strip()
    if not s:
        return "", None

    # Standart BTK formatları için strptime öncesi hızlı tamsayı dilimleme
    n = len(s)
    if n == 19 and s[2] == "." and s[5] == "." and s[10] == " " and s[13] == ":" and s[16] == ":":
        try:
            return s, datetime(
                int(s[6:10]), int(s[3:5]), int(s[0:2]),
                int(s[11:13]), int(s[14:16]), int(s[17:19]),
            )
        except ValueError:
            pass
    elif n == 16 and s[2] == "." and s[5] == "." and s[10] == " " and s[13] == ":":
        try:
            return s, datetime(
                int(s[6:10]), int(s[3:5]), int(s[0:2]),
                int(s[11:13]), int(s[14:16]),
            )
        except ValueError:
            pass

    for fmt in (
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S.%f",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            return s, dt
        except ValueError:
            continue
    return s, None


def parse_date_only_val(val: Any) -> Optional[date]:
    """Sadece tarih içeren ifadeleri ('25.07.2019', '2019-07-25', '25/07/2019') date nesnesine çevirir."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or tr_upper(s) in _PLACEHOLDER_META_TOKENS:
        return None
    _, dt = parse_datetime_val(s)
    if dt is not None:
        return dt.date()
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def split_excel_dt(val: Any) -> Tuple[Any, Any]:
    """
    Bir tarih-saat bilgisini gerçek Excel Tarih (datetime.date) ve Saat (datetime.time)
    hücre çiftine (Tarih, Saat) böler.
    Boş veya '-' değerlerde (None, None) dönerek Excel tarih filtresini kirletmez.
    """
    if val is None:
        return None, None
    if isinstance(val, datetime):
        return val.date(), time(val.hour, val.minute, val.second)
    if isinstance(val, date):
        return val, None
    s = str(val).strip()
    if not s or tr_upper(s) in _PLACEHOLDER_META_TOKENS:
        return None, None
    _, dt = parse_datetime_val(s)
    if dt is not None:
        return dt.date(), time(dt.hour, dt.minute, dt.second)
    d_only = parse_date_only_val(s)
    if d_only is not None:
        return d_only, None
    return s, None
