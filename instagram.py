"""Publica cada oferta como Story no Instagram (API oficial, login com Instagram).

Precisa das variáveis IG_USER_ID, IG_TOKEN e PUBLIC_URL (domínio público do Railway).
A arte é gerada aqui (Pillow) e servida pelo próprio bot em PUBLIC_URL/img/<nome>.jpg,
porque a Meta só aceita imagem por link público.
"""
import asyncio
import io
import logging
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import db
import oferta

log = logging.getLogger("instagram")

API = os.environ.get("IG_API", "https://graph.instagram.com/v27.0").strip().rstrip("/")
IG_USER_ID = os.environ.get("IG_USER_ID", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
CANAL_TEXTO = os.environ.get("IG_CTA", "t.me/pechincharapida").strip()
IMG_DIR = os.path.join(os.path.dirname(os.environ.get("DB_PATH", "data/ofertas.db")) or ".", "ig")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

W, H = 1080, 1920
LARANJA, ROSA, AMARELO = (255, 122, 0), (224, 17, 95), (255, 225, 77)


# ------------------------------------------------------------------ config

def token():
    return db.get_cfg("ig_token") or os.environ.get("IG_TOKEN", "").strip()


def configurado():
    return bool(IG_USER_ID and token() and PUBLIC_URL)


def ligado():
    return configurado() and db.get_cfg("ig_ligado", "1") == "1"


# ------------------------------------------------------------- servidor de imagens

class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        m = re.fullmatch(r"/img/([A-Za-z0-9_-]{8,64}\.(?:jpg|mp4))", self.path.split("?")[0])
        if self.path in ("/", "/health"):
            self._send(200, b"ok", "text/plain")
            return
        if not m:
            self._send(404, b"not found", "text/plain")
            return
        caminho = os.path.join(IMG_DIR, m.group(1))
        if not os.path.isfile(caminho):
            self._send(404, b"not found", "text/plain")
            return
        with open(caminho, "rb") as f:
            self._send(200, f.read(), "video/mp4" if caminho.endswith(".mp4") else "image/jpeg")

    def _send(self, code, data, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def iniciar_servidor():
    porta = int(os.environ.get("PORT", "8080"))
    os.makedirs(IMG_DIR, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", porta), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("Servidor de imagens na porta %s", porta)


def limpar_imagens(dias=3):
    if not os.path.isdir(IMG_DIR):
        return
    limite = datetime.now().timestamp() - dias * 86400
    for nome in os.listdir(IMG_DIR):
        caminho = os.path.join(IMG_DIR, nome)
        try:
            if os.path.getmtime(caminho) < limite:
                os.remove(caminho)
        except OSError:
            pass


# ------------------------------------------------------------------ arte

def _caminhos_fonte():
    caminhos = []
    try:  # o matplotlib traz a DejaVu Sans Bold dentro do pacote
        import matplotlib

        caminhos.append(os.path.join(matplotlib.get_data_path(), "fonts", "ttf", "DejaVuSans-Bold.ttf"))
    except Exception:
        pass
    caminhos += [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    return caminhos


def _fonte(tamanho):
    for caminho in _caminhos_fonte():
        if os.path.exists(caminho):
            return ImageFont.truetype(caminho, tamanho), 0
    # fonte que já vem dentro do Pillow; o contorno simula negrito
    return ImageFont.load_default(size=tamanho), max(1, tamanho // 28)


def _texto(d, xy, txt, tamanho, cor, anchor="la"):
    f, contorno = _fonte(tamanho)
    d.text(xy, txt, font=f, fill=cor, anchor=anchor, stroke_width=contorno, stroke_fill=cor)
    return f


def _largura(txt, tamanho):
    f, contorno = _fonte(tamanho)
    return f.getlength(txt) + contorno * 2


def _quebrar(txt, tamanho, largura_max, max_linhas):
    palavras, linhas, atual = txt.split(), [], ""
    for p in palavras:
        teste = (atual + " " + p).strip()
        if _largura(teste, tamanho) <= largura_max:
            atual = teste
        else:
            if atual:
                linhas.append(atual)
            atual = p
    if atual:
        linhas.append(atual)
    if len(linhas) > max_linhas:
        linhas = linhas[:max_linhas]
        while linhas[-1] and _largura(linhas[-1] + "…", tamanho) > largura_max:
            linhas[-1] = linhas[-1][:-1]
        linhas[-1] = linhas[-1].rstrip() + "…"
    return linhas


def _limpar_titulo(t):
    t = re.sub(r"[^\w\s.,:;!?()%/+&'\"\-–ºª°$R]", "", t or "", flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip() or "Oferta imperdível"


def gerar_arte(dados, foto_bytes=None):
    """Story 1080x1920 em JPEG (bytes)."""
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):  # degradê laranja -> rosa
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(LARANJA[i] + (ROSA[i] - LARANJA[i]) * t) for i in range(3)))

    # topo
    _texto(d, (W // 2, 120), "PECHINCHA", 92, (255, 255, 255), "mm")
    _texto(d, (W // 2, 215), "RÁPIDA", 74, AMARELO, "mm")

    # cartão branco
    cx0, cy0, cx1, cy1 = 70, 300, W - 70, 1560
    sombra = Image.new("L", (W, H), 0)
    ImageDraw.Draw(sombra).rounded_rectangle((cx0 + 8, cy0 + 16, cx1 + 8, cy1 + 16), 48, fill=110)
    img.paste((60, 0, 30), (0, 0), sombra.filter(ImageFilter.GaussianBlur(22)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((cx0, cy0, cx1, cy1), 48, fill=(255, 255, 255))

    # foto do produto
    area = (cx0 + 60, cy0 + 50, cx1 - 60, cy0 + 690)
    if foto_bytes:
        try:
            foto = Image.open(io.BytesIO(foto_bytes)).convert("RGB")
            foto.thumbnail((area[2] - area[0], area[3] - area[1]), Image.LANCZOS)
            px = area[0] + (area[2] - area[0] - foto.width) // 2
            py = area[1] + (area[3] - area[1] - foto.height) // 2
            img.paste(foto, (px, py))
        except Exception as e:  # imagem quebrada: segue sem foto
            log.warning("Foto inválida: %s", e)
            foto_bytes = None
    if not foto_bytes:
        d.rounded_rectangle(area, 32, fill=(255, 240, 230))
        _texto(d, ((area[0] + area[2]) // 2, (area[1] + area[3]) // 2), "OFERTA", 110, LARANJA, "mm")

    # selo de desconto
    pct = oferta.desconto(dados)
    if pct:
        bx, by = cx1 - 70, cy0 + 40
        d.ellipse((bx - 130, by - 20, bx + 90, by + 200), fill=ROSA)
        _texto(d, (bx - 20, by + 70), f"-{pct}%", 64, (255, 255, 255), "mm")
        _texto(d, (bx - 20, by + 130), "OFF", 40, AMARELO, "mm")

    # título
    y = cy0 + 740
    for linha in _quebrar(_limpar_titulo(dados.get("titulo")), 50, cx1 - cx0 - 120, 3):
        _texto(d, (W // 2, y), linha, 50, (40, 40, 40), "mm")
        y += 64

    # preços
    y += 30
    if pct:
        de_txt = "De " + oferta.brl(dados["preco_de"])
        f = _texto(d, (W // 2, y), de_txt, 46, (140, 140, 140), "mm")
        largura = _largura(de_txt, 46)
        d.line((W // 2 - largura / 2, y, W // 2 + largura / 2, y), fill=(140, 140, 140), width=5)
        y += 90
    if dados.get("preco_por"):
        _texto(d, (W // 2, y + 20), oferta.brl(dados["preco_por"]), 118, ROSA, "mm")
        y += 140
    if dados.get("cupom"):
        _texto(d, (W // 2, y + 10), f"CUPOM: {dados['cupom']}", 46, LARANJA, "mm")

    # chamada
    _texto(d, (W // 2, 1660), "LINK NO NOSSO CANAL DO TELEGRAM", 44, (255, 255, 255), "mm")
    d.rounded_rectangle((170, 1720, W - 170, 1830), 55, fill=(255, 255, 255))
    _texto(d, (W // 2, 1775), CANAL_TEXTO, 54, ROSA, "mm")
    _texto(d, (W // 2, 1880), "(link na bio)", 36, (255, 235, 220), "mm")

    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


# -------------------------------------------------------------- foto do produto

async def foto_do_link(cliente, link):
    """Tenta pegar a imagem principal (og:image) da página do produto."""
    try:
        r = await cliente.get(link, headers={"User-Agent": UA}, follow_redirects=True, timeout=20)
        m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', r.text)
        if not m:
            m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image', r.text)
        if not m:
            return None
        img = await cliente.get(m.group(1).replace("&amp;", "&"), headers={"User-Agent": UA}, timeout=20)
        return img.content if img.status_code == 200 else None
    except Exception as e:
        log.info("Sem foto do link: %s", e)
        return None


# ------------------------------------------------------------------ publicar

async def arte_da_oferta(bot, item):
    """Arte do story (JPEG) com a foto do Telegram ou a do anúncio."""
    foto = None
    if item.get("foto"):
        try:
            arq = await bot.get_file(item["foto"])
            foto = bytes(await arq.download_as_bytearray())
        except Exception as e:
            log.info("Não baixei a foto do Telegram: %s", e)
    if foto is None:
        async with httpx.AsyncClient() as cliente:
            foto = await foto_do_link(cliente, item["link"])
    return await asyncio.to_thread(gerar_arte, item["dados"], foto)


async def publicar_story(bot, item):
    """Gera a arte e publica como Story. Retorna (ok, erro)."""
    if not ligado():
        return False, "Instagram não configurado ou desligado"
    jpg = await arte_da_oferta(bot, item)
    async with httpx.AsyncClient() as cliente:
        os.makedirs(IMG_DIR, exist_ok=True)
        nome = secrets.token_urlsafe(16) + ".jpg"
        with open(os.path.join(IMG_DIR, nome), "wb") as f:
            f.write(jpg)
        url = f"{PUBLIC_URL}/img/{nome}"

        auth = {"Authorization": f"Bearer {token()}"}
        tk = {"access_token": token()}
        r = await cliente.post(
            f"{API}/{IG_USER_ID}/media",
            headers=auth,
            data={"image_url": url, "media_type": "STORIES", **tk},
            timeout=60,
        )
        js = r.json()
        if "id" not in js:
            return False, f"container: {js.get('error', js)}"
        cid = js["id"]

        for _ in range(30):  # até ~5 min
            s = (await cliente.get(f"{API}/{cid}", headers=auth, params={"fields": "status_code", **tk}, timeout=30)).json()
            status = s.get("status_code")
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED"):
                return False, f"status {status}"
            await asyncio.sleep(10)

        p = (await cliente.post(f"{API}/{IG_USER_ID}/media_publish", headers=auth, data={"creation_id": cid, **tk}, timeout=60)).json()
        if "id" not in p:
            return False, f"publish: {p.get('error', p)}"
        log.info("Story publicado (oferta #%s): %s", item["id"], p["id"])
        return True, None


async def renovar_token():
    """Tokens de longa duração valem 60 dias; renova se o último refresh tiver mais de 7 dias."""
    if not configurado() or "graph.facebook.com" in API:
        return  # token de usuário do sistema (login pelo Facebook) não expira
    ultimo = db.get_cfg("ig_token_renovado_em")
    if ultimo and datetime.now(timezone.utc) - datetime.fromisoformat(ultimo) < timedelta(days=7):
        return
    try:
        async with httpx.AsyncClient() as c:
            r = await c.get(
                "https://graph.instagram.com/refresh_access_token",
                params={"grant_type": "ig_refresh_token", "access_token": token()},
                timeout=30,
            )
        js = r.json()
        if "access_token" in js:
            db.set_cfg("ig_token", js["access_token"])
            db.set_cfg("ig_token_renovado_em", datetime.now(timezone.utc).isoformat())
            log.info("Token do Instagram renovado")
        else:
            log.warning("Não renovei o token do Instagram: %s", js)
    except Exception as e:
        log.warning("Erro ao renovar token do Instagram: %s", e)
