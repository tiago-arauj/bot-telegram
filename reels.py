"""Reels diário automático: "5 achadinhos do dia" com as melhores ofertas postadas.

Monta um vídeo vertical (abertura + 5 artes + encerramento) com o ffmpeg que vem
no pacote imageio-ffmpeg e publica como Reels pela API oficial do Instagram.
"""
import asyncio
import io
import logging
import os
import secrets
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone

import httpx
from PIL import Image, ImageDraw

import db
import instagram
import oferta

log = logging.getLogger("reels")

SEG_ABERTURA, SEG_OFERTA, SEG_FIM, TRANS = 2.0, 2.6, 2.4, 0.4
HASHTAGS = "#achadinhos #achadinhosmercadolivre #mercadolivre #promoção #ofertas #ofertasdodia #blackfriday"


def _ffmpeg():
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def melhores_do_dia(qtd=5, horas=24):
    desde = (datetime.now(timezone.utc) - timedelta(hours=horas)).isoformat()
    rows = db.con().execute(
        "SELECT id FROM ofertas WHERE status='postada' AND postada_em>=? ORDER BY id", (desde,)
    ).fetchall()
    itens = [db.get(r[0]) for r in rows]
    vistos, unicos = set(), []
    for it in itens:
        if it["link"] not in vistos:
            vistos.add(it["link"])
            unicos.append(it)
    unicos.sort(key=lambda it: (oferta.desconto(it["dados"]) or 0), reverse=True)
    return unicos[:qtd]


