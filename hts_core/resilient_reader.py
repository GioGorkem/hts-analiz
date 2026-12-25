import csv
import email
import html
import io
import os
import re
import struct
import warnings
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import datetime, timedelta
from html.parser import HTMLParser
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import openpyxl

SHEET_BREAK_SENTINEL = "__HTS_SHEET_BREAK__"
EXCEL_EPOCH = datetime(1899, 12, 30)
STANDARD_DATE_FMT_IDS = set(range(14, 23)) | set(range(45, 48))

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_LOCAL_MAGIC = b"PK\x03\x04"
ZIP_EMPTY_MAGIC = b"PK\x05\x06"
ZIP_DD_MAGIC = b"PK\x07\x08"

_SI_BLOCK_RE = re.compile(r"<(?:\w+:)?si\b[^>]*>(.*?)</(?:\w+:)?si>", re.DOTALL)
_T_TAG_RE = re.compile(r"<(?:\w+:)?t\b[^>]*>(.*?)</(?:\w+:)?t>", re.DOTALL)
_RPH_BLOCK_RE = re.compile(r"<(?:\w+:)?rPh\b[^>]*>.*?</(?:\w+:)?rPh>", re.DOTALL)
_ROW_BLOCK_RE = re.compile(r"<(?:\w+:)?row\b([^>]*)>(.*?)</(?:\w+:)?row>", re.DOTALL)
_CELL_TAG_RE = re.compile(
    r"<(?:\w+:)?c\b([^>]*)(?:/>|>(.*?)</(?:\w+:)?c>)",
    re.DOTALL,
)
_V_TAG_RE = re.compile(r"<(?:\w+:)?v\b[^>]*>(.*?)</(?:\w+:)?v>", re.DOTALL)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')


class UnreadableFileError(RuntimeError):
    """Kurtarma katmanlarının tamamı denendikten sonra dahi okunamayan dosyalar için hata sınıfı."""


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _col_ref_to_index(ref: str) -> int:
    col_idx = 0
    for ch in ref:
        if ch.isalpha():
            col_idx = col_idx * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return col_idx


def _is_date_format_code(code: str) -> bool:
    cleaned = re.sub(r'"[^"]*"', "", code or "")
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned).lower()
    return any(tok in cleaned for tok in ("yy", "dd", "mm", "hh"))


def _parse_styles_bytes_date_xfs(styles_bytes: Optional[bytes]) -> Set[int]:
    date_xfs: Set[int] = set()
    if not styles_bytes:
        return date_xfs
    try:
        root = ET.fromstring(styles_bytes)
        custom_date_fmts: Set[int] = set()
        for el in root.iter():
            if _local_tag(el.tag) == "numFmt":
                try:
                    fid = int(el.attrib.get("numFmtId", "-1"))
                except ValueError:
                    continue
                if _is_date_format_code(el.attrib.get("formatCode", "")):
                    custom_date_fmts.add(fid)

        for el in root.iter():
            if _local_tag(el.tag) == "cellXfs":
                idx = 0
                for xf in el:
                    if _local_tag(xf.tag) == "xf":
                        try:
                            fid = int(xf.attrib.get("numFmtId", "0"))
                        except ValueError:
                            fid = 0
                        if fid in STANDARD_DATE_FMT_IDS or fid in custom_date_fmts:
                            date_xfs.add(idx)
                        idx += 1
                break
    except Exception:
        pass
    return date_xfs


def _resolve_sheet_order_from_bytes(
    entry_names: Set[str],
    workbook_bytes: Optional[bytes],
    rels_bytes: Optional[bytes],
) -> List[str]:
    if workbook_bytes and rels_bytes:
        try:
            rels_root = ET.fromstring(rels_bytes)
            rid_to_target: Dict[str, str] = {}
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if rid and tgt:
                    if not tgt.startswith("xl/"):
                        tgt = f"xl/{tgt}"
                    rid_to_target[rid] = tgt

            wb_root = ET.fromstring(workbook_bytes)
            ordered: List[str] = []
            for el in wb_root.iter():
                if _local_tag(el.tag) == "sheet":
                    rid = None
                    for k, v in el.attrib.items():
                        if k == "id" or k.endswith("}id"):
                            rid = v
                            break
                    if rid and rid in rid_to_target and rid_to_target[rid] in entry_names:
                        ordered.append(rid_to_target[rid])
            if ordered:
                return ordered
        except Exception:
            pass

    def _sheet_sort_key(name: str) -> Tuple[int, str]:
        m = re.search(r"sheet(\d+)\.xml$", name, re.IGNORECASE)
        return (int(m.group(1)), name) if m else (999999, name)

    return sorted(
        (
            n
            for n in entry_names
            if n.lower().startswith("xl/worksheets/") and n.lower().endswith(".xml")
        ),
        key=_sheet_sort_key,
    )


