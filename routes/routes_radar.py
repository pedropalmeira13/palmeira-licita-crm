import hashlib
import json
import threading
import time
import uuid

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from database import get_db
from servicos.motor_buscas import (
    REGIOES_UFS,
    importar_licitacao_para_cliente,
    obter_segmentos_cliente,
    varrer_oportunidades_cliente,
)

radar_bp = Blueprint('radar', __name__)

TODOS_ESTADOS = [
    'AC', 'AL', 'AP', 'AM', 'BA', 'CE', 'DF', 'ES', 'GO',
    'MA', 'MT', 'MS', 'MG', 'PA', 'PB', 'PR', 'PE', 'PI',
    'RJ', 'RN', 'RS', 'RO', 'RR', 'SC', 'SP', 'SE', 'TO',
]

# Cache em memória no servidor para evitar estouro do cookie de sessão (~4 KB)
# Estrutura: cache_id -> {'updated_at': float, 'assinatura': str, 'lotes': {...}, 'chaves_vistas': [...], 'proxima_pagina_api': int, 'pagina_exibida': int}
_CACHE_RADAR = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SEGUNDOS = 7200  # 2 horas
_CACHE_MAX_ENTRADAS = 250


def _limpar_cache_expirado(agora=None):
    """Remove entradas expiradas ou excedentes do cache de paginação do Radar."""
    agora = agora or time.time()
    expirados = [
        cid for cid, entry in _CACHE_RADAR.items()
        if (agora - float(entry.get('updated_at') or 0.0)) > _CACHE_TTL_SEGUNDOS
    ]
    for cid in expirados:
        _CACHE_RADAR.pop(cid, None)

    if len(_CACHE_RADAR) > _CACHE_MAX_ENTRADAS:
        ordenados = sorted(
            _CACHE_RADAR.items(),
            key=lambda kv: float(kv[1].get('updated_at') or 0.0)
        )
        excesso = len(_CACHE_RADAR) - _CACHE_MAX_ENTRADAS
        for cid, _ in ordenados[:excesso]:
            _CACHE_RADAR.pop(cid, None)


def _obter_ou_criar_estado_cache(assinatura, forcar_novo=False):
    """Recupera ou inicializa o estado de paginação no cache do servidor."""
    agora = time.time()
    cache_id = session.get('radar_cache_id')

    with _CACHE_LOCK:
        _limpar_cache_expirado(agora)
        estado = _CACHE_RADAR.get(cache_id) if cache_id else None

        if not estado or forcar_novo or estado.get('assinatura') != assinatura:
            novo_id = uuid.uuid4().hex
            estado = {
                'assinatura': assinatura,
                'lotes': {},  # str(pagina_exibida): {'itens': [...], 'meta': {...}}
                'chaves_vistas': [],
                'proxima_pagina_api': 1,
                'pagina_exibida': 1,
                'updated_at': agora,
            }
            _CACHE_RADAR[novo_id] = estado
            session['radar_cache_id'] = novo_id
            return novo_id, estado

        estado['updated_at'] = agora
        return cache_id, estado


def _salvar_estado_cache(cache_id, estado):
    """Atualiza o estado no cache do servidor mantendo apenas um ID curto na sessão."""
    agora = time.time()
    estado['updated_at'] = agora
    with _CACHE_LOCK:
        _limpar_cache_expirado(agora)
        _CACHE_RADAR[cache_id] = estado
    session['radar_cache_id'] = cache_id


def _buscar_clientes_radar(db):
    """Busca clientes com fallback seguro se colunas opcionais não existirem."""
    try:
        linhas = db.execute(
            """
            SELECT id, nome, empresa, cnpj, regioes_interesse, raio_prioritario,
                   valor_minimo, valor_maximo, palavras_chave, palavras_chave_servicos,
                   raio_inviavel, plano, segmentos_adicionais
            FROM clientes
            ORDER BY nome ASC
            """
        ).fetchall()
        return [dict(r) for r in linhas]
    except Exception:
        linhas = db.execute(
            """
            SELECT id, nome, empresa, cnpj, regioes_interesse,
                   valor_minimo, valor_maximo, palavras_chave, raio_inviavel
            FROM clientes
            ORDER BY nome ASC
            """
        ).fetchall()
        return [dict(r) for r in linhas]


