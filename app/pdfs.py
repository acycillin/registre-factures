"""PDF work: page images, page counts, one PDF per document."""
import pathlib

import pymupdf

from .config import SETTINGS, WORK_DIR

IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}


def to_pdf(src, dest):
    """Photos and image scans become a PDF so that everything downstream handles one format."""
    src = pathlib.Path(src)
    if src.suffix.lower() == ".pdf":
        raise ValueError("already a PDF")
    img = pymupdf.open(src)
    pdf = pymupdf.open("pdf", img.convert_to_pdf())
    pdf.save(dest)


def page_count(path):
    with pymupdf.open(path) as d:
        return d.page_count


def page_png(file_row, page_no, dpi=None):
    """PNG of one page, cached in data/system/work/pages/<file id>/."""
    dpi = dpi or SETTINGS.get("dpi", 200)
    cache = WORK_DIR / "pages" / str(file_row["id"]) / f"{page_no:04d}_{dpi}.png"
    if cache.is_file():
        return cache.read_bytes()
    cache.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(file_row["stored_path"]) as d:
        png = d[page_no - 1].get_pixmap(dpi=dpi).tobytes("png")
    cache.write_bytes(png)
    return png


def page_text(file_row, page_no):
    """Text layer of a page (PDFs that come from email have one; scans usually not)."""
    with pymupdf.open(file_row["stored_path"]) as d:
        return d[page_no - 1].get_text().strip()


def extract_pages(src, pages, dest):
    """Write the given pages (in this order) of src into a new PDF."""
    dest = pathlib.Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(src) as s:
        out = pymupdf.open()
        for p in pages:
            out.insert_pdf(s, from_page=p - 1, to_page=p - 1)
        out.save(dest)
        out.close()
    return dest