def _extract_si_text(si_el: ET.Element) -> str:
    parts: List[str] = []
    for child in si_el:
        lt = _local_tag(child.tag)
        if lt == "t":
            if child.text:
                parts.append(child.text)
        elif lt == "r":
            for sub in child:
                if _local_tag(sub.tag) == "t" and sub.text:
                    parts.append(sub.text)
    return "".join(parts)


def _parse_shared_strings_tolerant(ss_bytes: bytes) -> List[str]:
    """Önce hızlı C-expat iterparse dener; kesik/bozuk XML durumunda regex tabanlı kurtarmaya geçer."""
    shared_strings: List[str] = []
    try:
        for _, el in ET.iterparse(io.BytesIO(ss_bytes), events=("end",)):
            if _local_tag(el.tag) == "si":
                shared_strings.append(_extract_si_text(el))
                el.clear()
        return shared_strings
    except Exception:
        pass

    # Kesik/bozuk sharedStrings.xml için regex kurtarma
    shared_strings.clear()
    text = ss_bytes.decode("utf-8", errors="replace")
    for m in _SI_BLOCK_RE.finditer(text):
        si_body = _RPH_BLOCK_RE.sub("", m.group(1))
        parts = [html.unescape(tm.group(1)) for tm in _T_TAG_RE.finditer(si_body)]
        shared_strings.append("".join(parts))
    return shared_strings


def _decode_ooxml_cell_value(
    ctype: str,
    s_attr: Optional[str],
    v_text: Optional[str],
    inline_text: Optional[str],
    shared_strings: Sequence[str],
    date_xfs: Set[int],
) -> Any:
    if ctype == "s":
        if v_text is not None:
            try:
                return shared_strings[int(v_text)]
            except (ValueError, IndexError):
                return v_text
        return None
    if ctype == "inlineStr":
        return inline_text if inline_text is not None else ""
    if v_text is None:
        return None
    if ctype == "b":
        return v_text == "1"
    if ctype in ("str", "e"):
        return v_text

    is_date = False
    if s_attr is not None and date_xfs:
        try:
            is_date = int(s_attr) in date_xfs
        except ValueError:
            is_date = False
    if is_date:
        try:
            serial = float(v_text)
            if 1.0 <= serial <= 2958465.0:
                return EXCEL_EPOCH + timedelta(days=serial)
        except ValueError:
            pass
    return v_text


def _parse_sheet_element_row(
    el: ET.Element,
    shared_strings: Sequence[str],
    date_xfs: Set[int],
) -> List[Any]:
    row_vals: List[Any] = []
    last_col = 0
    for c in el:
        if _local_tag(c.tag) != "c":
            continue
        ref = c.attrib.get("r", "")
        col_idx = _col_ref_to_index(ref) if ref else (last_col + 1)
        if col_idx <= 0:
            col_idx = last_col + 1
        last_col = col_idx
        while len(row_vals) < col_idx:
            row_vals.append(None)

        ctype = c.attrib.get("t", "")
        s_attr = c.attrib.get("s")
        v_text: Optional[str] = None
        inline_text: Optional[str] = None
        if ctype == "inlineStr":
            parts: List[str] = []
            for sub in c.iter():
                if _local_tag(sub.tag) == "t" and sub.text:
                    parts.append(sub.text)
            inline_text = "".join(parts)
        else:
            for sub in c:
                if _local_tag(sub.tag) == "v":
                    v_text = sub.text
                    break

        row_vals[col_idx - 1] = _decode_ooxml_cell_value(
            ctype, s_attr, v_text, inline_text, shared_strings, date_xfs
        )
    return row_vals


