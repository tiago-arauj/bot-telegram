"""Bot de ofertas do Mercado Livre para canais do Telegram.

Você manda a oferta no privado do bot -> ele mostra a prévia ->
você posta na hora ou joga na fila -> a fila é disparada sozinha
no canal, respeitando o intervalo e o horário configurados.
"""
import asyncio
import functools
import logging
import os
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
from zoneinfo import ZoneInfo

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Update,
)
from telegram.constants import ChatType, MessageEntityType, ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db
import instagram
import oferta
import reels
import tiktok

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

# ---------------------------------------------------------------- configuração

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CANAIS = [c.strip() for c in os.environ.get("CHANNEL_ID", "").split(",") if c.strip()]
ADMIN_IDS = {
    int(x)
    for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",")
    if x.lstrip("-").isdigit()
}
TZ = ZoneInfo(os.environ.get("TIMEZONE", "America/Sao_Paulo"))
RODAPE = os.environ.get("FOOTER", "").strip()
DIAS_DUPLICADO = 3
TAREFAS = set()  # stories do Instagram em andamento
STORY_LINK_MIN = int(os.environ.get("STORY_LINK_MIN") or 50)  # % OFF mínimo pra te mandar o story com link

PADROES = {
    "intervalo": os.environ.get("INTERVALO_MIN", "30"),
    "inicio": os.environ.get("HORA_INICIO", "8"),
    "fim": os.environ.get("HORA_FIM", "23"),
    "pausado": "0",
}

AJUDA = f"""🤖 <b>Bot de Ofertas</b>

<b>Como postar:</b> mande aqui uma foto do produto com legenda (ou só o texto), assim:

<code>Fone Bluetooth JBL Tune 520BT
de 399,90
por 229,90
cupom BLACK10
frete grátis
https://meli.la/xxxxxx</code>

Só o link é obrigatório e a ordem das linhas não importa. Sem foto, o Telegram usa a imagem do próprio anúncio.
Eu mostro a prévia e você escolhe: <b>postar agora</b> ou <b>mandar pra fila</b>.

<b>Fila e disparo</b>
/fila – ver o que está na fila
/topo 12 – passar a oferta 12 pra frente
/remover 12 – tirar a oferta 12 da fila
/limpar – esvaziar a fila
/pausar · /retomar – parar ou voltar o disparo automático
/intervalo 30 – minutos entre um post e outro
/horario 8 23 – postar só entre 8h e 23h
/config – ver as configurações
/stats – quantas ofertas foram postadas
/instagram on|off – liga ou desliga os stories no Instagram
/story 12 – arte + link pra postar story com figurinha de link
/reels – posta agora o Reels com os achadinhos do dia (sai sozinho às 20h)
/reelsteste – gera o vídeo e manda só pra você
/tiktok 12 – vídeo curto da oferta 12 pronto pro TikTok
/tiktok on|off – liga ou desliga o vídeo automático a cada post
/meuid – mostra o seu ID do Telegram"""


def cfg(chave):
    return db.get_cfg(chave, PADROES[chave])


def cfg_int(chave):
    try:
        return int(cfg(chave))
    except ValueError:
        return int(PADROES[chave])


def agora():
    return datetime.now(TZ)


def destino(canal):
    return int(canal) if canal.lstrip("-").isdigit() else canal


def dentro_da_janela(hora, inicio, fim):
    if inicio == fim or (inicio == 0 and fim >= 24):
        return True
    if inicio < fim:
        return inicio <= hora < fim
    return hora >= inicio or hora < fim  # janela que vira a meia-noite


def eh_admin(update: Update):
    u = update.effective_user
    return u is not None and u.id in ADMIN_IDS


def so_admin(func):
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not eh_admin(update):
            chat = update.effective_chat
            if chat and chat.type == ChatType.PRIVATE and update.effective_message:
                uid = update.effective_user.id if update.effective_user else "?"
                await update.effective_message.reply_text(
                    f"Este bot é privado.\nSeu ID do Telegram é {uid}. "
                    "Se você é o dono, coloque esse número na variável ADMIN_IDS."
                )
            return None
        return await func(update, context)

    return wrapper


# -------------------------------------------------------------- envio de posts

