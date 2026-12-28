"""engine.py: speech -> Hebrew text, on this computer only."""
import glob, os, re, site, sys

MODEL = "ivrit-ai/whisper-large-v3-turbo-ct2"
# English names that should stay in Latin letters. Add your own.
WORDS = "Claude Code, Codex, ChatGPT, Gemini, Cloudflare, API, prompt, GitHub"


def _cuda_dlls():
    for base in site.getsitepackages():
        for d in glob.glob(os.path.join(base, "nvidia", "*", "bin")):
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]


_cuda_dlls()
import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps

UNSURE = -0.7  # real sentences score about -0.1, invented ones about -1.2


def load_fixes():
    out = []
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixes.txt"), encoding="utf-8") as f:
        for line in f:
            if "=" in line and not line.startswith("#"):
                a, b = (x.strip() for x in line.split("=", 1))
                # whole words, with an optional Hebrew prefix letter (ב, ל, ו...) kept in place
                out.append((re.compile(r"(?<!\w)([ובלכמשה]{0,2}-?)" + re.escape(a) + r"(?!\w)", re.I), b))
    return out


class Engine:
    def __init__(self, model=MODEL, device="auto", words=WORDS):
        self.words, self.fixes = words, load_fixes()
        order = [("cuda", "float16"), ("cpu", "int8")]
        if device != "auto":
            order = [o for o in order if o[0] == device]
        err = None
        for dev, kind in order:
            try:
                self.m = WhisperModel(model, device=dev, compute_type=kind)
                # warm-up; also proves the GPU libraries load
                list(self.m.transcribe(np.zeros(16000, np.float32), language="he")[0])
                self.device = dev
                return
            except Exception as e:
                err = e
                print(f"{dev} unavailable: {e}", file=sys.stderr)
        raise err

    def text(self, audio):
        """audio: float32 mono 16 kHz. Returns "" when there is no speech, None when the model is only guessing."""
        self.info = {"seconds": round(len(audio) / 16000, 1), "speech": 0.0, "sure": None}
        # Given noise, the model invents sentences: find the speech first and cut the noise around it.
        parts = get_speech_timestamps(audio, VadOptions(threshold=0.35, min_speech_duration_ms=150))
        self.info["speech"] = round(sum(p["end"] - p["start"] for p in parts) / 16000, 1)
        if not parts:
            return ""
        audio = audio[max(0, parts[0]["start"] - 4800):parts[-1]["end"] + 4800]
        segs, _ = self.m.transcribe(
            audio, language="he", beam_size=5, hotwords=self.words or None,
            condition_on_previous_text=False, without_timestamps=True)
        segs = list(segs)
        if not segs:
            return ""
        self.info["sure"] = round(min(s.avg_logprob for s in segs), 2)
        segs = [s for s in segs if s.avg_logprob > UNSURE]
        if not segs:
            return None
        out = " ".join(s.text.strip() for s in segs).strip()
        for a, b in self.fixes:
            out = a.sub(lambda m: m[1] + ("-" if m[1] and m[1][-1] != "-" and b[0].isascii() else "") + b, out)
        return out
