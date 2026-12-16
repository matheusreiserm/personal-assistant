"""Janela flutuante no Windows (always-on-top) com avatares redimensionáveis e voz neural."""

from __future__ import annotations

import argparse
import json
import os
import threading
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageTk

from app.config import BASE_DIR
from app.personas import AVATAR_EXTENSIONS, AVATARS_DIR, DEFAULT_PERSONA_ID, PERSONAS, list_personas
from app.voice import DesktopVoiceSpeaker

CHROMA_KEY = "#010203"
BG_MAIN = "#0b1120"
BG_CARD = "#111827"
BG_INPUT = "#1e293b"
ACCENT = "#10b981"
TEXT_MAIN = "#f8fafc"
TEXT_MUTED = "#94a3b8"
WARN = "#f59e0b"
WARN_TEXT = "#1c1300"
ALERT_BG = "#3b2a06"
ALERT_TEXT = "#fde68a"

ALERT_POLL_MS = 30_000
# Saúde não é falada: aparece só no cartão
SPOKEN_ALERT_RULES = {"reminder_due", "tasks_overdue", "daily_digest"}
SNOOZE_OPTIONS = (("10min", "10 min"), ("1h", "1 h"), ("amanha_9h", "Amanhã 9h"))

DEFAULT_AVATAR_HEIGHT = 200
MIN_AVATAR_HEIGHT = 100
MAX_AVATAR_HEIGHT = 420
AVATAR_STEP = 24
PREFS_FILE = BASE_DIR / "data" / "widget_prefs.json"


def _find_avatar_file(persona_id: str, avatars_dir: Path = AVATARS_DIR) -> Path | None:
    p = PERSONAS.get(persona_id)
    if not p or not avatars_dir.exists():
        return None
    for ext in AVATAR_EXTENSIONS:
        candidate = avatars_dir / f"{p.file_stem}{ext}"
        if candidate.is_file():
            return candidate
    return None


def _make_chroma_cutout(
    persona_id: str, target_height: int = DEFAULT_AVATAR_HEIGHT
) -> ImageTk.PhotoImage:
    """Gera imagem recortada sobre fundo chroma-key (#010203) para flutuar sem caixa."""
    path = _find_avatar_file(persona_id)
    if path:
        img = Image.open(path).convert("RGBA")
        ratio = target_height / max(1, img.height)
        new_w = max(48, int(img.width * ratio))
        img = img.resize((new_w, target_height), Image.Resampling.LANCZOS)
    else:
        size = max(72, int(target_height * 0.7))
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse(
            (2, 2, size - 2, size - 2),
            fill=(6, 95, 70, 255),
            outline=(16, 185, 129, 255),
            width=3,
        )

    key_rgb = (1, 2, 3)
    pixels = img.load()
    out = Image.new("RGB", img.size, key_rgb)
    out_px = out.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = pixels[x, y]
            if a >= 128:
                out_px[x, y] = (2, 3, 4) if (r, g, b) == key_rgb else (r, g, b)
            else:
                out_px[x, y] = key_rgb
    return ImageTk.PhotoImage(out)