async def enviar(bot, chat_id, foto, corpo, link, reply_markup=None):
    if foto:
        if len(corpo) <= 1024:  # limite de legenda de foto no Telegram
            return await bot.send_photo(
                chat_id, foto, caption=corpo, parse_mode=ParseMode.HTML, reply_markup=reply_markup
            )
        await bot.send_photo(chat_id, foto)
        return await bot.send_message(
            chat_id,
            corpo,
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            reply_markup=reply_markup,
        )
    return await bot.send_message(
        chat_id,
        corpo,
        parse_mode=ParseMode.HTML,
        link_preview_options=LinkPreviewOptions(url=link, prefer_large_media=True),
        reply_markup=reply_markup,
    )


async def publicar(bot, item):
    """Posta a oferta em todos os canais. Retorna (ok, mensagem_de_erro)."""
    if not CANAIS:
        db.set_status(item["id"], "erro", "CHANNEL_ID não configurado")
        return False, "CHANNEL_ID não configurado"
    erros = []
    for canal in CANAIS:
        try:
            await enviar(bot, destino(canal), item["foto"], item["html"], item["link"])
        except TelegramError as e:
            log.warning("Falha ao postar #%s em %s: %s", item["id"], canal, e)
            erros.append(f"{canal}: {e}")
    if len(erros) == len(CANAIS):
        db.set_status(item["id"], "erro", "; ".join(erros))
        return False, "; ".join(erros)
    db.marcar_postada(item["id"])
    if instagram.ligado():
        tarefa = asyncio.create_task(story_instagram(bot, item))
        TAREFAS.add(tarefa)
        tarefa.add_done_callback(TAREFAS.discard)
    if (oferta.desconto(item["dados"]) or 0) >= STORY_LINK_MIN:
        tarefa = asyncio.create_task(story_com_link(bot, item))
        TAREFAS.add(tarefa)
        tarefa.add_done_callback(TAREFAS.discard)
        if tiktok_ligado():
            tarefa = asyncio.create_task(video_tiktok(bot, item))
            TAREFAS.add(tarefa)
            tarefa.add_done_callback(TAREFAS.discard)
    return True, "; ".join(erros) if erros else None


async def story_instagram(bot, item):
    try:
        ok, erro = await instagram.publicar_story(bot, item)
    except Exception as e:
        log.exception("Falha no story do Instagram")
        ok, erro = False, str(e)
    if not ok:
        await avisar_admins(bot, f"⚠️ Instagram: não postei o story da oferta {resumo(item)}\n{erro}")


async def story_com_link(bot, item, destinos=None):
    """Manda a arte + o link de afiliado pra postar o story com figurinha de link."""
    try:
        jpg = await instagram.arte_da_oferta(bot, item)
    except Exception:
        log.exception("Falha ao gerar a arte do story")
        return
    legenda = (
        f"📸 Story com link · {resumo(item)}\n\n"
        "1. Salve esta imagem\n"
        "2. Poste no story do Instagram\n"
        "3. Figurinha \"Link\" → cole:\n"
        f"{item['link']}"
    )
    for chat_id in destinos or ADMIN_IDS:
        try:
            await bot.send_photo(chat_id, jpg, caption=legenda)
        except TelegramError as e:
            log.warning("Não mandei o story com link: %s", e)


def tiktok_ligado():
    return db.get_cfg("tiktok_ligado", "1") == "1"


TIKTOK_LOCK = asyncio.Lock()  # um vídeo por vez, pra não estourar a memória do servidor


async def video_tiktok(bot, item, destinos=None):
    """Gera o vídeo curto da oferta e manda no privado, pronto pra postar no TikTok."""
    try:
        async with TIKTOK_LOCK:
            caminho = await tiktok.gerar(bot, item)
    except Exception:
        log.exception("Falha ao gerar o vídeo do TikTok")
        for chat_id in destinos or ADMIN_IDS:
            try:
                await bot.send_message(chat_id, f"⚠️ Não consegui gerar o vídeo do TikTok da oferta {resumo(item)}")
            except TelegramError:
                pass
        return
    legenda = (
        f"🎵 TikTok · {resumo(item)}\n\n"
        "1. Salve o vídeo\n"
        "2. Poste no TikTok com um som em alta\n"
        "3. Copie a legenda abaixo\n\n"
        f"{tiktok.legenda(item)}"
    )[:1024]
    for chat_id in destinos or ADMIN_IDS:
        try:
            with open(caminho, "rb") as f:
                await bot.send_video(chat_id, f, caption=legenda, supports_streaming=True)
        except TelegramError as e:
            log.warning("Não mandei o vídeo do TikTok: %s", e)


