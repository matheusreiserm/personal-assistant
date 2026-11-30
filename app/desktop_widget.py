"""Janela flutuante no Windows (always-on-top) com avatares selecionáveis e voz sintética."""

from __future__ import annotations

import argparse
import os
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageTk

from app.personas import AVATARS_DIR, AVATAR_EXTENSIONS, DEFAULT_PERSONA_ID, PERSONAS, list_personas
from app.voice import DesktopVoiceSpeaker

CHROMA_KEY = "#010203"
BG_MAIN = "#0b1120"
BG_CARD = "#111827"
BG_INPUT = "#1e293b"
BORDER = "#283548"
ACCENT = "#10b981"
TEXT_MAIN = "#f8fafc"
TEXT_MUTED = "#94a3b8"


def _find_avatar_file(persona_id: str, avatars_dir: Path = AVATARS_DIR) -> Path | None:
    p = PERSONAS.get(persona_id)
    if not p or not avatars_dir.exists():
        return None
    for ext in AVATAR_EXTENSIONS:
        candidate = avatars_dir / f"{p.file_stem}{ext}"
        if candidate.is_file():
            return candidate
    return None


def _make_chroma_cutout(persona_id: str, target_height: int = 138) -> ImageTk.PhotoImage:
    """Gera imagem recortada sobre fundo chroma-key (#010203) para flutuar sem caixa."""
    path = _find_avatar_file(persona_id)
    if path:
        img = Image.open(path).convert("RGBA")
        ratio = target_height / max(1, img.height)
        new_w = max(48, int(img.width * ratio))
        img = img.resize((new_w, target_height), Image.Resampling.LANCZOS)
    else:
        size = 96
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((2, 2, size - 2, size - 2), fill=(6, 95, 70, 255), outline=(16, 185, 129, 255), width=3)

    # Compõe preservando transparência via threshold nítido contra chroma key
    key_rgb = (1, 2, 3)
    pixels = img.load()
    out = Image.new("RGB", img.size, key_rgb)
    out_px = out.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = pixels[x, y]
            if a >= 128:
                # Evita colisão acidental com a cor de chroma key
                if (r, g, b) == key_rgb:
                    out_px[x, y] = (2, 3, 4)
                else:
                    out_px[x, y] = (r, g, b)
            else:
                out_px[x, y] = key_rgb
    return ImageTk.PhotoImage(out)


def _make_circle_avatar(persona_id: str, size: int = 42) -> ImageTk.PhotoImage:
    """Gera avatar circular recortado para o cabeçalho da janela expandida."""
    path = _find_avatar_file(persona_id)
    if path:
        src = Image.open(path).convert("RGBA")
        # Crop quadrado focado no topo/rosto
        side = min(src.width, src.height)
        left = (src.width - side) // 2
        top = min(max(0, int((src.height - side) * 0.15)), src.height - side)
        cropped = src.crop((left, top, left + side, top + side)).resize(
            (size, size), Image.Resampling.LANCZOS
        )
        bg = Image.new("RGBA", (size, size), (6, 95, 70, 255))
        bg.alpha_composite(cropped)
    else:
        bg = Image.new("RGBA", (size, size), (6, 95, 70, 255))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    circ = Image.new("RGBA", (size, size), (17, 24, 39, 255))
    circ.paste(bg, (0, 0), mask)
    draw = ImageDraw.Draw(circ)
    draw.ellipse((0, 0, size - 1, size - 1), outline=(16, 185, 129, 255), width=2)
    return ImageTk.PhotoImage(circ.convert("RGB"))


