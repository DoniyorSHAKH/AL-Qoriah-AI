#!/usr/bin/env python3
"""Generate the 1-10 voice lessons from voice_lessons_001_010.json using edge-tts.

Pipeline per question:
  spokenText -> edge-tts (uz-UZ or en-US voice) -> segment mp3
  segment mp3 -> wav -> + pauseAfterMs of silence
  concat segments in order -> loudness-normalised voice_lesson_NNN.mp3

All ten lessons are then concatenated into voice_lessons_001_010_full.mp3.
No background music, no sound effects: speech only.

Usage:
    python3 tools/generate_voice_lessons.py
    python3 tools/generate_voice_lessons.py --json data/voice_lessons_001_010.json --out audio
"""

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time

# --- Voice configuration: preferred voice first, fallback second ------------
UZ_VOICES = ["uz-UZ-MadinaNeural", "uz-UZ-SardorNeural"]
EN_VOICES = ["en-US-JennyNeural", "en-US-GuyNeural"]

# EBU R128 target applied to every produced mp3 so they all sound equally loud.
LOUDNORM = "I=-16:TP=-1.5:LRA=11"
SAMPLE_RATE = 44100
CHANNELS = 1
MP3_BITRATE = "128k"

QUESTION_START, QUESTION_END = 1, 10

NETWORK_HINT = (
    "edge-tts 'speech.platform.bing.com' hostiga HTTPS orqali ulana olishi shart.\n"
    "  Quyidagi xatolar deyarli har doim tarmoq blokini bildiradi:\n"
    "    - SkewAdjustmentError: No server date in headers.  (proxy CONNECT so'rovini rad etdi)\n"
    "    - CERTIFICATE_VERIFY_FAILED                        (proxy CA ishonchli emas)\n"
    "    - 403 / WSServerHandshakeError                     (egress siyosati hostni bloklagan)\n"
    "  Tekshiring:\n"
    "    curl -sS -o /dev/null -w '%{http_code}\\n' \\\n"
    "      'https://speech.platform.bing.com/consumer/speech/synthesize/readaloud/voices/list"
    "?trustedclienttoken=6A5AA1D4EAFF4E9FB37E23D68491D6F4'\n"
    "  200 qaytmasa, host bloklangan: skriptni bloksiz tarmoqda ishga tushiring."
)
MAX_RETRIES = 4


# --- small helpers ----------------------------------------------------------
def run(cmd, **kw):
    """Run a command, returning the CompletedProcess. Never hides stderr."""
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def die(msg):
    print(f"\nXATO: {msg}", file=sys.stderr)
    sys.exit(1)


def ffprobe_duration(path):
    p = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path])
    if p.returncode != 0:
        die(f"ffprobe {path} muvaffaqiyatsiz:\n{p.stderr}")
    return float(p.stdout.strip())


def fmt_duration(seconds):
    m, s = divmod(int(round(seconds)), 60)
    return f"{m:02d}:{s:02d}"


def fmt_size(nbytes):
    return f"{nbytes / (1024 * 1024):.2f} MB"


def rate_percent(rate):
    """0.88 -> '-12%', 1.0 -> '+0%' (edge-tts rate syntax)."""
    pct = int(round((rate - 1.0) * 100))
    return f"{pct:+d}%"


# --- network: corporate proxy / custom CA support ---------------------------
PROXY = None


def configure_network():
    """Honour HTTPS_PROXY and a custom CA bundle.

    edge-tts uses aiohttp with trust_env disabled and its own certifi-backed
    SSL context, so behind a proxy it neither sees HTTPS_PROXY nor trusts the
    proxy CA. We pass the proxy explicitly and *add* the extra CA to the
    context -- certificate verification stays enabled.
    """
    global PROXY
    PROXY = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")

    if ca and os.path.exists(ca):
        loaded = []
        for mod_name in ("edge_tts.communicate", "edge_tts.voices"):
            try:
                mod = __import__(mod_name, fromlist=["_SSL_CTX"])
                ctx = getattr(mod, "_SSL_CTX", None)
                if ctx is not None and id(ctx) not in loaded:
                    ctx.load_verify_locations(cafile=ca)
                    loaded.append(id(ctx))
            except Exception as exc:  # noqa: BLE001
                print(f"  OGOHLANTIRISH: {mod_name} uchun CA yuklanmadi: {exc}")
        if loaded:
            print(f"  CA bundle : {ca}")
    if PROXY:
        print(f"  Proxy     : {PROXY}")


