import json
from flask import Blueprint, render_template, request, redirect, url_for, flash

from database import get_db
from servicos.qualificador_leads import (
    analisar_cnpj_prospeccao,
    analisar_lote_prospeccao,
    limpar_cnpj,
)

prospeccao_bp = Blueprint('prospeccao', __name__)

STATUS_PROSPECCAO_VALIDOS = [
    'Novo',
    'Contatado',
    'Em Negociação',
    'Convertido',
    'Descartado',
]


def _salvar_resultado_lead(db, res):
    """Insere ou atualiza um lead analisado na tabela leads_prospeccao."""
    clf = res.get('classificacao') or {}
    anos_str = ', '.join(clf.get('anos_ativos') or [])
    contratos_json = json.dumps(res.get('contratos') or [], ensure_ascii=False)
    avisos_json = json.dumps(res.get('avisos') or [], ensure_ascii=False)

    db.execute(
        """
        INSERT INTO leads_prospeccao (
            cnpj, cnpj_formatado, razao_social, nome_fantasia, uf,
            cnae_principal_codigo, cnae_principal_descricao,
            prioridade_ordem, prioridade_codigo, prioridade_rotulo,
            recomendacao, constancia_rotulo, total_contratos, valor_total,
            anos_ativos, meses_ativos, ultima_data, orgaos_distintos,
            contratos_json, avisos_json, consultado_em
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(cnpj) DO UPDATE SET
            cnpj_formatado = excluded.cnpj_formatado,
            razao_social = excluded.razao_social,
            nome_fantasia = excluded.nome_fantasia,
            uf = excluded.uf,
            cnae_principal_codigo = excluded.cnae_principal_codigo,
            cnae_principal_descricao = excluded.cnae_principal_descricao,
            prioridade_ordem = excluded.prioridade_ordem,
            prioridade_codigo = excluded.prioridade_codigo,
            prioridade_rotulo = excluded.prioridade_rotulo,
            recomendacao = excluded.recomendacao,
            constancia_rotulo = excluded.constancia_rotulo,
            total_contratos = excluded.total_contratos,
            valor_total = excluded.valor_total,
            anos_ativos = excluded.anos_ativos,
            meses_ativos = excluded.meses_ativos,
            ultima_data = excluded.ultima_data,
            orgaos_distintos = excluded.orgaos_distintos,
            contratos_json = excluded.contratos_json,
            avisos_json = excluded.avisos_json,
            consultado_em = CURRENT_TIMESTAMP
        """,
        (
            res.get('cnpj'),
            res.get('cnpj_formatado'),
            res.get('razao_social'),
            res.get('nome_fantasia'),
            res.get('uf'),
            res.get('cnae_principal_codigo'),
            res.get('cnae_principal_descricao'),
            int(clf.get('prioridade_ordem') or 2),
            clf.get('prioridade_codigo') or 'VERIFICAR',
            clf.get('prioridade_rotulo') or '',
            clf.get('recomendacao') or '',
            clf.get('constancia_rotulo') or '',
            int(clf.get('total_contratos') or 0),
            float(clf.get('valor_total') or 0.0),
            anos_str,
            int(clf.get('meses_ativos') or 0),
            clf.get('ultima_data') or '',
            int(clf.get('orgaos_distintos') or 0),
            contratos_json,
            avisos_json,
        ),
    )


def _carregar_leads_salvos(db, filtro_prioridade='', filtro_status=''):
    """Carrega leads salvos ordenados da maior prioridade comercial para o fim da fila."""
    clausulas = []
    params = []

    if filtro_prioridade in ('ALTA', 'MEDIA', 'BAIXA', 'VERIFICAR'):
        clausulas.append("prioridade_codigo = ?")
        params.append(filtro_prioridade)

    if filtro_status in STATUS_PROSPECCAO_VALIDOS:
        clausulas.append("status_prospeccao = ?")
        params.append(filtro_status)

    where_sql = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    linhas = db.execute(
        f"""
        SELECT *
        FROM leads_prospeccao
        {where_sql}
        ORDER BY prioridade_ordem ASC, total_contratos ASC, consultado_em DESC
        """,
        params,
    ).fetchall()

    leads = []
    for row in linhas:
        item = dict(row)
        try:
            item['contratos'] = json.loads(item.get('contratos_json') or '[]')
        except Exception:
            item['contratos'] = []
        try:
            item['avisos'] = json.loads(item.get('avisos_json') or '[]')
        except Exception:
            item['avisos'] = []
        leads.append(item)

    return leads


