# -*- coding: utf-8 -*-
"""
Card Generator Helper

左に画像、右パネルに「テキスト / 名前 / ID / 日付」を配置した
引用カード風の画像を生成する。

レイアウトは以下の参考画像を基に採寸している:
    - 左: 画像 (右端は背景へフェード)
    - 右パネル中央: 本文テキスト
    - その下: やや小さく名前
    - 右パネル右上: 日付
    - 右パネル下部: 薄い色でID

本文/名前は Unicode 全般(絵文字含む)に対応。主フォント(日本語)に
無い文字は、絵文字ならカラー絵文字フォント、それ以外は広域カバレッジ
フォントへ文字単位でフォールバックする(fontTools でフォントの cmap を
見て判定。fontTools が無い環境では主フォント任せの旧動作にフォールバック)。

Usage:
    from helpers.card_generator import CardGenerator, CardContent

    generator = CardGenerator()
    image = generator.generate(CardContent(
        image_path="assets/IMG_0001.jpg",
        text="頭はたつるそっくり🔥",
        name="ゆが",
        card_id="Ue116bac6b14cb6561d6a2f5b977fd152",
    ))
    image.save("out.png")
"""

from __future__ import annotations

import platform
from dataclasses import dataclass
from datetime import date as _date
from pathlib import Path
from typing import BinaryIO, Dict, Iterator, List, Optional, Tuple, Union

from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:
    from fontTools.ttLib import TTFont as _FTFont
    _HAS_FONTTOOLS = True
except ImportError:
    _HAS_FONTTOOLS = False

# ファイルパスに加え、BytesIO 等のファイルライクオブジェクトも受け付ける
# (例: API から取得した画像バイナリをそのまま渡す場合)
PathLike = Union[str, Path, BinaryIO]

# ========== レイアウト定数 (1280x720 を基準に採寸) ==========

CANVAS_SIZE: Tuple[int, int] = (1280, 720)
LEFT_WIDTH = 500          # 左画像エリアの幅
FADE_WIDTH = 160          # 左画像の右端 → 背景色へのフェード幅
BG_COLOR = (0, 0, 0)

TEXT_COLOR = (255, 255, 255)
NAME_COLOR = (215, 215, 215)
ID_COLOR = (110, 110, 110)
DATE_COLOR = (170, 170, 170)

MAIN_FONT_SIZE = 52
NAME_FONT_SIZE = 24
ID_FONT_SIZE = 20
DATE_FONT_SIZE = 20

MARGIN = 24                 # キャンバス端からの共通余白
PANEL_PADDING = 40          # 右パネル内、テキストの左右余白
MAIN_TEXT_CENTER_Y = 337    # 本文テキストの中心Y
NAME_GAP = 34               # 本文と名前の間隔
ID_BOTTOM_MARGIN = 25       # ID のベースラインとキャンバス下端の距離

GLOW_COLOR = (255, 255, 255)
GLOW_BLUR_RADIUS = 6
GLOW_OPACITY = 90            # 0-255

# 絵文字フォントの固定ストライクサイズ探索候補 (Apple Color Emoji 実測値 +
# Noto Color Emoji でよく使われるサイズ)。要求サイズがビットマップ専用
# フォントの非対応サイズだった場合、ここから近い値を順に試す。
_EMOJI_STRIKE_HINTS = [20, 32, 40, 48, 64, 96, 109, 136, 160]


# ========== フォント探索 ==========

