// Usuwa z mikrofonu to, co w tej samej chwili gra głośnik (filtr adaptacyjny NLMS).
// Bez zależności od ESPHome, żeby dało się go sprawdzić na komputerze: testy/echo.py.
#pragma once
#include <cstring>

namespace esphome::echo_cancel {

class Nlms {
 public:
  // Echo wraca przez obudowę po ok. 1 ms i szybko gaśnie: dłuższy filtr nic już nie dawał.
  static constexpr int TAPS = 96;  // 6 ms przy 16 kHz

  // mic i ref: 16 kHz, zakres int16. Zwraca mikrofon bez echa.
  float process(float mic, float ref) {
    if (this->pos_ == 0) {
      std::memcpy(this->x_ + SIZE - TAPS, this->x_, TAPS * sizeof(float));
      this->pos_ = SIZE - TAPS;
    }
    this->pos_--;
    // Mowa ma mało wysokich tonów i filtr uczyłby się ich bardzo wolno, więc uczy się na wyrównanych.
    float *x = this->x_ + this->pos_;
    x[0] = ref - PRE * this->last_ref_;
    const float white = mic - PRE * this->last_mic_;
    this->last_ref_ = ref;
    this->last_mic_ = mic;
    float echo = 0, learned_echo = 0, energy = 0;
    for (int i = 0; i < TAPS; i++) {
      echo += this->used_[i] * x[i];
      learned_echo += this->learned_[i] * x[i];
      energy += x[i] * x[i];
    }
    const float error = white - learned_echo;
    const float step = MU * error / (energy + TAPS * QUIET * QUIET);
    for (int i = 0; i < TAPS; i++)
      this->learned_[i] += step * x[i];
    // Głos człowieka psuje to, czego filtr się właśnie uczy. Do usuwania echa służy więc
    // osobna kopia, wymieniana tylko wtedy, gdy nowa naprawdę usuwa więcej.
    this->used_error_ += (white - echo) * (white - echo);
    this->learned_error_ += error * error;
    if (++this->count_ == BLOCK) {
      if (this->learned_error_ < BETTER * this->used_error_) {
        std::memcpy(this->used_, this->learned_, sizeof(this->used_));
      } else if (this->learned_error_ > WORSE * this->used_error_) {
        std::memcpy(this->learned_, this->used_, sizeof(this->used_));
      }
      this->count_ = 0;
      this->used_error_ = this->learned_error_ = 0;
    }
    // Odwraca wyrównanie: echo policzone na wyrównanym dźwięku wraca do zwykłej postaci.
    this->echo_ = echo + PRE * this->echo_;
    return mic - this->echo_;
  }

 protected:
  // Większy krok uczy się szybciej, ale słabiej usuwa echo. Na nagraniach z zegarka 0.03 dało
  // najwięcej wykrytych „Hey Jarvis” powiedzianych w trakcie mowy.
  static constexpr float MU = 0.03f;
  static constexpr float PRE = 0.95f;
  static constexpr float QUIET = 200.0f;  // w ciszy między słowami prawie się nie uczy
  static constexpr int BLOCK = 1024;  // 64 ms
  static constexpr float BETTER = 0.9f, WORSE = 1.5f;
  static constexpr int SIZE = 512;
  float used_[TAPS]{}, learned_[TAPS]{};
  float x_[SIZE]{};
  float last_ref_{0}, last_mic_{0}, echo_{0};
  float used_error_{0}, learned_error_{0};
  int pos_{SIZE - TAPS}, count_{0};
};

}  // namespace esphome::echo_cancel
