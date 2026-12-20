"""
Module: Data_Stitching_GUI.py
Purpose: Merge columns from several data files on a common key column
         (for example LS350 files with resistance and LS340 files with
         temperature and time only, or any PICA module's output).
Version: 1.0 (20 Dec 2026) - EXPERIMENTAL, new tool, not yet used on lab data.

How it works
  - The FIRST file is the main file: its rows become the output rows.
  - For every file the user picks the key column (time, temperature, ...)
    and the columns to bring in. The merged table is previewed live
    before anything is written.
  - Three matching modes:
      Exact         rows join only when the key values are equal.
      Tolerance     nearest key within +/- a user tolerance. Each output
                    row gets a "<file>_stitched" yes/no column and the
                    actual key difference. Rows outside the tolerance are
                    left EMPTY, never filled.
      Interpolation opt-in. Linear between the two neighbouring measured
                    points, only inside the measured range (never
                    extrapolated). Every interpolated value is flagged in
                    "<file>_interpolated" and the method goes in the report.
    Exact and Tolerance write only measured values, copied as the
    original text (no float round-trip).

Safety
  - Original files are opened read-only ('rb') and never changed.
  - Output always goes to a NEW file (exclusive create, never overwrite)
    in a folder separate from every source file.

Built-in verification (after writing)
  - The output file and every source file are re-read from disk; every
    copied (non-interpolated) value must be text-identical to its source
    cell.
  - Optional key check: the key difference is recomputed from the source
    text and must equal the written difference and lie within tolerance.
  - A short report (matched, unmatched, outside tolerance, interpolated,
    verification result) is saved next to the output.

Self-contained by design: PICA programs never import from each other.
The comment-line / header / encoding detection is copied from
PlotterUtil_GUI.py.
"""

# Imports (each one justified):
import bisect                     # nearest-key search in sorted keys
import csv                        # quoted CSV cells in and out
import os                         # paths, fsync
import unicodedata                # ASCII-safe output headers
from datetime import datetime     # output file name and report time stamp
from decimal import Decimal, InvalidOperation  # exact key differences from the text
import tkinter as tk              # GUI (the merge logic below runs without a window)
from tkinter import ttk, filedialog, scrolledtext

PROGRAM_VERSION = "1.0"

MODE_EXACT = "exact"
MODE_TOLERANCE = "tolerance"
MODE_INTERP = "interpolation"
MODES = (MODE_EXACT, MODE_TOLERANCE, MODE_INTERP)

INTERP_METHOD = ("linear between the two neighbouring measured points "
                 "(by key value), only inside the measured key range; "
                 "no extrapolation")


# ======================================================================
# File reading (pure, no Tk) - logic copied from PlotterUtil_GUI.py
# ======================================================================
def sniff_encoding_bytes(head):
    """Pick the text encoding from the byte-order mark, if any.

    Excel 'CSV UTF-8' prepends a UTF-8 BOM and 'Unicode Text' writes
    UTF-16. Without a BOM the file is UTF-8 unless it fails to decode;
    Windows-native exports are cp1252.
    """
    head = head[:65536]
    if head.startswith(b'\xef\xbb\xbf'):
        return 'utf-8-sig'
    if head.startswith((b'\xff\xfe', b'\xfe\xff')):
        return 'utf-16'
    try:
        head.decode('utf-8')
    except UnicodeDecodeError as e:
        if e.start < len(head) - 3:  # not just a character cut at the edge
            return 'cp1252'
    return 'utf-8'


def detect_delimiter(line):
    """Infer delimiter from a header/data line. None means whitespace."""
    if '\t' in line:
        return '\t'
    if ',' in line:
        return ','
    if ';' in line:
        return ';'
    return None


def tokenize(s, delim):
    """Delimited lines keep empty cells (csv rules, so quoted cells work);
    whitespace lines cannot carry empties."""
    if delim:
        return [t.strip() for t in next(csv.reader([s], delimiter=delim))]
    return [t for t in s.split() if t]


def _is_num(tok):
    if tok == "":
        return True  # empty cell = missing value
    try:
        float(tok)
        return True
    except ValueError:
        return False


def _is_comment(s):
    return s.lstrip('"').startswith('#')


def dedupe_headers(headers):
    """True duplicates get _2, _3 suffixes."""
    seen, out = {}, []
    for h in headers:
        if h in seen:
            seen[h] += 1
            out.append(f"{h}_{seen[h]}")
        else:
            seen[h] = 1
            out.append(h)
    return out


def find_header_row(lines, comment_lines=None):
    """Returns (header_index, delimiter, headers, comment_lines).

    `lines` are stripped text lines. Same rules as PlotterUtil: locate the
    first fully numeric data row, then walk back to the nearest preceding
    non-comment line with a matching column count; that is the header.
    Passing comment_lines overrides the detection.
    """
    lines = lines[:501]  # header must appear near the top
    if comment_lines is not None:
        if comment_lines >= len(lines) or not lines[comment_lines]:
            raise ValueError(f"line {comment_lines + 1} is empty or past the end of the file")
        header = lines[comment_lines]
        if _is_comment(header):
            header = header.lstrip('"').lstrip('#').rstrip('"').strip()
        delim = detect_delimiter(header)
        tokens = tokenize(header, delim)
        if len(tokens) >= 2 and all(_is_num(t) for t in tokens):
            return comment_lines - 1, delim, [f"Col{k + 1}" for k in range(len(tokens))], comment_lines
        body = [s for s in lines[comment_lines + 1:] if s and not _is_comment(s)]
        row = body[0] if body else header
        for s in body:
            s_tokens = tokenize(s, detect_delimiter(s))
            if len(s_tokens) >= 2 and all(_is_num(t) for t in s_tokens):
                row = s
                break
        delim = detect_delimiter(row)
        tokens = tokenize(header, delim)
        row_tokens = tokenize(row, delim)
        n_row = len(row_tokens)
        while n_row > 0 and row_tokens[n_row - 1] == "":
            n_row -= 1
        if len(tokens) < 2 or (row is not header and len(tokens) not in (len(row_tokens), n_row)):
            raise ValueError(f"line {comment_lines + 1} has {len(tokens)} column name(s) "
                             f"but the data has {n_row} columns")
        return comment_lines, delim, dedupe_headers(tokens), comment_lines

    for i, s in enumerate(lines):
        if not s or _is_comment(s):
            continue
        delim = detect_delimiter(s)
        tokens = tokenize(s, delim)
        if len(tokens) < 2 or not all(_is_num(t) for t in tokens):
            continue
        for j in range(i - 1, -1, -1):
            prev = lines[j]
            if not prev or _is_comment(prev):
                continue
            prev_tokens = tokenize(prev, delim)
            n_row = len(tokens)
            while n_row > 0 and tokens[n_row - 1] == "":
                n_row -= 1
            if len(prev_tokens) in (len(tokens), n_row) and not all(_is_num(t) for t in prev_tokens):
                return j, delim, dedupe_headers(prev_tokens), j
            break
        return i - 1, delim, [f"Col{k + 1}" for k in range(len(tokens))], i

    for i, s in enumerate(lines):
        if not s or _is_comment(s):
            continue
        delim = detect_delimiter(s)
        tokens = tokenize(s, delim)
        if len(tokens) >= 2:
            return i, delim, dedupe_headers(tokens), i
    raise ValueError("No valid data header row found.")


