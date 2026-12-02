# -*- coding: utf-8 -*-
"""
ScreenOCR - 画面の範囲を選ぶと、文字をクリップボードにコピーする常駐ツール

  Win + Shift + Z : 範囲選択を開始（Esc / 右クリックでキャンセル）
  タスクトレイのアイコンを右クリック → 終了

OCR: RapidOCR 3 + PP-OCRv6（日本語・英語・中国語対応、オフライン動作）
"""
import ctypes
import queue
import re
import sys
import threading
import tkinter as tk

import numpy as np
from PIL import Image, ImageGrab, ImageTk, ImageEnhance

HOTKEY_DEFAULT = "win+shift+z"

# ---- 高DPI対応（これが無いと125%/150%表示で範囲がずれる） -------------
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

# ---- 二重起動防止 -------------------------------------------------------
_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "ScreenOCR_single_instance")
if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
    ctypes.windll.user32.MessageBoxW(None, "ScreenOCR はすでに起動しています。", "ScreenOCR", 0x40)
    sys.exit(0)

_ocr = None
_ocr_lock = threading.Lock()


def get_ocr():
    global _ocr
    with _ocr_lock:
        if _ocr is None:
            from rapidocr import RapidOCR
            _ocr = RapidOCR(params={"Global.log_level": "critical"})
        return _ocr


# ---- OCR ---------------------------------------------------------------
def _upscale(img, scale):
    img = img.resize((img.width * scale, img.height * scale), Image.LANCZOS)
    pad = Image.new("RGB", (img.width + 40, img.height + 40), "white")
    pad.paste(img, (20, 20))
    return pad


def _run(img):
    r = get_ocr()(np.array(img.convert("RGB")))
    if not r.txts:
        return [], 0.0
    items = list(zip(r.boxes, r.txts, r.scores))
    weight = sum(len(t) * s for _, t, s in items)
    return items, weight


def _join_lines(items):
    """箱を上から順・同じ行は左から順に並べて、1行ずつにまとめる"""
    boxes = []
    for box, txt, _ in items:
        b = np.array(box)
        boxes.append((b[:, 1].min(), b[:, 1].max(), b[:, 0].min(), b[:, 0].max(), txt))
    boxes.sort(key=lambda x: (x[0] + x[1]) / 2)
    lines = []
    for top, bot, left, right, txt in boxes:
        mid = (top + bot) / 2
        if lines and abs(mid - lines[-1]["mid"]) < (bot - top) * 0.5:
            lines[-1]["parts"].append((left, right, txt))
        else:
            lines.append({"mid": mid, "h": bot - top, "parts": [(left, right, txt)]})
    out = []
    for ln in lines:
        parts = sorted(ln["parts"])
        s, prev_right = parts[0][2], parts[0][1]
        for left, right, p in parts[1:]:
            if left - prev_right > ln["h"] * 1.5:
                sep = "\t"  # 離れている（表の列など）
            elif s[-1:].isascii() and p[:1].isascii():
                sep = " "
            else:
                sep = ""
            s += sep + p
            prev_right = right
        out.append(s)
    return "\n".join(out)


_KATA = "ァ-ヴヵヶ"


def _fix(text):
    # カタカナの間の「一」(漢数字) → 長音「ー」
    text = re.sub(rf"(?<=[{_KATA}])[一―－-](?=[{_KATA}])", "ー", text)
    text = re.sub(rf"(?<=[{_KATA}])[一―－](?=$|\s|[、。])", "ー", text, flags=re.M)
    return text


def recognize(img):
    # 等倍と2倍拡大の両方で読んで、確からしい方を採用（小さい文字対策）
    cands = []
    if img.height < 1500:
        cands.append(_run(_upscale(img, 2)))
    cands.append(_run(_upscale(img, 1)))
    items, _ = max(cands, key=lambda c: c[1])
    return _fix(_join_lines(items)) if items else ""


# ---- クリップボード ------------------------------------------------------
def set_clipboard(text):
    import pyperclip
    pyperclip.copy(text)


