# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
# SPDX-FileCopyrightText: 2021 James Carr
#
# SPDX-License-Identifier: MIT

"""
`displayio.ondiskbitmap`
================================================================================

displayio for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams, James Carr

"""

from contextlib import suppress
from typing import Union, BinaryIO
from ._bitmap import _raise_deinited
from ._helpers import read_word
from ._colorconverter import ColorConverter
from ._colorspace import Colorspace
from ._palette import Palette

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


class OnDiskBitmap:
    # pylint: disable=too-many-instance-attributes
    """
    Loads values straight from disk. This minimizes memory use but can lead to much slower pixel
    load times. These load times may result in frame tearing where only part of the image is
    visible.

    .. code-block:: Python

        import board
        import displayio
        import time
        import pulseio

        board.DISPLAY.auto_brightness = False
        board.DISPLAY.brightness = 0
        splash = displayio.Group()
        board.DISPLAY.root_group = splash

        odb = displayio.OnDiskBitmap(\'/sample.bmp\')
        face = displayio.TileGrid(odb, pixel_shader=odb.pixel_shader)
        splash.append(face)
        # Wait for the image to load.
        board.DISPLAY.refresh(target_frames_per_second=60)

        # Fade up the backlight
        for i in range(100):
          board.DISPLAY.brightness = 0.01 * i
          time.sleep(0.05)

        # Wait forever
        while True:
          pass

    """

    def __init__(self, file: Union[str, BinaryIO]) -> None:
        """
        Create an OnDiskBitmap object with the given file.

        :param file file: The name of the bitmap file. The file stays open until
            `deinit()` or garbage collection. Unlike CircuitPython 11, Blinka also
            accepts a seekable file opened in binary mode for backwards compatibility.
            The caller remains responsible for closing a file it supplies.
        """

        self._owns_file = isinstance(file, str)
        if self._owns_file:
            file = open(file, "rb")  # pylint: disable=consider-using-with

        try:
            self._read_header(file)
        except BaseException:
            if self._owns_file:
                with suppress(OSError):
                    file.close()
            raise
        self._file = file

    def _read_header(self, file: BinaryIO) -> None:
        # pylint: disable=too-many-locals, too-many-branches, too-many-statements
        if not (file.readable() and file.seekable()):
            raise TypeError("file must be a file opened in byte mode")

        self._pixel_shader_base: Union[ColorConverter, Palette, None] = None

        try:
            file.seek(0)
            bmp_header = memoryview(file.read(138)).cast(
                "H"
            )  # cast as unsigned 16-bit int

            if len(bmp_header.tobytes()) != 138 or bmp_header.tobytes()[0:2] != b"BM":
                raise ValueError("Invalid BMP file")

            self._data_offset = read_word(bmp_header, 5)

            header_size = read_word(bmp_header, 7)
            bits_per_pixel = bmp_header[14]
            compression = read_word(bmp_header, 15)
            number_of_colors = read_word(bmp_header, 23)

            indexed = bits_per_pixel <= 8
            self._bitfield_compressed = compression == 3
            self._bits_per_pixel = bits_per_pixel
            self._width = read_word(bmp_header, 9)
            self._height = read_word(bmp_header, 11)

            self._pixel_shader_base = ColorConverter(
                input_colorspace=Colorspace.RGB888, dither=False
            )

            if bits_per_pixel == 16:
                if header_size >= 56 or self._bitfield_compressed:
                    self._r_bitmask = read_word(bmp_header, 27)
                    self._g_bitmask = read_word(bmp_header, 29)
                    self._b_bitmask = read_word(bmp_header, 31)
                else:
                    # No compression or short header mean 5:5:5
                    self._r_bitmask = 0x7C00
                    self._g_bitmask = 0x03E0
                    self._b_bitmask = 0x001F
            elif indexed:
                if number_of_colors == 0:
                    number_of_colors = 1 << bits_per_pixel

                palette = Palette(number_of_colors, dither=False)

                if number_of_colors > 1:
                    palette_size = number_of_colors * 4
                    palette_offset = 0xE + header_size

                    file.seek(palette_offset)

                    palette_data = memoryview(file.read(palette_size)).cast(
                        "I"
                    )  # cast as unsigned 32-bit int
                    if len(palette_data.tobytes()) != palette_size:
                        raise ValueError("Unable to read color palette data")

                    for i in range(number_of_colors):
                        # pylint: disable-next=protected-access
                        palette._set_color(i, palette_data[i])
                else:
                    palette._set_color(0, 0x000000)  # pylint: disable=protected-access
                    palette._set_color(1, 0xFFFFFF)  # pylint: disable=protected-access
                self._pixel_shader_base = palette
            elif header_size not in (12, 40, 108, 124):
                raise ValueError(
                    "Only Windows format, uncompressed BMP supported: "
                    f"given header size is {header_size}"
                )

            if bits_per_pixel == 8 and number_of_colors == 0:
                raise ValueError(
                    "Only monochrome, indexed 4bpp or 8bpp, and 16bpp or greater BMPs supported: "
                    f"{bits_per_pixel} bpp given"
                )

            bytes_per_pixel = (
                self._bits_per_pixel // 8 if (self._bits_per_pixel // 8) else 1
            )
            pixels_per_byte = 8 // self._bits_per_pixel
            if pixels_per_byte == 0:
                self._stride = self._width * bytes_per_pixel
                if self._stride % 4 != 0:
                    self._stride += 4 - self._stride % 4
            else:
                bit_stride = self._width * self._bits_per_pixel
                if bit_stride % 32 != 0:
                    bit_stride += 32 - bit_stride % 32
                self._stride = bit_stride // 8
        except IOError as error:
            raise OSError from error

    def deinit(self) -> None:
        """Release the file, closing it if this bitmap opened it.

        The bitmap can no longer be used. Areas of an attached TileGrid that redraw
        afterwards use color 0 through the grid's pixel shader. Remove the grid first
        to avoid this.
        """
        # Import at call time: the registry imports Group, which imports TileGrid.
        # pylint: disable-next=import-outside-toplevel, cyclic-import
        from ._lifecycle import _lock

        with _lock:
            file = self._file
            self._file = None
            if file is not None and self._owns_file:
                file.close()

    def __enter__(self) -> "OnDiskBitmap":
        """Return this bitmap for use in a context manager."""
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """Deinitialize when leaving the context."""
        self.deinit()

    @property
    def width(self) -> int:
        """
        Width of the bitmap. (read only)

        :type: int
        """

        if self._file is None:
            _raise_deinited()
        return self._width

    @property
    def height(self) -> int:
        """
        Height of the bitmap. (read only)

        :type: int
        """

        if self._file is None:
            _raise_deinited()
        return self._height

    @property
    def pixel_shader(self) -> Union[ColorConverter, Palette]:
        """
        The image's pixel_shader. The type depends on the underlying `Bitmap`'s structure. The
        pixel shader can be modified (e.g., to set the transparent pixel or, for paletted images,
        to update the palette)

        :type: Union[ColorConverter, Palette]
        """

        if self._file is None:
            _raise_deinited()
        return self._pixel_shader_base

    def _get_pixel(self, x: int, y: int) -> int:
        file = self._file
        if file is None or not (0 <= x < self.width and 0 <= y < self.height):
            return 0

        bytes_per_pixel = (
            self._bits_per_pixel // 8 if (self._bits_per_pixel // 8) else 1
        )
        pixels_per_byte = 8 // self._bits_per_pixel
        if pixels_per_byte == 0:
            location = (
                self._data_offset
                + (self.height - y - 1) * self._stride
                + x * bytes_per_pixel
            )
        else:
            location = (
                self._data_offset
                + (self.height - y - 1) * self._stride
                + x // pixels_per_byte
            )

        file.seek(location)
        pixel_data = file.read(bytes_per_pixel) if self._file is not None else b""
        if self._file is not None and len(pixel_data) == bytes_per_pixel:
            if bytes_per_pixel == 1:
                offset = (x % pixels_per_byte) * self._bits_per_pixel
                mask = (1 << self._bits_per_pixel) - 1
                return (pixel_data[0] >> ((8 - self._bits_per_pixel) - offset)) & mask
            if bytes_per_pixel == 2:
                pixel_data = pixel_data[0] | pixel_data[1] << 8
                if self._g_bitmask == 0x07E0:  # 565
                    red = (pixel_data & self._r_bitmask) >> 11
                    green = (pixel_data & self._g_bitmask) >> 5
                    blue = pixel_data & self._b_bitmask
                else:  # 555
                    red = (pixel_data & self._r_bitmask) >> 10
                    green = (pixel_data & self._g_bitmask) >> 4
                    blue = pixel_data & self._b_bitmask
                return red << 19 | green << 10 | blue << 3
            if bytes_per_pixel == 4 and self._bitfield_compressed:
                return pixel_data[0] | pixel_data[1] << 8 | pixel_data[2] << 16
            pixel = pixel_data[0] | pixel_data[1] << 8 | pixel_data[2] << 16
            if bytes_per_pixel == 4:
                pixel |= pixel_data[3] << 24
            return pixel
        return 0

    def _finish_refresh(self) -> None:
        pass
