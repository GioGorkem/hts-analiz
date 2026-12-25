"""
Türkiye 81 İl ve Tüm Resmi İlçeler Sözlüğü + Akıllı Açık Adres Ayrıştırıcı.
- BTK ve NVİ adreslerindeki Türkçe / ASCII karışık yazımları ('BAĞCILAR' == 'BAGCILAR') eşitler.
- 'ATATÜRK CD. ... /ÇANKAYA, ANKARA' gibi cadde/sokak adı ile ilçe adı çakışmalarını önler.
- e-Devlet / NVİ PDF'lerindeki 'İÇ KAPI NO: 1ÇANKAYA ANKARA' bitişik yazımlarını otomatik ayırır.
"""

import re
from typing import Dict, List, Optional, Tuple

from .utils import tr_ascii_fold, tr_upper

# Resmi 81 İl -> Resmi İlçeler (Türkçe karakterli kanonik adlar)
TR_PROVINCE_DISTRICTS: Dict[str, Tuple[str, ...]] = {
    "ADANA": ("ALADAĞ", "CEYHAN", "ÇUKUROVA", "FEKE", "İMAMOĞLU", "KARATAŞ", "KARAİSALI", "KOZAN", "POZANTI", "SAİMBEYLİ", "SARIÇAM", "SEYHAN", "TUFANBEYLİ", "YUMURTALIK", "YÜREĞİR"),
    "ADIYAMAN": ("BESNİ", "ÇELİKHAN", "GERGER", "GÖLBAŞI", "KAHTA", "MERKEZ", "SAMSAT", "SİNCİK", "TUT"),
    "AFYONKARAHİSAR": ("BAŞMAKÇI", "BAYAT", "BOLVADİN", "ÇAY", "ÇOBANLAR", "DAZKIRI", "DİNAR", "EMİRDAĞ", "EVCİLER", "HOCALAR", "İHSANİYE", "İSCEHİSAR", "KIZILÖREN", "MERKEZ", "SANDIKLI", "SİNANPAŞA", "SULTANDAĞI", "ŞUHUT"),
    "AĞRI": ("DİYADİN", "DOĞUBAYAZIT", "ELEŞKİRT", "HAMUR", "MERKEZ", "PATNOS", "TAŞLIÇAY", "TUTAK"),
    "AKSARAY": ("AĞAÇÖREN", "ESKİİL", "GÜLAĞAÇ", "GÜZELYURT", "MERKEZ", "ORTAKÖY", "SARIYAHŞİ", "SULTANHANI"),
    "AMASYA": ("GÖYNÜCEK", "GÜMÜŞHACIKÖY", "HAMAMÖZÜ", "MERKEZ", "MERZİFON", "SULUOVA", "TAŞOVA"),
    "ANKARA": ("AKYURT", "ALTINDAĞ", "AYAŞ", "BALA", "BEYPAZARI", "ÇAMLIDERE", "ÇANKAYA", "ÇUBUK", "ELMADAĞ", "ETİMESGUT", "EVREN", "GÖLBAŞI", "GÜDÜL", "HAYMANA", "KAHRAMANKAZAN", "KALECİK", "KEÇİÖREN", "KAZAN", "KIZILCAHAMAM", "MAMAK", "NALLIHAN", "POLATLI", "PURSAKLAR", "SİNCAN", "ŞEREFLİKOÇHİSAR", "YENİMAHALLE"),
    "ANTALYA": ("AKSEKİ", "AKSU", "ALANYA", "DEMRE", "DÖŞEMEALTI", "ELMALI", "FİNİKE", "GAZİPAŞA", "GÜNDOĞMUŞ", "İBRADI", "KAŞ", "KEMER", "KEPEZ", "KONYAALTI", "KORKUTELİ", "KUMLUCA", "MANAVGAT", "MURATPAŞA", "SERİK"),
    "ARDAHAN": ("ÇILDIR", "DAMAL", "GÖLE", "HANAK", "MERKEZ", "POSOF"),
    "ARTVİN": ("ARDANUÇ", "ARHAVİ", "BORÇKA", "HOPA", "KEMALPAŞA", "MERKEZ", "MURĞUL", "MURGUL", "ŞAVŞAT", "YUSUFELİ"),
    "AYDIN": ("BOZDOĞAN", "BUHARKENT", "ÇİNE", "DİDİM", "EFELER", "GERMENCİK", "İNCİRLİOVA", "KARACASU", "KARPUZLU", "KOÇARLI", "KÖŞK", "KUŞADASI", "KUYUCAK", "NAZİLLİ", "SÖKE", "SULTANHİSAR", "YENİPAZAR"),
    "BALIKESİR": ("ALTIEYLÜL", "AYVALIK", "BALYA", "BANDIRMA", "BİGADİÇ", "BURHANİYE", "DURSUNBEY", "EDREMİT", "ERDEK", "GÖMEÇ", "Gönen", "GÖNEN", "HAVRAN", "İVRİNDİ", "KARESİ", "KEPSUT", "MANYAS", "MARMARA", "SAVAŞTEPE", "SINDIRGI", "SUSURLUK"),
    "BARTIN": ("AMASRA", "KURUCAŞİLE", "MERKEZ", "ULUS"),
    "BATMAN": ("BEŞİRİ", "GERCÜŞ", "HASANKEYF", "KOZLUK", "MERKEZ", "SASON"),
    "BAYBURT": ("AYDINTEPE", "DEMİRÖZÜ", "MERKEZ"),
    "BİLECİK": ("BOZÜYÜK", "GÖLPAZARI", "İNHİSAR", "MERKEZ", "OSMANELİ", "PAZARYERİ", "SÖĞÜT", "YENİPAZAR"),
    "BİNGÖL": ("ADAKLI", "GENÇ", "KARLIOVA", "KİĞI", "MERKEZ", "SOLHAN", "YAYLADERE", "YEDİSU"),
    "BİTLİS": ("ADİLCEVAZ", "AHLAT", "GÜROYMAK", "HİZAN", "MERKEZ", "MUTKİ", "TATVAN"),
    "BOLU": ("DÖRTDİVAN", "GEREDE", "GÖYNÜK", "KIBRISCIK", "MENGEN", "MERKEZ", "MUDURNU", "SEBEN", "YENİÇAĞA"),
    "BURDUR": ("AĞLASUN", "ALTINYAYLA", "BUCAK", "ÇAVDIR", "ÇELTİKÇİ", "GÖLHİSAR", "KARAMANLI", "KEMER", "MERKEZ", "TEFENNİ", "YEŞİLOVA"),
    "BURSA": ("BÜYÜKORHAN", "GEMLİK", "GÜRSU", "HARMANCIK", "İNEGÖL", "İZNİK", "KARACABEY", "KELES", "KESTEL", "MUDANYA", "MUSTAFAKEMALPAŞA", "NİLÜFER", "ORHANELİ", "ORHANGAZİ", "OSMANGAZİ", "YENİŞEHİR", "YILDIRIM"),
    "ÇANAKKALE": ("AYVACIK", "BAYRAMİÇ", "BİGA", "BOZCAADA", "ÇAN", "ECEABAT", "EZİNE", "GELİBOLU", "GÖKÇEADA", "LAPSEKİ", "MERKEZ", "YENİCE"),
    "ÇANKIRI": ("ATKARACALAR", "BAYRAMÖREN", "ÇERKEŞ", "ELDİVAN", "ILGAZ", "KIZILIRMAK", "KORGUN", "KURŞUNLU", "MERKEZ", "ORTA", "ŞABANÖZÜ", "YAPRAKLI"),
    "ÇORUM": ("ALACA", "BAYAT", "BOĞAZKALE", "DODURGA", "İSKİLİP", "KARGI", "LAÇİN", "MECİTÖZÜ", "MERKEZ", "OĞUZLAR", "ORTAKÖY", "OSMANCIK", "SUNGURLU", "UĞURLUDAĞ"),
    "DENİZLİ": ("ACIPAYAM", "BABADAĞ", "BAKLAN", "BEKİLLİ", "BEYAĞAÇ", "BOZKURT", "BULDAN", "ÇAL", "ÇAMELİ", "ÇARDAK", "ÇİVRİL", "GÜNEY", "HONAZ", "KALE", "MERKEZEFENDİ", "PAMUKKALE", "SARAYKÖY", "SERİNHİSAR", "TAVAS"),
    "DİYARBAKIR": ("BAĞLAR", "BİSMİL", "ÇERMİK", "ÇINAR", "ÇÜNGÜŞ", "DİCLE", "EĞİL", "ERGANİ", "HANİ", "HAZRO", "KAYAPINAR", "KOCAKÖY", "KULP", "LİCE", "SİLVAN", "SUR", "YENİŞEHİR"),
    "DÜZCE": ("AKÇAKOCA", "CUMAYERİ", "ÇİLİMLİ", "GÖLYAKA", "GÜMÜŞOVA", "KAYNAŞLI", "MERKEZ", "YIĞILCA"),
    "EDİRNE": ("ENEZ", "HAVSA", "İPSALA", "KEŞAN", "LALAPAŞA", "MERİÇ", "MERKEZ", "SÜLOĞLU", "UZUNKÖPRÜ"),
    "ELAZIĞ": ("AĞIN", "ALACAKAYA", "ARICAK", "BASKİL", "KARAKOÇAN", "KEBAN", "KOVANCILAR", "MADEN", "MERKEZ", "PALU", "Sivrice", "SİVRİCE"),
    "ERZİNCAN": ("ÇAYIRLI", "İLİÇ", "KEMAH", "KEMALİYE", "MERKEZ", "OTLUKBELİ", "REFAHİYE", "TERCAN", "ÜZÜMLÜ"),
    "ERZURUM": ("AŞKALE", "AZİZİYE", "ÇAT", "HINIS", "HORASAN", "İSPİR", "KARAÇOBAN", "KARAYAZI", "KÖPRÜKÖY", "NARMAN", "OLTU", "OLUR", "PALANDÖKEN", "PASİNLER", "PAZARYOLU", "ŞENKAYA", "TEKMAN", "TORTUM", "UZUNDERE", "YAKUTİYE"),
    "ESKİŞEHİR": ("ALPU", "BEYLİKOVA", "ÇİFTELER", "GÜNYÜZÜ", "HAN", "İNÖNÜ", "MAHMUDİYE", "MİHALGAZİ", "MİHALIÇÇIK", "ODUNPAZARI", "SARICAKAYA", "SEYİTGAZİ", "SİVRİHİSAR", "TEPEBAŞI"),
    "GAZİANTEP": ("ARABAN", "İSLAHİYE", "KARKAMIŞ", "NİZİP", "NURDAĞI", "OĞUZELİ", "ŞAHİNBEY", "ŞEHİTKAMİL", "YAVUZELİ"),
    "GİRESUN": ("ALUCRA", "BULANCAK", "ÇAMOLUK", "ÇANAKÇI", "DERELİ", "DOĞANKENT", "ESPİYE", "EYNESİL", "GÖRELE", "GÜCE", "KEŞAP", "MERKEZ", "PİRAZİZ", "ŞEBİNKARAHİSAR", "TİREBOLU", "YAĞLIDERE"),
    "GÜMÜŞHANE": ("KELKİT", "KÖSE", "KÜRTÜN", "MERKEZ", "ŞİRAN", "TORUL"),
    "HAKKARİ": ("ÇUKURCA", "DERECİK", "MERKEZ", "ŞEMDİNLİ", "YÜKSEKOVA"),
    "HATAY": ("ALTINÖZÜ", "ANTAKYA", "ARSUZ", "BELEN", "DEFNE", "DÖRTYOL", "ERZİN", "HASSA", "İSKENDERUN", "KIRIKHAN", "KUMLU", "PAYAS", "REYHANLI", "SAMANDAĞ", "YAYLADAĞI"),
    "IĞDIR": ("ARALIK", "KARAKOYUNLU", "MERKEZ", "TUZLUCA"),
    "ISPARTA": ("AKSU", "ATABEY", "EĞİRDİR", "GELENDOST", "GÖNEN", "KEÇİBORLU", "MERKEZ", "SENİRKENT", "SÜTÇÜLER", "ŞARKİKARAAĞAÇ", "ULUBORLU", "YALVAÇ", "YENİŞARBADEMLİ"),
    "İSTANBUL": ("ADALAR", "ARNAVUTKÖY", "ATAŞEHİR", "AVCILAR", "BAĞCILAR", "BAHÇELİEVLER", "BAKIRKÖY", "BAŞAKŞEHİR", "BAYRAMPAŞA", "BEŞİKTAŞ", "BEYKOZ", "BEYLİKDÜZÜ", "BEYOĞLU", "BÜYÜKÇEKMECE", "ÇATALCA", "ÇEKMEKÖY", "ESENLER", "ESENYURT", "EYÜP", "EYÜPSULTAN", "FATİH", "GAZİOSMANPAŞA", "GÜNGÖREN", "KADIKÖY", "KAĞITHANE", "KARTAL", "KÜÇÜKÇEKMECE", "MALTEPE", "PENDİK", "SANCAKTEPE", "SARIYER", "SİLİVRİ", "SULTANBEYLİ", "SULTANGAZİ", "ŞİLE", "ŞİŞLİ", "TUZLA", "ÜMRANİYE", "ÜSKÜDAR", "ZEYTİNBURNU"),
    "İZMİR": ("ALİAĞA", "BALÇOVA", "BAYINDIR", "BAYRAKLI", "BERGAMA", "BEYDAĞ", "BORNOVA", "BUCA", "ÇEŞME", "ÇİĞLİ", "DİKİLİ", "FOÇA", "GAZİEMİR", "GÜZELBAHÇE", "KARABAĞLAR", "KARABURUN", "KARŞIYAKA", "KEMALPAŞA", "KINIK", "KİRAZ", "KONAK", "MENDERES", "MENEMEN", "NARLIDERE", "ÖDEMİŞ", "SEFERİHİSAR", "SELÇUK", "TİRE", "TORBALI", "URLA"),
    "KAHRAMANMARAŞ": ("AFŞİN", "ANDIRIN", "ÇAĞLAYANCERİT", "DULKADİROĞLU", "EKİNÖZÜ", "ELBİSTAN", "GÖKSUN", "NURHAK", "ONİKİŞUBAT", "PAZARCIK", "TÜRKOĞLU"),
    "KARABÜK": ("EFLANİ", "ESKİPAZAR", "MERKEZ", "OVACIK", "SAFRANBOLU", "YENİCE"),
    "KARAMAN": ("AYRANCI", "BAŞYAYLA", "ERMENEK", "KAZIMKARABEKİR", "MERKEZ", "SARIVELİLER"),
    "KARS": ("AKYAKA", "ARPAÇAY", "DİGOR", "KAĞIZMAN", "MERKEZ", "SARIKAMIŞ", "SELİM", "SUSUZ"),
    "KASTAMONU": ("ABANA", "AĞLI", "ARAÇ", "AZDAVAY", "BOZKURT", "CİDE", "ÇATALZEYTİN", "DADAY", "DEVREKANİ", "DOĞANYURT", "HANÖNÜ", "İHSANGAZİ", "İNEBOLU", "KÜRE", "MERKEZ", "PINARBAŞI", "SEYDİLER", "ŞENPAZAR", "TAŞKÖPRÜ", "TOSYA"),
    "KAYSERİ": ("AKKIŞLA", "BÜNYAN", "DEVELİ", "FELAHİYE", "HACILAR", "İNCESU", "KOCASİNAN", "MELİKGAZİ", "ÖZVATAN", "PINARBAŞI", "SARIOĞLAN", "SARIZ", "TALAS", "TOMARZA", "YAHYALI", "YEŞİLHİSAR"),
    "KIRIKKALE": ("BAHŞİLİ", "BALIŞEYH", "ÇELEBİ", "DELİCE", "KARAKEÇİLİ", "KESKİN", "MERKEZ", "SULAKYURT", "YAHŞİHAN"),
    "KIRKLARELİ": ("BABAESKİ", "DEMİRKÖY", "KOFÇAZ", "LÜLEBURGAZ", "MERKEZ", "PEHLİVANKÖY", "PINARHİSAR", "VİZE"),
    "KIRŞEHİR": ("AKÇAKENT", "AKPINAR", "BOZTEPE", "ÇİÇEKDAĞI", "KAMAN", "MERKEZ", "MUCUR"),
    "KİLİS": ("ELBEYLİ", "MERKEZ", "MUSABEYLİ", "POLATELİ"),
    "KOCAELİ": ("BAŞİSKELE", "ÇAYIROVA", "DARICA", "DERİNCE", "DİLOVASI", "GEBZE", "GÖLCÜK", "İZMİT", "KANDIRA", "KARAMÜRSEL", "KARTEPE", "KÖRFEZ"),
    "KONYA": ("AHIRLI", "AKÖREN", "AKŞEHİR", "ALTINEKİN", "BEYŞEHİR", "BOZKIR", "CİHANBEYLİ", "ÇELTİK", "ÇUMRA", "DERBENT", "DEREBUCAK", "DOĞANHİSAR", "EMİRGAZİ", "EREĞLİ", "GÜNEYSINIR", "HADİM", "HALKAPINAR", "HÜYÜK", "ILGIN", "KADINHANI", "KARAPINAR", "KARATAY", "KULU", "MERAM", "SARAYÖNÜ", "SELÇUKLU", "SEYDİŞEHİR", "TAŞKENT", "TUZLUKÇU", "YALIHÜYÜK", "YUNAK"),
    "KÜTAHYA": ("ALTINTAŞ", "ASLANAPA", "ÇAVDARHİSAR", "DOMANİÇ", "DUMLUPINAR", "EMET", "GEDİZ", "HİSARCIK", "MERKEZ", "PAZARLAR", "SİMAV", "ŞAPHANE", "TAVŞANLI"),
    "MALATYA": ("AKÇADAĞ", "ARAPGİR", "ARGUVAN", "BATTALGAZİ", "DARENDE", "DOĞANŞEHİR", "DOĞANYOL", "HEKİMHAN", "KALE", "KULUNCAK", "PÜTÜRGE", "YAZIHAN", "YEŞİLYURT"),
    "MANİSA": ("AHMETLİ", "AKHİSAR", "ALAŞEHİR", "DEMİRCI", "DEMİRCİ", "GÖLMARMARA", "GÖRDES", "KIRKAĞAÇ", "KÖPRÜBAŞI", "KULA", "SALİHLİ", "SARIGÖL", "SARUHANLI", "SELENDİ", "SOMA", "ŞEHZADELER", "TURGUTLU", "YUNUSEMRE"),
    "MARDİN": ("ARTUKLU", "DARGEÇİT", "DERİK", "KIZILTEPE", "MAZIDAĞI", "MİDYAT", "NUSAYBİN", "ÖMERLİ", "SAVUR", "YEŞİLLİ"),
    "MERSİN": ("AKDENİZ", "ANAMUR", "AYDINCIK", "BOZYAZI", "ÇAMLIYAYLA", "ERDEMLİ", "GÜLNAR", "MEZİTLİ", "MUT", "SİLİFKE", "TARSUS", "TOROSLAR", "YENİŞEHİR"),
    "MUĞLA": ("BODRUM", "DALAMAN", "DATÇA", "FETHİYE", "KAVAKLIDERE", "KÖYCEĞİZ", "MARMARİS", "MENTEŞE", "MİLAS", "ORTACA", "SEYDİKEMER", "ULA", "YATAĞAN"),
    "MUŞ": ("BULANIK", "HASKÖY", "KORKUT", "MALAZGİRT", "MERKEZ", "VARTO"),
    "NEVŞEHİR": ("ACIGÖL", "AVANOS", "DERİNKUYU", "GÜLŞEHİR", "HACIBEKTAŞ", "KOZAKLI", "MERKEZ", "ÜRGÜP"),
    "NİĞDE": ("ALTUNHİSAR", "BOR", "ÇAMARDI", "ÇİFTLİK", "MERKEZ", "ULUKIŞLA"),
    "ORDU": ("AKKUŞ", "ALTINORDU", "AYBASTI", "ÇAMAŞ", "ÇATALPINAR", "ÇAYBAŞI", "FATSA", "GÖLKÖY", "GÜLYALI", "GÜRGENTEPE", "İKİZCE", "KABADÜZ", "KABATAŞ", "KORGAN", "KUMRU", "MESUDİYE", "PERŞEMBE", "ULUBEY", "ÜNYE"),
    "OSMANİYE": ("BAHÇE", "DÜZİÇİ", "HASANBEYLİ", "KADİRLİ", "MERKEZ", "SUMBAS", "TOPRAKKALE"),
    "RİZE": ("ARDEŞEN", "ÇAMLIHEMŞİN", "ÇAYELİ", "DEREPAZARI", "FINDIKLI", "GÜNEYSU", "HEMŞİN", "İKİZDERE", "İYİDERE", "KALKANDERE", "MERKEZ", "PAZAR"),
    "SAKARYA": ("ADAPAZARI", "AKYAZI", "ARİFİYE", "ERENLER", "FERİZLİ", "GEYVE", "HENDEK", "KARAPÜRÇEK", "KARASU", "KAYNARCA", "KOCAALİ", "PAMUKOVA", "SAPANCA", "SERDİVAN", "SÖĞÜTLÜ", "TARAKLI"),
    "SAMSUN": ("19 MAYIS", "ONDÖKUZMAYIS", "ALAÇAM", "ASARCIK", "ATAKUM", "AYVACIK", "BAFRA", "CANİK", "ÇARŞAMBA", "HAVZA", "İLKADIM", "KAVAK", "LADİK", "SALIPAZARI", "TEKKEKÖY", "TERME", "VEZİRKÖPRÜ", "YAKAKENT"),
    "SİİRT": ("BAYKAN", "ERUH", "KURTALAN", "MERKEZ", "PERVARİ", "ŞİRVAN", "TİLLO"),
    "SİNOP": ("AYANCIK", "BOYABAT", "DİKMEN", "DURAĞAN", "ERFELEK", "GERZE", "MERKEZ", "SARAYDÜZÜ", "TÜRKELİ"),
    "SİVAS": ("AKINCILAR", "ALTINYAYLA", "DİVRİĞİ", "DOĞANŞAR", "GEMEREK", "GÖLOVA", "GÜRÜN", "HAFİK", "İMRANLI", "KANGAL", "KOYULHİSAR", "MERKEZ", "SUŞEHRİ", "ŞARKIŞLA", "ULAŞ", "YILDIZELİ", "ZARA"),
    "ŞANLIURFA": ("AKÇAKALE", "BİRECİK", "BOZOVA", "CEYLANPINAR", "EYYÜBİYE", "HALFETİ", "HALİLİYE", "HARRAN", "HİLVAN", "KARAKÖPRÜ", "SİVEREK", "SURUÇ", "VİRANŞEHİR"),
    "ŞIRNAK": ("BEYTÜŞŞEBAP", "CİZRE", "GÜÇLÜKONAK", "İDİL", "MERKEZ", "SİLOPİ", "ULUDERE"),
    "TEKİRDAĞ": ("ÇERKEZKÖY", "ÇORLU", "ERGENE", "HAYRABOLU", "KAPAKLI", "MALKARA", "MARMARAEREĞLİSİ", "MURATLI", "SARAY", "SÜLEYMANPAŞA", "ŞARKÖY"),
    "TOKAT": ("ALMUS", "ARTOVA", "BAŞÇİFTLİK", "ERBAA", "MERKEZ", "Niksar", "NİKSAR", "PAZAR", "REŞADİYE", "SULUSARAY", "TURHAL", "YEŞİLYURT", "ZİLE"),
    "TRABZON": ("AKÇAABAT", "ARAKLI", "ARSİN", "BEŞİKDÜZÜ", "ÇARŞIBAŞI", "ÇAYKARA", "DERNEKPAZARI", "DÜZKÖY", "HAYRAT", "KÖPRÜBAŞI", "MAÇKA", "OF", "ORTAHİSAR", "SÜRMENE", "ŞALPAZARI", "TONYA", "VAKFIKEBİR", "YOMRA"),
    "TUNCELİ": ("ÇEMİŞGEZEK", "HOZAT", "MAZGİRT", "MERKEZ", "NAZIMİYE", "OVACIK", "PERTEK", "PÜLÜMÜR"),
    "UŞAK": ("BANAZ", "EŞME", "KARAHALLI", "MERKEZ", "SIVASLI", "SİVASLI", "ULUBEY"),
    "VAN": ("BAHÇESARAY", "BAŞKALE", "ÇALDIRAN", "ÇATAK", "EDREMİT", "ERCİŞ", "GEVAŞ", "GÜRPINAR", "İPEKYOLU", "MURADİYE", "ÖZALP", "SARAY", "TUŞBA"),
    "YALOVA": ("ALTINOVA", "ARMUTLU", "ÇINARCIK", "ÇİFTLİKKÖY", "MERKEZ", "TERMAL"),
    "YOZGAT": ("AKDAĞMADENİ", "AYDINCIK", "BOĞAZLIYAN", "ÇANDIR", "ÇAYIRALAN", "ÇEKEREK", "KADIŞEHRİ", "MERKEZ", "SARAYKENT", "SARIKAYA", "SORGUN", "ŞEFAATLİ", "YENİFAKILI", "YERKÖY"),
    "ZONGULDAK": ("ALAPLI", "ÇAYCUMA", "DEVREK", "EREĞLİ", "KARADENİZ EREĞLİ", "GÖKÇEBEY", "KİLİMLİ", "KOZLU", "MERKEZ"),
}

