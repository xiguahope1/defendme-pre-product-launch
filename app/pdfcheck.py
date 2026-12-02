"""PDF checks 1-7 from PRD section 9, and text extraction with page markers (9.2)."""
import hashlib
import re

import pymupdf

MB = 1024 * 1024
MAX_BYTES = 25 * MB
MAX_PAGES = 30
MIN_WORDS = 300
WORDS_PER_PAGE = 30

MESSAGES = {
    "type": "Please upload a PDF. Save Excel models, Word documents and slides as PDF first.",
    "size": "This file is over 25 MB. Compress it, or upload only the section you want to defend.",
    "damaged": "We couldn't open this file. It may be damaged. Export it as a PDF again and re-upload.",
    "password": "This PDF is password-protected. Remove the password and try again.",
    "pages": "This file is over 30 pages. Upload only the section you want to defend.",
    "no_text": "We couldn't read text in this file. Scanned pages and image-only slides can't be used. "
               "Export a text-based PDF and try again.",
    "mostly_images": "Most pages in this file are images, so we can only read part of it. Export it again as a "
                     "text-based PDF. In Canva, use Download, PDF Standard, and leave Flatten PDF unticked.",
    "not_english": "DefendMe currently works with files written in English.",
    "not_finance": "This doesn't look like finance work. Try a report, pitch, model or deal analysis.",
}


class Result:
    def __init__(self, ok, reason=None, text="", pages=0, words=0, sha256=""):
        self.ok, self.reason, self.text, self.pages, self.words, self.sha256 = ok, reason, text, pages, words, sha256

    @property
    def message(self):
        return MESSAGES.get(self.reason, "")


def _clean(s):
    s = s.replace(" ", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def check_and_extract(data: bytes, min_words: int = MIN_WORDS) -> Result:
    sha = hashlib.sha256(data).hexdigest()
    # 1. Type: file signature, not extension
    if not data[:1024].lstrip().startswith(b"%PDF") and b"%PDF-" not in data[:1024]:
        return Result(False, "type", sha256=sha)
    # 2. Size
    if len(data) > MAX_BYTES:
        return Result(False, "size", sha256=sha)
    # 3. Opens
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return Result(False, "damaged", sha256=sha)
    try:
        # 4. Password
        if doc.needs_pass or doc.is_encrypted:
            return Result(False, "password", sha256=sha)
        if doc.page_count == 0:
            return Result(False, "damaged", sha256=sha)
        # 5. Pages
        if doc.page_count > MAX_PAGES:
            return Result(False, "pages", pages=doc.page_count, sha256=sha)
        parts, total, wordy_pages = [], 0, 0
        for i, page in enumerate(doc, start=1):
            try:
                blocks = page.get_text("blocks", sort=True)
            except Exception:
                return Result(False, "damaged", sha256=sha)
            lines = [_clean(b[4]) for b in blocks if len(b) > 6 and b[6] == 0 and _clean(b[4])]
            page_text = "\n".join(lines)
            n = len(page_text.split())
            total += n
            if n >= WORDS_PER_PAGE:
                wordy_pages += 1
            parts.append(f"[Page {i}]\n{page_text}")
        pages = doc.page_count
    finally:
        doc.close()
    text = "\n\n".join(parts)
    # 6. Text
    if total < min_words:
        return Result(False, "no_text", pages=pages, words=total, sha256=sha)
    # 7. Mostly images
    if wordy_pages * 2 < pages:
        return Result(False, "mostly_images", pages=pages, words=total, sha256=sha)
    return Result(True, None, text=text, pages=pages, words=total, sha256=sha)
