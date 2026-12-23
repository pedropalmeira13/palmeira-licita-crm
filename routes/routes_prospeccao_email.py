# -*- coding: utf-8 -*-
"""
Rotas do módulo de Prospecção por E-mail Inteligente (Sniper B2B).
"""

import imaplib
import json
from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

from database import criar_tabelas_usuario_conexao, get_db
from servicos.prospeccao_email_ia import limpar_email, processar_lote_triagem
from servicos.prospeccao_email_worker import (
    checar_respostas_imap,
    contar_envios_hoje,
    enviar_resposta_na_thread,
    enviar_toque_campanha,
    esta_em_horario_comercial,
    obter_config_notificacoes,
    obter_config_prospeccao_email,
    obter_status_worker,
    resolver_credenciais_imap,
)

prospeccao_email_bp = Blueprint("prospeccao_email", __name__)


def _parse_json_seguro(texto):
    if not texto:
        return {}
    try:
        return json.loads(texto)
    except Exception:
        return {}


def _coletar_metricas(db, cfg_email):
    enviados_hoje = contar_envios_hoje(db)
    teto_diario = max(int(cfg_email.get("teto_diario") or 15), 1)

    cont_status = {}
    for row in db.execute(
        "SELECT status, COUNT(*) AS total FROM prospeccao_email_campanha GROUP BY status"
    ).fetchall():
        cont_status[row["status"]] = int(row["total"] or 0)

    aguardando_aprovacao = cont_status.get("aguardando_aprovacao", 0)
    aprovados = cont_status.get("aprovado", 0)
    em_cadencia = (
        cont_status.get("enviado_t1", 0)
        + cont_status.get("enviado_t2", 0)
        + cont_status.get("enviado_t3", 0)
    )
    respondidos = cont_status.get("respondido", 0)
    opt_outs = cont_status.get("opt_out", 0)
    bounces = cont_status.get("bounce", 0)

    total_disparadas = em_cadencia + respondidos + opt_outs + bounces
    taxa_bounce = round((bounces / total_disparadas) * 100, 1) if total_disparadas > 0 else 0.0

    positivas = int(
        db.execute(
            """
            SELECT COUNT(DISTINCT campanha_id)
            FROM prospeccao_email_mensagens
            WHERE direcao = 'recebido'
              AND classificacao_ia IN ('Interesse', 'Duvida', 'Indicacao')
            """
        ).fetchone()[0]
        or 0
    )
    taxa_positiva = round((positivas / total_disparadas) * 100, 1) if total_disparadas > 0 else 0.0

    nao_lidas_inbox = int(
        db.execute(
            """
            SELECT COUNT(*)
            FROM prospeccao_email_mensagens
            WHERE direcao = 'recebido' AND lida = 0
            """
        ).fetchone()[0]
        or 0
    )

    contab_barradas = int(
        db.execute(
            "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE tipo_email = 'contabilidade'"
        ).fetchone()[0]
        or 0
    )
    mx_invalidos = int(
        db.execute(
            "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE email_invalido = 1"
        ).fetchone()[0]
        or 0
    )

    return {
        "enviados_hoje": enviados_hoje,
        "teto_diario": teto_diario,
        "aguardando_aprovacao": aguardando_aprovacao,
        "aprovados": aprovados,
        "em_cadencia": em_cadencia,
        "respondidos": respondidos,
        "positivas": positivas,
        "opt_outs": opt_outs,
        "bounces": bounces,
        "total_disparadas": total_disparadas,
        "taxa_bounce": taxa_bounce,
        "taxa_positiva": taxa_positiva,
        "nao_lidas_inbox": nao_lidas_inbox,
        "contab_barradas": contab_barradas,
        "mx_invalidos": mx_invalidos,
    }