def _iter_sheet_xml_stream(
    sh_stream: io.BufferedIOBase,
    shared_strings: Sequence[str],
    date_xfs: Set[int],
    raw_sheet_bytes_getter=None,
) -> Iterator[List[Any]]:
    """
    Sayfa XML akışını C-expat iterparse ile hızlıca okur.
    Eğer sayfa sonunda kesik/bozuk XML etiketi varsa (Excel 'Onar' durumu), o ana kadar
    üretilen satır sayısını kaydeder ve kalan sağlam <row> bloklarını mükerrer üretmeden kurtarır.
    """
    yielded_rows = 0
    try:
        for _, el in ET.iterparse(sh_stream, events=("end",)):
            if _local_tag(el.tag) == "row":
                row_vals = _parse_sheet_element_row(el, shared_strings, date_xfs)
                yielded_rows += 1
                yield row_vals
                el.clear()
        return
    except Exception:
        if raw_sheet_bytes_getter is None:
            raise

    raw_xml = raw_sheet_bytes_getter()
    if not raw_xml:
        return
    xml_text = raw_xml.decode("utf-8", errors="replace")
    seen_rows = 0
    for rm in _ROW_BLOCK_RE.finditer(xml_text):
        seen_rows += 1
        if seen_rows <= yielded_rows:
            continue
        row_body = rm.group(2)
        row_vals: List[Any] = []
        last_col = 0
        for cm in _CELL_TAG_RE.finditer(row_body):
            attrs = dict(_ATTR_RE.findall(cm.group(1) or ""))
            c_body = cm.group(2) or ""
            ref = attrs.get("r", "")
            col_idx = _col_ref_to_index(ref) if ref else (last_col + 1)
            if col_idx <= 0:
                col_idx = last_col + 1
            last_col = col_idx
            while len(row_vals) < col_idx:
                row_vals.append(None)

            ctype = attrs.get("t", "")
            s_attr = attrs.get("s")
            v_text: Optional[str] = None
            inline_text: Optional[str] = None
            if ctype == "inlineStr":
                inline_text = "".join(html.unescape(tm.group(1)) for tm in _T_TAG_RE.finditer(c_body))
            else:
                vm = _V_TAG_RE.search(c_body)
                if vm:
                    v_text = html.unescape(vm.group(1))
            row_vals[col_idx - 1] = _decode_ooxml_cell_value(
                ctype, s_attr, v_text, inline_text, shared_strings, date_xfs
            )
        yield row_vals


def iter_rows_from_valid_zip(zf: zipfile.ZipFile) -> Iterator[Sequence[Any]]:
    """Geçerli bir ZipFile nesnesi üzerinden OOXML satırlarını akışkan üretir."""
    names_set = set(zf.namelist())
    if not any(n.lower().startswith("xl/") for n in names_set):
        raise zipfile.BadZipFile("ZIP arşivi Excel (xl/) yapısı içermiyor.")

    shared_strings: List[str] = []
    if "xl/sharedStrings.xml" in names_set:
        try:
            with zf.open("xl/sharedStrings.xml") as ss_stream:
                for _, el in ET.iterparse(ss_stream, events=("end",)):
                    if _local_tag(el.tag) == "si":
                        shared_strings.append(_extract_si_text(el))
                        el.clear()
        except Exception:
            shared_strings = _parse_shared_strings_tolerant(zf.read("xl/sharedStrings.xml"))

    styles_bytes = zf.read("xl/styles.xml") if "xl/styles.xml" in names_set else None
    date_xfs = _parse_styles_bytes_date_xfs(styles_bytes)

    wb_bytes = zf.read("xl/workbook.xml") if "xl/workbook.xml" in names_set else None
    rels_bytes = (
        zf.read("xl/_rels/workbook.xml.rels") if "xl/_rels/workbook.xml.rels" in names_set else None
    )
    sheet_paths = _resolve_sheet_order_from_bytes(names_set, wb_bytes, rels_bytes)
    if not sheet_paths:
        raise zipfile.BadZipFile("Excel arşivinde çalışma sayfası (sheet*.xml) bulunamadı.")

    for sh_idx, sh_path in enumerate(sheet_paths):
        if sh_idx > 0:
            yield (SHEET_BREAK_SENTINEL,)
        with zf.open(sh_path) as sh_stream:
            yield from _iter_sheet_xml_stream(
                sh_stream,
                shared_strings,
                date_xfs,
                raw_sheet_bytes_getter=lambda p=sh_path: zf.read(p),
            )


