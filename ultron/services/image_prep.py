"""Shrink oversized images before they reach the AI model.

Vision models turn every block of pixels into prompt tokens, so a 12 MP
phone photo costs several times more memory and time than the model needs to
read it, and can overflow the context window. Images larger than
``MAX_IMAGE_SIDE`` on their longest side are scaled down (aspect ratio kept)
and re-encoded; smaller images pass through untouched. The limit keeps
ordinary document and screenshot text readable.
"""

import logging

MAX_IMAGE_SIDE = 1568

log = logging.getLogger(__name__)


def prepare_image(image_bytes, mime_type="image/png", max_side=MAX_IMAGE_SIDE):
    """Return ``(bytes, mime_type)`` ready to send, downscaled only when needed."""
    try:
        import pymupdf as fitz
    except ImportError:  # older PyMuPDF
        try:
            import fitz
        except ImportError:
            return image_bytes, mime_type
    try:
        pixmap = fitz.Pixmap(image_bytes)
    except Exception:  # not an image PyMuPDF can decode; let the model decide
        return image_bytes, mime_type
    try:
        width, height = pixmap.width, pixmap.height
        longest = max(width, height)
        if longest <= max_side:
            return image_bytes, mime_type
        if pixmap.alpha or (pixmap.colorspace and pixmap.colorspace.n not in (1, 3)):
            pixmap = fitz.Pixmap(fitz.csRGB, pixmap, 0)
        scale = max_side / longest
        document = fitz.open()
        try:
            page = document.new_page(width=width * scale, height=height * scale)
            page.insert_image(page.rect, pixmap=pixmap)
            rendered = page.get_pixmap(alpha=False)
        finally:
            document.close()
        if mime_type == "image/png":
            return rendered.tobytes("png"), "image/png"
        return rendered.tobytes("jpeg", jpg_quality=90), "image/jpeg"
    except Exception as error:  # never block a request on preprocessing
        log.warning("Image downscale failed, sending the original: %s", error)
        return image_bytes, mime_type
