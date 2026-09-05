# Ovozli darslar generatori (edge-tts)

`generate_voice_lessons.py` — `data/voice_lessons_001_010.json` faylidagi
1–10-savollar segmentlaridan **edge-tts** yordamida MP3 darslar yaratadi.
Azure Speech ishlatilmaydi.

## Talablar

| Komponent | Tekshiruv |
|---|---|
| Python 3.8+ | `python3 --version` |
| ffmpeg + ffprobe | `ffmpeg -version` |
| edge-tts | `pip install edge-tts` (skript o'zi ham o'rnatadi) |

ffmpeg o'rnatish: `apt-get install -y ffmpeg` (macOS: `brew install ffmpeg`).

## Ishga tushirish

```bash
python3 tools/generate_voice_lessons.py
```

Ixtiyoriy parametrlar:

```bash
python3 tools/generate_voice_lessons.py \
  --json data/voice_lessons_001_010.json \
  --out  audio \
  --tmp  audio/temp_segments
```

## Ovozlar

| Til | Asosiy ovoz | Zaxira ovoz |
|---|---|---|
| `uz-UZ` | `uz-UZ-MadinaNeural` | `uz-UZ-SardorNeural` |
| `en-US` | `en-US-JennyNeural` | `en-US-GuyNeural` |

Skript avval `edge-tts --list-voices` bilan ro'yxatni tekshiradi, so'ng qisqa
sinov sintezi qiladi. Asosiy ovoz ishlamasa, avtomatik zaxira ovozga o'tadi.
O'qish tezligi JSON'dagi `ttsSettings.recommendedRate` dan olinadi
(o'zbekcha `-7%`, inglizcha `-12%`).

## Ish tartibi

1. `spokenText` (hech qachon `displayText` emas) → edge-tts → `seg_NNN.mp3`
2. `seg_NNN.mp3` → WAV (44100 Hz, mono)
3. `pauseAfterMs` qiymatiga mos sukut (`anullsrc`) qo'shiladi
4. Segmentlar **tartib bilan** birlashtiriladi (ffmpeg concat)
5. Ikki bosqichli EBU R128 `loudnorm` (I=-16, TP=-1.5, LRA=11)
6. `voice_lesson_001.mp3` … `voice_lesson_010.mp3` (MP3 128 kbps)
7. Normallashtirilgan darslar birlashtirilib `voice_lessons_001_010_full.mp3`

Fon musiqasi va ovoz effektlari **qo'shilmaydi** — faqat nutq.
Vaqtinchalik segmentlar `audio/temp_segments/qNNN/` papkasida saqlanadi.

## Natija

Skript oxirida har bir fayl uchun davomiylik, hajm va ishlatilgan ovozni
jadval ko'rinishida chiqaradi.

## Tarmoq talabi

edge-tts `speech.platform.bing.com` hostiga ulanadi. Agar tarmoq uni bloklasa,
skript aniq xato beradi (`SkewAdjustmentError`, `CERTIFICATE_VERIFY_FAILED`
yoki `403`). Tekshirish:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' \
  'https://speech.platform.bing.com/consumer/speech/synthesize/readaloud/voices/list?trustedclienttoken=6A5AA1D4EAFF4E9FB37E23D68491D6F4'
```

`200` qaytmasa — host bloklangan, skriptni bloksiz tarmoqda ishga tushiring.
Korporativ proxy ortida `HTTPS_PROXY` va `SSL_CERT_FILE` avtomatik hisobga
olinadi (TLS tekshiruvi o'chirilmaydi).