# ASCII-katlanmış arama indeksleri
ASCII_TO_PROVINCE: Dict[str, str] = {}
PROVINCE_ASCII_DISTRICTS: Dict[str, Dict[str, str]] = {}
ALL_ASCII_DISTRICTS_TO_PROVS: Dict[str, List[Tuple[str, str]]] = {}

for _prov_tr, _dists in TR_PROVINCE_DISTRICTS.items():
    _p_asc = tr_ascii_fold(_prov_tr)
    ASCII_TO_PROVINCE[_p_asc] = _prov_tr
    _d_map: Dict[str, str] = {}
    for _d_tr in _dists:
        _d_canon = tr_upper(_d_tr)
        _d_asc = tr_ascii_fold(_d_canon)
        _d_map[_d_asc] = _d_canon
        ALL_ASCII_DISTRICTS_TO_PROVS.setdefault(_d_asc, []).append((_prov_tr, _d_canon))
    PROVINCE_ASCII_DISTRICTS[_p_asc] = _d_map

# Tarihsel / halk arası il eşadları
ASCII_TO_PROVINCE.setdefault("ICEL", "MERSİN")
ASCII_TO_PROVINCE.setdefault("URFA", "ŞANLIURFA")
ASCII_TO_PROVINCE.setdefault("ANTEP", "GAZİANTEP")
ASCII_TO_PROVINCE.setdefault("MARAS", "KAHRAMANMARAŞ")
ASCII_TO_PROVINCE.setdefault("AFYON", "AFYONKARAHİSAR")