@prospeccao_email_bp.route("/prospeccao-email", methods=["GET"])
def painel_prospeccao_email():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    aba = (request.args.get("aba") or "fila").strip().lower()
    if aba not in ("fila", "inbox", "enviados", "config"):
        aba = "fila"

    cfg_email = obter_config_prospeccao_email(db)
    cfg_notif = obter_config_notificacoes(db)
    creds_imap = resolver_credenciais_imap(cfg_email, cfg_notif)
    status_worker = obter_status_worker()
    horario_ok, horario_motivo = esta_em_horario_comercial(cfg_email)
    metricas = _coletar_metricas(db, cfg_email)

    municipios_opcoes = [
        r["municipio"]
        for r in db.execute(
            """
            SELECT DISTINCT municipio
            FROM empresas_es_prospeccao
            WHERE descartada_pre_filtro = 0
              AND TRIM(COALESCE(municipio, '')) != ''
            ORDER BY municipio ASC
            """
        ).fetchall()
    ]

    fila_itens = []
    inbox_itens = []
    enviados_itens = []

    if aba == "fila":
        rows = db.execute(
            """
            SELECT c.*, e.razao_social, e.nome_fantasia, e.municipio, e.porte_receita,
                   e.porte_cadastro, e.capital_social, e.atividade_principal,
                   e.telefone_receita, e.telefone_complementar, e.temperatura
            FROM prospeccao_email_campanha c
            INNER JOIN empresas_es_prospeccao e ON e.id = c.empresa_id
            WHERE c.status IN ('aguardando_aprovacao', 'aprovado')
            ORDER BY
                CASE WHEN c.status = 'aguardando_aprovacao' THEN 0 ELSE 1 END ASC,
                CASE c.confianca_segmento WHEN 'Alta' THEN 0 WHEN 'Media' THEN 1 ELSE 2 END ASC,
                c.id DESC
            LIMIT 60
            """
        ).fetchall()
        for r in rows:
            item = dict(r)
            item["dados_pncp"] = _parse_json_seguro(item.get("dados_pncp_json"))
            fila_itens.append(item)

    elif aba == "inbox":
        rows = db.execute(
            """
            SELECT m.*, c.status AS campanha_status, c.email_destino, c.segmento_real,
                   c.assunto_t1, e.razao_social, e.nome_fantasia, e.cnpj, e.municipio,
                   e.telefone_receita, e.telefone_complementar, e.temperatura
            FROM prospeccao_email_mensagens m
            INNER JOIN prospeccao_email_campanha c ON c.id = m.campanha_id
            INNER JOIN empresas_es_prospeccao e ON e.id = m.empresa_id
            WHERE m.direcao = 'recebido'
            ORDER BY m.lida ASC, m.data_hora DESC
            LIMIT 80
            """
        ).fetchall()
        for r in rows:
            item = dict(r)
            hist = db.execute(
                """
                SELECT direcao, toque_num, remetente, destinatario, assunto, corpo, data_hora
                FROM prospeccao_email_mensagens
                WHERE campanha_id = ?
                ORDER BY id ASC
                """,
                (item["campanha_id"],),
            ).fetchall()
            item["thread"] = [dict(h) for h in hist]
            inbox_itens.append(item)

    elif aba == "enviados":
        filtro_status = (request.args.get("status") or "").strip()
        sql_env = """
            SELECT c.*, e.razao_social, e.nome_fantasia, e.municipio,
                   e.telefone_receita, e.telefone_complementar, e.temperatura,
                   e.ultimo_contato_em
            FROM prospeccao_email_campanha c
            INNER JOIN empresas_es_prospeccao e ON e.id = c.empresa_id
            WHERE c.status IN ('enviado_t1', 'enviado_t2', 'enviado_t3', 'respondido', 'opt_out', 'bounce', 'descartado')
        """
        params_env = []
        if filtro_status in ("enviado_t1", "enviado_t2", "enviado_t3", "respondido", "opt_out", "bounce", "descartado"):
            sql_env += " AND c.status = ?"
            params_env.append(filtro_status)
        sql_env += " ORDER BY c.updated_at DESC LIMIT 120"
        enviados_itens = [dict(r) for r in db.execute(sql_env, params_env).fetchall()]

    return render_template(
        "prospeccao_email.html",
        aba=aba,
        metricas=metricas,
        cfg_email=cfg_email,
        cfg_notif=cfg_notif,
        creds_imap=creds_imap,
        status_worker=status_worker,
        horario_ok=horario_ok,
        horario_motivo=horario_motivo,
        municipios_opcoes=municipios_opcoes,
        fila_itens=fila_itens,
        inbox_itens=inbox_itens,
        enviados_itens=enviados_itens,
        filtro_status=(request.args.get("status") or "").strip(),
    )


