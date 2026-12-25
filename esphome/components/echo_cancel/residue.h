// Głośniczek zegarka zniekształca, więc po filtrze echa (nlms.h) zostaje resztka głosu Jarvisa,
// przy dziennej głośności głośniejsza od człowieka. Mała sieć neuronowa ocenia co 8 ms w 24 pasmach,
// ile z tego, co zostało, to człowiek, a reszta jest wyciszana. Ta sama ocena mówi, czy ktoś się odezwał.
// Wagi (residue_weights.h) robi testy/echo_ucz.py. Bez zależności od ESPHome: testy/echo.py.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include "residue_weights.h"

namespace esphome::echo_cancel {

class Residue {
 public:
  static constexpr int DELAY = 32;  // 2 ms: o tyle filtr pasm opóźnia dźwięk

  Residue() {
    for (int i = 0; i < SIZE; i++)
      this->cos_[i] = cosf(2 * PI * i / SIZE);
    // Kształt filtra każdego pasma. Filtr jest symetryczny, więc wystarczy połowa.
    for (int b = 0; b < BANDS; b++) {
      for (int t = 0; t <= DELAY; t++) {
        float sum = 0;
        for (int k = b == 0 ? 0 : EDGE[b]; k < (b == BANDS - 1 ? SIZE / 2 + 1 : EDGE[b + 1]); k++)
          sum += (k == 0 || k == SIZE / 2 ? 1 : 2) * this->cos_[k * t % SIZE];
        this->shape_[b][t] = sum / SIZE * (0.5f + 0.5f * cosf(PI * t / (DELAY + 1)));
      }
    }
    this->reset();
  }

  // Przed każdą odpowiedzią Jarvisa. Do pierwszej oceny przepuszcza wszystko.
  void reset() {
    std::memset(this->sound_, 0, sizeof(this->sound_));
    std::memset(this->echo_, 0, sizeof(this->echo_));
    std::memset(this->state_, 0, sizeof(this->state_));
    std::memset(this->filter_, 0, sizeof(this->filter_));
    this->filter_[0] = 1;
    this->pos_ = 0;
    this->human_ = false;
  }

  // sound: mikrofon po filtrze echa, echo: to, co filtr usunął. quiet: Jarvis jest przyciszony,
  // więc resztki prawie nie ma i lepiej nie ruszać głosu człowieka.
  float process(float sound, float echo, bool quiet) {
    this->sound_[this->pos_] = sound;
    this->echo_[this->pos_] = echo;
    const int mid = this->pos_ - DELAY;
    float out = this->filter_[0] * this->sound_[mid & MASK];
    for (int t = 1; t <= DELAY; t++)
      out += this->filter_[t] * (this->sound_[(mid - t) & MASK] + this->sound_[(mid + t) & MASK]);
    this->pos_ = (this->pos_ + 1) & MASK;
    if (this->pos_ % HOP == 0)
      this->judge_(quiet);
    return out;
  }

  bool human() const { return this->human_; }

 protected:
  static constexpr int SIZE = 512, MASK = SIZE - 1, HOP = 128;  // 32 ms co 8 ms
  static constexpr int BANDS = 24, INPUT = weights::INPUT, STATE = weights::STATE;
  static constexpr int16_t EDGE[BANDS + 1] = {1,  3,  5,  7,  9,  11, 14,  17,  20,  24,  28,  33, 39,
                                              46, 54, 63, 74, 87, 102, 120, 141, 165, 192, 224, 256};
  static constexpr float PI = 3.14159265f;
  static constexpr float QUIET_FLOOR = 0.3f;
  // Ok. 11 dB pod głosem ze zwykłej rozmowy. Niżej resztka echa częściej udaje człowieka.
  static constexpr float HUMAN = 1e8f;

  static float sigmoid_(float x) { return 1 / (1 + expf(-x)); }

  template<int ROWS, int COLUMNS>
  static void add_product_(const int8_t (&w)[ROWS][COLUMNS], float scale, const float *x, float *out) {
    for (int r = 0; r < ROWS; r++) {
      float sum = 0;
      for (int c = 0; c < COLUMNS; c++)
        sum += w[r][c] * x[c];
      out[r] += scale * sum;
    }
  }

