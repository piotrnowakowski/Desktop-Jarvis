// Przebieg voice_assistant: to, czego potrzebuje przerywanie, a czego ESPHome nie udostępnia.
#pragma once
#include <string>
#include "esphome/components/voice_assistant/voice_assistant.h"

using esphome::voice_assistant::VoiceAssistant;

// Klasa jest final, a pola chronione. Jawna konkretyzacja szablonu to jedyny legalny dostęp do nich.
template<auto ACTIVE, auto CONTINUE, auto RESPONSE, auto SET_STATE, auto CANCEL, auto EARLY_URL> struct RunFields {
  friend bool run_active(VoiceAssistant *va) { return va->*ACTIVE; }
  friend bool will_listen(VoiceAssistant *va) { return va->*CONTINUE; }
  friend void wait_for_reply(VoiceAssistant *va) { (va->*EARLY_URL).clear(); }
  friend void release(VoiceAssistant *va) {
    (va->*CANCEL)(1);  // PLAYBACK_TIMEOUT_ID w voice_assistant.cpp
    va->*RESPONSE = {};
    va->*CONTINUE = false;
    (va->*SET_STATE)({});  // IDLE
  }
};
bool run_active(VoiceAssistant *va);
// Po start_conversation z HA słuchanie zaczyna się samo.
bool will_listen(VoiceAssistant *va);
// TTS_END podaje URL ponownie. Wtedy zegarek może już nasłuchiwać przerwania.
void wait_for_reply(VoiceAssistant *va);
// Odpowiedź już się odtwarza, ale voice_assistant nie czeka na jej koniec, więc może słuchać hasła.
void release(VoiceAssistant *va);
template struct RunFields<&VoiceAssistant::run_active_, &VoiceAssistant::continue_conversation_,
                          &VoiceAssistant::media_player_response_state_, &VoiceAssistant::set_state_after_mic_stop_,
                          static_cast<bool (esphome::Component::*)(uint32_t)>(&VoiceAssistant::cancel_timeout),
                          &VoiceAssistant::tts_response_url_>;

// Sam is_running() nie wystarczy: spóźniony koniec starego przebiegu z HA ubiłby nowy.
inline bool run_ended(VoiceAssistant *va) { return !va->is_running() && !run_active(va); }

// Dla HA zegarek „odpowiada”, dopóki sam nie zgłosi końca. Przypomnienia czekają, aż skończy.
inline void report_finished(VoiceAssistant *va) {
  esphome::api::VoiceAssistantAnnounceFinished msg;
  msg.success = true;
  if (va->get_api_connection() != nullptr)
    va->get_api_connection()->send_message(msg);
}