def _parse_municipios(raw_json):
    if not raw_json:
        return []
    try:
        dados = json.loads(raw_json)
        if isinstance(dados, list):
            limpos = []
            for item in dados:
                if isinstance(item, dict) and item.get('nome'):
                    limpos.append({
                        'codigo_ibge': str(item.get('codigo_ibge') or item.get('id') or '').strip(),
                        'nome': str(item.get('nome') or '').strip(),
                        'uf': str(item.get('uf') or '').strip().upper()[:2],
                    })
            return limpos
    except Exception:
        pass
    return []


def _assinatura_filtros(cliente_id, filtros):
    payload = json.dumps({
        'cliente_id': cliente_id or 'livre',
        'segmento_id': filtros.get('segmento_id'),
        'termo_pesquisa': filtros.get('termo_pesquisa'),
        'escopo_geo': filtros.get('escopo_geo'),
        'regioes': sorted(filtros.get('regioes') or []),
        'ufs': sorted(filtros.get('ufs') or []),
        'municipios': filtros.get('municipios') or [],
        'ignorar_valor': bool(filtros.get('ignorar_valor')),
        'string_exata': bool(filtros.get('string_exata')),
    }, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(payload.encode('utf-8')).hexdigest()


@radar_bp.route('/radar/api/cliente/<int:cliente_id>/segmentos')
def api_segmentos_cliente(cliente_id):
    """Retorna os segmentos (ativos e inativos) e perfil de busca do cliente."""
    db = get_db()
    clientes = _buscar_clientes_radar(db)
    cliente = next((c for c in clientes if c['id'] == cliente_id), None)
    if not cliente:
        return jsonify({'ok': False, 'erro': 'Cliente não encontrado.'}), 404

    segmentos = obter_segmentos_cliente(db, cliente_id, cliente)
    return jsonify({
        'ok': True,
        'cliente': {
            'id': cliente['id'],
            'nome': cliente.get('nome'),
            'empresa': cliente.get('empresa'),
            'raio_prioritario': cliente.get('raio_prioritario') or cliente.get('regioes_interesse') or '',
            'valor_minimo': cliente.get('valor_minimo') or 0,
            'valor_maximo': cliente.get('valor_maximo') or 0,
        },
        'segmentos': segmentos,
    })


@radar_bp.route('/radar/api/municipios')
def api_municipios_radar():
    """Autocomplete de municípios IBGE reaproveitando servicos.mercado.localidades."""
    termo = (request.args.get('q') or '').strip()
    ufs_param = (request.args.get('ufs') or '').strip()
    ufs = [u.strip().upper() for u in ufs_param.split(',') if len(u.strip()) == 2]
    try:
        from servicos.mercado import localidades
        resultados = localidades.buscar(termo=termo, ufs=ufs, limite=25)
        return jsonify({'ok': True, 'municipios': resultados})
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e), 'municipios': []}), 200


