import math
import os
import re
import zipfile
from datetime import date, datetime, time as dt_time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

EXCEL_DATE_EPOCH = date(1899, 12, 30)
EXCEL_MIN_SAFE_DATE = date(1900, 3, 1)

ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
INVALID_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]]")

MAX_UNIQUE_SHARED_STRINGS = 400_000
CHUNK_FLUSH_BYTES = 65536

# Stil indeksleri (xl/styles.xml ile birebir eşleşir)
STYLE_NORMAL = 0
STYLE_TITLE = 1
STYLE_HEADER = 2
STYLE_ROW_ODD = 3
STYLE_ROW_EVEN = 4
STYLE_ROW_ODD_BOLD = 5
STYLE_ROW_EVEN_BOLD = 6
STYLE_HIGHLIGHT = 7
STYLE_HIGHLIGHT_BOLD = 8
STYLE_ALERT_BOLD = 9
STYLE_SUBTITLE = 10


def col_index_to_letter(col_idx: int) -> str:
    """1 tabanlı sütun indeksini Excel harfine çevirir (1 -> A, 27 -> AA)."""
    out: List[str] = []
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))


def _escape_xml_text(s: str) -> str:
    if not s:
        return ""
    if ILLEGAL_XML_RE.search(s):
        s = ILLEGAL_XML_RE.sub("", s)
    if "&" in s:
        s = s.replace("&", "&amp;")
    if "<" in s:
        s = s.replace("<", "&lt;")
    if ">" in s:
        s = s.replace(">", "&gt;")
    return s


def _escape_xml_attr(s: str) -> str:
    s = _escape_xml_text(s)
    if '"' in s:
        s = s.replace('"', "&quot;")
    return s


def _needs_preserve_space(s: str) -> bool:
    return bool(s) and (s[0].isspace() or s[-1].isspace() or "\n" in s or "\r" in s or "\t" in s)


def _cell_ref_letters(col_count: int) -> List[str]:
    return [col_index_to_letter(i) for i in range(1, col_count + 1)]


def _sanitize_sheet_name(name: str, used_lower: Set[str]) -> str:
    cleaned = INVALID_SHEET_CHARS_RE.sub("_", (name or "Sayfa").strip()).strip("'")
    if not cleaned:
        cleaned = "Sayfa"
    base = cleaned[:31]
    cand = base
    suffix_idx = 2
    while cand.lower() in used_lower:
        suf = f"_{suffix_idx}"
        cand = f"{base[:31 - len(suf)]}{suf}"
        suffix_idx += 1
    used_lower.add(cand.lower())
    return cand


def _styles_xml() -> str:
    # 0..10: Temel stiller
    # 11..17: 3..9 veri stillerinin Gerçek Excel Tarih (numFmtId=164 -> dd.mm.yyyy) karşılıkları (+8 ofset)
    # 18..24: 3..9 veri stillerinin Gerçek Excel Saat  (numFmtId=165 -> hh:mm:ss) karşılıkları (+15 ofset)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="2">'
        '<numFmt numFmtId="164" formatCode="dd.mm.yyyy"/>'
        '<numFmt numFmtId="165" formatCode="hh:mm:ss"/>'
        '</numFmts>'
        '<fonts count="5">'
        '<font><sz val="10"/><color rgb="FF000000"/><name val="Calibri"/></font>'
        '<font><b/><sz val="13"/><color rgb="FF1F4E78"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
        '<font><b/><sz val="10"/><color rgb="FF000000"/><name val="Calibri"/></font>'
        '<font><i/><sz val="9.5"/><color rgb="FF475569"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="6">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E78"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF9FBFD"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFFCE4D6"/><bgColor indexed="64"/></patternFill></fill>'
        '</fills>'
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border>'
        '<left style="thin"><color rgb="FFD9D9D9"/></left>'
        '<right style="thin"><color rgb="FFD9D9D9"/></right>'
        '<top style="thin"><color rgb="FFD9D9D9"/></top>'
        '<bottom style="thin"><color rgb="FFD9D9D9"/></bottom>'
        '<diagonal/>'
        '</border>'
        '</borders>'
        '<cellStyleXfs count="1">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        '</cellStyleXfs>'
        '<cellXfs count="25">'
        # 0: Normal
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        # 1: Title
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        # 2: Table Header
        '<xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        # 3: Odd Data Row
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 4: Even Zebra Data Row
        '<xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 5: Odd Data Row Bold
        '<xf numFmtId="0" fontId="3" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 6: Even Zebra Data Row Bold
        '<xf numFmtId="0" fontId="3" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 7: Highlight Row
        '<xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 8: Highlight Row Bold
        '<xf numFmtId="0" fontId="3" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 9: Alert Row Bold
        '<xf numFmtId="0" fontId="3" fillId="5" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center"/></xf>'
        # 10: Subtitle / Note
        '<xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        # 11..17: Gerçek Excel Tarih (dd.mm.yyyy) varyantları (3..9 + 8)
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="3" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="3" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="3" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="164" fontId="3" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        # 18..24: Gerçek Excel Saat (hh:mm:ss) varyantları (3..9 + 15)
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="3" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="3" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="3" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="165" fontId="3" fillId="5" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )


