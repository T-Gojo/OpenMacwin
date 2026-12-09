"""Image conversion between PNG (our wire format) and Windows DIB.

PNG is the wire format because both platforms can produce and consume it and it
is lossless. Windows clipboards, however, still speak DIB, so we convert.

Pillow is used when installed. When it is not, the small pure-Python codec
below handles the 8-bit non-interlaced PNGs that clipboards actually contain, so
image sync works out of the box with no third-party packages.
"""

from __future__ import annotations

import struct
import zlib

BI_RGB = 0
BI_BITFIELDS = 3

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class ImageError(ValueError):
    pass


def _pillow():
    try:
        from PIL import Image  # noqa: PLC0415

        return Image
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# PNG decode
# ---------------------------------------------------------------------------

_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _unfilter(raw: bytes, width: int, height: int, channels: int, depth: int) -> bytearray:
    """Reverse PNG per-scanline filtering. Returns packed samples, no filter bytes."""
    bpp = max(1, (channels * depth) // 8)  # bytes per pixel, min 1 for sub-8-bit
    stride = (width * channels * depth + 7) // 8
    out = bytearray(stride * height)
    pos = 0
    for y in range(height):
        ftype = raw[pos]
        pos += 1
        line = bytearray(raw[pos : pos + stride])
        pos += stride
        if len(line) != stride:
            raise ImageError("truncated PNG scanline")
        base = y * stride
        prev = out[base - stride : base] if y else bytes(stride)

        if ftype == 0:
            pass
        elif ftype == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], upleft)) & 0xFF
        else:
            raise ImageError(f"unknown PNG filter type {ftype}")

        out[base : base + stride] = line
    return out


def _png_to_rgba_pure(data: bytes) -> tuple[int, int, bytes]:
    if not data.startswith(PNG_SIGNATURE):
        raise ImageError("not a PNG")

    pos = len(PNG_SIGNATURE)
    width = height = depth = color = 0
    interlace = 0
    idat = bytearray()
    palette = b""
    trns = b""
    seen_ihdr = False

    while pos + 8 <= len(data):
        (length,) = struct.unpack_from(">I", data, pos)
        ctype = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length  # incl. CRC

        if ctype == b"IHDR":
            width, height, depth, color, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", payload[:13]
            )
            seen_ihdr = True
        elif ctype == b"PLTE":
            palette = payload
        elif ctype == b"tRNS":
            trns = payload
        elif ctype == b"IDAT":
            idat += payload
        elif ctype == b"IEND":
            break

    if not seen_ihdr:
        raise ImageError("PNG has no IHDR")
    if interlace:
        raise ImageError("interlaced PNG not supported without Pillow")
    if color not in _CHANNELS:
        raise ImageError(f"unsupported PNG color type {color}")
    if depth not in (8, 16):
        raise ImageError(f"unsupported PNG bit depth {depth} without Pillow")
    if width <= 0 or height <= 0:
        raise ImageError("PNG has zero extent")

    channels = _CHANNELS[color]
    samples = _unfilter(zlib.decompress(bytes(idat)), width, height, channels, depth)

    step = depth // 8
    stride = width * channels * step
    rgba = bytearray(width * height * 4)

    for y in range(height):
        row = y * stride
        dst = y * width * 4
        for x in range(width):
            src = row + x * channels * step
            vals = [samples[src + c * step] for c in range(channels)]  # high byte if 16-bit
            if color == 0:
                r = g = b = vals[0]
                a = 255
            elif color == 4:
                r = g = b = vals[0]
                a = vals[1]
            elif color == 2:
                r, g, b = vals
                a = 255
            elif color == 6:
                r, g, b, a = vals
            else:  # palette
                idx = vals[0]
                off = idx * 3
                if off + 2 >= len(palette):
                    raise ImageError("PNG palette index out of range")
                r, g, b = palette[off], palette[off + 1], palette[off + 2]
                a = trns[idx] if idx < len(trns) else 255
            o = dst + x * 4
            rgba[o] = r
            rgba[o + 1] = g
            rgba[o + 2] = b
            rgba[o + 3] = a

    return width, height, bytes(rgba)


