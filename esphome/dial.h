// Ekran spoczynkowy: tarcza w stylu Jarvisa z wirującymi łukami i zegarem.
// Pierścienie powstają we współrzędnych biegunowych (promień × kąt), a tablica index_
// przekłada je na piksele okrągłego ekranu.
#pragma once
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#ifdef ESP_PLATFORM
#include "esp_heap_caps.h"
#define DIAL_ALLOC(size) heap_caps_malloc(size, MALLOC_CAP_SPIRAM)
#else
#define DIAL_ALLOC(size) malloc(size)
#endif

// Domyślne -Os zauważalnie spowalnia animację.
#pragma GCC push_options
#pragma GCC optimize("O3")

class Dial {
 public:
  static constexpr int SIZE = 466, TEXT_W = 320, TEXT_H = 190;

  // Przygotowuje klatkę dla chwili ms. Zwraca false, gdy brakuje pamięci.
  // text: biały lub szary napis na czarnym tle (RGB565, TEXT_W × TEXT_H);
  // (text_x, text_y) to jego lewy górny róg na ekranie.
  bool prepare(uint32_t ms, const uint16_t *text, int text_x, int text_y) {
    if (!ready_ && !init_())
      return false;
    text_ = text;
    text_x_ = text_x;
    text_y_ = text_y;
    memset(polar_, 0, (ROWS + 1) * A);
    // Powolne „oddychanie” promienia chroni AMOLED przed wypaleniem.
    const int edge = 227 + lroundf(3 * sinf((ms % 240000) * (TAU / 240000)));
    for (int d = -9; d <= 3; d++)
      memset(row_(edge + d), d < -2 ? 130 + d * 13 : d < 1 ? 225 : 110, A);
    arcs_(edge - 19, 6, 3, 235, 215, ms / 22);
    ticks_(edge - 42, 16, ms / 160);
    arcs_(edge - 51, 3, 2, 330, 140, -(int) (ms / 40) - 1);
    return true;
  }

  // Wypełnia wiersze [y, y + rows) gotowej klatki pikselami RGB565 (big endian).
  void render(uint16_t *out, int y, int rows) const {
    const uint32_t *index = index_ + y * SIZE;
    for (int i = 0; i < rows * SIZE; i++)
      out[i] = palette_[polar_[index[i]]];
    for (int row = y; row < y + rows; row++) {
      const int ty = row - text_y_;
      if (ty < 0 || ty >= TEXT_H)
        continue;
      uint16_t *px = out + (row - y) * SIZE + text_x_;
      for (int x = 0; x < TEXT_W; x++) {
        // Zielona składowa RGB565 (0–63) to krycie; napis jaśnieje ku dołowi.
        const int m = text_[ty * TEXT_W + x] >> 5 & 0x3F;
        if (m)
          px[x] = palette_[(135 + ty * 3 / 4) * m / 63];
      }
    }
  }

 protected:
  // Pierścienie zajmują promienie od FIRST do FIRST + ROWS; reszta jest czarna.
  static constexpr int A = 1024, FIRST = 168, ROWS = 66;
  static constexpr float TAU = 6.2831853f;

  uint8_t *row_(int r) { return polar_ + (r - FIRST) * A; }

  void arcs_(int r, int thick, int count, int length, uint8_t heat, int turn) {
    for (int k = 0; k < count; k++)
      for (int i = 0; i < length; i++) {
        // Ogon łuku gaśnie, więc widać kierunek ruchu.
        const uint8_t h = heat * (turn < 0 ? length - i : i) / length;
        for (int j = 0; j < thick; j++)
          row_(r + j)[(turn + k * A / count + i) & (A - 1)] = h;
      }
  }

  void ticks_(int r, int thick, int turn) {
    for (int k = 0; k < 64; k++)
      for (int i = 0; i < 5; i++)
        for (int j = k % 8 ? thick / 2 : 0; j < thick; j++)
          row_(r + j)[(turn + k * 16 + i) & (A - 1)] = k % 8 ? 75 : 170;
  }

  bool init_() {
    if (failed_)
      return false;
    index_ = (uint32_t *) DIAL_ALLOC(SIZE * SIZE * sizeof(uint32_t));
    polar_ = (uint8_t *) DIAL_ALLOC((ROWS + 1) * A);
    if (!index_ || !polar_) {
      failed_ = true;
      return false;
    }
    for (int y = 0; y < SIZE; y++)
      for (int x = 0; x < SIZE; x++) {
        const float dx = x - (SIZE - 1) / 2.0f, dy = y - (SIZE - 1) / 2.0f;
        const int r = lroundf(sqrtf(dx * dx + dy * dy)) - FIRST;
        const int a = (int) ((atan2f(dy, dx) / TAU + 1) * A) & (A - 1);
        index_[y * SIZE + x] = (r >= 0 && r < ROWS ? r : ROWS) * A + a;  // wiersz ROWS jest czarny
      }
    // Paleta żaru: czerń, ciemna czerwień, pomarańcz, żółć.
    for (int i = 0; i < 256; i++) {
      const int r = channel_(i, 0, 170, 1.5f, 255), g = channel_(i, 60, 255, 1.7f, 225), b = channel_(i, 185, 255, 1.5f, 120);
      palette_[i] = __builtin_bswap16((r >> 3) << 11 | (g >> 2) << 5 | b >> 3);
    }
    return ready_ = true;
  }

  static int channel_(int i, int from, int to, float gamma, int max) {
    if (i <= from)
      return 0;
    return i >= to ? max : (int) (max * powf((i - from) / (float) (to - from), gamma));
  }

  uint32_t *index_{nullptr};
  uint8_t *polar_{nullptr};
  const uint16_t *text_{nullptr};
  int text_x_{0}, text_y_{0};
  uint16_t palette_[256];
  bool ready_{false}, failed_{false};
};
#pragma GCC pop_options

inline Dial dial;
