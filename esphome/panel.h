// Rysuje glass.h na ekranie w osobnym zadaniu. mipi_spi tylko włącza panel: jego wysyłanie zajmowało
// procesor i pętlę główną przez 50 ms na klatkę. Tu piksele wysyła DMA, a w tym czasie powstaje następny pasek.
#pragma once
#include <algorithm>
#include <driver/spi_master.h>
#include <esp_heap_caps.h>
#include <esp_timer.h>
#include "esphome/components/voice_level/voice_level.h"
#include "esphome/core/log.h"
#include "glass.h"

class Panel {
 public:
  // Po włączeniu ekranu przez mipi_spi, które już go nie używa.
  bool start(spi_host_device_t bus, int cs_pin, int data_rate) {
    spi_device_interface_config_t config = {};
    config.command_bits = 8;
    config.address_bits = 24;
    config.clock_speed_hz = data_rate;
    config.spics_io_num = cs_pin;
    config.flags = SPI_DEVICE_HALFDUPLEX | SPI_DEVICE_NO_DUMMY | SPI_DEVICE_NO_RETURN_RESULT;
    config.post_cb = [](spi_transaction_t *t) {
      if (t->user == nullptr)
        return;
      BaseType_t wake = pdFALSE;
      xSemaphoreGiveFromISR((SemaphoreHandle_t) t->user, &wake);  // koniec paska
      portYIELD_FROM_ISR(wake);
    };
    config.queue_size = QUEUE;
    for (auto &strip : this->strips_) {
      strip.sent = xSemaphoreCreateBinary();
      xSemaphoreGive(strip.sent);
      strip.pixels = (uint16_t *) heap_caps_malloc(Glass::SIZE * Glass::ROWS * 2, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    }
    return this->strips_[0].pixels && this->strips_[1].pixels &&
           spi_bus_add_device(bus, &config, &this->device_) == ESP_OK &&
           // Rdzeń 1, bo na rdzeniu 0 działa usuwanie echa i Wi-Fi. Ten sam priorytet co pętla główna.
           xTaskCreatePinnedToCore([](void *self) { ((Panel *) self)->run_(); }, "glass", 6144, this, 1, nullptr, 1) == pdPASS;
  }

 protected:
  static constexpr int CHUNK = 4088;    // tyle najwyżej przyjmuje magistrala skonfigurowana przez ESPHome
  static constexpr int OFFSET_X = 6;    // pierwsza widoczna kolumna panelu
  static constexpr int QUEUE = 24;
  struct Strip {
    uint16_t *pixels{nullptr};
    SemaphoreHandle_t sent;             // wolny, gdy DMA skończyło
    spi_transaction_t jobs[12];         // wiersze, 3 razy kolumny i najwyżej 7 porcji pikseli
    int count{0};
  };

  void window_(Strip &s, uint8_t command, int from, int to) {
    spi_transaction_t &t = s.jobs[s.count++] = {};
    t.flags = SPI_TRANS_USE_TXDATA;
    t.cmd = 0x02;
    t.addr = command << 8;
    t.length = 32;
    t.tx_data[0] = from >> 8;
    t.tx_data[1] = from;
    t.tx_data[2] = to >> 8;
    t.tx_data[3] = to;
  }

  void draw_(int64_t &busy) {
    int64_t from = esp_timer_get_time();
    int next = 0;
    for (int i = 0; i < Glass::STRIPS; i++) {
      Glass::Span spans[3];
      const int count = glass.spans(i, spans);
      if (count == 0)
        continue;
      Strip &s = this->strips_[next];
      next ^= 1;
      busy += esp_timer_get_time() - from;
      xSemaphoreTake(s.sent, portMAX_DELAY);
      from = esp_timer_get_time();
      const int y = i * Glass::ROWS, rows = std::min(Glass::ROWS, Glass::SIZE - y);
      uint16_t *out = s.pixels;
      s.count = 0;
      this->window_(s, 0x2B, y, y + rows - 1);
      for (int k = 0; k < count; k++) {
        const int width = spans[k].x1 - spans[k].x0;
        glass.render(out, spans[k].x0, spans[k].x1, y, rows);
        this->window_(s, 0x2A, OFFSET_X + spans[k].x0, OFFSET_X + spans[k].x1 - 1);
        for (int sent = 0, size = width * rows * 2; sent < size; sent += CHUNK) {
          spi_transaction_t &t = s.jobs[s.count++] = {};
          t.flags = SPI_TRANS_MODE_QIO;
          t.cmd = 0x32;
          t.addr = (sent ? 0x3C : 0x2C) << 8;  // początek okna albo ciąg dalszy
          t.length = std::min(CHUNK, size - sent) * 8;
          t.tx_buffer = (uint8_t *) out + sent;
        }
        out += width * rows;
      }
      s.jobs[s.count - 1].user = s.sent;
      for (int j = 0; j < s.count; j++)
        ESP_ERROR_CHECK(spi_device_queue_trans(this->device_, &s.jobs[j], portMAX_DELAY));
    }
    busy += esp_timer_get_time() - from;
    for (auto &strip : this->strips_) {  // następna klatka dopiero, gdy ta jest cała na ekranie
      xSemaphoreTake(strip.sent, portMAX_DELAY);
      xSemaphoreGive(strip.sent);
    }
  }

  void run_() {
    float heard[4] = {};
    int64_t busy = 0, since = esp_timer_get_time();
    int frames = 0;
    TickType_t wake = xTaskGetTickCount();
    while (true) {
      const int64_t start = esp_timer_get_time();
      std::copy_backward(heard, heard + 3, heard + 4);
      heard[0] = std::max(esphome::voice_level::level.exchange(0), heard[1] * 0.75f);
      // Głośnik gra ok. 100 ms po tym, jak dostanie dźwięk.
      glass.frame(start / 1000, heard[glass.listening() ? 0 : 3]);
      busy += esp_timer_get_time() - start;
      this->draw_(busy);
      const int64_t now = esp_timer_get_time();
      frames++;
      if (now - since >= 10000000) {
        ESP_LOGD("glass", "%.1f kl./s, %.1f ms liczenia na klatke, procesor %d%%, wolny RAM %u kB (najwiekszy blok %u kB)",
                 frames * 1e6f / (now - since), busy / 1000.0f / frames, (int) (busy * 100 / (now - since)),
                 (unsigned) heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024,
                 (unsigned) heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL) / 1024);
        busy = 0;
        frames = 0;
        since = now;
      }
      // Spóźniona klatka nie jest nadrabiana, a pętla główna zawsze dostaje choć jeden takt.
      if (xTaskDelayUntil(&wake, pdMS_TO_TICKS(glass.frame_ms())) == pdFALSE) {
        vTaskDelay(1);
        wake = xTaskGetTickCount();
      }
    }
  }

  Strip strips_[2];
  spi_device_handle_t device_{nullptr};
};

inline Panel panel;