class FastXlsxBook:
    """
    Yalnızca Python standart kütüphanesini (zipfile) kullanan düşük bellekli, akışkan (streaming)
    OOXML (.xlsx) çalışma kitabı yazıcısı.
    - < 40 MB RAM ile milyonlarca satır yazar.
    - Her sayfada başlık biçimi, zebra dolgu, ince kenarlık, A4 dondurma ve AutoFilter korur.
    """

    def __init__(self, output_path: str, compresslevel: int = 1):
        self.output_path = output_path
        parent = os.path.dirname(os.path.abspath(output_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._zf = zipfile.ZipFile(
            output_path,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=compresslevel,
            allowZip64=True,
        )
        self._sheet_names: List[str] = []
        self._used_sheet_names_lower: Set[str] = set()
        self._shared_strings: List[str] = []
        self._shared_map: Dict[str, int] = {}
        self._total_string_refs = 0
        self._closed = False

    def _resolve_cell_xml(self, ref: str, style_idx: int, val: Any) -> str:
        if val is None or val == "":
            return f'<c r="{ref}" s="{style_idx}"/>'

        if isinstance(val, bool):
            b_val = "1" if val else "0"
            return f'<c r="{ref}" s="{style_idx}" t="b"><v>{b_val}</v></c>'

        if isinstance(val, (int, float)):
            if isinstance(val, float) and not math.isfinite(val):
                return f'<c r="{ref}" s="{style_idx}"/>'
            return f'<c r="{ref}" s="{style_idx}"><v>{val}</v></c>'

        # Gerçek Excel Tarih (datetime.date -> dd.mm.yyyy) ve Saat (datetime.time -> hh:mm:ss)
        if isinstance(val, datetime):
            val = val.date()
        if isinstance(val, date):
            if val >= EXCEL_MIN_SAFE_DATE:
                serial_days = (val - EXCEL_DATE_EPOCH).days
                d_style = (style_idx + 8) if (3 <= style_idx <= 9) else style_idx
                return f'<c r="{ref}" s="{d_style}"><v>{serial_days}</v></c>'
            val = val.strftime("%d.%m.%Y")
        elif isinstance(val, dt_time):
            frac = (val.hour * 3600 + val.minute * 60 + val.second) / 86400.0
            t_style = (style_idx + 15) if (3 <= style_idx <= 9) else style_idx
            return f'<c r="{ref}" s="{t_style}"><v>{frac:.12f}</v></c>'

        s = str(val)
        if not s:
            return f'<c r="{ref}" s="{style_idx}"/>'

        s_clean = ILLEGAL_XML_RE.sub("", s) if ILLEGAL_XML_RE.search(s) else s
        if not s_clean:
            return f'<c r="{ref}" s="{style_idx}"/>'

        self._total_string_refs += 1
        idx = self._shared_map.get(s_clean)
        if idx is not None:
            return f'<c r="{ref}" s="{style_idx}" t="s"><v>{idx}</v></c>'

        if len(self._shared_strings) < MAX_UNIQUE_SHARED_STRINGS:
            idx = len(self._shared_strings)
            self._shared_strings.append(s_clean)
            self._shared_map[s_clean] = idx
            return f'<c r="{ref}" s="{style_idx}" t="s"><v>{idx}</v></c>'

        esc = _escape_xml_text(s_clean)
        pres = ' xml:space="preserve"' if _needs_preserve_space(s_clean) else ""
        return f'<c r="{ref}" s="{style_idx}" t="inlineStr"><is><t{pres}>{esc}</t></is></c>'

    def _resolve_inline_cell_xml(self, ref: str, style_idx: int, text: str) -> str:
        if not text:
            return f'<c r="{ref}" s="{style_idx}"/>'
        s_clean = ILLEGAL_XML_RE.sub("", text) if ILLEGAL_XML_RE.search(text) else text
        esc = _escape_xml_text(s_clean)
        pres = ' xml:space="preserve"' if _needs_preserve_space(s_clean) else ""
        return f'<c r="{ref}" s="{style_idx}" t="inlineStr"><is><t{pres}>{esc}</t></is></c>'

    @staticmethod
    def _pick_row_style(style_kind: str, is_even: bool, is_bold_col: bool = False) -> int:
        if style_kind == "alert":
            return STYLE_ALERT_BOLD
        if style_kind == "highlight_bold":
            return STYLE_HIGHLIGHT_BOLD
        if style_kind == "highlight":
            return STYLE_HIGHLIGHT
        if style_kind == "bold" or is_bold_col:
            return STYLE_ROW_EVEN_BOLD if is_even else STYLE_ROW_ODD_BOLD
        return STYLE_ROW_EVEN if is_even else STYLE_ROW_ODD

    def write_sheet(
        self,
        sheet_name: str,
        title: str,
        headers: Sequence[str],
        rows_iter: Iterable[Tuple[Sequence[Any], str]],
        subtitle: str = "",
        bold_cols: Optional[Set[int]] = None,
        empty_message: str = "Kayıt bulunmamaktadır.",
        enable_filter: bool = True,
        freeze_panes: bool = True,
        row_progress_cb: Optional[Callable[[int], None]] = None,
    ) -> Tuple[str, int]:
        """
        Tek bir çalışma sayfasını akışkan olarak yazar.
        rows_iter her elemanda (row_values, style_kind) döner;
        style_kind: 'normal' | 'bold' | 'highlight' | 'highlight_bold' | 'alert'.
        Dönüş: (gerçek_sayfa_adı, veri_satır_sayısı)
        """
        if self._closed:
            raise RuntimeError("Kapalı FastXlsxBook üzerine sayfa yazılamaz.")

        safe_name = _sanitize_sheet_name(sheet_name, self._used_sheet_names_lower)
        sheet_num = len(self._sheet_names) + 1
        self._sheet_names.append(safe_name)

        num_cols = max(1, len(headers))
        col_letters = _cell_ref_letters(num_cols)
        last_col_letter = col_letters[-1]

        # Genişlik tahmini için başlıkları ve ilk 300 satırı ön-örnekle (######## oluşumunu önle)
        widths = [12.0] * num_cols
        for ci, h in enumerate(headers):
            if h is not None:
                h_str = str(h)
                widths[ci] = max(widths[ci], min(len(h_str) + 4.0, 58.0))
                if "Tarih" in h_str:
                    widths[ci] = max(widths[ci], 14.5)
                elif "Saat" in h_str:
                    widths[ci] = max(widths[ci], 12.5)
                elif "Enlem" in h_str or "Boylam" in h_str:
                    widths[ci] = max(widths[ci], 13.5)

        preview_rows: List[Tuple[Sequence[Any], str]] = []
        iterator = iter(rows_iter)
        for item in iterator:
            preview_rows.append(item)
            vals = item[0]
            limit = min(len(vals), num_cols)
            for ci in range(limit):
                v = vals[ci]
                if v is not None and v != "":
                    if isinstance(v, date) and not isinstance(v, datetime):
                        widths[ci] = max(widths[ci], 14.5)
                    elif isinstance(v, dt_time):
                        widths[ci] = max(widths[ci], 12.5)
                    else:
                        widths[ci] = max(widths[ci], min(len(str(v)) + 3.0, 58.0))
            if len(preview_rows) >= 300:
                break

        has_data = len(preview_rows) > 0
        bold_cols_set = bold_cols or set()

        def _write_row_xml(
            buf: List[str],
            row_num: int,
            vals: Sequence[Any],
            style_kind: str,
            is_data_row: bool,
            apply_bold_cols: bool,
        ):
            buf.append(f'<row r="{row_num}">')
            is_even = (row_num - 3) % 2 == 0
            vlen = len(vals)
            for ci in range(num_cols):
                val = vals[ci] if ci < vlen else ""
                if is_data_row:
                    s_idx = self._pick_row_style(
                        style_kind,
                        is_even=is_even,
                        is_bold_col=(apply_bold_cols and (ci + 1) in bold_cols_set),
                    )
                else:
                    s_idx = STYLE_HEADER
                buf.append(self._resolve_cell_xml(f"{col_letters[ci]}{row_num}", s_idx, val))
            buf.append("</row>")

        sh_path = f"xl/worksheets/sheet{sheet_num}.xml"
        data_row_count = 0
        end_row = 3

        with self._zf.open(sh_path, "w") as raw_out:
            buf: List[str] = []
            buf_len = 0

            def emit(text: str):
                nonlocal buf_len
                buf.append(text)
                buf_len += len(text)
                if buf_len >= CHUNK_FLUSH_BYTES:
                    raw_out.write("".join(buf).encode("utf-8"))
                    buf.clear()
                    buf_len = 0

            emit('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>')
            emit('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">')

            tab_sel = ' tabSelected="1"' if sheet_num == 1 else ""
            if freeze_panes:
                emit(
                    f'<sheetViews><sheetView{tab_sel} workbookViewId="0">'
                    '<pane ySplit="3" topLeftCell="A4" activePane="bottomLeft" state="frozen"/>'
                    '<selection pane="bottomLeft" activeCell="A4" sqref="A4"/>'
                    "</sheetView></sheetViews>"
                )
            else:
                emit(f'<sheetViews><sheetView{tab_sel} workbookViewId="0"/></sheetViews>')

            emit('<sheetFormatPr defaultRowHeight="15"/>')
            emit("<cols>")
            for ci, w in enumerate(widths, start=1):
                emit(f'<col min="{ci}" max="{ci}" width="{w:.2f}" customWidth="1"/>')
            emit("</cols>")
            emit("<sheetData>")

            # Satır 1: Başlık
            emit('<row r="1" ht="22" customHeight="1">')
            emit(self._resolve_inline_cell_xml("A1", STYLE_TITLE, title))
            emit("</row>")

            # Satır 2: İsteğe bağlı alt not
            if subtitle:
                emit('<row r="2" ht="18" customHeight="1">')
                emit(self._resolve_inline_cell_xml("A2", STYLE_SUBTITLE, subtitle))
                emit("</row>")

            # Satır 3: Tablo Sütun Başlıkları
            emit('<row r="3" ht="28" customHeight="1">')
            for ci, h in enumerate(headers):
                emit(self._resolve_cell_xml(f"{col_letters[ci]}3", STYLE_HEADER, h))
            emit("</row>")

            cur_row = 4
            if has_data:
                for vals, style_kind in preview_rows:
                    row_buf: List[str] = []
                    _write_row_xml(row_buf, cur_row, vals, style_kind, True, True)
                    emit("".join(row_buf))
                    cur_row += 1
                    data_row_count += 1
                    if row_progress_cb and (data_row_count & 16383) == 0:
                        row_progress_cb(data_row_count)

                for vals, style_kind in iterator:
                    row_buf = []
                    _write_row_xml(row_buf, cur_row, vals, style_kind, True, True)
                    emit("".join(row_buf))
                    cur_row += 1
                    data_row_count += 1
                    if row_progress_cb and (data_row_count & 16383) == 0:
                        row_progress_cb(data_row_count)

                end_row = cur_row - 1
            else:
                emit('<row r="4">')
                emit(self._resolve_inline_cell_xml("A4", STYLE_ROW_ODD, empty_message))
                for ci in range(1, num_cols):
                    emit(f'<c r="{col_letters[ci]}4" s="{STYLE_ROW_ODD}"/>')
                emit("</row>")
                end_row = 4

            emit("</sheetData>")

            if enable_filter and end_row >= 3:
                emit(f'<autoFilter ref="A3:{last_col_letter}{end_row}"/>')

            emit("</worksheet>")
            if buf:
                raw_out.write("".join(buf).encode("utf-8"))
                buf.clear()

        return safe_name, data_row_count

    def close(self):
        if self._closed:
            return
        self._closed = True

        # [Content_Types].xml
        sheet_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(self._sheet_names) + 1)
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            f"{sheet_overrides}"
            "</Types>"
        )
        self._zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))

        # _rels/.rels
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
        self._zf.writestr("_rels/.rels", root_rels.encode("utf-8"))

        # xl/workbook.xml
        sheets_xml = "".join(
            f'<sheet name="{_escape_xml_attr(name)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, name in enumerate(self._sheet_names, start=1)
        )
        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            "<sheets>"
            f"{sheets_xml}"
            "</sheets>"
            "</workbook>"
        )
        self._zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))

        # xl/_rels/workbook.xml.rels
        wb_rels_items = [
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(self._sheet_names) + 1)
        ]
        next_rid = len(self._sheet_names) + 1
        wb_rels_items.append(
            f'<Relationship Id="rId{next_rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
        )
        wb_rels_items.append(
            f'<Relationship Id="rId{next_rid + 1}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
            'Target="sharedStrings.xml"/>'
        )
        wb_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(wb_rels_items)}'
            "</Relationships>"
        )
        self._zf.writestr("xl/_rels/workbook.xml.rels", wb_rels.encode("utf-8"))

        # xl/styles.xml
        self._zf.writestr("xl/styles.xml", _styles_xml().encode("utf-8"))

        # xl/sharedStrings.xml (akışkan yazım)
        unique_cnt = len(self._shared_strings)
        with self._zf.open("xl/sharedStrings.xml", "w") as ss_out:
            buf: List[str] = [
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                f'count="{self._total_string_refs}" uniqueCount="{unique_cnt}">'
            ]
            buf_len = len(buf[0])
            for s in self._shared_strings:
                esc = _escape_xml_text(s)
                pres = ' xml:space="preserve"' if _needs_preserve_space(s) else ""
                chunk = f"<si><t{pres}>{esc}</t></si>"
                buf.append(chunk)
                buf_len += len(chunk)
                if buf_len >= CHUNK_FLUSH_BYTES:
                    ss_out.write("".join(buf).encode("utf-8"))
                    buf.clear()
                    buf_len = 0
            buf.append("</sst>")
            ss_out.write("".join(buf).encode("utf-8"))

        self._shared_strings.clear()
        self._shared_map.clear()
        self._zf.close()

    def __enter__(self) -> "FastXlsxBook":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.close()
        else:
            try:
                self._zf.close()
            except Exception:
                pass
