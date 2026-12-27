// Mikrofon, w którym nie słychać własnego głośnika, więc „Hey Jarvis” działa też w trakcie odpowiedzi.
// Źródło: stereo 48 kHz (tyle samo co głośnik), lewy kanał to sygnał wysyłany na głośnik
// (robi to kodek, rejestr 0x44), prawy to mikrofon. Wynik: mono 16 kHz, jakiego chce voice_assistant.
#pragma once
#include <algorithm>
#include <atomic>
#include <cmath>
#include <vector>
#include "esphome/components/microphone/microphone.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"

// Domyślne -Os zauważalnie spowalnia filtry.
#pragma GCC push_options
#pragma GCC optimize("O3")
#include "nlms.h"
#include "residue.h"

namespace esphome::echo_cancel {

class EchoCancelMicrophone final : public microphone::Microphone, public Component {
 public:
  void set_source(microphone::Microphone *source) { this->source_ = source; }

  void setup() override {
    this->audio_stream_info_ = audio::AudioStreamInfo(16, 1, 16000);
    // Filtr dolnoprzepustowy (sinc z oknem Hamminga): bez niego tony powyżej 8 kHz wróciłyby jako szum.
    float sum = 0;
    for (int i = 0; i < FIR; i++) {
      const float t = i - (FIR - 1) / 2.0f;  // nigdy 0, bo FIR jest parzyste
      const float x = (float) M_PI * t * 2 * 7000 / 48000;
      this->fir_[i] = (0.54f - 0.46f * cosf(2 * (float) M_PI * i / (FIR - 1))) * sinf(x) / x;
      sum += this->fir_[i];
    }
    for (float &f : this->fir_)
      f /= sum;
    // 15 kB w PSRAM: wewnętrznej pamięci ledwo starcza na głośnik i sieć.
    this->residue_ = RAMAllocator<Residue>(RAMAllocator<Residue>::ALLOC_EXTERNAL).allocate(1);
    if (this->residue_ == nullptr) {
      this->mark_failed();
      return;
    }
    new (this->residue_) Residue();
    this->source_->add_data_callback([this](const microphone::AudioCapture &capture) { this->on_audio_(capture); });
    // Źródło działa stale, żeby filtr uczył się echa od pierwszego słowa odpowiedzi.
    this->source_->start();
  }

  void loop() override {
    this->state_ =
        this->wanted_ && this->source_->is_running() ? microphone::STATE_RUNNING : microphone::STATE_STOPPED;
  }

  // Od sekundy same zera. Działający mikrofon zawsze trochę szumi, więc to znaczy, że kodek źle wystartował.
  bool is_deaf() { return this->zeros_ >= 16000 && this->zeros_.exchange(0) > 0; }

  void start() override { this->wanted_ = true; }
  void stop() override { this->wanted_ = false; }

 protected:
  static constexpr int FIR = 48;
  // Kodek nagrywa o 24 dB ciszej, żeby echo głośnika się nie przesterowało. Tu, już bez echa, wraca głośność.
  static constexpr float GAIN = 16;
  static constexpr int SILENCE = 1600;  // 100 ms bez dźwięku z głośnika: nie ma czego usuwać

  // Działa w zadaniu mikrofonu.
  void on_audio_(const microphone::AudioCapture &capture) {
    // Zadanie zostaje na rdzeniu, na którym pierwszy raz liczyło na float. Na rdzeniu 1 zabierałoby czas ekranowi:
    // rysowanie odpowiedzi trwało 1,1 s, a przez ten czas nie działał dotyk i nie ruszał nasłuch.
    for (; this->moves_ < 100 && xPortGetCoreID() != 0; this->moves_++)
      vTaskDelay(1);
    const auto *in = reinterpret_cast<const int16_t *>(capture.data.data());
    this->in_.insert(this->in_.end(), in, in + capture.data.size() / sizeof(int16_t));
    const int count = ((int) this->in_.size() / 2 - FIR) / 3;
    if (count <= 0)
      return;
    this->out_.resize(count);
    const bool wanted = this->wanted_;
    for (int n = 0; n < count; n++) {
      const int16_t *p = &this->in_[n * 6];
      float ref = 0, mic = 0;
      this->zeros_ = p[1] == 0 ? this->zeros_ + 1 : 0;
      for (int i = 0; i < FIR; i++) {
        ref += this->fir_[i] * p[2 * i];
        mic += this->fir_[i] * p[2 * i + 1];
      }
      this->silence_ = std::fabs(ref) > 8 ? 0 : std::min(this->silence_ + 1, SILENCE);
      const bool playing = this->silence_ < SILENCE;
      if (playing) {
        const float clean = this->nlms_.process(mic, ref);
        if (wanted) {  // sieć jest droga, a bez słuchania nikt nie używa wyniku
          if (!this->judging_)
            this->residue_->reset();
          mic = this->residue_->process(clean, mic - clean);
        } else {
          mic = clean;
        }
      }
      this->judging_ = playing && wanted;
      this->out_[n] = (int16_t) std::clamp(mic * GAIN, -32768.0f, 32767.0f);
    }
    this->in_.erase(this->in_.begin(), this->in_.begin() + count * 6);
    if (this->wanted_)
      this->publish_audio_({reinterpret_cast<uint8_t *>(this->out_.data()), this->out_.size() * sizeof(int16_t)},
                           this->audio_stream_info_, capture.capture_time_us);
  }

  microphone::Microphone *source_{nullptr};
  std::atomic<bool> wanted_{false};
  float fir_[FIR];
  std::vector<int16_t> in_, out_;
  Nlms nlms_;
  Residue *residue_{nullptr};
  bool judging_{false};
  int silence_{SILENCE};
  std::atomic<int> zeros_{0};
  int moves_{0};
};

}  // namespace esphome::echo_cancel

#pragma GCC pop_options