@prospeccao_email_bp.route("/prospeccao-email/triar-lote", methods=["POST"])
def acao_triar_lote():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    try:
        limite = max(1, min(25, int(request.form.get("limite") or 10)))
    except (TypeError, ValueError):
        limite = 10

    apenas_corporativo = request.form.get("apenas_corporativo") == "1"
    apenas_me_epp = request.form.get("apenas_me_epp") == "1"
    municipio = (request.form.get("municipio") or "").strip()
    termo_atividade = (request.form.get("termo_atividade") or "").strip()

    cfg_email = obter_config_prospeccao_email(db)
    stats = processar_lote_triagem(
        db=db,
        root_path=current_app.root_path,
        limite=limite,
        apenas_corporativo=apenas_corporativo,
        municipio=municipio,
        termo_atividade=termo_atividade,
        apenas_me_epp=apenas_me_epp,
        nome_remetente=cfg_email.get("nome_remetente") or "Palmeira Licita",
    )

    flash(
        f"Triagem concluída: {stats['rascunhos_criados']} rascunho(s) criado(s) "
        f"({stats['com_dados_pncp']} com dados reais do PNCP/ES) · "
        f"{stats['contabilidades_barradas']} contabilidade(s) barrada(s) · "
        f"{stats['mx_invalidos']} domínio(s) sem MX descartado(s).",
        "success" if stats["rascunhos_criados"] > 0 else "info",
    )
    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="fila"))


