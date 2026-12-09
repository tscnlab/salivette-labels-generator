"""Salivette label generation: parsing, checks and rendering.

Shared by the local script (python/QRcode_generator.py) and the web page
(app/, which runs this file in the browser with Pyodide), so both
always produce identical labels.

Each label holds a QR code and, below it, a short human-readable text,
centred on the label (viewed with the label's long side vertical):

    QR content    : <project>_<participant>_<session>_<sample:02d>   e.g. BinIntMel_254_A_01
    printed text  : <short> <participant><session><sample:02d>       e.g. BIM 254A01
                    (one line), or "<short> <participant>" above a larger
                    "<session><sample:02d>" (two lines)

Each PDF page has exactly the size of one label and is drawn in whole printer
dots (black and white, saved losslessly), so the printer does not rescale it.
The label width is measured across the roll (across the print head), the
height along the roll; when the width is the longer side, the page content is
turned by 90 degrees so that the QR code is at the label's left end.

The labels are saved either as one PDF per participant (all sessions) or
one PDF per participant and session; one label per page, ordered by session
and then by sample.
"""

import io
import json
import re
import zipfile
from dataclasses import dataclass
from functools import lru_cache

import qrcode
from PIL import Image, ImageDraw, ImageFont, features
from qrcode.exceptions import DataOverflowError

# ---------------------------------------------------------------------------
# QR code. The version is fixed (not fitted to the data) so that every
# project's QR code has the same number of squares ("modules").
# ---------------------------------------------------------------------------
SEPARATOR = "_"
QR_VERSION = 3  # 29 x 29 modules
QR_MODULES = 17 + 4 * QR_VERSION  # 29
QR_ERROR_CORRECTION = qrcode.constants.ERROR_CORRECT_H  # ~30 % of the code can be damaged
QR_SAFE_CHARACTERS = 24  # byte-mode capacity of version 3-H: any text this long always fits
QR_QUIET_MODULES = 2  # white space kept around the code, in modules

# ---------------------------------------------------------------------------
# Label layout (millimetres). The label size and printer resolution come from
# the settings; these are the fixed design rules.
# ---------------------------------------------------------------------------
TEXT_LAYOUTS = ("one_line", "two_lines")
PRINTER_DPI = (203, 300, 600)  # resolutions of Zebra desktop printers (ZD621: 203 or 300)
LABEL_MM_RANGE = (10.0, 104.0)  # ZD621 maximum print width is 104 mm
EDGE_MARGIN_MM = 1.0  # nothing is printed closer than this to the label edge
MIN_MODULE_MM = 0.25  # smaller QR squares are hard to print and scan
MIN_FONT_MM = 1.6  # font size (em); smaller text is hard to read on a tube
QR_TEXT_GAP_MM = 0.8  # space between the QR code and the text (at least the quiet zone)
LINE_GAP_MM = 0.6  # space between the two text lines
TWO_LINE_RATIO = 1.8  # second line (session + sample) font size / first line font size

# Sanity limits: values above these are almost certainly typing errors.
MAX_PARTICIPANTS = 1000
MAX_SAMPLE_NUMBER = 99  # printed with two digits

PDF_PER = ("participant", "session")  # one PDF per participant, or per participant and session

_CODE_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")  # project and short codes
_ID_PATTERN = re.compile(r"^[A-Za-z0-9]+$")  # participant IDs
_SESSION_PATTERN = re.compile(r"^[A-Za-z]+$")  # sessions: letters only, so they stand out from the digits
_LIST_SPLIT = re.compile(r"[,;\s]+")
_RANGE = re.compile(r"^([A-Za-z]*)(\d+)-([A-Za-z]*)(\d+)$")
_LETTER_RANGE = re.compile(r"^([A-Za-z])-([A-Za-z])$")
_NUMBER_RANGE = re.compile(r"^(\d+)-(\d+)$")


