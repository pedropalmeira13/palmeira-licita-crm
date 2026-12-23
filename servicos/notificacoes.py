import html
import re
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
import requests

_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def dividir_emails(texto_emails):
    """Converte string com e-mails separados por vírgula, ponto e vírgula ou linha em lista limpa."""
    if not texto_emails:
        return []
    partes = re.split(r'[,;\n]+', str(texto_emails))
    limpos, vistos = [], set()
    for p in partes:
        addr = p.strip().lower()
        if addr and _EMAIL_RE.match(addr) and addr not in vistos:
            vistos.add(addr)
            limpos.append(addr)
    return limpos


def _formatar_moeda_brl(valor):
    try:
        num = float(valor or 0.0)
    except (TypeError, ValueError):
        num = 0.0
    s = f"{num:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def _montar_corpo_email(cliente_nome, cliente_empresa, alertas, titulo_cabecalho="Novas Oportunidades no PNCP"):
    rotulo_cliente = f"{cliente_nome} ({cliente_empresa})" if cliente_empresa else cliente_nome
    linhas_texto = [
        f"PALMEIRA LICITA — {titulo_cabecalho}",
        f"Cliente: {rotulo_cliente}",
        f"Total de novidades: {len(alertas)}",
        "-" * 50,
    ]
    cards_html = []

    for idx, a in enumerate(alertas, start=1):
        seg = a.get("segmento_nome") or "Segmento"
        termo = a.get("termo_match") or ""
        orgao = a.get("orgao_entidade") or "Órgão não informado"
        uf = a.get("uf") or ""
        mun = a.get("municipio") or ""
        loc = f"{mun}/{uf}" if (mun and uf) else (uf or mun or "—")
        mod = a.get("modalidade") or "Licitação"
        num = a.get("numero_compra") or ""
        ano = a.get("ano_compra") or ""
        edital = f"{num}/{ano}" if (num and ano) else (num or a.get("numero_controle_pncp") or "—")
        valor_str = _formatar_moeda_brl(a.get("valor_estimado"))
        objeto = (a.get("objeto") or "").strip()
        objeto_curto = objeto[:320] + ("..." if len(objeto) > 320 else "")
        url_pncp = a.get("url_pncp") or "https://pncp.gov.br/app/editais"
        me_epp_tag = " [Indício ME/EPP]" if a.get("indicio_me_epp") else ""

        linhas_texto.append(
            f"{idx}. [{seg} | termo: {termo}]{me_epp_tag}\n"
            f"   Órgão: {orgao} ({loc}) | {mod} nº {edital} | Estimado: {valor_str}\n"
            f"   Objeto: {objeto_curto}\n"
            f"   Link PNCP: {url_pncp}"
        )

        badge_me = (
            '<span style="background:#fef3c7;color:#92400e;padding:2px 7px;border-radius:4px;'
            'font-size:11px;font-weight:700;margin-left:6px;">Indício ME/EPP</span>'
            if a.get("indicio_me_epp") else ""
        )
        cards_html.append(f"""
        <div style="border:1px solid #e2e8f0;border-left:4px solid #0B2B22;border-radius:6px;
                    padding:12px 14px;margin-bottom:12px;background:#ffffff;">
            <div style="font-size:12px;color:#0B2B22;font-weight:700;margin-bottom:4px;">
                {idx}. {html.escape(str(orgao))} <span style="color:#64748b;font-weight:500;">({html.escape(loc)})</span>{badge_me}
            </div>
            <div style="font-size:12px;color:#475569;margin-bottom:6px;">
                <strong>Segmento:</strong> {html.escape(str(seg))}
                {f' &middot; <strong>Termo:</strong> {html.escape(str(termo))}' if termo else ''}
                &middot; <strong>{html.escape(str(mod))}</strong> {html.escape(str(edital))}
                &middot; <strong>Estimado:</strong> {html.escape(valor_str)}
            </div>
            <div style="font-size:13px;color:#1e293b;margin-bottom:8px;line-height:1.45;">
                {html.escape(objeto_curto)}
            </div>
            <a href="{html.escape(str(url_pncp))}" target="_blank"
               style="display:inline-block;background:#0B2B22;color:#E5CFA0;text-decoration:none;
                      padding:6px 12px;border-radius:4px;font-size:12px;font-weight:700;">
                Abrir no PNCP
            </a>
        </div>
        """)

    corpo_texto = "\n".join(linhas_texto)
    corpo_html = f"""
    <div style="font-family:Arial,Helvetica,sans-serif;max-width:680px;margin:0 auto;
                background:#F8F6F0;padding:20px;border-radius:8px;border:1px solid #e2e8f0;">
        <div style="background:#0B2B22;color:#ffffff;padding:16px 20px;border-radius:6px;
                    border-bottom:3px solid #C2A263;margin-bottom:16px;">
            <div style="font-size:11px;letter-spacing:1.2px;color:#E5CFA0;text-transform:uppercase;">
                Palmeira Licita &middot; Monitoramento Estratégico
            </div>
            <h2 style="margin:4px 0 0 0;font-size:18px;color:#ffffff;">
                {html.escape(titulo_cabecalho)}
            </h2>
            <div style="font-size:13px;color:#e2e8f0;margin-top:6px;">
                <strong>Cliente:</strong> {html.escape(rotulo_cliente)} &middot;
                <strong>Novidades:</strong> {len(alertas)}
            </div>
        </div>
        {''.join(cards_html)}
        <div style="font-size:11px;color:#64748b;text-align:center;margin-top:14px;">
            Alerta automático do CRM Palmeira Licita (baseado em registros públicos do PNCP).
        </div>
    </div>
    """
    return corpo_texto, corpo_html


