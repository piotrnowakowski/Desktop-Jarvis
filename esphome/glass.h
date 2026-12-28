// Ekran Jarvisa w stylu „liquid glass”: szklana krawędź rozszczepiająca światło, wstęga głosu,
// słowa wynurzające się z rozmycia, fala i kometa przy myśleniu, zielony i czerwony finał.
//
// Światło ma dwa kanały o trochę przesuniętych kształtach, ciepły i zimny: gdzie się pokrywają, jest białe,
// a na brzegach zostaje pomarańczowy i niebieski, jak w szkle. Klatka powstaje wiersz po wierszu
// i tylko tam, gdzie coś się zmieniło, bo czarny środek nic nie kosztuje.
// Bez zależności od układu: ten sam kod rysuje podgląd na komputerze (testy/ekran.py).
#pragma once
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>
#include "esphome/components/font/font.h"
#ifdef ESP_PLATFORM
#include "esp_heap_caps.h"
#define GLASS_ALLOC(size) heap_caps_malloc(size, MALLOC_CAP_SPIRAM)
#else
#define GLASS_ALLOC(size) malloc(size)
#endif

// Domyślne -Os zauważalnie spowalnia animację.
#pragma GCC push_options
#pragma GCC optimize("O3")

class Glass {
 public:
  using Font = esphome::font::Font;
  static constexpr int SIZE = 466, ROWS = 18, STRIPS = (SIZE + ROWS - 1) / ROWS;
  enum Scene : uint8_t { CLOCK, LISTEN, THINK, SPEAK, DONE, ERROR };
  struct Span {
    int x0, x1;
  };

  // Zmiany sceny przychodzą z pętli głównej, a klatki liczy osobne zadanie.
  void show(Scene scene, const std::string &text = "") {
    std::lock_guard<std::mutex> lock(this->mutex_);
    if (scene == DONE) {
      this->finish_ = true;  // znak pokaże się, choć nasłuch i zegar ruszają od razu; potem sam ustąpi
      scene = CLOCK;
    }
    this->want_ = scene;
    this->want_text_ = text;
    this->changed_ = true;
  }
  bool listening() const { return this->want_ == LISTEN; }
  void set_clock(const std::string &time, const std::string &label) {
    std::lock_guard<std::mutex> lock(this->mutex_);
    this->time_ = time;
    this->label_ = label;
    this->clock_changed_ = true;
  }
  // big, middle i small to rozmiary tekstu rozmowy: im dłuższy tekst, tym mniejszy.
  bool setup(Font *big, Font *middle, Font *small, Font *clock, Font *label) {
    this->fonts_[0] = big;
    this->fonts_[1] = middle;
    this->fonts_[2] = small;
    this->clock_font_ = clock;
    this->label_font_ = label;
    this->polar_ = (uint16_t *) GLASS_ALLOC(HALF * HALF * 2);
    this->rim_ = (uint16_t *) GLASS_ALLOC(RIM_ROWS * A * 2);
    this->sharp_ = (uint8_t *) GLASS_ALLOC(TEXT_W * TEXT_H);
    this->blur_ = (uint8_t *) GLASS_ALLOC(TEXT_W * TEXT_H);
    this->sprite_ = (uint32_t *) GLASS_ALLOC(CLOCK_W * CLOCK_H * 4);
    this->work_ = (uint8_t *) GLASS_ALLOC(CLOCK_W * CLOCK_H * 2);
    if (!this->polar_ || !this->rim_ || !this->sharp_ || !this->blur_ || !this->sprite_ || !this->work_)
      return false;
    memset(this->rim_, 0, RIM_ROWS * A * 2);
    memset(this->sprite_, 0, CLOCK_W * CLOCK_H * 4);
    this->init_tables_();
    this->mark_(0, 0, SIZE, SIZE);
    return true;
  }

  // W spoczynku światło płynie wolno, więc wystarczy mniej klatek.
  int frame_ms() const { return this->calm_ ? 50 : 33; }

  // Liczy stan ekranu dla chwili ms; level to głośność rozmowy 0–1. Potem spans() i render().
  void frame(uint32_t ms, float level) {
    const float dt = this->last_ms_ ? std::min<uint32_t>(ms - this->last_ms_, 100) / 1000.0f : 0.0f;
    this->last_ms_ = ms;
    this->now_ += dt;
    this->accept_();
    const Scene s = this->scene_;
    const bool talk = s == LISTEN || s == SPEAK;
    ease_(this->level_, talk ? level : 0, dt, level > this->level_ ? 0.05f : 0.22f);
    ease_(this->comet_, s == THINK ? 1 : 0, dt, s == THINK ? 0.18f : 0.35f);
    ease_(this->power_, s == CLOCK ? 0.75f : 1.0f, dt, 0.4f);
    ease_(this->flash_, 0, dt, 0.28f);
    this->step_tint_(dt);
    this->drift_ = wrap_(this->drift_ + dt * (0.22f + 0.5f * this->level_));
    this->spin_ = wrap_(this->spin_ + dt * (0.55f + 1.4f * this->level_));
    this->head_ = wrap_(this->head_ + dt * 3.9f);
    this->step_clock_(dt);
    this->step_text_(dt, level);
    this->step_wave_(dt);
    this->step_icon_();
    this->step_ripple_();
    this->step_rim_();
    this->calm_ = s == CLOCK && this->wave_ < 0.01f && this->flash_ < 0.02f && this->comet_ < 0.02f &&
                  this->tint_ < 0.02f && this->clock_alpha_ == 16 && !this->icon_ && !this->ring_on_;
  }

  // Fragmenty paska, które trzeba wysłać; najwyżej trzy. Panel przyjmuje tylko parzyste kolumny.
  int spans(int strip, Span out[3]) {
    Dirty &d = this->dirty_[strip];
    Span all[3] = {{d.left0, d.left1}, {d.mid0, d.mid1}, {d.right0, d.right1}};
    d = {};
    std::sort(all, all + 3, [](const Span &a, const Span &b) { return a.x0 < b.x0; });
    int n = 0;
    for (Span s : all) {
      s.x0 = std::max(s.x0, 0) & ~1;
      s.x1 = std::min(s.x1 + 1, SIZE) & ~1;
      if (s.x0 >= s.x1)
        continue;
      if (n && s.x0 <= out[n - 1].x1 + 16) {  // jedno większe okno jest tańsze niż dwa bliskie
        out[n - 1].x1 = std::max(out[n - 1].x1, s.x1);
      } else {
        out[n++] = s;
      }
    }
    return n;
  }

  // Piksele RGB565 (big endian) prostokąta [x0, x1) × [y, y + rows); najwyżej ROWS wierszy naraz.
  void render(uint16_t *out, int x0, int x1, int y, int rows) {
    memset(out, 0, (x1 - x0) * rows * 2);
    for (int row = 0; row < rows; row++)
      this->draw_rim_(out + row * (x1 - x0) - x0, y + row, x0, x1);
    if (this->wave_half_)
      this->draw_wave_(out - x0, y, rows, x0, x1);
    for (int row = y; row < y + rows; row++, out += x1 - x0) {
      this->lit0_ = SIZE;
      this->lit1_ = 0;
      if (this->ring_on_)
        this->draw_ring_(row, x0, x1);
      if (this->clock_alpha_)
        this->draw_clock_(row, x0, x1);
      if (this->icon_)
        this->draw_icon_(row, x0, x1);
      this->develop_(out - x0, row);
      if (this->page_ready_)
        this->draw_text_(out - x0, row, x0, x1);
    }
  }

 protected:
  static constexpr float TAU = 6.2831853f;
  static constexpr int HALF = SIZE / 2, R = HALF, A = 512;
  static constexpr int SECTORS = 32, WIDTH = A / SECTORS;
  static constexpr int R_LINE = 221;                          // przy niej szkło ma wewnętrzną linię; światło wchodzi od niej w głąb
  static constexpr int RIM_FIRST = 140, RIM_FINE = 217;       // dalej, przy cienkich liniach, wiersze są co pół piksela
  static constexpr int RIM_ROWS = RIM_FINE - RIM_FIRST + 2 * (R - RIM_FINE);
  static constexpr int TEXT_W = 392, TEXT_H = 320;
  static constexpr int CLOCK_W = 336, CLOCK_H = 200;
  static constexpr int LENS = 44;                             // pół szerokości pasa, w którym fala załamuje tekst
  static constexpr int WAVE_X = 172, WAVE_Y = 136, COLS = WAVE_X;  // brzegi co dwa piksele
  static constexpr int HALO = 12, BEVEL = 6;                 // poświata i szlif wstęgi w ćwiartkach piksela

