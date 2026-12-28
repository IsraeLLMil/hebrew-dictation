"""Hebrew dictation for Windows. Hold RIGHT CTRL, speak, release: the text is typed where the cursor is.
The icon by the clock shows the state; click it for the history, right-click it for the menu.
Sound is never saved; only the last recording stays in memory, so it can be played back.
log.txt keeps numbers only (length, loudness, certainty), no words. The texts are kept in history.json, on this computer only."""
import ctypes, json, os, queue, threading, time, tkinter as tk
from tkinter import font as tkfont
from ctypes import wintypes
import numpy as np
import pystray
from PIL import Image, ImageDraw, ImageTk
import sounddevice as sd

RATE = 16000
KEY = 0xA3          # right Ctrl
TAIL = 1.0          # keeps listening this long after the key is released
HISTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.json")
LOG = os.path.join(os.path.dirname(HISTORY), "log.txt")
KEEP = 200          # texts in the history
MIN_SECONDS = 0.35  # shorter presses are ignored
SILENCE = 0.003     # quieter than this: nothing was said, so do not let the model guess
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetAsyncKeyState.restype = ctypes.c_short


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):  # only here so that INPUT has the size Windows expects
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def type_text(s):
    """Types the text as Unicode key events; the clipboard is not touched."""
    raw = s.encode("utf-16-le")
    ev = []
    for i in range(0, len(raw), 2):
        c = int.from_bytes(raw[i:i + 2], "little")
        for up in (0, 2):
            ev.append(INPUT(1, _U(ki=KEYBDINPUT(0, c, 4 | up, 0, 0))))
    for i in range(0, len(ev), 40):
        part = ev[i:i + 40]
        n = user32.SendInput(len(part), (INPUT * len(part))(*part), ctypes.sizeof(INPUT))
        if n != len(part):
            raise OSError("Windows blocked typing into this window (is it running as administrator?)")
        time.sleep(0.004)


def loudness(a):
    n = len(a) // 1600
    return float(np.sqrt((a[:n * 1600].reshape(n, 1600) ** 2).mean(1)).max()) if n else 0.0