# --- step 1: dependency checks ---------------------------------------------
def check_dependencies():
    print("=" * 70)
    print("1-QADAM: Python, ffmpeg va edge-tts tekshirilmoqda")
    print("=" * 70)

    print(f"  Python    : {sys.version.split()[0]} ({sys.executable})")

    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if not path:
            die(f"{tool} topilmadi. O'rnating: apt-get install -y ffmpeg "
                "(macOS: brew install ffmpeg)")
        ver = run([tool, "-version"]).stdout.splitlines()[0]
        print(f"  {tool:<10}: {ver.split(' version ')[-1].split()[0]} ({path})")

    try:
        import edge_tts  # noqa: F401
    except ImportError:
        print("  edge-tts  : topilmadi -> 'pip install edge-tts' ishga tushirilmoqda")
        p = run([sys.executable, "-m", "pip", "install", "edge-tts"])
        if p.returncode != 0:
            die(f"edge-tts o'rnatilmadi:\n{p.stdout}\n{p.stderr}")
        try:
            import edge_tts  # noqa: F401
        except ImportError as exc:
            die(f"edge-tts o'rnatildi, lekin import qilinmadi: {exc}")

    import edge_tts
    print(f"  edge-tts  : {getattr(edge_tts, '__version__', 'noma’lum')}")
    configure_network()
    print()


# --- step 2: voice discovery + fallback ------------------------------------
def list_voices():
    """`edge-tts --list-voices` -> set of ShortNames. Empty set if unreachable."""
    print("=" * 70)
    print("2-QADAM: edge-tts --list-voices bilan ovozlar tekshirilmoqda")
    print("=" * 70)

    exe = shutil.which("edge-tts") or None
    cmd = [exe, "--list-voices"] if exe else [sys.executable, "-m", "edge_tts", "--list-voices"]
    if PROXY:
        cmd += ["--proxy", PROXY]
    p = run(cmd)
    if p.returncode != 0:
        print("  OGOHLANTIRISH: ovozlar ro'yxatini olib bo'lmadi. edge-tts xatosi:")
        print("  " + (p.stderr.strip().splitlines() or ["(bo'sh)"])[-1])
        print("  Ovozlar to'g'ridan-to'g'ri sintez sinovi orqali tanlanadi.\n")
        return set()

    names = set(re.findall(r"\b([a-z]{2,3}-[A-Z]{2}-[A-Za-z]+Neural)\b", p.stdout))
    print(f"  Jami mavjud ovozlar: {len(names)}")
    for v in UZ_VOICES + EN_VOICES:
        print(f"    {'[bor]' if v in names else '[yo‘q]'} {v}")
    print()
    return names


async def _synth(text, voice, rate, out_path):
    """One edge-tts synthesis call. Raises on failure or empty audio."""
    import edge_tts
    communicate = edge_tts.Communicate(text, voice, rate=rate, proxy=PROXY)
    await communicate.save(out_path)
    if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
        raise RuntimeError("edge-tts bo'sh audio qaytardi (0 bayt)")


def synthesize(text, voice, rate, out_path):
    """Synthesise with retries. Returns None on success, else the error string."""
    last = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            asyncio.run(_synth(text, voice, rate, out_path))
            return None
        except Exception as exc:  # noqa: BLE001 - report every failure verbatim
            last = f"{type(exc).__name__}: {exc}"
            if os.path.exists(out_path):
                os.remove(out_path)
            if attempt < MAX_RETRIES:
                delay = 2 ** attempt
                print(f"      urinish {attempt}/{MAX_RETRIES} xato ({last}); "
                      f"{delay}s kutilmoqda...")
                time.sleep(delay)
    return last


def pick_voice(candidates, available, rate, tmp_dir, label):
    """Pick the first candidate that is listed AND actually synthesises."""
    for voice in candidates:
        if available and voice not in available:
            print(f"  {label}: {voice} ro'yxatda yo'q -> keyingisiga o'tilmoqda")
            continue
        probe = os.path.join(tmp_dir, f"probe_{voice}.mp3")
        err = synthesize("Test.", voice, rate, probe)
        if err is None:
            os.remove(probe)
            print(f"  {label}: {voice} TANLANDI (rate={rate})")
            return voice
        print(f"  {label}: {voice} ishlamadi -> {err}")
    die(f"{label} uchun ishlaydigan ovoz topilmadi: {candidates}.\n"
        + NETWORK_HINT)


# --- step 3: audio assembly -------------------------------------------------
def to_wav(src_mp3, dst_wav):
    p = run(["ffmpeg", "-y", "-loglevel", "error", "-i", src_mp3,
             "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
             "-c:a", "pcm_s16le", dst_wav])
    if p.returncode != 0:
        die(f"mp3 -> wav konvertatsiya xatosi ({src_mp3}):\n{p.stderr}")