@dataclass(frozen=True)
class LabelSettings:
    """Everything that defines a set of labels."""

    project_code: str  # stored in the QR code, e.g. "BinIntMel"
    short_code: str  # printed next to the QR code, e.g. "BIM"
    participant_ids: tuple[str, ...]  # e.g. ("254", "255")
    sessions: tuple[str, ...]  # e.g. ("A", "B", "C", "D")
    samples: tuple[int, ...]  # e.g. (1, 2, ..., 11)
    pdf_per: str  # "participant" or "session", see PDF_PER
    label_width_mm: float  # across the roll (across the print head)
    label_height_mm: float  # along the roll
    printer_dpi: int  # printer resolution, dots per inch
    text_layout: str  # "one_line" or "two_lines", see TEXT_LAYOUTS


@dataclass(frozen=True)
class PdfFile:
    """One output PDF: the labels of one participant for the listed sessions."""

    name: str
    participant_id: str
    sessions: tuple[str, ...]


@dataclass(frozen=True)
class Issue:
    field: str  # form field the issue belongs to, or "general"
    level: str  # "error" blocks generation, "warning" does not
    message: str


# ---------------------------------------------------------------------------
# Label texts
# ---------------------------------------------------------------------------
def qr_text(settings: LabelSettings, participant_id: str, session: str, sample: int) -> str:
    return SEPARATOR.join([settings.project_code, participant_id, session, f"{sample:02d}"])


def printed_text(settings: LabelSettings, participant_id: str, session: str, sample: int) -> str:
    return f"{settings.short_code} {participant_id}{session}{sample:02d}"


def printed_lines(settings: LabelSettings, participant_id: str, session: str, sample: int) -> tuple[str, ...]:
    """The printed text as it is laid out on the label."""
    if settings.text_layout == "one_line":
        return (printed_text(settings, participant_id, session, sample),)
    if settings.text_layout == "two_lines":
        return (f"{settings.short_code} {participant_id}", f"{session}{sample:02d}")
    raise ValueError(f"text_layout must be one of {TEXT_LAYOUTS}, not {settings.text_layout!r}")


def pdf_filename(participant_id: str, sessions: tuple[str, ...]) -> str:
    # e.g. participant_254_A-B-C-D.pdf (per participant) or participant_254_A.pdf (per session)
    return f"participant_{participant_id}{SEPARATOR}{'-'.join(sessions)}.pdf"


def pdf_files(settings: LabelSettings) -> list[PdfFile]:
    """All PDFs to make, in order."""
    if settings.pdf_per == "participant":
        files = [PdfFile(pdf_filename(p, settings.sessions), p, settings.sessions) for p in settings.participant_ids]
    elif settings.pdf_per == "session":
        files = [
            PdfFile(pdf_filename(p, (s,)), p, (s,)) for p in settings.participant_ids for s in settings.sessions
        ]
    else:
        raise ValueError(f"pdf_per must be one of {PDF_PER}, not {settings.pdf_per!r}")
    assert len({f.name for f in files}) == len(files), "PDF file names must be unique"
    return files


def zip_filename(settings: LabelSettings) -> str:
    return f"{settings.project_code}_salivette_labels.zip"


# ---------------------------------------------------------------------------
# Parsing the form text
# ---------------------------------------------------------------------------
def _tokens(text: str) -> list[str]:
    # Allow spaces around range dashes ("254 - 298") before splitting on spaces.
    text = re.sub(r"\s*-\s*", "-", text.strip())
    return [t for t in _LIST_SPLIT.split(text) if t]


def _duplicates(values) -> list:
    seen, dup = set(), []
    for v in values:
        if v in seen and v not in dup:
            dup.append(v)
        seen.add(v)
    return dup