def _make_circle_avatar(persona_id: str, size: int = 42) -> ImageTk.PhotoImage:
    """Gera avatar circular recortado para o cabeçalho da janela expandida."""
    path = _find_avatar_file(persona_id)
    if path:
        src = Image.open(path).convert("RGBA")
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
    """Companheiro flutuante no Windows com avatares redimensionáveis e voz neural."""

    def __init__(self, base_url: str, access_token: str = "", smoke_test: bool = False):
        self.base_url = base_url.rstrip("/")
        self.headers = {"X-Access-Token": access_token} if access_token else {}
        self.smoke_test = smoke_test
        self.speaker = DesktopVoiceSpeaker()

        self.personas = list_personas()
        self.active_persona_id = DEFAULT_PERSONA_ID
        self.avatar_height = self._load_avatar_height()
        self.voice_enabled = False
        self.expanded = False
        self._busy = False
        self._drag_start = (0, 0)
        self._dragged = False
        self._cutout_cache: dict[tuple[str, int, int], ImageTk.PhotoImage] = {}
        self._circle_cache: dict[tuple[str, int], ImageTk.PhotoImage] = {}
        self.pending_alerts: list[dict[str, Any]] = []
        # Alertas já anunciados (texto e voz), para não repetir entre consultas
        self._announced_alerts: set[int] = set()
        # Falha do teste de fumaça (o Tk engole exceções de callbacks; main() a devolve)
        self.smoke_error: BaseException | None = None

        self.root = tk.Tk()
        self.root.title("Assistente Pessoal")
        self.root.configure(bg=CHROMA_KEY)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-transparentcolor", CHROMA_KEY)
        except tk.TclError:
            pass

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self._win_x = max(20, sw - 260)
        self._win_y = max(40, sh - self.avatar_height - 90)

        self._build_collapsed_view()
        self._build_context_menu()
        self._build_expanded_view()
        self._show_collapsed()

        if not self.smoke_test:
            self._async_sync_state(load_history=True)
            self.root.after(3000, self._poll_persona_loop)
            self.root.after(1500, self._poll_alerts_loop)
        else:
            self.root.after(120, self._run_smoke_safely)

    def _load_avatar_height(self) -> int:
        if self.smoke_test:
            return DEFAULT_AVATAR_HEIGHT
        try:
            if PREFS_FILE.is_file():
                data = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
                val = int(data.get("avatar_height", DEFAULT_AVATAR_HEIGHT))
                return max(MIN_AVATAR_HEIGHT, min(MAX_AVATAR_HEIGHT, val))
        except Exception:
            pass
        return DEFAULT_AVATAR_HEIGHT

    def _save_avatar_height(self) -> None:
        if self.smoke_test:
            return
        try:
            PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
            PREFS_FILE.write_text(
                json.dumps({"avatar_height": self.avatar_height}),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _get_cutout(self, pid: str) -> ImageTk.PhotoImage:
        path = _find_avatar_file(pid)
        mtime = path.stat().st_mtime_ns if path else 0
        key = (pid, self.avatar_height, mtime)
        if key not in self._cutout_cache:
            self._cutout_cache[key] = _make_chroma_cutout(pid, target_height=self.avatar_height)
        return self._cutout_cache[key]

    def _get_circle(self, pid: str) -> ImageTk.PhotoImage:
        path = _find_avatar_file(pid)
        mtime = path.stat().st_mtime_ns if path else 0
        key = (pid, mtime)
        if key not in self._circle_cache:
            self._circle_cache[key] = _make_circle_avatar(pid)
        return self._circle_cache[key]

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
            text=PERSONAS[DEFAULT_PERSONA_ID].name,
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
            w.bind("<MouseWheel>", self._on_avatar_wheel)
            w.bind("<Button-3>", self._on_context_menu)

    def _build_context_menu(self) -> None:
        self.context_menu = tk.Menu(self.root, tearoff=0, bg=BG_CARD, fg=TEXT_MAIN)
        self.context_menu.add_command(
            label="Aumentar avatar (+)",
            command=lambda: self._change_avatar_size(AVATAR_STEP),
        )
        self.context_menu.add_command(
            label="Diminuir avatar (-)",
            command=lambda: self._change_avatar_size(-AVATAR_STEP),
        )
        self.context_menu.add_command(
            label=f"Tamanho padrão ({DEFAULT_AVATAR_HEIGHT}px)",
            command=lambda: self._set_avatar_size(DEFAULT_AVATAR_HEIGHT),
        )
        self.context_menu.add_separator()
        if len(PERSONAS) > 1:
            for pid, persona in PERSONAS.items():
                self.context_menu.add_command(
                    label=persona.label or persona.name,
                    command=lambda p=pid: self._on_switch_clicked(p),
                )
            self.context_menu.add_separator()
        self.context_menu.add_command(label="Abrir chat", command=self._show_expanded)
        self.context_menu.add_command(label="Fechar", command=self.close)

    def _build_expanded_view(self) -> None:
        self.expanded_frame = tk.Frame(
            self.root,
            bg=BG_MAIN,
            highlightbackground=ACCENT,
            highlightthickness=1,
            bd=0,
        )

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
            text=PERSONAS[DEFAULT_PERSONA_ID].name,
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

        bar = tk.Frame(self.expanded_frame, bg=BG_MAIN, padx=10, pady=6)
        bar.pack(fill="x")
        self.persona_buttons: dict[str, tk.Button] = {}
        # Botões de troca só fazem sentido com duas ou mais personas
        switchable = PERSONAS.items() if len(PERSONAS) > 1 else ()
        for pid, persona in switchable:
            btn = tk.Button(
                bar,
                text=persona.label or persona.name,
                command=lambda p=pid: self._on_switch_clicked(p),
                bg=BG_INPUT,
                fg=TEXT_MUTED,
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=3,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 5))
            self.persona_buttons[pid] = btn

        tk.Button(
            bar,
            text="A−",
            command=lambda: self._change_avatar_size(-AVATAR_STEP),
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=3,
            cursor="hand2",
        ).pack(side="left", padx=(0, 3))
        tk.Button(
            bar,
            text="A+",
            command=lambda: self._change_avatar_size(AVATAR_STEP),
            bg=BG_INPUT,
            fg=TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=5,
            pady=3,
            cursor="hand2",
        ).pack(side="left")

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

        # Cartão do alerta mais antigo; empacotado só quando há alerta pendente
        self.alert_frame = tk.Frame(
            self.expanded_frame,
            bg=ALERT_BG,
            padx=10,
            pady=6,
            highlightbackground=WARN,
            highlightthickness=1,
        )
        self.alert_title_lbl = tk.Label(
            self.alert_frame,
            bg=ALERT_BG,
            fg=ALERT_TEXT,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            justify="left",
        )
        self.alert_title_lbl.pack(fill="x")
        self.alert_msg_lbl = tk.Label(
            self.alert_frame,
            bg=ALERT_BG,
            fg=ALERT_TEXT,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=310,
        )
        self.alert_msg_lbl.pack(fill="x", pady=(2, 4))
        self.alert_btns = tk.Frame(self.alert_frame, bg=ALERT_BG)
        self.alert_btns.pack(fill="x")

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
        if not self.expanded:
            self._win_x, self._win_y = nx, ny
        self.root.geometry(f"+{nx}+{ny}")

    def _on_collapsed_release(self, _event: tk.Event[Any]) -> None:
        if not self._dragged:
            self._show_expanded()

    def _on_avatar_wheel(self, event: tk.Event[Any]) -> None:
        step = AVATAR_STEP if event.delta > 0 else -AVATAR_STEP
        self._change_avatar_size(step)

    def _on_context_menu(self, event: tk.Event[Any]) -> None:
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    def _set_avatar_size(self, new_height: int) -> None:
        clamped = max(MIN_AVATAR_HEIGHT, min(MAX_AVATAR_HEIGHT, int(new_height)))
        if clamped == self.avatar_height:
            return
        self.avatar_height = clamped
        self._save_avatar_height()
        self.set_active_persona(self.active_persona_id)
        if not self.expanded:
            self._fit_collapsed_geometry()

    def _change_avatar_size(self, delta: int) -> None:
        self._set_avatar_size(self.avatar_height + delta)

    def _fit_collapsed_geometry(self) -> None:
        self.root.update_idletasks()
        rw = max(80, self.collapsed_frame.winfo_reqwidth())
        rh = max(80, self.collapsed_frame.winfo_reqheight())
        self.root.geometry(f"{rw}x{rh}+{self._win_x}+{self._win_y}")

    def _show_collapsed(self) -> None:
        self.expanded = False
        self.expanded_frame.pack_forget()
        self.root.configure(bg=CHROMA_KEY)
        self.collapsed_frame.pack()
        self.set_active_persona(self.active_persona_id)
        self._fit_collapsed_geometry()

    def _show_expanded(self) -> None:
        self.expanded = True
        self.collapsed_frame.pack_forget()
        self.root.configure(bg=BG_MAIN)
        self.expanded_frame.pack(fill="both", expand=True)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w, h = 360, 490
        x = min(max(12, self._win_x - 160), sw - w - 16)
        y = min(max(12, self._win_y - 240), sh - h - 48)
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
        self._refresh_badge()
        self.exp_avatar_lbl.configure(image=cir)
        self.exp_avatar_lbl.image = cir
        self.exp_name_lbl.configure(text=p.name)
        for btn_id, btn in self.persona_buttons.items():
            if btn_id == pid:
                btn.configure(bg=ACCENT, fg="#052e16")
            else:
                btn.configure(bg=BG_INPUT, fg=TEXT_MUTED)
        if not self.expanded:
            self._fit_collapsed_geometry()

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

    @staticmethod
    def _open_waze_links(actions: list[dict[str, Any]]) -> None:
        """Abre no navegador o link de ações waze_navigate bem-sucedidas (só na janela flutuante)."""
        for act in actions:
            if act.get("tool") != "waze_navigate" or not act.get("ok"):
                continue
            url = str((act.get("data") or {}).get("url") or "")
            if url.startswith("https://waze.com/ul?"):
                webbrowser.open(url)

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
                    self._open_waze_links(actions)
                    if self.voice_enabled:
                        self.speaker.speak(reply, persona_id=pid)
                    self._busy = False
                    self.send_btn.configure(state="normal", text="Enviar")

                self.root.after(0, ui_update)
            except Exception as exc:
                # exc deixa de existir ao fim do except; o callback roda depois
                err_text = str(exc)[:140]

                def ui_err() -> None:
                    self._append_chat_line("Erro", err_text, tag="meta")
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
                            who = (
                                "Você"
                                if role == "user"
                                else PERSONAS.get(pid, PERSONAS[DEFAULT_PERSONA_ID]).name
                            )
                            acts = m.get("actions") or []
                            meta = " · ".join(
                                a.get("summary", "") for a in acts if a.get("summary")
                            )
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

    # --- Alertas do vigia ---
    def _refresh_badge(self) -> None:
        """Selo do avatar recolhido: nome da persona ou aviso de alertas pendentes."""
        count = len(self.pending_alerts)
        if count:
            label = f"⏰ {count} alerta" + ("s" if count > 1 else "")
            self.badge_lbl.configure(text=label, bg=WARN, fg=WARN_TEXT)
        else:
            name = PERSONAS[self.active_persona_id].name
            self.badge_lbl.configure(text=name, bg=BG_CARD, fg=ACCENT)

    def _alert_button(self, text: str, command: Any, primary: bool = False) -> None:
        tk.Button(
            self.alert_btns,
            text=text,
            command=command,
            bg=ACCENT if primary else BG_INPUT,
            fg="#052e16" if primary else TEXT_MAIN,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=6,
            pady=2,
            cursor="hand2",
        ).pack(side="left", padx=(0, 4))

    def _render_alert_card(self) -> None:
        for child in self.alert_btns.winfo_children():
            child.destroy()
        if not self.pending_alerts:
            self.alert_frame.pack_forget()
            return
        alert = self.pending_alerts[0]
        extra = len(self.pending_alerts) - 1
        title = f"⏰ {alert.get('title', 'Alerta')}" + (f"  (+{extra})" if extra > 0 else "")
        self.alert_title_lbl.configure(text=title)
        self.alert_msg_lbl.configure(text=alert.get("message", ""))
        alert_id = int(alert["id"])
        if alert.get("rule") == "reminder_due":
            for preset, label in SNOOZE_OPTIONS:
                self._alert_button(label, lambda p=preset: self._alert_action(alert_id, "snooze", p))
            self._alert_button("Feito", lambda: self._alert_action(alert_id, "ack"), primary=True)
        else:
            self._alert_button("OK", lambda: self._alert_action(alert_id, "ack"), primary=True)
        if not self.alert_frame.winfo_manager():
            self.alert_frame.pack(fill="x", padx=10, pady=(0, 6), before=self.chat_text)

    def _apply_alerts(self, alerts: list[dict[str, Any]]) -> None:
        """Atualiza cartão e selo; anuncia (texto e voz) só os alertas ainda não anunciados."""
        self.pending_alerts = alerts
        fresh = [a for a in alerts if a.get("id") not in self._announced_alerts]
        for alert in fresh:
            self._announced_alerts.add(alert["id"])
            self._append_chat_line(
                f"⏰ {alert.get('title', 'Alerta')}", alert.get("message", ""), tag="meta"
            )
        spoken = [a for a in fresh if a.get("rule") in SPOKEN_ALERT_RULES]
        if spoken and self.voice_enabled:
            self.speaker.speak(
                " ".join(f"{a['title']}. {a['message']}" for a in spoken),
                persona_id=self.active_persona_id,
            )
        self._render_alert_card()
        self._refresh_badge()
        if not self.expanded:
            self._fit_collapsed_geometry()

    def _fetch_alerts(self) -> None:
        def worker() -> None:
            try:
                r = httpx.get(f"{self.base_url}/api/alerts", headers=self.headers, timeout=5.0)
                if r.status_code != 200:
                    return
                alerts = r.json().get("alerts") or []
            except Exception:
                return

            def ui_apply() -> None:
                self._apply_alerts(alerts)

            self.root.after(0, ui_apply)

        threading.Thread(target=worker, daemon=True).start()

    def _poll_alerts_loop(self) -> None:
        self._fetch_alerts()
        self.root.after(ALERT_POLL_MS, self._poll_alerts_loop)

    def _alert_action(self, alert_id: int, kind: str, preset: str | None = None) -> None:
        # Some com o cartão na hora; a consulta seguinte confirma o estado no servidor
        self._apply_alerts([a for a in self.pending_alerts if a.get("id") != alert_id])

        def worker() -> None:
            try:
                if kind == "snooze":
                    httpx.post(
                        f"{self.base_url}/api/alerts/{alert_id}/snooze",
                        json={"preset": preset},
                        headers=self.headers,
                        timeout=5.0,
                    )
                else:
                    httpx.post(
                        f"{self.base_url}/api/alerts/{alert_id}/ack",
                        headers=self.headers,
                        timeout=5.0,
                    )
            except Exception:
                pass
            self._fetch_alerts()

        threading.Thread(target=worker, daemon=True).start()

    def _run_smoke_safely(self) -> None:
        try:
            self._run_smoke_assertions()
        except Exception as exc:
            self.smoke_error = exc
            traceback.print_exc()
            self.close()

    def _run_smoke_assertions(self) -> None:
        # Segunda persona do arquivo, se houver; senão a padrão
        ids = list(PERSONAS)
        target = ids[1] if len(ids) > 1 else DEFAULT_PERSONA_ID
        self.set_active_persona(target)
        assert self.active_persona_id == target
        assert len(self.persona_buttons) == (len(ids) if len(ids) > 1 else 0)
        self._show_expanded()
        self.root.update_idletasks()
        self._show_collapsed()
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        assert w < 320 and h < 360, f"Janela recolhida ficou grande demais: {w}x{h}"

        before_h = self.avatar_height
        self._change_avatar_size(48)
        assert self.avatar_height == before_h + 48
        self._change_avatar_size(-48)
        assert self.avatar_height == before_h

        alert = {"id": 1, "rule": "reminder_due", "title": "Lembrete", "message": "Teste do vigia"}
        self._apply_alerts([alert])
        self._apply_alerts([alert])  # segunda consulta não anuncia de novo
        self.root.update_idletasks()
        assert self.alert_frame.winfo_manager() == "pack", "Cartão de alerta não apareceu"
        assert self.badge_lbl.cget("text").startswith("⏰"), "Selo não indicou o alerta"
        assert len(self.alert_btns.winfo_children()) == len(SNOOZE_OPTIONS) + 1
        assert self.chat_text.get("1.0", "end").count("Teste do vigia") == 1
        self._apply_alerts([])
        assert not self.alert_frame.winfo_manager(), "Cartão não sumiu sem alertas"
        assert self.badge_lbl.cget("text") == PERSONAS[self.active_persona_id].name
        self.root.after(150, self.close)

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
    return 1 if app.smoke_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