@prospeccao_bp.route('/prospeccao', methods=['GET'])
def painel_prospeccao():
    db = get_db()
    filtro_prioridade = (request.args.get('prioridade') or '').strip().upper()
    filtro_status = (request.args.get('status') or '').strip()

    todos = db.execute(
        "SELECT prioridade_codigo, status_prospeccao FROM leads_prospeccao"
    ).fetchall()

    resumo = {
        'total': len(todos),
        'topo_fila': sum(1 for r in todos if r['prioridade_codigo'] == 'ALTA'),
        'meio_fila': sum(1 for r in todos if r['prioridade_codigo'] == 'MEDIA'),
        'fim_fila': sum(1 for r in todos if r['prioridade_codigo'] == 'BAIXA'),
        'verificar': sum(1 for r in todos if r['prioridade_codigo'] == 'VERIFICAR'),
        'convertidos': sum(1 for r in todos if r['status_prospeccao'] == 'Convertido'),
    }

    leads = _carregar_leads_salvos(
        db,
        filtro_prioridade=filtro_prioridade,
        filtro_status=filtro_status,
    )

    return render_template(
        'prospeccao.html',
        leads=leads,
        resumo=resumo,
        filtro_prioridade=filtro_prioridade,
        filtro_status=filtro_status,
        status_opcoes=STATUS_PROSPECCAO_VALIDOS,
    )


@prospeccao_bp.route('/prospeccao/analisar', methods=['POST'])
def analisar_leads():
    texto_cnpjs = (request.form.get('cnpjs_texto') or '').strip()
    if not texto_cnpjs:
        flash('Informe pelo menos um CNPJ para analisar.', 'warning')
        return redirect(url_for('prospeccao.painel_prospeccao'))

    try:
        anos_retroativos = int(request.form.get('anos_retroativos') or 2)
    except (TypeError, ValueError):
        anos_retroativos = 2
    anos_retroativos = max(1, min(3, anos_retroativos))

    lote = analisar_lote_prospeccao(
        texto_cnpjs,
        anos_retroativos=anos_retroativos,
        limite_lote=20,
    )
    resultados = lote.get('resultados') or []
    resumo = lote.get('resumo') or {}

    if not resultados:
        invalidos = resumo.get('invalidos') or []
        if invalidos:
            flash(
                f"Nenhum CNPJ válido encontrado. Ignorados por erro de dígito: {', '.join(invalidos[:5])}.",
                'error',
            )
        else:
            flash('Nenhum CNPJ válido encontrado no texto informado.', 'warning')
        return redirect(url_for('prospeccao.painel_prospeccao'))

    db = get_db()
    for res in resultados:
        _salvar_resultado_lead(db, res)
    db.commit()

    msg = (
        f"Análise concluída: {resumo.get('total_analisados', 0)} empresa(s) "
        f"({resumo.get('topo_fila', 0)} no Topo da Fila, "
        f"{resumo.get('meio_fila', 0)} Pontuais, "
        f"{resumo.get('fim_fila', 0)} no Fim da Fila)."
    )
    if resumo.get('verificar'):
        msg += f" {resumo['verificar']} precisa(m) de reconsulta por oscilação do PNCP."
    if resumo.get('invalidos'):
        msg += f" {len(resumo['invalidos'])} CNPJ(s) inválido(s) ignorado(s)."
    if resumo.get('excedentes'):
        msg += f" Limite de 20 por lote aplicado ({resumo['excedentes']} restante(s) para o próximo envio)."

    flash(msg, 'success')
    return redirect(url_for('prospeccao.painel_prospeccao'))