def _font_candidates() -> List[str]:
    """OSごとの日本語フォント候補パス(優先順)"""
    if platform.system() == "Darwin":
        return [
            "/System/Library/Fonts/ヒラギノ明朝 ProN.ttc",
            "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
    # Linux (本番サーバ想定)
    return [
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
    ]


def _emoji_font_candidates() -> List[str]:
    """カラー絵文字フォントの候補パス"""
    if platform.system() == "Darwin":
        return ["/System/Library/Fonts/Apple Color Emoji.ttc"]
    return [
        "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
        "/usr/share/fonts/noto/NotoColorEmoji.ttf",
        "/usr/share/fonts/google-noto-emoji/NotoColorEmoji.ttf",
    ]


def _fallback_font_candidates() -> List[str]:
    """絵文字ではないが主フォントに無い文字用の広域カバレッジフォント"""
    if platform.system() == "Darwin":
        return [
            "/Library/Fonts/Arial Unicode.ttf",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
    return [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ]


def _resolve_font_path(explicit: Optional[PathLike] = None) -> str:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise FileNotFoundError(f"指定されたフォントが見つかりません: {explicit}")
        return str(path)

    for candidate in _font_candidates():
        if Path(candidate).is_file():
            return candidate

    raise FileNotFoundError(
        "日本語フォントが見つかりませんでした。"
        "CardGenerator(font_path=...) で明示的にフォントパスを指定してください。"
    )


def _resolve_optional_font_path(candidates: List[str]) -> Optional[str]:
    """見つからなくても例外にしない版(絵文字/フォールバックフォント用)"""
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


# ========== 文字クラスタ分割 (絵文字のZWJ結合/異体字セレクタ対応) ==========

_VARIATION_SELECTORS = {0xFE0E, 0xFE0F}
_ZWJ = 0x200D
_SKIN_TONE_MIN, _SKIN_TONE_MAX = 0x1F3FB, 0x1F3FF


def _iter_clusters(text: str) -> Iterator[str]:
    """
    文字列を「描画単位」に分割する。

    ZWJ (👨‍👩‍👧‍👦 等) や異体字セレクタ (❤️ 等)、肌色修飾子で連結された
    絵文字シーケンスは、ひとまとまりの1クラスタとして扱う
    (バラバラに描画すると絵文字が分解されてしまうため)。
    それ以外は1文字 = 1クラスタ。
    """
    i = 0
    n = len(text)
    while i < n:
        start = i
        i += 1
        while i < n:
            cp = ord(text[i])
            prev_cp = ord(text[i - 1])
            if cp in _VARIATION_SELECTORS or _SKIN_TONE_MIN <= cp <= _SKIN_TONE_MAX:
                i += 1
                continue
            if prev_cp == _ZWJ or cp == _ZWJ:
                i += 1
                continue
            break
        yield text[start:i]


class _FontCoverage:
    """フォントの cmap (対応コードポイント集合) を遅延ロードして保持する"""

    def __init__(self, path: str):
        self.path = path
        self._cmap: Optional[set] = None
        self._attempted = False

    def _ensure_loaded(self) -> None:
        if self._attempted:
            return
        self._attempted = True
        if not _HAS_FONTTOOLS:
            return
        try:
            ft = _FTFont(self.path, fontNumber=0, lazy=True)
            cmap: set = set()
            for table in ft["cmap"].tables:
                try:
                    cmap.update(table.cmap.keys())
                except Exception:
                    continue
            ft.close()
            self._cmap = cmap
        except Exception:
            self._cmap = None

    def unknown(self) -> bool:
        """cmap を読めなかった(fontTools不在 or 読み込み失敗)"""
        self._ensure_loaded()
        return self._cmap is None

    def supports(self, codepoint: int) -> bool:
        self._ensure_loaded()
        return self._cmap is not None and codepoint in self._cmap


@dataclass
class CardContent:
    """カードに描画する内容"""

    image_path: PathLike
    text: str
    name: str
    card_id: str
    date: Optional[str] = None  # None の場合は今日の日付 (YYYY-MM-DD)

    def resolved_date(self) -> str:
        return self.date or _date.today().isoformat()


class CardGenerator:
    """左に画像、右にテキスト情報を配置したカード画像を生成する"""

    def __init__(
        self,
        font_path: Optional[PathLike] = None,
        canvas_size: Tuple[int, int] = CANVAS_SIZE,
        emoji_font_path: Optional[PathLike] = None,
        fallback_font_path: Optional[PathLike] = None,
    ):
        self.font_path = _resolve_font_path(font_path)
        self.canvas_size = canvas_size
        self._font_cache: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}

        self.emoji_font_path = (
            str(emoji_font_path) if emoji_font_path else _resolve_optional_font_path(_emoji_font_candidates())
        )
        self.fallback_font_path = (
            str(fallback_font_path) if fallback_font_path else _resolve_optional_font_path(_fallback_font_candidates())
        )

        self._coverage_cache: Dict[str, _FontCoverage] = {}
        self._emoji_font_cache: Dict[int, Optional[ImageFont.FreeTypeFont]] = {}
        self._emoji_glyph_cache: Dict[Tuple[str, int], Optional[Image.Image]] = {}

        # 幅計測専用のダミーキャンバス (実際の描画には使わない)
        self._measure_draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    # ---------- public API ----------

    def generate(self, content: CardContent) -> Image.Image:
        canvas = Image.new("RGB", self.canvas_size, BG_COLOR)

        self._paste_left_image(canvas, content.image_path)

        draw = ImageDraw.Draw(canvas)
        panel_left = LEFT_WIDTH
        panel_right = self.canvas_size[0]
        panel_center_x = (panel_left + panel_right) // 2
        max_text_width = (panel_right - panel_left) - PANEL_PADDING * 2

        # 本文テキスト (自動縮小あり)
        main_size, main_lines = self._fit_text(content.text, max_text_width, MAIN_FONT_SIZE)
        line_gap = 6
        line_height = sum(self._get_font(main_size).getmetrics())
        total_text_height = line_height * len(main_lines) + line_gap * (len(main_lines) - 1)
        y = MAIN_TEXT_CENTER_Y - total_text_height // 2
        for line in main_lines:
            self._draw_mixed_line(canvas, draw, panel_center_x, y, line, main_size, TEXT_COLOR, glow=True)
            y += line_height + line_gap

        # 名前 (本文の下、やや小さく)
        name_text = f"- {content.name}" if content.name else ""
        if name_text:
            name_size, name_text = self._fit_single_line(name_text, max_text_width, NAME_FONT_SIZE)
            name_y = y + NAME_GAP - line_gap
            self._draw_mixed_line(canvas, draw, panel_center_x, name_y, name_text, name_size, NAME_COLOR, glow=False)

        # 日付 (右上、パネル幅に収まるよう縮小。絵文字を含む想定は薄いので単一フォントで描画)
        max_date_width = self.canvas_size[0] - panel_left - PANEL_PADDING - MARGIN
        date_size, date_text = self._fit_single_line(content.resolved_date(), max_date_width, DATE_FONT_SIZE)
        draw.text(
            (panel_right - MARGIN, MARGIN),
            date_text,
            font=self._get_font(date_size),
            fill=DATE_COLOR,
            anchor="ra",
        )

        # ID (下部、薄い色で中央寄せ、収まらなければ縮小/省略)
        if content.card_id:
            id_size, id_text = self._fit_single_line(content.card_id, max_text_width, ID_FONT_SIZE)
            draw.text(
                (panel_center_x, self.canvas_size[1] - ID_BOTTOM_MARGIN),
                id_text,
                font=self._get_font(id_size),
                fill=ID_COLOR,
                anchor="ms",
            )

        return canvas

    def generate_to_file(self, content: CardContent, output_path: PathLike) -> Path:
        image = self.generate(content)
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(output_path)
        return output_path

    # ---------- internal: 左画像 ----------

    def _paste_left_image(self, canvas: Image.Image, image_path: PathLike) -> None:
        height = self.canvas_size[1]
        with Image.open(image_path) as src:
            src = src.convert("RGB")
            fitted = self._cover_resize(src, (LEFT_WIDTH, height))

        # 右端を背景色へフェードさせ、境界を馴染ませる
        fade = Image.new("L", (LEFT_WIDTH, height), 255)
        fade_draw = ImageDraw.Draw(fade)
        fade_start = LEFT_WIDTH - FADE_WIDTH
        for x in range(fade_start, LEFT_WIDTH):
            ratio = (x - fade_start) / FADE_WIDTH
            alpha = int(255 * (1 - ratio))
            fade_draw.line([(x, 0), (x, height)], fill=alpha)

        canvas.paste(fitted, (0, 0), mask=fade)

    @staticmethod
    def _cover_resize(image: Image.Image, size: Tuple[int, int]) -> Image.Image:
        """アスペクト比を保ったまま size を覆うようにリサイズ&中央クロップ"""
        target_w, target_h = size
        src_w, src_h = image.size
        scale = max(target_w / src_w, target_h / src_h)
        new_w, new_h = round(src_w * scale), round(src_h * scale)
        resized = image.resize((new_w, new_h), Image.LANCZOS)

        left = (new_w - target_w) // 2
        top = (new_h - target_h) // 2
        return resized.crop((left, top, left + target_w, top + target_h))

    # ---------- internal: フォント選択 ----------

    def _get_font(self, size: int) -> ImageFont.FreeTypeFont:
        key = (self.font_path, size)
        if key not in self._font_cache:
            self._font_cache[key] = ImageFont.truetype(self.font_path, size)
        return self._font_cache[key]

    def _font_for_kind(self, kind: str, size: int) -> ImageFont.FreeTypeFont:
        if kind == "fallback" and self.fallback_font_path:
            key = (self.fallback_font_path, size)
            if key not in self._font_cache:
                self._font_cache[key] = ImageFont.truetype(self.fallback_font_path, size)
            return self._font_cache[key]
        return self._get_font(size)

    def _coverage_for(self, path: str) -> _FontCoverage:
        cov = self._coverage_cache.get(path)
        if cov is None:
            cov = _FontCoverage(path)
            self._coverage_cache[path] = cov
        return cov

    def _primary_supports(self, codepoint: int) -> bool:
        cov = self._coverage_for(self.font_path)
        if cov.unknown():
            # cmap を読めない場合は今までどおり主フォント任せ
            # (fontTools 不在環境での後方互換)
            return True
        return cov.supports(codepoint)

    def _cluster_kind(self, cluster: str) -> str:
        """クラスタを描画するフォント種別を判定 ("text" | "emoji" | "fallback")"""
        if len(cluster) > 1:
            # ZWJ/異体字セレクタ/肌色修飾子で結合された絵文字シーケンス
            if self.emoji_font_path and self._coverage_for(self.emoji_font_path).supports(ord(cluster[0])):
                return "emoji"
            return "text"

        cp = ord(cluster)
        if self._primary_supports(cp):
            return "text"
        if self.emoji_font_path and self._coverage_for(self.emoji_font_path).supports(cp):
            return "emoji"
        if self.fallback_font_path and self._coverage_for(self.fallback_font_path).supports(cp):
            return "fallback"
        return "text"  # 最終手段: 主フォントで描画 (対応外なら tofu)

    # ---------- internal: 絵文字グリフ ----------

    def _emoji_font_for_size(self, size: int) -> Optional[ImageFont.FreeTypeFont]:
        if size in self._emoji_font_cache:
            return self._emoji_font_cache[size]

        font: Optional[ImageFont.FreeTypeFont] = None
        if self.emoji_font_path:
            # 可変フォントならそのまま size が通る。固定ストライクのビット
            # マップ専用フォント (Apple Color Emoji 等) は特定サイズしか
            # 受け付けないので、近い候補を順に試す。
            tried = [size] + sorted(_EMOJI_STRIKE_HINTS, key=lambda s: abs(s - size))
            for candidate_size in tried:
                try:
                    font = ImageFont.truetype(self.emoji_font_path, candidate_size)
                    break
                except Exception:
                    continue

        self._emoji_font_cache[size] = font
        return font

    def _render_emoji_glyph(self, cluster: str, size: int) -> Optional[Image.Image]:
        """絵文字クラスタを size x size の RGBA 画像として描画する(失敗時 None)"""
        key = (cluster, size)
        if key in self._emoji_glyph_cache:
            return self._emoji_glyph_cache[key]

        glyph: Optional[Image.Image] = None
        font = self._emoji_font_for_size(size)
        if font is not None:
            try:
                bbox = self._measure_draw.textbbox((0, 0), cluster, font=font, embedded_color=True)
                w = max(1, bbox[2] - bbox[0])
                h = max(1, bbox[3] - bbox[1])
                raw = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                gdraw = ImageDraw.Draw(raw)
                gdraw.text((-bbox[0], -bbox[1]), cluster, font=font, embedded_color=True)
                glyph = raw if raw.size == (size, size) else raw.resize((size, size), Image.LANCZOS)
            except Exception:
                glyph = None

        self._emoji_glyph_cache[key] = glyph
        return glyph

    # ---------- internal: 行レイアウト/計測 ----------

    def _layout_line(self, text: str, size: int) -> List[Tuple[str, str, float]]:
        """(クラスタ, 種別, 幅) のリストを組み立てる"""
        layout = []
        for cluster in _iter_clusters(text):
            kind = self._cluster_kind(cluster)
            width = self._cluster_width(cluster, kind, size)
            layout.append((cluster, kind, width))
        return layout

    def _cluster_width(self, cluster: str, kind: str, size: int) -> float:
        if kind == "emoji" and self._emoji_font_for_size(size) is not None:
            return float(size)
        effective_kind = "text" if kind == "emoji" else kind
        font = self._font_for_kind(effective_kind, size)
        return self._measure_draw.textlength(cluster, font=font)

    def _measure(self, text: str, size: int) -> float:
        return sum(w for _, _, w in self._layout_line(text, size))

    def _fit_text(
        self,
        text: str,
        max_width: int,
        base_size: int,
        min_size: int = 28,
        floor_size: int = 16,
        max_lines: int = 3,
    ) -> Tuple[int, List[str]]:
        """
        指定幅に収まるようフォントサイズを縮小する。
        1行で収まらない場合は複数行に折り返し、それでも収まらなければ
        フォントサイズをさらに落とし、最終的には末尾を省略記号で切り詰める。
        """
        size = base_size
        while size >= min_size:
            if self._measure(text, size) <= max_width:
                return size, [text]
            size -= 2

        size = min_size
        while size >= floor_size:
            lines = self._wrap_by_char(text, size, max_width)
            if len(lines) <= max_lines:
                return size, lines
            size -= 2

        lines = self._wrap_by_char(text, floor_size, max_width)[:max_lines]
        if lines:
            lines[-1] = self._truncate_with_ellipsis(lines[-1], floor_size, max_width)
        return floor_size, lines

    def _fit_single_line(
        self,
        text: str,
        max_width: int,
        base_size: int,
        min_size: int = 14,
    ) -> Tuple[int, str]:
        """1行専用: 収まるまで縮小し、最小サイズでも収まらなければ省略記号で切り詰める"""
        size = base_size
        while size >= min_size:
            if self._measure(text, size) <= max_width:
                return size, text
            size -= 1

        return min_size, self._truncate_with_ellipsis(text, min_size, max_width)

    def _wrap_by_char(self, text: str, size: int, max_width: int) -> List[str]:
        """クラスタ単位での折り返し(絵文字シーケンスを分断しない)"""
        lines: List[str] = []
        current = ""
        current_width = 0.0
        for cluster, _kind, w in self._layout_line(text, size):
            if current and current_width + w > max_width:
                lines.append(current)
                current = cluster
                current_width = w
            else:
                current += cluster
                current_width += w
        if current:
            lines.append(current)
        return lines or [""]

    def _truncate_with_ellipsis(self, text: str, size: int, max_width: int) -> str:
        if not text:
            return text
        truncated = text
        while truncated and self._measure(truncated + "…", size) > max_width:
            truncated = truncated[:-1]
        return (truncated + "…") if truncated != text else text

    # ---------- internal: 描画 ----------

    def _draw_mixed_line(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        center_x: int,
        y: int,
        text: str,
        size: int,
        color: Tuple[int, int, int],
        glow: bool = True,
    ) -> None:
        """中央揃えで1行分を描画する。絵文字クラスタはカラー絵文字フォントで、
        それ以外は主フォント/フォールバックフォントで描画する。"""
        ascent, _descent = self._get_font(size).getmetrics()
        layout = self._layout_line(text, size)
        total_width = sum(w for _, _, w in layout)

        x = center_x - total_width / 2
        for cluster, kind, w in layout:
            if kind == "emoji":
                glyph = self._render_emoji_glyph(cluster, size)
                if glyph is not None:
                    paste_y = int(y + max(0, (ascent - size) / 2))
                    canvas.paste(glyph, (int(x), paste_y), glyph)
                    x += w
                    continue
                kind = "text"  # 絵文字描画に失敗 -> 通常フォントでベストエフォート

            font = self._font_for_kind(kind, size)
            if glow:
                self._draw_glow_text(canvas, draw, (x, y), cluster, font, color, anchor="la")
            else:
                draw.text((x, y), cluster, font=font, fill=color, anchor="la")
            x += w

    def _draw_glow_text(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        position: Tuple[float, float],
        text: str,
        font: ImageFont.FreeTypeFont,
        color: Tuple[int, int, int],
        anchor: str = "la",
    ) -> None:
        """ソフトな光彩(グロー)付きでテキストを描画する"""
        glow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        glow_draw = ImageDraw.Draw(glow_layer)
        glow_draw.text(position, text, font=font, fill=(*GLOW_COLOR, GLOW_OPACITY), anchor=anchor)
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(GLOW_BLUR_RADIUS))

        canvas.paste(Image.new("RGB", canvas.size, color), (0, 0), mask=glow_layer.split()[3])
        draw.text(position, text, font=font, fill=color, anchor=anchor)
