# File Converter

A private file converter for your Mac. Drag files into the window, pick a format, and click **Convert**. Everything runs on your own computer, so nothing gets uploaded, and there are no ads, size limits or watermarks.

---

## Install (one time, about 5–10 minutes)

1. **Unzip** `FileConverter.zip` (double-click it). You'll get a `FileConverter` folder, probably in Downloads.
2. Open **Terminal** (press ⌘-Space, type *Terminal*, press Return) and paste these two lines:

   ```bash
   cd ~/Downloads/FileConverter
   bash install.sh
   ```

3. Press **Return** to accept each recommended option. If Homebrew isn't installed yet, the script offers to install it and asks for your Mac password.
4. When it says **Done! 🎉**, File Converter opens. After that you can find it in **Applications**, **Launchpad** or **Spotlight** like any other app. Drag it to your Dock if you want it handy.

> To install everything without being asked, run `bash install.sh --yes`.

### What gets installed

| What | Why | Size |
|---|---|---|
| [Homebrew](https://brew.sh) (only if you don't already have it) | The standard Mac tool for installing the items below | ~500 MB |
| Python 3.12 (via Homebrew) | The app is written in Python | ~100 MB |
| Python libraries, kept in a private folder (`~/Library/Application Support/FileConverter`) | Qt (the window), Pillow + pillow-heif (images/HEIC), PyMuPDF (PDF), pdf2docx, python-docx, mammoth, openpyxl and others | ~700 MB |
| **ffmpeg** *(recommended, optional)* | Audio & video conversion | ~300 MB |
| **LibreOffice** *(recommended, optional, free)* | The most accurate Word/Excel → PDF output. Also needed for PowerPoint, Keynote, Pages, Numbers, .xls and .ods files | ~1 GB |

If you skip ffmpeg, audio and video still work through a copy of ffmpeg that comes bundled with the Python libraries. If you skip LibreOffice, `.docx → PDF` still works through a built-in renderer (simpler layout), and `.doc/.rtf/.odt` files are handled by macOS's own `textutil`.

You can install either one later:
```bash
brew install ffmpeg
brew install --cask libreoffice
```

---

## Using it

1. **Add files.** Drag files or whole folders into the window, or click **Add Files…** You can mix different file types in one batch.
2. **Pick a format** from **Convert to**. The menu only lists formats your files can actually become. A label like *(2 of 3 files)* means the other files will be skipped.
3. **Options** show up only when they matter:
   - **Quality**: for JPG / WebP / HEIC / AVIF and for photos placed inside PDFs
   - **PDF page size**: Letter, A4, or the same size as the image
   - **Combine everything into a single PDF**: merges photos, PDFs, Word docs and more into one `Combined.pdf`, in list order
   - **Page resolution**: when turning PDF, Word or PowerPoint pages into images
4. Click **Convert**.

- By default, converted files are saved **next to the originals**. Nothing is overwritten: if `photo.jpg` already exists, the new file is named `photo (1).jpg`.
- When a multi-page PDF, document or slide deck becomes images, the pages go into a subfolder such as `Report (PNG pages)/`.
- **Double-click** a finished row to open the result. **Right-click** a row for more options. **Show in Finder** reveals the output.
- Photos keep their correct rotation, color profile and EXIF data. Transparent PNGs get a white background when converted to JPG.
- The first time you convert something on your Desktop, in Documents or in Downloads, macOS asks whether *File Converter* can access that folder. Click **Allow**.

---

## Supported formats

| Category | Opens | Converts to |
|---|---|---|
| Images | jpg/jpeg, heic/heif, png, webp, gif, tiff, bmp, ico, avif, psd, tga, jp2, icns | pdf, jpg, png, heic, webp, gif, tiff, bmp, ico, avif |
| Vector | svg | png, jpg, pdf, webp |
| PDF | pdf | **docx (Word)**, jpg, png, webp, tiff, heic, txt, pdf (optimized / merged) |
| Documents | docx, doc, odt, rtf, pages* | pdf, docx, odt, rtf, txt, html, jpg, png |
| Text | md (Markdown), html, txt | pdf, docx, html, txt |
| Spreadsheets & data | xlsx, xlsm, csv, tsv, json, xls*, ods*, numbers* | xlsx, csv, tsv, json, pdf, html, ods* |
| Presentations* | pptx, ppt, key (Keynote), odp | pdf, png, jpg, pptx |
| E-books | epub, mobi, fb2, xps, cbz | pdf, txt |
| Audio | mp3, wav, m4a, aac, flac, ogg, opus, aiff, wma, amr, caf | mp3, m4a, wav, flac, aac, ogg, opus, aiff |
| Video | mp4, mov, m4v, mkv, avi, webm, wmv, flv, mpg, 3gp, mts | mp4, mov, mkv, webm, avi, **gif**, mp3/m4a/wav (extract audio) |

\* needs LibreOffice. Animated GIFs keep their animation when converted to WebP, and multi-page TIFFs become multi-page PDFs.

---

## Troubleshooting

- **"File Converter isn't set up yet"**: run `bash install.sh` again from the FileConverter folder.
- **The app doesn't open, or closes right away**: run `bash install.sh` again (this repairs the private Python folder), then check the log at `~/Library/Logs/FileConverter.log`.
- **A file shows a red ✗**: hover over the status to see the full reason. The usual cause is a missing helper. The yellow ⚠️ note under the options tells you exactly what to install.
- **macOS says it can't save to a folder**: go to System Settings → Privacy & Security → Files and Folders → File Converter, and switch on that folder. Or choose another output folder under **Save to**.
- **Updating**: download a new copy and run `bash install.sh` again. Your settings are kept.

## Command line (optional)

The conversion engine works without the window too:

```bash
PY="$HOME/Library/Application Support/FileConverter/venv/bin/python"
APP="/Applications/File Converter.app/Contents/Resources/app/converter_core.py"
"$PY" "$APP" --to jpg ~/Desktop/*.heic              # convert files
"$PY" "$APP" --to pdf --combine scan1.jpg scan2.jpg  # merge into one PDF
"$PY" "$APP" --list report.pdf                       # what can this become?
"$PY" "$APP" --tools                                 # what helpers are installed?
```

## Uninstall

```bash
bash ~/Downloads/FileConverter/uninstall.sh
```
This removes the app, its private Python folder, its cache, its log and its settings. Homebrew, Python, ffmpeg and LibreOffice stay installed, and the script prints the commands to remove those too.

## What's in this folder

```
install.sh            builds "File Converter.app" and installs what it needs
uninstall.sh          removes it again
requirements.txt      Python libraries the app uses
app/
  file_converter.py   the window (Qt / PySide6)
  converter_core.py   the conversion engine (also usable from Terminal)
  icon.png, AppIcon.icns
Sample Files/         test files to try it on
```
