"""Exibe um QR Code compacto no terminal para abrir a URL no iPhone."""

from __future__ import annotations

import sys

import segno


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print("Uso: python scripts/qr_helper.py <URL>")
        return 1
    url = sys.argv[1].strip()
    qr = segno.make(url, error="l")
    try:
        qr.terminal(compact=True)
    except Exception:
        # Fallback ASCII caso o terminal não suporte blocos Unicode
        for row in qr.matrix:
            print("".join("##" if cell else "  " for cell in row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