def read_table(path, comment_lines=None):
    """Read a data file STRICTLY read-only ('rb'). Cells stay as text.

    Returns a dict: path, name, encoding, delimiter, comment_lines,
    headers, rows (lists of stripped text cells, padded to the header
    width), line_numbers (1-based line of each row in the file).
    """
    with open(path, 'rb') as f:
        raw = f.read()
    encoding = sniff_encoding_bytes(raw)
    text = raw.decode(encoding, errors='replace')
    lines = [ln.strip() for ln in text.splitlines()]
    header_idx, delim, headers, n_comments = find_header_row(lines, comment_lines)
    width = len(headers)
    rows, line_numbers = [], []
    for k in range(header_idx + 1, len(lines)):
        s = lines[k]
        if not s or _is_comment(s):
            continue
        cells = tokenize(s, delim)
        if len(cells) < width:
            cells = cells + [""] * (width - len(cells))
        rows.append(cells[:width])
        line_numbers.append(k + 1)
    return {"path": os.path.abspath(path), "name": os.path.basename(path),
            "encoding": encoding, "delimiter": delim,
            "comment_lines": n_comments, "headers": headers,
            "rows": rows, "line_numbers": line_numbers}


# ======================================================================
# Merge logic (pure, no Tk)
# ======================================================================
def parse_key(text):
    """Exact Decimal from the cell text, or None if not a finite number."""
    try:
        d = Decimal(text.strip())
    except (InvalidOperation, AttributeError, ValueError):
        return None
    return d if d.is_finite() else None


def parse_tolerance(text):
    """Tolerance text -> non-negative Decimal; raises ValueError."""
    d = parse_key(str(text))
    if d is None or d < 0:
        raise ValueError("The tolerance must be a number of 0 or more.")
    return d


def ascii_label(text):
    """ASCII-safe header text (lab PCs are cp1252; see PICA data-file rule)."""
    repl = {"\u00b5": "u", "\u03bc": "u", "\u03a9": "Ohm", "\u2126": "Ohm",
            "\u00b0": "deg", "\u2192": "->", "\u2014": "-", "\u2013": "-",
            "\u0394": "d", "\u03b4": "d", "\u00b1": "+/-", "\u00b2": "2"}
    out = "".join(repl.get(ch, ch) for ch in str(text))
    out = unicodedata.normalize("NFKD", out).encode("ascii", "ignore").decode("ascii")
    return out


def file_tag(name, taken):
    """Short ASCII column prefix from a file name, unique within `taken`."""
    stem = os.path.splitext(os.path.basename(name))[0]
    tag = "".join(c if (c.isalnum() or c in "-_") else "_" for c in ascii_label(stem))
    tag = tag.strip("_")[:24] or "file"
    base, n = tag, 2
    while tag in taken:
        tag = f"{base}_{n}"
        n += 1
    taken.add(tag)
    return tag


def _fmt_decimal(d):
    """Plain text for a Decimal difference (no exponent for normal sizes)."""
    if d == 0:
        return "0"
    s = format(d, 'f')
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return s


def _fmt_float(v):
    return format(v, '.12g')


def _to_float(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float('inf'), float('-inf')) else None


class _KeyIndex:
    """Sorted numeric keys of one secondary file (plus text keys for Exact)."""

    def __init__(self, table, key_col):
        self.bad_keys = 0
        self.duplicates = 0
        entries = []
        self.exact = {}
        self.text = {}
        for r, row in enumerate(table["rows"]):
            txt = row[key_col]
            d = parse_key(txt)
            if d is None:
                if txt and txt not in self.text:
                    self.text[txt] = r
                self.bad_keys += 1
                continue
            if d in self.exact:
                self.duplicates += 1
            else:
                self.exact[d] = r
            entries.append((float(d), r, d))
        entries.sort(key=lambda e: (e[0], e[1]))
        self.floats = [e[0] for e in entries]
        self.rows = [e[1] for e in entries]
        self.decs = [e[2] for e in entries]

    def first_of(self, pos):
        """First entry with the same float key as entry `pos` (earliest row)."""
        return bisect.bisect_left(self.floats, self.floats[pos])