def load_history():
    try:
        with open(HISTORY, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_history(items):
    with open(HISTORY + ".tmp", "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(HISTORY + ".tmp", HISTORY)


class App:
    COLORS = {"load": "#8a8f98", "ready": "#3ecf8e", "rec": "#ff4d4f", "work": "#ffb020", "err": "#b04dff"}

    def __init__(self):
        self.chunks, self.recording, self.level = [], False, 0.0
        self.released, self.win, self.last = None, None, None
        self.history = load_history()
        self.jobs, self.ui = queue.Queue(), queue.Queue()
        self.root = tk.Tk()
        self.root.withdraw()
        self.icons = {k: self.draw(c) for k, c in self.COLORS.items()}
        # the menu runs in a thread of its own, so it only leaves messages for the main one
        self.tray = pystray.Icon("israellm-dictation", self.icons["load"], "הכתבה", pystray.Menu(
            pystray.MenuItem("היסטוריה", lambda: self.ui.put(("history", "")), default=True),
            pystray.MenuItem("השמעת ההקלטה האחרונה", lambda: self.ui.put(("play", ""))),
            pystray.MenuItem("יציאה", lambda: self.ui.put(("quit", "")))))
        self.tray.run_detached()
        self.show("load", "טוען מודל…")
        self.ready = False
        threading.Thread(target=self.worker, daemon=True).start()
        self.tick()

    @staticmethod
    def draw(color):
        """a white microphone on a coloured disc"""
        im = Image.new("RGBA", (256, 256))
        d = ImageDraw.Draw(im)
        d.ellipse((4, 4, 252, 252), fill=color)
        d.rounded_rectangle((98, 44, 158, 146), 30, fill="white")
        d.arc((72, 74, 184, 176), 0, 180, fill="white", width=16)
        d.rectangle((120, 172, 136, 204), fill="white")
        d.rounded_rectangle((90, 198, 166, 214), 8, fill="white")
        return im.resize((64, 64), Image.LANCZOS)

    def toggle_history(self):
        if self.win and self.win.winfo_exists():
            return self.win.destroy()
        w = self.win = tk.Toplevel(self.root, bg="#15171c")
        w.title("היסטוריית הכתבות")
        self.win_icon = ImageTk.PhotoImage(self.icons["ready"])
        w.iconphoto(False, self.win_icon)
        w.attributes("-topmost", True)
        area = wintypes.RECT()  # the screen without the taskbar
        user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0)
        w.geometry(f"500x420+{area.right - 520}+{area.bottom - 470}")
        bar = tk.Frame(w, bg="#15171c")
        bar.pack(fill="x", padx=12, pady=8)
        self.hint = tk.Label(bar, text="לחיצה על טקסט מעתיקה אותו", bg="#15171c", fg="#8a8f98", font=("Segoe UI", 10))
        self.hint.pack(side="right")
        tk.Button(bar, text="ניקוי ההיסטוריה", command=self.clear_history, bg="#262a32", fg="#f2f3f5", bd=0,
                  padx=10, font=("Segoe UI", 10)).pack(side="left")
        sc = tk.Scrollbar(w)
        sc.pack(side="left", fill="y")
        self.list = tk.Text(w, bg="#15171c", fg="#f2f3f5", bd=0, wrap="word", font=("Segoe UI", 12), padx=14,
                            cursor="hand2", yscrollcommand=sc.set, highlightthickness=0)
        self.list.pack(fill="both", expand=True)
        sc.config(command=self.list.yview)
        self.fill_history()

    def fill_history(self):
        if not (self.win and self.win.winfo_exists()):
            return
        t = self.list
        t.config(state="normal")
        t.delete("1.0", "end")
        for tag in t.tag_names():
            t.tag_delete(tag)
        t.tag_config("time", foreground="#8a8f98", font=("Segoe UI", 9), justify="right", spacing1=10)
        t.tag_config("body", justify="right")
        if not self.history:
            t.insert("end", "עדיין אין הכתבות", "body")
        for i, h in enumerate(reversed(self.history)):
            t.insert("end", h["time"] + "\n", "time")
            t.insert("end", self.rtl(h["text"]) + "\n", ("body", f"i{i}"))
            t.tag_bind(f"i{i}", "<Button-1>", lambda e, s=h["text"]: self.copy(s))
        t.config(state="disabled")

    def rtl(self, s):
        """Tk has no right-to-left paragraphs: break the lines here and mark each one as Hebrew."""
        f, lines = tkfont.Font(font=self.list.cget("font")), [""]
        for w in s.split():
            if lines[-1] and f.measure(lines[-1] + " " + w) > 430:
                lines.append("")
            lines[-1] = (lines[-1] + " " + w).strip()
        return "\n".join("\u202b" + x + "\u202c" for x in lines)

    def copy(self, s):
        self.root.clipboard_clear()
        self.root.clipboard_append(s)
        self.hint.config(text="הועתק ✓", fg="#3ecf8e")

    def clear_history(self):
        self.history = []
        save_history(self.history)
        self.fill_history()

    def remember(self, s):
        self.history = (self.history + [{"time": time.strftime("%d.%m.%Y %H:%M"), "text": s}])[-KEEP:]
        try:
            save_history(self.history)
        except OSError as x:
            print(x)
        self.fill_history()

    def show(self, state, text):
        self.state, self.status = state, text
        self.tray.icon = self.icons[state]
        self.tray.title = "הכתבה: " + text

    def quit(self):
        self.tray.stop()
        self.root.destroy()

    def audio(self, data, frames, t, status):
        self.level = float(np.abs(data).max())
        if self.recording:
            self.chunks.append(data[:, 0].copy())

    def start(self):
        sd.stop()  # a playback must not get into the new recording
        self.chunks = []
        try:  # the microphone is open only while the key is held
            self.stream = sd.InputStream(RATE, channels=1, dtype="float32", blocksize=320, latency="low", callback=self.audio)
            self.recording = True
            self.stream.start()
            self.show("rec", "מקשיב")
        except Exception as e:
            self.recording = False
            print(e)
            self.show("err", "אין גישה למיקרופון")

    def stop(self):
        self.recording = False
        self.stream.stop()
        self.stream.close()
        a = np.concatenate(self.chunks) if self.chunks else np.zeros(0, np.float32)
        self.last = a
        if len(a) >= MIN_SECONDS * RATE and np.abs(a).max() < 0.0002:
            return self.show("err", "המיקרופון מושתק")
        if len(a) < MIN_SECONDS * RATE or loudness(a) < SILENCE:
            return self.show("ready", "לא נשמע דיבור")
        self.show("work", "כותב…")
        self.jobs.put(a)

    def worker(self):
        try:
            from engine import Engine
            e = Engine()
        except Exception as x:
            print(x)
            return self.ui.put(("err", "המודל לא נטען"))
        self.ready = True
        self.ui.put(("ready", "מוכן להכתבה"))
        while True:
            a = self.jobs.get()
            t = time.perf_counter()
            try:
                s = e.text(a)
                with open(LOG, "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%d.%m %H:%M:%S')} {e.info} peak {np.abs(a).max():.3f} "
                            f"zeros {(a == 0).mean():.0%} {'written' if s else 'unsure' if s is None else 'no speech'}\n")
                if s:
                    self.ui.put(("text", s))  # first the history: the text is safe even if typing fails
                    type_text(s + " ")
                self.ui.put(("ready", f"{time.perf_counter() - t:.1f} שניות" if s else "לא הבנתי, נסו שוב" if s is None else "לא נשמע דיבור"))
            except Exception as x:
                print(x)
                self.ui.put(("err", "הכתיבה נכשלה"))

    def tick(self):
        while not self.ui.empty():
            m = self.ui.get()
            if m[0] == "text":
                self.remember(m[1])
            elif m[0] == "history":
                self.toggle_history()
            elif m[0] == "play":
                if self.last is not None and not self.recording:
                    sd.play(self.last, RATE)
            elif m[0] == "quit":
                return self.quit()
            elif not self.recording:
                self.show(*m)
        down = bool(user32.GetAsyncKeyState(KEY) & 0x8000)
        if self.ready and down and not self.recording:
            self.start()
        elif self.recording and down:
            self.released = None  # pressed again in time: the same dictation goes on
        elif self.recording:
            now = time.perf_counter()
            self.released = self.released or now
            if now - self.released >= TAIL:
                self.released = None
                self.stop()
        self.root.after(15, self.tick)


if __name__ == "__main__":
    # a second copy would type every sentence twice
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    only_one = kernel32.CreateMutexW(None, False, "israellm-dictation")
    if ctypes.get_last_error() == 183:
        user32.MessageBoxW(None, "ההכתבה כבר פועלת. חפשו את האייקון ליד השעון.", "הכתבה", 0x180040)
        raise SystemExit
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    App().root.mainloop()
