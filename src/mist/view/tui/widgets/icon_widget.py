"""Terminal half-block image renderer for instance icons (safe fallback on errors)."""

from __future__ import annotations

from io import BytesIO

from rich.style import Style
from rich.text import Text
from textual.widgets import Static


def render_icon_halfblocks(
    image_bytes: bytes,
    *,
    width: int = 16,
    height_px: int = 16,
) -> Text | None:
    """Decode raster image bytes into a Rich Text half-block mosaic (`▀`)."""
    try:
        from PIL import Image
    except ImportError:
        return None

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            rgba = img.convert("RGBA")
            # Ensure even vertical pixel count for upper/lower half-block pairs
            target_h = max(2, height_px - (height_px % 2))
            resized = rgba.resize((width, target_h), Image.Resampling.LANCZOS)
            pixels = resized.load()
            if pixels is None:
                return None

            out = Text()
            for y in range(0, target_h, 2):
                for x in range(width):
                    r1, g1, b1, a1 = pixels[x, y]
                    r2, g2, b2, a2 = pixels[x, y + 1]
                    top_visible = a1 >= 64
                    bot_visible = a2 >= 64
                    if top_visible and bot_visible:
                        out.append(
                            "▀",
                            style=Style(
                                color=f"rgb({r1},{g1},{b1})",
                                bgcolor=f"rgb({r2},{g2},{b2})",
                            ),
                        )
                    elif top_visible:
                        out.append("▀", style=Style(color=f"rgb({r1},{g1},{b1})"))
                    elif bot_visible:
                        out.append("▄", style=Style(color=f"rgb({r2},{g2},{b2})"))
                    else:
                        out.append(" ")
                if y + 2 < target_h:
                    out.append("\n")
            return out
    except Exception:
        return None


class InstanceIconWidget(Static):
    """Displays a Misskey instance icon in the terminal or a clean placeholder."""

    def set_icon_bytes(self, image_bytes: bytes | None, fallback_text: str) -> None:
        if not image_bytes:
            self.update(Text(fallback_text, style="dim"))
            return
        rendered = render_icon_halfblocks(image_bytes)
        if rendered is not None:
            self.update(rendered)
        else:
            self.update(Text(fallback_text, style="dim"))