# ---- 画面 ---------------------------------------------------------------
class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.q = queue.Queue()
        self.busy = False
        self.root.after(100, self._poll)
        threading.Thread(target=get_ocr, daemon=True).start()  # モデルを先読み

    def _poll(self):
        try:
            while True:
                cmd = self.q.get_nowait()
                if cmd == "capture" and not self.busy:
                    try:
                        self.capture()
                    except Exception:
                        self.busy = False  # 失敗しても次のホットキーを受け付ける
                elif isinstance(cmd, tuple) and cmd[0] == "error":
                    ctypes.windll.user32.MessageBoxW(None, cmd[1], "ScreenOCR", 0x30)
                elif cmd == "quit":
                    self.root.quit()
                    return
        except queue.Empty:
            pass
        except Exception:
            pass
        finally:
            self.root.after(50, self._poll)

    def capture(self):
        self.busy = True
        u = ctypes.windll.user32
        vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
        shot = ImageGrab.grab(all_screens=True)  # 先に画面を固定して撮る

        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.geometry(f"{vw}x{vh}+{vx}+{vy}")
        dim = ImageEnhance.Brightness(shot).enhance(0.55)
        photo = ImageTk.PhotoImage(dim)
        bright = ImageTk.PhotoImage(shot)
        cv = tk.Canvas(top, width=vw, height=vh, highlightthickness=0, cursor="cross")
        cv.pack()
        cv.create_image(0, 0, image=photo, anchor="nw")
        pw = u.GetSystemMetrics(0)  # メインモニタの幅
        cv.create_text(-vx + pw // 2, -vy + 40,
                       text="文字を読み取る範囲をドラッグ（Esc でキャンセル）",
                       fill="white", font=("Yu Gothic UI", 16, "bold"))
        st = {"x": 0, "y": 0, "rect": None, "crop": None}

        def press(e):
            st["x"], st["y"] = e.x, e.y
            st["rect"] = cv.create_rectangle(e.x, e.y, e.x, e.y, outline="#ff3b30", width=2)

        def drag(e):
            if st["rect"]:
                cv.coords(st["rect"], st["x"], st["y"], e.x, e.y)
                x1, x2 = sorted((st["x"], e.x))
                y1, y2 = sorted((st["y"], e.y))
                if x2 - x1 > 1 and y2 - y1 > 1:
                    if st["crop"]:
                        cv.delete(st["crop"])
                    st["crop"] = cv.create_image(x1, y1, anchor="nw", image=self._crop_photo(shot, x1, y1, x2, y2))
                    cv.tag_raise(st["rect"])

        def close():
            top.destroy()
            self.busy = False

        def release(e):
            x1, x2 = sorted((st["x"], e.x))
            y1, y2 = sorted((st["y"], e.y))
            close()
            if x2 - x1 < 4 or y2 - y1 < 4:
                return
            region = shot.crop((x1, y1, x2, y2))
            self.toast("読み取り中…", e.x_root, e.y_root, wait=True)
            threading.Thread(target=self._do_ocr, args=(region, e.x_root, e.y_root), daemon=True).start()

        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", drag)
        cv.bind("<ButtonRelease-1>", release)
        cv.bind("<Button-3>", lambda e: close())
        top.bind("<Escape>", lambda e: close())
        top.focus_force()
        top.after(50, top.focus_force)
        top.bind("<Destroy>", lambda e: setattr(self, "busy", False) if e.widget is top else None)
        top._keep = (photo, bright)

    def _crop_photo(self, shot, x1, y1, x2, y2):
        self._cp = ImageTk.PhotoImage(shot.crop((x1, y1, x2, y2)))
        return self._cp

    def _do_ocr(self, region, x, y):
        try:
            text = recognize(region)
        except Exception as ex:
            self.root.after(0, lambda: self.toast(f"エラー: {ex}", x, y))
            return
        if text:
            set_clipboard(text)
            preview = text.replace("\n", " ")
            preview = preview[:40] + ("…" if len(preview) > 40 else "")
            msg = f"コピーしました（{len(text)}文字）\n{preview}"
        else:
            msg = "文字が見つかりませんでした"
        self.root.after(0, lambda: self.toast(msg, x, y))

    def toast(self, msg, x, y, wait=False):
        if getattr(self, "_toast", None):
            try:
                self._toast.destroy()
            except Exception:
                pass
        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        tk.Label(t, text=msg, bg="#222", fg="white", justify="left",
                 font=("Yu Gothic UI", 10), padx=12, pady=8).pack()
        t.geometry(f"+{x + 12}+{y + 12}")
        self._toast = t
        if not wait:
            t.after(2200, t.destroy)

    def run(self):
        self.root.mainloop()