def png_to_rgba(data: bytes) -> tuple[int, int, bytes]:
    """Decode PNG to (width, height, RGBA bytes)."""
    Image = _pillow()
    if Image is not None:
        import io

        with Image.open(io.BytesIO(data)) as im:
            im = im.convert("RGBA")
            return im.width, im.height, im.tobytes()
    return _png_to_rgba_pure(data)


# ---------------------------------------------------------------------------
# PNG encode
# ---------------------------------------------------------------------------


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + ctype
        + payload
        + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
    )


def rgba_to_png(width: int, height: int, rgba: bytes) -> bytes:
    """Encode RGBA bytes as a PNG. Pillow is not required for this direction."""
    Image = _pillow()
    if Image is not None:
        import io

        im = Image.frombytes("RGBA", (width, height), rgba)
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=False)
        return buf.getvalue()

    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter: none
        raw += rgba[y * stride : (y + 1) * stride]

    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _chunk(b"IEND", b"")
    )


# ---------------------------------------------------------------------------
# Windows DIB
# ---------------------------------------------------------------------------


def _pixel_offset(dib: bytes, header_size: int, bit_count: int, compression: int) -> int:
    """Byte offset of the pixel array within a DIB, skipping any colour table."""
    offset = header_size
    if bit_count <= 8:
        (clr_used,) = struct.unpack_from("<I", dib, 32)
        offset += (clr_used or (1 << bit_count)) * 4
    elif compression == BI_BITFIELDS and header_size == 40:
        offset += 12  # three RGB masks follow a v3 header
    return offset


def _dib_to_png_pillow(dib: bytes) -> bytes | None:
    """Fast path: wrap the DIB in a BMP file header and let Pillow decode it.

    Worth the trouble because the pure-Python loop below is per-pixel, and a
    pasted 4K screenshot is eight million pixels.
    """
    Image = _pillow()
    if Image is None:
        return None
    try:
        import io

        (header_size,) = struct.unpack_from("<I", dib, 0)
        (bit_count,) = struct.unpack_from("<H", dib, 14)
        (compression,) = struct.unpack_from("<I", dib, 16)
        offset = _pixel_offset(dib, header_size, bit_count, compression)
        bmp = b"BM" + struct.pack("<IHHI", 14 + len(dib), 0, 0, 14 + offset) + dib
        with Image.open(io.BytesIO(bmp)) as im:
            im = im.convert("RGBA")
            return rgba_to_png(im.width, im.height, im.tobytes())
    except Exception:
        return None  # fall through to the pure decoder


