"""Run on a real Mac or Windows: copy a picture file, expect the picture."""
import io
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deskbridge import platforms  # noqa: E402

system = platforms.load()
path = Path(tempfile.mkdtemp()) / "holiday photo.jpg"
Image.new("RGB", (64, 32), "red").save(path)

if sys.platform == "darwin":
    import AppKit
    from Foundation import NSURL
    board = AppKit.NSPasteboard.generalPasteboard()
    board.clearContents()
    assert board.writeObjects_([NSURL.fileURLWithPath_(str(path))])
else:
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"Set-Clipboard -LiteralPath '{path}'"], check=True)

got = system.get_clipboard()
assert got and got[0] == "image", f"expected a picture, got {got and got[:1]}"
assert Image.open(io.BytesIO(got[1])).size == (64, 32), "wrong picture (a file icon?)"
print("copying a picture file works")