def salvage_zip_entries_from_local_headers(raw_bytes: bytes) -> Dict[str, bytes]:
    """
    Merkezi dizini (EOCD / PK\\x05\\x06) bozuk, eksik veya kesilmiş .xlsx dosyalarını
    tıpkı Microsoft Excel'in 'Onar (Repair)' özelliği gibi PK\\x03\\x04 yerel dosya
    başlıklarını baştan sona tarayarak TAMAMEN BELLEKTE (orijinal dosyaya dokunmadan) kurtarır.
    Hem sabit boyutlu hem de Java/POI data-descriptor (flags bit 3) deflate akışlarını destekler.
    """
    entries: Dict[str, bytes] = {}
    n = len(raw_bytes)
    pos = 0

    while pos < n:
        idx = raw_bytes.find(ZIP_LOCAL_MAGIC, pos)
        if idx < 0 or idx + 30 > n:
            break

        try:
            (
                _sig,
                _ver,
                flags,
                method,
                _mtime,
                _mdate,
                _crc,
                comp_size,
                uncomp_size,
                fname_len,
                extra_len,
            ) = struct.unpack_from("<4sHHHHHIIIHH", raw_bytes, idx)
        except struct.error:
            break

        name_start = idx + 30
        name_end = name_start + fname_len
        data_start = name_end + extra_len
        if data_start > n:
            break

        raw_name = raw_bytes[name_start:name_end]
        enc = "utf-8" if (flags & 0x0800) else "cp437"
        entry_name = raw_name.decode(enc, errors="replace").replace("\\", "/").lstrip("/")

        has_data_desc = bool(flags & 0x0008)
        next_pos = data_start

        if entry_name.endswith("/"):
            pos = data_start
            continue

        if method == 0:
            # Sıkıştırılmamış (STORED)
            if comp_size > 0 and data_start + comp_size <= n:
                entries[entry_name] = raw_bytes[data_start : data_start + comp_size]
                next_pos = data_start + comp_size
            elif uncomp_size > 0 and data_start + uncomp_size <= n:
                entries[entry_name] = raw_bytes[data_start : data_start + uncomp_size]
                next_pos = data_start + uncomp_size
            else:
                next_hdr = raw_bytes.find(ZIP_LOCAL_MAGIC, data_start)
                end_p = next_hdr if next_hdr >= 0 else n
                entries[entry_name] = raw_bytes[data_start:end_p]
                next_pos = end_p
        elif method == 8:
            # Raw DEFLATE (-15 pencere)
            if comp_size > 0 and not has_data_desc and (data_start + comp_size <= n):
                chunk = raw_bytes[data_start : data_start + comp_size]
                decomp = zlib.decompressobj(-15)
                try:
                    out = decomp.decompress(chunk) + decomp.flush()
                except zlib.error:
                    # Kesik deflate akışında mümkün olan kısmı kurtar
                    out = _salvage_partial_deflate(chunk)
                entries[entry_name] = out
                next_pos = data_start + comp_size
            else:
                # Data descriptor modu veya kesilmiş dosya sonu: akışı adım adım besle
                decomp = zlib.decompressobj(-15)
                out_parts: List[bytes] = []
                cur = data_start
                step = 65536
                while cur < n and not decomp.eof:
                    piece = raw_bytes[cur : min(n, cur + step)]
                    try:
                        out_parts.append(decomp.decompress(piece))
                    except zlib.error:
                        break
                    cur += len(piece)
                try:
                    out_parts.append(decomp.flush())
                except zlib.error:
                    pass
                entries[entry_name] = b"".join(out_parts)
                consumed = (cur - data_start) - len(decomp.unused_data)
                next_pos = data_start + max(1, consumed)
                if has_data_desc and next_pos + 4 <= n:
                    if raw_bytes[next_pos : next_pos + 4] == ZIP_DD_MAGIC:
                        next_pos += 16
        else:
            next_pos = data_start + max(1, comp_size)

        pos = max(idx + 4, next_pos)

    return entries


def _salvage_partial_deflate(data: bytes) -> bytes:
    decomp = zlib.decompressobj(-15)
    out: List[bytes] = []
    step = 4096
    for i in range(0, len(data), step):
        try:
            out.append(decomp.decompress(data[i : i + step]))
        except zlib.error:
            break
    return b"".join(out)


def _iter_rows_from_salvaged_ooxml_entries(entries: Dict[str, bytes]) -> Iterator[Sequence[Any]]:
    names_set = set(entries.keys())
    ss_bytes = entries.get("xl/sharedStrings.xml")
    shared_strings = _parse_shared_strings_tolerant(ss_bytes) if ss_bytes else []
    date_xfs = _parse_styles_bytes_date_xfs(entries.get("xl/styles.xml"))
    sheet_paths = _resolve_sheet_order_from_bytes(
        names_set,
        entries.get("xl/workbook.xml"),
        entries.get("xl/_rels/workbook.xml.rels"),
    )
    if not sheet_paths:
        raise UnreadableFileError("Kurtarılan ZIP içeriğinde Excel çalışma sayfası bulunamadı.")

    for sh_idx, sh_path in enumerate(sheet_paths):
        sh_bytes = entries.get(sh_path, b"")
        if not sh_bytes:
            continue
        if sh_idx > 0:
            yield (SHEET_BREAK_SENTINEL,)
        yield from _iter_sheet_xml_stream(
            io.BytesIO(sh_bytes),
            shared_strings,
            date_xfs,
            raw_sheet_bytes_getter=lambda b=sh_bytes: b,
        )


