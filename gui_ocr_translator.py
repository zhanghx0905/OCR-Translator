from __future__ import annotations

import ctypes
import http.cookiejar
import json
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import BOTH, LEFT, X, Button, Canvas, Entry, Frame, Label, OptionMenu, StringVar, Tk, Toplevel, filedialog, messagebox

from PIL import Image, ImageChops, ImageGrab, ImageOps, ImageTk


APP_DIR = Path(__file__).resolve().parent
OCR_SCRIPT = APP_DIR / "ocr_windows.ps1"
PROCESSED_PATH = APP_DIR / "last_capture_processed.png"
LOG_PATH = APP_DIR / "ocr_translator.log"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36 Edg/125.0"
LOG_LOCK = threading.Lock()
FRAME_DIFF_THRESHOLD = 0.12

ENGLISH_RE = re.compile(r"[A-Za-z]")
SPACE_RE = re.compile(r"\s+")


def content_lines(text: str) -> list[str]:
    return [SPACE_RE.sub(" ", line).strip() for line in text.replace("\r", "\n").split("\n") if line.strip()]


def split_speaker_text(text: str) -> tuple[str, str, str]:
    lines = content_lines(text)
    if not lines:
        return "", text, "none"

    first = lines[0]
    if ":" in first and first.index(":") <= 32:
        speaker, rest = first.split(":", 1)
        speaker = speaker.strip()
        rest = rest.strip()
        if speaker and 1 <= len(speaker.split()) <= 5:
            body = "\n".join(([rest] if rest else []) + lines[1:]).strip()
            if body:
                return speaker, body, "colon"

    if len(lines) >= 2:
        words = first.split()
        has_sentence_punctuation = any(ch in first for ch in ".?!,;，。！？")
        has_digit = any(ch.isdigit() for ch in first)
        if 1 <= len(words) <= 5 and len(first) <= 40 and not has_sentence_punctuation and not has_digit:
            return first, "\n".join(lines[1:]).strip(), "line"

    return "", text, "none"


def join_speaker_translation(speaker: str, translation: str, mode: str) -> str:
    if not speaker:
        return translation
    if mode == "colon":
        return f"{speaker}: {translation}"
    return f"{speaker}\n{translation}"


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
    with LOG_LOCK:
        with LOG_PATH.open("a", encoding="utf-8", errors="replace") as f:
            f.write(line)


def virtual_screen_rect() -> tuple[int, int, int, int]:
    user32 = ctypes.windll.user32
    left = user32.GetSystemMetrics(76)
    top = user32.GetSystemMetrics(77)
    width = user32.GetSystemMetrics(78)
    height = user32.GetSystemMetrics(79)
    return left, top, left + width, top + height


def normalize_ocr_text(text: str) -> str:
    lines = []
    for raw in text.replace("\r", "\n").split("\n"):
        line = SPACE_RE.sub(" ", raw).strip()
        if not line:
            continue
        if len(line) <= 1:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def is_english_text(text: str) -> bool:
    if not text:
        return False
    if len(text) > 800:
        return False
    letters = len(ENGLISH_RE.findall(text))
    return letters >= 3


def preprocess_for_ocr(image: Image.Image) -> Image.Image:
    image = image.convert("L")
    image = ImageOps.autocontrast(image)
    width, height = image.size
    scale = 2 if width < 1200 else 1
    if scale > 1:
        image = image.resize((width * scale, height * scale))
    image = image.point(lambda p: 255 if p > 150 else 0)
    return image.convert("RGB")


def run_windows_ocr(image: Image.Image) -> str:
    processed = preprocess_for_ocr(image)
    processed.save(PROCESSED_PATH)
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(OCR_SCRIPT),
            "-ImagePath",
            str(PROCESSED_PATH),
            "-Language",
            "en",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=12,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Windows OCR failed")
    return normalize_ocr_text(result.stdout)


