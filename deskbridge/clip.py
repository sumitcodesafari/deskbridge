"""Rules shared by both systems for deciding what was copied."""
from pathlib import Path

IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp",
               ".heic", ".heif"}
MAX_FILE = 25 * 1024 * 1024


def is_image_file(path):
    path = Path(path)
    try:
        return (path.suffix.lower() in IMAGE_TYPES and path.is_file()
                and path.stat().st_size <= MAX_FILE)
    except OSError:
        return False


def problem(path):
    """Why this picture file cannot be sent, or "" if it can be opened."""
    try:
        with open(path, "rb") as handle:
            handle.read(16)
        if Path(path).stat().st_size > MAX_FILE:
            return "the file is larger than 25 MB"
        return ""
    except OSError as error:
        return error.strerror or repr(error)


def is_link(text):
    """Browsers put an image's address next to the image itself."""
    text = text.strip()
    return text.startswith(("http://", "https://", "file://")) and len(text.split()) == 1