def stitch(base, base_key, base_cols, others, mode=MODE_EXACT,
           tolerance=None, max_gap=None):
    """Merge `others` onto the rows of `base`.

    base      table from read_table (its rows become the output rows)
    base_key  header name of the key column in base
    base_cols header names of base columns to keep (the key is always kept,
              first)
    others    list of {"table": table, "key": header, "cols": [headers]}
    mode      MODE_EXACT / MODE_TOLERANCE / MODE_INTERP
    tolerance Decimal or text (Tolerance mode)
    max_gap   optional Decimal/text: never interpolate across a wider gap

    Returns a result dict with output headers, rows (text), provenance and
    per-file statistics. Nothing is written.
    """
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}")
    tol = parse_tolerance(tolerance) if mode == MODE_TOLERANCE else None
    gap = None
    if mode == MODE_INTERP and max_gap not in (None, ""):
        gap = parse_tolerance(max_gap)
    bh = base["headers"]
    if base_key not in bh:
        raise ValueError(f"Key column {base_key!r} is not in {base['name']}")
    bk = bh.index(base_key)
    keep = [bk] + [bh.index(c) for c in base_cols if c in bh and c != base_key]

    taken = set()
    out_headers = [ascii_label(bh[j]) for j in keep]
    specs = []
    for o in others:
        t = o["table"]
        th = t["headers"]
        if o["key"] not in th:
            raise ValueError(f"Key column {o['key']!r} is not in {t['name']}")
        tag = file_tag(t["name"], taken)
        cols = [th.index(c) for c in o["cols"] if c in th]
        spec = {"table": t, "tag": tag, "key": th.index(o["key"]), "cols": cols,
                "index": _KeyIndex(t, th.index(o["key"])),
                "stats": {"matched": 0, "interpolated": 0, "outside_tolerance": 0,
                          "unmatched": 0, "bad_main_key": 0, "out_of_range": 0,
                          "gap_too_wide": 0}}
        spec["col_start"] = len(out_headers)
        out_headers += [ascii_label(f"{tag}_{th[c]}") for c in cols]
        spec["flag_col"] = len(out_headers)
        out_headers.append(f"{tag}_stitched")
        if mode == MODE_TOLERANCE:
            spec["diff_col"] = len(out_headers)
            out_headers.append(f"{tag}_key_diff")
        if mode == MODE_INTERP:
            spec["interp_col"] = len(out_headers)
            out_headers.append(f"{tag}_interpolated")
        specs.append(spec)

    rows, prov = [], []
    fully = 0
    for r, brow in enumerate(base["rows"]):
        out = [brow[j] for j in keep]
        ktxt = brow[bk]
        kdec = parse_key(ktxt)
        row_prov = []
        all_ok = True
        for s in specs:
            p, values, extra = _match_one(s, ktxt, kdec, mode, tol, gap)
            row_prov.append(p)
            if p is None:
                all_ok = False
            out += values
            out.append("yes" if p is not None else "no")
            if mode == MODE_TOLERANCE:
                out.append(extra)
            if mode == MODE_INTERP:
                out.append("yes" if (p is not None and p[0] == "i") else "no")
        if all_ok:
            fully += 1
        rows.append(out)
        prov.append(row_prov)

    return {"mode": mode, "tolerance": tol, "max_gap": gap,
            "base": base, "base_keep": keep, "base_key": bk,
            "headers": out_headers, "rows": rows, "provenance": prov,
            "files": specs, "fully_matched": fully,
            "total_rows": len(base["rows"])}


def _match_one(s, ktxt, kdec, mode, tol, gap):
    """One main-file key against one secondary file.

    Returns (provenance, value texts, key-diff text). Provenance is
    ("m", src_row, diff) for a measured copy, ("i", lo_row, hi_row) for an
    interpolation, or None (cells left empty)."""
    t, idx, st = s["table"], s["index"], s["stats"]
    empty = [""] * len(s["cols"])
    if kdec is None:
        if mode == MODE_EXACT and ktxt and ktxt in idx.text:
            src = idx.text[ktxt]
            st["matched"] += 1
            return ("m", src, Decimal(0)), [t["rows"][src][c] for c in s["cols"]], "0"
        st["unmatched"] += 1
        st["bad_main_key"] += 1
        return None, empty, ""

    if mode == MODE_EXACT or mode == MODE_INTERP:
        src = idx.exact.get(kdec)
        if src is not None:
            st["matched"] += 1
            return ("m", src, Decimal(0)), [t["rows"][src][c] for c in s["cols"]], "0"
        if mode == MODE_EXACT:
            st["unmatched"] += 1
            return None, empty, ""
        return _interpolate(s, kdec, gap)

    # Tolerance: nearest measured key, exact distance from the text.
    n = len(idx.floats)
    if n == 0:
        st["unmatched"] += 1
        return None, empty, ""
    x = float(kdec)
    pos = bisect.bisect_left(idx.floats, x)
    cands = []
    if pos > 0:
        cands.append(idx.first_of(pos - 1))
    if pos < n:
        cands.append(pos)
    best = None
    for c in cands:
        d = idx.decs[c] - kdec
        if best is None or abs(d) < abs(best[1]):
            best = (c, d)
    c, d = best
    if abs(d) > tol:
        st["outside_tolerance"] += 1
        return None, empty, ""
    src = idx.rows[c]
    st["matched"] += 1
    return ("m", src, d), [t["rows"][src][col] for col in s["cols"]], _fmt_decimal(d)


def _interpolate(s, kdec, gap):
    t, idx, st = s["table"], s["index"], s["stats"]
    empty = [""] * len(s["cols"])
    n = len(idx.floats)
    x = float(kdec)
    pos = bisect.bisect_left(idx.floats, x)
    if n == 0 or pos == 0 or pos >= n or not (idx.decs[pos - 1] < kdec < idx.decs[pos]):
        st["unmatched"] += 1
        st["out_of_range"] += 1
        return None, empty, ""
    lo, hi = pos - 1, pos
    if gap is not None and (idx.decs[hi] - idx.decs[lo]) > gap:
        st["unmatched"] += 1
        st["gap_too_wide"] += 1
        return None, empty, ""
    x_lo, x_hi = float(idx.decs[lo]), float(idx.decs[hi])
    frac = (x - x_lo) / (x_hi - x_lo)
    r_lo, r_hi = idx.rows[lo], idx.rows[hi]
    values = []
    for c in s["cols"]:
        y0 = _to_float(t["rows"][r_lo][c])
        y1 = _to_float(t["rows"][r_hi][c])
        values.append("" if (y0 is None or y1 is None) else _fmt_float(y0 + (y1 - y0) * frac))
    if s["cols"] and not any(values):
        st["unmatched"] += 1
        return None, empty, ""
    st["interpolated"] += 1
    return ("i", r_lo, r_hi), values, ""


def headline(result):
    """'1,204 of 1,250 rows matched' (a row counts when every file matched)."""
    return f"{result['fully_matched']:,} of {result['total_rows']:,} rows matched"


