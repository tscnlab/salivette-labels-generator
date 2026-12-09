# salivette-labels-generator

Generate PDF documents with QR-code labels for salivette tubes, to print on the Zebra label printer.

## Make labels

**Open the label generator in your browser (no installation):** https://tscnlab.github.io/salivette-labels-generator/

1. Fill in the project name, short code, participant IDs, sessions and samples. The page checks the settings as you type and shows a preview of the first label.
2. Check the label size (width across the roll, height along the roll), the printer resolution, and choose whether the text is printed on one or two lines.
3. Choose whether to make one PDF per participant (all sessions together) or one PDF per session.
4. Click *Generate labels*. If there is only one PDF, it is saved as a PDF; if there are several, they are saved together in one ZIP file. In Chrome and Edge you can choose the folder to save into; other browsers save to the downloads folder.

Everything runs in your browser ([Pyodide](https://pyodide.org)); nothing is uploaded.

## Labels

| | Format | Example |
|---|---|---|
| QR code content | `<project>_<participant>_<session>_<sample>` | `BinIntMel_254_A_01` |
| Printed text, one line | `<short> <participant><session><sample>` | `BIM 254A01` |
| Printed text, two lines | `<short> <participant>` above a larger `<session><sample>` | `BIM 254` / `A01` |
| PDF per participant | `participant_<participant>_<sessions>.pdf` | `participant_254_A-B-C-D.pdf` |
| PDF per session | `participant_<participant>_<session>.pdf` | `participant_254_A.pdf` |
| ZIP file | `<project>_salivette_labels.zip` | `BinIntMel_salivette_labels.zip` |

Each PDF has one label per page, ordered by session and then by sample. Sample numbers are printed with two digits (00–99).

Each page is exactly the size of one label (default 28 × 14 mm, as on the current label roll) and is drawn in whole printer dots (default 300 dpi, Zebra ZD621-300dpi), so the printer does not need to resize it. The QR code and the text below it are centred on the label, with at least 1 mm free at every edge. Viewed with the QR code on top, the label's long side is vertical; when the label is wider (across the roll) than high, the page content is turned so that the QR code sits at the label's left end.

Checks run before anything is made:

- the project name and short code contain only letters, digits and `-` (no spaces, `_` or accents);
- participant IDs contain only letters and digits, and sessions only letters;
- no participant, session or sample is listed twice;
- the QR text fits in the fixed QR code size (version 3, high error correction; up to 24 characters always fit), so the QR modules print at the same size for every project;
- the label is large enough for the QR code (QR squares of at least 0.25 mm; a warning appears below 0.3 mm);
- the printed text fits below the QR code: the text is set as large as fits, and settings that would need text smaller than 1.6 mm are refused;
- no two labels get the same printed text.

## Print labels

The labels are created to be printed on the Zebra ZD621 label printer (300 dpi).

- Printer documentation and downloads: https://www.zebra.com/de/de/support-downloads/printers/desktop/zd621.html#pageandfilelist
- How to change the printer ink roll: https://www.youtube.com/watch?v=DKsMGWaqfNU

To print:

1. Open the PDF file with Edge on a computer where the Zebra printer is already set up.
2. Press Ctrl+P to open the print menu.
3. Select the labels (pages) you want to print, or leave all selected.
4. Select **Portrait** under *Layout*.
5. Press *Print*.
6. Inspect the labels:
   - If they are cut off, make sure the label roll is centred on the printer.
   - If they are too light, raise the print temperature:
     1. Click *Print using system dialog* at the bottom of the print menu.

        <img src="docs/printing/01-edge-print-dialog.jpg" alt="Edge print menu with 'Print using system dialog' circled at the bottom" width="600">

     2. Select the Zebra printer (ZDesigner ZD621-300dpi ZPL) and click *Preferences*.

        <img src="docs/printing/02-system-dialog-preferences.jpg" alt="Windows print dialog with the Zebra printer selected and the Preferences button circled" width="500">

     3. Go to *Druckoptionen* and set *Temperatur* to a higher value (for example from 15 to 18).

        <img src="docs/printing/03-printing-preferences-temperature.jpg" alt="Zebra printing preferences, Druckoptionen page, with the Temperatur list open and 18 selected" width="600">

     4. Click *OK*. Back in the print dialog, click *Apply*, then *Print*.



## For maintainers

### Folders

- `app/`: the web page (`index.html`, `style.css`, `app.js`, and `worker.js`, which loads Pyodide and runs `labels.py` in the background)
- `python/labels.py`: label texts, checks and rendering, shared by the web page and the local script, so both make identical labels
- `python/QRcode_generator.py`: script to make labels on your own computer
- `tools/build_site.py`: assembles the page (`app/` plus `labels.py`) into `_site/`
- `.github/workflows/pages.yml`: builds and publishes the page on every push to `main`

### Run the script locally

With [uv](https://docs.astral.sh/uv/): edit the settings block at the top of `python/QRcode_generator.py`, then run from the repository folder

```
uv run python/QRcode_generator.py
```

The script writes the PDFs straight into the output folder set in the script (no ZIP file).

### Publish the page

One-time setup: in the repository settings, go to *Pages* and set *Source* to *GitHub Actions*. After that, every push to `main` updates the page within a few minutes.

To test changes locally, build the page and serve it over HTTP (it does not work when opened as a file):

```
python tools/build_site.py
python -m http.server 8765 --directory _site
```

and open http://localhost:8765.