  void lit_(int from, int to) {
    this->lit0_ = std::min(this->lit0_, from);
    this->lit1_ = std::max(this->lit1_, to);
  }
  // Trzy kanały w jednym słowie, po 10 bitów; 255 to pełna jasność, reszta to zapas na sumowanie.
  static uint32_t pack_(int r, int g, int b) { return (uint32_t) r << 20 | g << 10 | b; }
  static uint32_t pack_clamp_(float r, float g, float b, int top = 255) {
    auto c = [top](float v) { return std::clamp((int) v, 0, top); };
    return pack_(c(r), c(g), c(b));
  }
  // Kolor z dwóch kanałów. Sam ciepły daje pomarańcz, sam zimny błękit, a razem lekko lawendową biel.
  static uint32_t spread_(int warm, int cool) {
    const int low = std::min(warm, cool), gap = std::max(warm, cool) - low;
    const int green = low + (gap * 90 >> 8);
    return pack_(warm + (gap >> 4), green - (green >> 4), cool + (gap >> 4));
  }
  static void ease_(float &value, float target, float dt, float tau) {
    value += (target - value) * (1 - expf(-dt / tau));
  }
  static float smooth_(float x) {
    x = std::clamp(x, 0.0f, 1.0f);
    return x * x * (3 - 2 * x);
  }
  static float wrap_(float angle) { return angle >= TAU ? angle - TAU : angle < 0 ? angle + TAU : angle; }
  float sin_(float angle) const { return this->sine_[(int) (angle * (A / TAU)) & (A - 1)]; }

  typedef uint32_t __attribute__((may_alias)) Four;  // cztery bajty naraz
  struct Dirty {
    int left0{SIZE}, left1{0}, mid0{SIZE}, mid1{0}, right0{SIZE}, right1{0};
  };
  struct Edge {
    int16_t glow[A], glow_at[A], glass[A], f1[A], f2[A];
  };
  struct Side {
    uint8_t gain[COLS], offset[COLS];
    int16_t top[COLS], low[COLS];  // brzegi wstęgi w 1/16 piksela
  };
  struct Word {
    uint16_t from, to;       // bajty tekstu
    int16_t x, y, w, h;      // prostokąt w warstwie tekstu; prostokąty się nie nakładają
    int16_t pen;             // początek pisania
    uint8_t line;
    float due;               // chwila pojawienia się: w sekundach mowy albo od startu strony
    float born{-1}, light{0};
    int ws{0}, wb{0}, dy{0}, tone{0};  // to, co widać teraz: ostrość, poświata, przesunięcie, jasność
    uint16_t ramp[64];       // krycie na gotowy kolor
  };

  // ---- sceny ----

  void accept_() {
    std::lock_guard<std::mutex> lock(this->mutex_);
    if (this->clock_changed_) {
      this->clock_changed_ = false;
      this->clock_time_ = this->time_;
      this->clock_label_ = this->label_;
      this->clock_stale_ = true;
    }
    if (this->scene_ == DONE && !this->finish_ && this->want_ == CLOCK && this->now_ - this->since_ < 1.6f)
      return;
    const bool finish = this->finish_ && this->want_ == CLOCK;
    this->finish_ = false;
    if (!this->changed_ && !finish)
      return;
    const Scene before = this->scene_, want = finish ? DONE : this->want_.load();
    this->changed_ = finish;
    if (before == want && this->text_ == this->want_text_)
      return;
    this->scene_ = want;
    this->since_ = this->now_;
    if (this->text_ != this->want_text_ || this->scene_ == CLOCK) {
      this->text_ = this->want_text_;
      this->next_word_ = 0;
      this->turn_page_ = true;
    }
    if (this->scene_ != before) {
      if (this->scene_ != CLOCK)
        this->flash_ = 1;
      if (this->scene_ == SPEAK)
        this->spoken_ = 0;
      if (this->scene_ == THINK)
        this->head_ = 3.6f;
    }
    this->ripple_due_ = this->scene_ == THINK && !this->text_.empty();
  }

  void step_tint_(float dt) {
    const bool on = this->scene_ == DONE || this->scene_ == ERROR;
    if (on)
      this->tint_red_ = this->scene_ == ERROR;
    this->tint_ = std::clamp(this->tint_ + (on ? dt / 0.65f : -dt / 0.45f), 0.0f, 1.0f);
  }

  // ---- co się zmieniło ----

  void mark_(int x0, int y0, int x1, int y1) {
    y0 = std::max(y0, 0);
    y1 = std::min(y1, SIZE);
    for (int s = y0 / ROWS; s * ROWS < y1; s++) {
      this->dirty_[s].mid0 = std::min(this->dirty_[s].mid0, x0);
      this->dirty_[s].mid1 = std::max(this->dirty_[s].mid1, x1);
    }
  }

  // Połowa cięciwy okręgu o promieniu r w odległości dy od środka.
  static int chord_(int r, int dy) { return dy >= r ? 0 : (int) sqrtf((float) (r * r - dy * dy)); }

  // ---- szklana krawędź ----

  // Dwie cienkie linie szkła. Ich promień powoli „oddycha”, żeby AMOLED się nie wypalił.
  void step_lines_() {
    const int breath = lroundf(9 * sinf(this->last_ms_ % 240000 * (TAU / 240000)));  // w ćwiartkach piksela
    if (breath == this->breath_)
      return;
    this->breath_ = breath;
    for (int i = 0; i < 512; i++) {
      const float r = i / 2.0f + 0.25f - breath / 4.0f, in = (r - R_LINE) / 0.95f, out = (r - 229.5f) / 0.75f;
      this->bevel_[i] = (int) (16 * std::min(1.0f, expf(-in * in) + 0.75f * expf(-out * out)));
    }
  }

