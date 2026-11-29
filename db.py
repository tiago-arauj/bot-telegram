"""Fila de ofertas e configurações, guardadas num arquivo SQLite."""
import json
import os
import sqlite3
from datetime import datetime, timezone

DB_PATH = os.environ.get("DB_PATH", "data/ofertas.db")
_con = None


def _utc(dt=None):
    return (dt or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()


def con():
    global _con
    if _con is None:
        pasta = os.path.dirname(DB_PATH)
        if pasta:
            os.makedirs(pasta, exist_ok=True)
        _con = sqlite3.connect(DB_PATH, check_same_thread=False)
        _con.row_factory = sqlite3.Row
    return _con


def init():
    c = con()
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS ofertas (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            criada_em   TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'rascunho',
            prioridade  INTEGER NOT NULL DEFAULT 0,
            foto        TEXT,
            link        TEXT NOT NULL,
            titulo      TEXT,
            dados       TEXT NOT NULL,
            html        TEXT NOT NULL,
            postada_em  TEXT,
            erro        TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_ofertas_fila ON ofertas(status, prioridade, id);
        CREATE INDEX IF NOT EXISTS ix_ofertas_link ON ofertas(link, status);
        CREATE TABLE IF NOT EXISTS config (
            chave TEXT PRIMARY KEY,
            valor TEXT NOT NULL
        );
        """
    )
    c.commit()


def _linha(row):
    if row is None:
        return None
    d = dict(row)
    d["dados"] = json.loads(d["dados"])
    return d


def criar(foto, dados, html):
    c = con()
    cur = c.execute(
        "INSERT INTO ofertas (criada_em, foto, link, titulo, dados, html) VALUES (?,?,?,?,?,?)",
        (_utc(), foto, dados["link"], dados.get("titulo"), json.dumps(dados, ensure_ascii=False), html),
    )
    c.commit()
    return cur.lastrowid


def get(oid):
    return _linha(con().execute("SELECT * FROM ofertas WHERE id=?", (oid,)).fetchone())


def set_status(oid, status, erro=None):
    c = con()
    c.execute("UPDATE ofertas SET status=?, erro=? WHERE id=?", (status, erro, oid))
    c.commit()


def enfileirar(oid, topo=False):
    c = con()
    prioridade = 0
    if topo:
        atual = c.execute("SELECT COALESCE(MAX(prioridade),0) FROM ofertas WHERE status='fila'").fetchone()[0]
        prioridade = atual + 1
    c.execute("UPDATE ofertas SET status='fila', prioridade=?, erro=NULL WHERE id=?", (prioridade, oid))
    c.commit()


def posicao(oid):
    item = get(oid)
    if not item or item["status"] != "fila":
        return None
    antes = con().execute(
        "SELECT COUNT(*) FROM ofertas WHERE status='fila' AND (prioridade>? OR (prioridade=? AND id<?))",
        (item["prioridade"], item["prioridade"], oid),
    ).fetchone()[0]
    return antes + 1


def proximo():
    return _linha(
        con().execute(
            "SELECT * FROM ofertas WHERE status='fila' ORDER BY prioridade DESC, id ASC LIMIT 1"
        ).fetchone()
    )


def listar_fila(limite=15):
    rows = con().execute(
        "SELECT * FROM ofertas WHERE status='fila' ORDER BY prioridade DESC, id ASC LIMIT ?", (limite,)
    ).fetchall()
    return [_linha(r) for r in rows]


def contar_fila():
    return con().execute("SELECT COUNT(*) FROM ofertas WHERE status='fila'").fetchone()[0]


def descartar_fila():
    c = con()
    n = c.execute("UPDATE ofertas SET status='descartada' WHERE status='fila'").rowcount
    c.commit()
    return n


def marcar_postada(oid, quando=None):
    c = con()
    c.execute("UPDATE ofertas SET status='postada', postada_em=?, erro=NULL WHERE id=?", (_utc(quando), oid))
    c.commit()


def ultimo_post():
    v = con().execute("SELECT MAX(postada_em) FROM ofertas WHERE status='postada'").fetchone()[0]
    return datetime.fromisoformat(v) if v else None


def ja_postado(link, desde, ignorar_id=None):
    row = con().execute(
        "SELECT 1 FROM ofertas WHERE status='postada' AND link=? AND postada_em>=? AND id<>? LIMIT 1",
        (link, _utc(desde), ignorar_id or -1),
    ).fetchone()
    return row is not None


def contar_postadas(desde=None):
    if desde is None:
        return con().execute("SELECT COUNT(*) FROM ofertas WHERE status='postada'").fetchone()[0]
    return con().execute(
        "SELECT COUNT(*) FROM ofertas WHERE status='postada' AND postada_em>=?", (_utc(desde),)
    ).fetchone()[0]


def get_cfg(chave, padrao=None):
    row = con().execute("SELECT valor FROM config WHERE chave=?", (chave,)).fetchone()
    return row[0] if row else padrao


def set_cfg(chave, valor):
    c = con()
    c.execute(
        "INSERT INTO config (chave, valor) VALUES (?,?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
        (chave, str(valor)),
    )
    c.commit()
