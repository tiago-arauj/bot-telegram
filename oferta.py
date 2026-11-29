"""Interpreta a mensagem que você manda pro bot e monta o post da oferta.

Modelo (só o link é obrigatório, a ordem das linhas não importa):

    Fone Bluetooth JBL Tune 520BT
    de 399,90
    por 229,90
    cupom BLACK10
    frete grátis
    https://meli.la/xxxxxx
"""
import html
import re
from urllib.parse import urlparse

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
PRECO_RE = re.compile(r"(?:r\$\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)", re.IGNORECASE)

DOMINIOS_ML = (
    "mercadolivre.com.br",
    "mercadolivre.com",
    "mercadolibre.com",
    "meli.la",
    "mlstatic.com",
)

MAX_TITULO = 180
PALAVRAS_COMUNS = {"de", "do", "da", "no", "na", "com", "para", "pra", "off", "desconto"}


class OfertaInvalida(ValueError):
    pass


def parse_preco(texto):
    """'1.299,90' / 'R$ 129,90' / '129.90' / '129' -> float (ou None)."""
    m = PRECO_RE.search(texto or "")
    if not m:
        return None
    s = m.group(1)
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif s.count(".") == 1 and len(s.split(".")[1]) <= 2:
        pass  # 129.90
    else:
        s = s.replace(".", "")
    try:
        valor = float(s)
    except ValueError:
        return None
    return valor if valor > 0 else None


def brl(valor):
    s = f"{valor:,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def eh_link_ml(link):
    host = (urlparse(link).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in DOMINIOS_ML)


def _depois_da_palavra(linha, palavras):
    for p in palavras:
        m = re.match(rf"^\s*{p}\b\s*[:\-–]?\s*(.*)$", linha, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return None


def _so_preco(linha):
    """Linha que é só um preço, tipo 'R$ 129,90'."""
    limpa = linha.strip()
    return bool(re.fullmatch(r"(?:r\$\s*)?[\d.,]+", limpa, re.IGNORECASE))


def interpretar(texto, links_extras=None):
    texto = (texto or "").strip()
    links = URL_RE.findall(texto) + list(links_extras or [])
    if not links:
        raise OfertaInvalida("Não achei nenhum link na mensagem.")
    link = links[0].rstrip(".,;)")
    sem_links = URL_RE.sub("", texto)

    dados = {
        "link": link,
        "titulo": None,
        "preco_de": None,
        "preco_por": None,
        "cupom": None,
        "frete": None,
        "extras": [],
        "avisos": [],
    }
    precos_soltos = []

    for bruta in sem_links.splitlines():
        linha = bruta.strip(" \t-•*")
        if not linha:
            continue

        v = _depois_da_palavra(linha, ["de", "antes", "era"])
        if v is not None and _so_preco(v) and parse_preco(v):
            dados["preco_de"] = parse_preco(v)
            continue
        v = _depois_da_palavra(linha, ["sai por", "por", "agora", "pre[cç]o"])
        if v is not None and _so_preco(v) and parse_preco(v):
            dados["preco_por"] = parse_preco(v)
            continue
        v = _depois_da_palavra(linha, ["cupom", "cupão", "cupon", "c[oó]digo"])
        if v is not None:
            primeiro = v.split()[0] if v.split() else ""
            if re.fullmatch(r"[A-Za-z0-9_-]{3,30}", primeiro) and primeiro.lower() not in PALAVRAS_COMUNS:
                dados["cupom"] = primeiro
            else:
                dados["extras"].append(linha)
            continue
        if re.search(r"\bfrete\b", linha, re.IGNORECASE):
            dados["frete"] = linha
            continue
        if _so_preco(linha) and parse_preco(linha):
            precos_soltos.append(parse_preco(linha))
            continue

        if dados["titulo"] is None:
            dados["titulo"] = linha
        else:
            dados["extras"].append(linha)

    # Preços soltos: 1 = preço atual; 2 = maior é o "de", menor é o "por"
    if precos_soltos and dados["preco_por"] is None:
        if len(precos_soltos) == 1:
            dados["preco_por"] = precos_soltos[0]
        else:
            dados["preco_de"] = dados["preco_de"] or max(precos_soltos)
            dados["preco_por"] = min(precos_soltos)

    if dados["titulo"] and len(dados["titulo"]) > MAX_TITULO:
        dados["titulo"] = dados["titulo"][: MAX_TITULO - 1].rstrip() + "…"

    if not eh_link_ml(link):
        dados["avisos"].append("O link não parece ser do Mercado Livre. Confira se é o seu link de afiliado.")
    if dados["preco_de"] and dados["preco_por"] and dados["preco_de"] <= dados["preco_por"]:
        dados["avisos"].append("O preço 'de' não é maior que o 'por', então não vou mostrar desconto.")
    if not dados["preco_por"]:
        dados["avisos"].append("Sem preço. Ofertas com preço costumam ter bem mais cliques.")

    return dados


def desconto(dados):
    de, por = dados.get("preco_de"), dados.get("preco_por")
    if de and por and de > por:
        return round((de - por) / de * 100)
    return None


def montar(dados, rodape=""):
    """Monta o texto do post em HTML do Telegram."""
    e = html.escape
    partes = []
    titulo = dados.get("titulo") or "Oferta imperdível"
    partes.append(f"🔥 <b>{e(titulo)}</b>")
    partes.append("")

    pct = desconto(dados)
    if pct:
        partes.append(f"<s>De {brl(dados['preco_de'])}</s>")
        partes.append(f"💰 <b>Por {brl(dados['preco_por'])}</b>  ({pct}% OFF)")
    elif dados.get("preco_por"):
        partes.append(f"💰 <b>{brl(dados['preco_por'])}</b>")

    if dados.get("cupom"):
        partes.append(f"🎟️ Cupom: <code>{e(dados['cupom'])}</code>")
    if dados.get("frete"):
        frete = dados["frete"]
        partes.append(f"🚚 {e(frete[:1].upper() + frete[1:])}")
    for extra in dados.get("extras", []):
        partes.append(f"✅ {e(extra)}")

    partes.append("")
    partes.append(f'🛒 <a href="{e(dados["link"], quote=True)}">Comprar no Mercado Livre</a>')

    if rodape:
        partes.append("")
        partes.append(f"<i>{e(rodape)}</i>")

    # remove linhas em branco repetidas (ex.: oferta sem preço)
    limpas = []
    for p in partes:
        if p == "" and (not limpas or limpas[-1] == ""):
            continue
        limpas.append(p)
    while limpas and limpas[-1] == "":
        limpas.pop()
    return "\n".join(limpas)