@prospeccao_email_bp.route("/prospeccao-email/campanha/<int:campanha_id>/acao", methods=["POST"])
def acao_campanha(campanha_id):
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    acao = (request.form.get("acao") or "salvar").strip().lower()
    email_destino = limpar_email(request.form.get("email_destino"))
    assunto_t1 = (request.form.get("assunto_t1") or "").strip()
    corpo_t1 = (request.form.get("corpo_t1") or "").strip()
    corpo_t2 = (request.form.get("corpo_t2") or "").strip()
    corpo_t3 = (request.form.get("corpo_t3") or "").strip()

    camp = db.execute("SELECT * FROM prospeccao_email_campanha WHERE id = ?", (campanha_id,)).fetchone()
    if not camp:
        flash("Campanha não encontrada.", "error")
        return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="fila"))

    if acao == "descartar":
        db.execute(
            "UPDATE prospeccao_email_campanha SET status = 'descartado', proximo_envio_em = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (campanha_id,),
        )
        db.commit()
        flash("Rascunho descartado da fila.", "info")
        return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="fila"))

    # Salva eventuais edições feitas pelo usuário antes de aprovar/enviar
    novo_email = email_destino or camp["email_destino"]
    novo_assunto = assunto_t1 or camp["assunto_t1"]
    novo_t1 = corpo_t1 or camp["corpo_t1"]
    novo_t2 = corpo_t2 or camp["corpo_t2"]
    novo_t3 = corpo_t3 or camp["corpo_t3"]

    db.execute(
        """
        UPDATE prospeccao_email_campanha
        SET email_destino = ?,
            assunto_t1 = ?,
            corpo_t1 = ?,
            corpo_t2 = ?,
            corpo_t3 = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (novo_email, novo_assunto, novo_t1, novo_t2, novo_t3, campanha_id),
    )

    if acao == "aprovar":
        db.execute(
            "UPDATE prospeccao_email_campanha SET status = 'aprovado', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (campanha_id,),
        )
        db.commit()
        flash(f"Aprovado para disparo em gotejamento ({novo_email}).", "success")
    elif acao == "enviar_agora":
        if camp["status"] == "aguardando_aprovacao":
            db.execute(
                "UPDATE prospeccao_email_campanha SET status = 'aprovado', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (campanha_id,),
            )
        db.commit()
        res = enviar_toque_campanha(db, campanha_id, forcar_agora=True)
        if res.get("ok"):
            flash(
                f"Toque {res['toque']} enviado agora para {res['destino']} e card atualizado para 'Em contato'.",
                "success",
            )
        else:
            flash(f"Falha ao enviar agora: {res.get('erro')}", "error")
    else:
        db.commit()
        flash("Rascunho atualizado.", "success")

    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="fila"))


@prospeccao_email_bp.route("/prospeccao-email/campanha/aprovar-todas", methods=["POST"])
def acao_aprovar_todas():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    apenas_alta = request.form.get("apenas_confianca_alta") == "1"
    if apenas_alta:
        cur = db.execute(
            """
            UPDATE prospeccao_email_campanha
            SET status = 'aprovado', updated_at = CURRENT_TIMESTAMP
            WHERE status = 'aguardando_aprovacao' AND confianca_segmento = 'Alta'
            """
        )
    else:
        cur = db.execute(
            """
            UPDATE prospeccao_email_campanha
            SET status = 'aprovado', updated_at = CURRENT_TIMESTAMP
            WHERE status = 'aguardando_aprovacao'
            """
        )
    db.commit()
    flash(f"{cur.rowcount or 0} rascunho(s) aprovado(s) para a fila de disparo.", "success")
    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="fila"))


@prospeccao_email_bp.route("/prospeccao-email/worker/alternar", methods=["POST"])
def acao_alternar_worker():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    cfg = obter_config_prospeccao_email(db)
    novo_estado = 0 if cfg.get("ativo") else 1
    db.execute(
        "UPDATE prospeccao_email_config SET ativo = ?, updated_at = CURRENT_TIMESTAMP WHERE id = 1",
        (novo_estado,),
    )
    db.commit()
    flash(
        "Disparo automático em gotejamento ATIVADO." if novo_estado else "Disparo automático PAUSADO.",
        "success" if novo_estado else "info",
    )
    return redirect(request.referrer or url_for("prospeccao_email.painel_prospeccao_email"))


@prospeccao_email_bp.route("/prospeccao-email/imap/checar-agora", methods=["POST"])
def acao_checar_imap_agora():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    res = checar_respostas_imap(db, dias_retroativos=7)
    if res.get("ok"):
        if res.get("novas", 0) > 0:
            flash(
                f"IMAP verificado: {res['novas']} nova(s) resposta(s) processada(s) ({', '.join(res.get('detalhes') or [])}).",
                "success",
            )
        else:
            flash("IMAP verificado com sucesso: nenhuma resposta nova no momento.", "info")
    else:
        flash(f"Falha ao checar IMAP: {res.get('erro')}", "error")

    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="inbox"))


@prospeccao_email_bp.route("/prospeccao-email/inbox/<int:mensagem_id>/responder", methods=["POST"])
def acao_responder_inbox(mensagem_id):
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    msg = db.execute(
        "SELECT * FROM prospeccao_email_mensagens WHERE id = ?",
        (mensagem_id,),
    ).fetchone()
    if not msg:
        flash("Mensagem não encontrada.", "error")
        return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="inbox"))

    corpo_resp = (request.form.get("corpo_resposta") or "").strip()
    destino_override = (request.form.get("destinatario_override") or "").strip()
    if not corpo_resp:
        flash("Escreva o texto da resposta antes de enviar.", "warning")
        return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="inbox"))

    res = enviar_resposta_na_thread(
        conn=db,
        campanha_id=msg["campanha_id"],
        corpo_texto=corpo_resp,
        destinatario_override=destino_override,
        mensagem_origem_id=mensagem_id,
    )
    if res.get("ok"):
        flash(f"Resposta enviada na thread para {res['destino']}.", "success")
    else:
        flash(f"Erro ao enviar resposta: {res.get('erro')}", "error")

    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="inbox"))


@prospeccao_email_bp.route("/prospeccao-email/inbox/<int:mensagem_id>/marcar-lida", methods=["POST"])
def acao_marcar_lida_inbox(mensagem_id):
    db = get_db()
    criar_tabelas_usuario_conexao(db)
    db.execute("UPDATE prospeccao_email_mensagens SET lida = 1 WHERE id = ?", (mensagem_id,))
    db.commit()
    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="inbox"))


@prospeccao_email_bp.route("/prospeccao-email/config/salvar", methods=["POST"])
def acao_salvar_config():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    cfg_atual = obter_config_prospeccao_email(db)

    def _int_seguro(nome, padrao, minimo, maximo):
        try:
            v = int(request.form.get(nome) or padrao)
            return max(minimo, min(maximo, v))
        except (TypeError, ValueError):
            return padrao

    ativo = 1 if request.form.get("ativo") == "1" else 0
    imap_ativo = 1 if request.form.get("imap_ativo") == "1" else 0
    auto_resumo = 1 if request.form.get("auto_enviar_resumo_interesse") == "1" else 0
    auto_duvidas = 1 if request.form.get("auto_responder_duvidas") == "1" else 0

    nome_remetente = (request.form.get("nome_remetente") or "Palmeira Licita").strip()[:80]
    horario_inicio = (request.form.get("horario_inicio") or "08:30").strip()[:5]
    horario_fim = (request.form.get("horario_fim") or "17:30").strip()[:5]
    intervalo_min = _int_seguro("intervalo_min_minutos", 4, 1, 60)
    intervalo_max = _int_seguro("intervalo_max_minutos", 8, intervalo_min, 120)
    teto_diario = _int_seguro("teto_diario", 15, 1, 200)
    dias_t2 = _int_seguro("dias_follow_t2", 4, 1, 30)
    dias_t3 = _int_seguro("dias_follow_t3", 9, dias_t2 + 1, 60)

    imap_host = (request.form.get("imap_host") or "").strip()
    imap_port = _int_seguro("imap_port", 993, 1, 65535)
    imap_user = (request.form.get("imap_user") or "").strip()
    imap_password_nova = request.form.get("imap_password") or ""
    imap_password = imap_password_nova if imap_password_nova.strip() else (cfg_atual.get("imap_password") or "")

    db.execute(
        """
        UPDATE prospeccao_email_config
        SET ativo = ?,
            imap_ativo = ?,
            imap_host = ?,
            imap_port = ?,
            imap_user = ?,
            imap_password = ?,
            nome_remetente = ?,
            horario_inicio = ?,
            horario_fim = ?,
            intervalo_min_minutos = ?,
            intervalo_max_minutos = ?,
            teto_diario = ?,
            dias_follow_t2 = ?,
            dias_follow_t3 = ?,
            auto_enviar_resumo_interesse = ?,
            auto_responder_duvidas = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = 1
        """,
        (
            ativo,
            imap_ativo,
            imap_host,
            imap_port,
            imap_user,
            imap_password,
            nome_remetente,
            horario_inicio,
            horario_fim,
            intervalo_min,
            intervalo_max,
            teto_diario,
            dias_t2,
            dias_t3,
            auto_resumo,
            auto_duvidas,
        ),
    )
    db.commit()
    flash("Configurações da Prospecção por E-mail salvas com sucesso.", "success")
    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="config"))


@prospeccao_email_bp.route("/prospeccao-email/config/testar-imap", methods=["POST"])
def acao_testar_imap():
    db = get_db()
    criar_tabelas_usuario_conexao(db)

    cfg_email = obter_config_prospeccao_email(db)
    cfg_notif = obter_config_notificacoes(db)
    creds = resolver_credenciais_imap(cfg_email, cfg_notif)

    if not creds["imap_user"] or not creds["imap_password"]:
        flash("Credenciais IMAP/SMTP não encontradas. Salve primeiro em Monitoramento -> Canais.", "error")
        return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="config"))

    mail = None
    try:
        mail = imaplib.IMAP4_SSL(creds["imap_host"], creds["imap_port"], timeout=15)
        mail.login(creds["imap_user"], creds["imap_password"])
        status, total = mail.select("INBOX")
        qtd = total[0].decode(errors="ignore") if (status == "OK" and total) else "?"
        flash(
            f"Conexão IMAP validada com sucesso ({creds['imap_user']} em {creds['imap_host']}:{creds['imap_port']} · {qtd} mensagens na INBOX).",
            "success",
        )
    except Exception as exc:
        flash(f"Falha ao conectar no IMAP ({creds['imap_host']}:{creds['imap_port']}): {exc}", "error")
    finally:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                pass

    return redirect(url_for("prospeccao_email.painel_prospeccao_email", aba="config"))