"""インスタンスアイコンを端末向けハーフブロック文字で描画するウィジェット（エラー時は安全にフォールバック）。"""

from __future__ import annotations

from io import BytesIO
from typing import Optional

from rich.style import Style
from rich.text import Text
from textual.widgets import Static


def render_icon_halfblocks(
    image_bytes: bytes,
    *,
    width: int = 16,
    height_px: int = 16,
) -> Optional[Text]:
    """ラスター画像のバイト列を Rich Text のハーフブロック表現（`▀`/`▄`）へ変換する。

    Pillow が未導入の場合や画像デコードに失敗した場合は例外を送出せず `None` を返す。
    """
    try:
        from PIL import Image
    except ImportError:
        return None

    try:
        with Image.open(BytesIO(image_bytes)) as source_image:
            rgba_image = source_image.convert("RGBA")
            # 上下 2 ピクセルを 1 文字のハーフブロックへ詰めるため、縦ピクセル数を偶数に揃える
            target_height = max(2, height_px - (height_px % 2))
            resized_image = rgba_image.resize((width, target_height), Image.Resampling.LANCZOS)
            pixel_access = resized_image.load()

            if pixel_access is None:
                return None

            rendered_text = Text()

            for row_y in range(0, target_height, 2):
                for col_x in range(width):
                    top_red, top_green, top_blue, top_alpha = pixel_access[col_x, row_y]
                    bottom_red, bottom_green, bottom_blue, bottom_alpha = pixel_access[col_x, row_y + 1]
                    is_top_visible = top_alpha >= 64
                    is_bottom_visible = bottom_alpha >= 64

                    if is_top_visible and is_bottom_visible:
                        # 上下ともに不透明な場合は、前景色に上側・背景色に下側を割り当てた上ハーフブロックを描画する
                        rendered_text.append(
                            "▀",
                            style=Style(
                                color=f"rgb({top_red},{top_green},{top_blue})",
                                bgcolor=f"rgb({bottom_red},{bottom_green},{bottom_blue})",
                            ),
                        )
                    elif is_top_visible:
                        # 上側のみ不透明な場合は、背景透過の上ハーフブロックを描画する
                        rendered_text.append(
                            "▀",
                            style=Style(color=f"rgb({top_red},{top_green},{top_blue})"),
                        )
                    elif is_bottom_visible:
                        # 下側のみ不透明な場合は、背景透過の下ハーフブロックを描画する
                        rendered_text.append(
                            "▄",
                            style=Style(color=f"rgb({bottom_red},{bottom_green},{bottom_blue})"),
                        )
                    else:
                        # 上下ともに透明な場合は空白セルとして描画する
                        rendered_text.append(" ")

                if row_y + 2 < target_height:
                    rendered_text.append("\n")

            return rendered_text
    except Exception:
        return None


class InstanceIconWidget(Static):
    """Misskey インスタンスのアイコンまたはフォールバック文字列を表示するウィジェット。"""

    def set_icon_bytes(self, image_bytes: Optional[bytes], fallback_text: str) -> None:
        """アイコン画像のバイト列を描画し、未取得・変換失敗時はフォールバック文字列を表示する。"""
        if not image_bytes:
            self.update(Text(fallback_text, style="dim"))
            return

        rendered_icon = render_icon_halfblocks(image_bytes)

        if rendered_icon is not None:
            self.update(rendered_icon)
        else:
            self.update(Text(fallback_text, style="dim"))