def _iter_rows_from_ole2_bytes(raw_bytes: bytes) -> Iterator[Sequence[Any]]:
    """OLE2 (.xls BIFF8 veya yanlışlıkla .xlsx kaydedilmiş .xls) baytlarını salt-okunur okur."""
    if (
        b"E\x00n\x00c\x00r\x00y\x00p\x00t\x00e\x00d\x00P\x00a\x00c\x00k\x00a\x00g\x00e" in raw_bytes
        or b"EncryptedPackage" in raw_bytes
    ):
        raise UnreadableFileError(
            "Dosya parola/DRM şifreli Excel paketi (EncryptedPackage). Şifresiz kopyasını yükleyin."
        )

    import xlrd

    book = xlrd.open_workbook(file_contents=raw_bytes)
    for si in range(book.nsheets):
        if si > 0:
            yield (SHEET_BREAK_SENTINEL,)
        sh = book.sheet_by_index(si)
        for ri in range(sh.nrows):
            row_out: List[Any] = []
            for ci in range(sh.ncols):
                ctype = sh.cell_type(ri, ci)
                cval = sh.cell_value(ri, ci)
                if ctype == xlrd.XL_CELL_DATE:
                    try:
                        cval = xlrd.xldate_as_datetime(cval, book.datemode)
                    except Exception:
                        pass
                elif ctype == xlrd.XL_CELL_BOOLEAN:
                    cval = bool(cval)
                row_out.append(cval)
            yield row_out


