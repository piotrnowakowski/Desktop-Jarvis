# /// script
# requires-python = ">=3.11"
# ///
"""Składa film z nagrania na_zywo.py: zegarek z lewej, rozmowa z prawej, głos użytkownika dograny.

    uv run --script testy/film.py NAZWA "Tytuł" [--bez-glosu] [--utnij SEK] ["12.5:Jarvis:tekst" "0:uwaga:tekst" ...]

Kadr i obrót w filtrze crop/transpose pasują do jednego ustawienia kamery; po jej przestawieniu zmień je na końcu pliku.
Rozmowę bierze z logu zegarka (">>>" i "Response:"). Dodatkowe wpisy są na to, czego log nie ma,
np. przypomnienia, które Jarvis mówi sam. Czas liczony jak w logu.
"""
import datetime
import hashlib
import json
import re
import subprocess
import sys

from wspolne import GLOSY, NAGRANIA

args = sys.argv[1:]
bez_glosu = "--bez-glosu" in args
utnij = float(args[args.index("--utnij") + 1]) if "--utnij" in args else None
if utnij is not None:
    del args[args.index("--utnij") : args.index("--utnij") + 2]
nazwa, tytul, *dodatkowe = [a for a in args if a != "--bez-glosu"]
wideo = NAGRANIA / f"{nazwa}.mp4"
log = wideo.with_suffix(".log").read_text("utf-8").splitlines()

wpisy, glosy, t0 = [], [], None
for i, w in enumerate(log):
    czas, tresc = float(w[:8]), w[8:]
    if t0 is None and (m := re.match(r"\[(\d+):(\d+):(\d+)\.(\d+)\]", tresc)):
        h, mi, s, ms = map(int, m.groups())
        dzien = datetime.datetime.fromtimestamp(wideo.stat().st_mtime).date()
        t0 = datetime.datetime.combine(dzien, datetime.time(h, mi, s, ms * 1000)).timestamp() - czas
    if m := re.match(r">>> (\w+): (.*)", tresc):
        wpisy.append((czas, "Ty", m[2]))
        glosy.append((czas, GLOSY / f"{m[1]}_{hashlib.md5(m[2].encode()).hexdigest()[:8]}.wav"))
    elif m := re.search(r'Response: "(.*)', tresc):
        tekst = m[1]
        # Log dzieli dłuższą odpowiedź na wiersze i ucina ją po około 500 znakach.
        for d in log[i + 1 :]:
            if re.match(r"\[[\d:.]+\]\[", d[8:]):
                break
            tekst += " " + re.sub(r"^\[[\d:.]+\]", "", d[8:]).strip()
        wpisy.append((czas, "Jarvis", " ".join(tekst.split()).rstrip('"')))
for d in dodatkowe:
    czas, kto, tekst = d.split(":", 2)
    wpisy.append((float(czas), kto, tekst))
wpisy.sort(key=lambda w: w[0])

dlugosc = float(json.loads(subprocess.run(
    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(wideo)],
    capture_output=True, text=True, check=True).stdout)["format"]["duration"])
# Kamera rusza z opóźnieniem, za to kończy równo: początek filmu = koniec zapisu minus długość.
przesuniecie = t0 - (wideo.stat().st_mtime - dlugosc)
koniec = min(dlugosc, utnij + przesuniecie) if utnij else dlugosc


def zegar(t):
    t = max(0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02}:{t % 60:05.2f}"


KOLOR = {"Ty": "&HFFFFFF&", "Jarvis": "&HFFE05A&", "uwaga": "&H6EC8FF&"}
skrot = lambda s, n: s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"
linia = lambda k, t: (r"{\c" + KOLOR.get(k, "&HFFFFFF&") + r"\b1}" + (k + r":{\b0} " if k != "uwaga" else r"{\b0\i1}")
                      + skrot(t, 230).replace("{", "(").replace("\n", " ") + r"{\i0}")
ass = ["[Script Info]", "PlayResX: 1280", "PlayResY: 720", "WrapStyle: 0", "[V4+ Styles]",
       "Format: Name,Fontname,Fontsize,PrimaryColour,BackColour,Bold,Alignment,MarginL,MarginR,MarginV,Outline,Shadow",
       "Style: T,Segoe UI Semibold,34,&H00FFFFFF,&H0,0,7,740,40,44,0,0",
       "Style: R,Segoe UI,25,&H00FFFFFF,&H0,0,1,740,40,50,0,0",
       "[Events]", "Format: Layer,Start,End,Style,Text",
       f"Dialogue: 0,{zegar(0)},{zegar(koniec)},T,{tytul}"]
for i, (czas, *_) in enumerate(wpisy):
    do = wpisy[i + 1][0] + przesuniecie if i + 1 < len(wpisy) else koniec
    # Od dołu ekranu, najwyżej tyle ostatnich wypowiedzi, ile się mieści.
    okno, znaki = [], 0
    for k, t in reversed([w[1:] for w in wpisy[: i + 1]]):
        znaki += min(len(t), 230) + 60
        if znaki > 560 and okno:
            break
        okno.insert(0, linia(k, t))
    ass.append(f"Dialogue: 0,{zegar(czas + przesuniecie)},{zegar(do)},R," + r"\N{\fs12} \N{\fs25}".join(okno))
napisy = wideo.with_suffix(".ass")
napisy.write_text("\n".join(ass), "utf-8")

wej, miks = ["-i", wideo.name], "[0:a]loudnorm=I=-18:TP=-2[a0]"
if glosy and not bez_glosu:
    for i, (czas, plik) in enumerate(glosy, 1):
        wej += ["-i", str(plik)]
        ms = int(max(0, czas + przesuniecie) * 1000)
        miks += f";[{i}:a]loudnorm=I=-18:TP=-2,aresample=48000,adelay={ms}:all=1[a{i}]"
    miks += ";" + "".join(f"[a{i}]" for i in range(len(glosy) + 1)) + f"amix={len(glosy) + 1}:normalize=0:duration=first[a]"
else:
    miks += ";[a0]anull[a]"
cel = NAGRANIA / f"{nazwa}_film.mp4"
subprocess.run(
    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *wej, "-filter_complex",
     f"[0:v]crop=560:560:425:160,transpose=2,scale=660:660,pad=1280:720:40:30:0x0F1115,ass={napisy.name}[v];{miks}",
     "-map", "[v]", "-map", "[a]", "-t", str(koniec), "-c:v", "libx264", "-crf", "21", "-pix_fmt", "yuv420p",
     "-c:a", "aac", "-movflags", "+faststart", cel.name], cwd=NAGRANIA, check=True)
napisy.unlink()
print(f"Film: {cel} ({koniec:.0f} s, przesunięcie {przesuniecie:.2f} s)")