  void step_rim_() {
    this->step_lines_();
    const float comet = this->comet_, level = this->level_ * (1 - comet), power = this->power_;
    const float facet = std::min(1.0f, level * (this->page_ready_ ? 0.7f : 1.1f) + this->flash_ * 0.55f);
    float *light = this->light_, *depth = this->depth_, *f1 = this->facet1_, *f2 = this->facet2_;
    for (int a = 0; a < A; a++) {
      const float t = (a + 0.5f) * (TAU / A);
      // Dwa płynące odblaski: jasny i słabszy po przeciwnej stronie.
      const float u = 0.5f + 0.5f * this->sin_(t - this->drift_ + TAU);
      const float v = 0.5f + 0.5f * this->sin_(2 * t + 3 * this->drift_ + 1.0f);
      float glow = (0.10f + 0.95f * u * u * (0.55f + 0.45f * v)) * power;
      glow += (1 - glow) * std::min(0.4f, level * 0.4f + this->flash_ * 0.3f);
      float deep = 7 + 15 * glow;
      if (comet > 0.01f) {
        // Czoło komety jest grube i jasne, a ogon gaśnie przez cały obwód.
        const float behind = wrap_(this->head_ - t);
        const float rise = smooth_(behind / 0.55f), bump = behind - 0.70f;
        const float tail = rise * expf(-behind / 2.6f), core = rise * expf(-bump * bump * 3.2f);
        glow += (0.03f + 0.85f * tail + 0.65f * core - glow) * comet;
        deep += (5 + 10 * tail + 19 * core - deep) * comet;
      }
      light[a] = glow;
      depth[a] = deep;
      // Fasety jak w wielokącie: cięciwy przecinające okrąg, które obracają się naprzeciw siebie.
      const float p = std::fabs(this->sin_(2.0f * t + this->spin_));
      const float q = std::fabs(this->sin_(1.5f * t - 0.7f * this->spin_ + TAU));
      f1[a] = facet * (3 + 45 * p * (0.6f + 0.4f * v));
      f2[a] = facet * (1 + 50 * q * (0.55f + 0.45f * u));
    }
    int16_t *sector = this->sector_[this->turn_ % 3];
    std::fill(sector, sector + SECTORS, R);
    int from = R;
    const float glass = std::min(1.0f, facet * 2.2f) * 127;
    const int shift = (int) (20 - 9 * comet);  // rozszczepienie barw w krokach kąta
    const bool painted = this->tint_ > 0;
    for (int a = 0; a < A; a++) {
      const float t = (a + 0.5f) * (TAU / A);
      float tint = 0;
      if (painted) {
        // Kolor rozlewa się po obwodzie od prawej strony; czerwień zostaje w swojej ćwiartce.
        float away = std::fabs(t - (this->tint_red_ ? 0.95f : 5.9f));
        away = std::min(away, TAU - away);
        tint = this->tint_red_ ? this->tint_ * smooth_((2.0f - away) / 1.3f)
                               : smooth_((this->tint_ * 4.6f - away) / 0.9f);
        static constexpr float GREEN[3] = {0.10f, 1.15f, 0.72f}, RED[3] = {1.5f, 0.16f, 0.12f};
        for (int c = 0; c < 3; c++)
          this->paint_[c][a] = (int) (256 * (1 + ((this->tint_red_ ? RED : GREEN)[c] - 1) * tint));
      }
      const float even = this->scene_ == DONE ? tint : 0;  // zielony pierścień świeci równo
      int line[2];
      for (int c = 0; c < 2; c++) {
        const int turn = c ? 1 : -1, at = (a + turn * shift) & (A - 1), wide = (a - turn * 7) & (A - 1);
        const float extra = c ? 4.0f : 0;  // niebieski wchodzi w szkło głębiej
        float glow = light[at], deep = depth[at] + extra;
        glow += (0.85f - glow) * even;
        deep += (17 - deep) * even;
        if (this->tint_red_ && tint > 0) {
          glow += tint * 0.6f;
          deep += tint * tint * (24 + 9 * this->sin_(this->spin_ * 2 + t));
        }
        Edge &e = this->edge_[c];
        e.glow[a] = (int) (glow * 220);
        e.glow_at[a] = (int) ((R_LINE - deep) * 4);
        e.glass[a] = (int) (glass * (0.15f + 0.85f * light[(a + turn * 34) & (A - 1)]));
        e.f1[a] = (int) ((R_LINE - f1[wide] - extra) * 4);
        e.f2[a] = (int) ((R_LINE - f2[wide] - extra) * 4);
        const int reach = std::min((int) e.glow_at[a], glass > 1 ? std::min(e.f1[a], e.f2[a]) - 16 : R * 4) >> 2;
        from = std::min(from, reach);
        sector[a * SECTORS / A] = std::min<int16_t>(sector[a * SECTORS / A], reach);
        line[c] = std::min((int) ((0.13f + 0.9f * glow) * 58), 58);
      }
      this->line_[a] = spread_(line[0], line[1]);
      if (painted)
        this->line_[a] = this->painted_(this->line_[a], a, 63);
    }
    this->rim_from_ = std::max(from, RIM_FIRST);
    this->fill_rim_(glass > 1);
    this->turn_++;
    // Krawędź płynie cały czas, więc co klatkę rysuje się jej pas, a z nim to, co przed chwilą odsłoniła.
    // Każdy pasek ekranu sięga tylko tam, gdzie po jego stronie naprawdę coś świeci.
    for (int s = 0; s < STRIPS; s++) {
      const int top = s * ROWS - HALF, bottom = std::min(top + ROWS, HALF) - 1;
      const int near = top <= 0 && bottom >= 0 ? 0 : std::min(std::abs(top), std::abs(bottom));
      const int far = std::max(std::abs(top), std::abs(bottom)) + 1;
      // Kąty paska od osi poziomej: od najbliższego punktu na brzegu do najdalszego przy świetle.
      const float low = near == 0 ? -asinf((float) far / this->rim_from_) : asinf((float) near / R);
      const float high = far >= this->rim_from_ ? TAU / 4 : asinf((float) far / this->rim_from_);
      const int out = chord_(R + 1, near);
      int in[2];
      for (int side = 0; side < 2; side++) {
        int least = R;
        for (int k = (int) (low * SECTORS / TAU + SECTORS) - 1; k <= (int) (high * SECTORS / TAU + SECTORS) + 1; k++) {
          const int up = top + bottom < 0 ? -k - 1 : k;
          least = std::min<int>(least, sector[(side ? up : SECTORS / 2 - 1 - up) & (SECTORS - 1)]);
        }
        const int now = std::max(least, RIM_FIRST) - 1;
        in[side] = chord_(std::min<int>(now, this->inner_[s][side]), far);
        this->inner_[s][side] = now;
      }
      Dirty &d = this->dirty_[s];
      d.left0 = std::min(d.left0, HALF - out - 1);
      d.left1 = std::max(d.left1, HALF - in[0] + 1);
      d.right0 = std::min(d.right0, HALF + in[1] - 1);
      d.right1 = std::max(d.right1, HALF + out + 1);
    }
  }

  // Barwi światło, ale jego najjaśniejszy rdzeń zostawia biały.
  uint32_t painted_(uint32_t v, int a, int top) const {
    const int g = v >> 10 & 1023, core = std::max(0, g - 190);
    return pack_(std::min<int>(((v >> 20) * this->paint_[0][a] >> 8) + core, top),
                 std::min<int>((g * this->paint_[1][a] >> 8) + core, top),
                 std::min<int>(((v & 1023) * this->paint_[2][a] >> 8) + core, top));
  }

  // Krawędź we współrzędnych biegunowych (promień × kąt), od razu jako gotowe kolory: pikseli jest
  // dwa razy więcej, a każdy tylko odczytuje swój. Liczy się co drugi kąt: w ruchu reszta to średnie
  // sąsiadów, a w spoczynku światło płynie tak wolno, że reszta czeka na następną klatkę.
  void fill_rim_(bool glass) {
    const int first = this->calm_ ? this->turn_ & 1 : 0, step = this->calm_ ? 2 : 1;
    const bool painted = this->tint_ > 0;
    // Fasety sięgają głęboko tylko w kilku miejscach. Sektor bez światła jest pomijany, ale najpierw
    // trzeba go wyczyścić po poprzednich klatkach (dwóch, bo w spoczynku liczy się co drugi kąt).
    int start[SECTORS], least = R;
    for (int k = 0; k < SECTORS; k++) {
      const int seen = std::min({this->sector_[0][k], this->sector_[1][k], this->sector_[2][k]});
      start[k] = std::clamp(seen, RIM_FIRST, RIM_FINE - 1) & ~1;
      least = std::min(least, start[k]);
    }
    // Ciągi sąsiednich sektorów, w których na promieniu r może być światło.
    auto runs = [&](int r, auto &&draw) {
      for (int k = 0; k < SECTORS; k++) {
        if (start[k] > r)
          continue;
        const int from = k * WIDTH;
        while (k + 1 < SECTORS && start[k + 1] <= r)
          k++;
        draw(from, (k + 1) * WIDTH);
      }
    };
    // Światło liczy się co drugi piksel promienia, a wiersz pomiędzy to średnia sąsiadów.
    for (int r = least; r < RIM_FINE; r += 2) {
      auto &now = this->mix_[r >> 1 & 1], &before = this->mix_[~r >> 1 & 1];
      runs(r, [&](int from, int to) {
        for (int c = 0; c < 2; c++)
          this->shine_(this->edge_[c], now[c], r * 4, 256, from + first, to, glass);
        this->fill_row_(r * 2, now, from + first, to, step, painted);
      });
      if (r > RIM_FIRST)
        runs(r - 2, [&](int from, int to) {
          for (int c = 0; c < 2; c++)
            for (int a = from; a < to; a += 4) {
              const uint32_t p = *(const Four *) (now[c] + a), q = *(const Four *) (before[c] + a);
              *(Four *) (before[c] + a) = (p & q) + ((p ^ q) >> 1 & 0x7F7F7F7F);
            }
          this->fill_row_(r * 2 - 2, before, from + first, to, step, painted);
        });
    }
    for (int r2 = 2 * RIM_FINE; r2 < 2 * R; r2++) {
      const int r = r2 >> 1;
      // Tuż za linią szkło ciemnieje i dalej do brzegu prawie się nie zmienia.
      if (r <= R_LINE + 4)
        for (int c = 0; c < 2; c++)
          this->shine_(this->edge_[c], this->mix_[0][c], r2 * 2, 256 - std::max(0, r - R_LINE) * 56, first, A, glass);
      this->fill_row_(r2, this->mix_[0], first, A, step, painted);
    }
  }
  void fill_row_(int r2, const uint8_t mix[2][A + 4], int from, int to, int step, bool painted) {
    const int line = this->bevel_[r2];
    const uint8_t *warm = mix[0], *cool = mix[1];
    const uint8_t *dither = BAYER[(r2 + (r2 < 2 * RIM_FINE ? r2 >> 1 : 0)) & 3];
    uint16_t *row = this->rim_row_(r2);
    if (line || painted) {
      for (int a = from; a < to; a += step) {
        uint32_t v = spread_(warm[a] * 3 >> 1, cool[a] * 3 >> 1);
        if (painted)
          v = this->painted_(v, a, 420);
        row[a] = this->pixel_(v + (this->line_[a] * line >> 2 & 0x0FF3FCFF), dither[a & 3]);
      }
    } else {
      for (int a = from; a < to; a += step) {
        const int d = dither[a & 3] >> 1;
        row[a] = this->colors_[(warm[a] + d) >> 2 << 6 | (cool[a] + d) >> 2];
      }
    }
  }
  // Jeden kanał światła na promieniu at (w ćwiartkach piksela), 0–252.
  static int shine_at_(const Edge &e, int a, int at, int bevel, bool glass, const int16_t *soft, const int16_t *crisp) {
    int v = 0;
    if (at > e.glow_at[a])
      v = e.glow[a] * soft[std::min(at - e.glow_at[a], CURVE - 1)];
    if (glass) {
      if (const int d = at - e.f1[a] + 16; d > 0)
        v += e.glass[a] * crisp[std::min(d, CURVE - 1)];
      if (const int d = at - e.f2[a] + 16; d > 0)
        v += e.glass[a] * crisp[std::min(d, CURVE - 1)];
    }
    return std::min((v >> 8) * bevel >> 8, 252);
  }
  void shine_(const Edge &e, uint8_t *out, int at, int bevel, int from, int to, bool glass) {
    for (int a = from; a < to; a += 2)
      out[a] = shine_at_(e, a, at, bevel, glass, this->soft_, this->crisp_);
    if (this->calm_)
      return;
    out[to] = shine_at_(e, to & (A - 1), at, bevel, glass, this->soft_, this->crisp_);
    for (int a = from + 1; a < to; a += 2)
      out[a] = (out[a - 1] + out[a + 1]) >> 1;
  }
  uint16_t *rim_row_(int r2) const {
    return this->rim_ + (r2 < 2 * RIM_FINE ? (r2 >> 1) - RIM_FIRST : r2 - RIM_FINE - RIM_FIRST) * A;
  }