@radar_bp.route('/radar-cnpj', methods=['GET', 'POST'])
def radar_por_cnpj():
    """
    Triagem de oportunidades no PNCP com seleção opcional de Cliente (modo livre
    quando vazio), Segmento, termo editável, filtros geográficos e paginação
    contínua baseada em cache no servidor.
    """
    db = get_db()
    clientes = _buscar_clientes_radar(db)

    origem = request.form if request.method == 'POST' else request.args
    cliente_raw = origem.get('cliente_id') or ''
    cliente_selecionado_id = int(cliente_raw) if str(cliente_raw).isdigit() else ''
    cliente_ativo = (
        next((c for c in clientes if c['id'] == cliente_selecionado_id), None)
        if cliente_selecionado_id
        else None
    )

    segmentos_cliente = (
        obter_segmentos_cliente(db, cliente_ativo['id'], cliente_ativo)
        if cliente_ativo
        else []
    )

    segmento_id = origem.get('segmento_id') or 'todos_ativos'
    termo_pesquisa = (origem.get('termo_pesquisa') or '').strip()
    escopo_geo = origem.get('escopo_geo') or 'brasil'
    regioes_sel = (
        request.form.getlist('regioes')
        if request.method == 'POST'
        else [r.strip() for r in (request.args.get('regioes') or '').split(',') if r.strip()]
    )
    ufs_sel = [
        u.strip().upper()
        for u in (
            request.form.getlist('ufs')
            if request.method == 'POST'
            else (request.args.get('ufs') or '').split(',')
        )
        if len(u.strip()) == 2
    ]
    municipios_sel = _parse_municipios(origem.get('municipios_json'))
    ignorar_valor = origem.get('ignorar_valor') in ('1', 'true', 'on', 'True')
    string_exata = origem.get('string_exata') in ('1', 'true', 'on', 'True')

    acao_pag = (origem.get('acao_pag') or 'nova').strip().lower()
    pagina_alvo_raw = origem.get('pagina_alvo') or '1'
    pagina_alvo = (
        int(pagina_alvo_raw)
        if str(pagina_alvo_raw).isdigit() and int(pagina_alvo_raw) >= 1
        else 1
    )

    oportunidades = []
    meta_busca = {}
    chaves_no_monitoramento = set()
    chaves_ja_importadas = set()

    if cliente_ativo:
        try:
            for r_mon in db.execute(
                "SELECT numero_controle_pncp, url_pncp FROM monitoramento_alertas WHERE cliente_id = ?",
                (cliente_ativo['id'],),
            ).fetchall():
                if r_mon['numero_controle_pncp']:
                    chaves_no_monitoramento.add(str(r_mon['numero_controle_pncp']).strip())
                if r_mon['url_pncp']:
                    chaves_no_monitoramento.add(str(r_mon['url_pncp']).strip())
        except Exception:
            pass

        try:
            for r_imp in db.execute(
                "SELECT proposta_pncp, numero_pregao FROM contratos WHERE cliente_id = ?",
                (cliente_ativo['id'],),
            ).fetchall():
                if r_imp['proposta_pncp']:
                    chaves_ja_importadas.add(str(r_imp['proposta_pncp']).strip())
                if r_imp['numero_pregao']:
                    chaves_ja_importadas.add(str(r_imp['numero_pregao']).strip())
        except Exception:
            pass

    deve_consultar = (request.method == 'POST') or (origem.get('executar') == '1')

    if deve_consultar:
        filtros = {
            'segmento_id': segmento_id,
            'termo_pesquisa': termo_pesquisa,
            'escopo_geo': escopo_geo,
            'regioes': regioes_sel,
            'ufs': ufs_sel,
            'municipios': municipios_sel,
            'ignorar_valor': ignorar_valor,
            'string_exata': string_exata,
        }
        assinatura = _assinatura_filtros(cliente_selecionado_id, filtros)
        cache_id, estado_cache = _obter_ou_criar_estado_cache(
            assinatura, forcar_novo=(acao_pag == 'nova')
        )

        lotes = estado_cache.get('lotes') or {}
        pagina_pedida = pagina_alvo if acao_pag == 'paginar' else 1
        chave_pag = str(pagina_pedida)

        if chave_pag in lotes:
            lote_salvo = lotes[chave_pag]
            oportunidades = lote_salvo.get('itens') or []
            meta_busca = dict(lote_salvo.get('meta') or {})
            meta_busca['pagina_exibida'] = pagina_pedida
            meta_busca['tem_anterior'] = pagina_pedida > 1
            meta_busca['tem_proxima'] = (
                bool(lote_salvo.get('meta', {}).get('tem_proxima'))
                or (str(pagina_pedida + 1) in lotes)
            )
            estado_cache['pagina_exibida'] = pagina_pedida
            _salvar_estado_cache(cache_id, estado_cache)
        else:
            filtros_varredura = dict(filtros)
            filtros_varredura['pagina_api_inicio'] = int(
                estado_cache.get('proxima_pagina_api') or 1
            )
            filtros_varredura['chaves_ja_vistas'] = estado_cache.get('chaves_vistas') or []

            try:
                resultado = varrer_oportunidades_cliente(
                    dict(cliente_ativo) if cliente_ativo else None,
                    db,
                    filtros=filtros_varredura,
                )
                oportunidades = resultado.get('itens') or []
                meta_busca = dict(resultado.get('meta') or {})
                meta_busca['pagina_exibida'] = pagina_pedida
                meta_busca['tem_anterior'] = pagina_pedida > 1

                for op in oportunidades:
                    num_ctrl = str(op.get('numeroControlePNCP') or '').strip()
                    url_op = str(op.get('url_pncp') or '').strip()
                    num_comp = str(op.get('numeroCompra') or '').strip()
                    ano_comp = str(op.get('anoCompra') or '').strip()
                    pregao_comp = f"{num_comp}/{ano_comp}" if (num_comp and ano_comp) else num_comp

                    op['ja_no_monitoramento'] = bool(
                        (num_ctrl and num_ctrl in chaves_no_monitoramento)
                        or (url_op and url_op in chaves_no_monitoramento)
                    )
                    op['ja_importada'] = bool(
                        (url_op and url_op in chaves_ja_importadas)
                        or (num_ctrl and num_ctrl in chaves_ja_importadas)
                        or (pregao_comp and pregao_comp in chaves_ja_importadas)
                    )

                vistas_set = set(estado_cache.get('chaves_vistas') or [])
                for ch in (resultado.get('novas_chaves') or []):
                    vistas_set.add(ch)
                estado_cache['chaves_vistas'] = list(vistas_set)[-3000:]
                estado_cache['proxima_pagina_api'] = int(
                    meta_busca.get('proxima_pagina_api')
                    or (filtros_varredura['pagina_api_inicio'] + 1)
                )
                estado_cache['pagina_exibida'] = pagina_pedida
                lotes[chave_pag] = {'itens': oportunidades, 'meta': meta_busca}
                estado_cache['lotes'] = lotes
                _salvar_estado_cache(cache_id, estado_cache)

                for av in meta_busca.get('avisos') or []:
                    flash(av, 'warning')
                if not oportunidades and not meta_busca.get('avisos'):
                    flash('Nenhuma oportunidade encontrada para os filtros selecionados neste lote.', 'info')
            except Exception as e:
                flash(f'Erro ao consultar o PNCP: {str(e)}', 'error')

    estado_filtros = {
        'segmento_id': segmento_id,
        'termo_pesquisa': termo_pesquisa,
        'escopo_geo': escopo_geo,
        'regioes': regioes_sel,
        'ufs': ufs_sel,
        'municipios': municipios_sel,
        'municipios_json': json.dumps(municipios_sel, ensure_ascii=False),
        'ignorar_valor': ignorar_valor,
        'string_exata': string_exata,
    }

    return render_template(
        'radar_cnpj.html',
        clientes=clientes,
        cliente_selecionado_id=cliente_selecionado_id,
        cliente_ativo=cliente_ativo,
        segmentos_cliente=segmentos_cliente,
        regioes_disponiveis=list(REGIOES_UFS.keys()),
        todos_estados=TODOS_ESTADOS,
        estado_filtros=estado_filtros,
        meta_busca=meta_busca,
        licitacoes=oportunidades,
    )


@radar_bp.route('/radar/importar', methods=['POST'])
def importar_oportunidade():
    """
    Recebe o JSON da licitação escolhida na tela e importa para o perfil do cliente,
    criando as pastas no Google Drive e os alertas na agenda.
    """
    cliente_id = request.form.get('cliente_id')
    dados_json = request.form.get('dados_licitacao')

    if not cliente_id or not dados_json:
        flash('Selecione um cliente para importar a oportunidade.', 'error')
        return redirect(url_for('radar.radar_por_cnpj', cliente_id=cliente_id or ''))

    try:
        dados_licitacao = json.loads(dados_json)
        db = get_db()
        importar_licitacao_para_cliente(cliente_id, dados_licitacao, db)
        flash('✅ Oportunidade importada com sucesso! Pasta no Drive e alertas na agenda foram criados.', 'success')
    except Exception as e:
        flash(f'Erro ao importar licitação: {str(e)}', 'error')

    return redirect(url_for('radar.radar_por_cnpj', cliente_id=cliente_id))