class FloatingAssistantApp:
    """Companheiro flutuante no Windows com avatares e voz sintética."""

    def __init__(self, base_url: str, access_token: str = "", smoke_test: bool = False):
        self.base_url = base_url.rstrip("/")
        self.headers = {"X-Access-Token": access_token} if access_token else {}
        self.smoke_test = smoke_test
        self.speaker = DesktopVoiceSpeaker()

        self.personas = list_personas()
        self.active_persona_id = DEFAULT_PERSONA_ID
        self.voice_enabled = False
        self.expanded = False
        self._busy = False
        self._drag_start = (0, 0)
        self._dragged = False
        self._cutout_cache: dict[str, ImageTk.PhotoImage] = {}
        self._circle_cache: dict[str, ImageTk.PhotoImage] = {}
        self._mtimes: dict[str, int] = {}

        self.root = tk.Tk()
        self.root.title("Assistente Pessoal")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-transparentcolor", CHROMA_KEY)
        except tk.TclError:
            pass

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self._win_x = max(20, sw - 210)
        self._win_y = max(40, sh - 240)

        self._build_collapsed_view()
        self._build_expanded_view()
        self._show_collapsed()

        if not self.smoke_test:
            self._async_sync_state(load_history=True)
            self.root.after(3000, self._poll_persona_loop)
        else:
            # Smoke test: verifica os dois avatares e alternância colapsado/expandido
            self.set_active_persona("lule")
            self._show_expanded()
            self._show_collapsed()
            self.root.after(300, self.close)

    def _get_cutout(self, pid: str) -> ImageTk.PhotoImage:
        path = _find_avatar_file(pid)
        mtime = path.stat().st_mtime_ns if path else 0
        if pid not in self._cutout_cache or self._mtimes.get(f"cut:{pid}") != mtime:
            self._cutout_cache[pid] = _make_chroma_cutout(pid)
            self._mtimes[f"cut:{pid}"] = mtime
        return self._cutout_cache[pid]

    def _get_circle(self, pid: str) -> ImageTk.PhotoImage:
        path = _find_avatar_file(pid)
        mtime = path.stat().st_mtime_ns if path else 0
        if pid not in self._circle_cache or self._mtimes.get(f"cir:{pid}") != mtime:
            self._circle_cache[pid] = _make_circle_avatar(pid)
            self._mtimes[f"cir:{pid}"] = mtime
        return self._circle_cache[pid]

    def _build_collapsed_view(self) -> None:
        self.collapsed_frame = tk.Frame(self.root, bg=CHROMA_KEY, bd=0, highlightthickness=0)
        self.avatar_lbl = tk.Label(
            self.collapsed_frame,
            bg=CHROMA_KEY,
            bd=0,
            cursor="hand2",
        )
        self.avatar_lbl.pack(padx=4, pady=(2, 0))
        self.badge_lbl = tk.Label(
            self.collapsed_frame,
            text="Zico pelado",
            bg=BG_CARD,
            fg=ACCENT,
            font=("Segoe UI", 9, "bold"),
            padx=10,
            pady=3,
            bd=1,
            relief="solid",
            cursor="hand2",
        )
        self.badge_lbl.pack(pady=(2, 4))

        for w in (self.collapsed_frame, self.avatar_lbl, self.badge_lbl):
            w.bind("<ButtonPress-1>", self._on_drag_start)
            w.bind("<B1-Motion>", self._on_drag_move)
            w.bind("<ButtonRelease-1>", self._on_collapsed_release)

    def _build_expanded_view(self) -> None:
        self.expanded_frame = tk.Frame(
            self.root,
            bg=BG_MAIN,
            highlightbackground=ACCENT,
            highlightthickness=1,
            bd=0,
        )

        # Header arrastável
        header = tk.Frame(self.expanded_frame, bg=BG_CARD, padx=10, pady=8)
        header.pack(fill="x")
        header.bind("<ButtonPress-1>", self._on_drag_start)
        header.bind("<B1-Motion>", self._on_drag_move)

        self.exp_avatar_lbl = tk.Label(header, bg=BG_CARD, bd=0)
        self.exp_avatar_lbl.pack(side="left", padx=(0, 8))

        title_box = tk.Frame(header, bg=BG_CARD)
        title_box.pack(side="left", fill="x", expand=True)
        self.exp_name_lbl = tk.Label(
            title_box,
            text="Zico pelado",
            bg=BG_CARD,
            fg=TEXT_MAIN,
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        )
        self.exp_name_lbl.pack(fill="x")
        tk.Label(
            title_box,
            text="Assistente Flutuante",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x")

        tk.Button(
            header,
            text="Web",
            command=lambda: webbrowser.open(self.base_url),
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8),
            padx=6,
            cursor="hand2",
        ).pack(side="left", padx=2)
        tk.Button(
            header,
            text="—",
            command=self._show_collapsed,
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            width=2,
            cursor="hand2",
        ).pack(side="left", padx=2)
        tk.Button(
            header,
            text="✕",
            command=self.close,
            bg="#7f1d1d",
            fg="#fecaca",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            width=2,
            cursor="hand2",
        ).pack(side="left", padx=(2, 0))

        # Barra de personas + voz sintética
        bar = tk.Frame(self.expanded_frame, bg=BG_MAIN, padx=10, pady=6)
        bar.pack(fill="x")
        self.persona_buttons: dict[str, tk.Button] = {}
        for pid, p_label in (("zico_pelado", "Zico pelado"), ("lule", "Painho")):
            btn = tk.Button(
                bar,
                text=p_label,
                command=lambda p=pid: self._on_switch_clicked(p),
                bg=BG_INPUT,
                fg=TEXT_MUTED,
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=3,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 6))
            self.persona_buttons[pid] = btn

        self.voice_btn = tk.Button(
            bar,
            text="Voz: OFF",
            command=self._toggle_voice,
            bg=BG_INPUT,
            fg=TEXT_MUTED,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=3,
            cursor="hand2",
        )
        self.voice_btn.pack(side="right")

        # Área de chat
        self.chat_text = tk.Text(
            self.expanded_frame,
            bg=BG_CARD,
            fg=TEXT_MAIN,
            font=("Segoe UI", 9),
            wrap="word",
            bd=0,
            padx=10,
            pady=8,
            state="disabled",
            height=16,
        )
        self.chat_text.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.chat_text.tag_configure("user", foreground="#6ee7b7", font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_configure("assistant", foreground=TEXT_MAIN)
        self.chat_text.tag_configure("meta", foreground=TEXT_MUTED, font=("Segoe UI", 8))

        # Composer
        comp = tk.Frame(self.expanded_frame, bg=BG_MAIN, padx=10, pady=8)
        comp.pack(fill="x")
        self.entry = tk.Entry(
            comp,
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            insertbackground=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 6))
        self.entry.bind("<Return>", lambda _e: self._on_send())
        self.send_btn = tk.Button(
            comp,
            text="Enviar",
            command=self._on_send,
            bg=ACCENT,
            fg="#052e16",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self.send_btn.pack(side="right")

    def _on_drag_start(self, event: tk.Event[Any]) -> None:
        self._drag_start = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())
        self._dragged = False

    def _on_drag_move(self, event: tk.Event[Any]) -> None:
        nx = event.x_root - self._drag_start[0]
        ny = event.y_root - self._drag_start[1]
        if abs(nx - self.root.winfo_x()) > 4 or abs(ny - self.root.winfo_y()) > 4:
            self._dragged = True
        self._win_x, self._win_y = nx, ny
        self.root.geometry(f"+{nx}+{ny}")

    def _on_collapsed_release(self, _event: tk.Event[Any]) -> None:
        if not self._dragged:
            self._show_expanded()

    def _show_collapsed(self) -> None:
        self.expanded = False
        self.expanded_frame.pack_forget()
        self.collapsed_frame.pack()
        self.set_active_persona(self.active_persona_id)
        self.root.geometry(f"+{self._win_x}+{self._win_y}")

    def _show_expanded(self) -> None:
        self.expanded = True
        self.collapsed_frame.pack_forget()
        self.expanded_frame.pack(fill="both", expand=True)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w, h = 360, 490
        x = min(max(12, self._win_x - 180), sw - w - 16)
        y = min(max(12, self._win_y - 260), sh - h - 48)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.set_active_persona(self.active_persona_id)
        self.entry.focus_set()

    def set_active_persona(self, persona_id: str) -> None:
        pid = persona_id if persona_id in PERSONAS else DEFAULT_PERSONA_ID
        self.active_persona_id = pid
        p = PERSONAS[pid]
        cut = self._get_cutout(pid)
        cir = self._get_circle(pid)
        self.avatar_lbl.configure(image=cut)
        self.avatar_lbl.image = cut
        self.badge_lbl.configure(text=p.name)
        self.exp_avatar_lbl.configure(image=cir)
        self.exp_avatar_lbl.image = cir
        self.exp_name_lbl.configure(text=p.name)
        for btn_id, btn in self.persona_buttons.items():
            if btn_id == pid:
                btn.configure(bg=ACCENT, fg="#052e16")
            else:
                btn.configure(bg=BG_INPUT, fg=TEXT_MUTED)

    def _toggle_voice(self) -> None:
        self.voice_enabled = not self.voice_enabled
        if self.voice_enabled:
            self.voice_btn.configure(text="Voz: ON", bg=ACCENT, fg="#052e16")
        else:
            self.voice_btn.configure(text="Voz: OFF", bg=BG_INPUT, fg=TEXT_MUTED)
            self.speaker.stop()

    def _append_chat_line(self, who: str, text: str, tag: str = "assistant", meta: str = "") -> None:
        self.chat_text.configure(state="normal")
        self.chat_text.insert("end", f"{who}: ", tag)
        self.chat_text.insert("end", f"{text}\n", "assistant")
        if meta:
            self.chat_text.insert("end", f"  {meta}\n", "meta")
        self.chat_text.insert("end", "\n")
        self.chat_text.see("end")
        self.chat_text.configure(state="disabled")

    def _on_switch_clicked(self, persona_id: str) -> None:
        self.set_active_persona(persona_id)

        def worker() -> None:
            try:
                httpx.put(
                    f"{self.base_url}/api/personas/active",
                    json={"persona_id": persona_id},
                    headers=self.headers,
                    timeout=5.0,
                )
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_send(self) -> None:
        msg = self.entry.get().strip()
        if not msg or self._busy:
            return
        self.entry.delete(0, "end")
        self._append_chat_line("Você", msg, tag="user")
        self._busy = True
        self.send_btn.configure(state="disabled", text="...")

        def worker() -> None:
            try:
                r = httpx.post(
                    f"{self.base_url}/api/chat",
                    json={"message": msg},
                    headers=self.headers,
                    timeout=30.0,
                )
                r.raise_for_status()
                data = r.json()
                persona = data.get("persona") or {}
                pid = persona.get("id") or self.active_persona_id
                pname = persona.get("name") or PERSONAS[pid].name
                actions = data.get("actions") or []
                meta = " · ".join(a.get("summary", "") for a in actions if a.get("summary"))
                reply = data.get("reply", "")

                def ui_update() -> None:
                    self.set_active_persona(pid)
                    self._append_chat_line(pname, reply, tag="assistant", meta=meta)
                    if self.voice_enabled:
                        self.speaker.speak(reply, persona_id=pid)
                    self._busy = False
                    self.send_btn.configure(state="normal", text="Enviar")

                self.root.after(0, ui_update)
            except Exception as exc:
                def ui_err() -> None:
                    self._append_chat_line("Erro", str(exc)[:140], tag="meta")
                    self._busy = False
                    self.send_btn.configure(state="normal", text="Enviar")

                self.root.after(0, ui_err)

        threading.Thread(target=worker, daemon=True).start()

    def _async_sync_state(self, load_history: bool = False) -> None:
        def worker() -> None:
            try:
                endpoint = "/api/chat?limit=15" if load_history else "/api/personas"
                r = httpx.get(f"{self.base_url}{endpoint}", headers=self.headers, timeout=4.0)
                if r.status_code != 200:
                    return
                data = r.json()
                active = (data.get("active_persona") or {}).get("id")
                messages = data.get("messages") if load_history else None

                def ui_apply() -> None:
                    if active and active != self.active_persona_id:
                        self.set_active_persona(active)
                    if messages is not None:
                        self.chat_text.configure(state="normal")
                        self.chat_text.delete("1.0", "end")
                        self.chat_text.configure(state="disabled")
                        for m in messages:
                            role = m.get("role")
                            pid = m.get("persona_id") or self.active_persona_id
                            who = "Você" if role == "user" else PERSONAS.get(pid, PERSONAS[DEFAULT_PERSONA_ID]).name
                            acts = m.get("actions") or []
                            meta = " · ".join(a.get("summary", "") for a in acts if a.get("summary"))
                            self._append_chat_line(
                                who,
                                m.get("content", ""),
                                tag="user" if role == "user" else "assistant",
                                meta=meta,
                            )

                self.root.after(0, ui_apply)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _poll_persona_loop(self) -> None:
        self._async_sync_state(load_history=False)
        self.root.after(3000, self._poll_persona_loop)

    def close(self) -> None:
        self.speaker.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Janela flutuante do Assistente Pessoal")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=os.getenv("APP_PIN", ""))
    parser.add_argument("--smoke-test", action="store_true")
    args = parser.parse_args()

    app = FloatingAssistantApp(
        base_url=args.url,
        access_token=args.token,
        smoke_test=args.smoke_test,
    )
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
