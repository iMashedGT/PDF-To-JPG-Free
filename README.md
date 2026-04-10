# PDF To JPG

A lightweight Windows desktop application to convert PDF files into high-quality JPG images. Built with Python and Tkinter.

## Features

- **Drag & Drop** -- Drop PDF files directly onto the window
- **Batch Conversion** -- Convert multiple PDFs at once into a single output folder
- **Live Preview** -- Navigate pages before converting with Prev/Next controls
- **Custom DPI** -- Adjustable from 72 to 2400 DPI with automatic capping to prevent memory issues
- **Dimension Control** -- Set output width/height in px, mm, cm, or m with aspect-ratio lock
- **Auto-Fill Dimensions** -- Automatically reads the PDF page size
- **Single Executable** -- No installation required, just download and run

## Download

Head over to the [Releases](https://github.com/iMashedGT/PDF-To-JPG-Free/releases) page and download the latest `.exe`.

> No Python installation needed. Just download, double-click, and start converting.

## Building from Source

### Prerequisites

- Python 3.10+
- Windows 10/11

### Setup

```bash
# Clone the repository
git clone https://github.com/iMashedGT/PDF-To-JPG-Free.git
cd PDF-To-JPG-Free

# Install dependencies
pip install -r requirements.txt

# Download Poppler binaries (required for PDF rendering)
python setup_poppler.py
```

### Build the executable

```bash
pyinstaller --onefile --noconsole --icon=Logo.ico --add-data "poppler;poppler" --add-data "Logo.jpg;." --name "PDF To JPG" app.py
```

The compiled `.exe` will be in the `dist/` folder.

## Tech Stack

| Component | Technology |
|-----------|-----------|
| Language | Python 3 |
| GUI | Tkinter |
| PDF Rendering | pdf2image + Poppler |
| Image Processing | Pillow |
| Packaging | PyInstaller |

## License

This project is licensed under the [MIT License](LICENSE).