def parse_participants(text: str) -> tuple[list[str], list[str]]:
    """Parse e.g. "254-298, 301, P01-P05". Returns (ids, error messages).

    In a range, a leading zero on the first number sets the padding width
    ("001-010" gives 001, 002, ..., 010).
    """
    ids, errors = [], []
    for token in _tokens(text):
        m = _RANGE.match(token)
        if m:
            prefix, start, prefix_end, end = m.groups()
            if prefix_end not in ("", prefix):
                errors.append(f"In '{token}', both ends of the range must start with the same letters.")
                continue
            if int(start) > int(end):
                errors.append(f"The range '{token}' runs backwards.")
                continue
            if int(end) - int(start) + 1 > MAX_PARTICIPANTS:
                errors.append(f"The range '{token}' has more than {MAX_PARTICIPANTS} participants.")
                continue
            width = len(start) if start.startswith("0") and len(start) > 1 else 0
            ids.extend(f"{prefix}{i:0{width}d}" for i in range(int(start), int(end) + 1))
        elif _ID_PATTERN.match(token):
            ids.append(token)
        else:
            errors.append(f"'{token}' is not a valid participant ID: use only letters and digits.")
    return ids, errors


def parse_sessions(text: str) -> tuple[list[str], list[str]]:
    """Parse e.g. "A, B, C, D" or "A-D"."""
    sessions, errors = [], []
    for token in _tokens(text):
        m = _LETTER_RANGE.match(token)
        if m:
            a, b = m.groups()
            if a.isupper() != b.isupper() or a > b:
                errors.append(f"The range '{token}' is not valid; write it like 'A-D'.")
                continue
            sessions.extend(chr(c) for c in range(ord(a), ord(b) + 1))
        elif _SESSION_PATTERN.match(token):
            sessions.append(token)
        else:
            errors.append(f"'{token}' is not a valid session: use only letters (e.g. A, B, C), no digits.")
    return sessions, errors


def parse_samples(text: str) -> tuple[list[int], list[str]]:
    """Parse e.g. "1-11" or "1, 2, 5"."""
    samples, errors = [], []
    for token in _tokens(text):
        m = _NUMBER_RANGE.match(token)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                errors.append(f"The range '{token}' runs backwards.")
                continue
            samples.extend(range(a, b + 1))
        elif token.isdigit():
            samples.append(int(token))
        else:
            errors.append(f"'{token}' is not a sample number.")
    too_big = [n for n in samples if n > MAX_SAMPLE_NUMBER]
    if too_big:
        errors.append(f"Sample numbers are printed with two digits, so they must be 0-{MAX_SAMPLE_NUMBER}.")
    return samples, errors


def parse_form(form: dict) -> tuple[LabelSettings | None, list[Issue]]:
    """Turn the raw form fields into settings. Settings are None if any field has errors."""
    issues: list[Issue] = []

    def err(field, message):
        issues.append(Issue(field, "error", message))

    project = form["project_code"].strip()
    short = form["short_code"].strip()
    for field, value, name in [("project_code", project, "Project name"), ("short_code", short, "Short code")]:
        if not value:
            err(field, f"{name} is required.")
        elif not _CODE_PATTERN.match(value):
            err(field, f"{name} may contain only letters, digits and '-' (no spaces, '_' or accents).")

    participants, errors = parse_participants(form["participants"])
    for e in errors:
        err("participants", e)
    sessions, errors = parse_sessions(form["sessions"])
    for e in errors:
        err("sessions", e)
    samples, errors = parse_samples(form["samples"])
    for e in errors:
        err("samples", e)

    for field, values, what in [
        ("participants", participants, "participant ID"),
        ("sessions", sessions, "session"),
        ("samples", samples, "sample number"),
    ]:
        if not values and not any(i.field == field for i in issues):
            err(field, f"Enter at least one {what}.")
        dup = _duplicates(values)
        if dup:
            err(field, f"Listed more than once: {', '.join(map(str, dup[:5]))}{' ...' if len(dup) > 5 else ''}.")
    if len(participants) > MAX_PARTICIPANTS:
        err("participants", f"More than {MAX_PARTICIPANTS} participants; check for a typing error.")

    pdf_per = form["pdf_per"]
    if pdf_per not in PDF_PER:
        raise ValueError(f"pdf_per must be one of {PDF_PER}, not {pdf_per!r}")
    text_layout = form["text_layout"]
    if text_layout not in TEXT_LAYOUTS:
        raise ValueError(f"text_layout must be one of {TEXT_LAYOUTS}, not {text_layout!r}")
    dpi = int(form["printer_dpi"])
    if dpi not in PRINTER_DPI:
        raise ValueError(f"printer_dpi must be one of {PRINTER_DPI}, not {dpi!r}")

    size_mm = {}
    lo, hi = LABEL_MM_RANGE
    for field, name in [("label_width_mm", "Label width"), ("label_height_mm", "Label height")]:
        text = str(form[field]).strip().replace(",", ".")
        try:
            value = float(text)
        except ValueError:
            err(field, f"{name} must be a number of millimetres, e.g. 28.")
            continue
        if not lo <= value <= hi:
            err(field, f"{name} must be between {lo:g} and {hi:g} mm.")
            continue
        size_mm[field] = value

    if any(i.level == "error" for i in issues):
        return None, issues
    settings = LabelSettings(
        project, short, tuple(participants), tuple(sessions), tuple(samples), pdf_per,
        size_mm["label_width_mm"], size_mm["label_height_mm"], dpi, text_layout,
    )
    return settings, issues