def enviar_email_notificacao(config, cliente, alertas, assunto_custom=None, titulo_cabecalho=None):
    """
    Envia notificação por e-mail via SMTP gratuito (ex.: Gmail com Senha de App).
    Permite usar o mesmo e-mail como remetente e destinatário principal, além de
    incluir pessoas em cópia (CC) por cliente quando enviar_copia_email == 1.

    Retorna dict: {'ok': bool, 'destinatarios': list, 'cc': list, 'erro': str | None}
    """
    cfg = dict(config or {})
    cli = dict(cliente or {})

    if not cfg.get("email_ativo"):
        return {"ok": False, "destinatarios": [], "cc": [], "erro": "Notificação por e-mail desativada."}

    smtp_host = (cfg.get("smtp_host") or "smtp.gmail.com").strip()
    try:
        smtp_port = int(cfg.get("smtp_port") or 587)
    except (TypeError, ValueError):
        smtp_port = 587

    smtp_user = (cfg.get("smtp_user") or "").strip()
    smtp_password = cfg.get("smtp_password") or ""
    use_tls = bool(cfg.get("smtp_use_tls", 1))

    if not smtp_host or not smtp_user or not smtp_password:
        return {
            "ok": False,
            "destinatarios": [],
            "cc": [],
            "erro": "Credenciais SMTP incompletas (host, e-mail remetente ou senha de app).",
        }

    # Destinatário principal: usa o e-mail padrão configurado (ou o próprio smtp_user quando vazio)
    destino_padrao = dividir_emails(cfg.get("email_destino_padrao"))
    para_lista = destino_padrao if destino_padrao else [smtp_user.lower()]

    # Pessoas em cópia (CC) por cliente: só envia se enviar_copia_email estiver habilitado no cliente
    cc_lista = []
    if int(cli.get("enviar_copia_email") or 0) == 1:
        cc_lista = [e for e in dividir_emails(cli.get("emails_copia")) if e not in para_lista]

    todos_destinatarios = para_lista + cc_lista
    if not todos_destinatarios:
        return {"ok": False, "destinatarios": [], "cc": [], "erro": "Nenhum destinatário válido."}

    cliente_nome = cli.get("nome") or "Cliente"
    cliente_empresa = cli.get("empresa") or ""
    assunto = assunto_custom or (
        f"[Palmeira Licita] {len(alertas)} novidade(s) no PNCP — {cliente_nome}"
    )

    corpo_texto, corpo_html = _montar_corpo_email(
        cliente_nome=cliente_nome,
        cliente_empresa=cliente_empresa,
        alertas=alertas,
        titulo_cabecalho=titulo_cabecalho or "Novas Oportunidades no PNCP",
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = assunto
    msg["From"] = formataddr(("Palmeira Licita CRM", smtp_user))
    msg["To"] = ", ".join(para_lista)
    if cc_lista:
        msg["Cc"] = ", ".join(cc_lista)

    msg.attach(MIMEText(corpo_texto, "plain", "utf-8"))
    msg.attach(MIMEText(corpo_html, "html", "utf-8"))

    try:
        if smtp_port == 465 and not use_tls:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
                server.login(smtp_user, smtp_password)
                server.sendmail(smtp_user, todos_destinatarios, msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(smtp_user, smtp_password)
                server.sendmail(smtp_user, todos_destinatarios, msg.as_string())

        return {"ok": True, "destinatarios": para_lista, "cc": cc_lista, "erro": None}
    except smtplib.SMTPAuthenticationError:
        return {
            "ok": False,
            "destinatarios": para_lista,
            "cc": cc_lista,
            "erro": "Falha de autenticação SMTP. Se usar Gmail, confira se está usando uma Senha de App válida.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "destinatarios": para_lista,
            "cc": cc_lista,
            "erro": f"Erro ao enviar e-mail SMTP: {exc}",
        }


def enviar_telegram_notificacao(config, cliente, alertas, cabecalho_custom=None):
    """
    Envia alerta via API oficial gratuita do Bot do Telegram.
    Exige telegram_bot_token e telegram_chat_id configurados.

    Retorna dict: {'ok': bool, 'erro': str | None}
    """
    cfg = dict(config or {})
    cli = dict(cliente or {})

    if not cfg.get("telegram_ativo"):
        return {"ok": False, "erro": "Notificação via Telegram desativada."}

    token = (cfg.get("telegram_bot_token") or "").strip()
    chat_id = (cfg.get("telegram_chat_id") or "").strip()

    if not token or not chat_id:
        return {
            "ok": False,
            "erro": "Bot do Telegram não configurado (informe o Bot Token e o Chat ID).",
        }

    cliente_nome = cli.get("nome") or "Cliente"
    cliente_empresa = cli.get("empresa") or ""
    rotulo_cliente = f"{cliente_nome} ({cliente_empresa})" if cliente_empresa else cliente_nome

    linhas = [
        f"<b>Palmeira Licita — {html.escape(cabecalho_custom or 'Novidades no PNCP')}</b>",
        f"<b>Cliente:</b> {html.escape(rotulo_cliente)} ({len(alertas)} nova(s))",
        "",
    ]

    for idx, a in enumerate(alertas[:10], start=1):
        seg = a.get("segmento_nome") or "Segmento"
        termo = a.get("termo_match") or ""
        orgao = a.get("orgao_entidade") or "Órgão não informado"
        uf = a.get("uf") or ""
        mun = a.get("municipio") or ""
        loc = f"{mun}/{uf}" if (mun and uf) else (uf or mun or "—")
        valor_str = _formatar_moeda_brl(a.get("valor_estimado"))
        objeto = (a.get("objeto") or "").strip()
        objeto_curto = objeto[:180] + ("..." if len(objeto) > 180 else "")
        url_pncp = a.get("url_pncp") or "https://pncp.gov.br/app/editais"
        selo_me = " · <i>Indício ME/EPP</i>" if a.get("indicio_me_epp") else ""

        linhas.append(
            f"{idx}. <b>{html.escape(str(orgao))}</b> ({html.escape(loc)}){selo_me}\n"
            f"   Seg: {html.escape(str(seg))}"
            f"{f' | Termo: {html.escape(str(termo))}' if termo else ''}\n"
            f"   Est.: {html.escape(valor_str)} — {html.escape(objeto_curto)}\n"
            f"   <a href=\"{html.escape(str(url_pncp))}\">Abrir no PNCP</a>"
        )

    if len(alertas) > 10:
        linhas.append(f"\n<i>+{len(alertas) - 10} oportunidade(s) adicional(is) no CRM.</i>")

    texto_msg = "\n".join(linhas)
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": texto_msg,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            dados = resp.json()
            if dados.get("ok"):
                return {"ok": True, "erro": None}
            return {"ok": False, "erro": f"Telegram retornou erro: {dados.get('description')}"}
        return {"ok": False, "erro": f"Telegram HTTP {resp.status_code}: {resp.text[:200]}"}
    except Exception as exc:
        return {"ok": False, "erro": f"Erro de conexão com Telegram: {exc}"}


def enviar_email_teste(config, cliente_teste=None):
    """Envia um e-mail de teste para validar SMTP (e opcionalmente CC de um cliente)."""
    cfg_teste = dict(config or {})
    cfg_teste["email_ativo"] = 1
    alerta_exemplo = [{
        "segmento_nome": "Teste de Configuração",
        "termo_match": "exemplo",
        "orgao_entidade": "Órgão Exemplo — Teste de Notificação",
        "uf": "ES",
        "municipio": "Vitória",
        "modalidade": "Pregão Eletrônico",
        "numero_compra": "01",
        "ano_compra": "2026",
        "valor_estimado": 150000.00,
        "objeto": "Mensagem de teste para validar o envio SMTP gratuito do CRM Palmeira Licita.",
        "url_pncp": "https://pncp.gov.br/app/editais",
        "indicio_me_epp": 1,
    }]
    return enviar_email_notificacao(
        config=cfg_teste,
        cliente=cliente_teste or {"nome": "Teste Sistema", "enviar_copia_email": 0},
        alertas=alerta_exemplo,
        assunto_custom="[Palmeira Licita] Teste de E-mail SMTP — Monitoramento",
        titulo_cabecalho="Teste de Envio SMTP",
    )


def enviar_telegram_teste(config):
    """Envia uma mensagem de teste via Bot do Telegram para validar token e chat_id."""
    cfg_teste = dict(config or {})
    cfg_teste["telegram_ativo"] = 1
    alerta_exemplo = [{
        "segmento_nome": "Teste de Configuração",
        "termo_match": "exemplo",
        "orgao_entidade": "Órgão Exemplo — Teste Bot Telegram",
        "uf": "ES",
        "municipio": "Serra",
        "valor_estimado": 85000.00,
        "objeto": "Mensagem de teste do Bot do Telegram do CRM Palmeira Licita.",
        "url_pncp": "https://pncp.gov.br/app/editais",
        "indicio_me_epp": 0,
    }]
    return enviar_telegram_notificacao(
        config=cfg_teste,
        cliente={"nome": "Teste Sistema"},
        alertas=alerta_exemplo,
        cabecalho_custom="Teste Bot Telegram",
    )


# =============================================================================
# PROSPECÇÃO POR E-MAIL INTELIGENTE (SNIPER B2B — TEXTO PURO COM THREAD)
# =============================================================================

def enviar_email_prospeccao_texto(
    config_smtp,
    destinatario,
    assunto,
    corpo_texto,
    nome_remetente="Palmeira Licita",
    in_reply_to="",
    references="",
):
    """
    Envia e-mail comercial em texto puro (sem HTML/banners) reaproveitando as
    credenciais SMTP já salvas em config_notificacoes (independentemente da
    chave email_ativo do Monitoramento).

    Retorna:
      {'ok': bool, 'message_id': str, 'remetente': str, 'destinatario': str, 'erro': str | None}
    """
    cfg = dict(config_smtp or {})
    destino = str(destinatario or "").strip().lower()
    if not destino or not _EMAIL_RE.match(destino):
        return {
            "ok": False,
            "message_id": "",
            "remetente": "",
            "destinatario": destino,
            "erro": f"Destinatário inválido: '{destino}'.",
        }

    smtp_host = (cfg.get("smtp_host") or "smtp.gmail.com").strip()
    try:
        smtp_port = int(cfg.get("smtp_port") or 587)
    except (TypeError, ValueError):
        smtp_port = 587

    smtp_user = (cfg.get("smtp_user") or "").strip()
    smtp_password = cfg.get("smtp_password") or ""
    use_tls = bool(cfg.get("smtp_use_tls", 1))

    if not smtp_host or not smtp_user or not smtp_password:
        return {
            "ok": False,
            "message_id": "",
            "remetente": smtp_user,
            "destinatario": destino,
            "erro": "Credenciais SMTP não configuradas. Salve o e-mail e a Senha de App na aba Monitoramento -> Canais.",
        }

    dominio_remetente = smtp_user.split("@")[-1] if "@" in smtp_user else None
    msg_id = make_msgid(domain=dominio_remetente)

    msg = MIMEText(str(corpo_texto or "").strip(), "plain", "utf-8")
    msg["Subject"] = str(assunto or "").strip()
    msg["From"] = formataddr((nome_remetente or "Palmeira Licita", smtp_user))
    msg["To"] = destino
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = msg_id

    if in_reply_to:
        msg["In-Reply-To"] = str(in_reply_to).strip()
    if references:
        msg["References"] = str(references).strip()
    elif in_reply_to:
        msg["References"] = str(in_reply_to).strip()

    try:
        if smtp_port == 465 and not use_tls:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=25) as server:
                server.login(smtp_user, smtp_password)
                server.sendmail(smtp_user, [destino], msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=25) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(smtp_user, smtp_password)
                server.sendmail(smtp_user, [destino], msg.as_string())

        return {
            "ok": True,
            "message_id": msg_id,
            "remetente": smtp_user,
            "destinatario": destino,
            "erro": None,
        }
    except smtplib.SMTPAuthenticationError:
        return {
            "ok": False,
            "message_id": "",
            "remetente": smtp_user,
            "destinatario": destino,
            "erro": "Falha de autenticação SMTP. Confira a Senha de App cadastrada no Monitoramento.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "message_id": "",
            "remetente": smtp_user,
            "destinatario": destino,
            "erro": f"Erro ao enviar e-mail SMTP: {exc}",
        }


def enviar_telegram_alerta_prospeccao(config_notificacoes, titulo, linhas_texto):
    """
    Dispara alerta rápido no Bot do Telegram (reaproveitando token/chat_id de
    config_notificacoes quando telegram_ativo == 1) para respostas quentes da prospecção.
    """
    cfg = dict(config_notificacoes or {})
    if not cfg.get("telegram_ativo"):
        return {"ok": False, "erro": "Telegram desativado nas configurações."}

    token = (cfg.get("telegram_bot_token") or "").strip()
    chat_id = (cfg.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return {"ok": False, "erro": "Token ou Chat ID do Telegram ausentes."}

    corpo = f"<b>{html.escape(str(titulo))}</b>\n\n" + "\n".join(
        html.escape(str(l)) for l in (linhas_texto or [])
    )
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": corpo[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200 and resp.json().get("ok"):
            return {"ok": True, "erro": None}
        return {"ok": False, "erro": f"Telegram HTTP {resp.status_code}: {resp.text[:160]}"}
    except Exception as exc:
        return {"ok": False, "erro": f"Erro Telegram: {exc}"}