# ---- ホットキー（Windows標準の RegisterHotKey を使う） ------------------
def load_hotkey():
    """exe と同じフォルダの ScreenOCR.ini から読む。無ければ作る"""
    import os
    base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    path = os.path.join(base, "ScreenOCR.ini")
    if not os.path.exists(path):
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("; 読み取りを始めるショートカット。変更したら ScreenOCR を再起動してください\n"
                        "; 例: ctrl+shift+q / ctrl+alt+o / win+shift+t / ctrl+shift+f1\n"
                        f"hotkey = {HOTKEY_DEFAULT}\n")
        except Exception:
            pass
        return HOTKEY_DEFAULT
    try:
        for line in open(path, encoding="utf-8-sig"):
            line = line.strip()
            if line.lower().startswith("hotkey") and "=" in line:
                return line.split("=", 1)[1].strip().lower()
    except Exception:
        pass
    return HOTKEY_DEFAULT


_MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
_KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "insert": 0x2D, "delete": 0x2E,
         "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
         "printscreen": 0x2C, "pause": 0x13}


def parse_hotkey(text):
    mods, vk = 0x4000, None  # 0x4000 = MOD_NOREPEAT（押しっぱなしで連打しない）
    for part in text.replace(" ", "").split("+"):
        if part in _MODS:
            mods |= _MODS[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", part):
            vk = 0x70 + int(part[1:]) - 1
        elif part in _KEYS:
            vk = _KEYS[part]
        else:
            raise ValueError(part)
    if vk is None:
        raise ValueError(text)
    return mods, vk


def hotkey_thread(app, text):
    from ctypes import wintypes
    u = ctypes.windll.user32
    try:
        mods, vk = parse_hotkey(text)
    except ValueError:
        app.q.put(("error", f"ショートカット「{text}」が読めません。ScreenOCR.ini を確認してください。"))
        return
    if not u.RegisterHotKey(None, 1, mods, vk):
        app.q.put(("error", f"ショートカット「{text}」は他のアプリが使っています。\n"
                            "ScreenOCR.ini で別のキーに変えて、再起動してください。"))
        return
    msg = wintypes.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == 0x0312:  # WM_HOTKEY
            app.q.put("capture")
    u.UnregisterHotKey(None, 1)


def main():
    app = App()
    hotkey = load_hotkey()
    threading.Thread(target=hotkey_thread, args=(app, hotkey), daemon=True).start()

    # タスクトレイ
    try:
        import pystray
        from PIL import ImageDraw
        ico = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(ico)
        d.rounded_rectangle((4, 4, 60, 60), 12, fill="#2f6fed")
        d.rectangle((16, 20, 48, 24), fill="white")
        d.rectangle((16, 30, 48, 34), fill="white")
        d.rectangle((16, 40, 38, 44), fill="white")
        menu = pystray.Menu(
            pystray.MenuItem(f"範囲を選んで読み取る（{hotkey}）", lambda: app.q.put("capture"), default=True),
            pystray.MenuItem("終了", lambda icon: (icon.stop(), app.q.put("quit"))),
        )
        icon = pystray.Icon("ScreenOCR", ico, f"ScreenOCR（{hotkey}）", menu)
        icon.run_detached()
    except Exception:
        pass

    app.run()
    import os
    os._exit(0)


if __name__ == "__main__":
    main()