class _HtmlTableExtractor(HTMLParser):
    """HTML/MHTML olarak dışa aktarılmış .xls/.xlsx tablolarını bellek içinde satırlara çevirir."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: List[List[List[str]]] = []
        self._in_table = 0
        self._cur_table: List[List[str]] = []
        self._cur_row: Optional[List[str]] = None
        self._in_cell = False
        self._cell_parts: List[str] = []
        self._cell_colspan = 1

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]):
        t = tag.lower()
        if t == "table":
            self._in_table += 1
            if self._in_table == 1:
                self._cur_table = []
        elif t == "tr" and self._in_table >= 1:
            self._cur_row = []
        elif t in ("td", "th") and self._cur_row is not None:
            self._in_cell = True
            self._cell_parts = []
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            try:
                self._cell_colspan = max(1, min(50, int(attr_map.get("colspan", "1") or "1")))
            except ValueError:
                self._cell_colspan = 1
        elif t == "br" and self._in_cell:
            self._cell_parts.append("\n")

    def handle_data(self, data: str):
        if self._in_cell:
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._cur_row is not None:
            val = "".join(self._cell_parts).strip()
            self._cur_row.append(val)
            for _ in range(self._cell_colspan - 1):
                self._cur_row.append("")
            self._in_cell = False
            self._cell_parts = []
            self._cell_colspan = 1
        elif t == "tr" and self._cur_row is not None:
            if any(c != "" for c in self._cur_row):
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._in_table >= 1:
            if self._in_table == 1 and self._cur_table:
                self.tables.append(self._cur_table)
                self._cur_table = []
            self._in_table -= 1


def _decode_text_bytes(raw_bytes: bytes) -> str:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="replace")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes.decode("utf-8-sig", errors="replace")
    for enc in ("utf-8", "cp1254", "iso-8859-9", "latin1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _iter_rows_from_html_bytes(raw_bytes: bytes) -> Iterator[Sequence[Any]]:
    head_low = raw_bytes[:2048].lower()
    html_text = ""
    if b"mime-version:" in head_low or b"multipart/related" in head_low:
        msg = email.message_from_bytes(raw_bytes)
        for part in msg.walk():
            if part.get_content_type() in ("text/html", "application/xhtml+xml"):
                payload = part.get_payload(decode=True)
                if payload:
                    html_text += _decode_text_bytes(payload) + "\n"
    if not html_text:
        html_text = _decode_text_bytes(raw_bytes)

    parser = _HtmlTableExtractor()
    parser.feed(html_text)
    parser.close()

    if not parser.tables:
        raise UnreadableFileError("HTML belgesi içinde okunabilir tablo (<table>) bulunamadı.")

    for t_idx, tbl in enumerate(parser.tables):
        if t_idx > 0:
            yield (SHEET_BREAK_SENTINEL,)
        for row in tbl:
            yield row


def _iter_rows_from_spreadsheetml_2003(raw_bytes: bytes) -> Iterator[Sequence[Any]]:
    """Excel 2003 XML (SpreadsheetML: urn:schemas-microsoft-com:office:spreadsheet) okuyucu."""
    text = _decode_text_bytes(raw_bytes)
    root = ET.fromstring(text)

    def _find_ss_attr(attrib: Dict[str, str], local_name: str) -> Optional[str]:
        for k, v in attrib.items():
            if k == local_name or k.endswith(f"}}{local_name}"):
                return v
        return None

    ws_idx = 0
    for ws in root.iter():
        if _local_tag(ws.tag) != "Worksheet":
            continue
        if ws_idx > 0:
            yield (SHEET_BREAK_SENTINEL,)
        ws_idx += 1

        for child in ws.iter():
            if _local_tag(child.tag) != "Row":
                continue
            row_vals: List[Any] = []
            cur_col = 0
            for cell in child:
                if _local_tag(cell.tag) != "Cell":
                    continue
                idx_attr = _find_ss_attr(cell.attrib, "Index")
                if idx_attr and idx_attr.isdigit():
                    cur_col = max(cur_col + 1, int(idx_attr))
                else:
                    cur_col += 1
                while len(row_vals) < cur_col:
                    row_vals.append(None)

                val: Any = None
                for d_el in cell:
                    if _local_tag(d_el.tag) == "Data":
                        raw_txt = "".join(d_el.itertext())
                        dtype = (_find_ss_attr(d_el.attrib, "Type") or "").lower()
                        if dtype == "datetime" and raw_txt:
                            try:
                                val = datetime.fromisoformat(raw_txt.rstrip("Z").split(".")[0])
                            except ValueError:
                                val = raw_txt
                        else:
                            val = raw_txt
                        break
                row_vals[cur_col - 1] = val

                merge_across = _find_ss_attr(cell.attrib, "MergeAcross")
                if merge_across and merge_across.isdigit():
                    for _ in range(int(merge_across)):
                        cur_col += 1
                        row_vals.append(None)
            yield row_vals

    if ws_idx == 0:
        raise UnreadableFileError("XML dosyasında Excel 2003 <Worksheet> yapısı bulunamadı.")


def _iter_rows_from_csv_bytes(raw_bytes: bytes) -> Iterator[Sequence[Any]]:
    # İkili (binary) çöp dosyaları CSV sanmamak için kontrol
    if not raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) and b"\x00" in raw_bytes[:4096]:
        raise UnreadableFileError("İkili (binary) dosya yapısı tanınamadı.")

    text = _decode_text_bytes(raw_bytes)
    sample_lines = [ln for ln in text.splitlines()[:40] if ln.strip()]
    if not sample_lines:
        raise UnreadableFileError("Dosya metin içeriği boş.")

    counts = {sep: sum(ln.count(sep) for ln in sample_lines) for sep in (";", "\t", ",")}
    best_sep = max(counts, key=counts.get)  # type: ignore[arg-type]
    if counts[best_sep] == 0:
        raise UnreadableFileError("Dosya geçerli bir Excel arşivi veya tablo ayracı içermiyor.")

    reader = csv.reader(io.StringIO(text), delimiter=best_sep)
    for row in reader:
        yield row


def iter_rows_from_pdf_bytes(raw_bytes: bytes, file_label: str = "") -> Iterator[Sequence[Any]]:
    """BTK PDF dökümlerini salt-okunur bellek akışından dikey (y0) okuma sırasıyla üretir."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                import pymupdf as fitz  # type: ignore[import-not-found]
            except ImportError:
                import fitz  # type: ignore[no-redef]

        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        try:
            for page in doc:
                items: List[Tuple[float, int, List[List[Any]]]] = []

                for blk in page.get_text("blocks"):
                    if len(blk) >= 5 and isinstance(blk[4], str):
                        y0 = float(blk[1])
                        block_rows: List[List[Any]] = []
                        for line in blk[4].splitlines():
                            line_s = line.strip()
                            if not line_s:
                                continue
                            if any(
                                k in line_s
                                for k in (
                                    "Talep Eden Makam",
                                    "Sorgulanan No",
                                    "Sorgu Başlangıç Tarihi",
                                    "Sorgu Bitiş Tarihi",
                                    "Tespit :",
                                    "ABONE BİLGİLERİ",
                                    "SORGU SONUÇLARI",
                                    "NÜFUS KAYIT ÖRNEĞİ",
                                    "YAKINLIK",
                                    "YERLEŞİM YERİ",
                                )
                            ):
                                if (
                                    ":" in line_s
                                    and "SORGU SONUÇLARI" not in line_s
                                    and "ABONE BİLGİLERİ" not in line_s
                                    and "NÜFUS KAYIT" not in line_s
                                ):
                                    k, v = line_s.split(":", 1)
                                    block_rows.append([k.strip() + " :", v.strip()])
                                else:
                                    block_rows.append([line_s])
                        if block_rows:
                            items.append((y0, 0, block_rows))

                tabs = page.find_tables()
                for tab in tabs:
                    y0 = float(tab.bbox[1]) if getattr(tab, "bbox", None) else 0.0
                    tab_rows: List[List[Any]] = []
                    for row in tab.extract():
                        cleaned = [
                            c.replace("\n", " ").strip() if isinstance(c, str) else c
                            for c in row
                        ]
                        tab_rows.append(cleaned)
                    if tab_rows:
                        items.append((y0, 1, tab_rows))

                items.sort(key=lambda x: (x[0], x[1]))
                for _, _, rows_chunk in items:
                    for row in rows_chunk:
                        yield row
        finally:
            doc.close()
    except Exception as e:
        raise UnreadableFileError(f"PDF okunurken hata oluştu ({file_label}): {e}")