def describe_mode(result):
    m = result["mode"]
    if m == MODE_EXACT:
        return "Exact: rows join only when the key values are equal"
    if m == MODE_TOLERANCE:
        return (f"Tolerance: nearest key within +/- {_fmt_decimal(result['tolerance'])} "
                "(key-column units); rows outside are left empty")
    gap = result.get("max_gap")
    g = f"; not across gaps wider than {_fmt_decimal(gap)}" if gap is not None else ""
    return f"Interpolation (opt-in): {INTERP_METHOD}{g}"


# ======================================================================
# Writing, verification and report (pure, no Tk)
# ======================================================================
def _same_dir(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def default_output_dir(result):
    return os.path.join(os.path.dirname(result["base"]["path"]), "Stitched")


def _header_comments(result):
    lines = [f"# PICA Data Stitching v{PROGRAM_VERSION} - written {datetime.now():%Y-%m-%d %H:%M:%S}",
             f"# Mode: {describe_mode(result)}",
             f"# Main file (read-only): {result['base']['path']}",
             f"# Main key column: {result['base']['headers'][result['base_key']]}"]
    for s in result["files"]:
        t = s["table"]
        lines.append(f"# File [{s['tag']}] (read-only): {t['path']}  key column: "
                     f"{t['headers'][s['key']]}")
    lines.append("# Empty cells = no match (never filled in).")
    if result["mode"] == MODE_INTERP:
        lines.append("# <file>_interpolated = yes marks values that were interpolated, not measured.")
    if result["mode"] == MODE_TOLERANCE:
        lines.append("# <file>_key_diff = matched key minus main key.")
    return [ascii_label(x) for x in lines]


def write_stitched(result, out_dir=None, stem=None):
    """Write the merged table to a NEW csv file in out_dir; returns
    (path, comment_line_count). Refuses a folder that holds a source file
    and never overwrites (exclusive create)."""
    out_dir = out_dir or default_output_dir(result)
    sources = [result["base"]["path"]] + [s["table"]["path"] for s in result["files"]]
    for p in sources:
        if _same_dir(out_dir, os.path.dirname(p)):
            raise ValueError("The output folder must be separate from the source files' folder.")
    os.makedirs(out_dir, exist_ok=True)
    stem = stem or (os.path.splitext(result["base"]["name"])[0] + "_stitched_"
                    + datetime.now().strftime("%Y%m%d_%H%M%S"))
    stem = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in ascii_label(stem))
    path = os.path.join(out_dir, stem + ".csv")
    n = 2
    while os.path.exists(path) or os.path.exists(path[:-4] + "_report.txt"):
        path = os.path.join(out_dir, f"{stem}_{n}.csv")
        n += 1
    comments = _header_comments(result)
    with open(path, "x", encoding="utf-8", newline="") as fh:
        for c in comments:
            fh.write(c + "\n")
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(result["headers"])
        w.writerows(result["rows"])
        fh.flush()
        os.fsync(fh.fileno())
    return path, len(comments)


def verify_output(out_path, result, comment_lines, check_key=True):
    """Re-read the written file and every source from disk and check them.

    - every copied (main-file and measured) value is text-identical to
      its source cell;
    - unmatched cells are empty; flags agree with the provenance;
    - interpolated rows really lie strictly between their two source keys;
    - with check_key: the key difference recomputed from the source text
      equals the written one and lies within the tolerance (0 for Exact).
    Returns a dict with counts and a list of problem strings.
    """
    out = read_table(out_path, comment_lines=comment_lines)
    problems = []
    checked = key_checked = 0
    base = read_table(result["base"]["path"], comment_lines=result["base"]["comment_lines"])
    srcs = [read_table(s["table"]["path"], comment_lines=s["table"]["comment_lines"])
            for s in result["files"]]
    if out["headers"] != result["headers"]:
        problems.append("Output header row differs from the preview.")
    if len(out["rows"]) != len(base["rows"]):
        problems.append(f"Output has {len(out['rows'])} rows, main file has {len(base['rows'])}.")
    mode = result["mode"]
    for r, orow in enumerate(out["rows"][:len(base["rows"])]):
        brow = base["rows"][r]
        for j, bc in enumerate(result["base_keep"]):
            checked += 1
            if orow[j] != brow[bc]:
                problems.append(f"Row {r + 1}: main column {base['headers'][bc]!r} is "
                                f"{orow[j]!r}, source has {brow[bc]!r}")
        for s, src, p in zip(result["files"], srcs, result["provenance"][r]):
            cs, ncol = s["col_start"], len(s["cols"])
            vals = orow[cs:cs + ncol]
            flag = orow[s["flag_col"]]
            if p is None:
                if any(vals):
                    problems.append(f"Row {r + 1} [{s['tag']}]: unmatched row has values")
                if flag != "no":
                    problems.append(f"Row {r + 1} [{s['tag']}]: stitched flag is {flag!r}, expected 'no'")
                continue
            if flag != "yes":
                problems.append(f"Row {r + 1} [{s['tag']}]: stitched flag is {flag!r}, expected 'yes'")
            if p[0] == "m":
                srow = src["rows"][p[1]]
                for v, c in zip(vals, s["cols"]):
                    checked += 1
                    if v != srow[c]:
                        problems.append(f"Row {r + 1} [{s['tag']}]: {src['headers'][c]!r} is "
                                        f"{v!r}, source line {src['line_numbers'][p[1]]} has {srow[c]!r}")
                if mode == MODE_INTERP and orow[s["interp_col"]] != "no":
                    problems.append(f"Row {r + 1} [{s['tag']}]: measured value flagged as interpolated")
                if check_key:
                    key_checked += 1
                    bk_txt, sk_txt = brow[result["base_key"]], srow[s["key"]]
                    bkd, skd = parse_key(bk_txt), parse_key(sk_txt)
                    if bkd is None or skd is None:
                        if bk_txt != sk_txt:
                            problems.append(f"Row {r + 1} [{s['tag']}]: key {sk_txt!r} != {bk_txt!r}")
                        continue
                    d = skd - bkd
                    limit = result["tolerance"] if mode == MODE_TOLERANCE else Decimal(0)
                    if abs(d) > limit:
                        problems.append(f"Row {r + 1} [{s['tag']}]: key difference {_fmt_decimal(d)} "
                                        f"exceeds {_fmt_decimal(limit)}")
                    if mode == MODE_TOLERANCE and parse_key(orow[s["diff_col"]]) != d:
                        problems.append(f"Row {r + 1} [{s['tag']}]: written key_diff "
                                        f"{orow[s['diff_col']]!r} != recomputed {_fmt_decimal(d)}")
            else:
                if orow[s["interp_col"]] != "yes":
                    problems.append(f"Row {r + 1} [{s['tag']}]: interpolated value not flagged")
                k = parse_key(brow[result["base_key"]])
                lo = parse_key(src["rows"][p[1]][s["key"]])
                hi = parse_key(src["rows"][p[2]][s["key"]])
                if None in (k, lo, hi) or not (lo < k < hi):
                    problems.append(f"Row {r + 1} [{s['tag']}]: interpolation is not inside "
                                    "its two measured neighbours (extrapolation)")
    return {"values_checked": checked, "keys_checked": key_checked,
            "key_check": bool(check_key), "problems": problems,
            "ok": not problems}


