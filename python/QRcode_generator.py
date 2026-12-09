# -*- coding: utf-8 -*-
"""
Created on Thu Feb  2 13:47:59 2023

@author: malonso

Generate salivette label PDFs on this computer.
The same labels can be made without Python from the web page (app/);
both use labels.py, so the output is identical.

Run from the repository folder with:  uv run python/QRcode_generator.py
"""
from pathlib import Path

import labels

# ______________________________
# settings (same text format as the web page)

settings_form = {
    "project_code": "BinIntMel",  # project name, stored in the QR code
    "short_code": "BIM",  # printed next to the QR code
    "participants": "100",  # e.g. "254-298", "1, 5, 7" or "P01-P10"
    "sessions": "A, B, C, D",  # letters only, e.g. "A, B, C, D" or "A-D"
    "samples": "1-9",  # e.g. "1-11"
    "pdf_per": "participant",  # "participant" (all sessions in one PDF) or "session"
    "label_width_mm": 28,  # across the roll (across the print head)
    "label_height_mm": 14,  # along the roll
    "printer_dpi": 300,  # Zebra ZD621-300dpi
    "text_layout": "two_lines",  # "one_line" or "two_lines"
}

outputFolder = Path(r".")

# _______________________________
# check

settings, issues = labels.parse_form(settings_form)
layout = None
if settings is not None:
    layout, more = labels.check_settings(settings)
    issues += more
for issue in issues:
    print(f"{issue.level.upper()} ({issue.field}): {issue.message}")
if any(i.level == "error" for i in issues):
    raise SystemExit("Fix the settings above and run again. No files were written.")
if not outputFolder.is_dir():
    raise SystemExit(f"The output folder does not exist: {outputFolder}")

# _______________________________
# create

for pdf in labels.pdf_files(settings):
    pdfFile = outputFolder / pdf.name
    pdfFile.write_bytes(labels.make_pdf(settings, layout, pdf))
    print(pdfFile)