def make_silence(ms, dst_wav):
    p = run(["ffmpeg", "-y", "-loglevel", "error",
             "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono",
             "-t", f"{ms / 1000:.3f}", "-c:a", "pcm_s16le", dst_wav])
    if p.returncode != 0:
        die(f"{ms} ms sukut yaratilmadi:\n{p.stderr}")


def concat_wavs(wav_paths, dst_wav, list_path):
    with open(list_path, "w", encoding="utf-8") as fh:
        for w in wav_paths:
            fh.write(f"file '{os.path.abspath(w)}'\n")
    p = run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
             "-i", list_path, "-c", "copy", dst_wav])
    if p.returncode != 0:
        die(f"Segmentlarni birlashtirishda xato:\n{p.stderr}")


def normalize(src_wav, dst_wav):
    """Two-pass EBU R128 loudnorm so every file lands on the same loudness."""
    p1 = run(["ffmpeg", "-hide_banner", "-i", src_wav,
              "-af", f"loudnorm={LOUDNORM}:print_format=json", "-f", "null", "-"])
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p1.stderr, re.S)
    if not match:
        die(f"loudnorm 1-o'tish o'lchovlari o'qilmadi:\n{p1.stderr[-2000:]}")
    m = json.loads(match.group(0))

    af = (f"loudnorm={LOUDNORM}"
          f":measured_I={m['input_i']}:measured_TP={m['input_tp']}"
          f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
          f":offset={m['target_offset']}:linear=true:print_format=summary")
    p2 = run(["ffmpeg", "-y", "-loglevel", "error", "-i", src_wav, "-af", af,
              "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
              "-c:a", "pcm_s16le", dst_wav])
    if p2.returncode != 0:
        die(f"loudnorm 2-o'tish xatosi:\n{p2.stderr}")


