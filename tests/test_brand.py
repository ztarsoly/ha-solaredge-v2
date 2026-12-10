"""Tests for the integration's local brand images (brand/ folder)."""

import struct
from pathlib import Path

import pytest

BRAND_DIR = Path(__file__).parent.parent / "custom_components" / "solaredge_v2" / "brand"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
COLOR_TYPE_RGBA = 6


@pytest.mark.parametrize(
    ("name", "size"),
    [("icon.png", (256, 256)), ("icon@2x.png", (512, 512)), ("logo.png", (1263, 256))],
)
@pytest.mark.parametrize("prefix", ["", "dark_"])
def test_image_is_rgba_png(prefix: str, name: str, size: tuple[int, int]) -> None:
    """Home Assistant expects square icons; RGBA allows transparency."""
    header = (BRAND_DIR / (prefix + name)).read_bytes()[:26]
    assert header[:8] == PNG_SIGNATURE
    width, height, _depth, color_type = struct.unpack(">IIBB", header[16:26])
    assert (width, height) == size
    assert color_type == COLOR_TYPE_RGBA