  void draw_rim_(uint16_t *out, int y, int x0, int x1) const {
    const int qy = y >= HALF ? y - HALF : HALF - 1 - y;
    const int wide = chord_(R, qy);
    const int16_t *inner = this->inner_[y / ROWS];
    const int in0 = chord_(inner[0], qy + 1), in1 = chord_(inner[1], qy + 1);
    const uint16_t *polar = this->polar_ + qy * HALF;
    // Szachownica rozsiewa połówki promienia między sąsiednie wiersze.
    const uint16_t *const *rows[2] = {this->rim_rows_[y & 1], this->rim_rows_[~y & 1]};
    const int left = y >= HALF ? 255 : 256, right = y >= HALF ? 0 : 511;
    for (int x = std::max(x0, HALF - wide), end = std::min(x1, HALF - in0); x < end; x++) {
      const int p = polar[HALF - 1 - x];
      out[x] = rows[x & 1][p & 511][p >> 9 ^ left];
    }
    for (int x = std::max(x0, HALF + in1), end = std::min(x1, HALF + wide); x < end; x++) {
      const int p = polar[x - HALF];
      out[x] = rows[x & 1][p & 511][p >> 9 ^ right];
    }
  }

  // ---- fala, która przebiega przez ekran i załamuje tekst ----

  void step_ripple_() {
    const float t = (this->now_ - this->ring_start_) / 0.75f;
    const bool on = t >= 0 && t < 1;
    const float was = this->ring_on_ ? this->ring_r_ : 0;
    if (on)
      this->ring_r_ = 245 * (1 - (1 - t) * (1 - t));
    if (on || this->ring_on_) {
      // Środek, przez który fala już przeszła, zostaje bez zmian.
      const int in = std::max(0, (int) was - LENS - 2), out = (int) this->ring_r_ + LENS + 2;
      for (int s = 0; s < STRIPS; s++) {
        const int top = s * ROWS - HALF, bottom = top + ROWS;
        if (bottom < -out || top > out)
          continue;
        const int hole = chord_(in, std::max(std::abs(top), std::abs(bottom)));
        this->dirty_[s].left1 = std::max(this->dirty_[s].left1, HALF - hole);
        this->dirty_[s].right0 = std::min(this->dirty_[s].right0, HALF + hole);
      }
    }
    this->ring_on_ = on;
    if (!on)
      return;
    const float fade = std::min(1.0f, (1 - t) * 2.5f) * std::min(1.0f, t * 6);
    this->ring_bend_ = 32 * fade;
    for (int a = 0; a < A; a++) {
      const float s = this->sin_((a + 0.5f) * (TAU / A) * 2 + 0.6f + 2 * t);
      this->ring_gain_[a] = (int) (fade * 256 * (0.12f + 0.88f * s * s));
    }
  }

  void draw_ring_(int y, int x0, int x1) {
    const int qy = y >= HALF ? y - HALF : HALF - 1 - y;
    const int out = chord_((int) this->ring_r_ + 24, qy), in = chord_((int) this->ring_r_ - 24, qy);
    const uint16_t *polar = this->polar_ + qy * HALF;
    const int center = (int) (this->ring_r_ * 2);
    for (int side = 0; side < 2; side++) {
      const int from = side ? std::max(HALF + in, x0) : std::max(HALF - out, x0);
      const int to = side ? std::min({HALF + out, x1, SIZE}) : std::min(HALF - in, x1);
      const int mirror = side ? (y >= HALF ? 0 : 511) : (y >= HALF ? 255 : 256);
      if (from < to)
        this->lit_(std::max(from, 0), to);
      for (int x = std::max(from, 0); x < to; x++) {
        const int p = polar[side ? x - HALF : HALF - 1 - x], r = p & 511;
        const int d = r - center, gain = this->ring_gain_[p >> 9 ^ mirror];
        if (d <= -48 || d >= 48 || r >= 2 * R - 1)
          continue;
        // Od środka: pomarańczowy, biały, niebieski.
        this->acc_[x] += spread_(this->bell_[std::min(std::abs(d + 8), 63)] * gain >> 8,
                                 this->bell_[std::min(std::abs(d - 9), 63)] * gain >> 8);
      }
    }
  }

  // ---- wstęga głosu ----

  void step_wave_(float dt) {
    const bool on = this->scene_ == LISTEN || (this->scene_ == SPEAK && this->text_.empty());
    const float before = this->wave_;
    ease_(this->wave_, on ? 1 : 0, dt, on ? 0.16f : 0.09f);
    this->phase_ += dt * (1.6f + 3.2f * this->level_);
    if (this->phase_ > 40 * TAU)
      this->phase_ -= 40 * TAU;  // wszystkie prędkości niżej to wielokrotności 0,05
    const int was = this->wave_half_;
    this->wave_half_ = 0;
    if (this->wave_ > 0.01f) {
      const float reach = WAVE_X * this->wave_, high = (18 + 62 * this->level_) * this->wave_;
      const float t = this->phase_, crest = 0.32f * this->sin_(0.85f * t);
      // Na ostrym refleksie widać nawet ułamki piksela między próbkami sinusa.
      auto wave = [this](float angle) {
        const float pos = (angle + TAU) * (A / TAU);
        const int i = (int) pos;
        const float v = this->sine_[i & (A - 1)];
        return v + (pos - i) * (this->sine_[(i + 1) & (A - 1)] - v);
      };
      int extent = 0;
      for (int i = 0; i < COLS; i++) {
        const float k = std::clamp((2 * i + 1 - WAVE_X) / reach, -1.0f, 1.0f);
        const float shape = 1 - k * k, u = k - crest;
        // Wspólny grzbiet niesie oba płaty. Najjaśniejsze miejsce wędruje za szczytem fali.
        const float mid = HALF + 13 * k * this->wave_ + high * shape * (0.40f * wave(3.6f * k + t) + 0.42f * k);
        const float body = high * shape * shape;
        const float fold = wave(2.6f * k + 0.65f * t);
        const float width = body * (0.43f + 0.28f * fold - 0.17f * u * u);
        const float veil = body * (0.78f * wave(2.75f * k + 1.15f * t) - 0.31f);
        const float gain = 255 * std::min(1.0f, this->wave_ * 1.6f) * smooth_(shape * 3);
        const float shine = wave(5.5f * k + t);
        auto put = [&](int w, float a, float b, float power) {
          Side &e = this->wave_edge_[w];
          e.top[i] = (int) ((mid + std::min(a, b) - 0.65f) * 16);
          e.low[i] = (int) ((mid + std::max(a, b) + 0.65f) * 16);
          e.gain[i] = (int) (gain * power);
          e.offset[i] = (int) (112 + 68 * (w ? fold : shine));
          extent = std::max<int>(extent, std::max(HALF * 16 - e.top[i], e.low[i] - HALF * 16));
        };
        put(0, -width, width, 0.46f + 0.54f * smooth_(1 - u * u * 1.65f));
        put(1, -width, veil, 0.30f + shape * (0.32f - 0.20f * shine));
      }
      this->wave_half_ = std::min(WAVE_Y, (extent >> 4) + HALO / 4 + 2);
    }
    const int half = std::max(was, this->wave_half_), wide = (int) (WAVE_X * std::max(before, this->wave_)) + 3;
    if (half)
      this->mark_(HALF - wide, HALF - half, HALF + wide, HALF + half);
  }