def frame_fingerprint(image: Image.Image) -> Image.Image:
    return ImageOps.grayscale(image).resize((96, 32))


def frame_difference(a: Image.Image | None, b: Image.Image) -> float:
    if a is None:
        return 999.0
    diff = ImageChops.difference(a, b)
    histogram = diff.histogram()
    total = sum(histogram)
    if total <= 0:
        return 0.0
    return sum(value * count for value, count in enumerate(histogram)) / total


class MicrosoftFreeTranslator:
    """Uses Bing Translator's public web endpoint. It is free but unofficial and may change."""

    def __init__(self) -> None:
        self.cache: dict[str, str] = {}
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookie_jar))
        self.ig = ""
        self.iid = "translator.5026"
        self.key = ""
        self.token = ""
        self.session_time = 0.0
        self.count = 0

    def translate(self, text: str) -> str:
        if text in self.cache:
            return self.cache[text]
        self.ensure_session()
        self.count += 1
        params = urllib.parse.urlencode(
            {
                "isVertical": "1",
                "IG": self.ig,
                "IID": f"{self.iid}.{self.count}",
            }
        )
        url = f"https://www.bing.com/ttranslatev3?{params}"
        form = urllib.parse.urlencode(
            {
                "fromLang": "en",
                "to": "zh-Hans",
                "text": text,
                "token": self.token,
                "key": self.key,
                "tryFetchingGenderDebiasedTranslations": "true",
            }
        ).encode("utf-8")
        request = urllib.request.Request(url, data=form, method="POST")
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        request.add_header("Accept", "application/json")
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("Referer", "https://www.bing.com/translator")
        with self.opener.open(request, timeout=12) as response:
            data = json.loads(response.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("statusCode") == 205:
            self.ig = ""
            self.key = ""
            self.token = ""
            return self.translate(text)
        translated = data[0]["translations"][0]["text"].strip()
        self.cache[text] = translated
        return translated

    def ensure_session(self) -> None:
        if self.ig and self.key and self.token and time.time() - self.session_time < 1800:
            return
        request = urllib.request.Request("https://www.bing.com/translator")
        request.add_header("User-Agent", USER_AGENT)
        with self.opener.open(request, timeout=12) as response:
            html = response.read().decode("utf-8", errors="ignore")

        ig_match = re.search(r'IG:"([A-Fa-f0-9]+)"', html) or re.search(r'"IG"\s*:\s*"([A-Fa-f0-9]+)"', html)
        iid_match = re.search(r'id="rich_tta"[^>]*data-iid="([^"]+)"', html)
        abuse_match = re.search(r"params_AbusePreventionHelper\s*=\s*\[(.*?)\]", html)
        if not ig_match or not abuse_match:
            raise RuntimeError("Bing Translator token was not found on the page.")

        abuse_values = re.findall(r'"([^"]*)"|(\d+)', abuse_match.group(1))
        flattened = [a or b for a, b in abuse_values]
        if len(flattened) < 2:
            raise RuntimeError("Bing Translator token format changed.")

        self.ig = ig_match.group(1)
        self.iid = iid_match.group(1) if iid_match else "translator.5026"
        self.key = flattened[0]
        self.token = flattened[1]
        self.session_time = time.time()
        self.count = 0


class GoogleFreeTranslator:
    """Uses Google's public web translation endpoint. It is fast but unofficial and may change."""

    def __init__(self) -> None:
        self.cache: dict[str, str] = {}

    def translate(self, text: str) -> str:
        if text in self.cache:
            return self.cache[text]
        url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": "en",
                "tl": "zh-CN",
                "dt": "t",
                "q": text,
            }
        )
        request = urllib.request.Request(url)
        request.add_header("User-Agent", USER_AGENT)
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read().decode("utf-8"))
        translated = "".join(part[0] for part in data[0] if part and part[0]).strip()
        self.cache[text] = translated
        return translated


