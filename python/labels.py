"""Salivette label generation: parsing, checks and rendering.

Shared by the local script (python/QRcode_generator.py) and the web page
(app/, which runs this file in the browser with Pyodide), so both
always produce identical labels.

Each label is one image: a QR code on the left and, on a strip to its
right, a short human-readable text that reads bottom to top.

    QR content    : <project>_<participant>_<session>_<sample:02d>   e.g. BinIntMel_254_A_01
    printed text  : <short> <participant><session><sample:02d>       e.g. BIM 254A01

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
from PIL import Image, ImageDraw, ImageFont
from qrcode.exceptions import DataOverflowError

# ---------------------------------------------------------------------------
# Layout constants (pixels in the label image).
# These reproduce the original script's layout for the BinIntMel labels:
# QR version 3, 10 px per module, 1-module border, 50 px text strip.
# The QR version is fixed (not fitted to the data) so that the QR modules
# have the same printed size for every project.
# ---------------------------------------------------------------------------
SEPARATOR = "_"
QR_VERSION = 3  # 29 x 29 modules
QR_ERROR_CORRECTION = qrcode.constants.ERROR_CORRECT_H  # ~30 % of the code can be damaged
QR_BOX_PX = 10  # pixels per QR module
QR_BORDER_MODULES = 1  # quiet zone around the code, in modules
QR_PX = (17 + 4 * QR_VERSION + 2 * QR_BORDER_MODULES) * QR_BOX_PX  # 310 px
QR_SAFE_CHARACTERS = 24  # byte-mode capacity of version 3-H: any text this long always fits

TEXT_STRIP_PX = 50  # width of the white strip right of the QR code
TEXT_MARGIN_PX = 10  # free space at both ends of the printed text
TEXT_MAX_FONT_PX = 48  # font size of the original labels
TEXT_MIN_FONT_PX = 32  # below this the text becomes hard to read on the tube
# Every character allowed in the printed text; used to place the baseline
# identically on every label, whatever characters a label contains.
TEXT_REFERENCE = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-"

# Sanity limits: values above these are almost certainly typing errors.
MAX_PARTICIPANTS = 1000
MAX_SAMPLE_NUMBER = 99  # printed with two digits

PDF_PER = ("participant", "session")  # one PDF per participant, or per participant and session

_CODE_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")  # project and short codes
_ID_PATTERN = re.compile(r"^[A-Za-z0-9]+$")  # participant IDs and sessions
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


def label_texts(settings: LabelSettings, participant_id: str, sessions: tuple[str, ...]) -> list[tuple[str, str]]:
    """(QR text, printed text) for every label of one participant in the given sessions, in page order."""
    return [
        (qr_text(settings, participant_id, s, n), printed_text(settings, participant_id, s, n))
        for s in sessions
        for n in settings.samples
    ]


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
        elif _ID_PATTERN.match(token):
            sessions.append(token)
        else:
            errors.append(f"'{token}' is not a valid session code: use only letters and digits.")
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
    for field, value, name in [("project_code", project, "Project code"), ("short_code", short, "Short code")]:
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

    if any(i.level == "error" for i in issues):
        return None, issues
    settings = LabelSettings(project, short, tuple(participants), tuple(sessions), tuple(samples), pdf_per)
    return settings, issues


# ---------------------------------------------------------------------------
# Checks that every label fits and is unambiguous
# ---------------------------------------------------------------------------
@lru_cache(maxsize=None)
def _font(size_px: int) -> ImageFont.FreeTypeFont:
    # Pillow's built-in Aileron Regular (SIL Open Font License). Used instead
    # of Arial so the labels look the same on every computer and in the browser.
    font = ImageFont.load_default(size=size_px)
    assert isinstance(font, ImageFont.FreeTypeFont), "Pillow was built without FreeType support"
    return font


def _text_width(font: ImageFont.FreeTypeFont, text: str) -> int:
    left, _, right, _ = font.getbbox(text)
    return right - left


@lru_cache(maxsize=None)  # one value per font size; measuring it is slow
def _reference_height(font: ImageFont.FreeTypeFont) -> int:
    _, top, _, bottom = font.getbbox(TEXT_REFERENCE)
    return bottom - top


def _fits(font: ImageFont.FreeTypeFont, text: str) -> bool:
    return (
        _text_width(font, text) <= QR_PX - 2 * TEXT_MARGIN_PX
        and _reference_height(font) <= TEXT_STRIP_PX - 4
    )


def choose_font_size(printed_texts) -> int | None:
    """Largest font size (px) at which every printed text fits, or None if
    even TEXT_MIN_FONT_PX is too large."""
    widest = max(set(printed_texts), key=lambda t: _text_width(_font(TEXT_MAX_FONT_PX), t))
    for size in range(TEXT_MAX_FONT_PX, TEXT_MIN_FONT_PX - 1, -1):
        if _fits(_font(size), widest):
            font = _font(size)
            # Widths do not scale exactly linearly with size; confirm all texts.
            if all(_fits(font, t) for t in set(printed_texts)):
                return size
    return None


def qr_fits(text: str) -> bool:
    qr = qrcode.QRCode(version=QR_VERSION, error_correction=QR_ERROR_CORRECTION)
    qr.add_data(text)
    try:
        qr.make(fit=False)
    except DataOverflowError:
        return False
    return True


def check_settings(settings: LabelSettings) -> tuple[int | None, list[Issue]]:
    """Check that all labels fit and are unique. Returns (font size px, issues)."""
    issues: list[Issue] = []
    texts = [t for pid in settings.participant_ids for t in label_texts(settings, pid, settings.sessions)]
    qr_texts = [q for q, _ in texts]
    printed = [p for _, p in texts]

    # 1. QR content fits in the fixed QR size.
    longest_qr = max(qr_texts, key=len)
    if not qr_fits(longest_qr):
        excess = len(longest_qr) - QR_SAFE_CHARACTERS
        issues.append(Issue(
            "project_code", "error",
            f"The QR text '{longest_qr}' is too long ({len(longest_qr)} characters; up to "
            f"{QR_SAFE_CHARACTERS} always fit). Shorten the project code by about {excess} "
            "characters, or use shorter participant or session codes.",
        ))
    else:
        bad = [q for q in sorted(set(qr_texts), key=len, reverse=True)[:50] if not qr_fits(q)]
        assert not bad, f"QR texts unexpectedly too long: {bad[:3]}"

    # 2. Printed text fits on the strip next to the QR code.
    font_size = choose_font_size(printed)
    if font_size is None:
        widest = max(set(printed), key=lambda t: _text_width(_font(TEXT_MIN_FONT_PX), t))
        issues.append(Issue(
            "short_code", "error",
            f"The printed text '{widest}' does not fit next to the QR code, even in a small font. "
            "Use a shorter short code (e.g. 2-4 letters) or shorter participant or session codes.",
        ))
    elif font_size < TEXT_MAX_FONT_PX:
        issues.append(Issue(
            "short_code", "warning",
            f"The printed text is long, so it is set in a smaller font ({font_size} px instead of "
            f"{TEXT_MAX_FONT_PX} px). A shorter short code keeps the text larger.",
        ))

    # 3. Every label is unique, also in its printed form.
    dup_printed = _duplicates(printed)
    if dup_printed:
        issues.append(Issue(
            "general", "error",
            f"Different samples would get the same printed text, e.g. '{dup_printed[0]}'. "
            "This happens when participant IDs and session codes run into each other; "
            "use letters for sessions or IDs of equal length.",
        ))
    assert not _duplicates(qr_texts), "QR texts must be unique when IDs are unique"

    if any(any(c.isdigit() for c in s) for s in settings.sessions) and not dup_printed:
        issues.append(Issue(
            "sessions", "warning",
            "Session codes with digits are easy to misread on the printed text "
            "(e.g. '2541 01'); letters are clearer.",
        ))
    return font_size, issues


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def render_label(qr_content: str, text: str, font_size_px: int) -> Image.Image:
    """One label: QR code with the printed text on a strip to its right, reading bottom to top."""
    qr = qrcode.QRCode(
        version=QR_VERSION,
        error_correction=QR_ERROR_CORRECTION,
        box_size=QR_BOX_PX,
        border=QR_BORDER_MODULES,
    )
    qr.add_data(qr_content)
    qr.make(fit=False)  # raises DataOverflowError rather than growing the code
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    assert qr_img.size == (QR_PX, QR_PX), qr_img.size

    font = _font(font_size_px)
    assert _fits(font, text), f"'{text}' does not fit at {font_size_px} px"

    # Draw the text horizontally on a strip, then rotate it 90 deg counter-clockwise.
    strip = Image.new("RGB", (QR_PX, TEXT_STRIP_PX), "white")
    _, ref_top, _, ref_bottom = font.getbbox(TEXT_REFERENCE)
    y = (TEXT_STRIP_PX - (ref_bottom - ref_top)) // 2 - ref_top  # same baseline on every label
    x = TEXT_MARGIN_PX - font.getbbox(text)[0]
    ImageDraw.Draw(strip).text((x, y), text, fill="black", font=font)

    label = Image.new("RGB", (QR_PX + TEXT_STRIP_PX, QR_PX), "white")
    label.paste(qr_img, (0, 0))
    label.paste(strip.rotate(90, expand=True), (QR_PX, 0))
    return label


def make_pdf(settings: LabelSettings, pdf: PdfFile, font_size_px: int) -> bytes:
    """PDF with the labels of one participant for pdf.sessions, one label per page."""
    pages = [render_label(q, p, font_size_px) for q, p in label_texts(settings, pdf.participant_id, pdf.sessions)]
    assert len(pages) == len(pdf.sessions) * len(settings.samples)
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:])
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
    font_size = None
    if settings is not None:
        font_size, more = check_settings(settings)
        issues += more
    ok = settings is not None and not any(i.level == "error" for i in issues)
    _current.clear()
    _zip_parts.clear()
    result = {"ok": ok, "issues": [i.__dict__ for i in issues]}
    if settings is not None:
        files = pdf_files(settings)
        if ok:
            _current.update(settings=settings, font_size=font_size, files=files)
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
            "font_size": font_size,
        }
    return json.dumps(result)


def web_preview() -> bytes:
    s = _current["settings"]
    pid, session, sample = s.participant_ids[0], s.sessions[0], s.samples[0]
    img = render_label(qr_text(s, pid, session, sample), printed_text(s, pid, session, sample), _current["font_size"])
    return png_bytes(img)


def web_pdf_count() -> int:
    return len(_current["files"])


def web_single_pdf() -> bytes:
    """The PDF when there is only one."""
    (pdf,) = _current["files"]
    return make_pdf(_current["settings"], pdf, _current["font_size"])


def web_zip_add(index: int) -> None:
    """Make PDF number `index` and keep it for the ZIP file. Call for 0, 1, 2, ... in order."""
    assert index == len(_zip_parts), (index, len(_zip_parts))
    pdf = _current["files"][index]
    _zip_parts.append((pdf.name, make_pdf(_current["settings"], pdf, _current["font_size"])))


def web_zip_finish() -> bytes:
    assert len(_zip_parts) == len(_current["files"]) > 1, (len(_zip_parts), len(_current["files"]))
    data = make_zip(_zip_parts)
    _zip_parts.clear()
    return data


def web_output_name() -> str:
    files = _current["files"]
    return files[0].name if len(files) == 1 else zip_filename(_current["settings"])
