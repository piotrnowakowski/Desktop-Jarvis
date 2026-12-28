# /// script
# requires-python = ">=3.11"
# dependencies = ["ziglang", "pillow", "numpy"]
# ///
"""Ekran zegarka (esphome/glass.h) na komputerze: ten sam kod C++, bez zegarka.

    uv run --script testy/ekran.py                 # test: rysowanie samych zmian daje to samo co rysowanie całości
    uv run --script testy/ekran.py film PLIK.mp4   # rozmowa od zegara do zegara jako film (wymaga ffmpeg)
    uv run --script testy/ekran.py klatki PLIK.png 1.2 3.5 ...   # wybrane sekundy tej rozmowy obok siebie
"""
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.request

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ESP = pathlib.Path(__file__).resolve().parents[1] / "esphome"
SIZE, FPS = 466, 30

# Tylko to, czego glass.h używa z czcionek ESPHome.
FONT_H = """
#pragma once
#include <cstdint>
namespace esphome::font {
struct Glyph { uint32_t code_point; const uint8_t *data; int advance, offset_x, offset_y, width, height; };
struct Font {
  const Glyph *glyphs; int count, height;
  const Glyph *find_glyph(uint32_t c) const {
    for (int i = 0; i < count; i++) if (glyphs[i].code_point == c) return &glyphs[i];
    return nullptr;
  }
  int get_height() const { return height; }
};
}
"""
PROGRAM = r"""
#undef NDEBUG
#include <cassert>
#include <cstdio>
#include <memory>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif
#include "glass.h"
#include "fonts.inc"
static uint16_t screen[466 * 466], strip[466 * Glass::ROWS], whole[466 * 466];
int main(int argc, char **argv) {
  const bool check = argc > 1;
#ifdef _WIN32
  _setmode(1, _O_BINARY);
#endif
  auto g = std::make_unique<Glass>();
  assert(g->setup(&big, &middle, &small, &clock_font, &label));
  g->set_clock("21:37", "JARVIS");
  long sent = 0, frames = 0;
  uint32_t ms = 1000;
  auto run = [&](float seconds, auto level) {
    for (int i = 0; i < seconds * 30; i++, ms += 33) {
      g->frame(ms, level(i / 30.0f));
      for (int s = 0; s < Glass::STRIPS; s++) {
        Glass::Span spans[3];
        const int y = s * Glass::ROWS, rows = std::min(Glass::ROWS, 466 - y), n = g->spans(s, spans);
        for (int k = 0; k < n; k++) {
          const int w = spans[k].x1 - spans[k].x0;
          assert(spans[k].x0 >= 0 && spans[k].x1 <= 466 && w > 0 && spans[k].x0 % 2 == 0 && w % 2 == 0);
          assert(k == 0 || spans[k].x0 >= spans[k - 1].x1);
          g->render(strip, spans[k].x0, spans[k].x1, y, rows);
          for (int r = 0; r < rows; r++) memcpy(screen + (y + r) * 466 + spans[k].x0, strip + r * w, w * 2);
          sent += w * rows;
        }
      }
      frames++;
      if (check) {
        for (int y = 0; y < 466; y += Glass::ROWS)
          g->render(whole + y * 466, 0, 466, y, std::min(Glass::ROWS, 466 - y));
        for (int p = 0; p < 466 * 466; p++)
          if (whole[p] != screen[p]) { fprintf(stderr, "klatka %ld: stary piksel %d,%d\n", frames, p % 466, p / 466); return exit(1); }
      } else {
        fwrite(screen, 2, 466 * 466, stdout);
      }
    }
  };
  auto quiet = [](float) { return 0.0f; };
  auto voice = [](float t) {
    const float word = std::fabs(sinf(t * 5.1f)) * (0.55f + 0.45f * sinf(t * 1.7f + 1));
    return fmodf(t, 2.6f) > 2.3f ? 0.0f : word;
  };
  run(2.0f, quiet);
  g->show(Glass::LISTEN);
  run(3.0f, voice);
  g->show(Glass::THINK);
  run(0.6f, quiet);
  g->show(Glass::THINK, "Jaka będzie jutro pogoda we Wrocławiu?");
  run(3.0f, quiet);
  g->show(Glass::SPEAK);
  run(1.0f, voice);
  g->show(Glass::SPEAK, "Jutro we Wrocławiu będzie pochmurno, około siedmiu stopni. Po południu może "
                        "popadać, więc weź parasol. Wieczorem się przejaśni i zrobi się chłodniej.");
  run(11.0f, voice);
  g->show(Glass::DONE);
  g->show(Glass::CLOCK);  // tak robi jarvis.yaml: nasłuch rusza od razu
  run(3.0f, quiet);
  g->show(Glass::ERROR, "Błąd: brak połączenia z serwerem");
  run(3.0f, quiet);
  g->set_clock("21:38", "wyciszony");
  g->show(Glass::CLOCK);
  run(2.0f, quiet);
  if (check) {
    // Najcieńsza i najszersza wstęga, także przy nagłym przejściu w ciszę.
    g->show(Glass::LISTEN);
    run(1.0f, quiet);
    run(2.0f, [](float) { return 1.0f; });
    run(1.0f, quiet);
    // Nagłe zmiany w środku przejść, pusty tekst i słowo szersze niż ekran.
    const char *texts[] = {"", "Tak.", "Najnieprawdopodobniejszekonstantynopolitańczykowianeczka tak", "a b c d e f g h i j"};
    for (int i = 0; i < 60; i++) {
      g->show((Glass::Scene) (i * 7 % 6), texts[i % 4]);
      run(0.05f + i % 5 * 0.13f, voice);
    }
  }
  fprintf(stderr, "OK, %ld klatek, srednio %.0f%% ekranu na klatke\n", frames, 100.0 * sent / frames / (466 * 466));
}
"""