def build_report(result, out_path, verification):
    lines = [f"PICA Data Stitching v{PROGRAM_VERSION} - report",
             f"Written: {datetime.now():%Y-%m-%d %H:%M:%S}",
             f"Output: {out_path}",
             f"Mode: {describe_mode(result)}",
             "",
             f"Headline: {headline(result)} (a row counts when every file matched)",
             f"Main file (read-only, unchanged): {result['base']['path']}",
             f"  key column: {result['base']['headers'][result['base_key']]}, "
             f"rows: {result['total_rows']}"]
    for s in result["files"]:
        st, t = s["stats"], s["table"]
        lines += [f"File [{s['tag']}] (read-only, unchanged): {t['path']}",
                  f"  key column: {t['headers'][s['key']]}, rows: {len(t['rows'])}, "
                  f"duplicate keys: {s['index'].duplicates}, non-numeric keys: {s['index'].bad_keys}",
                  f"  matched (measured values copied): {st['matched']}",
                  f"  unmatched (left empty): {st['unmatched']}"
                  + (f"  [main key not a number: {st['bad_main_key']}]" if st['bad_main_key'] else "")
                  + (f"  [outside measured range: {st['out_of_range']}]" if st['out_of_range'] else "")
                  + (f"  [gap too wide: {st['gap_too_wide']}]" if st['gap_too_wide'] else ""),
                  f"  outside tolerance (left empty): {st['outside_tolerance']}",
                  f"  interpolated (flagged): {st['interpolated']}"]
    if result["mode"] == MODE_INTERP:
        lines.append(f"Interpolation method: {INTERP_METHOD}")
    lines += ["",
              "Verification (output and sources re-read from disk):",
              f"  copied values checked text-identical: {verification['values_checked']}",
              f"  key check: " + (f"{verification['keys_checked']} keys checked"
                                  if verification["key_check"] else "off"),
              f"  result: {'PASSED' if verification['ok'] else 'FAILED'}"
              f" ({len(verification['problems'])} problem(s))"]
    for p in verification["problems"][:50]:
        lines.append(f"    - {p}")
    if len(verification["problems"]) > 50:
        lines.append(f"    ... and {len(verification['problems']) - 50} more")
    return [ascii_label(x) for x in lines]


