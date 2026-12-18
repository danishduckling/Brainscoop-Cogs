import os
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:
    Image = None


PURPLE = (150, 92, 245, 255)
DEEP_PURPLE = (96, 41, 201, 255)
CYAN = (45, 190, 245, 255)
BLUE = (40, 101, 232, 255)
GREEN = (65, 190, 135, 255)
AMBER = (235, 174, 76, 255)
CORAL = (237, 98, 108, 255)
OFF_WHITE = (245, 243, 250, 255)
LAVENDER_GREY = (185, 181, 202, 255)


class MusicLeagueRenderer:
    def __init__(self, asset_dir=None):
        self.asset_dir = asset_dir
        self._font_cache = {}

    def available(self):
        return Image is not None

    @staticmethod
    def open_image(data):
        if not MusicLeagueRenderer.available_static():
            return None
        try:
            return MusicLeagueRenderer._rgba(Image.open(BytesIO(data)))
        except (OSError, IOError):
            return None

    @staticmethod
    def available_static():
        return Image is not None

    def font(self, size, bold=False, condensed=False):
        if not self.available():
            raise RuntimeError("Pillow is not installed")
        key = (int(size), bold, condensed)
        if key in self._font_cache:
            return self._font_cache[key]
        names = []
        if condensed:
            names.append("DejaVuSansCondensed-Bold.ttf")
        if bold:
            names.extend(("DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"))
        names.extend(("DejaVuSans.ttf", "LiberationSans-Regular.ttf"))
        for name in names:
            try:
                font = ImageFont.truetype(name, int(size))
                self._font_cache[key] = font
                return font
            except (OSError, IOError):
                pass
        font = ImageFont.load_default()
        self._font_cache[key] = font
        return font

    @staticmethod
    def _rgba(image):
        if image.mode != "RGBA":
            return image.convert("RGBA")
        return image

    def _load_asset(self, filename):
        if not self.asset_dir:
            return None
        path = os.path.join(self.asset_dir, filename)
        if not os.path.isfile(path):
            return None
        try:
            return self._rgba(Image.open(path))
        except (OSError, IOError):
            return None

    @staticmethod
    def _gradient(size, top, bottom, horizontal=False):
        width, height = size
        image = Image.new("RGBA", size)
        pixels = image.load()
        for y in range(height):
            for x in range(width):
                position = (x / max(width - 1, 1)) if horizontal else (y / max(height - 1, 1))
                red = int(top[0] + (bottom[0] - top[0]) * position)
                green = int(top[1] + (bottom[1] - top[1]) * position)
                blue = int(top[2] + (bottom[2] - top[2]) * position)
                alpha = int(top[3] + (bottom[3] - top[3]) * position)
                pixels[x, y] = (red, green, blue, alpha)
        return image

    @staticmethod
    def _rounded(size, radius, fill):
        image = Image.new("RGBA", size, (0, 0, 0, 0))
        ImageDraw.Draw(image).rounded_rectangle(
            (0, 0, size[0], size[1]),
            radius=radius,
            fill=fill,
        )
        return image

    def _wrap(self, text, font, max_width, max_lines=None):
        text = " ".join(str(text or "").split())
        if not text:
            return []
        words = text.split(" ")
        lines = []
        line = ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if self._text_width(candidate, font) <= max_width:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = word
                if max_lines and len(lines) >= max_lines:
                    break
        if line and not (max_lines and len(lines) >= max_lines):
            lines.append(line)
        if max_lines and len(lines) > max_lines:
            lines = lines[:max_lines]
        if max_lines and len(lines) == max_lines:
            final = lines[-1]
            while final and self._text_width(final + "...", font) > max_width:
                final = final[:-1]
            lines[-1] = (final.rstrip() + "...") if final else "..."
        return lines

    @staticmethod
    def _text_width(text, font):
        box = font.getbbox(str(text))
        return box[2] - box[0]

    def _fit_text(self, text, max_width, max_height, start_size, min_size=24, bold=True):
        for size in range(int(start_size), int(min_size) - 1, -2):
            font = self.font(size, bold=bold)
            line_height = font.getbbox("Ag")[3] - font.getbbox("Ag")[1]
            lines = self._wrap(text, font, max_width)
            if len(lines) * line_height <= max_height:
                return font, lines
        font = self.font(min_size, bold=bold)
        return font, self._wrap(text, font, max_width, max_lines=max(1, max_height // 30))

    def _draw_text(self, draw, xy, text, font, fill=OFF_WHITE, anchor=None, stroke_width=0, stroke_fill=(0, 0, 0, 150)):
        draw.text(
            xy,
            str(text),
            font=font,
            fill=fill,
            anchor=anchor,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill,
        )

    def _draw_equalizer(self, draw, width, height, bottom=True):
        base_y = height - 38 if bottom else height // 2
        for index in range(18):
            x = 40 + index * 88
            bar_height = 18 + ((index * 17) % 72)
            if bottom:
                draw.rounded_rectangle(
                    (x, base_y - bar_height, x + 28, base_y),
                    radius=14,
                    fill=(150, 92, 245, 38),
                )

    def _background(self, name, size, fallback_top, fallback_bottom, horizontal=False):
        image = self._load_asset(os.path.join("backgrounds", name))
        if image is None:
            return self._gradient(size, fallback_top, fallback_bottom, horizontal=horizontal)
        if image.size != size:
            scale = max(size[0] / image.width, size[1] / image.height)
            resized = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
            left = (resized.width - size[0]) // 2
            top = (resized.height - size[1]) // 2
            image = resized.crop((left, top, left + size[0], top + size[1]))
        return image

    def _overlay(self, canvas, name, dest, width=None, opacity=1.0):
        image = self._load_asset(os.path.join("decorative", name))
        if image is None:
            return False
        if width:
            height = max(1, round(image.height * width / image.width))
            image = image.resize((width, height), Image.Resampling.LANCZOS)
        if opacity < 1.0:
            image.putalpha(image.getchannel("A").point(lambda value: int(value * opacity)))
        canvas.alpha_composite(image, dest=dest)
        return True

    def _add_brand_motifs(self, draw, width, height):
        for index in range(14):
            x = 80 + (index * 117) % width
            y = 60 + (index * 83) % height
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(45, 190, 245, 50))
        self._draw_equalizer(draw, width, height)

    def render_brand_header(self, playlist=False):
        if not self.available():
            return None
        name = "playlist-background.png" if playlist else "music-header.png"
        canvas = self._background(name, (1600, 520), (30, 20, 70, 255), (12, 12, 38, 255))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((320, 120, 1280, 400), 40, fill=(12, 10, 36, 120))
        title_font = self.font(96, bold=True)
        subtitle_font = self.font(64, bold=True, condensed=True)
        subtitle = "LISTENING PARTY" if playlist else "MUSIC LEAGUE"
        self._draw_text(draw, (800, 150), "BRAIN SCOOP", title_font, anchor="ma", stroke_width=3)
        self._draw_text(draw, (800, 285), subtitle, subtitle_font, anchor="ma", fill=(45, 190, 245, 255), stroke_width=2)
        return self._png_bytes(canvas)

    def render_theme_artwork(self, theme, week_start=None):
        if not self.available():
            return None
        canvas = self._background("theme-background.png", (1600, 700), (20, 18, 52, 255), (69, 38, 125, 255), horizontal=True)
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((60, 40, 1100, 600), 40, fill=(12, 10, 36, 130))
        self._draw_text(draw, (90, 70), "BRAIN SCOOP MUSIC LEAGUE", self.font(32, bold=True), fill=LAVENDER_GREY)
        self._draw_text(draw, (90, 150), "THIS WEEK'S THEME", self.font(48, bold=True), stroke_width=2)
        theme_text = str(theme or "Wildcard week")
        font, lines = self._fit_text(theme_text, 860, 360, 72, 36, bold=True)
        y = 250
        for line in lines:
            self._draw_text(draw, (90, y), line, font, stroke_width=3)
            y += font.getbbox("Ag")[3] - font.getbbox("Ag")[1] + 10
        if week_start:
            self._draw_text(draw, (90, 630), f"ROUND · {week_start}", self.font(28, bold=True), fill=(45, 190, 245, 255))
        return self._png_bytes(canvas)

    def _placeholder_artwork(self, size=(320, 320)):
        canvas = Image.new("RGBA", size, (40, 32, 78, 255))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((18, 18, size[0] - 18, size[1] - 18), 28, outline=(150, 92, 245, 255), width=5)
        note_x, note_y = size[0] // 2 - 35, size[1] // 2 - 55
        draw.ellipse((note_x - 30, note_y + 80, note_x + 35, note_y + 145), fill=(45, 190, 245, 255))
        draw.rectangle((note_x + 22, note_y - 20, note_x + 52, note_y + 105), fill=(45, 190, 245, 255))
        draw.polygon([(note_x + 22, note_y - 20), (note_x + 105, note_y + 5), (note_x + 105, note_y + 35), (note_x + 22, note_y + 10)], fill=(150, 92, 245, 255))
        return canvas

    @staticmethod
    def _cover(image, size):
        image = MusicLeagueRenderer._rgba(image)
        return image.resize(size, Image.Resampling.LANCZOS)

    def render_song_artwork(self, song, artwork=None):
        if not self.available():
            return None
        canvas = Image.new("RGBA", (1200, 400), (0, 0, 0, 0))
        art = self._cover(artwork, (320, 320)) if artwork is not None else self._placeholder_artwork()
        art_mask = Image.new("L", art.size, 0)
        ImageDraw.Draw(art_mask).rounded_rectangle((0, 0, 319, 319), radius=28, fill=255)
        art.putalpha(art_mask)
        shadow = Image.new("RGBA", art.size, (0, 0, 0, 0))
        shadow.alpha_composite(art)
        canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(8)), (52, 48))
        canvas.alpha_composite(art, (40, 40))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((390, 42, 1150, 358), 24, outline=(150, 92, 245, 150), width=3)
        draw.rounded_rectangle((390, 42, 398, 358), 4, fill=(45, 190, 245, 255))
        number = song.get("number")
        number_text = f"{int(number):02d}" if number is not None else ""
        if number_text:
            self._draw_text(draw, (430, 58), number_text, self.font(28, bold=True, condensed=True), fill=(45, 190, 245, 255))
        title_font, title_lines = self._fit_text(song.get("title") or "Unknown title", 700, 130, 54, 30)
        y = 108
        for line in title_lines:
            self._draw_text(draw, (430, y), line, title_font, stroke_width=2)
            y += title_font.getbbox("Ag")[3] - title_font.getbbox("Ag")[1] + 4
        artist_font = self.font(34, bold=True)
        artist_font, artist_lines = self._fit_text(song.get("artist") or "Unknown artist", 700, 70, 34, 24)
        y = 250
        for line in artist_lines[:2]:
            self._draw_text(draw, (430, y), line, artist_font, fill=(45, 190, 245, 255), stroke_width=1)
            y += 38
        album = song.get("album")
        if album:
            album_font, album_lines = self._fit_text(str(album), 700, 42, 24, 18)
            self._draw_text(draw, (430, 326), album_lines[0], album_font, fill=LAVENDER_GREY)
        return self._png_bytes(canvas)

    def render_voting_progress(self, allocated, maximum=7):
        if not self.available():
            return None
        canvas = Image.new("RGBA", (1200, 260), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        maximum = max(int(maximum), 0)
        allocated = max(0, min(int(allocated), maximum))
        remaining = maximum - allocated
        self._draw_text(draw, (40, 28), "YOUR VOTING PROGRESS", self.font(38, bold=True), stroke_width=2)
        self._draw_text(draw, (1160, 28), f"{allocated} / {maximum} POINTS", self.font(38, bold=True, condensed=True), anchor="ra", stroke_width=2)
        track = (70, 70, 70, 175)
        draw.rounded_rectangle((40, 92, 1160, 172), radius=40, fill=track, outline=(245, 243, 250, 80), width=3)
        if allocated:
            fill_width = 1120 * (allocated / maximum) if maximum else 0
            glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            glow_draw = ImageDraw.Draw(glow, "RGBA")
            glow_draw.rounded_rectangle((40, 92, 40 + fill_width, 172), radius=40, fill=(150, 92, 245, 120))
            glow = glow.filter(ImageFilter.GaussianBlur(12))
            canvas.alpha_composite(glow)
            draw = ImageDraw.Draw(canvas, "RGBA")
            draw.rounded_rectangle((40, 92, 40 + fill_width, 172), radius=40, fill=PURPLE)
            overlay = Image.new("RGBA", (max(1, int(fill_width)), 80), (45, 190, 245, 90))
            canvas.alpha_composite(overlay, (40, 92))
        self._draw_text(draw, (40, 208), f"{allocated} POINTS USED", self.font(26, bold=True), fill=LAVENDER_GREY)
        self._draw_text(draw, (1160, 208), f"{remaining} POINT{'S' if remaining != 1 else ''} REMAINING", self.font(26, bold=True), anchor="ra", fill=(45, 190, 245, 255))
        return self._png_bytes(canvas)

    def render_song_vote_indicator(self, title, allocated, maximum=3):
        if not self.available():
            return None
        canvas = Image.new("RGBA", (1000, 220), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        title_font, title_lines = self._fit_text(title or "Unknown title", 560, 90, 34, 24)
        y = 42
        for line in title_lines[:2]:
            self._draw_text(draw, (30, y), line, title_font, stroke_width=2)
            y += 40
        active = max(0, min(int(allocated), int(maximum)))
        for index in range(max(1, int(maximum))):
            center_x = 675 + index * 95
            center_y = 92
            if index < active:
                glow = Image.new("RGBA", (150, 150), (0, 0, 0, 0))
                glow_draw = ImageDraw.Draw(glow, "RGBA")
                glow_draw.ellipse((20, 20, 130, 130), fill=(150, 92, 245, 120))
                glow = glow.filter(ImageFilter.GaussianBlur(16))
                canvas.alpha_composite(glow, (center_x - 75, center_y - 75))
                draw = ImageDraw.Draw(canvas, "RGBA")
                fill = CYAN if index == active - 1 else PURPLE
            else:
                fill = (150, 92, 245, 70)
            draw.ellipse((center_x - 34, center_y - 34, center_x + 34, center_y + 34), fill=fill, outline=(245, 243, 250, 220), width=4)
        self._draw_text(draw, (30, 168), "CURRENT ALLOCATION", self.font(24, bold=True), fill=LAVENDER_GREY)
        self._draw_text(draw, (970, 168), f"{active} / {maximum} POINTS", self.font(26, bold=True, condensed=True), anchor="ra", fill=(45, 190, 245, 255))
        return self._png_bytes(canvas)

    def render_ballot(self, entries, maximum=7):
        if not self.available():
            return None
        canvas = Image.new("RGBA", (1200, 520), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        total = sum(int(entry.get("points", 0)) for entry in entries)
        total = min(total, maximum)
        self._draw_text(draw, (60, 40), "YOUR WEEKLY BALLOT", self.font(42, bold=True), stroke_width=2)
        self._draw_text(draw, (1140, 40), f"{total} / {maximum} POINTS", self.font(42, bold=True, condensed=True), anchor="ra", stroke_width=2)
        draw.rounded_rectangle((60, 110, 1140, 174), radius=32, fill=(70, 68, 90, 150), outline=(245, 243, 250, 90), width=3)
        if total:
            width = 1080 * (total / maximum)
            draw.rounded_rectangle((60, 110, 60 + width, 174), radius=32, fill=PURPLE)
        if not entries:
            self._draw_text(draw, (600, 280), "READY TO SPEND YOUR POINTS?", self.font(36, bold=True), anchor="ma", fill=LAVENDER_GREY)
            draw.line((500, 370, 700, 370), fill=(45, 190, 245, 160), width=5)
            return self._png_bytes(canvas)
        visible = sorted(entries, key=lambda entry: int(entry.get("points", 0)), reverse=True)[:5]
        y = 205
        for entry in visible:
            points = int(entry.get("points", 0))
            title = str(entry.get("title") or "Unknown title")
            artist = str(entry.get("artist") or "")
            title_font, title_lines = self._fit_text(title, 430, 44, 26, 20)
            self._draw_text(draw, (60, y), title_lines[0], title_font, stroke_width=1)
            if artist:
                self._draw_text(draw, (60, y + 34), artist[:48], self.font(18), fill=LAVENDER_GREY)
            draw.rounded_rectangle((520, y + 18, 1040, y + 42), radius=12, fill=(70, 68, 90, 150))
            proportional = 520 * (points / 3)
            draw.rounded_rectangle((520, y + 18, 520 + proportional, y + 42), radius=12, fill=CYAN if points == 3 else PURPLE)
            self._draw_text(draw, (1120, y + 22), f"{points}", self.font(30, bold=True, condensed=True), anchor="ra", fill=OFF_WHITE)
            y += 57
        if len(entries) > len(visible):
            self._draw_text(draw, (60, 490), f"+ {len(entries) - len(visible)} more entries — complete list below", self.font(20), fill=LAVENDER_GREY)
        return self._png_bytes(canvas)

    def render_winner(self, winner, artwork=None, week_start=None):
        if not self.available():
            return None
        canvas = self._background("winner-background.png", (1600, 900), (23, 16, 62, 255), (76, 35, 150, 255), horizontal=True)
        draw = ImageDraw.Draw(canvas, "RGBA")
        self._draw_text(draw, (800, 62), "BRAIN SCOOP MUSIC LEAGUE", self.font(34, bold=True), anchor="ma", fill=LAVENDER_GREY)
        self._draw_text(draw, (800, 112), "THE CROWD HAS SPOKEN", self.font(52, bold=True), anchor="ma", stroke_width=3)
        art = self._cover(artwork, (520, 520)) if artwork is not None else self._placeholder_artwork((520, 520))
        art_mask = Image.new("L", art.size, 0)
        ImageDraw.Draw(art_mask).rounded_rectangle((0, 0, art.width - 1, art.height - 1), radius=42, fill=255)
        art.putalpha(art_mask)
        canvas.alpha_composite(art, (120, 240))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.rounded_rectangle((760, 240, 1480, 710), 32, fill=(25, 18, 55, 155), outline=(45, 190, 245, 180), width=4)
        self._draw_text(draw, (820, 278), "1ST PLACE", self.font(38, bold=True), fill=(235, 174, 76, 255), stroke_width=1)
        title_font, title_lines = self._fit_text(winner.get("title") or "Unknown title", 620, 180, 62, 36)
        y = 350
        for line in title_lines:
            self._draw_text(draw, (820, y), line, title_font, stroke_width=3)
            y += title_font.getbbox("Ag")[3] - title_font.getbbox("Ag")[1] + 8
        artist = winner.get("artist")
        if artist:
            artist_font, artist_lines = self._fit_text(str(artist), 620, 60, 34, 24)
            self._draw_text(draw, (820, 548), artist_lines[0], artist_font, fill=(45, 190, 245, 255))
        score = int(winner.get("score", 0))
        self._draw_text(draw, (820, 620), f"{score} POINT{'S' if score != 1 else ''}", self.font(52, bold=True, condensed=True), fill=(235, 174, 76, 255), stroke_width=2)
        if week_start:
            self._draw_text(draw, (800, 820), f"ROUND · {week_start}", self.font(28, bold=True), anchor="ma", fill=LAVENDER_GREY)
        self._overlay(canvas, "trophy.png", (1360, 90), width=150)
        return self._png_bytes(canvas)

    def render_leaderboard(self, results, round_date=None, page=1, pages=1, start_rank=1):
        if not self.available():
            return None
        canvas = self._background("winner-background.png", (1400, 1100), (22, 18, 48, 255), (58, 31, 112, 255))
        draw = ImageDraw.Draw(canvas, "RGBA")
        self._draw_text(draw, (700, 58), "MUSIC LEAGUE LEADERBOARD", self.font(58, bold=True), anchor="ma", stroke_width=3)
        round_label = f"ROUND RESULTS · {round_date}" if round_date else "ROUND RESULTS"
        if pages > 1:
            round_label += f" · PAGE {page}/{pages}"
        self._draw_text(draw, (700, 130), round_label, self.font(30, bold=True), anchor="ma", fill=(45, 190, 245, 255))
        y = 210
        for rank, result in enumerate(results, start=start_rank):
            if rank == 1:
                accent, medal = (235, 174, 76, 255), "GOLD"
            elif rank == 2:
                accent, medal = (210, 216, 230, 255), "SILVER"
            elif rank == 3:
                accent, medal = (190, 125, 77, 255), "BRONZE"
            else:
                accent, medal = (150, 92, 245, 255), str(rank)
            row_height = 118 if rank <= 3 else 92
            draw.rounded_rectangle((90, y, 1310, y + row_height), radius=24, fill=(18, 16, 42, 190), outline=accent, width=3)
            medal_file = {1: "medal-gold.png", 2: "medal-silver.png", 3: "medal-bronze.png"}.get(rank)
            if not (medal_file and self._overlay(canvas, medal_file, (120, y + (row_height - 84) // 2), width=84)):
                self._draw_text(draw, (130, y + row_height // 2), medal if rank <= 3 else f"{rank:02d}", self.font(34 if rank <= 3 else 28, bold=True, condensed=True), anchor="lm", fill=accent)
            draw = ImageDraw.Draw(canvas, "RGBA")
            title_font, title_lines = self._fit_text(result.get("title") or "Unknown title", 760, row_height - 24, 34 if rank <= 3 else 28, 22)
            self._draw_text(draw, (280, y + 28), title_lines[0], title_font, stroke_width=1)
            artist = result.get("artist")
            if artist:
                self._draw_text(draw, (280, y + row_height - 38), str(artist)[:80], self.font(20), fill=LAVENDER_GREY)
            score = int(result.get("score", 0))
            self._draw_text(draw, (1270, y + row_height // 2), f"{score}", self.font(42, bold=True, condensed=True), anchor="rm", fill=accent)
            y += row_height + 18
            if y > 1040:
                break
        return self._png_bytes(canvas)

    def render_confirmation(self, status, heading, detail=None):
        if not self.available():
            return None
        canvas = Image.new("RGBA", (1000, 280), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        status = str(status).lower()
        color = GREEN if status == "success" else AMBER if status == "warning" else CORAL
        cx, cy = 130, 140
        draw.ellipse((55, 65, 205, 215), outline=color, width=10)
        if status == "success":
            draw.line((90, 140, 125, 175), fill=color, width=16)
            draw.line((125, 175, 175, 115), fill=color, width=16)
        elif status == "warning":
            draw.line((130, 95, 130, 155), fill=color, width=14)
            draw.ellipse((123, 175, 137, 189), fill=color)
        else:
            draw.line((95, 105, 165, 175), fill=color, width=14)
            draw.line((165, 105, 95, 175), fill=color, width=14)
        heading_font, heading_lines = self._fit_text(heading, 700, 120, 54, 30)
        y = 80
        for line in heading_lines:
            self._draw_text(draw, (240, y), line, heading_font, stroke_width=3)
            y += 58
        if detail:
            detail_font, detail_lines = self._fit_text(detail, 700, 70, 26, 18)
            self._draw_text(draw, (240, 190), detail_lines[0], detail_font, fill=LAVENDER_GREY)
        return self._png_bytes(canvas)

    def render_empty_state(self, heading, detail=None):
        if not self.available():
            return None
        canvas = Image.new("RGBA", (1200, 600), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.ellipse((460, 70, 740, 350), outline=(150, 92, 245, 150), width=8)
        for index in range(5):
            x = 520 + index * 38
            bar_height = 50 + ((index * 31) % 90)
            draw.rounded_rectangle((x, 300 - bar_height, x + 18, 300), radius=9, fill=(45, 190, 245, 180))
        heading_font, heading_lines = self._fit_text(heading, 1000, 120, 52, 30)
        y = 390
        for line in heading_lines:
            self._draw_text(draw, (600, y), line, heading_font, anchor="ma", stroke_width=3)
            y += 58
        if detail:
            detail_font, detail_lines = self._fit_text(detail, 900, 70, 28, 20)
            self._draw_text(draw, (600, 520), detail_lines[0], detail_font, anchor="ma", fill=LAVENDER_GREY)
        return self._png_bytes(canvas)

    @staticmethod
    def _png_bytes(image):
        output = BytesIO()
        image.save(output, format="PNG", optimize=True)
        output.seek(0)
        return output