  // Kolumnami, bo brzegi wstęgi są w całej kolumnie te same. Odległość od brzegu jest liczona prostopadle
  // do niego, więc strome miejsca są tak samo ostre i gładkie jak płaskie.
  void draw_wave_(uint16_t *out, int y, int rows, int x0, int x1) const {
    const int stride = x1 - x0, reach = std::min(WAVE_X, (int) (WAVE_X * this->wave_) + 2);
    const int above = std::max(y, HALF - this->wave_half_ + 1), below = std::min(y + rows, HALF + this->wave_half_);
    if (above >= below)
      return;
    for (int x = std::max(x0, HALF - reach), to = std::min(x1, HALF + reach); x < to; x++) {
      const int column = x - (HALF - WAVE_X), i = column >> 1, next = std::clamp(i + (column & 1 ? 1 : -1), 0, COLS - 1);
      uint32_t light[ROWS] = {};
      int first = below, last = above;
      for (int w = 0; w < 2; w++) {
        const Side &e = this->wave_edge_[w];
        const int gain = (e.gain[i] * 3 + e.gain[next]) >> 2;
        if (!gain)
          continue;
        const int top = (e.top[i] * 3 + e.top[next]) >> 2, low = (e.low[i] * 3 + e.low[next]) >> 2;
        const int before = std::max(i - 1, 0), after = std::min(i + 1, COLS - 1);
        const int tilt = std::min(std::abs(e.top[after] - e.top[before]) >> 3, 63);
        const int lean = std::min(std::abs(e.low[after] - e.low[before]) >> 3, 63);
        const int from = std::max(above, (top - this->far_[tilt]) >> 4);
        const int end = std::min(below, ((low + this->far_[lean]) >> 4) + 1);
        if (from >= end)
          continue;
        first = std::min(first, from);
        last = std::max(last, end);
        const int down = this->upright_[tilt], up = this->upright_[lean];
        int a = (from * 16 + 8 - top) * down, b = (low - from * 16 - 8) * up;
        // Płat obejmuje 128 próbek odbicia od przesunięcia 22–90. Pozycja ma 12 bitów ułamka.
        const int step = (128 << 12) / (low - top);
        int pos = (e.offset[i] * 3 + e.offset[next]) * 512 + (from * 16 + 8 - top) * step;
        for (int r = from; r < end; r++, a += 16 * down, b -= 16 * up, pos += 16 * step) {
          const int d = std::min(a, b) >> 8;
          if (d <= -HALO)
            continue;
          uint32_t v;
          if (d >= BEVEL) {
            v = this->reflection_[w][pos >> 12];
          } else {
            v = this->silk_[w][a > b][HALO + d];
            // Jeden piksel przejścia między szlifem i odbiciem.
            if (d > BEVEL - 4) {
              const int mix = d - (BEVEL - 4);
              v = ((v * (4 - mix) + this->reflection_[w][pos >> 12] * mix) >> 2) & 0x00FF00FF;
            }
          }
          light[r - y] += (v * gain >> 8) & 0x00FF00FF;
        }
      }
      uint16_t *p = out + (first - y) * stride + x;
      for (int row = first; row < last; row++, p += stride) {
        const int warm = light[row - y] >> 16, cool = light[row - y] & 65535;
        if (!(warm | cool))
          continue;
        const int dither = BAYER[row & 3][x & 3];
        add_(*p, this->silks_[(warm + dither) >> 3 << 6 | (cool + dither) >> 3]);
      }
    }
  }

  // ---- tekst ----

  static uint32_t letter_(const char *&p) {
    const auto lead = (uint8_t) *p++;
    if (lead < 0x80)
      return lead;
    uint32_t code = lead & (lead >= 0xF0 ? 7 : lead >= 0xE0 ? 15 : 31);
    while (((uint8_t) *p & 0xC0) == 0x80)
      code = code << 6 | ((uint8_t) *p++ & 0x3F);
    return code;
  }
  static int measure_(Font *font, const char *p, const char *end, int spacing = 0) {
    int width = 0;
    while (p < end)
      if (const auto *g = font->find_glyph(letter_(p)))
        width += g->advance + spacing;
    return width;
  }
  // Pisze do warstwy krycia 0–63; czcionki mają 4 bity na piksel.
  static void write_(Font *font, const char *p, const char *end, uint8_t *to, int stride, int w, int h, int x, int y,
                     int spacing = 0) {
    while (p < end) {
      const auto *g = font->find_glyph(letter_(p));
      if (g == nullptr)
        continue;
      for (int i = 0; i < g->width * g->height; i++) {
        const int ink = i & 1 ? g->data[i >> 1] & 15 : g->data[i >> 1] >> 4;
        const int px = x + g->offset_x + i % g->width, py = y + g->offset_y + i / g->width;
        if (ink && px >= 0 && px < w && py >= 0 && py < h)
          to[py * stride + px] = std::max<int>(to[py * stride + px], ink * 63 / 15);
      }
      x += g->advance + spacing;
    }
  }
  // Średnia ruchoma w obu kierunkach, dwa razy: tani odpowiednik rozmycia Gaussa.
  static void soften_(const uint8_t *from, uint8_t *to, int stride, int w, int h, int radius) {
    uint8_t line[CLOCK_W + TEXT_W];
    auto pass = [&](const uint8_t *in, uint8_t *out, int n, int step) {
      for (int i = 0; i < n; i++)
        line[i] = in[i * step];
      int sum = 0;
      for (int i = 0; i < radius && i < n; i++)
        sum += line[i];
      for (int i = 0; i < n; i++) {
        sum += i + radius < n ? line[i + radius] : 0;
        out[i * step] = sum / (2 * radius + 1);
        sum -= i - radius >= 0 ? line[i - radius] : 0;
      }
    };
    for (int y = 0; y < h; y++) {
      pass(from + y * stride, to + y * stride, w, 1);
      pass(to + y * stride, to + y * stride, w, 1);
    }
    for (int x = 0; x < w; x++) {
      pass(to + x, to + x, h, stride);
      pass(to + x, to + x, h, stride);
    }
  }

  // Układa słowa od next_word_ na stronie: największą czcionką, w której cały tekst mieści się w kole.
  void layout_() {
    struct Piece {
      uint16_t from, to;
      int width;
    };
    this->words_.clear();
    std::vector<Piece> pieces;
    const char *text = this->text_.c_str();
    const size_t size = this->text_.size();
    for (size_t i = this->next_word_; i < size;) {
      while (i < size && (uint8_t) text[i] <= ' ')
        i++;
      const size_t from = i;
      while (i < size && (uint8_t) text[i] > ' ')
        i++;
      if (i > from)
        pieces.push_back({(uint16_t) from, (uint16_t) i, 0});
    }
    static constexpr int MOST[3] = {3, 5, 7};
    for (int f = 0; f < 3 && !pieces.empty(); f++) {
      Font *font = this->fonts_[f];
      const int space = font->find_glyph(' ')->advance, height = font->get_height();
      for (auto &p : pieces)
        p.width = measure_(font, text + p.from, text + p.to);
      for (int lines = 1; lines <= MOST[f]; lines++) {
        std::vector<Word> words;
        size_t next = 0;
        for (int n = 0; n < lines && next < pieces.size(); n++) {
          const int y = TEXT_H / 2 + (2 * n - lines) * height / 2;
          const int far = std::max(std::abs(y - TEXT_H / 2), std::abs(y + height - TEXT_H / 2)) - height / 6;
          const int room = 2 * chord_(182, far);
          const size_t first = next;
          int width = 0;
          while (next < pieces.size() && (next == first || width + space + pieces[next].width <= room)) {
            // Słowo szersze niż wiersz mniejsza czcionka jeszcze zmieści.
            if (next == first && pieces[next].width > room && (f < 2 || lines < MOST[f]))
              break;
            width += (next == first ? 0 : space) + pieces[next].width;
            next++;
          }
          if (next == first)
            break;
          int x = (TEXT_W - width) / 2;
          for (size_t i = first; i < next; i++) {
            Word w{};
            w.from = pieces[i].from;
            w.to = pieces[i].to;
            w.line = n;
            w.pen = x;
            // Granica między słowami wypada w połowie odstępu, żeby prostokąty się nie nakładały.
            const int left = i == first ? 8 : space / 2, right = i + 1 == next ? 8 : space - space / 2;
            w.x = std::max(0, x - left);
            w.w = std::min(TEXT_W, x + pieces[i].width + right) - w.x;
            w.y = std::max(0, y);
            w.h = std::min(TEXT_H, y + height) - w.y;
            x += pieces[i].width + space;
            words.push_back(w);
          }
        }
        if (next == pieces.size() || (f == 2 && lines == MOST[f])) {
          this->words_ = std::move(words);
          this->font_ = font;
          this->next_word_ = next < pieces.size() ? pieces[next].from : size;
          return;
        }
      }
    }
    this->next_word_ = size;
  }