def save_stitched(result, out_dir=None, check_key=True, stem=None):
    """Write output, verify it, save the report next to it.
    Returns (out_path, report_path, verification)."""
    out_path, ncom = write_stitched(result, out_dir, stem)
    ver = verify_output(out_path, result, ncom, check_key)
    report_path = out_path[:-4] + "_report.txt"
    with open(report_path, "x", encoding="utf-8") as fh:
        fh.write("\n".join(build_report(result, out_path, ver)) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return out_path, report_path, ver


# ======================================================================
# GUI
# ======================================================================
class DataStitchingGUI:
    CLR_BG = "#B8A392"
    CLR_HEADER = "#E5DCD3"
    CLR_FG = "#2C2825"
    CLR_FRAME_BG = "#E5DCD3"
    CLR_INPUT_BG = "#F4EFEA"
    CLR_ACCENT_RED = "#BA6B5E"
    CLR_ACCENT_GOLD = "#B68B6E"
    CLR_EMPTY_ROW = "#F2D6D0"
    CLR_INTERP_ROW = "#F3E6C8"
    FONT_BASE = ("Segoe UI", 11)
    FONT_TITLE = ("Segoe UI", 13, "bold")
    PREVIEW_ROWS = 300

    def __init__(self, root):
        self.root = root
        self.root.title(f"PICA Data Stitching v{PROGRAM_VERSION} - merge columns on a common key")
        self.root.geometry("1450x880")
        self.root.minsize(1100, 700)
        self.root.configure(bg=self.CLR_BG)
        self.files = []          # [{"table", "key", "cols", "override"}]
        self.sel = None          # index of the file being edited
        self.result = None
        self._job = None         # pending debounced recompute (after id)
        self._loading = False
        self.setup_styles()
        self.create_widgets()
        self.log(f"Data Stitching v{PROGRAM_VERSION} (experimental). Add the main file "
                 "first: its rows become the output rows. Originals are opened "
                 "read-only and never changed.")

    # ------------------------------------------------------------- style
    def setup_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=self.CLR_BG, foreground=self.CLR_FG, font=self.FONT_BASE)
        style.configure("TFrame", background=self.CLR_FRAME_BG)
        style.configure("Outer.TFrame", background=self.CLR_BG)
        style.configure("TLabel", background=self.CLR_FRAME_BG, foreground=self.CLR_FG)
        style.configure("Header.TLabel", background=self.CLR_HEADER)
        style.configure("Big.TLabel", background=self.CLR_FRAME_BG,
                        foreground=self.CLR_ACCENT_RED, font=("Segoe UI", 19, "bold"))
        style.configure("Hint.TLabel", background=self.CLR_FRAME_BG,
                        foreground="#6B655F", font=("Segoe UI", 9))
        style.configure("TEntry", fieldbackground=self.CLR_INPUT_BG,
                        foreground=self.CLR_FG, insertcolor=self.CLR_FG)
        style.configure("TButton", font=self.FONT_BASE, padding=(8, 5),
                        foreground=self.CLR_ACCENT_GOLD, background=self.CLR_HEADER)
        style.map("TButton",
                  background=[("active", self.CLR_ACCENT_GOLD), ("hover", self.CLR_ACCENT_GOLD)],
                  foreground=[("active", self.CLR_BG), ("hover", self.CLR_BG)])
        for w in ("TCheckbutton", "TRadiobutton"):
            style.configure(w, background=self.CLR_FRAME_BG, foreground=self.CLR_FG)
            style.map(w, background=[("active", self.CLR_FRAME_BG)])
        style.configure("Section.TCheckbutton", background=self.CLR_FRAME_BG,
                        font=("Segoe UI", 12, "bold"))
        style.configure("TLabelframe", background=self.CLR_FRAME_BG, bordercolor=self.CLR_ACCENT_RED)
        style.configure("TLabelframe.Label", background=self.CLR_FRAME_BG,
                        foreground=self.CLR_FG, font=self.FONT_TITLE)
        style.configure("Treeview", background=self.CLR_INPUT_BG, fieldbackground=self.CLR_INPUT_BG,
                        foreground=self.CLR_FG, font=("Consolas", 9), rowheight=20)
        style.configure("Treeview.Heading", background=self.CLR_HEADER,
                        foreground=self.CLR_FG, font=("Segoe UI", 9, "bold"))

    # ----------------------------------------------------------- widgets
    def _sentence(self, parent, parts, pady=2, padx=12):
        row = ttk.Frame(parent)
        row.pack(fill="x", padx=padx, pady=pady, anchor="w")
        for p in parts:
            if isinstance(p, str):
                ttk.Label(row, text=p).pack(side="left")
            else:
                var, width = p
                ttk.Entry(row, textvariable=var, width=width, justify="center").pack(side="left", padx=3)
        return row

    def create_widgets(self):
        header = tk.Frame(self.root, bg=self.CLR_HEADER)
        header.pack(side="top", fill="x", padx=1, pady=1)
        ttk.Label(header, text="PICA Data Stitching", style="Header.TLabel",
                  font=("Segoe UI", 15, "bold"), foreground=self.CLR_ACCENT_GOLD
                  ).pack(side="left", padx=20, pady=10)
        ttk.Label(header, text="merge columns from several files on a common key - originals untouched",
                  style="Header.TLabel", font=("Segoe UI", 12, "italic")).pack(side="left", padx=15)
        pane = ttk.PanedWindow(self.root, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=10, pady=10)
        pane.add(self._left_panel(pane), weight=1)
        pane.add(self._right_panel(pane), weight=3)

    def _left_panel(self, parent):
        panel = ttk.Frame(parent, width=480, style="Outer.TFrame")

        lf = ttk.LabelFrame(panel, text="1 \u00b7  Files (opened read-only)")
        lf.pack(fill="x", pady=4)
        row = ttk.Frame(lf); row.pack(fill="x", padx=10, pady=(8, 2))
        ttk.Button(row, text="Add file\u2026", command=self._add_files).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Remove", command=self._remove_file).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Make main", command=self._make_main).pack(side="left")
        self.file_list = tk.Listbox(lf, height=5, exportselection=False, bg=self.CLR_INPUT_BG,
                                    fg=self.CLR_FG, font=("Segoe UI", 10), activestyle="none",
                                    selectbackground=self.CLR_ACCENT_GOLD)
        self.file_list.pack(fill="x", padx=12, pady=4)
        self.file_list.bind("<<ListboxSelect>>", self._on_file_select)
        ttk.Label(lf, text="The first file is the main file: its rows become the output rows.",
                  style="Hint.TLabel").pack(anchor="w", padx=12, pady=(0, 6))

        cf = ttk.LabelFrame(panel, text="2 \u00b7  Columns of the selected file")
        cf.pack(fill="x", pady=4)
        krow = ttk.Frame(cf); krow.pack(fill="x", padx=12, pady=(6, 2))
        ttk.Label(krow, text="Match rows on the column").pack(side="left")
        self.key_cb = ttk.Combobox(krow, state="readonly", width=24)
        self.key_cb.pack(side="left", padx=6)
        self.key_cb.bind("<<ComboboxSelected>>", self._on_key_change)
        ttk.Label(cf, text="and bring in these columns (click to toggle):").pack(anchor="w", padx=12)
        self.col_list = tk.Listbox(cf, height=7, selectmode="multiple", exportselection=False,
                                   bg=self.CLR_INPUT_BG, fg=self.CLR_FG, font=("Segoe UI", 10),
                                   selectbackground=self.CLR_ACCENT_GOLD, activestyle="none")
        self.col_list.pack(fill="x", padx=12, pady=4)
        self.col_list.bind("<<ListboxSelect>>", self._on_cols_change)
        self.file_info_var = tk.StringVar(value="")
        ttk.Label(cf, textvariable=self.file_info_var, style="Hint.TLabel",
                  wraplength=440).pack(anchor="w", padx=12, pady=(0, 6))

        mf = ttk.LabelFrame(panel, text="3 \u00b7  How rows are joined")
        mf.pack(fill="x", pady=4)
        self.mode_var = tk.StringVar(value=MODE_EXACT)
        self.tol_var = tk.StringVar(value="0.05")
        ttk.Radiobutton(mf, text="only when the key values are exactly equal",
                        variable=self.mode_var, value=MODE_EXACT,
                        command=self._schedule).pack(anchor="w", padx=12, pady=(6, 0))
        trow = ttk.Frame(mf); trow.pack(fill="x", padx=12)
        ttk.Radiobutton(trow, text="to the nearest key within \u00b1", variable=self.mode_var,
                        value=MODE_TOLERANCE, command=self._schedule).pack(side="left")
        ttk.Entry(trow, textvariable=self.tol_var, width=8, justify="center").pack(side="left", padx=3)
        ttk.Label(trow, text="(key-column units)").pack(side="left")
        ttk.Radiobutton(mf, text="by interpolating between measured points (opt-in, values flagged)",
                        variable=self.mode_var, value=MODE_INTERP,
                        command=self._schedule).pack(anchor="w", padx=12, pady=(0, 2))
        self.tol_banner = tk.StringVar(value="")
        ttk.Label(mf, textvariable=self.tol_banner, style="Hint.TLabel",
                  wraplength=440).pack(anchor="w", padx=12, pady=(0, 6))

        self.adv_open = tk.BooleanVar(value=False)
        ttk.Checkbutton(panel, text="4 \u00b7  Advanced settings  (defaults are fine)",
                        variable=self.adv_open, style="Section.TCheckbutton",
                        command=self._toggle_advanced).pack(anchor="w", pady=(6, 0))
        self.adv = ttk.LabelFrame(panel, text="Advanced")
        self.keycheck_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.adv, text="after writing, also re-check every matched key against its source",
                        variable=self.keycheck_var).pack(anchor="w", padx=12, pady=(6, 2))
        self.gap_var = tk.StringVar(value="")
        self._sentence(self.adv, ["never interpolate across a gap wider than", (self.gap_var, 8),
                                  "(blank = no limit)"])
        self.comment_var = tk.StringVar(value="")
        crow = self._sentence(self.adv, ["selected file: comment lines at top", (self.comment_var, 5)])
        ttk.Button(crow, text="Apply", command=self._apply_comment_lines).pack(side="left", padx=3)
        ttk.Button(crow, text="Auto", command=self._auto_comment_lines).pack(side="left")
        self.outdir_var = tk.StringVar(value="")
        orow = self._sentence(self.adv, ["output folder", (self.outdir_var, 28)])
        ttk.Button(orow, text="\u2026", width=3, command=self._pick_outdir).pack(side="left")
        ttk.Label(self.adv, text="Blank = a 'Stitched' folder next to the main file. "
                  "It must not be a source file's folder.", style="Hint.TLabel",
                  wraplength=440).pack(anchor="w", padx=12, pady=(0, 6))
        for v in (self.tol_var, self.gap_var):
            v.trace_add("write", lambda *a: self._schedule())

        ans = ttk.LabelFrame(panel, text="Result")
        ans.pack(fill="x", pady=4)
        self.big_var = tk.StringVar(value="\u2026")
        ttk.Label(ans, textvariable=self.big_var, style="Big.TLabel").pack(fill="x", padx=14, pady=(8, 0))
        self.detail_var = tk.StringVar(value="Add two or more files to begin.")
        ttk.Label(ans, textvariable=self.detail_var, wraplength=440,
                  justify="left").pack(fill="x", padx=14, pady=(2, 6))
        ttk.Button(ans, text="Write stitched file  (NEW file, separate folder)",
                   command=self._save).pack(fill="x", padx=14, pady=(0, 10))
        self.adv_anchor = ans

        cons = ttk.LabelFrame(panel, text="Console")
        cons.pack(fill="both", expand=True, pady=4)
        self.console = scrolledtext.ScrolledText(
            cons, state="disabled", bg=self.CLR_HEADER, fg=self.CLR_FG,
            font=("Consolas", 9), wrap="word", borderwidth=0, height=4)
        self.console.pack(fill="both", expand=True, padx=5, pady=5)
        return panel

    def _right_panel(self, parent):
        panel = ttk.Frame(parent, style="Outer.TFrame")
        box = ttk.LabelFrame(panel, text=f"Preview (first {self.PREVIEW_ROWS} rows) - "
                                         "nothing is written until you press Write")
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, show="headings")
        ys = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        xs = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        xs.pack(side="bottom", fill="x")
        ys.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True, padx=5, pady=5)
        self.tree.tag_configure("empty", background=self.CLR_EMPTY_ROW)
        self.tree.tag_configure("interp", background=self.CLR_INTERP_ROW)
        ttk.Label(panel, text="Pink rows: at least one file did not match (cells left empty).  "
                  "Yellow rows: interpolated values (flagged).", style="Hint.TLabel"
                  ).pack(anchor="w", padx=6, pady=2)
        return panel

    def _toggle_advanced(self):
        if self.adv_open.get():
            self.adv.pack(fill="x", pady=2, before=self.adv_anchor)
        else:
            self.adv.pack_forget()

    # ------------------------------------------------------------- files
    def log(self, msg):
        self.console.config(state="normal")
        self.console.insert("end", f"[{datetime.now():%H:%M:%S}] {msg}\n")
        self.console.see("end")
        self.console.config(state="disabled")

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Add data files (opened read-only)",
            filetypes=[("Data files", "*.csv *.dat *.txt *.tsv"), ("All files", "*.*")])
        for p in paths:
            try:
                t = read_table(p)
            except (OSError, ValueError) as e:
                self.log(f"Cannot read '{os.path.basename(p)}': {e}")
                continue
            h = t["headers"]
            is_main = not self.files
            self.files.append({"table": t, "key": h[0], "override": None,
                               "cols": list(h) if is_main else list(h[1:])})
            self.log(f"Added '{t['name']}': {len(t['rows'])} rows, {len(h)} columns, "
                     f"{t['comment_lines']} comment line(s), {t['encoding']}.")
        self._refresh_file_list(len(self.files) - 1 if paths else self.sel)
        self._schedule()

    def _remove_file(self):
        if self.sel is None:
            return
        self.files.pop(self.sel)
        self._refresh_file_list(min(self.sel, len(self.files) - 1) if self.files else None)
        self._schedule()

    def _make_main(self):
        if not self.sel:
            return
        f = self.files.pop(self.sel)
        self.files.insert(0, f)
        self._refresh_file_list(0)
        self._schedule()

    def _refresh_file_list(self, select):
        self.file_list.delete(0, "end")
        for i, f in enumerate(self.files):
            role = "MAIN  " if i == 0 else f"+ {i}    "
            self.file_list.insert("end", f"{role}{f['table']['name']}  ({len(f['table']['rows'])} rows)")
        self.sel = select if (select is not None and 0 <= select < len(self.files)) else None
        if self.sel is not None:
            self.file_list.selection_set(self.sel)
        self._show_selected()

    def _on_file_select(self, _e=None):
        cur = self.file_list.curselection()
        self.sel = cur[0] if cur else None
        self._show_selected()

    def _show_selected(self):
        self._loading = True
        self.col_list.delete(0, "end")
        if self.sel is None:
            self.key_cb.configure(values=[])
            self.key_cb.set("")
            self.file_info_var.set("")
            self._loading = False
            return
        f = self.files[self.sel]
        t = f["table"]
        self.key_cb.configure(values=t["headers"])
        self.key_cb.set(f["key"])
        for i, h in enumerate(t["headers"]):
            self.col_list.insert("end", h)
            if h in f["cols"]:
                self.col_list.selection_set(i)
        delim = {None: "spaces/tabs", "\t": "tab", ",": "comma", ";": "semicolon"}[t["delimiter"]]
        src = "set by you" if f["override"] is not None else "detected"
        self.file_info_var.set(f"{t['name']}: {t['comment_lines']} comment line(s) ({src}), "
                               f"{delim}-separated, {t['encoding']}.")
        self.comment_var.set(str(t["comment_lines"]))
        self._loading = False

    def _on_key_change(self, _e=None):
        if self.sel is not None:
            self.files[self.sel]["key"] = self.key_cb.get()
            self._schedule()

    def _on_cols_change(self, _e=None):
        if self._loading or self.sel is None:
            return
        t = self.files[self.sel]["table"]
        self.files[self.sel]["cols"] = [t["headers"][i] for i in self.col_list.curselection()]
        self._schedule()

    def _reload_selected(self, override):
        f = self.files[self.sel]
        try:
            t = read_table(f["table"]["path"], comment_lines=override)
        except (OSError, ValueError) as e:
            self.log(f"Cannot re-read '{f['table']['name']}': {e}")
            return
        f.update(table=t, override=override)
        h = t["headers"]
        f["key"] = f["key"] if f["key"] in h else h[0]
        f["cols"] = [c for c in f["cols"] if c in h] or list(h)
        self._refresh_file_list(self.sel)
        self._schedule()

    def _apply_comment_lines(self):
        if self.sel is None:
            return
        try:
            n = int(self.comment_var.get())
        except ValueError:
            self.log("Comment lines must be a whole number.")
            return
        self._reload_selected(n)

    def _auto_comment_lines(self):
        if self.sel is not None:
            self._reload_selected(None)

    def _pick_outdir(self):
        d = filedialog.askdirectory(title="Output folder (not a source folder)")
        if d:
            self.outdir_var.set(d)

    # ----------------------------------------------------------- compute
    def _schedule(self, *_a):
        if self._job is not None:
            self.root.after_cancel(self._job)
        self._job = self.root.after(250, self._recompute)

    def _recompute(self):
        self._job = None
        self.result = None
        mode = self.mode_var.get()
        if mode == MODE_TOLERANCE:
            self.tol_banner.set(f"Rows join when the keys differ by at most \u00b1 {self.tol_var.get().strip()} "
                                "(nearest measured row). Rows outside are left empty.")
        elif mode == MODE_INTERP:
            self.tol_banner.set("Interpolation fills values linearly between the two neighbouring "
                                "measured points, only inside the measured range. Every value is flagged.")
        else:
            self.tol_banner.set("Only identical key values join. Other rows are left empty.")
        if len(self.files) < 2:
            self.big_var.set("\u2026")
            self.detail_var.set("Add two or more files to begin.")
            self._fill_preview(None)
            return
        main = self.files[0]
        try:
            res = stitch(main["table"], main["key"], main["cols"],
                         [{"table": f["table"], "key": f["key"], "cols": f["cols"]} for f in self.files[1:]],
                         mode=mode, tolerance=self.tol_var.get(), max_gap=self.gap_var.get().strip() or None)
        except ValueError as e:
            self.big_var.set("Check the settings")
            self.detail_var.set(str(e))
            self._fill_preview(None)
            return
        self.result = res
        self.big_var.set(headline(res))
        parts = []
        for s in res["files"]:
            st = s["stats"]
            p = f"{s['tag']}: {st['matched']:,} matched"
            if mode == MODE_TOLERANCE:
                p += f", {st['outside_tolerance']:,} outside tolerance"
            if mode == MODE_INTERP:
                p += f", {st['interpolated']:,} interpolated"
            p += f", {st['unmatched']:,} unmatched"
            parts.append(p)
        self.detail_var.set("\n".join(parts))
        self._fill_preview(res)

    def _fill_preview(self, res):
        self.tree.delete(*self.tree.get_children())
        if res is None:
            self.tree["columns"] = ()
            return
        cols = [f"c{i}" for i in range(len(res["headers"]))]
        self.tree["columns"] = cols
        for c, h in zip(cols, res["headers"]):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=max(80, min(220, 8 * len(h))), stretch=False, anchor="center")
        for row, prov in zip(res["rows"][:self.PREVIEW_ROWS], res["provenance"]):
            tag = ()
            if any(p is None for p in prov):
                tag = ("empty",)
            elif any(p[0] == "i" for p in prov):
                tag = ("interp",)
            self.tree.insert("", "end", values=row, tags=tag)

    def _save(self):
        if self._job is not None:
            self.root.after_cancel(self._job)
            self._recompute()
        if self.result is None:
            self.log("Nothing to write yet: add files and check the settings.")
            return
        try:
            out, rep, ver = save_stitched(self.result, self.outdir_var.get().strip() or None,
                                          check_key=self.keycheck_var.get())
        except (OSError, ValueError) as e:
            self.log(f"Not written: {e}")
            self.detail_var.set(f"Not written: {e}")
            return
        self.log(f"Written NEW file: {out}")
        self.log(f"Report: {rep}")
        if ver["ok"]:
            self.log(f"Verification PASSED: {ver['values_checked']:,} copied values identical to their source.")
            self.big_var.set(headline(self.result) + " - verified")
        else:
            self.log(f"Verification FAILED: {len(ver['problems'])} problem(s); see the report.")
            for p in ver["problems"][:10]:
                self.log("  " + p)
            self.big_var.set("Verification FAILED - see report")


def main():
    root = tk.Tk()
    DataStitchingGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
