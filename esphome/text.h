// Drobna obróbka tekstu z Home Assistant. Bez zależności od ESPHome: testy/test_tekst.py.
#pragma once
#include <string>

// Całe polecenie to „stop”, „cicho” itp., także z hasłem na początku („Hej Jarvis, stop.”).
inline bool only_quiet(std::string text) {
  const size_t name = text.find("arvis");
  if (name != std::string::npos)
    text.erase(0, name + 5);
  const size_t from = text.find_first_not_of(" ,.!");
  if (from == std::string::npos)
    return false;
  text = text.substr(from, text.find_last_not_of(" ,.!") - from + 1);
  if (text[0] >= 'A' && text[0] <= 'Z')
    text[0] += 'a' - 'A';
  for (const char *word : {"stop", "cicho", "cisza", "przestań", "przerwij", "zamilcz"})
    if (text == word)
      return true;
  return false;
}

// voice_assistant ucina tekst po 497 bajtach i dodaje „...”, czasem w środku polskiej litery.
// Zdarzenia z połową litery Home Assistant nie umie odczytać i zrywa połączenie z zegarkiem.
inline std::string whole_letters(std::string text) {
  if (text.size() != 500 || text.compare(497, 3, "...") != 0)
    return text;
  size_t lead = 496;  // pierwszy bajt ostatniej litery
  while (lead > 0 && (text[lead] & 0xC0) == 0x80)
    lead--;
  const auto first = static_cast<unsigned char>(text[lead]);
  const size_t size = first >= 0xF0 ? 4 : first >= 0xE0 ? 3 : first >= 0xC0 ? 2 : 1;
  if (lead + size > 497)
    text.erase(lead, 497 - lead);
  return text;
}