# ---------------------------------------------------------------------------
# Fonts and text measurement
# ---------------------------------------------------------------------------
@lru_cache(maxsize=None)
def _font(size_px: int) -> ImageFont.FreeTypeFont:
    # Pillow's built-in Aileron Regular (SIL Open Font License), so the labels
    # look the same on every computer and in the browser.
    font = ImageFont.load_default(size=size_px)
    assert isinstance(font, ImageFont.FreeTypeFont), "Pillow was built without FreeType support"
    return font


def _text_width(size_px: int, text: str) -> int:
    left, _, right, _ = _font(size_px).getbbox(text)
    return right - left


@lru_cache(maxsize=None)
def _line_box(size_px: int, chars: str) -> tuple[int, int]:
    """(top, bottom) of the ink of all `chars` at this size, relative to the text origin.
    Using the same box for every label keeps every label's baseline in the same place."""
    _, top, _, bottom = _font(size_px).getbbox(chars)
    return top, bottom


def _px(mm_value: float, dpi: int) -> int:
    return round(mm_value / 25.4 * dpi)


def _mm(px_value: float, dpi: int) -> float:
    return px_value * 25.4 / dpi


# ---------------------------------------------------------------------------
# Layout: everything is computed in "view" orientation, i.e. with the label's
# long side vertical, QR code on top and text below, as the label is read on
# the tube. The page is the view turned by 90 degrees when the label width
# (across the roll) is its long side.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Layout:
    page_px: tuple[int, int]  # PDF page (width, height) in printer dots
    view_px: tuple[int, int]  # (short side, long side) in printer dots
    rotate_page: bool  # True when the view is turned 90 degrees to make the page
    module_px: int  # printer dots per QR module
    qr_top_px: int  # top of the QR code in the view
    line_sizes_px: tuple[int, ...]  # font size of each text line
    line_gap_px: int
    qr_text_gap_px: int
    chars: str  # every character that is printed, for the common line box
    dpi: int


def _text_block_height(sizes, chars, line_gap_px) -> int:
    heights = [_line_box(size, chars)[1] - _line_box(size, chars)[0] for size in sizes]
    return sum(heights) + line_gap_px * (len(sizes) - 1)


