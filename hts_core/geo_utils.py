import math
import re
from typing import Optional, Tuple, Any

# VoWiFi satırlarındaki IPv4:Port ifadelerini koordinattan ayırmak için maskeleme regex'i
IPV4_PORT_REGEX = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")

# Ondalık derece (nokta veya virgül) ve çeşitli ayraçları (-, –, —, /, ,, ;, boşluk) destekleyen esnek regex
COORD_REGEX = re.compile(
    r'([234]\d[\.,]\d+)\s*[\s,\-–—/;:]+\s*([234]\d[\.,]\d+)',
    re.IGNORECASE,
)

# Derece-Dakika-Saniye (DMS) formatı desteği: Örn. 39°55'14.9"N 32°51'14.8"E
DMS_REGEX = re.compile(
    r'(\d{2})\s*[°dD]\s*(\d{1,2})\s*[\'mM′]\s*(\d{1,2}(?:[\.,]\d+)?)\s*[\"sS″]?\s*([NSnsKkGg])?'
    r'[\s,\-–—/;:]+'
    r'(\d{2})\s*[°dD]\s*(\d{1,2})\s*[\'mM′]\s*(\d{1,2}(?:[\.,]\d+)?)\s*[\"sS″]?\s*([EWewDdBb])?',
    re.IGNORECASE,
)


def clamp(val: float, min_val: float = -1.0, max_val: float = 1.0) -> float:
    """Matematiksel domain hatalarını (acos / sqrt) önlemek için değeri [min_val, max_val] aralığına sabitler."""
    return max(min_val, min(max_val, val))


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    İki enlem-boylam noktası arasındaki gerçek kuş uçuşu mesafeyi metre cinsinden hesaplar.
    Antipodal koordinatlarda IEEE-754 kayan nokta taşmasını (BUG-13) önlemek için [0.0, 1.0] clamp uygular.
    """
    R = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    a = clamp(a, 0.0, 1.0)
    return 2.0 * R * math.atan2(math.sqrt(max(0.0, a)), math.sqrt(max(0.0, 1.0 - a)))


def compute_bounding_box_degrees(max_distance_m: float, ref_lat: Optional[float] = None) -> Tuple[float, float]:
    """
    Dinamik sınırlayıcı kutu (bounding box) hesabı (BUG-14 çözümü).
    Sabit 0.02 derece yerine max_distance_m yarıçapına göre enlem ve boylam derece eşiğini hesaplar.
    """
    # 1 derece enlem ~ 111,000 metre; %25 güvenlik payı eklenir
    lat_deg = max(0.002, (max_distance_m / 111000.0) * 1.25)
    if ref_lat is not None:
        cos_lat = max(0.2, abs(math.cos(math.radians(ref_lat))))
        lon_deg = max(0.002, (max_distance_m / (111000.0 * cos_lat)) * 1.25)
    else:
        # Türkiye enlemleri (~36-42°) için cos(42°) ~ 0.743 -> 1.75 çarpanla güvenli sınır
        lon_deg = max(0.002, (max_distance_m / 111000.0) * 1.75)
    return lat_deg, lon_deg


def _dms_to_decimal(deg: str, mins: str, secs: str, hemi: Optional[str]) -> float:
    d = float(deg)
    m = float(mins)
    s = float(secs.replace(",", "."))
    val = d + (m / 60.0) + (s / 3600.0)
    if hemi and hemi.upper() in ("S", "G", "W", "B"):
        val = -val
    return round(val, 6)


def extract_coordinates(text: Any) -> Tuple[Optional[float], Optional[float], Optional[int]]:
    """
    Metin içindeki enlem ve boylam bilgisini (ondalık nokta/virgül veya DMS formatında) çıkarır.
    VoWiFi IPv4:Port verilerini koordinat sanmamak için maskeleme ve aralık doğrulaması uygular.
    Dönüş: (lat, lon, match_start_index)
    """
    if text is None:
        return None, None, None
    raw = str(text).strip()
    if not raw:
        return None, None, None

    # IPv4 adreslerini eşit uzunlukta boşlukla maskele (match_start_index konumu korunur)
    masked = IPV4_PORT_REGEX.sub(lambda m: " " * len(m.group(0)), raw)

    # Metin içinde birden fazla eşleşme varsa en sondaki geçerli koordinat çiftini al (BTK baz formatında koordinat sondadır)
    matches = list(COORD_REGEX.finditer(masked))
    for m in reversed(matches):
        try:
            lat = float(m.group(1).replace(",", "."))
            lon = float(m.group(2).replace(",", "."))
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return lat, lon, m.start()
        except ValueError:
            continue

    dms_m = DMS_REGEX.search(masked)
    if dms_m:
        try:
            lat = _dms_to_decimal(dms_m.group(1), dms_m.group(2), dms_m.group(3), dms_m.group(4))
            lon = _dms_to_decimal(dms_m.group(5), dms_m.group(6), dms_m.group(7), dms_m.group(8))
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return lat, lon, dms_m.start()
        except ValueError:
            pass

    return None, None, None