class Overlay:
    def __init__(self, root: Tk) -> None:
        self.window = Toplevel(root)
        self.window.title("中文翻译")
        self.window.attributes("-topmost", True)
        self.window.configure(bg="#111111")
        self.window.geometry("900x130+180+740")
        self.label = Label(
            self.window,
            text="等待英文对白...",
            bg="#111111",
            fg="#f7f7f7",
            font=("Microsoft YaHei UI", 20),
            justify="left",
            wraplength=860,
            padx=18,
            pady=14,
        )
        self.label.pack(fill=BOTH, expand=True)

    def set_text(self, text: str) -> None:
        self.label.configure(text=text or "等待英文对白...")


class ScreenRegionSelector:
    def __init__(self, root: Tk):
        self.root = root
        self.result: tuple[int, int, int, int] | None = None
        self.start_x = 0
        self.start_y = 0
        self.rect_id = None
        left, top, right, bottom = virtual_screen_rect()
        self.screen_left = left
        self.screen_top = top
        self.window = Toplevel(root)
        self.window.title("选择翻译范围")
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.attributes("-alpha", 0.35)
        self.window.geometry(f"{right - left}x{bottom - top}{left:+d}{top:+d}")
        self.canvas = Canvas(self.window, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill=BOTH, expand=True)
        self.canvas.create_text(
            30,
            30,
            anchor="nw",
            fill="white",
            font=("Microsoft YaHei UI", 20),
            text="拖拽选择英文对白区域。按 Esc 取消。",
        )
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.window.bind("<Escape>", self.cancel)
        self.window.focus_force()

    def on_press(self, event) -> None:
        self.start_x = event.x
        self.start_y = event.y
        self.rect_id = self.canvas.create_rectangle(
            self.start_x,
            self.start_y,
            self.start_x,
            self.start_y,
            outline="#00ff66",
            width=4,
        )

    def on_drag(self, event) -> None:
        if self.rect_id is not None:
            self.canvas.coords(self.rect_id, self.start_x, self.start_y, event.x, event.y)

    def on_release(self, event) -> None:
        x1, x2 = sorted((self.start_x, event.x))
        y1, y2 = sorted((self.start_y, event.y))
        if x2 - x1 >= 20 and y2 - y1 >= 20:
            self.result = (
                self.screen_left + int(x1),
                self.screen_top + int(y1),
                self.screen_left + int(x2),
                self.screen_top + int(y2),
            )
        self.window.destroy()

    def cancel(self, _event=None) -> None:
        self.result = None
        self.window.destroy()

    def select(self) -> tuple[int, int, int, int] | None:
        self.root.wait_window(self.window)
        return self.result