def _slide_texto(linhas, rodape=None):
    W, H = instagram.W, instagram.H
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(instagram.LARANJA[i] + (instagram.ROSA[i] - instagram.LARANJA[i]) * t) for i in range(3)))
    instagram._texto(d, (W // 2, 120), "PECHINCHA", 92, (255, 255, 255), "mm")
    instagram._texto(d, (W // 2, 215), "RÁPIDA", 74, instagram.AMARELO, "mm")
    y = H // 2 - (len(linhas) - 1) * 70
    for texto, tamanho, cor in linhas:
        instagram._texto(d, (W // 2, y), texto, tamanho, cor, "mm")
        y += int(tamanho * 1.35)
    if rodape:
        d.rounded_rectangle((170, 1640, W - 170, 1760), 60, fill=(255, 255, 255))
        instagram._texto(d, (W // 2, 1700), rodape, 54, instagram.ROSA, "mm")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


def montar_video(artes, destino):
    """artes: lista de JPEG (bytes) das ofertas. Gera MP4 720x1280 no caminho destino."""
    hoje = datetime.now().strftime("%d/%m")
    abertura = _slide_texto(
        [(f"{len(artes)} ACHADINHOS", 96, (255, 255, 255)), ("DO DIA", 96, instagram.AMARELO), (hoje, 60, (255, 240, 230))]
    )
    fim = _slide_texto(
        [("LINKS NO NOSSO", 70, (255, 255, 255)), ("CANAL DO TELEGRAM", 70, (255, 255, 255)), ("(link na bio)", 48, (255, 240, 230))],
        rodape=instagram.CANAL_TEXTO,
    )
    slides = [(abertura, SEG_ABERTURA)] + [(a, SEG_OFERTA) for a in artes] + [(fim, SEG_FIM)]

    with tempfile.TemporaryDirectory() as tmp:
        cmd = [_ffmpeg(), "-y", "-loglevel", "error"]
        for i, (jpg, dur) in enumerate(slides):
            caminho = os.path.join(tmp, f"s{i}.jpg")
            # 720x1280 basta para Reels e usa bem menos memória no servidor
            Image.open(io.BytesIO(jpg)).convert("RGB").resize((720, 1280), Image.LANCZOS).save(caminho, "JPEG", quality=90)
            cmd += ["-loop", "1", "-framerate", "30", "-t", f"{dur + TRANS:.2f}", "-i", caminho]
        total = sum(d for _, d in slides) + TRANS
        cmd += ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

        # transições suaves entre os slides
        filtros, anterior, offset = [], "[0:v]", 0.0
        for i in range(1, len(slides)):
            offset += slides[i - 1][1]
            saida = f"[v{i}]"
            filtros.append(f"{anterior}[{i}:v]xfade=transition=slideleft:duration={TRANS}:offset={offset:.2f}{saida}")
            anterior = saida
        filtros.append(f"{anterior}format=yuv420p[vout]")
        cmd += [
            "-filter_complex", ";".join(filtros),
            "-map", "[vout]", "-map", f"{len(slides)}:a",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", "30",
            "-threads", "2", "-filter_threads", "1", "-x264-params", "rc-lookahead=10",
            "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart",
            destino,
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)


def legenda(itens):
    linhas = ["🔥 Achadinhos do dia no Mercado Livre!", ""]
    for n, it in enumerate(itens, 1):
        d = it["dados"]
        titulo = (d.get("titulo") or "Oferta")[:60]
        preco = oferta.brl(d["preco_por"]) if d.get("preco_por") else ""
        pct = oferta.desconto(d)
        extra = f" ({pct}% OFF)" if pct else ""
        linhas.append(f"{n}. {titulo} – {preco}{extra}")
    linhas += ["", "👉 Os links estão no nosso canal do Telegram (link na bio): " + instagram.CANAL_TEXTO, "", HASHTAGS]
    return "\n".join(linhas)[:2100]


async def gerar(bot, qtd=5):
    """Monta o vídeo. Retorna (caminho_mp4, itens) ou (None, motivo)."""
    itens = melhores_do_dia(qtd)
    if len(itens) < 3:
        return None, f"só {len(itens)} oferta(s) postada(s) nas últimas 24h (mínimo 3)"
    artes = [await instagram.arte_da_oferta(bot, it) for it in itens]
    os.makedirs(instagram.IMG_DIR, exist_ok=True)
    caminho = os.path.join(instagram.IMG_DIR, secrets.token_urlsafe(16) + ".mp4")
    await asyncio.to_thread(montar_video, artes, caminho)
    return caminho, itens


async def publicar(bot):
    """Gera e publica o Reels do dia. Retorna (ok, mensagem)."""
    if not instagram.ligado():
        return False, "Instagram não configurado ou desligado"
    caminho, itens = await gerar(bot)
    if caminho is None:
        return False, itens
    url = f"{instagram.PUBLIC_URL}/img/{os.path.basename(caminho)}"
    tk = {"access_token": instagram.token()}
    async with httpx.AsyncClient() as c:
        js = (await c.post(
            f"{instagram.API}/{instagram.IG_USER_ID}/media",
            data={"media_type": "REELS", "video_url": url, "caption": legenda(itens), "share_to_feed": "true", **tk},
            timeout=60,
        )).json()
        if "id" not in js:
            return False, f"container: {js.get('error', js)}"
        cid = js["id"]
        for _ in range(40):  # vídeo demora mais para processar
            await asyncio.sleep(15)
            s = (await c.get(f"{instagram.API}/{cid}", params={"fields": "status_code,status", **tk}, timeout=30)).json()
            if s.get("status_code") == "FINISHED":
                break
            if s.get("status_code") in ("ERROR", "EXPIRED"):
                return False, f"processamento: {s.get('status', s.get('status_code'))}"
        else:
            return False, "o Instagram demorou demais para processar o vídeo"
        p = (await c.post(f"{instagram.API}/{instagram.IG_USER_ID}/media_publish", data={"creation_id": cid, **tk}, timeout=60)).json()
    if "id" not in p:
        return False, f"publish: {p.get('error', p)}"
    db.set_cfg("reels_ultimo", datetime.now(timezone.utc).date().isoformat())
    return True, f"Reels publicado com {len(itens)} ofertas"
