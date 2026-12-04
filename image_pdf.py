import struct
import zlib
from pathlib import Path
from typing import BinaryIO, Iterable, List

from PIL import Image, UnidentifiedImageError


class ImagePdfError(ValueError):
    pass


def _write_pixels(output: BinaryIO, image: Image.Image) -> int:
    start = output.tell()
    compressor = zlib.compressobj()
    for top in range(0, image.height, 32):
        with image.crop((0, top, image.width, min(top + 32, image.height))) as strip:
            if strip.mode == "I" or strip.mode.startswith("I;16"):
                transparent = strip.info.get("transparency")
                samples = bytes(255 if pixel == transparent else pixel >> 8 for pixel in strip.getdata())
                with Image.frombytes("L", strip.size, samples) as gray, gray.convert("RGB") as rgb:
                    output.write(compressor.compress(rgb.tobytes()))
            elif "A" in strip.getbands() or "transparency" in strip.info:
                with strip.convert("RGBA") as rgba, Image.new("RGB", strip.size, "white") as rgb, rgba.getchannel("A") as alpha:
                    rgb.paste(rgba, mask=alpha)
                    output.write(compressor.compress(rgb.tobytes()))
            else:
                with strip.convert("RGB") as rgb:
                    output.write(compressor.compress(rgb.tobytes()))
    output.write(compressor.flush())
    return output.tell() - start


def _write_object(output: BinaryIO, offsets: List[int], body: bytes) -> None:
    _start_object(output, offsets)
    output.write(body + b"\nendobj\n")


def _start_object(output: BinaryIO, offsets: List[int]) -> None:
    offsets.append(output.tell())
    output.write(f"{len(offsets) - 1} 0 obj\n".encode("ascii"))


def write_image_pdf(output: BinaryIO, paths: Iterable[Path]) -> None:
    """Write each PNG as one page. Only the current image and PDF object offsets stay in memory."""
    output.write(b"%PDF-1.6\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    pages = []
    _write_object(output, offsets, b"<< /Type /Catalog /Pages 2 0 R >>")
    offsets.append(0)  # Object 2 is the page tree, written after all pages.

    for path in paths:
        try:
            image = Image.open(path, formats=["PNG"])
        except (UnidentifiedImageError, Image.DecompressionBombError, SyntaxError, struct.error, zlib.error) as err:
            raise ImagePdfError(f"Could not open PNG {path.name}: {err}") from err
        with image:
            try:
                image.load()
            except (OSError, ValueError, SyntaxError, struct.error, zlib.error) as err:
                raise ImagePdfError(f"Could not decode PNG {path.name}: {err}") from err
            width, height = image.size
            dpi_x, dpi_y = image.info.get("dpi", (96, 96))
            w, h = width * 72 / (dpi_x or 96), height * 72 / (dpi_y or 96)
            page_id = len(offsets)
            image_id, length_id, contents_id = page_id + 1, page_id + 2, page_id + 3
            unit = max(1, w / 14400, h / 14400)
            w, h = w / unit, h / unit
            user_unit = f" /UserUnit {unit:.8f}" if unit > 1 else ""
            _write_object(output, offsets, (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:.8f} {h:.8f}]{user_unit}"
                f" /Resources << /XObject << /Im {image_id} 0 R >> >> /Contents {contents_id} 0 R >>"
            ).encode("ascii"))
            _start_object(output, offsets)
            output.write((
                f"<< /Type /XObject /Subtype /Image /ColorSpace /DeviceRGB /BitsPerComponent 8"
                f" /Width {width} /Height {height} /Filter /FlateDecode /Length {length_id} 0 R >>\nstream\n"
            ).encode("ascii"))
            length = _write_pixels(output, image)
            output.write(b"\nendstream\nendobj\n")
            _write_object(output, offsets, str(length).encode("ascii"))
            content = f"q {w:.8f} 0 0 {h:.8f} 0 0 cm /Im Do Q\n".encode("ascii")
            _write_object(output, offsets, f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream")
            pages.append(page_id)

    offsets[2] = output.tell()
    kids = " ".join(f"{page_id} 0 R" for page_id in pages)
    output.write(f"2 0 obj\n<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>\nendobj\n".encode("ascii"))

    # An xref stream with 64-bit offsets avoids the classic xref table's 10-digit limit.
    xref_offset = output.tell()
    _start_object(output, offsets)
    output.write(f"<< /Type /XRef /Size {len(offsets)} /Root 1 0 R /W [1 8 2] /Length {11 * len(offsets)} >>\nstream\n".encode("ascii"))
    output.write(struct.pack(">BQH", 0, 0, 65535))
    for offset in offsets[1:]:
        output.write(struct.pack(">BQH", 1, offset, 0))
    output.write(f"\nendstream\nendobj\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