def to_mp3(src_wav, dst_mp3):
    p = run(["ffmpeg", "-y", "-loglevel", "error", "-i", src_wav,
             "-c:a", "libmp3lame", "-b:a", MP3_BITRATE,
             "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), dst_mp3])
    if p.returncode != 0:
        die(f"mp3 kodlash xatosi ({dst_mp3}):\n{p.stderr}")


def build_question(question, voices, rates, tmp_root, out_dir):
    qnum = question["questionNumber"]
    segments = question["segments"]
    tmp_dir = os.path.join(tmp_root, f"q{qnum:03d}")
    os.makedirs(tmp_dir, exist_ok=True)

    print(f"\n--- {qnum}-savol: {len(segments)} segment ---")
    pieces, used = [], {}

    for idx, seg in enumerate(segments, start=1):
        lang = seg["language"]
        if lang not in voices:
            die(f"{qnum}-savol, {idx}-segment: qo'llab-quvvatlanmaydigan til '{lang}'")
        voice, rate = voices[lang], rates[lang]
        text = seg["spokenText"]          # spokenText, never displayText

        seg_mp3 = os.path.join(tmp_dir, f"seg_{idx:03d}.mp3")
        err = synthesize(text, voice, rate, seg_mp3)
        if err is not None:
            die(f"{qnum}-savol, {idx}-segment sintez qilinmadi ({voice}): {err}\n"
                f"Matn: {text[:80]!r}")

        seg_wav = os.path.join(tmp_dir, f"seg_{idx:03d}.wav")
        to_wav(seg_mp3, seg_wav)
        pieces.append(seg_wav)
        used[lang] = voice

        pause = int(seg.get("pauseAfterMs", 0) or 0)
        if pause > 0:
            sil = os.path.join(tmp_dir, f"sil_{idx:03d}.wav")
            make_silence(pause, sil)
            pieces.append(sil)

        print(f"  [{idx:>3}/{len(segments)}] {lang} {voice.split('-')[-1]:<14} "
              f"+{pause:>4}ms  {text[:52]}")

    raw = os.path.join(tmp_dir, "joined.wav")
    concat_wavs(pieces, raw, os.path.join(tmp_dir, "concat.txt"))

    norm = os.path.join(tmp_dir, "normalized.wav")
    normalize(raw, norm)

    out_mp3 = os.path.join(out_dir, f"voice_lesson_{qnum:03d}.mp3")
    to_mp3(norm, out_mp3)
    print(f"  -> {out_mp3}  ({fmt_duration(ffprobe_duration(out_mp3))}, "
          f"{fmt_size(os.path.getsize(out_mp3))})")
    return out_mp3, norm, used


# --- main -------------------------------------------------------------------
def main():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", default=os.path.join(here, "data", "voice_lessons_001_010.json"))
    ap.add_argument("--out", default=os.path.join(here, "audio"))
    ap.add_argument("--tmp", default=os.path.join(here, "audio", "temp_segments"))
    ap.add_argument("--keep-temp", action="store_true",
                    help="vaqtinchalik segmentlarni o'chirmaslik (default: saqlanadi)")
    args = ap.parse_args()

    check_dependencies()

    with open(args.json, encoding="utf-8") as fh:
        data = json.load(fh)

    tts = data.get("ttsSettings", {})
    rates = {
        "uz-UZ": rate_percent(tts.get("uzbek", {}).get("recommendedRate", 1.0)),
        "en-US": rate_percent(tts.get("english", {}).get("recommendedRate", 1.0)),
    }

    os.makedirs(args.out, exist_ok=True)
    os.makedirs(args.tmp, exist_ok=True)

    available = list_voices()
    print("=" * 70)
    print("Ovozlar tanlanmoqda (ishlamasa zaxira ovozga o'tiladi)")
    print("=" * 70)
    voices = {
        "uz-UZ": pick_voice(UZ_VOICES, available, rates["uz-UZ"], args.tmp, "uz-UZ"),
        "en-US": pick_voice(EN_VOICES, available, rates["en-US"], args.tmp, "en-US"),
    }

    questions = [q for q in data["questions"]
                 if QUESTION_START <= q["questionNumber"] <= QUESTION_END]
    questions.sort(key=lambda q: q["questionNumber"])
    if len(questions) != QUESTION_END - QUESTION_START + 1:
        die(f"1-10 savollar to'liq emas, topildi: "
            f"{[q['questionNumber'] for q in questions]}")

    print("\n" + "=" * 70)
    print(f"3-QADAM: {QUESTION_START}-{QUESTION_END} savollar uchun audio yaratilmoqda")
    print("=" * 70)

    lesson_files, norm_wavs, used_voices = [], [], {}
    for q in questions:
        mp3, norm, used = build_question(q, voices, rates, args.tmp, args.out)
        lesson_files.append(mp3)
        norm_wavs.append(norm)
        used_voices[q["questionNumber"]] = used

    # Full file: concatenate the already-normalised lessons, so loudness stays
    # identical to the individual mp3s instead of being scaled a second time.
    print("\n" + "=" * 70)
    print("4-QADAM: To'liq fayl yig'ilmoqda")
    print("=" * 70)
    full_wav = os.path.join(args.tmp, "full.wav")
    concat_wavs(norm_wavs, full_wav, os.path.join(args.tmp, "full_concat.txt"))
    full_mp3 = os.path.join(args.out, "voice_lessons_001_010_full.mp3")
    to_mp3(full_wav, full_mp3)

    # --- report -------------------------------------------------------------
    print("\n" + "=" * 70)
    print("YAKUNIY HISOBOT")
    print("=" * 70)
    print(f"{'Fayl':<36}{'Davomiylik':>12}{'Hajm':>12}  Ovozlar")
    print("-" * 78)
    total = 0.0
    for mp3 in lesson_files:
        qnum = int(re.search(r"(\d{3})", os.path.basename(mp3)).group(1))
        dur = ffprobe_duration(mp3)
        total += dur
        vs = ", ".join(sorted(set(used_voices[qnum].values())))
        print(f"{os.path.basename(mp3):<36}{fmt_duration(dur):>12}"
              f"{fmt_size(os.path.getsize(mp3)):>12}  {vs}")
    print("-" * 78)
    fdur = ffprobe_duration(full_mp3)
    print(f"{os.path.basename(full_mp3):<36}{fmt_duration(fdur):>12}"
          f"{fmt_size(os.path.getsize(full_mp3)):>12}  "
          f"{', '.join(sorted(set(voices.values())))}")
    print()
    print(f"  O'zbekcha ovoz : {voices['uz-UZ']}  (rate {rates['uz-UZ']})")
    print(f"  Inglizcha ovoz : {voices['en-US']}  (rate {rates['en-US']})")
    print(f"  Loudness       : EBU R128 {LOUDNORM} (barcha fayllar bir xil)")
    print(f"  Format         : MP3 {MP3_BITRATE}, {SAMPLE_RATE} Hz, "
          f"{'mono' if CHANNELS == 1 else 'stereo'}")
    print(f"  Fon musiqasi   : yo'q | Ovoz effektlari: yo'q")
    print(f"  10 dars jami   : {fmt_duration(total)}")
    print(f"  Chiqish papkasi: {args.out}")
    print(f"  Vaqtinchalik   : {args.tmp}")

    if not args.keep_temp:
        pass  # temp segments are kept on purpose; --keep-temp reserved for clarity


if __name__ == "__main__":
    main()
