# -*- coding: utf-8 -*-
"""
Worker de Envio em Gotejamento, Carimbo Automático no CRM e Leitura IMAP
da Prospecção por E-mail Inteligente (Sniper B2B).

Compatível com execução local no PC (com retomada pós-hibernação/reinício)
e execução contínua 24h na VPS.
"""

import email
import html
import imaplib
import json
import os
import random
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from email.header import decode_header
from email.utils import parseaddr

from servicos.notificacoes import (
    enviar_email_prospeccao_texto,
    enviar_telegram_alerta_prospeccao,
)
from servicos.prospeccao_email_ia import (
    classificar_resposta_email,
    limpar_email,
    montar_resumo_pncp_1_pagina,
)

_WORKER_LOCK = threading.Lock()
_WORKER_THREAD = None
_PROXIMO_ENVIO_TS = 0.0
_ULTIMO_STATUS = {
    "thread_viva": False,
    "ultimo_evento": "Aguardando ativação",
    "atualizado_em": "",
}


# =============================================================================
# 1. CONEXÃO SQLITE E LEITURA DE CONFIGURAÇÕES
# =============================================================================

def _obter_db_path(root_path=None):
    if root_path:
        return os.path.join(root_path, "instance", "database.db")
    base = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return os.path.join(base, "instance", "database.db")