class OcrTranslatorApp:
    def __init__(self) -> None:
        self.root = Tk()
        self.root.title("VN OCR Translator")
        self.root.geometry("820x560")
        self.running = False
        self.translators = {
            "Google fast": GoogleFreeTranslator(),
            "Bing quality": MicrosoftFreeTranslator(),
        }
        self.overlay = Overlay(self.root)
        self.last_text = ""
        self.last_translation = ""
        self.photo = None
        self.last_capture_image: Image.Image | None = None
        self.manual_box: tuple[int, int, int, int] | None = None
        self.history: list[tuple[str, str]] = []
        self.capture_lock = threading.Lock()
        self.last_frame_fingerprint: Image.Image | None = None

        self.status = StringVar(value="先点击“画框选择范围”，只框住游戏英文对白。")
        self.interval = StringVar(value="0.5")
        self.provider = StringVar(value="Google fast")
        self.context_lines = StringVar(value="3")
        self.ocr_text = StringVar(value="")
        self.translated_text = StringVar(value="")

        self._build()

    def _build(self) -> None:
        toolbar = Frame(self.root, padx=10, pady=8)
        toolbar.pack(fill=X)
        Button(toolbar, text="画框选择范围", command=self.draw_ocr_box).pack(side=LEFT)
        Button(toolbar, text="开始监控", command=self.start).pack(side=LEFT, padx=6)
        Button(toolbar, text="停止", command=self.stop).pack(side=LEFT)
        Button(toolbar, text="单次识别", command=self.capture_once_threaded).pack(side=LEFT, padx=6)
        Button(toolbar, text="保存截图", command=self.save_capture).pack(side=LEFT)
        Button(toolbar, text="清除画框", command=self.clear_ocr_box).pack(side=LEFT, padx=6)
        Button(toolbar, text="清空上下文", command=self.clear_context).pack(side=LEFT)

        settings = Frame(self.root, padx=10)
        settings.pack(fill=X)
        Label(settings, text="间隔秒").pack(side=LEFT)
        Entry(settings, textvariable=self.interval, width=6).pack(side=LEFT, padx=(4, 16))
        Label(settings, text="翻译接口").pack(side=LEFT)
        OptionMenu(settings, self.provider, *self.translators.keys()).pack(side=LEFT, padx=(4, 16))
        Label(settings, text="上下文条数").pack(side=LEFT)
        Entry(settings, textvariable=self.context_lines, width=4).pack(side=LEFT, padx=(4, 16))
        Label(settings, text="提示：OCR 只能识别当前屏幕上可见的画框内容；不要让其他窗口盖住游戏对白。").pack(side=LEFT)

        main = Frame(self.root, padx=10, pady=8)
        main.pack(fill=BOTH, expand=True)

        right = Frame(main)
        right.pack(fill=BOTH, expand=True)
        Label(right, text="截取区域预览").pack(anchor="w")
        self.preview = Label(right, bg="#222222", width=54, height=14)
        self.preview.pack(fill=BOTH, expand=True)

        text_area = Frame(self.root, padx=10, pady=8)
        text_area.pack(fill=X)
        Label(text_area, text="OCR 英文").pack(anchor="w")
        Entry(text_area, textvariable=self.ocr_text).pack(fill=X)
        Label(text_area, text="中文翻译").pack(anchor="w", pady=(8, 0))
        Entry(text_area, textvariable=self.translated_text).pack(fill=X)
        Label(self.root, textvariable=self.status, anchor="w", padx=10).pack(fill=X, pady=(0, 8))

    def selected_capture_box(self) -> tuple[int, int, int, int] | None:
        return self.manual_box

    def draw_ocr_box(self) -> None:
        was_running = self.running
        self.running = False
        self.root.iconify()
        self.root.after(200, lambda: self._draw_ocr_box_after_hide(was_running))

    def _draw_ocr_box_after_hide(self, resume: bool) -> None:
        try:
            selector = ScreenRegionSelector(self.root)
            box = selector.select()
            if box:
                self.manual_box = box
                self.reset_frame_cache()
                self.status.set(f"已选择 OCR 范围: {box[0]}, {box[1]}, {box[2]}, {box[3]}")
                self.capture_once_threaded()
        finally:
            self.root.deiconify()
            if resume:
                self.running = True
                self.schedule_next()

    def clear_ocr_box(self) -> None:
        self.manual_box = None
        self.reset_frame_cache()
        self.status.set("已清除画框。请重新点击“画框选择范围”。")

    def clear_context(self) -> None:
        self.history.clear()
        self.last_text = ""
        self.last_translation = ""
        self.reset_frame_cache()
        self.status.set("已清空上下文。")

    def capture_region(self) -> Image.Image:
        box = self.selected_capture_box()
        if not box:
            raise RuntimeError("请先点击“画框选择范围”，框住游戏英文对白。")
        image = ImageGrab.grab(bbox=box, all_screens=True)
        return image

    def reset_frame_cache(self) -> None:
        self.last_frame_fingerprint = None

    def update_preview(self, image: Image.Image) -> None:
        preview = image.copy()
        self.last_capture_image = image.copy()
        preview.thumbnail((430, 260))
        self.photo = ImageTk.PhotoImage(preview)
        self.preview.configure(image=self.photo)

    def capture_once_threaded(self) -> None:
        if self.capture_lock.locked():
            return
        threading.Thread(target=self.capture_once, daemon=True).start()

    def current_translator(self):
        return self.translators.get(self.provider.get()) or self.translators["Google fast"]

    def translate_with_context(self, text: str) -> str:
        translator = self.current_translator()
        try:
            history_count = max(0, min(8, int(self.context_lines.get() or "0")))
        except ValueError:
            history_count = 0

        if history_count <= 0 or not self.history:
            return translator.translate(text)

        source_parts = [item[0] for item in self.history[-history_count:]] + [text]
        block = "\n".join(source_parts)
        translated_block = translator.translate(block)
        translated_lines = content_lines(translated_block)
        current_line_count = max(1, len(content_lines(text)))

        if len(translated_lines) >= current_line_count:
            return "\n".join(translated_lines[-current_line_count:])
        return translated_block.strip() or translator.translate(text)

    def capture_once(self) -> None:
        if not self.capture_lock.acquire(blocking=False):
            return
        try:
            image = self.capture_region()
            current_fingerprint = frame_fingerprint(image)
            difference = frame_difference(self.last_frame_fingerprint, current_fingerprint)
            self.last_frame_fingerprint = current_fingerprint
            if difference < FRAME_DIFF_THRESHOLD:
                return
            self.root.after(0, lambda: self.update_preview(image))
            ocr_started = time.perf_counter()
            text = run_windows_ocr(image)
            ocr_seconds = time.perf_counter() - ocr_started
            if not is_english_text(text):
                self.root.after(0, lambda: self.status.set("OCR 没有识别到足够英文；请重新画框，只包含英文对白。"))
                return
            if text == self.last_text:
                return
            self.last_text = text
            speaker, translatable_text, speaker_mode = split_speaker_text(text)
            translate_started = time.perf_counter()
            translated_body = self.translate_with_context(translatable_text)
            translation = join_speaker_translation(speaker, translated_body, speaker_mode)
            translate_seconds = time.perf_counter() - translate_started
            self.last_translation = translation
            self.history.append((translatable_text, translated_body))
            self.history = self.history[-20:]
            self.root.after(0, lambda: self.apply_result(text, translation, ocr_seconds, translate_seconds))
            log(f"OCR: {text} => {translation}")
        except Exception as exc:
            message = f"错误: {exc}"
            self.root.after(0, lambda msg=message: self.status.set(msg))
            log(f"ERROR: {exc}")
        finally:
            self.capture_lock.release()

    def apply_result(self, text: str, translation: str, ocr_seconds: float, translate_seconds: float) -> None:
        self.ocr_text.set(text)
        self.translated_text.set(translation)
        self.overlay.set_text(translation)
        self.status.set(f"已更新翻译：OCR {ocr_seconds:.2f}s，翻译 {translate_seconds:.2f}s")

    def start(self) -> None:
        if not self.manual_box:
            messagebox.showwarning("未选择范围", "请先点击“画框选择范围”，框住游戏英文对白。")
            return
        self.reset_frame_cache()
        self.running = True
        self.status.set("监控中")
        self.schedule_next()

    def stop(self) -> None:
        self.running = False
        self.status.set("已停止")

    def schedule_next(self) -> None:
        if not self.running:
            return
        self.capture_once_threaded()
        delay = max(0.5, float(self.interval.get() or "0.5"))
        self.root.after(int(delay * 1000), self.schedule_next)

    def save_capture(self) -> None:
        if self.last_capture_image is None:
            messagebox.showinfo("无截图", "还没有截图。")
            return
        target = filedialog.asksaveasfilename(
            defaultextension=".png",
            filetypes=[("PNG image", "*.png")],
            initialfile="renpy_ocr_capture.png",
        )
        if target:
            self.last_capture_image.save(target)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    OcrTranslatorApp().run()


if __name__ == "__main__":
    main()