async def avisar_admins(bot, texto):
    for uid in ADMIN_IDS:
        try:
            await bot.send_message(uid, texto)
        except TelegramError:
            pass


def teclado_previa(oid):
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🚀 Postar agora", callback_data=f"agora:{oid}"),
                InlineKeyboardButton("🕒 Pra fila", callback_data=f"fila:{oid}"),
            ],
            [
                InlineKeyboardButton("⏫ Primeira da fila", callback_data=f"topo:{oid}"),
                InlineKeyboardButton("🗑️ Descartar", callback_data=f"descartar:{oid}"),
            ],
        ]
    )


def resumo(item):
    d = item["dados"]
    titulo = (d.get("titulo") or "Oferta")[:45]
    preco = f" · {oferta.brl(d['preco_por'])}" if d.get("preco_por") else ""
    return f"#{item['id']} · {titulo}{preco}"


# ----------------------------------------------------------------- comandos

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if eh_admin(update):
        await update.effective_message.reply_text(AJUDA, parse_mode=ParseMode.HTML)
    else:
        await cmd_meuid(update, context)


async def cmd_meuid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    extra = "" if eh_admin(update) else "\nColoque esse número na variável ADMIN_IDS para virar dono do bot."
    await update.effective_message.reply_text(f"Seu ID do Telegram: {uid}{extra}")


@so_admin
async def cmd_ajuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(AJUDA, parse_mode=ParseMode.HTML)


@so_admin
async def cmd_fila(update: Update, context: ContextTypes.DEFAULT_TYPE):
    itens = db.listar_fila(15)
    total = db.contar_fila()
    if not itens:
        await update.effective_message.reply_text("A fila está vazia. Mande uma oferta pra começar.")
        return
    linhas = [f"🕒 Fila: {total} oferta(s)"]
    linhas += [f"{i}. {resumo(item)}" for i, item in enumerate(itens, 1)]
    if total > len(itens):
        linhas.append(f"… e mais {total - len(itens)}")
    if cfg("pausado") == "1":
        linhas.append("\n⏸️ O disparo está pausado. Use /retomar.")
    await update.effective_message.reply_text("\n".join(linhas))


def _id_do_argumento(context):
    if context.args and context.args[0].lstrip("#").isdigit():
        return int(context.args[0].lstrip("#"))
    return None


@so_admin
async def cmd_remover(update: Update, context: ContextTypes.DEFAULT_TYPE):
    oid = _id_do_argumento(context)
    item = db.get(oid) if oid else None
    if not item or item["status"] != "fila":
        await update.effective_message.reply_text("Use assim: /remover 12  (o número aparece no /fila)")
        return
    db.set_status(oid, "descartada")
    await update.effective_message.reply_text(f"🗑️ Removida: {resumo(item)}")


@so_admin
async def cmd_topo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    oid = _id_do_argumento(context)
    item = db.get(oid) if oid else None
    if not item or item["status"] not in ("fila", "rascunho"):
        await update.effective_message.reply_text("Use assim: /topo 12  (o número aparece no /fila)")
        return
    db.enfileirar(oid, topo=True)
    await update.effective_message.reply_text(f"⏫ Agora é a próxima: {resumo(item)}")


@so_admin
async def cmd_limpar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    n = db.descartar_fila()
    await update.effective_message.reply_text(f"Fila esvaziada ({n} oferta(s) removidas).")


@so_admin
async def cmd_pausar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.set_cfg("pausado", "1")
    await update.effective_message.reply_text("⏸️ Disparo automático pausado. Use /retomar para voltar.")


@so_admin
async def cmd_retomar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db.set_cfg("pausado", "0")
    await update.effective_message.reply_text("▶️ Disparo automático ligado.")


@so_admin
async def cmd_intervalo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit() or not 1 <= int(context.args[0]) <= 1440:
        await update.effective_message.reply_text(
            f"Use assim: /intervalo 30  (minutos entre posts, de 1 a 1440). Atual: {cfg_int('intervalo')} min."
        )
        return
    db.set_cfg("intervalo", int(context.args[0]))
    await update.effective_message.reply_text(f"✅ Intervalo: 1 post a cada {context.args[0]} min.")