  static constexpr float LETTERS = 15.5f;  // tyle liter na sekundę wymawia Jarvis

  void step_text_(float dt, float level) {
    // Pokazywanie słów idzie za głosem: czas mowy płynie tylko wtedy, gdy Jarvisa słychać.
    if (this->scene_ == SPEAK) {
      this->voiced_ = level > 0.05f ? this->now_ : this->voiced_;
      if (this->now_ - this->voiced_ < 0.25f)
        this->spoken_ += dt;
    }
    if (this->turn_page_) {
      ease_(this->page_alpha_, 0, dt, 0.07f);
      if (this->page_alpha_ < 0.03f || !this->page_ready_) {
        this->turn_page_ = false;
        for (Word &w : this->words_)
          if (w.born >= 0)
            this->mark_word_(w);
        this->layout_();
        memset(this->sharp_, 0, TEXT_W * TEXT_H);
        memset(this->blur_, 0, TEXT_W * TEXT_H);
        this->page_ready_ = !this->words_.empty();
        this->page_start_ = this->now_;
        this->page_alpha_ = 1;
        int i = 0;
        for (Word &w : this->words_)
          w.due = this->scene_ == SPEAK ? w.from / LETTERS : 0.10f + 0.055f * i++;
      }
    }
    if (!this->page_ready_)
      return;
    const float age = this->now_ - this->page_start_, clock = this->scene_ == SPEAK ? this->spoken_ + 0.25f : age;
    const int count = this->words_.size();
    const float sweep = this->scene_ == THINK && this->ring_start_ > this->page_start_ ? this->now_ - this->ring_start_ - 0.5f : -1;
    const int swept = sweep >= 0 ? (int) (sweep / std::max(0.12f, 1.5f / count)) % (count + 2) : -1;
    int newest = -1;
    bool busy = false;
    for (int i = 0; i < count; i++) {
      Word &w = this->words_[i];
      if (w.born < 0 && w.due <= clock && !this->turn_page_ && !busy) {
        w.born = this->now_;
        busy = true;  // jedno słowo na klatkę: litery i poświata kosztują najwięcej
        const char *text = this->text_.c_str();
        const int at = w.y * TEXT_W + w.x;
        write_(this->font_, text + w.from, text + w.to, this->sharp_ + at, TEXT_W, w.w, w.h, w.pen - w.x, 0);
        soften_(this->sharp_ + at, this->blur_ + at, TEXT_W, w.w, w.h, 3);
      }
      if (w.born >= 0)
        newest = i;
      else
        busy = true;
    }
    if (this->ripple_due_ && !this->turn_page_ && newest == count - 1 && this->now_ - this->words_.back().born > 0.25f) {
      this->ripple_due_ = false;
      this->ring_start_ = this->now_;
    }
    const bool talking = this->scene_ == SPEAK;
    for (int i = 0; i < count; i++) {
      Word &w = this->words_[i];
      if (w.born < 0)
        continue;
      const float in = smooth_((this->now_ - w.born) / 0.32f);
      const bool lit = this->scene_ == THINK ? (sweep < 0 ? true : i == swept) : talking ? i == newest : true;
      ease_(w.light, lit ? 1 : 0, dt, lit ? 0.07f : 0.28f);
      const float alpha = this->page_alpha_ * in;
      const int ws = (int) (32 * in * in), wb = (int) (32 * (1 - in) + 20 * w.light);
      const int dy = (int) ((1 - in) * 9), tone = (int) (alpha * (195 + 145 * w.light));
      if (ws == w.ws && wb == w.wb && dy == w.dy && tone == w.tone)
        continue;
      this->mark_word_(w);
      w.ws = ws;
      w.wb = wb;
      w.dy = dy;
      w.tone = tone;
      this->mark_word_(w);
      // Przygaszone słowa są lawendowe, podświetlone białe.
      const float r = tone * (0.86f + 0.14f * w.light), g = tone * (0.80f + 0.20f * w.light);
      for (int k = 0; k < 64; k++)
        w.ramp[k] = this->pixel_(pack_((int) (r * k) / 63, (int) (g * k) / 63, tone * k / 63), 3);
    }
    // Strona skończona, a tekst nie: następna, gdy głos do niej dojdzie albo po chwili na przeczytanie.
    if (!this->turn_page_ && newest == count - 1 && this->next_word_ < this->text_.size() &&
        clock > (talking ? this->next_word_ / LETTERS : this->words_.back().due + 3))
      this->turn_page_ = true;
  }

  static constexpr int TEXT_X = (SIZE - TEXT_W) / 2, TEXT_Y = (SIZE - TEXT_H) / 2;

  void mark_word_(const Word &w) {
    this->mark_(TEXT_X + w.x, TEXT_Y + w.y + w.dy, TEXT_X + w.x + w.w, TEXT_Y + w.y + w.dy + w.h);
  }

  void draw_text_(uint16_t *out, int y, int x0, int x1) const {
    const int qy = y >= HALF ? y - HALF : HALF - 1 - y;
    // Fala załamuje tekst tylko w pasie wokół siebie.
    const int wide = this->ring_on_ ? chord_((int) this->ring_r_ + LENS + 2, qy) : 0;
    const int hole = this->ring_on_ ? chord_(std::max(0, (int) this->ring_r_ - LENS - 1), qy) : 0;
    out += TEXT_X;
    for (const Word &w : this->words_) {
      const int ty = y - TEXT_Y - w.dy;
      if (w.born < 0 || !w.tone || ty < w.y || ty >= w.y + w.h)
        continue;
      int from = std::max(x0 - TEXT_X, (int) w.x);
      const int to = std::min(x1 - TEXT_X, w.x + w.w);
      for (const int edge : {HALF - wide, HALF - hole, HALF + hole, HALF + wide, SIZE}) {
        const int end = std::min(to, edge - TEXT_X);
        if (from >= end)
          continue;
        if (edge == HALF - hole || edge == HALF + wide)
          this->bend_text_(out, w, y, ty, from, end);
        else
          this->plain_text_(out, w, ty, from, end);
        from = end;
      }
    }
  }
  void plain_text_(uint16_t *out, const Word &w, int ty, int from, int to) const {
    const uint8_t *sharp = this->sharp_ + ty * TEXT_W, *blur = this->blur_ + ty * TEXT_W;
    for (int x = from; x < to; x++) {
      if ((x & 3) == 0 && !(*(const Four *) (sharp + x) | *(const Four *) (blur + x))) {
        x += 3;  // cztery puste naraz; wiersz warstwy ma długość podzielną przez 4
        continue;
      }
      if (blur[x] | sharp[x])
        add_(out[x], w.ramp[std::min((sharp[x] * w.ws + blur[x] * w.wb) >> 5, 63)]);
    }
  }

  // Pod falą tekst jest widziany jak przez soczewkę, każdy kanał trochę inaczej.
  void bend_text_(uint16_t *out, const Word &w, int y, int ty, int from, int to) const {
    const float dy = y - HALF + 0.5f;
    for (int x = from; x < to; x++) {
      const float dx = x + TEXT_X - HALF + 0.5f, r = sqrtf(dx * dx + dy * dy) + 0.01f;
      const float d = (r - this->ring_r_) / LENS, e = 1 - d * d;
      const float push = e > 0 ? this->ring_bend_ * d * e * e / r : 0;
      static constexpr uint16_t LANE[3] = {0x00F8, 0xE007, 0x1F00};  // kolory po zamianie bajtów
      uint16_t color = 0;
      for (int c = 0; c < 3; c++) {
        const float k = push * (1.2f - 0.2f * c);
        const int sx = std::clamp((int) (x + dx * k + 0.5f), 0, TEXT_W - 1), sy = std::clamp((int) (ty + dy * k + 0.5f), 0, TEXT_H - 1);
        const int i = sy * TEXT_W + sx;
        color |= w.ramp[std::min((this->sharp_[i] * w.ws + this->blur_[i] * w.wb) >> 5, 63)] & LANE[c];
      }
      if (color)
        add_(out[x], color);
    }
  }

  // ---- zegar: cyfry ze szkła, liczone raz na minutę ----

  void step_clock_(float dt) {
    if (this->clock_stale_ && this->clock_alpha_ == 0) {
      this->clock_stale_ = false;
      this->draw_sprite_();
    }
    // Nowa minuta też przychodzi przez ciemność, wtedy napis zmienia miejsce (AMOLED się wypala).
    const bool on = this->scene_ == CLOCK && !this->clock_stale_ && !this->clock_time_.empty() &&
                    this->now_ - this->since_ > 0.2f;
    this->clock_fade_ = std::clamp(this->clock_fade_ + (on ? dt / 0.5f : -dt / 0.18f), 0.0f, 1.0f);
    const int alpha = (int) (16 * smooth_(this->clock_fade_) + 0.5f);
    if (alpha != this->clock_alpha_)
      this->mark_(this->clock_x_, this->clock_y_, this->clock_x_ + CLOCK_W, this->clock_y_ + CLOCK_H);
    this->clock_alpha_ = alpha;
  }