def dib_to_png(dib: bytes) -> bytes:
    """Convert clipboard CF_DIB / CF_DIBV5 data to PNG."""
    if len(dib) < 40:
        raise ImageError("DIB too short")

    fast = _dib_to_png_pillow(dib)
    if fast is not None:
        return fast

    (header_size,) = struct.unpack_from("<I", dib, 0)
    width, height_raw = struct.unpack_from("<ii", dib, 4)
    (bit_count,) = struct.unpack_from("<H", dib, 14)
    (compression,) = struct.unpack_from("<I", dib, 16)

    top_down = height_raw < 0
    height = abs(height_raw)
    if width <= 0 or height == 0:
        raise ImageError("DIB has zero extent")
    if compression not in (BI_RGB, BI_BITFIELDS):
        raise ImageError(f"compressed DIB (compression={compression}) not supported")

    offset = _pixel_offset(dib, header_size, bit_count, compression)
    palette = dib[header_size:offset] if bit_count <= 8 else b""

    stride = ((width * bit_count + 31) // 32) * 4
    pixels = dib[offset:]
    if len(pixels) < stride * height:
        raise ImageError("DIB pixel data truncated")

    rgba = bytearray(width * height * 4)
    for y in range(height):
        src_row = y if top_down else (height - 1 - y)
        row = src_row * stride
        dst = y * width * 4
        for x in range(width):
            if bit_count == 32:
                s = row + x * 4
                b, g, r, a = pixels[s], pixels[s + 1], pixels[s + 2], pixels[s + 3]
                # Plenty of apps leave the alpha byte at zero; treat fully
                # transparent 32-bit DIBs as opaque rather than showing nothing.
                if a == 0:
                    a = 255
            elif bit_count == 24:
                s = row + x * 3
                b, g, r, a = pixels[s], pixels[s + 1], pixels[s + 2], 255
            elif bit_count == 8:
                idx = pixels[row + x] * 4
                b, g, r, a = palette[idx], palette[idx + 1], palette[idx + 2], 255
            elif bit_count in (1, 4):
                per = 8 // bit_count
                byte = pixels[row + x // per]
                shift = 8 - bit_count * (x % per + 1)
                idx = ((byte >> shift) & ((1 << bit_count) - 1)) * 4
                b, g, r, a = palette[idx], palette[idx + 1], palette[idx + 2], 255
            elif bit_count == 16:
                s = row + x * 2
                (v,) = struct.unpack_from("<H", pixels, s)
                r = ((v >> 10) & 0x1F) << 3
                g = ((v >> 5) & 0x1F) << 3
                b = (v & 0x1F) << 3
                a = 255
            else:
                raise ImageError(f"unsupported DIB bit depth {bit_count}")
            o = dst + x * 4
            rgba[o] = r
            rgba[o + 1] = g
            rgba[o + 2] = b
            rgba[o + 3] = a

    return rgba_to_png(width, height, bytes(rgba))


def _png_to_dib24_pillow(png: bytes) -> bytes | None:
    """Fast path: Pillow's BMP writer already emits a bottom-up 24-bit BI_RGB
    DIB; we only have to drop its 14-byte file header."""
    Image = _pillow()
    if Image is None:
        return None
    try:
        import io

        with Image.open(io.BytesIO(png)) as im:
            im = im.convert("RGBA")
            flat = Image.new("RGB", im.size, (255, 255, 255))
            flat.paste(im, mask=im.getchannel("A"))
            buf = io.BytesIO()
            flat.save(buf, format="BMP")
        data = buf.getvalue()
        (pixel_offset,) = struct.unpack_from("<I", data, 10)
        dib = bytearray(data[14:])
        # bfOffBits counted from the file start; the DIB alone must agree.
        if pixel_offset != 14 + 40 or len(dib) < 40:
            return None
        struct.pack_into("<I", dib, 20, len(dib) - 40)  # biSizeImage
        return bytes(dib)
    except Exception:
        return None


def png_to_dib24(png: bytes) -> bytes:
    """Convert PNG to a bottom-up 24-bit BI_RGB DIB for CF_DIB.

    24-bit with alpha flattened onto white is deliberate: a 32-bit DIB renders as
    a black rectangle in older apps that ignore the alpha channel. Callers should
    also publish the original PNG on the clipboard for apps that prefer it.
    """
    fast = _png_to_dib24_pillow(png)
    if fast is not None:
        return fast

    width, height, rgba = png_to_rgba(png)

    stride = ((width * 24 + 31) // 32) * 4
    pixels = bytearray(stride * height)
    for y in range(height):
        src = (height - 1 - y) * width * 4  # DIB rows run bottom-up
        dst = y * stride
        for x in range(width):
            s = src + x * 4
            r, g, b, a = rgba[s], rgba[s + 1], rgba[s + 2], rgba[s + 3]
            if a != 255:  # composite over white
                inv = 255 - a
                r = (r * a + 255 * inv) // 255
                g = (g * a + 255 * inv) // 255
                b = (b * a + 255 * inv) // 255
            o = dst + x * 3
            pixels[o] = b
            pixels[o + 1] = g
            pixels[o + 2] = r

    header = struct.pack(
        "<IiiHHIIiiII",
        40,             # biSize
        width,
        height,         # positive => bottom-up
        1,              # biPlanes
        24,             # biBitCount
        BI_RGB,
        len(pixels),    # biSizeImage
        0, 0,           # pixels-per-metre
        0, 0,           # biClrUsed / biClrImportant
    )
    return header + bytes(pixels)