def compute_layout(settings: LabelSettings, all_lines: list[tuple[str, ...]]) -> tuple[Layout | None, list[Issue]]:
    """Fit the QR code and the text on the label. all_lines: printed lines of every label."""
    issues: list[Issue] = []
    dpi = settings.printer_dpi
    page_w, page_h = _px(settings.label_width_mm, dpi), _px(settings.label_height_mm, dpi)
    rotate = page_w > page_h
    short_px, long_px = min(page_w, page_h), max(page_w, page_h)
    margin = _px(EDGE_MARGIN_MM, dpi)

    # QR code: as large as fits across the label with its quiet zone, in whole dots per module.
    module_px = (short_px - 2 * margin) // (QR_MODULES + 2 * QR_QUIET_MODULES)
    if module_px < 1 or _mm(module_px, dpi) < MIN_MODULE_MM - 1e-6:
        issues.append(Issue(
            "label_width_mm", "error",
            f"The label's short side ({_mm(short_px, dpi):.1f} mm) is too small for the QR code: "
            f"it needs at least {(QR_MODULES + 2 * QR_QUIET_MODULES) * MIN_MODULE_MM + 2 * EDGE_MARGIN_MM:.1f} mm, "
            f"or a printer with a higher resolution.",
        ))
        return None, issues
    qr_px = QR_MODULES * module_px
    edge = max(margin, QR_QUIET_MODULES * module_px)  # free space above the QR code and below the text
    qr_text_gap = max(_px(QR_TEXT_GAP_MM, dpi), QR_QUIET_MODULES * module_px)
    line_gap = _px(LINE_GAP_MM, dpi)
    text_w_max = short_px - 2 * margin
    text_h_max = long_px - 2 * edge - qr_px - qr_text_gap

    n_lines = {len(lines) for lines in all_lines}
    assert len(n_lines) == 1, n_lines
    n_lines = n_lines.pop()
    chars = "".join(sorted({c for lines in all_lines for line in lines for c in line if c != " "}))
    # Distinct texts per line position, widest first (measured once at a reference size).
    ref = 100
    columns = [sorted({lines[i] for lines in all_lines}, key=lambda t: -_text_width(ref, t)) for i in range(n_lines)]
    ratios = (1.0,) if n_lines == 1 else (1.0, TWO_LINE_RATIO)

    def fits(sizes) -> bool:
        if _text_block_height(sizes, chars, line_gap) > text_h_max:
            return False
        for size, texts in zip(sizes, columns):
            # Check the widest few first, then all (widths do not scale exactly linearly).
            if any(_text_width(size, t) > text_w_max for t in texts[:5]):
                return False
        return all(_text_width(size, t) <= text_w_max for size, texts in zip(sizes, columns) for t in texts)

    min_px = max(1, _px(MIN_FONT_MM, dpi))
    sizes = None
    for first in range(max(min_px, text_h_max), min_px - 1, -1):
        candidate = tuple(round(first * r) for r in ratios)
        if fits(candidate):
            sizes = candidate
            break
    if sizes is None:
        widest = columns[0][0]
        other = "two_lines" if settings.text_layout == "one_line" else None
        issues.append(Issue(
            "text_layout", "error",
            f"The printed text (e.g. '{widest}') does not fit on a {settings.label_width_mm:g} x "
            f"{settings.label_height_mm:g} mm label in a readable size."
            + (" Try the two-line layout, a" if other else " Try a")
            + " shorter short code, or shorter participant IDs.",
        ))
        return None, issues

    block = qr_px + qr_text_gap + _text_block_height(sizes, chars, line_gap)
    qr_top = (long_px - block) // 2  # centre QR code + text on the label
    assert qr_top >= edge and qr_top + block <= long_px - edge, (qr_top, block, long_px, edge)
    layout = Layout((page_w, page_h), (short_px, long_px), rotate, module_px, qr_top, sizes, line_gap,
                    qr_text_gap, chars, dpi)
    if _mm(module_px, dpi) < 0.3:
        issues.append(Issue(
            "label_width_mm", "warning",
            f"The QR squares are small ({_mm(module_px, dpi):.2f} mm). Check that a test print scans reliably.",
        ))
    return layout, issues


def qr_fits(text: str) -> bool:
    qr = qrcode.QRCode(version=QR_VERSION, error_correction=QR_ERROR_CORRECTION)
    qr.add_data(text)
    try:
        qr.make(fit=False)
    except DataOverflowError:
        return False
    return True