  void draw_sprite_() {
    const int hash = this->clock_time_.empty() ? 0 : this->clock_time_.back();
    this->clock_x_ = (SIZE - CLOCK_W) / 2 + hash % 5 * 3 - 6;
    this->clock_y_ = (SIZE - CLOCK_H) / 2 + hash % 3 * 5 - 5;
    uint8_t *ink = this->work_, *soft = this->work_ + CLOCK_W * CLOCK_H;
    memset(ink, 0, CLOCK_W * CLOCK_H);
    auto line = [&](Font *font, const std::string &text, int y, int spacing) {
      const char *p = text.c_str(), *end = p + text.size();
      write_(font, p, end, ink, CLOCK_W, CLOCK_W, CLOCK_H, (CLOCK_W - measure_(font, p, end, spacing) + spacing) / 2, y, spacing);
    };
    line(this->clock_font_, this->clock_time_, 14, 0);
    line(this->label_font_, this->clock_label_, LABEL_Y, 6);
    soften_(ink, soft, CLOCK_W, CLOCK_W, CLOCK_H, 4);
    for (int y = 0; y < CLOCK_H; y++)
      for (int x = 0; x < CLOCK_W; x++) {
        auto at = [&](const uint8_t *from, int px, int py) {
          return from[std::clamp(py, 0, CLOCK_H - 1) * CLOCK_W + std::clamp(px, 0, CLOCK_W - 1)] / 63.0f;
        };
        const float in = at(ink, x, y), glow = at(soft, x, y);
        uint32_t color;
        if (y >= LABEL_Y) {
          color = pack_clamp_(in * 120, in * 118, in * 142);
        } else {
          // Światło pada z lewej góry: tam brzeg cyfry jest biały i niebieski, z drugiej strony ciepły.
          const float slope = at(soft, x + 3, y + 3) - at(soft, x - 3, y - 3);
          const float rim = in * std::max(0.0f, 1 - glow) * 1.9f;
          const float cool = std::max(0.0f, slope) * rim, warm = std::max(0.0f, -slope) * rim;
          const float body = in * (0.52f + 0.30f * (1 - (float) y / LABEL_Y));
          const float halo = (1 - in) * glow * glow * 0.30f;
          color = pack_clamp_(255 * (body * 0.88f + 0.45f * cool + 1.15f * warm + 0.18f * rim + halo * 0.5f),
                              255 * (body * 0.86f + 0.75f * cool + 0.50f * warm + 0.18f * rim + halo * 0.6f),
                              255 * (body * 1.06f + 1.25f * cool + 0.10f * warm + 0.20f * rim + halo * 1.2f));
        }
        this->sprite_[y * CLOCK_W + x] = color;
      }
  }

  void draw_clock_(int y, int x0, int x1) {
    const int cy = y - this->clock_y_;
    if (cy < 0 || cy >= CLOCK_H)
      return;
    const uint32_t *from = this->sprite_ + cy * CLOCK_W - this->clock_x_;
    const uint32_t alpha = this->clock_alpha_;
    x0 = std::max(x0, this->clock_x_);
    x1 = std::min(x1, this->clock_x_ + CLOCK_W);
    if (x0 < x1)
      this->lit_(x0, x1);
    for (int x = x0; x < x1; x++)
      if (const uint32_t v = from[x])
        this->acc_[x] += ((v & 0x0FF000FF) * alpha >> 4 & 0x0FF000FF) | ((v & 0x0003FC00) * alpha >> 4 & 0x0003FC00);
  }

  // ---- znaki: gotowe i błąd ----

  void step_icon_() {
    const Scene s = this->scene_;
    const float age = this->now_ - this->since_;
    const int before = this->icon_;
    if ((s == DONE || s == ERROR) && age > 0.3f) {
      if (this->icon_red_ != (s == ERROR)) {
        this->mark_icon_();  // znak przeskakuje w inne miejsce
        this->icon_red_ = s == ERROR;
      }
      this->icon_ = s;
      this->icon_age_ = age - 0.3f;
      this->icon_out_ = 0;
    } else if (this->icon_) {
      this->icon_out_ += 0.16f;
      if (this->icon_out_ >= 1)
        this->icon_ = 0;
    }
    if (this->icon_ != before || this->icon_out_ > 0 || (this->icon_ && this->icon_age_ < 1.6f))
      this->mark_icon_();
  }
  static constexpr int ICON = 56;
  int icon_x_() const { return HALF + (this->icon_red_ ? 82 : 0); }
  int icon_y_() const { return HALF + (this->icon_red_ ? 122 : 0); }
  void mark_icon_() {
    this->mark_(this->icon_x_() - ICON, this->icon_y_() - ICON, this->icon_x_() + ICON, this->icon_y_() + ICON);
  }