STREET_SUFFIX_TOKENS = {
    "CD", "CAD", "CADDE", "CADDESI",
    "SK", "SOK", "SOKAK", "SOKAGI",
    "BLV", "BULVAR", "BULVARI",
    "MAH", "MH", "MAHALLE", "MAHALLESI",
    "MEYDAN", "MEYDANI", "YOLU", "SITESI", "SITE", "APT", "APARTMANI", "PLAZA",
}

_MAHALLE_RE = re.compile(
    r"(?:^|[,/\\\-\s])([A-ZÇĞİÖŞÜ0-9\s\.]{2,36}?)\s+(?:MAHALLESİ|MAHALLESI|MAHALLE|MAH\.?|MH\.?)(?=[\s,/\\\-]|$)"
)
_WORD_TOK_RE = re.compile(r"[A-Z0-9]+")

_PARSE_ADDR_CACHE: Dict[str, Tuple[str, str, str, str]] = {}


def deconcatenate_nvi_door_district(raw_addr: str) -> str:
    """
    e-Devlet / NVİ PDF çıktılarında 'İÇ KAPI NO: 1ÇANKAYA ANKARA' veya 'NO: 12KADIKÖY İSTANBUL'
    gibi kapı numarası ile ilçe adının boşluksuz yapıştığı ifadeleri 973 ilçe sözlüğüyle ayırır.
    """
    if not raw_addr:
        return ""
    s = re.sub(r"[\xa0\u200b\u202f]+", " ", raw_addr).strip()

    def _split_match(m: re.Match) -> str:
        prefix_num = m.group(1)
        tail_letters = m.group(2)
        tail_asc = tr_ascii_fold(tail_letters)
        if tail_asc in ALL_ASCII_DISTRICTS_TO_PROVS or tail_asc in ASCII_TO_PROVINCE:
            return f"{prefix_num} {tail_letters}"
        # Tek harf blok/daire eki + ilçe (örn. '1AÇANKAYA')
        if len(tail_asc) >= 4 and tail_asc[1:] in ALL_ASCII_DISTRICTS_TO_PROVS:
            return f"{prefix_num}{tail_letters[0]} {tail_letters[1:]}"
        return m.group(0)

    return re.sub(
        r"\b(\d{1,4})([A-ZÇĞİÖŞÜa-zçğıöşü]{3,20})\b",
        _split_match,
        s,
    )