@prospeccao_bp.route('/prospeccao/<int:lead_id>/reconsultar', methods=['POST'])
def reconsultar_lead(lead_id):
    db = get_db()
    lead = db.execute(
        "SELECT id, cnpj, razao_social FROM leads_prospeccao WHERE id = ?",
        (lead_id,),
    ).fetchone()
    if not lead:
        flash('Lead não encontrado.', 'error')
        return redirect(url_for('prospeccao.painel_prospeccao'))

    res = analisar_cnpj_prospeccao(lead['cnpj'], anos_retroativos=2)
    if not res.get('ok'):
        flash(res.get('erro') or 'Falha ao reconsultar CNPJ.', 'error')
        return redirect(url_for('prospeccao.painel_prospeccao'))

    _salvar_resultado_lead(db, res)
    db.commit()
    flash(
        f"Reconsulta concluída para {res.get('razao_social')}: "
        f"{res['classificacao']['prioridade_rotulo']}.",
        'success',
    )
    return redirect(url_for('prospeccao.painel_prospeccao'))


@prospeccao_bp.route('/prospeccao/<int:lead_id>/status', methods=['POST'])
def atualizar_status_lead(lead_id):
    db = get_db()
    novo_status = (request.form.get('status_prospeccao') or '').strip()
    observacoes = (request.form.get('observacoes') or '').strip()

    if novo_status not in STATUS_PROSPECCAO_VALIDOS:
        flash('Status de prospecção inválido.', 'error')
        return redirect(url_for('prospeccao.painel_prospeccao'))

    db.execute(
        "UPDATE leads_prospeccao SET status_prospeccao = ?, observacoes = ? WHERE id = ?",
        (novo_status, observacoes, lead_id),
    )
    db.commit()
    flash('Status comercial do lead atualizado.', 'success')
    return redirect(url_for('prospeccao.painel_prospeccao'))


@prospeccao_bp.route('/prospeccao/<int:lead_id>/converter-cliente', methods=['POST'])
def converter_para_cliente(lead_id):
    db = get_db()
    lead = db.execute(
        "SELECT * FROM leads_prospeccao WHERE id = ?",
        (lead_id,),
    ).fetchone()
    if not lead:
        flash('Lead não encontrado.', 'error')
        return redirect(url_for('prospeccao.painel_prospeccao'))

    cnpj_limpo = limpar_cnpj(lead['cnpj'])
    cnpj_fmt = lead['cnpj_formatado'] or cnpj_limpo

    # Evita duplicar se o CNPJ já estiver cadastrado em clientes
    existente = None
    for row in db.execute("SELECT id, cnpj FROM clientes WHERE cnpj IS NOT NULL").fetchall():
        if limpar_cnpj(row['cnpj']) == cnpj_limpo:
            existente = row['id']
            break

    if existente:
        cliente_id = existente
        flash('Esta empresa já estava cadastrada em Clientes. Vinculamos o lead ao cadastro existente.', 'info')
    else:
        cnae_txt = ''
        if lead['cnae_principal_codigo'] or lead['cnae_principal_descricao']:
            cnae_txt = f"{lead['cnae_principal_codigo']} - {lead['cnae_principal_descricao']}".strip(' -')

        cur = db.execute(
            """
            INSERT INTO clientes (nome, empresa, cnpj, uf, cnaes_interesse, status_kanban)
            VALUES (?, ?, ?, ?, ?, 'Fase 01 - Prospecção')
            """,
            (
                lead['nome_fantasia'] or lead['razao_social'] or cnpj_fmt,
                lead['razao_social'] or lead['nome_fantasia'] or '',
                cnpj_fmt,
                lead['uf'] or '',
                cnae_txt,
            ),
        )
        cliente_id = cur.lastrowid
        flash(f"Lead '{lead['razao_social']}' cadastrado como Cliente com sucesso!", 'success')

    db.execute(
        """
        UPDATE leads_prospeccao
        SET status_prospeccao = 'Convertido', cliente_convertido_id = ?
        WHERE id = ?
        """,
        (cliente_id, lead_id),
    )
    db.commit()
    return redirect(url_for('clientes.detalhes_cliente', cliente_id=cliente_id))


@prospeccao_bp.route('/prospeccao/<int:lead_id>/excluir', methods=['POST'])
def excluir_lead(lead_id):
    db = get_db()
    db.execute("DELETE FROM leads_prospeccao WHERE id = ?", (lead_id,))
    db.commit()
    flash('Lead removido da fila de prospecção.', 'success')
    return redirect(url_for('prospeccao.painel_prospeccao'))