@so_admin
async def cmd_horario(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    ok = len(args) == 2 and all(a.isdigit() and 0 <= int(a) <= 24 for a in args)
    if not ok:
        await update.effective_message.reply_text(
            f"Use assim: /horario 8 23  (posta das 8h às 23h). "
            f"Atual: {cfg_int('inicio')}h às {cfg_int('fim')}h. Para 24h: /horario 0 24"
        )
        return
    db.set_cfg("inicio", int(args[0]))
    db.set_cfg("fim", int(args[1]))
    await update.effective_message.reply_text(f"✅ Postando das {args[0]}h às {args[1]}h.")


def _proximo_disparo():
    if cfg("pausado") == "1":
        return "pausado"
    if db.contar_fila() == 0:
        return "fila vazia"
    ult = db.ultimo_post()
    quando = agora()
    if ult:
        quando = max(quando, ult.astimezone(TZ) + timedelta(minutes=cfg_int("intervalo")))
    for _ in range(48):  # procura a próxima hora dentro da janela
        if dentro_da_janela(quando.hour, cfg_int("inicio"), cfg_int("fim")):
            return quando.strftime("%d/%m %H:%M")
        quando = (quando + timedelta(hours=1)).replace(minute=0)
    return "fora da janela"


@so_admin
async def cmd_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    canais = ", ".join(CANAIS) or "⚠️ nenhum (defina CHANNEL_ID)"
    texto = (
        "⚙️ Configurações\n"
        f"Canais: {canais}\n"
        f"Intervalo: {cfg_int('intervalo')} min\n"
        f"Horário: {cfg_int('inicio')}h às {cfg_int('fim')}h ({TZ.key})\n"
        f"Disparo: {'⏸️ pausado' if cfg('pausado') == '1' else '▶️ ligado'}\n"
        f"Na fila: {db.contar_fila()}\n"
        f"Próximo post: {_proximo_disparo()}"
    )
    await update.effective_message.reply_text(texto)


@so_admin
async def cmd_instagram(update: Update, context: ContextTypes.DEFAULT_TYPE):
    arg = (context.args[0].lower() if context.args else "")
    if arg in ("on", "ligar"):
        db.set_cfg("ig_ligado", "1")
    elif arg in ("off", "desligar"):
        db.set_cfg("ig_ligado", "0")
    if not instagram.configurado():
        estado = "⚠️ não configurado (faltam IG_USER_ID, IG_TOKEN ou PUBLIC_URL)"
    else:
        estado = "▶️ ligado" if instagram.ligado() else "⏸️ desligado"
    await update.effective_message.reply_text(
        f"📸 Stories no Instagram: {estado}\nUse /instagram on ou /instagram off."
    )


@so_admin
async def cmd_story(update: Update, context: ContextTypes.DEFAULT_TYPE):
    oid = _id_do_argumento(context)
    item = db.get(oid) if oid else None
    if not item:
        await update.effective_message.reply_text("Use assim: /story 12  (o número aparece no /fila e na prévia)")
        return
    await update.effective_message.reply_text("Gerando a arte…")
    await story_com_link(context.bot, item, [update.effective_chat.id])


@so_admin
async def cmd_tiktok(update: Update, context: ContextTypes.DEFAULT_TYPE):
    arg = (context.args[0].lower() if context.args else "")
    if arg in ("on", "ligar", "off", "desligar"):
        db.set_cfg("tiktok_ligado", "1" if arg in ("on", "ligar") else "0")
        estado = "▶️ ligado" if tiktok_ligado() else "⏸️ desligado"
        await update.effective_message.reply_text(
            f"🎵 Vídeo do TikTok a cada post: {estado}\n(só para ofertas com {STORY_LINK_MIN}% OFF ou mais)"
        )
        return
    oid = _id_do_argumento(context)
    item = db.get(oid) if oid else None
    if not item:
        estado = "▶️ ligado" if tiktok_ligado() else "⏸️ desligado"
        await update.effective_message.reply_text(
            f"Use assim: /tiktok 12  (o número aparece no /fila e na prévia)\n"
            f"Vídeo automático a cada post: {estado} · /tiktok on ou /tiktok off"
        )
        return
    await update.effective_message.reply_text("🎵 Montando o vídeo do TikTok…")
    await video_tiktok(context.bot, item, [update.effective_chat.id])


async def reels_diario(context: ContextTypes.DEFAULT_TYPE):
    if not instagram.ligado():
        return
    if db.get_cfg("reels_ultimo") == datetime.now(timezone.utc).date().isoformat():
        return
    try:
        ok, msg = await reels.publicar(context.bot)
    except Exception as e:
        log.exception("Falha no Reels diário")
        ok, msg = False, str(e)
    await avisar_admins(context.bot, ("🎬 " if ok else "⚠️ Reels do dia: ") + msg)


@so_admin
async def cmd_reels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("🎬 Montando e publicando o Reels (leva uns minutos)…")
    try:
        ok, msg = await reels.publicar(context.bot)
    except Exception as e:
        log.exception("Falha no Reels")
        ok, msg = False, str(e)
    await update.effective_message.reply_text(("✅ " if ok else "⚠️ ") + msg)


@so_admin
async def cmd_reelsteste(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("🎬 Montando o vídeo de teste…")
    try:
        caminho, itens = await reels.gerar(context.bot)
    except Exception as e:
        log.exception("Falha no Reels de teste")
        caminho, itens = None, str(e)
    if caminho is None:
        await update.effective_message.reply_text(f"⚠️ {itens}")
        return
    with open(caminho, "rb") as f:
        await context.bot.send_video(update.effective_chat.id, f, caption=reels.legenda(itens)[:1000])


async def manutencao(context: ContextTypes.DEFAULT_TYPE):
    await instagram.renovar_token()
    await asyncio.to_thread(instagram.limpar_imagens)


@so_admin
async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    hoje = agora().replace(hour=0, minute=0, second=0, microsecond=0)
    texto = (
        "📊 Ofertas postadas\n"
        f"Hoje: {db.contar_postadas(hoje)}\n"
        f"Últimos 7 dias: {db.contar_postadas(hoje - timedelta(days=6))}\n"
        f"Total: {db.contar_postadas()}\n"
        f"Na fila: {db.contar_fila()}\n\n"
        "Cliques e comissões ficam no painel de afiliados do Mercado Livre."
    )
    await update.effective_message.reply_text(texto)


# ------------------------------------------------------- receber nova oferta

@so_admin
async def receber_oferta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    texto = msg.caption or msg.text or ""
    entidades = msg.caption_entities or msg.entities or []
    links_escondidos = [e.url for e in entidades if e.type == MessageEntityType.TEXT_LINK and e.url]

    try:
        dados = oferta.interpretar(texto, links_escondidos)
    except oferta.OfertaInvalida as e:
        await msg.reply_text(f"⚠️ {e}\n\nMande /ajuda para ver o modelo.")
        return

    foto = msg.photo[-1].file_id if msg.photo else None
    corpo = oferta.montar(dados, RODAPE)
    oid = db.criar(foto, dados, corpo)

    avisos = list(dados.get("avisos", []))
    if db.ja_postado(dados["link"], agora() - timedelta(days=DIAS_DUPLICADO), ignorar_id=oid):
        avisos.append(f"Esse link já foi postado nos últimos {DIAS_DUPLICADO} dias.")

    try:
        await enviar(context.bot, msg.chat_id, foto, corpo, dados["link"], reply_markup=teclado_previa(oid))
    except TelegramError as e:
        db.set_status(oid, "erro", str(e))
        await msg.reply_text(f"⚠️ Não consegui montar a prévia: {e}")
        return

    status = f"Prévia #{oid} acima 👆  Na fila agora: {db.contar_fila()}"
    if avisos:
        status = "\n".join(f"⚠️ {a}" for a in avisos) + "\n\n" + status
    await msg.reply_text(status)


async def botoes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.data == "noop":
        await q.answer()
        return
    if not eh_admin(update):
        await q.answer("Sem permissão.", show_alert=True)
        return

    acao, _, sid = (q.data or "").partition(":")
    item = db.get(int(sid)) if sid.isdigit() else None
    if not item:
        await q.answer("Oferta não encontrada.")
        return
    if item["status"] not in ("rascunho", "fila"):
        await q.answer(f"Essa oferta já está como: {item['status']}.", show_alert=True)
        return

    oid = item["id"]
    if acao == "agora":
        ok, erro = await publicar(context.bot, item)
        if ok:
            rotulo = "✅ Publicada" + (" (com falha em algum canal)" if erro else "")
            await q.answer("Publicada no canal ✅")
        else:
            rotulo = "❌ Falhou, veja a mensagem abaixo"
            await q.answer("Não consegui postar.", show_alert=True)
            await q.message.reply_text(
                f"❌ Erro ao postar #{oid}: {erro}\n\n"
                "Confira se o bot é administrador do canal com permissão de postar."
            )
    elif acao == "fila":
        db.enfileirar(oid)
        rotulo = f"🕒 Na fila (posição {db.posicao(oid)})"
        await q.answer("Adicionada à fila")
    elif acao == "topo":
        db.enfileirar(oid, topo=True)
        rotulo = "⏫ Próxima da fila"
        await q.answer("Ela sai no próximo disparo")
    elif acao == "descartar":
        db.set_status(oid, "descartada")
        rotulo = "🗑️ Descartada"
        await q.answer("Descartada")
    else:
        await q.answer()
        return

    try:
        await q.edit_message_reply_markup(
            InlineKeyboardMarkup([[InlineKeyboardButton(rotulo, callback_data="noop")]])
        )
    except TelegramError:
        pass


# ---------------------------------------------------------- disparo automático

async def disparo(context: ContextTypes.DEFAULT_TYPE):
    if cfg("pausado") == "1":
        return
    momento = agora()
    if not dentro_da_janela(momento.hour, cfg_int("inicio"), cfg_int("fim")):
        return
    ult = db.ultimo_post()
    if ult and momento - ult < timedelta(minutes=cfg_int("intervalo")):
        return
    item = db.proximo()
    if not item:
        return

    ok, erro = await publicar(context.bot, item)
    if not ok:
        await avisar_admins(context.bot, f"❌ Não consegui postar a oferta {resumo(item)}\n{erro}")
    elif db.contar_fila() == 0:
        await avisar_admins(context.bot, "📭 A fila acabou. Mande mais ofertas pra manter o canal ativo.")


async def erro_geral(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Erro tratando update", exc_info=context.error)


async def ao_iniciar(app: Application):
    await app.bot.set_my_commands(
        [
            BotCommand("fila", "Ver a fila de ofertas"),
            BotCommand("config", "Ver configurações"),
            BotCommand("stats", "Ofertas postadas"),
            BotCommand("pausar", "Pausar o disparo"),
            BotCommand("retomar", "Voltar o disparo"),
            BotCommand("intervalo", "Minutos entre posts"),
            BotCommand("horario", "Janela de postagem"),
            BotCommand("tiktok", "Vídeo pro TikTok: /tiktok 12"),
            BotCommand("ajuda", "Como usar"),
            BotCommand("meuid", "Seu ID do Telegram"),
        ]
    )
    if not ADMIN_IDS:
        log.warning("ADMIN_IDS vazio: mande /meuid pro bot e coloque o número na variável ADMIN_IDS.")
    if not CANAIS:
        log.warning("CHANNEL_ID vazio: o bot não tem onde postar.")
    log.info("Bot no ar. Canais: %s", CANAIS)


def main():
    if not BOT_TOKEN:
        raise SystemExit("Defina a variável BOT_TOKEN (o token que o @BotFather te deu).")
    db.init()

    app = Application.builder().token(BOT_TOKEN).post_init(ao_iniciar).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("meuid", cmd_meuid))
    app.add_handler(CommandHandler(["ajuda", "help"], cmd_ajuda))
    app.add_handler(CommandHandler("fila", cmd_fila))
    app.add_handler(CommandHandler("remover", cmd_remover))
    app.add_handler(CommandHandler("topo", cmd_topo))
    app.add_handler(CommandHandler("limpar", cmd_limpar))
    app.add_handler(CommandHandler("pausar", cmd_pausar))
    app.add_handler(CommandHandler("retomar", cmd_retomar))
    app.add_handler(CommandHandler("intervalo", cmd_intervalo))
    app.add_handler(CommandHandler("horario", cmd_horario))
    app.add_handler(CommandHandler("config", cmd_config))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("instagram", cmd_instagram))
    app.add_handler(CommandHandler("story", cmd_story))
    app.add_handler(CommandHandler("reels", cmd_reels))
    app.add_handler(CommandHandler("reelsteste", cmd_reelsteste))
    app.add_handler(CommandHandler("tiktok", cmd_tiktok))
    app.add_handler(CallbackQueryHandler(botoes))
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.PHOTO | (filters.TEXT & ~filters.COMMAND)),
            receber_oferta,
        )
    )
    app.add_error_handler(erro_geral)

    app.job_queue.run_repeating(disparo, interval=60, first=15)
    app.job_queue.run_repeating(manutencao, interval=6 * 3600, first=60)
    app.job_queue.run_daily(reels_diario, time=dtime(hour=int(os.environ.get("REELS_HORA") or 20), tzinfo=TZ))
    instagram.iniciar_servidor()
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