def parse_turkish_address(raw_addr: str) -> Tuple[str, str, str, str]:
    """
    Açık adres metninden (temizlenmiş_adres, İl, İlçe, Mahalle) dörtlüsünü çıkarır.
    - Sağdan sola tarayarak cadde adı ('ATATÜRK CD.') ile gerçek ilçe ('/ÇANKAYA, ANKARA') çakışmasını önler.
    - Sonuç kanonik Türkçe büyük harflidir (örn. ('...', 'ANKARA', 'ÇANKAYA', 'KIZILAY')).
    """
    if not raw_addr:
        return "", "", "", ""
    cached = _PARSE_ADDR_CACHE.get(raw_addr)
    if cached is not None:
        return cached

    cleaned = deconcatenate_nvi_door_district(raw_addr)
    cleaned = re.sub(r"\s+", " ", cleaned.replace("\\", " / ")).strip(" ,/-")
    asc = tr_ascii_fold(cleaned)

    # Sondaki 'TURKIYE' / posta kodu ifadelerini buda
    asc_work = re.sub(r"[\s,/]+TURKIYE\s*$", "", asc).strip()
    tokens = _WORD_TOK_RE.findall(asc_work)
    if not tokens:
        return cleaned, "", "", ""

    found_prov_tr = ""
    found_prov_asc = ""
    prov_tok_idx = -1

    # 1) Sağdan sola İl tespiti (cadde/sokak eki olmayan son geçerli il)
    for i in range(len(tokens) - 1, -1, -1):
        tok = tokens[i]
        next_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
        if next_tok in STREET_SUFFIX_TOKENS:
            continue
        if tok in ASCII_TO_PROVINCE:
            found_prov_tr = ASCII_TO_PROVINCE[tok]
            found_prov_asc = tr_ascii_fold(found_prov_tr)
            prov_tok_idx = i
            break

    # 2) İl bulunduysa o ilin ilçeleri içinde sağdan sola (cadde/sokak olmayan) İlçe tespiti
    found_dist_tr = ""
    if found_prov_asc:
        dist_map = PROVINCE_ASCII_DISTRICTS.get(found_prov_asc, {})
        # Önce il tokeninden önceki bölgeyi sağdan sola tara, bulunamazsa tüm metni tara
        search_ranges = [range(prov_tok_idx - 1, -1, -1), range(len(tokens) - 1, prov_tok_idx, -1)]
        for rng in search_ranges:
            if found_dist_tr:
                break
            for i in rng:
                tok = tokens[i]
                next_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
                if next_tok in STREET_SUFFIX_TOKENS:
                    continue
                # İki kelimeli ilçe kontrolü (örn. 'KARADENIZ EREGLI', '19 MAYIS')
                if i > 0:
                    two_tok = f"{tokens[i - 1]} {tok}"
                    if two_tok in dist_map:
                        found_dist_tr = dist_map[two_tok]
                        break
                if tok in dist_map:
                    found_dist_tr = dist_map[tok]
                    break
    else:
        # İl yazılmamışsa tekil (yalnızca tek bir ile ait) ilçelerden hem İl hem İlçe çıkar
        for i in range(len(tokens) - 1, -1, -1):
            tok = tokens[i]
            next_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
            if next_tok in STREET_SUFFIX_TOKENS:
                continue
            provs = ALL_ASCII_DISTRICTS_TO_PROVS.get(tok)
            if provs and len(provs) == 1:
                found_prov_tr, found_dist_tr = provs[0]
                break

    # 3) Mahalle tespiti (Türkçe karakterleri koruyarak)
    found_mah = ""
    cleaned_tr_up = tr_upper(cleaned)
    mah_matches = list(_MAHALLE_RE.finditer(cleaned_tr_up))
    if mah_matches:
        raw_m = mah_matches[0].group(1).strip(" .,-/")
        dist_asc = tr_ascii_fold(found_dist_tr)
        m_toks = [
            t for t in raw_m.split()
            if tr_ascii_fold(t) not in ("MEGA", "CENTER", "SITESI", "BLOK")
            and not t.isdigit()
            and tr_ascii_fold(t) != found_prov_asc
            and tr_ascii_fold(t) != dist_asc
        ]
        if m_toks:
            found_mah = " ".join(m_toks[-3:])

    res = (cleaned, found_prov_tr, found_dist_tr, found_mah)
    if len(_PARSE_ADDR_CACHE) < 40000:
        _PARSE_ADDR_CACHE[raw_addr] = res
    return res