  void judge_(bool quiet) {
    // Oba dźwięki są rzeczywiste, więc jedna transformata liczy je naraz.
    for (int i = 0, j = 0; i < SIZE; i++) {
      const float window = 0.5f - 0.5f * this->cos_[i];
      this->re_[j] = this->sound_[(this->pos_ + i) & MASK] * window;
      this->im_[j] = this->echo_[(this->pos_ + i) & MASK] * window;
      int bit = SIZE / 2;
      while (j & bit)
        j ^= bit, bit /= 2;
      j |= bit;
    }
    for (int half = 1; half < SIZE; half *= 2) {
      for (int k = 0; k < half; k++) {
        const int turn = k * (SIZE / 2 / half);
        const float c = this->cos_[turn], s = -this->cos_[(turn - SIZE / 4) & MASK];
        for (int i = k; i < SIZE; i += 2 * half) {
          const float x = this->re_[i + half] * c - this->im_[i + half] * s;
          const float y = this->re_[i + half] * s + this->im_[i + half] * c;
          this->re_[i + half] = this->re_[i] - x;
          this->im_[i + half] = this->im_[i] - y;
          this->re_[i] += x;
          this->im_[i] += y;
        }
      }
    }
    float power[BANDS], in[2 * BANDS];
    for (int b = 0; b < BANDS; b++) {
      float sound = 0, echo = 0;
      for (int k = EDGE[b]; k < EDGE[b + 1]; k++) {
        const float a = this->re_[k] + this->re_[SIZE - k], c = this->im_[k] - this->im_[SIZE - k];
        const float d = this->im_[k] + this->im_[SIZE - k], e = this->re_[SIZE - k] - this->re_[k];
        sound += a * a + c * c;
        echo += d * d + e * e;
      }
      power[b] = sound / 4;
      in[b] = (log10f(sound / 4 + 1e3f) - 6) / 2;
      in[BANDS + b] = (log10f(echo / 4 + 1e3f) - 6) / 2;
    }
    // Warstwa wejściowa, komórka GRU i warstwa wyjściowa, dokładnie jak w PyTorch.
    float x[INPUT], gain[BANDS];
    float *gates = this->gates_, *past = this->past_;
    std::copy_n(weights::A0, INPUT, x);
    add_product_(weights::A, weights::A_SCALE, in, x);
    for (float &v : x)
      v = tanhf(v);
    std::copy_n(weights::W0, 3 * STATE, gates);
    add_product_(weights::W, weights::W_SCALE, x, gates);
    std::copy_n(weights::U0, 3 * STATE, past);
    add_product_(weights::U, weights::U_SCALE, this->state_, past);
    for (int i = 0; i < STATE; i++) {
      const float reset = sigmoid_(gates[i] + past[i]);
      const float keep = sigmoid_(gates[STATE + i] + past[STATE + i]);
      const float fresh = tanhf(gates[2 * STATE + i] + reset * past[2 * STATE + i]);
      this->state_[i] = (1 - keep) * fresh + keep * this->state_[i];
    }
    std::copy_n(weights::O0, BANDS, gain);
    add_product_(weights::O, weights::O_SCALE, this->state_, gain);
    float human = 0;
    std::memset(this->filter_, 0, sizeof(this->filter_));
    for (int b = 0; b < BANDS; b++) {
      float g = sigmoid_(gain[b]);
      if (b > 0 && b < 20)  // bez dudnienia i syczenia
        human += g * g * power[b];
      if (quiet)
        g = std::max(g, QUIET_FLOOR);
      for (int t = 0; t <= DELAY; t++)
        this->filter_[t] += g * this->shape_[b][t];
    }
    this->human_ = human > HUMAN;
  }

  float cos_[SIZE], shape_[BANDS][DELAY + 1];
  float sound_[SIZE], echo_[SIZE], re_[SIZE], im_[SIZE];
  float state_[STATE], filter_[DELAY + 1];
  float gates_[3 * STATE], past_[3 * STATE];  // nie na stosie, bo zadanie mikrofonu ma tylko 4 kB
  int pos_;
  bool human_;
};

}  // namespace esphome::echo_cancel