def check_settings(settings: LabelSettings) -> tuple[Layout | None, list[Issue]]:
    """Check that all labels fit and are unique. Returns (layout, issues)."""
    issues: list[Issue] = []
    labels = [(p, s, n) for p in settings.participant_ids for s in settings.sessions for n in settings.samples]
    qr_texts = [qr_text(settings, *lab) for lab in labels]
    printed = [printed_text(settings, *lab) for lab in labels]

    # 1. QR content fits in the fixed QR size.
    longest_qr = max(qr_texts, key=len)
    if not qr_fits(longest_qr):
        excess = len(longest_qr) - QR_SAFE_CHARACTERS
        issues.append(Issue(
            "project_code", "error",
            f"The QR text '{longest_qr}' is too long ({len(longest_qr)} characters; up to "
            f"{QR_SAFE_CHARACTERS} always fit). Shorten the project name by about {excess} "
            "characters, or use shorter participant IDs or sessions.",
        ))
    else:
        bad = [q for q in sorted(set(qr_texts), key=len, reverse=True)[:50] if not qr_fits(q)]
        assert not bad, f"QR texts unexpectedly too long: {bad[:3]}"

    # 2. Every label is unique, also in its printed form.
    dup_printed = _duplicates(printed)
    if dup_printed:
        issues.append(Issue(
            "general", "error",
            f"Different samples would get the same printed text, e.g. '{dup_printed[0]}'. "
            "This happens when participant IDs ending in letters run into the session letters; "
            "use participant IDs that end in a digit.",
        ))
    assert not _duplicates(qr_texts), "QR texts must be unique when IDs are unique"

    # 3. QR code and text fit on the label.
    layout, more = compute_layout(settings, [printed_lines(settings, *lab) for lab in labels])
    issues += more
    if any(i.level == "error" for i in issues):
        return None, issues
    return layout, issues


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def render_label(layout: Layout, qr_content: str, lines: tuple[str, ...]) -> Image.Image:
    """One label as a black-and-white image of exactly one label, in printer dots."""
    assert len(lines) == len(layout.line_sizes_px), (lines, layout.line_sizes_px)
    short_px, long_px = layout.view_px
    view = Image.new("L", (short_px, long_px), 255)

    qr = qrcode.QRCode(version=QR_VERSION, error_correction=QR_ERROR_CORRECTION,
                       box_size=layout.module_px, border=0)
    qr.add_data(qr_content)
    qr.make(fit=False)  # raises DataOverflowError rather than growing the code
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("L")
    qr_px = QR_MODULES * layout.module_px
    assert qr_img.size == (qr_px, qr_px), qr_img.size
    view.paste(qr_img, ((short_px - qr_px) // 2, layout.qr_top_px))

    draw = ImageDraw.Draw(view)
    y = layout.qr_top_px + qr_px + layout.qr_text_gap_px
    for text, size in zip(lines, layout.line_sizes_px):
        font = _font(size)
        left, _, right, _ = font.getbbox(text)
        assert right - left <= short_px - 2 * _px(EDGE_MARGIN_MM, layout.dpi), f"'{text}' does not fit"
        top, bottom = _line_box(size, layout.chars)
        draw.text(((short_px - (right - left)) // 2 - left, y - top), text, fill=0, font=font)
        y += (bottom - top) + layout.line_gap_px

    # Thermal printers print whole dots: make it pure black and white.
    view = view.point(lambda v: 0 if v < 128 else 255).convert("1")
    page = view.rotate(90, expand=True) if layout.rotate_page else view
    assert page.size == layout.page_px, (page.size, layout.page_px)
    return page


def make_pdf(settings: LabelSettings, layout: Layout, pdf: PdfFile) -> bytes:
    """PDF with the labels of one participant for pdf.sessions, one label per page."""
    # libtiff gives lossless CCITT compression for black-and-white pages; without
    # it Pillow would fall back to lossy JPEG, which blurs the QR code.
    assert features.check("libtiff"), "Pillow needs libtiff to save lossless black-and-white PDFs"
    pages = [
        render_label(layout, qr_text(settings, pdf.participant_id, s, n), printed_lines(settings, pdf.participant_id, s, n))
        for s in pdf.sessions
        for n in settings.samples
    ]
    assert len(pages) == len(pdf.sessions) * len(settings.samples)
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:], resolution=layout.dpi)
    return buf.getvalue()


def make_zip(files: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files:
            zf.writestr(name, data)
    return buf.getvalue()


def png_bytes(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Thin JSON interface for the web page (keeps the JavaScript side simple).
# The page saves one PDF as a plain file and several PDFs as one ZIP file.
# ---------------------------------------------------------------------------
_current: dict = {}  # state of the last successful web_check, used by the functions below
_zip_parts: list[tuple[str, bytes]] = []


def web_check(form_json: str) -> str:
    """Parse and check the form. Returns JSON with issues, a summary and preview texts."""
    settings, issues = parse_form(json.loads(form_json))
    layout = None
    if settings is not None:
        layout, more = check_settings(settings)
        issues += more
    ok = layout is not None and not any(i.level == "error" for i in issues)
    _current.clear()
    _zip_parts.clear()
    result = {"ok": ok, "issues": [i.__dict__ for i in issues]}
    if settings is not None:
        files = pdf_files(settings)
        if ok:
            _current.update(settings=settings, layout=layout, files=files)
        pid, session, sample = settings.participant_ids[0], settings.sessions[0], settings.samples[0]
        n_participants, n_sessions, n_samples = (
            len(settings.participant_ids), len(settings.sessions), len(settings.samples),
        )
        result["summary"] = {
            "participants": n_participants,
            "sessions": n_sessions,
            "samples": n_samples,
            "labels": n_participants * n_sessions * n_samples,
            "pdfs": len(files),
            "labels_per_pdf": len(files[0].sessions) * n_samples,
            "output_name": files[0].name if len(files) == 1 else zip_filename(settings),
            "is_zip": len(files) > 1,
            "example_qr": qr_text(settings, pid, session, sample),
            "example_printed": printed_text(settings, pid, session, sample),
        }
        if ok:
            result["summary"]["layout"] = {
                "label_mm": [settings.label_width_mm, settings.label_height_mm],
                "qr_mm": round(_mm(QR_MODULES * layout.module_px, layout.dpi), 1),
                "module_mm": round(_mm(layout.module_px, layout.dpi), 2),
                "font_mm": [round(_mm(s, layout.dpi), 1) for s in layout.line_sizes_px],
            }
    return json.dumps(result)


def web_preview() -> bytes:
    """The first label as it is read on the tube (QR code on top)."""
    s, layout = _current["settings"], _current["layout"]
    pid, session, sample = s.participant_ids[0], s.sessions[0], s.samples[0]
    page = render_label(layout, qr_text(s, pid, session, sample), printed_lines(s, pid, session, sample))
    view = page.rotate(-90, expand=True) if layout.rotate_page else page
    return png_bytes(view)


def web_pdf_count() -> int:
    return len(_current["files"])


def web_single_pdf() -> bytes:
    """The PDF when there is only one."""
    (pdf,) = _current["files"]
    return make_pdf(_current["settings"], _current["layout"], pdf)


def web_zip_add(index: int) -> None:
    """Make PDF number `index` and keep it for the ZIP file. Call for 0, 1, 2, ... in order."""
    assert index == len(_zip_parts), (index, len(_zip_parts))
    pdf = _current["files"][index]
    _zip_parts.append((pdf.name, make_pdf(_current["settings"], _current["layout"], pdf)))


def web_zip_finish() -> bytes:
    assert len(_zip_parts) == len(_current["files"]) > 1, (len(_zip_parts), len(_current["files"]))
    data = make_zip(_zip_parts)
    _zip_parts.clear()
    return data


def web_output_name() -> str:
    files = _current["files"]
    return files[0].name if len(files) == 1 else zip_filename(_current["settings"])
