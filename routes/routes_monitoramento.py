import threading
import time
from datetime import datetime
from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from database import criar_tabelas_usuario_conexao, get_db
from servicos.motor_buscas import importar_licitacao_para_cliente
from servicos.motor_oportunidades import (
    _obter_config_notificacoes,
    executar_varredura_geral,
)
from servicos.notificacoes import (
    dividir_emails,
    enviar_email_teste,
    enviar_telegram_teste,
)

monitoramento_bp = Blueprint("monitoramento", __name__)

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False
_SCHEDULER_RUNNING_NOW = False


def _garantir_banco_monitoramento(db):
    criar_tabelas_usuario_conexao(db)


def _contar_nao_lidas(db):
    try:
        row = db.execute(
            "SELECT COUNT(*) FROM monitoramento_alertas WHERE status = 'nao_lida'"
        ).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0


def _rodar_ciclo_agendado(app):
    global _SCHEDULER_RUNNING_NOW
    if _SCHEDULER_RUNNING_NOW:
        return
    _SCHEDULER_RUNNING_NOW = True
    try:
        with app.app_context():
            db = get_db()
            _garantir_banco_monitoramento(db)
            cfg = _obter_config_notificacoes(db)
            if int(cfg.get("agendamento_ativo") or 0) != 1:
                return

            try:
                intervalo_min = max(15, int(cfg.get("intervalo_minutos") or 60))
            except (TypeError, ValueError):
                intervalo_min = 60

            ultima = cfg.get("ultima_execucao_em")
            if ultima:
                try:
                    dt_ult = datetime.strptime(str(ultima)[:19], "%Y-%m-%d %H:%M:%S")
                    if (datetime.now() - dt_ult).total_seconds() < intervalo_min * 60:
                        return
                except Exception:
                    pass

            executar_varredura_geral(db, cliente_id=None, notificar=True)
    except Exception as exc:
        print(f"Aviso na rotina programada de monitoramento: {exc}")
    finally:
        _SCHEDULER_RUNNING_NOW = False


def iniciar_agendador_monitoramento(app):
    """Inicia thread leve em segundo plano para verificar o ciclo programado (padrão 60 min)."""
    global _SCHEDULER_STARTED
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return
        _SCHEDULER_STARTED = True

    def _loop():
        time.sleep(10)
        while True:
            _rodar_ciclo_agendado(app)
            time.sleep(60)

    t = threading.Thread(target=_loop, daemon=True, name="palmeira-monitor-scheduler")
    t.start()