def match_baz_address_levels(
    baz_adres: str,
    target_il_asc: str,
    target_ilce_asc: str,
    target_mah_asc: str,
) -> Tuple[bool, bool, bool]:
    """
    Bir baz istasyonu açık adresinin hedef (İl, İlçe, Mahalle) ile eşleşip eşleşmediğini
    Türkçe/ASCII duyarsız kelime sınırlarıyla döner: (il_uyumu, ilce_uyumu, mahalle_uyumu).
    """
    if not baz_adres:
        return False, False, False

    b_asc = tr_ascii_fold(baz_adres)
    b_tokens = set(_WORD_TOK_RE.findall(b_asc))

    il_ok = bool(target_il_asc and target_il_asc in b_tokens)
    ilce_ok = False
    if target_ilce_asc:
        if " " in target_ilce_asc:
            ilce_ok = target_ilce_asc in b_asc
        else:
            ilce_ok = target_ilce_asc in b_tokens
        # Baz adresinde ilçe geçiyor ve tekil bir ilin ilçesiyse il uyumunu da doğrular
        if ilce_ok and not il_ok and target_il_asc:
            provs = ALL_ASCII_DISTRICTS_TO_PROVS.get(target_ilce_asc, [])
            if len(provs) == 1 and tr_ascii_fold(provs[0][0]) == target_il_asc:
                il_ok = True

    mah_ok = False
    if target_mah_asc and (il_ok or ilce_ok or not target_il_asc):
        if " " in target_mah_asc:
            mah_ok = target_mah_asc in b_asc
        else:
            mah_ok = target_mah_asc in b_tokens

    return il_ok, ilce_ok, mah_ok