  static float segment_(float px, float py, float ax, float ay, float bx, float by, float *along = nullptr) {
    const float dx = bx - ax, dy = by - ay;
    const float t = std::clamp(((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy), 0.0f, 1.0f);
    if (along != nullptr)
      *along = t;
    const float ex = px - ax - t * dx, ey = py - ay - t * dy;
    return sqrtf(ex * ex + ey * ey);
  }

  void draw_icon_(int y, int x0, int x1) {
    const int cx = this->icon_x_(), cy = this->icon_y_();
    if (std::abs(y - cy) >= ICON)
      return;
    const bool cross = this->icon_red_;
    // Najpierw sam szklany kontur, potem kolor wypełnia go od lewej; na końcu przebiega błysk.
    const float t = this->icon_age_, show = smooth_(t / 0.18f) * (1 - this->icon_out_), fill = (t - 0.16f) / 0.3f * 130 - 65;
    const float shine = (t - 0.75f) / 0.6f * 160 - 80, wide = cross ? 5.5f : 8.5f;
    x0 = std::max(x0, cx - ICON);
    x1 = std::min(x1, cx + ICON);
    if (x0 < x1)
      this->lit_(x0, x1);
    for (int x = x0; x < x1; x++) {
      const float px = x - cx + 0.5f, py = y - cy + 0.5f;
      const float d = (cross ? std::min(segment_(px, py, -13, -13, 13, 13), segment_(px, py, -13, 13, 13, -13))
                             : std::min(segment_(px, py, -27, 1, -9, 19), segment_(px, py, -9, 19, 29, -17))) - wide;
      if (d > 14)
        continue;
      const float in = std::clamp(0.5f - d, 0.0f, 1.0f), edge = std::max(0.0f, 1 - std::fabs(d + 1) / 2.2f);
      const float halo = d > 0 ? (1 - d / 14) * (1 - d / 14) * 0.45f : 0, full = smooth_((fill - px) / 16 + 0.5f);
      const float gloss = in * std::max(0.0f, 1 - std::fabs(px + py * 0.6f - shine) / 22) * 0.8f;
      const float side = 0.5f + 0.5f * this->sin_((px + py) * 0.06f + 2 * TAU);
      const float body = in * full * (0.85f + 0.004f * px), rim = edge * (1 - 0.55f * full);
      const float r = cross ? 1.25f * body + 0.9f * rim + halo * full : 0.10f * body + side * rim * 0.8f;
      const float g = cross ? 0.30f * body + 0.3f * rim : 0.88f * body + 0.75f * rim + halo * full;
      const float b = cross ? 0.10f * body + 0.2f * rim : 0.62f * body + (1.2f - side) * rim + halo * full * 0.6f;
      this->acc_[x] += pack_clamp_(255 * show * (r + gloss), 255 * show * (g + gloss), 255 * show * (b + gloss), 380);
    }
  }

  // ---- z sumy światła na piksele ----

  static constexpr uint8_t BAYER[4][4] = {{0, 4, 1, 5}, {6, 2, 7, 3}, {1, 5, 0, 4}, {7, 3, 6, 2}};

  // Jasność ponad miarę łagodnie przechodzi w biel, a rozsiewanie ukrywa skoki 5- i 6-bitowych kolorów.
  uint16_t pixel_(uint32_t v, uint32_t dither) const {
    const uint32_t r = this->tone_[v >> 20] + dither, g = this->tone_[v >> 10 & 1023] + (dither >> 1),
                   b = this->tone_[v & 1023] + dither;
    return (r & 0xF8) | g >> 5 | (g & 0x1C) << 11 | (b & 0xF8) << 5;
  }

  // Nakłada środek na krawędź i czyści acc_ dla następnego wiersza.
  void develop_(uint16_t *out, int y) {
    const uint8_t *dither = BAYER[y & 3];
    for (int x = this->lit0_; x < this->lit1_; x++) {
      const uint32_t v = this->acc_[x];
      if (v == 0)
        continue;
      this->acc_[x] = 0;
      add_(out[x], this->pixel_(v, dither[x & 3]));
    }
  }
  static void add_(uint16_t &to, uint16_t color) {
    if (to == 0) {
      to = color;
      return;
    }
    const uint32_t p = __builtin_bswap16(color), q = __builtin_bswap16(to);
    to = __builtin_bswap16(std::min<uint32_t>((p & 0xF800) + (q & 0xF800), 0xF800) |
                           std::min<uint32_t>((p & 0x07E0) + (q & 0x07E0), 0x07E0) |
                           std::min<uint32_t>((p & 0x1F) + (q & 0x1F), 0x1F));
  }

  void init_tables_() {
    for (int y = 0; y < HALF; y++)
      for (int x = 0; x < HALF; x++) {
        const float r = sqrtf((x + 0.5f) * (x + 0.5f) + (y + 0.5f) * (y + 0.5f));
        // Krok kąta przy brzegu ma prawie 3 piksele; rozsianie granic chowa ząbki.
        const float grain = (x * 5 + y * 3 & 7) / 8.0f - 0.44f;
        const int a = std::clamp((int) (atan2f(y + 0.5f, x + 0.5f) * (A / TAU) + grain), 0, A / 4 - 1);
        this->polar_[y * HALF + x] = a << 9 | std::min((int) (r * 2 + ((x * 3 + y * 6) & 7) / 8.0f - 0.44f), 2 * R - 1);
      }
    for (int i = 0; i < 1024; i++) {
      const float x = i / 255.0f;
      this->tone_[i] = (int) (248 * (x < 0.7f ? x : 0.7f + 0.3f * (1 - expf((0.7f - x) / 0.3f))));
    }
    for (int w = 0; w < 64; w++)
      for (int c = 0; c < 64; c++) {
        this->colors_[w << 6 | c] = w | c ? this->pixel_(spread_(w * 6, c * 6), 3) : 0;
        this->silks_[w << 6 | c] = w | c ? this->pixel_(spread_(w * 12, c * 12), 3) : 0;
      }
    for (int i = 0; i < 2 * R; i++)
      for (int odd = 0; odd < 2; odd++) {
        const int r2 = i < 2 * RIM_FINE - 1 ? i + odd : i;
        this->rim_rows_[odd][i] = this->rim_row_(std::max(r2, 2 * RIM_FIRST));
      }
    for (int i = 0; i < A; i++)
      this->sine_[i] = sinf(i * (TAU / A));
    for (int i = 0; i < CURVE; i++) {
      const float d = i / 4.0f;
      // Najjaśniejsza smuga biegnie kilkanaście pikseli w głębi, bliżej brzegu szkło przygasa.
      this->soft_[i] = (int) (256 * smooth_(d / 10) * (0.55f + 0.45f * expf(-std::max(0.0f, d - 9) / 9)));
      // Brzeg fasety jest najjaśniejszy, a jej wnętrze półprzezroczyste.
      this->crisp_[i] = (int) (256 * smooth_(d / 3) * (0.34f + 0.66f * expf(-std::max(0.0f, d - 2.5f) / 9)));
    }
    // Wąski biały refleks, ciemna krawędź od środka i rozszczepienie barw tuż za szkłem.
    auto pair = [](float warm, float cool) {
      return (uint32_t) std::min(warm, 255.0f) << 16 | (uint32_t) std::min(cool, 255.0f);
    };
    for (int i = 0; i < HALO + BEVEL; i++) {
      const float d = (i - HALO + 0.5f) / 4;
      const float edge = 1 - smooth_((std::fabs(d - 0.5f) - 0.22f) / 1.32f);
      const float fringe = 1 - smooth_(std::fabs(d + 0.65f) / 1.65f);
      const float in = smooth_(d + 0.5f);
      const float core = 145 * edge + 34 * in;
      const float veil = 145 * edge + 16 * in;
      this->silk_[0][0][i] = pair(core + 116 * fringe, core + 24 * in);
      this->silk_[0][1][i] = pair(core, core + 24 * in + 160 * fringe);
      this->silk_[1][0][i] = pair(veil + 75 * fringe, veil + 26 * in);
      this->silk_[1][1][i] = pair(veil, veil + 26 * in + 95 * fringe);
    }
    for (int i = 0; i < 256; i++) {
      const float band = smooth_((i - 43) / 67.0f) * smooth_((122 - i) / 13.0f);
      const float blue = smooth_((i - 118) / 75.0f) * smooth_((225 - i) / 48.0f);
      const float glint = 1 - smooth_(std::fabs(i - 174.0f) / 13);
      this->reflection_[0][i] = pair(22 + 178 * band + 41 * blue + 107 * glint,
                                     55 + 138 * band + 118 * blue + 73 * glint);
      this->reflection_[1][i] = pair(15 + 40 * band + 19 * blue, 35 + 55 * band + 59 * blue);
    }
    for (int i = 0; i < 64; i++) {  // nachylenie brzegu co 1/8
      const float slope = sqrtf(1 + i * i / 64.0f);
      this->upright_[i] = (int) (64 / slope);
      this->far_[i] = (int) (HALO * 4 * slope) + 16;
    }
    for (int i = 0; i < 64; i++)
      this->bell_[i] = (int) (235 * expf(-(i * i) / 170.0f));
  }

  static constexpr int CURVE = 256, LABEL_Y = 152;

  std::mutex mutex_;
  std::atomic<Scene> want_{CLOCK};
  Scene scene_{CLOCK};
  std::string want_text_, text_, time_, label_, clock_time_, clock_label_;
  bool changed_{false}, finish_{false}, clock_changed_{false}, clock_stale_{false};
  uint32_t last_ms_{0};
  float now_{0}, since_{0};
  bool calm_{false};

  Font *fonts_[3]{}, *clock_font_{nullptr}, *label_font_{nullptr}, *font_{nullptr};
  uint16_t *polar_{nullptr};   // ćwiartka ekranu: kąt (7 bitów) i podwojony promień (9 bitów)
  uint16_t *rim_{nullptr};
  const uint16_t *rim_rows_[2][2 * R];  // podwojony promień na wiersz rim_
  uint32_t *sprite_{nullptr};
  uint8_t *sharp_{nullptr}, *blur_{nullptr}, *work_{nullptr};
  uint32_t acc_[SIZE + 1]{};  // suma światła na środku jednego wiersza; poza [lit0_, lit1_) same zera
  int lit0_{0}, lit1_{0}, turn_{0};
  Dirty dirty_[STRIPS];

  float level_{0}, comet_{0}, power_{0}, flash_{0}, tint_{0}, drift_{4}, spin_{0}, head_{0};
  bool tint_red_{false};
  float light_[A], depth_[A], facet1_[A], facet2_[A], sine_[A];
  Edge edge_[2];
  uint16_t paint_[3][A], colors_[64 * 64], silks_[64 * 64];  // kolory z pary ciepły × zimny: krawędź i wstęga
  alignas(4) uint8_t mix_[2][2][A + 4];     // światło na dwóch sąsiednich promieniach: ciepłe i zimne
  int16_t sector_[3][SECTORS]{};            // gdzie zaczyna się światło w każdym sektorze: trzy ostatnie klatki
  int16_t inner_[STRIPS][2]{};              // skąd w każdym pasku zaczyna się światło: lewa i prawa strona
  uint32_t line_[A];
  int rim_from_{RIM_FIRST}, breath_{99};

  float ring_start_{-9}, ring_r_{0}, ring_bend_{0};
  int16_t ring_gain_[A];
  bool ring_on_{false}, ripple_due_{false};

  float wave_{0}, phase_{0};
  int wave_half_{0};
  uint8_t upright_[64];
  uint32_t reflection_[2][256];
  uint32_t silk_[2][2][HALO + BEVEL];  // płat × brzeg × odległość
  Side wave_edge_[2];

  std::vector<Word> words_;
  size_t next_word_{0};
  bool turn_page_{false}, page_ready_{false};
  float page_alpha_{0}, page_start_{0}, spoken_{0}, voiced_{-9};

  float clock_fade_{0};
  int clock_alpha_{0}, clock_x_{0}, clock_y_{0};
  int icon_{0};
  bool icon_red_{false};
  float icon_age_{0}, icon_out_{0};

  int16_t soft_[CURVE], crisp_[CURVE], far_[64], bell_[64];
  uint8_t bevel_[512], tone_[1024];
};
#pragma GCC pop_options

inline Glass glass;
