// Głośność rozmowy dla animacji na ekranie: z mikrofonu, gdy mówi użytkownik,
// i z głośnika, gdy mówi Jarvis.
#pragma once
#include <algorithm>
#include <atomic>
#include <cmath>
#include "esphome/components/speaker/speaker.h"

namespace esphome::voice_level {

// 0–1, największa od ostatniego odczytu. Piszą zadania audio, czyta (i zeruje) pętla główna.
inline std::atomic<float> level{0};

// 16-bitowe mono; floor_db to cisza (0), top_db to głośna mowa (1), oba w dBFS.
inline void report(const uint8_t *data, size_t bytes, float floor_db, float top_db) {
  const auto *samples = reinterpret_cast<const int16_t *>(data);
  const size_t count = bytes / 2;
  if (count == 0)
    return;
  float sum = 0;
  for (size_t i = 0; i < count; i++)
    sum += (float) samples[i] * samples[i];
  const float db = 10 * log10f(sum / count / (32768.0f * 32768.0f) + 1e-10f);
  level = std::max(level.load(), std::clamp((db - floor_db) / (top_db - floor_db), 0.0f, 1.0f));
}

// Głośniki ESPHome nie pokazują granego dźwięku, więc ten stoi przed prawdziwym
// i podaje mu wszystko bez zmian.
class VoiceLevelSpeaker final : public speaker::Speaker, public Component {
 public:
  void set_output_speaker(speaker::Speaker *output) { this->output_ = output; }

  void loop() override {
    this->state_ = this->output_->is_running()   ? speaker::STATE_RUNNING
                   : this->output_->is_stopped() ? speaker::STATE_STOPPED
                                                 : speaker::STATE_STARTING;
  }

  size_t play(const uint8_t *data, size_t length, TickType_t ticks_to_wait) override {
    if (!this->output_->is_running())
      this->output_->set_audio_stream_info(this->audio_stream_info_);
    const size_t written = this->output_->play(data, length, ticks_to_wait);
    report(data, written, -35, -5);
    return written;
  }
  size_t play(const uint8_t *data, size_t length) override { return this->play(data, length, 0); }

  void start() override {
    this->output_->set_audio_stream_info(this->audio_stream_info_);
    this->output_->start();
  }
  void stop() override { this->output_->stop(); }
  void finish() override { this->output_->finish(); }
  bool has_buffered_data() const override { return this->output_->has_buffered_data(); }
  void set_pause_state(bool pause_state) override { this->output_->set_pause_state(pause_state); }
  bool get_pause_state() const override { return this->output_->get_pause_state(); }
  void set_volume(float volume) override { this->output_->set_volume(volume); }
  float get_volume() override { return this->output_->get_volume(); }
  void set_mute_state(bool mute_state) override { this->output_->set_mute_state(mute_state); }
  bool get_mute_state() override { return this->output_->get_mute_state(); }

 protected:
  speaker::Speaker *output_{nullptr};
};

}  // namespace esphome::voice_level
