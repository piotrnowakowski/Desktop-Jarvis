// Drobna obróbka tekstu z Home Assistant. Bez zależności od ESPHome: testy/test_tekst.py.
#pragma once
#include <string>

// Rozpoznawanie mowy skleja powtórzenia, np. „Jarvis, stop! Stop, Jarvis!”.
inline bool only_quiet(std::string text) {
  for (char &c : text)
    if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
  const char *sep = " ,.!?:;-\t\n";
  bool quiet = false, other = false;
  size_t from, prev = 0;
  while ((from = text.find_first_not_of(sep, prev)) != std::string::npos) {
    const auto end = text.find_first_of(sep, from);
    const auto word = text.substr(from, end - from);
    const bool stop = word == "stop" || word == "Стоп" || word == "стоп" || word == "СТОП";
    // Osobne „Stop.” po zdaniu z tła, ale nie „nie mów stop” ani „stop muzyki”.
    if (stop && text.find_first_of(".!?", prev) < from && text.find_first_not_of(sep, end) == std::string::npos)
      return true;
    if (stop || word == "cicho" || word == "cisza" || word == "przestań" ||
        word == "przerwij" || word == "zamilcz")
      quiet = true;
    else if (word == "jarvis" || word == "jarwis" || word == "dżarwis" || word == "javi" || word == "darby") {
      // Mikrofon mógł złapać końcówkę rozmowy przed „Jarvis, stop”.
      if (other) quiet = false;
      other = false;
    } else if (word != "hej" && word != "hey" && word != "proszę")
      other = true;
    prev = end;
  }
  return quiet && !other;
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