def open_rows_resilient_readonly(
    file_path: str,
) -> Tuple[Iterator[Sequence[Any]], str]:
    """
    Orijinal dosyaya DİSK ÜZERİNDE ASLA DOKUNMADAN ('rb' salt-okunur kip) satır üreteci ve
    varsa uygulanan bellek-içi onarım/format dönüşüm notunu (repair_note) döner.

    Desteklenen & otomatik onarılan durumlar:
    1) Standart OOXML (.xlsx) hızlı akışkan okuma
    2) Başında/sonunda fazladan bayt olan ZIP (.xlsx)
    3) EOCD / Merkezi dizini eksik veya kesilmiş 'File is not a zip file' / Excel 'Onar' (.xlsx)
    4) openpyxl bellek akışı (BytesIO) yedeği
    5) .xlsx veya .xls uzantılı OLE2 BIFF8 (.xls) ve şifreli paket tespiti
    6) .xlsx veya .xls uzantılı HTML / MHTML tablo dışa aktarımları
    7) .xlsx veya .xls uzantılı Excel 2003 XML (SpreadsheetML), CSV/TSV ve PDF dosyaları
    """
    if not os.path.isfile(file_path):
        raise UnreadableFileError(f"Dosya bulunamadı: {file_path}")

    fsize = os.path.getsize(file_path)
    if fsize == 0:
        raise UnreadableFileError("Dosya tamamen boş (0 bayt — hatalı veya yarım kalmış indirme).")

    ext = os.path.splitext(file_path)[1].lower()
    fname = os.path.basename(file_path)

    with open(file_path, "rb") as fp:
        head = fp.read(4096)

    # 1. PDF sihirli baytı (%PDF-)
    pdf_pos = head.find(b"%PDF-")
    if pdf_pos >= 0 and pdf_pos <= 1024:
        with open(file_path, "rb") as fp:
            raw_pdf = fp.read()
        note = "PDF biçiminden okundu" if ext != ".pdf" else ""
        return iter_rows_from_pdf_bytes(raw_pdf, fname), note

    # 2. OLE2 Bileşik Belge (D0 CF 11 E0 -> .xls BIFF8 veya Şifreli Excel)
    if head.startswith(OLE2_MAGIC):
        with open(file_path, "rb") as fp:
            raw_ole = fp.read()
        note = (
            "Eski tip Excel (.xls / OLE2) biçimi algılanıp bellek içinde dönüştürüldü"
            if ext == ".xlsx"
            else ""
        )
        rows = list(_iter_rows_from_ole2_bytes(raw_ole))
        return iter(rows), note

    # 3. Standart ve Bozuk/Kesik ZIP (.xlsx OOXML)
    pk_pos = head.find(ZIP_LOCAL_MAGIC)
    if pk_pos == 0 or head.startswith(ZIP_EMPTY_MAGIC):
        # 3A: Hızlı doğrudan salt-okunur akışkan okuma (büyük sağlıklı dosyalarda tüm dosyayı RAM'e kopyalamaz)
        try:
            def _fast_standard_gen() -> Iterator[Sequence[Any]]:
                with open(file_path, "rb") as fp:
                    with zipfile.ZipFile(fp, "r") as zf:
                        yield from iter_rows_from_valid_zip(zf)

            # İlk satırı test ederek EOCD, workbook ve ilk sayfa açılışını doğrula
            gen = _fast_standard_gen()
            first_item = next(gen, None)

            def _chained() -> Iterator[Sequence[Any]]:
                if first_item is not None:
                    yield first_item
                yield from gen

            note = ".xlsx (OOXML) biçimi algılandı" if ext != ".xlsx" else ""
            return _chained(), note
        except Exception:
            pass

    # Buraya gelindiyse standart ZipFile başarısız oldu veya dosya farklı biçimde: belleğe salt-okunur oku
    with open(file_path, "rb") as fp:
        raw_bytes = fp.read()

    # 3B: Başta/sonda fazladan bayt olan ZIP
    first_pk = raw_bytes.find(ZIP_LOCAL_MAGIC)
    if first_pk >= 0:
        last_eocd = raw_bytes.rfind(ZIP_EMPTY_MAGIC)
        if last_eocd > first_pk and last_eocd + 22 <= len(raw_bytes):
            comment_len = struct.unpack_from("<H", raw_bytes, last_eocd + 20)[0]
            trimmed_end = min(len(raw_bytes), last_eocd + 22 + comment_len)
            trimmed = raw_bytes[first_pk:trimmed_end]
            try:
                zf_mem = zipfile.ZipFile(io.BytesIO(trimmed), "r")
                rows = list(iter_rows_from_valid_zip(zf_mem))
                zf_mem.close()
                return (
                    iter(rows),
                    "Bellek içi ZIP sınır onarımı ile okundu (orijinal dosyaya dokunulmadı)",
                )
            except Exception:
                pass

        # 3C: Yerel PK\x03\x04 başlıklarından EOCD'siz tam kurtarma (Excel 'Onar' simülasyonu)
        try:
            salvaged = salvage_zip_entries_from_local_headers(raw_bytes[first_pk:])
            if any(k.lower().startswith("xl/worksheets/") for k in salvaged):
                rows = list(_iter_rows_from_salvaged_ooxml_entries(salvaged))
                return (
                    iter(rows),
                    "Bellek içi Excel onarımı (yerel ZIP başlık kurtarma) ile okundu",
                )
        except Exception:
            pass

        # 3D: openpyxl salt-okunur bellek akışı yedeği
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=False, data_only=True)
            try:
                rows_opx: List[Sequence[Any]] = []
                for sh_idx, name in enumerate(wb.sheetnames):
                    if sh_idx > 0:
                        rows_opx.append((SHEET_BREAK_SENTINEL,))
                    ws = wb[name]
                    if hasattr(ws, "reset_dimensions"):
                        ws.reset_dimensions()
                    rows_opx.extend(ws.iter_rows(values_only=True))
                return iter(rows_opx), "Bellek içi alternatif OOXML okuyucu ile okundu"
            finally:
                wb.close()
        except Exception:
            pass

    # 4. ÖNCE Excel 2003 XML (SpreadsheetML içinde de <Table> etiketi geçtiği için HTML'den önce kontrol edilmeli!)
    head_strip = raw_bytes.lstrip(b"\xef\xbb\xbf\xff\xfe\xfe\xff \t\r\n")[:4096].lower()
    if (
        b"urn:schemas-microsoft-com:office:spreadsheet" in raw_bytes[:16384]
        or b"<workbook" in head_strip
        or b"<ss:workbook" in head_strip
        or b'progid="excel.sheet"' in head_strip
    ):
        rows_xml = list(_iter_rows_from_spreadsheetml_2003(raw_bytes))
        return iter(rows_xml), "Excel 2003 XML biçimi bellek içinde dönüştürüldü"

    # 5. HTML / MHTML tablo dışa aktarımları
    if (
        b"<table" in head_strip
        or b"<html" in head_strip
        or b"<!doctype html" in head_strip
        or b"mime-version:" in head_strip
        or b"<tr" in head_strip
        or b"<table" in raw_bytes[:32768].lower()
    ):
        rows_html = list(_iter_rows_from_html_bytes(raw_bytes))
        return iter(rows_html), "HTML tablo biçimli Excel çıktısı bellek içinde dönüştürüldü"

    # 5. Noktalı virgül / sekme / virgül ayrılmış düz metin (CSV/TSV)
    try:
        rows_csv = list(_iter_rows_from_csv_bytes(raw_bytes))
        return iter(rows_csv), "Metin/CSV tablo biçimi bellek içinde dönüştürüldü"
    except UnreadableFileError:
        pass

    raise UnreadableFileError(
        f"'{fname}' geçerli bir Excel/PDF tablosu olarak okunamadı (dosya bozuk veya desteklenmeyen ikili biçimde)."
    )