@monitoramento_bp.route("/monitoramento", methods=["GET"])
def painel_monitoramento():
    db = get_db()
    _garantir_banco_monitoramento(db)
    config = _obter_config_notificacoes(db)

    cliente_filtro = (request.args.get("cliente_id") or "").strip()
    status_filtro = (request.args.get("status") or "nao_lida").strip()
    aba_ativa = (request.args.get("aba") or "novidades").strip()
    ordenacao = (request.args.get("ordenacao") or "urgencia").strip().lower()

    clientes_rows = db.execute(
        """
        SELECT id, nome, empresa, cnpj, email, regioes_interesse, raio_prioritario,
               plano, segmentos_adicionais,
               COALESCE(monitoramento_ativo, 1) AS monitoramento_ativo,
               COALESCE(emails_copia, '') AS emails_copia,
               COALESCE(enviar_copia_email, 0) AS enviar_copia_email,
               ultimo_monitoramento_em
        FROM clientes
        ORDER BY nome ASC
        """
    ).fetchall()
    clientes = [dict(r) for r in clientes_rows]

    contagens_cliente = {}
    for row in db.execute(
        """
        SELECT cliente_id,
               SUM(CASE WHEN status = 'nao_lida' THEN 1 ELSE 0 END) AS nao_lidas,
               COUNT(*) AS total
        FROM monitoramento_alertas
        GROUP BY cliente_id
        """
    ).fetchall():
        contagens_cliente[row["cliente_id"]] = {
            "nao_lidas": int(row["nao_lidas"] or 0),
            "total": int(row["total"] or 0),
        }

    for c in clientes:
        c["nao_lidas"] = contagens_cliente.get(c["id"], {}).get("nao_lidas", 0)
        c["total_alertas"] = contagens_cliente.get(c["id"], {}).get("total", 0)
        c["qtd_cc"] = len(dividir_emails(c.get("emails_copia")))

    where_clauses = []
    params = []

    if cliente_filtro.isdigit():
        where_clauses.append("a.cliente_id = ?")
        params.append(int(cliente_filtro))

    if status_filtro and status_filtro != "todas":
        where_clauses.append("a.status = ?")
        params.append(status_filtro)

    where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    por_pagina_raw = (request.args.get("por_pagina") or "25").strip()
    por_pagina = int(por_pagina_raw) if por_pagina_raw.isdigit() and int(por_pagina_raw) in (15, 25, 50, 100) else 25

    pagina_raw = (request.args.get("pagina") or "1").strip()
    pagina_solicitada = int(pagina_raw) if pagina_raw.isdigit() and int(pagina_raw) >= 1 else 1

    total_filtrados = int(
        db.execute(f"SELECT COUNT(*) FROM monitoramento_alertas a{where_sql}", params).fetchone()[0] or 0
    )
    total_paginas = max(1, (total_filtrados + por_pagina - 1) // por_pagina) if total_filtrados > 0 else 1
    pagina_atual = min(pagina_solicitada, total_paginas)
    offset = (pagina_atual - 1) * por_pagina

    if ordenacao == "maior_valor":
        order_sql = "CASE WHEN a.status = 'nao_lida' THEN 0 ELSE 1 END, COALESCE(a.valor_estimado, 0) DESC, a.id DESC"
    elif ordenacao == "recentes":
        order_sql = "CASE WHEN a.status = 'nao_lida' THEN 0 ELSE 1 END, a.id DESC"
    else:
        # Padrão: urgência por data de encerramento mais próxima (vazias ao final) e depois ID recente
        order_sql = (
            "CASE WHEN a.status = 'nao_lida' THEN 0 ELSE 1 END, "
            "CASE WHEN COALESCE(a.data_encerramento, '') = '' THEN 1 ELSE 0 END, "
            "a.data_encerramento ASC, a.id DESC"
        )

    sql = f"""
        SELECT a.*, c.nome AS cliente_nome, c.empresa AS cliente_empresa
        FROM monitoramento_alertas a
        JOIN clientes c ON c.id = a.cliente_id
        {where_sql}
        ORDER BY {order_sql}
        LIMIT ? OFFSET ?
    """
    alertas = [dict(r) for r in db.execute(sql, params + [por_pagina, offset]).fetchall()]
    total_nao_lidas = _contar_nao_lidas(db)

    return render_template(
        "monitoramento.html",
        clientes=clientes,
        alertas=alertas,
        config=config,
        total_nao_lidas=total_nao_lidas,
        total_filtrados=total_filtrados,
        pagina_atual=pagina_atual,
        total_paginas=total_paginas,
        por_pagina=por_pagina,
        cliente_filtro=cliente_filtro,
        status_filtro=status_filtro,
        aba_ativa=aba_ativa,
        ordenacao=ordenacao,
    )


@monitoramento_bp.route("/monitoramento/varrer", methods=["POST"])
def executar_varredura():
    db = get_db()
    _garantir_banco_monitoramento(db)

    cliente_raw = (request.form.get("cliente_id") or "").strip()
    cliente_id = int(cliente_raw) if cliente_raw.isdigit() else None

    resultado = executar_varredura_geral(db, cliente_id=cliente_id, notificar=True)
    novos = resultado.get("total_novos", 0)
    varridos = resultado.get("clientes_varridos", 0)

    flash(
        f"Varredura concluída ({varridos} cliente(s)): {novos} novidade(s) inédita(s) marcada(s) no CRM.",
        "success" if novos > 0 else "info",
    )
    for err in resultado.get("erros") or []:
        flash(err, "warning")

    destino = url_for("monitoramento.painel_monitoramento", status="nao_lida")
    if cliente_id:
        destino = url_for("monitoramento.painel_monitoramento", cliente_id=cliente_id, status="nao_lida")
    return redirect(destino)


@monitoramento_bp.route("/monitoramento/alerta/<int:alerta_id>/status", methods=["POST"])
def atualizar_status_alerta(alerta_id):
    db = get_db()
    _garantir_banco_monitoramento(db)

    novo_status = (request.form.get("status") or "visualizada").strip()
    if novo_status not in {"nao_lida", "visualizada", "descartada"}:
        novo_status = "visualizada"

    db.execute(
        "UPDATE monitoramento_alertas SET status = ? WHERE id = ?",
        (novo_status, alerta_id),
    )
    db.commit()
    flash("Status do alerta atualizado.", "success")
    return redirect(request.referrer or url_for("monitoramento.painel_monitoramento"))


@monitoramento_bp.route("/monitoramento/marcar-lidas", methods=["POST"])
def marcar_todas_lidas():
    db = get_db()
    _garantir_banco_monitoramento(db)

    cliente_raw = (request.form.get("cliente_id") or "").strip()
    if cliente_raw.isdigit():
        db.execute(
            "UPDATE monitoramento_alertas SET status = 'visualizada' WHERE cliente_id = ? AND status = 'nao_lida'",
            (int(cliente_raw),),
        )
        flash("Novidades do cliente marcadas como visualizadas.", "success")
    else:
        db.execute(
            "UPDATE monitoramento_alertas SET status = 'visualizada' WHERE status = 'nao_lida'"
        )
        flash("Todas as novidades não lidas foram marcadas como visualizadas.", "success")
    db.commit()
    return redirect(request.referrer or url_for("monitoramento.painel_monitoramento"))


@monitoramento_bp.route("/monitoramento/alerta/<int:alerta_id>/importar", methods=["POST"])
def importar_alerta_para_cliente(alerta_id):
    db = get_db()
    _garantir_banco_monitoramento(db)

    alerta = db.execute(
        "SELECT * FROM monitoramento_alertas WHERE id = ?", (alerta_id,)
    ).fetchone()
    if not alerta:
        flash("Alerta não encontrado.", "error")
        return redirect(url_for("monitoramento.painel_monitoramento"))

    a = dict(alerta)
    dados_licitacao = {
        "numeroCompra": a.get("numero_compra") or "",
        "anoCompra": a.get("ano_compra") or "",
        "numeroControlePNCP": a.get("numero_controle_pncp") or "",
        "url_pncp": a.get("url_pncp") or "",
        "orgaoEntidade": {"razaoSocial": a.get("orgao_entidade") or "", "cnpj": ""},
        "unidadeOrgao": {
            "nomeUnidade": a.get("municipio") or "",
            "ufSigla": a.get("uf") or "",
            "municipioNome": a.get("municipio") or "",
        },
        "modalidadeNome": a.get("modalidade") or "Pregão Eletrônico",
        "objetoCompra": a.get("objeto") or "",
        "valorTotalEstimado": float(a.get("valor_estimado") or 0.0),
        "dataPublicacaoPncp": a.get("data_publicacao") or "",
        "dataAberturaProposta": a.get("data_abertura") or "",
        "dataEncerramentoProposta": a.get("data_encerramento") or "",
    }

    try:
        importar_licitacao_para_cliente(a["cliente_id"], dados_licitacao, db)
        db.execute(
            "UPDATE monitoramento_alertas SET status = 'importada' WHERE id = ?",
            (alerta_id,),
        )
        db.commit()
        flash("Oportunidade importada para o cliente (Contratos, Agenda, Histórico e Drive).", "success")
    except Exception as exc:
        flash(f"Erro ao importar oportunidade: {exc}", "error")

    return redirect(request.referrer or url_for("monitoramento.painel_monitoramento"))


@monitoramento_bp.route("/monitoramento/cliente/<int:cliente_id>/config", methods=["POST"])
def salvar_config_cliente_monitoramento(cliente_id):
    db = get_db()
    _garantir_banco_monitoramento(db)

    monitoramento_ativo = 1 if request.form.get("monitoramento_ativo") else 0
    enviar_copia_email = 1 if request.form.get("enviar_copia_email") else 0
    emails_copia_raw = (request.form.get("emails_copia") or "").strip()
    emails_validos = dividir_emails(emails_copia_raw)
    emails_salvos = ", ".join(emails_validos)

    db.execute(
        """
        UPDATE clientes
        SET monitoramento_ativo = ?,
            emails_copia = ?,
            enviar_copia_email = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (monitoramento_ativo, emails_salvos, enviar_copia_email, cliente_id),
    )
    db.commit()

    status_cc = "ATIVADO" if enviar_copia_email else "DESATIVADO"
    flash(
        f"Configuração do cliente salva (Monitoramento: {'Ativo' if monitoramento_ativo else 'Pausado'} | Cópia CC: {status_cc}).",
        "success",
    )
    return redirect(url_for("monitoramento.painel_monitoramento", aba="clientes"))


@monitoramento_bp.route("/monitoramento/config-canais", methods=["POST"])
def salvar_config_canais():
    db = get_db()
    _garantir_banco_monitoramento(db)

    smtp_host = (request.form.get("smtp_host") or "smtp.gmail.com").strip()
    try:
        smtp_port = int(request.form.get("smtp_port") or 587)
    except (TypeError, ValueError):
        smtp_port = 587

    smtp_user = (request.form.get("smtp_user") or "").strip()
    smtp_password_form = request.form.get("smtp_password")
    smtp_use_tls = 1 if request.form.get("smtp_use_tls") else 0
    email_destino_padrao = (request.form.get("email_destino_padrao") or "").strip()
    email_ativo = 1 if request.form.get("email_ativo") else 0

    telegram_bot_token_form = request.form.get("telegram_bot_token")
    telegram_chat_id = (request.form.get("telegram_chat_id") or "").strip()
    telegram_ativo = 1 if request.form.get("telegram_ativo") else 0

    try:
        intervalo_minutos = max(15, min(1440, int(request.form.get("intervalo_minutos") or 60)))
    except (TypeError, ValueError):
        intervalo_minutos = 60
    agendamento_ativo = 1 if request.form.get("agendamento_ativo") else 0

    atual = _obter_config_notificacoes(db)
    smtp_password = (
        smtp_password_form.strip()
        if (smtp_password_form is not None and smtp_password_form.strip() != "")
        else (atual.get("smtp_password") or "")
    )
    telegram_bot_token = (
        telegram_bot_token_form.strip()
        if (telegram_bot_token_form is not None and telegram_bot_token_form.strip() != "")
        else (atual.get("telegram_bot_token") or "")
    )

    db.execute(
        """
        UPDATE config_notificacoes
        SET smtp_host = ?,
            smtp_port = ?,
            smtp_user = ?,
            smtp_password = ?,
            smtp_use_tls = ?,
            email_destino_padrao = ?,
            email_ativo = ?,
            telegram_bot_token = ?,
            telegram_chat_id = ?,
            telegram_ativo = ?,
            intervalo_minutos = ?,
            agendamento_ativo = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = 1
        """,
        (
            smtp_host,
            smtp_port,
            smtp_user,
            smtp_password,
            smtp_use_tls,
            email_destino_padrao,
            email_ativo,
            telegram_bot_token,
            telegram_chat_id,
            telegram_ativo,
            intervalo_minutos,
            agendamento_ativo,
        ),
    )
    db.commit()
    flash("Configurações de notificações e rotina programada salvas.", "success")
    return redirect(url_for("monitoramento.painel_monitoramento", aba="canais"))


@monitoramento_bp.route("/monitoramento/testar-email", methods=["POST"])
def testar_email():
    db = get_db()
    _garantir_banco_monitoramento(db)
    cfg = _obter_config_notificacoes(db)

    cliente_id_raw = (request.form.get("cliente_teste_id") or "").strip()
    cliente_teste = None
    if cliente_id_raw.isdigit():
        row = db.execute("SELECT * FROM clientes WHERE id = ?", (int(cliente_id_raw),)).fetchone()
        if row:
            cliente_teste = dict(row)

    res = enviar_email_teste(cfg, cliente_teste=cliente_teste)
    if res.get("ok"):
        cc_info = f" | CC: {', '.join(res['cc'])}" if res.get("cc") else ""
        flash(
            f"E-mail de teste enviado com sucesso para {', '.join(res.get('destinatarios') or [])}{cc_info}.",
            "success",
        )
    else:
        flash(f"Falha no teste de e-mail: {res.get('erro')}", "error")
    return redirect(url_for("monitoramento.painel_monitoramento", aba="canais"))


@monitoramento_bp.route("/monitoramento/testar-telegram", methods=["POST"])
def testar_telegram():
    db = get_db()
    _garantir_banco_monitoramento(db)
    cfg = _obter_config_notificacoes(db)

    res = enviar_telegram_teste(cfg)
    if res.get("ok"):
        flash("Mensagem de teste enviada com sucesso via Bot do Telegram.", "success")
    else:
        flash(f"Falha no teste do Telegram: {res.get('erro')}", "error")
    return redirect(url_for("monitoramento.painel_monitoramento", aba="canais"))


@monitoramento_bp.route("/monitoramento/api/resumo")
def api_resumo_monitoramento():
    db = get_db()
    _garantir_banco_monitoramento(db)
    cfg = _obter_config_notificacoes(db)
    return jsonify({
        "ok": True,
        "nao_lidas": _contar_nao_lidas(db),
        "ultima_execucao_em": cfg.get("ultima_execucao_em"),
        "intervalo_minutos": cfg.get("intervalo_minutos") or 60,
        "agendamento_ativo": int(cfg.get("agendamento_ativo") or 0),
    })