def _conectar_db(root_path=None):
    conn = sqlite3.connect(_obter_db_path(root_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def obter_config_prospeccao_email(conn):
    row = conn.execute("SELECT * FROM prospeccao_email_config WHERE id = 1").fetchone()
    if row:
        return dict(row)
    conn.execute(
        "INSERT OR IGNORE INTO prospeccao_email_config (id, ativo, imap_ativo, teto_diario) VALUES (1, 0, 0, 15)"
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM prospeccao_email_config WHERE id = 1").fetchone())


def obter_config_notificacoes(conn):
    row = conn.execute("SELECT * FROM config_notificacoes WHERE id = 1").fetchone()
    return dict(row) if row else {}


def resolver_credenciais_imap(cfg_email, cfg_notif):
    """
    Reaproveita automaticamente o e-mail e Senha de App já cadastrados em
    config_notificacoes quando os campos IMAP próprios estiverem vazios.
    """
    imap_user = (cfg_email.get("imap_user") or "").strip() or (cfg_notif.get("smtp_user") or "").strip()
    imap_password = (cfg_email.get("imap_password") or "") or (cfg_notif.get("smtp_password") or "")
    imap_host = (cfg_email.get("imap_host") or "").strip()

    if not imap_host:
        smtp_host = (cfg_notif.get("smtp_host") or "").strip().lower()
        if "gmail" in smtp_host or imap_user.endswith("@gmail.com"):
            imap_host = "imap.gmail.com"
        elif "hostinger" in smtp_host:
            imap_host = "imap.hostinger.com"
        elif smtp_host.startswith("smtp."):
            imap_host = "imap." + smtp_host[5:]
        else:
            imap_host = "imap.gmail.com"

    try:
        imap_port = int(cfg_email.get("imap_port") or 993)
    except (TypeError, ValueError):
        imap_port = 993

    return {
        "imap_host": imap_host,
        "imap_port": imap_port,
        "imap_user": imap_user,
        "imap_password": imap_password,
    }


def _registrar_status(msg):
    _ULTIMO_STATUS["ultimo_evento"] = str(msg)[:220]
    _ULTIMO_STATUS["atualizado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def obter_status_worker():
    return dict(_ULTIMO_STATUS)


# =============================================================================
# 2. UTILITÁRIOS DE HORÁRIO COMERCIAL, DIAS ÚTEIS E CARIMBO NO CARD
# =============================================================================

def _parse_hhmm(valor, padrao_h, padrao_m):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(valor or ""))
    if not m:
        return padrao_h, padrao_m
    h, mn = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mn <= 59:
        return h, mn
    return padrao_h, padrao_m


def esta_em_horario_comercial(cfg_email, agora=None):
    agora = agora or datetime.now()
    # 0=segunda ... 4=sexta (5=sábado, 6=domingo bloqueados)
    if agora.weekday() >= 5:
        return False, "Fora de expediente (fim de semana)"

    h_ini, m_ini = _parse_hhmm(cfg_email.get("horario_inicio"), 8, 30)
    h_fim, m_fim = _parse_hhmm(cfg_email.get("horario_fim"), 17, 30)

    minutos_agora = agora.hour * 60 + agora.minute
    minutos_ini = h_ini * 60 + m_ini
    minutos_fim = h_fim * 60 + m_fim

    if minutos_ini <= minutos_agora <= minutos_fim:
        return True, "Dentro do horário comercial"
    return False, f"Fora do horário comercial ({h_ini:02d}:{m_ini:02d}–{h_fim:02d}:{m_fim:02d})"


def somar_dias_uteis(dt_base, dias_uteis):
    atual = dt_base
    restantes = max(int(dias_uteis or 1), 1)
    while restantes > 0:
        atual += timedelta(days=1)
        if atual.weekday() < 5:
            restantes -= 1
    return atual


def contar_envios_hoje(conn):
    hoje_str = datetime.now().strftime("%Y-%m-%d")
    row = conn.execute(
        """
        SELECT COUNT(*) AS total
        FROM prospeccao_email_mensagens
        WHERE direcao = 'enviado'
          AND toque_num IN (1, 2, 3)
          AND SUBSTR(COALESCE(data_hora, ''), 1, 10) = ?
        """,
        (hoje_str,),
    ).fetchone()
    return int(row["total"] or 0) if row else 0


def _anexar_nota_empresa(conn, empresa_id, linha_nota, nova_temperatura=None, atualizar_ultimo_contato=False, marcar_opt_out=False, marcar_invalido=False):
    """
    Atualiza o card em empresas_es_prospeccao preservando notas anteriores
    e nunca rebaixando quem já está marcado como 'Quente'.
    """
    row = conn.execute(
        "SELECT temperatura, notas_contato FROM empresas_es_prospeccao WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if not row:
        return

    carimbo = datetime.now().strftime("%d/%m/%Y %H:%M")
    nota_formatada = f"[{carimbo}] {linha_nota}".strip()
    notas_atuais = (row["notas_contato"] or "").strip()
    novas_notas = f"{nota_formatada}\n{notas_atuais}" if notas_atuais else nota_formatada

    temp_atual = (row["temperatura"] or "").strip()
    temp_final = temp_atual
    if nova_temperatura:
        if nova_temperatura == "Em contato" and temp_atual == "Quente":
            temp_final = "Quente"
        else:
            temp_final = nova_temperatura

    sets = ["notas_contato = ?", "updated_at = CURRENT_TIMESTAMP"]
    params = [novas_notas]

    if temp_final != temp_atual:
        sets.append("temperatura = ?")
        params.append(temp_final)

    if atualizar_ultimo_contato:
        sets.append("ultimo_contato_em = ?")
        params.append(datetime.now().strftime("%Y-%m-%d"))

    if marcar_opt_out:
        sets.append("opt_out_email = 1")

    if marcar_invalido:
        sets.append("email_invalido = 1")

    params.append(empresa_id)
    conn.execute(f"UPDATE empresas_es_prospeccao SET {', '.join(sets)} WHERE id = ?", params)


# =============================================================================
# 3. ENVIO DE TOQUES (T1, T2, T3) E RESPOSTAS MANUAIS/AUTOMÁTICAS
# =============================================================================

def _obter_references_thread(conn, campanha_id, message_id_root=""):
    rows = conn.execute(
        """
        SELECT message_id
        FROM prospeccao_email_mensagens
        WHERE campanha_id = ? AND TRIM(COALESCE(message_id, '')) != ''
        ORDER BY id ASC
        """,
        (campanha_id,),
    ).fetchall()
    refs = []
    if message_id_root:
        refs.append(message_id_root.strip())
    for r in rows:
        mid = (r["message_id"] or "").strip()
        if mid and mid not in refs:
            refs.append(mid)
    return " ".join(refs), (refs[-1] if refs else "")


def enviar_toque_campanha(conn, campanha_id, forcar_agora=False):
    """
    Executa o envio do próximo toque pendente de uma campanha específica (T1, T2 ou T3),
    registra na thread e aplica o carimbo automático 'Em contato' no card do CRM.
    """
    camp = conn.execute(
        """
        SELECT c.*, e.opt_out_email, e.email_invalido, e.temperatura,
               e.razao_social, e.nome_fantasia
        FROM prospeccao_email_campanha c
        INNER JOIN empresas_es_prospeccao e ON e.id = c.empresa_id
        WHERE c.id = ?
        """,
        (campanha_id,),
    ).fetchone()
    if not camp:
        return {"ok": False, "erro": "Campanha não encontrada."}

    camp = dict(camp)
    if camp.get("opt_out_email") or camp.get("email_invalido") or camp.get("temperatura") == "Descartado":
        conn.execute(
            "UPDATE prospeccao_email_campanha SET status = 'descartado', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (campanha_id,),
        )
        conn.commit()
        return {"ok": False, "erro": "Empresa marcada como opt-out, e-mail inválido ou descartada."}

    status = camp.get("status") or ""
    if status == "aprovado":
        toque = 1
        assunto = (camp.get("assunto_t1") or "").strip()
        corpo = (camp.get("corpo_t1") or "").strip()
    elif status == "enviado_t1":
        toque = 2
        assunto_base = (camp.get("assunto_t1") or "").strip()
        assunto = assunto_base if assunto_base.lower().startswith("re:") else f"Re: {assunto_base}"
        corpo = (camp.get("corpo_t2") or "").strip()
    elif status == "enviado_t2":
        toque = 3
        assunto_base = (camp.get("assunto_t1") or "").strip()
        assunto = assunto_base if assunto_base.lower().startswith("re:") else f"Re: {assunto_base}"
        corpo = (camp.get("corpo_t3") or "").strip()
    else:
        return {"ok": False, "erro": f"Status atual '{status}' não possui toque pendente."}

    if not assunto or not corpo:
        return {"ok": False, "erro": f"Assunto ou corpo do Toque {toque} está vazio."}

    cfg_email = obter_config_prospeccao_email(conn)
    cfg_notif = obter_config_notificacoes(conn)

    references, in_reply_to = ("", "")
    if toque > 1:
        references, in_reply_to = _obter_references_thread(conn, campanha_id, camp.get("message_id_root") or "")

    res = enviar_email_prospeccao_texto(
        config_smtp=cfg_notif,
        destinatario=camp["email_destino"],
        assunto=assunto,
        corpo_texto=corpo,
        nome_remetente=cfg_email.get("nome_remetente") or "Palmeira Licita",
        in_reply_to=in_reply_to,
        references=references,
    )

    agora = datetime.now()
    agora_str = agora.strftime("%Y-%m-%d %H:%M:%S")

    if not res.get("ok"):
        erro_msg = res.get("erro") or "Falha desconhecida no envio SMTP"
        conn.execute(
            "UPDATE prospeccao_email_campanha SET ultimo_erro = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (erro_msg[:400], campanha_id),
        )
        conn.commit()
        return {"ok": False, "erro": erro_msg}

    # Grava a mensagem enviada na tabela de thread
    msg_id = res.get("message_id") or ""
    conn.execute(
        """
        INSERT OR IGNORE INTO prospeccao_email_mensagens (
            campanha_id, empresa_id, direcao, toque_num,
            remetente, destinatario, message_id, in_reply_to,
            assunto, corpo, lida, data_hora
        )
        VALUES (?, ?, 'enviado', ?, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            campanha_id,
            camp["empresa_id"],
            toque,
            res.get("remetente") or "",
            camp["email_destino"],
            msg_id,
            in_reply_to,
            assunto,
            corpo,
            agora_str,
        ),
    )

    # Atualiza status, checkpoint e próximo follow-up em dias úteis
    if toque == 1:
        prox_dt = somar_dias_uteis(agora, cfg_email.get("dias_follow_t2") or 4)
        conn.execute(
            """
            UPDATE prospeccao_email_campanha
            SET status = 'enviado_t1',
                toque_atual = 1,
                message_id_root = ?,
                enviado_t1_em = ?,
                proximo_envio_em = ?,
                ultimo_erro = '',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (msg_id, agora_str, prox_dt.strftime("%Y-%m-%d %H:%M:%S"), campanha_id),
        )
    elif toque == 2:
        dias_diff = max(
            int(cfg_email.get("dias_follow_t3") or 9) - int(cfg_email.get("dias_follow_t2") or 4),
            3,
        )
        prox_dt = somar_dias_uteis(agora, dias_diff)
        conn.execute(
            """
            UPDATE prospeccao_email_campanha
            SET status = 'enviado_t2',
                toque_atual = 2,
                enviado_t2_em = ?,
                proximo_envio_em = ?,
                ultimo_erro = '',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (agora_str, prox_dt.strftime("%Y-%m-%d %H:%M:%S"), campanha_id),
        )
    else:
        conn.execute(
            """
            UPDATE prospeccao_email_campanha
            SET status = 'enviado_t3',
                toque_atual = 3,
                enviado_t3_em = ?,
                proximo_envio_em = NULL,
                ultimo_erro = '',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (agora_str, campanha_id),
        )

    # Carimbo automático no card da empresa (Em contato + ultimo_contato_em + notas_contato)
    _anexar_nota_empresa(
        conn,
        empresa_id=camp["empresa_id"],
        linha_nota=f"E-mail enviado (Toque {toque}) para {camp['email_destino']} — Assunto: {assunto}",
        nova_temperatura="Em contato",
        atualizar_ultimo_contato=True,
    )

    conn.execute(
        "UPDATE prospeccao_email_config SET ultimo_envio_em = ?, updated_at = CURRENT_TIMESTAMP WHERE id = 1",
        (agora_str,),
    )
    conn.commit()
    return {"ok": True, "toque": toque, "message_id": msg_id, "destino": camp["email_destino"]}


def enviar_resposta_na_thread(conn, campanha_id, corpo_texto, destinatario_override="", mensagem_origem_id=None):
    """Envia uma resposta manual ou automática na mesma conversa da campanha."""
    camp = conn.execute("SELECT * FROM prospeccao_email_campanha WHERE id = ?", (campanha_id,)).fetchone()
    if not camp:
        return {"ok": False, "erro": "Campanha não encontrada."}
    camp = dict(camp)

    destino = limpar_email(destinatario_override) or camp["email_destino"]
    assunto_base = (camp.get("assunto_t1") or "Compras públicas no ES").strip()
    assunto = assunto_base if assunto_base.lower().startswith("re:") else f"Re: {assunto_base}"

    cfg_email = obter_config_prospeccao_email(conn)
    cfg_notif = obter_config_notificacoes(conn)
    references, in_reply_to = _obter_references_thread(conn, campanha_id, camp.get("message_id_root") or "")

    res = enviar_email_prospeccao_texto(
        config_smtp=cfg_notif,
        destinatario=destino,
        assunto=assunto,
        corpo_texto=corpo_texto,
        nome_remetente=cfg_email.get("nome_remetente") or "Palmeira Licita",
        in_reply_to=in_reply_to,
        references=references,
    )
    if not res.get("ok"):
        return res

    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT OR IGNORE INTO prospeccao_email_mensagens (
            campanha_id, empresa_id, direcao, toque_num,
            remetente, destinatario, message_id, in_reply_to,
            assunto, corpo, lida, data_hora
        )
        VALUES (?, ?, 'enviado', 99, ?, ?, ?, ?, ?, ?, 1, ?)
        """,
        (
            campanha_id,
            camp["empresa_id"],
            res.get("remetente") or "",
            destino,
            res.get("message_id") or "",
            in_reply_to,
            assunto,
            corpo_texto.strip(),
            agora_str,
        ),
    )

    if mensagem_origem_id:
        conn.execute(
            "UPDATE prospeccao_email_mensagens SET lida = 1, respondida_em = ? WHERE id = ?",
            (agora_str, mensagem_origem_id),
        )

    _anexar_nota_empresa(
        conn,
        empresa_id=camp["empresa_id"],
        linha_nota=f"Resposta por e-mail enviada para {destino} — Assunto: {assunto}",
        nova_temperatura="Em contato",
        atualizar_ultimo_contato=True,
    )
    conn.commit()
    return {"ok": True, "message_id": res.get("message_id") or "", "destino": destino}


def processar_proximo_envio_fila(conn):
    """
    Verifica horário comercial, teto diário e seleciona 1 envio pendente
    (priorizando follow-ups vencidos e depois Toques 1 aprovados).
    """
    cfg_email = obter_config_prospeccao_email(conn)
    if not cfg_email.get("ativo"):
        return {"enviado": False, "motivo": "Worker pausado"}

    ok_hora, motivo_hora = esta_em_horario_comercial(cfg_email)
    if not ok_hora:
        return {"enviado": False, "motivo": motivo_hora}

    teto = max(int(cfg_email.get("teto_diario") or 15), 1)
    enviados_hoje = contar_envios_hoje(conn)
    if enviados_hoje >= teto:
        return {"enviado": False, "motivo": f"Teto diário atingido ({enviados_hoje}/{teto})"}

    # Garante intervalo mínimo mesmo após reinício do servidor
    ultimo_envio_str = (cfg_email.get("ultimo_envio_em") or "").strip()
    min_min = max(int(cfg_email.get("intervalo_min_minutos") or 4), 1)
    if ultimo_envio_str:
        try:
            ult_dt = datetime.strptime(ultimo_envio_str[:19], "%Y-%m-%d %H:%M:%S")
            if (datetime.now() - ult_dt).total_seconds() < min_min * 60:
                return {"enviado": False, "motivo": "Aguardando intervalo humano entre envios"}
        except Exception:
            pass

    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    alvo = conn.execute(
        """
        SELECT c.id
        FROM prospeccao_email_campanha c
        INNER JOIN empresas_es_prospeccao e ON e.id = c.empresa_id
        WHERE COALESCE(e.opt_out_email, 0) = 0
          AND COALESCE(e.email_invalido, 0) = 0
          AND COALESCE(e.temperatura, '') != 'Descartado'
          AND (
                c.status = 'aprovado'
             OR (c.status IN ('enviado_t1', 'enviado_t2') AND c.proximo_envio_em IS NOT NULL AND c.proximo_envio_em <= ?)
          )
        ORDER BY
            CASE WHEN c.status IN ('enviado_t1', 'enviado_t2') THEN 0 ELSE 1 END ASC,
            COALESCE(c.proximo_envio_em, c.created_at) ASC
        LIMIT 1
        """,
        (agora_str,),
    ).fetchone()

    if not alvo:
        return {"enviado": False, "motivo": "Nenhum e-mail pendente na fila"}

    res = enviar_toque_campanha(conn, alvo["id"])
    if res.get("ok"):
        _registrar_status(f"Enviado Toque {res['toque']} para {res['destino']}")
        return {"enviado": True, **res}

    _registrar_status(f"Falha no envio: {res.get('erro')}")
    return {"enviado": False, "motivo": res.get("erro")}


# =============================================================================
# 4. LEITURA IMAP DE RESPOSTAS, CLASSIFICAÇÃO E AUTOMAÇÕES
# =============================================================================

def _decodificar_cabecalho(valor):
    if not valor:
        return ""
    partes = []
    for trecho, enc in decode_header(str(valor)):
        if isinstance(trecho, bytes):
            partes.append(trecho.decode(enc or "utf-8", errors="replace"))
        else:
            partes.append(str(trecho))
    return "".join(partes).strip()


def _extrair_corpo_texto_email(msg):
    """Extrai o texto puro principal de um email.message.Message (com fallback HTML)."""
    texto_plain = []
    texto_html = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decodificado = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                texto_plain.append(decodificado)
            elif ctype == "text/html":
                texto_html.append(decodificado)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decodificado = payload.decode(charset, errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                texto_html.append(decodificado)
            else:
                texto_plain.append(decodificado)

    if texto_plain:
        return "\n".join(texto_plain).strip()
    if texto_html:
        bruto = "\n".join(texto_html)
        limpo = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", bruto, flags=re.IGNORECASE | re.DOTALL)
        limpo = re.sub(r"<br\s*/?>", "\n", limpo, flags=re.IGNORECASE)
        limpo = re.sub(r"</p>", "\n", limpo, flags=re.IGNORECASE)
        limpo = re.sub(r"<[^>]+>", " ", limpo)
        return html.unescape(re.sub(r"[ \t]+", " ", limpo)).strip()
    return ""


def _vincular_email_a_campanha(conn, remetente_email, in_reply_to, references, corpo):
    """Tenta localizar a campanha correspondente por thread, remetente ou e-mail citado em bounce."""
    # 1. Por In-Reply-To / References
    ids_ref = re.findall(r"<[^>]+>", f"{in_reply_to or ''} {references or ''}")
    for mid in ids_ref:
        row = conn.execute(
            "SELECT campanha_id FROM prospeccao_email_mensagens WHERE message_id = ? LIMIT 1",
            (mid,),
        ).fetchone()
        if row:
            return conn.execute(
                "SELECT * FROM prospeccao_email_campanha WHERE id = ?",
                (row["campanha_id"],),
            ).fetchone()
        row2 = conn.execute(
            "SELECT * FROM prospeccao_email_campanha WHERE message_id_root = ? LIMIT 1",
            (mid,),
        ).fetchone()
        if row2:
            return row2

    # 2. Por remetente direto
    rem_limpo = limpar_email(remetente_email)
    if rem_limpo:
        row3 = conn.execute(
            """
            SELECT * FROM prospeccao_email_campanha
            WHERE LOWER(email_destino) = ?
              AND status IN ('enviado_t1', 'enviado_t2', 'enviado_t3', 'respondido')
            ORDER BY id DESC
            LIMIT 1
            """,
            (rem_limpo,),
        ).fetchone()
        if row3:
            return row3

    # 3. Se for bounce (Mailer-Daemon / Postmaster), busca no corpo qual email_destino falhou
    if any(k in (remetente_email or "").lower() for k in ("mailer-daemon", "postmaster", "mail-daemon")):
        emails_no_corpo = {limpar_email(e) for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", corpo or "")}
        emails_no_corpo.discard("")
        for em in emails_no_corpo:
            row4 = conn.execute(
                """
                SELECT * FROM prospeccao_email_campanha
                WHERE LOWER(email_destino) = ?
                  AND status IN ('enviado_t1', 'enviado_t2', 'enviado_t3')
                ORDER BY id DESC
                LIMIT 1
                """,
                (em,),
            ).fetchone()
            if row4:
                return row4

    return None


def checar_respostas_imap(conn, dias_retroativos=7):
    """
    Lê a caixa de entrada via IMAP, identifica respostas das campanhas ativas,
    classifica via Gemini, cancela follow-ups e dispara alertas/automações.
    """
    cfg_email = obter_config_prospeccao_email(conn)
    cfg_notif = obter_config_notificacoes(conn)
    creds = resolver_credenciais_imap(cfg_email, cfg_notif)

    if not creds["imap_user"] or not creds["imap_password"]:
        return {"ok": False, "novas": 0, "erro": "Credenciais IMAP/SMTP não configuradas."}

    meu_email = creds["imap_user"].lower()
    novas = 0
    detalhes = []
    mail = None

    try:
        mail = imaplib.IMAP4_SSL(creds["imap_host"], creds["imap_port"], timeout=20)
        mail.login(creds["imap_user"], creds["imap_password"])
        mail.select("INBOX")

        data_corte = (datetime.now() - timedelta(days=max(int(dias_retroativos or 7), 1))).strftime("%d-%b-%Y")
        status_busca, dados_ids = mail.search(None, f'(SINCE "{data_corte}")')
        if status_busca != "OK":
            return {"ok": False, "novas": 0, "erro": "Falha ao listar mensagens na INBOX."}

        ids = (dados_ids[0] or b"").split()
        # Avalia os mais recentes primeiro (limite seguro de 120 mensagens por ciclo)
        for uid_bytes in reversed(ids[-120:]):
            st_fetch, msg_data = mail.fetch(uid_bytes, "(BODY.PEEK[])")
            if st_fetch != "OK" or not msg_data or not msg_data[0]:
                continue
            raw_bytes = msg_data[0][1]
            if not isinstance(raw_bytes, (bytes, bytearray)):
                continue

            msg = email.message_from_bytes(raw_bytes)
            msg_id = (msg.get("Message-ID") or "").strip()
            if not msg_id:
                msg_id = f"<imap-{uid_bytes.decode(errors='ignore')}-{int(time.time())}@local>"

            # Evita reprocessar e-mails já gravados
            ja_existe = conn.execute(
                "SELECT id FROM prospeccao_email_mensagens WHERE message_id = ?",
                (msg_id,),
            ).fetchone()
            if ja_existe:
                continue

            _, remetente_addr = parseaddr(msg.get("From") or "")
            remetente_addr = (remetente_addr or "").strip().lower()
            if not remetente_addr or remetente_addr == meu_email:
                continue

            in_reply_to = (msg.get("In-Reply-To") or "").strip()
            references = (msg.get("References") or "").strip()
            assunto = _decodificar_cabecalho(msg.get("Subject") or "")
            corpo = _extrair_corpo_texto_email(msg)

            camp_row = _vincular_email_a_campanha(conn, remetente_addr, in_reply_to, references, corpo)
            if not camp_row:
                continue

            camp = dict(camp_row)
            emp_row = conn.execute(
                "SELECT * FROM empresas_es_prospeccao WHERE id = ?",
                (camp["empresa_id"],),
            ).fetchone()
            emp = dict(emp_row) if emp_row else {}

            try:
                dados_pncp = json.loads(camp.get("dados_pncp_json") or "{}")
            except Exception:
                dados_pncp = {}

            nome_remetente = cfg_email.get("nome_remetente") or "Palmeira Licita"
            cls = classificar_resposta_email(
                corpo_resposta=corpo,
                remetente=remetente_addr,
                assunto=assunto,
                empresa_dict=emp,
                dados_pncp=dados_pncp,
                nome_remetente=nome_remetente,
            )
            categoria = cls["classificacao"]
            rascunho = cls.get("rascunho_resposta") or ""

            # Para Interesse, gera automaticamente o Resumo Real de 1 Página do PNCP como rascunho
            if categoria == "Interesse":
                rascunho = montar_resumo_pncp_1_pagina(
                    nome_socio=camp.get("nome_socio") or "",
                    nome_empresa=emp.get("nome_fantasia") or emp.get("razao_social") or "sua empresa",
                    produto_real=camp.get("segmento_real") or "seu segmento",
                    dados_pncp=dados_pncp,
                    nome_remetente=nome_remetente,
                )

            agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO prospeccao_email_mensagens (
                    campanha_id, empresa_id, direcao, toque_num,
                    remetente, destinatario, message_id, in_reply_to,
                    assunto, corpo, classificacao_ia, justificativa_ia,
                    rascunho_resposta_ia, novo_contato_extraido, lida, data_hora
                )
                VALUES (?, ?, 'recebido', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    camp["id"],
                    camp["empresa_id"],
                    remetente_addr,
                    meu_email,
                    msg_id,
                    in_reply_to,
                    assunto,
                    corpo[:6000],
                    categoria,
                    cls.get("justificativa") or "",
                    rascunho,
                    cls.get("novo_contato_email") or "",
                    agora_str,
                ),
            )
            msg_db_id = cur.lastrowid

            # Ações automáticas conforme a classificação + cancelamento de follow-ups
            trecho_curto = re.sub(r"\s+", " ", corpo)[:180]
            nome_emp = emp.get("nome_fantasia") or emp.get("razao_social") or camp["cnpj"]
            tel_emp = emp.get("telefone_complementar") or emp.get("telefone_receita") or "sem telefone"

            if categoria == "Interesse":
                conn.execute(
                    "UPDATE prospeccao_email_campanha SET status = 'respondido', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (camp["id"],),
                )
                _anexar_nota_empresa(
                    conn,
                    camp["empresa_id"],
                    f"Resposta recebida (INTERESSE) de {remetente_addr}: \"{trecho_curto}\"",
                    nova_temperatura="Quente",
                    atualizar_ultimo_contato=True,
                )
                enviar_telegram_alerta_prospeccao(
                    cfg_notif,
                    f"Lead QUENTE respondeu e-mail — {nome_emp}",
                    [
                        f"CNPJ: {camp['cnpj']} | Tel/Whats: {tel_emp}",
                        f"De: {remetente_addr}",
                        f"Trecho: {trecho_curto}",
                    ],
                )
                if cfg_email.get("auto_enviar_resumo_interesse") and rascunho:
                    enviar_resposta_na_thread(conn, camp["id"], rascunho, mensagem_origem_id=msg_db_id)

            elif categoria == "Duvida":
                conn.execute(
                    "UPDATE prospeccao_email_campanha SET status = 'respondido', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (camp["id"],),
                )
                _anexar_nota_empresa(
                    conn,
                    camp["empresa_id"],
                    f"Resposta recebida (DÚVIDA) de {remetente_addr}: \"{trecho_curto}\"",
                    atualizar_ultimo_contato=True,
                )
                enviar_telegram_alerta_prospeccao(
                    cfg_notif,
                    f"Dúvida recebida por e-mail — {nome_emp}",
                    [f"De: {remetente_addr}", f"Trecho: {trecho_curto}"],
                )
                if cfg_email.get("auto_responder_duvidas") and rascunho:
                    enviar_resposta_na_thread(conn, camp["id"], rascunho, mensagem_origem_id=msg_db_id)

            elif categoria == "Indicacao":
                conn.execute(
                    "UPDATE prospeccao_email_campanha SET status = 'respondido', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (camp["id"],),
                )
                novo_em = cls.get("novo_contato_email") or ""
                if novo_em:
                    conn.execute(
                        "UPDATE empresas_es_prospeccao SET email_complementar = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (novo_em, camp["empresa_id"]),
                    )
                _anexar_nota_empresa(
                    conn,
                    camp["empresa_id"],
                    f"Resposta recebida (INDICAÇÃO) de {remetente_addr} -> Novo contato: {novo_em or 'ver mensagem'}",
                    atualizar_ultimo_contato=True,
                )
                enviar_telegram_alerta_prospeccao(
                    cfg_notif,
                    f"Indicação de contato — {nome_emp}",
                    [f"Novo contato: {novo_em or '(ver Inbox)'}", f"Trecho: {trecho_curto}"],
                )

            elif categoria == "OptOut":
                conn.execute(
                    "UPDATE prospeccao_email_campanha SET status = 'opt_out', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (camp["id"],),
                )
                _anexar_nota_empresa(
                    conn,
                    camp["empresa_id"],
                    f"[OPT-OUT] Solicitou descadastro por e-mail ({remetente_addr}). Cadência encerrada.",
                    nova_temperatura="Descartado",
                    marcar_opt_out=True,
                )

            elif categoria == "Bounce":
                conn.execute(
                    "UPDATE prospeccao_email_campanha SET status = 'bounce', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (camp["id"],),
                )
                _anexar_nota_empresa(
                    conn,
                    camp["empresa_id"],
                    f"[BOUNCE] E-mail {camp['email_destino']} retornou com erro de entrega. Tentar contato por telefone/WhatsApp ({tel_emp}).",
                    marcar_invalido=True,
                )

            else:
                conn.execute(
                    "UPDATE prospeccao_email_campanha SET status = 'respondido', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (camp["id"],),
                )
                _anexar_nota_empresa(
                    conn,
                    camp["empresa_id"],
                    f"Resposta recebida ({categoria}) de {remetente_addr}: \"{trecho_curto}\"",
                    atualizar_ultimo_contato=True,
                )

            conn.commit()
            novas += 1
            detalhes.append(f"{nome_emp} [{categoria}]")

        conn.execute(
            "UPDATE prospeccao_email_config SET ultima_checagem_imap = ?, updated_at = CURRENT_TIMESTAMP WHERE id = 1",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),),
        )
        conn.commit()
        if novas > 0:
            _registrar_status(f"IMAP: {novas} nova(s) resposta(s) processada(s)")
        return {"ok": True, "novas": novas, "detalhes": detalhes, "erro": None}
    except imaplib.IMAP4.error as exc:
        return {"ok": False, "novas": novas, "erro": f"Erro de autenticação/IMAP: {exc}"}
    except Exception as exc:
        return {"ok": False, "novas": novas, "erro": f"Erro ao consultar IMAP: {exc}"}
    finally:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                pass


# =============================================================================
# 5. LOOP DA THREAD EM SEGUNDO PLANO (DAEMON)
# =============================================================================

def _loop_worker(root_path):
    global _PROXIMO_ENVIO_TS
    _ULTIMO_STATUS["thread_viva"] = True
    _registrar_status("Worker de Prospecção por E-mail iniciado")
    ultima_imap_ts = 0.0

    # Aguarda 8s após boot do Flask para não disputar startup
    time.sleep(8)

    while True:
        try:
            conn = _conectar_db(root_path)
            try:
                cfg = obter_config_prospeccao_email(conn)
                agora_ts = time.time()

                # 1. Envio em gotejamento
                if cfg.get("ativo") and agora_ts >= _PROXIMO_ENVIO_TS:
                    res = processar_proximo_envio_fila(conn)
                    if res.get("enviado"):
                        min_m = max(int(cfg.get("intervalo_min_minutos") or 4), 1)
                        max_m = max(int(cfg.get("intervalo_max_minutos") or 8), min_m)
                        espera_seg = random.randint(min_m * 60, max_m * 60)
                        _PROXIMO_ENVIO_TS = time.time() + espera_seg
                    else:
                        _PROXIMO_ENVIO_TS = time.time() + 60

                # 2. Leitura IMAP a cada 5 minutos
                if cfg.get("imap_ativo") and (agora_ts - ultima_imap_ts) >= 300:
                    ultima_imap_ts = agora_ts
                    res_imap = checar_respostas_imap(conn, dias_retroativos=7)
                    if not res_imap.get("ok") and res_imap.get("erro"):
                        _registrar_status(f"IMAP aviso: {res_imap['erro']}")
            finally:
                conn.close()
        except Exception as exc:
            _registrar_status(f"Erro no loop do worker: {exc}")

        time.sleep(30)


def iniciar_worker_prospeccao_email(app):
    """Inicia a thread daemon única da Prospecção por E-mail."""
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return _WORKER_THREAD
        _WORKER_THREAD = threading.Thread(
            target=_loop_worker,
            args=(app.root_path,),
            name="prospeccao-email-worker",
            daemon=True,
        )
        _WORKER_THREAD.start()
        return _WORKER_THREAD