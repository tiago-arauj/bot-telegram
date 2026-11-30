"""Vídeo curto de UMA oferta, no formato do TikTok (vertical, ~8 s).

Estrutura: gancho com o preço (1,6 s) -> arte da oferta com zoom lento (5 s)
-> chamada "link no perfil" (1,6 s). Sai sem música: no TikTok você escolhe
um som em alta na hora de postar, o que ajuda no alcance.

O TikTok não deixa contas comuns postarem por API, então o bot gera o vídeo
e te manda no privado, pronto pra subir no app.
"""
import asyncio
import io
import logging
import os
import secrets
import subprocess
import tempfile

from PIL import Image

import instagram
import oferta
import reels

log = logging.getLogger("tiktok")

SEG_GANCHO, SEG_ARTE, SEG_FIM, TRANS = 1.6, 5.0, 1.6, 0.3
FPS = 30
HASHTAGS = os.environ.get(
    "TIKTOK_HASHTAGS",
    "#achadinhos #achadinhosmercadolivre #mercadolivre #promoção #ofertas #comprinhas #natal",
).strip()
CTA = os.environ.get("TIKTOK_CTA", "LINK NO PERFIL").strip()


def _gancho(dados):
    """Primeiro quadro: o que prende a pessoa nos 2 primeiros segundos."""
    pct = oferta.desconto(dados)
    linhas = []
    if pct:
        linhas.append((f"-{pct}% OFF", 120, instagram.AMARELO))
    if dados.get("preco_de"):
        linhas.append(("DE " + oferta.brl(dados["preco_de"]), 70, (255, 235, 225)))
    if dados.get("preco_por"):
        linhas.append(("POR " + oferta.brl(dados["preco_por"]) + "?!", 88, (255, 255, 255)))
    if not linhas:
        linhas = [("ACHADINHO", 110, (255, 255, 255)), ("DO DIA", 110, instagram.AMARELO)]
    return reels._slide_texto(linhas)


def _fim():
    return reels._slide_texto(
        [(CTA, 92, (255, 255, 255)), ("mais ofertas todo dia", 56, (255, 240, 230))],
        rodape=instagram.CANAL_TEXTO,
    )


def _salvar_720(jpg, caminho, tamanho=(720, 1280)):
    Image.open(io.BytesIO(jpg)).convert("RGB").resize(tamanho, Image.LANCZOS).save(caminho, "JPEG", quality=90)


def montar_video(arte, dados, destino):
    """arte: JPEG (bytes) 1080x1920 da oferta. Gera MP4 720x1280 em destino."""
    quadros_arte = int((SEG_ARTE + TRANS) * FPS)
    with tempfile.TemporaryDirectory() as tmp:
        p_gancho, p_arte, p_fim = (os.path.join(tmp, n) for n in ("g.jpg", "a.jpg", "f.jpg"))
        _salvar_720(_gancho(dados), p_gancho)
        _salvar_720(arte, p_arte, (1440, 2560))  # maior, pro zoom não serrilhar
        _salvar_720(_fim(), p_fim)

        total = SEG_GANCHO + SEG_ARTE + SEG_FIM + TRANS
        cmd = [reels._ffmpeg(), "-y", "-loglevel", "error",
               "-loop", "1", "-framerate", str(FPS), "-t", f"{SEG_GANCHO + TRANS:.2f}", "-i", p_gancho,
               "-i", p_arte,
               "-loop", "1", "-framerate", str(FPS), "-t", f"{SEG_FIM + TRANS:.2f}", "-i", p_fim,
               "-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        filtros = [
            "[0:v]setsar=1[g]",
            # zoom lento de 100% a ~108% centralizado
            f"[1:v]zoompan=z='min(1+0.08*on/{quadros_arte},1.08)':d={quadros_arte}"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=720x1280:fps={FPS},setsar=1[a]",
            "[2:v]setsar=1[f]",
            f"[g][a]xfade=transition=slideup:duration={TRANS}:offset={SEG_GANCHO:.2f}[ga]",
            f"[ga][f]xfade=transition=fade:duration={TRANS}:offset={SEG_GANCHO + SEG_ARTE:.2f}[v]",
            "[v]format=yuv420p[vout]",
        ]
        cmd += [
            "-filter_complex", ";".join(filtros),
            "-map", "[vout]", "-map", "3:a",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", str(FPS),
            "-threads", "2", "-filter_threads", "1", "-x264-params", "rc-lookahead=10",
            "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart",
            destino,
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)


def legenda(item):
    d = item["dados"]
    titulo = d.get("titulo") or "Achadinho do dia"
    pct = oferta.desconto(d)
    linhas = [f"🔥 {titulo}"]
    if d.get("preco_por"):
        preco = oferta.brl(d["preco_por"])
        if d.get("preco_de") and pct:
            linhas.append(f"De {oferta.brl(d['preco_de'])} por {preco} ({pct}% OFF)")
        else:
            linhas.append(f"Por {preco}")
    linhas += ["", f"👉 Link no perfil · {instagram.CANAL_TEXTO}", "", HASHTAGS]
    return "\n".join(linhas)[:2000]


async def gerar(bot, item):
    """Gera o vídeo da oferta e retorna o caminho do MP4."""
    arte = await instagram.arte_da_oferta(bot, item)
    os.makedirs(instagram.IMG_DIR, exist_ok=True)
    caminho = os.path.join(instagram.IMG_DIR, secrets.token_urlsafe(16) + ".mp4")
    await asyncio.to_thread(montar_video, arte, item["dados"], caminho)
    return caminho