def ttf(waga, katalog):
    css = f"https://fonts.googleapis.com/css2?family=Figtree:wght@{waga}"
    url = re.search(r"url\((https://fonts\.gstatic\.com/[^)]+)\)", urllib.request.urlopen(css, timeout=30).read().decode())[1]
    cel = katalog / f"{waga}.ttf"
    cel.write_bytes(urllib.request.urlopen(url, timeout=30).read())
    return cel


def czcionka(nazwa, plik, rozmiar, znaki):
    """Glify w układzie ESPHome z bpp: 4: półbajty bez wyrównywania wierszy."""
    f = ImageFont.truetype(str(plik), rozmiar)
    gora, dol = f.getmetrics()
    dane, glify = bytearray(), []
    for z in sorted(set(znaki)):
        x0, y0, x1, y1 = f.getbbox(z)
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        obraz = Image.new("L", (w, h))
        ImageDraw.Draw(obraz).text((-x0, -y0), z, font=f, fill=255)
        p = [v >> 4 for v in obraz.tobytes()] + [0]
        glify.append(f"{{{ord(z)}, d_{nazwa} + {len(dane)}, {round(f.getlength(z))}, {x0}, {y0}, {w}, {h}}}")
        dane += bytes(p[i] << 4 | p[i + 1] for i in range(0, w * h, 2))
    return (f"static const uint8_t d_{nazwa}[] = {{{','.join(map(str, dane))}}};\n"
            f"static const esphome::font::Glyph g_{nazwa}[] = {{{','.join(glify)}}};\n"
            f"static esphome::font::Font {nazwa}{{g_{nazwa}, {len(glify)}, {gora + dol}}};\n")


def program(t):
    yaml = (ESP / "jarvis.yaml").read_text("utf-8")
    naglowek = t / "esphome/components/font/font.h"
    naglowek.parent.mkdir(parents=True)
    naglowek.write_text(FONT_H, "utf-8")
    litery = "".join(map(chr, range(32, 127))) + "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ…„”–°"
    pliki, inc = {}, ""
    for nazwa, ident, znaki in (("big", "font_big", litery), ("middle", "font_middle", litery), ("small", "font_small", litery),
                                ("clock_font", "font_clock", "0123456789:-"), ("label", "font_label", "JARVISwyciszon")):
        waga, rozmiar = re.search(rf'Figtree@(\d+)"\s+id: {ident}\s+size: (\d+)', yaml).groups()
        pliki.setdefault(waga, None)
        pliki[waga] = pliki[waga] or ttf(waga, t)
        inc += czcionka(nazwa, pliki[waga], int(rozmiar), znaki)
    (t / "fonts.inc").write_text(inc, "utf-8")
    (t / "p.cpp").write_text(PROGRAM, "utf-8")
    subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++20", "-O2", "-I", t, "-I", ESP, t / "p.cpp", "-o", t / "p.exe"], check=True)
    return t / "p.exe"


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
    exe = program(pathlib.Path(t))
    if len(sys.argv) < 2:
        subprocess.run([exe, "test"], check=True)
        sys.exit()
    surowe = subprocess.run([exe], stdout=subprocess.PIPE, check=True).stdout
    px = np.frombuffer(surowe, ">u2").reshape(-1, SIZE, SIZE)
    rgb = np.stack([(px >> 11) * 255 // 31, (px >> 5 & 63) * 255 // 63, (px & 31) * 255 // 31], -1).astype(np.uint8)
    if sys.argv[1] == "film":
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{SIZE}x{SIZE}", "-r", str(FPS),
                        "-i", "-", "-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", sys.argv[2]], input=rgb.tobytes(), check=True)
    else:
        wybrane = [rgb[min(int(float(s) * FPS), len(rgb) - 1)] for s in sys.argv[3:]]
        kolumny = min(4, len(wybrane))
        wybrane += [np.zeros_like(rgb[0])] * (-len(wybrane) % kolumny)
        Image.fromarray(np.vstack([np.hstack(wybrane[i:i + kolumny]) for i in range(0, len(wybrane), kolumny)])).save(sys.argv[2])
