# -*- coding: utf-8 -*-
"""
Rotas do Módulo MERCADO.

A página (/mercado) é renderizada como as demais telas do CRM (base.html) e
conversa com o backend por uma API JSON interna. Nenhuma rota altera dados do
CRM: todo o módulo vive em instance/mercado.db.
"""

import json
import logging
import re
import threading
import time
from io import BytesIO

import requests as req_lib
from flask import Blueprint, jsonify, render_template, request, send_file

from database import get_db
from servicos.mercado import armazenamento as bd
from servicos.mercado import catalogo
from servicos.mercado import coleta
from servicos.mercado import config_mercado as cfg
from servicos.mercado import consolidacao
from servicos.mercado import dossie
from servicos.mercado import estatistica
from servicos.mercado import executor
from servicos.mercado import exportacao
from servicos.mercado import localidades
from servicos.mercado import oportunidades
from servicos.mercado import pca as pca_mod
from servicos.mercado import previsao

logger = logging.getLogger('mercado.rotas')

mercado_bp = Blueprint('mercado', __name__)


# ---------------------------------------------------------------------------
# FILTROS DE TEMPLATE (usados no dossiê de impressão)
# ---------------------------------------------------------------------------
@mercado_bp.app_template_filter('brl')
def _filtro_brl(valor):
    """R$ 1.234.567,89"""
    try:
        numero = float(valor or 0)
    except (TypeError, ValueError):
        return '—'
    inteiro = ('%.2f' % numero).replace('.', ',')
    parte_inteira, parte_decimal = inteiro.split(',')
    grupos = []
    while len(parte_inteira) > 3:
        grupos.insert(0, parte_inteira[-3:])
        parte_inteira = parte_inteira[:-3]
    grupos.insert(0, parte_inteira)
    return 'R$ ' + '.'.join(grupos) + ',' + parte_decimal


@mercado_bp.app_template_filter('brlcurto')
def _filtro_brl_curto(valor):
    """R$ 1,2 M"""
    try:
        numero = float(valor or 0)
    except (TypeError, ValueError):
        return '—'
    if abs(numero) >= 1e9:
        return ('R$ %.2f Bi' % (numero / 1e9)).replace('.', ',')
    if abs(numero) >= 1e6:
        return ('R$ %.2f M' % (numero / 1e6)).replace('.', ',')
    if abs(numero) >= 1e3:
        return ('R$ %.1f mil' % (numero / 1e3)).replace('.', ',')
    return ('R$ %.0f' % numero).replace('.', ',')


# Cache em memória das análises (invalidado quando o bloco muda ou há curadoria).
_CACHE = {}
_CACHE_LOCK = threading.Lock()

_SYNC_ESTADO = {
    'em_andamento': False, 'mensagem': '', 'concluido': False,
    'erro': None, 'contagens': None, 'iniciado_em': None
}


def _json_novo(dados, status=200):
    return jsonify(dados), status


def _erro(mensagem, status=400, **extra):
    return jsonify({'ok': False, 'erro': mensagem, **extra}), status


def _inteiro(valor, padrao):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return padrao


# ---------------------------------------------------------------------------
# PÁGINA
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado')
def dashboard_mercado():
    contagens = bd.catalogo_contagens()
    try:
        db = get_db()
        clientes = [dict(linha) for linha in db.execute(
            "SELECT id, nome, empresa, palavras_chave, palavras_chave_servicos, "
            "regioes_interesse, raio_prioritario, plano "
            "FROM clientes ORDER BY nome ASC LIMIT 200"
        ).fetchall()]
    except Exception:
        try:
            db = get_db()
            clientes = [dict(linha) for linha in db.execute(
                "SELECT id, nome, empresa, palavras_chave, regioes_interesse "
                "FROM clientes ORDER BY nome ASC LIMIT 200"
            ).fetchall()]
        except Exception:
            clientes = []

    return render_template(
        'mercado.html',
        catalogo_pronto=contagens['pdms'] > 0 and contagens['servicos'] > 0,
        catalogo_contagens=contagens,
        catalogo_atualizado_em=bd.meta_obter('catalogo_atualizado_em'),
        clientes=clientes,
        ano_vigente=coleta.ano_vigente(),
        anos_historicos=cfg.ANOS_HISTORICOS,
        regioes=cfg.REGIOES,
        ufs=cfg.TODAS_UFS,
        filtros_modalidade=cfg.FILTROS_MODALIDADE,
        segmentos_padrao=pca_mod.listar_segmentos_padrao(),
        consultas_recentes=bd.consultas_recentes(6),
        docs_api=cfg.URL_DOCS_API,
        docs_pncp=cfg.URL_DOCS_PNCP,
    )


# ---------------------------------------------------------------------------
# SEGMENTOS DO CLIENTE (para o seletor da página de Mercado)
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado/api/cliente/<int:cliente_id>/segmentos')
def segmentos_do_cliente(cliente_id):
    try:
        db = get_db()
        cliente = db.execute(
            "SELECT id, nome, empresa, palavras_chave, palavras_chave_servicos, "
            "raio_prioritario, plano FROM clientes WHERE id = ?",
            (cliente_id,)
        ).fetchone()
        if not cliente:
            return _erro('Cliente não encontrado.', 404)

        linhas = db.execute(
            """
            SELECT id, nome, ativo, palavras_materiais, palavras_servicos,
                   codigos_pdm, codigos_servico
            FROM cliente_segmentos
            WHERE cliente_id = ?
            ORDER BY ativo DESC, id ASC
            """,
            (cliente_id,)
        ).fetchall()

        segmentos = []
        for row in linhas:
            partes = []
            for campo in (row['palavras_materiais'], row['palavras_servicos']):
                for termo in (campo or '').split(','):
                    t = termo.strip()
                    if t and t not in partes:
                        partes.append(t)
            segmentos.append({
                'id': row['id'],
                'nome': row['nome'],
                'ativo': bool(row['ativo']),
                'palavras_materiais': row['palavras_materiais'] or '',
                'palavras_servicos': row['palavras_servicos'] or '',
                'termos_combinados': ', '.join(partes),
            })

        fallback_partes = []
        for campo in (cliente['palavras_chave'], cliente['palavras_chave_servicos']):
            for termo in (campo or '').split(','):
                t = termo.strip()
                if t and t not in fallback_partes:
                    fallback_partes.append(t)

        return jsonify({
            'ok': True,
            'cliente': {
                'id': cliente['id'],
                'nome': cliente['nome'],
                'empresa': cliente['empresa'],
                'plano': cliente['plano'] or 'Essencial',
                'raio_prioritario': cliente['raio_prioritario'] or '',
            },
            'segmentos': segmentos,
            'fallback_termos': ', '.join(fallback_partes),
        })
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao carregar segmentos do cliente %s', cliente_id)
        return _erro('Falha ao carregar segmentos do cliente: %s' % exc, 500)


# ---------------------------------------------------------------------------
# CATÁLOGO
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado/api/catalogo/status')
def catalogo_status():
    contagens = bd.catalogo_contagens()
    return jsonify({
        'pronto': contagens['pdms'] > 0 and contagens['servicos'] > 0,
        'contagens': contagens,
        'atualizado_em': bd.meta_obter('catalogo_atualizado_em'),
        'sincronizacao': _SYNC_ESTADO,
    })


@mercado_bp.route('/mercado/api/catalogo/sincronizar', methods=['POST'])
def catalogo_sincronizar():
    if _SYNC_ESTADO['em_andamento']:
        return jsonify({'ok': True, 'mensagem': 'Sincronização já em andamento.', **_SYNC_ESTADO})

    _SYNC_ESTADO.update({
        'em_andamento': True, 'concluido': False, 'erro': None,
        'mensagem': 'Iniciando sincronização do catálogo oficial...',
        'iniciado_em': time.time()
    })

    def executar():
        try:
            resultado = catalogo.sincronizar(
                forcar=True,
                ao_progresso=lambda d: _SYNC_ESTADO.update({
                    'mensagem': d.get('mensagem') or 'Página %s de %s' % (
                        d.get('pagina'), d.get('paginas_totais'))
                })
            )
            _SYNC_ESTADO.update({
                'em_andamento': False, 'concluido': True,
                'contagens': resultado['contagens'],
                'mensagem': 'Catálogo atualizado: %d padrões de material e '
                            '%d serviços.' % (
                                resultado['contagens']['pdms'],
                                resultado['contagens']['servicos'])
            })
        except Exception as exc:  # noqa: BLE001
            logger.exception('Falha ao sincronizar catálogo')
            _SYNC_ESTADO.update({
                'em_andamento': False, 'concluido': False,
                'erro': str(exc), 'mensagem': 'Falha na sincronização: %s' % exc
            })

    threading.Thread(target=executar, daemon=True, name='mercado-sync-catalogo').start()
    return jsonify({'ok': True, 'mensagem': 'Sincronização iniciada.', **_SYNC_ESTADO})


@mercado_bp.route('/mercado/api/resolver')
def resolver_termo():
    termo = (request.args.get('termo') or '').strip()
    if len(termo) < 2:
        return _erro('Informe um termo com ao menos 2 caracteres.')

    inicio = time.time()
    try:
        resultado = catalogo.resolver_varios(termo)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao resolver termo')
        return _erro('Falha ao consultar o catálogo local: %s' % exc, 500)

    resultado['tempo_ms'] = int((time.time() - inicio) * 1000)
    resultado['ok'] = True
    return jsonify(resultado)


@mercado_bp.route('/mercado/api/municipios')
def municipios():
    ufs = [u.strip().upper() for u in (request.args.get('ufs') or '').split(',') if u.strip()]
    termo = (request.args.get('q') or '').strip()
    try:
        limite = min(100, max(5, int(request.args.get('limite') or 40)))
    except ValueError:
        limite = 40

    try:
        lista = localidades.buscar(termo, ufs, limite)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao listar municípios')
        return _erro('Falha ao consultar a lista de municípios: %s' % exc, 500)

    return jsonify({'ok': True, 'municipios': lista, 'ufs': ufs, 'termo': termo})


# ---------------------------------------------------------------------------
# PESQUISA
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado/api/pesquisar', methods=['POST'])
def pesquisar():
    dados = request.get_json(silent=True) or {}
    segmento_padrao_id = (dados.get('segmento_padrao') or '').strip() or None
    seg_padrao = pca_mod.obter_segmento_padrao(segmento_padrao_id) if segmento_padrao_id else None

    termo = (dados.get('termo') or '').strip()
    if not termo and seg_padrao:
        termo = ', '.join(seg_padrao.get('termos_busca') or [])
    if len(termo) < 2:
        return _erro('Informe uma palavra-chave ou selecione um segmento padrão.')

    modo_coleta = 'base_local_pncp'
    codigos = []

    # Resolve códigos em silêncio apenas para apoiar buscas livres sem segmento padrão e o PCA local.
    if catalogo.catalogo_pronto():
        try:
            resolucao = catalogo.resolver_varios(termo)
            codigos = resolucao['material'] + resolucao['servico']
        except Exception:
            codigos = []

    filtros = {
        'termo': termo,
        'modo_coleta': modo_coleta,
        'usar_catalogo': False,
        'ufs': [u.upper() for u in (dados.get('ufs') or []) if u],
        'municipios': [m for m in (dados.get('municipios') or []) if m],
        'municipios_codigos': [c for c in (dados.get('municipios_codigos') or [])
                               if str(c).strip().isdigit()],
        'modalidades': dados.get('modalidades') or [],
        'incluir_14133': True,
        'termo_adicional': (dados.get('termo_adicional') or '').strip(),
        'cliente_nome': (dados.get('cliente_nome') or '').strip()[:120] or None,
        'segmento_padrao': seg_padrao['id'] if seg_padrao else None,
        'segmento_nome': (dados.get('segmento_nome') or (seg_padrao['nome'] if seg_padrao else '')).strip()[:120] or None,
        'natureza': (dados.get('natureza') or 'todos').strip().lower(),
        'valor_maximo': None,
    }

    consulta_id = executor.iniciar(termo, codigos, filtros)
    periodos = coleta.periodos_da_consulta()

    return jsonify({
        'ok': True,
        'consulta_id': consulta_id,
        'termo': termo,
        'modo_coleta': modo_coleta,
        'usar_catalogo': False,
        'cliente': filtros['cliente_nome'],
        'segmento': filtros['segmento_nome'],
        'codigos': [],
        'termos': (dados.get('termos') or []),
        'periodos': {
            ano: {
                'inicio': i, 'fim': f,
                'rotulo': coleta.rotulo_bloco(ano),
                'descricao': coleta.descricao_periodo(ano, i, f)
            }
            for ano, (i, f) in periodos.items()
        },
        'filtros': filtros,
    })


@mercado_bp.route('/mercado/api/status/<consulta_id>')
def status_consulta(consulta_id):
    estado = executor.estado(consulta_id)
    if not estado:
        return _erro('Consulta não encontrada.', 404)
    estado['ok'] = True
    return jsonify(estado)


@mercado_bp.route('/mercado/api/cancelar/<consulta_id>', methods=['POST'])
def cancelar_consulta(consulta_id):
    if executor.cancelar(consulta_id):
        return jsonify({'ok': True, 'mensagem': 'Cancelamento solicitado.'})
    return _erro('Consulta não está em execução nesta sessão.', 404)


@mercado_bp.route('/mercado/api/repetir/<consulta_id>/<int:ano>', methods=['POST'])
def repetir_bloco(consulta_id, ano):
    ok, mensagem = executor.repetir_bloco(consulta_id, ano)
    if not ok:
        return _erro(mensagem, 400)
    _invalidar_cache(consulta_id)
    return jsonify({'ok': True, 'mensagem': mensagem})


@mercado_bp.route('/mercado/api/registro/<int:registro_id>/descartar', methods=['POST'])
def descartar_ou_restaurar_registro(registro_id):
    dados = request.get_json(silent=True) or {}
    descartado = bool(dados.get('descartado', True))
    motivo = dados.get('motivo')

    res = bd.alternar_descarte_registro(registro_id, descartado=descartado, motivo=motivo)
    if not res:
        return _erro('Registro não encontrado.', 404)

    _invalidar_cache(res['consulta_id'])
    total_desc_ano = bd.contar_descartados(res['consulta_id'], res['ano'])
    total_desc_geral = bd.contar_descartados(res['consulta_id'])

    return jsonify({
        'ok': True,
        'registro': res,
        'total_descartados_ano': total_desc_ano,
        'total_descartados': total_desc_geral,
    })


# ---------------------------------------------------------------------------
# CACHE DE ANÁLISES
# ---------------------------------------------------------------------------
def _chave_cache(consulta_id, chave):
    blocos = bd.listar_blocos(consulta_id)
    assinatura = tuple((b['ano'], b['status'], b['total_registros'] or 0) for b in blocos)
    try:
        itens_pca = len(bd.carregar_pca(consulta_id))
    except Exception:
        itens_pca = 0
    desc = bd.contar_descartados(consulta_id)
    return (consulta_id, chave, assinatura, itens_pca, desc)


def _invalidar_cache(consulta_id):
    with _CACHE_LOCK:
        for chave in [c for c in _CACHE if c[0] == consulta_id]:
            _CACHE.pop(chave, None)


def _com_cache(consulta_id, chave, fabricar):
    chave_completa = _chave_cache(consulta_id, chave)
    with _CACHE_LOCK:
        if chave_completa in _CACHE:
            return _CACHE[chave_completa]
    valor = fabricar()
    with _CACHE_LOCK:
        if len(_CACHE) > 60:
            _CACHE.clear()
        _CACHE[chave_completa] = valor
    return valor


# ---------------------------------------------------------------------------
# DADOS POR BLOCO
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado/api/bloco/<consulta_id>/<int:ano>')
def dados_bloco(consulta_id, ano):
    bloco = bd.obter_bloco(consulta_id, ano)
    if bloco is None:
        return _erro('Bloco não encontrado.', 404)

    if bloco['status'] not in (executor.CONCLUIDO, executor.PARCIAL):
        return jsonify({
            'ok': True, 'ano': ano, 'status': bloco['status'],
            'mensagem': bloco['erro'] or 'Bloco ainda não concluído.',
            'indicadores': None, 'registros': 0,
        })

    def fabricar():
        registros = bd.carregar_registros(consulta_id, ano)
        resumo = estatistica.resumo(registros, ano)
        meta = bloco.get('meta') or {}
        resumo.update({
            'status': bloco['status'],
            'parcial': bool(bloco['parcial']),
            'erro': bloco['erro'],
            'inicio': bloco['inicio'],
            'fim': bloco['fim'],
            'rotulo': coleta.rotulo_bloco(ano),
            'descricao_periodo': coleta.descricao_periodo(ano, bloco['inicio'], bloco['fim']),
            'concluido_em': bloco['concluido_em'],
            'api_total': bloco['api_total'],
            'total_descartados': bd.contar_descartados(consulta_id, ano),
            'meta': meta,
            'facetas': bd.facetas(consulta_id, ano),
            'fontes': bd.estatisticas_fonte(consulta_id),
            'link_exportacao_csv': '/mercado/api/exportar/%s/%d?formato=csv' % (consulta_id, ano),
            'link_exportacao_xlsx': '/mercado/api/exportar/%s/%d?formato=xlsx' % (consulta_id, ano),
        })
        return resumo

    try:
        payload = _com_cache(consulta_id, 'bloco:%d' % ano, fabricar)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao analisar bloco %s', ano)
        return _erro('Falha ao processar os dados do bloco: %s' % exc, 500)

    payload = dict(payload)
    payload['ok'] = True
    consulta = bd.obter_consulta(consulta_id) or {}
    filtros_c = consulta.get('filtros') or {}
    payload['cliente'] = filtros_c.get('cliente_nome')
    payload['segmento'] = filtros_c.get('segmento_nome')
    payload['termo'] = consulta.get('termo')
    return jsonify(payload)


@mercado_bp.route('/mercado/api/tabela/<consulta_id>/<int:ano>')
def tabela_bloco(consulta_id, ano):
    filtros = {
        'q': request.args.get('q', ''),
        'uf': request.args.get('uf', ''),
        'modalidade': request.args.get('modalidade', ''),
        'municipio': request.args.get('municipio', ''),
        'valor_min': request.args.get('valor_min'),
        'valor_max': request.args.get('valor_max'),
        'data_ini': request.args.get('data_ini'),
        'data_fim': request.args.get('data_fim'),
        'com_link': request.args.get('com_link') in ('1', 'true', 'on'),
        'mostrar_descartados': request.args.get('mostrar_descartados', 'ativos'),
    }
    pagina = _inteiro(request.args.get('pagina'), 1)
    por_pagina = _inteiro(request.args.get('por_pagina'), 25)
    ordenar = request.args.get('ordenar', 'data')
    direcao = request.args.get('direcao', 'desc')

    try:
        resultado = bd.consultar_tabela(consulta_id, ano, filtros, ordenar, direcao, pagina, por_pagina)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao consultar tabela')
        return _erro('Falha ao consultar a tabela: %s' % exc, 500)

    resultado['ok'] = True
    resultado['filtros'] = filtros
    resultado['ordenacao'] = {'coluna': ordenar, 'direcao': direcao}
    return jsonify(resultado)


@mercado_bp.route('/mercado/api/detalhe/<consulta_id>/<int:ano>')
def detalhe_registro(consulta_id, ano):
    chave = request.args.get('chave') or ''
    if not chave:
        return _erro('Informe a chave do registro.')

    registros = [
        r for r in bd.carregar_registros(consulta_id, ano, incluir_descartados=True)
        if r['chave'] == chave
    ]
    if not registros:
        return _erro('Registro não encontrado.', 404)

    registro = registros[0]
    registro['link_pesquisa'] = ('https://dadosabertos.compras.gov.br/swagger-ui/index.html'
                                 if not registro.get('link') else registro['link'])
    registro['ok'] = True
    return jsonify(registro)


@mercado_bp.route('/mercado/api/itens-compra')
def itens_compra_pncp():
    numero = (request.args.get('numero_controle') or '').strip()
    m = re.match(r'^(\d{14})-1-(\d+)/(\d{4})$', numero)
    if not m:
        return _erro(
            'Este registro não possui número de controle de contratação PNCP '
            '(formato CNPJ-1-SEQUENCIAL/ANO) para abertura de itens.', 400
        )

    cnpj, seq_raw, ano = m.group(1), m.group(2), m.group(3)
    sequencial = str(int(seq_raw))
    base = getattr(cfg, 'API_PNCP_INTEGRACAO_BASE', 'https://pncp.gov.br/api/pncp').rstrip('/')
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json',
        'Referer': 'https://pncp.gov.br/',
    }

    url_itens = '%s/v1/orgaos/%s/compras/%s/%s/itens' % (base, cnpj, ano, sequencial)
    try:
        r = req_lib.get(url_itens, params={'pagina': 1, 'tamanhoPagina': 100}, headers=headers, timeout=25)
        if r.status_code != 200:
            return _erro('PNCP retornou HTTP %d ao consultar itens da compra.' % r.status_code, 502)
        dados_itens = r.json()
        lista_itens = dados_itens if isinstance(dados_itens, list) else (dados_itens.get('data') or [])
    except Exception as exc:  # noqa: BLE001
        return _erro('Falha ao consultar itens no PNCP: %s' % exc, 502)

    saida = []
    resultados_consultados = 0
    max_resultados = 30

    sess = req_lib.Session()
    sess.headers.update(headers)
    try:
        for it in lista_itens[:100]:
            num_item = it.get('numeroItem')
            tem_res = bool(it.get('temResultado'))
            fornecedor = None
            qtd_homol = None
            vlr_unit_homol = None
            vlr_total_homol = None
            data_res = None

            if tem_res and num_item is not None and resultados_consultados < max_resultados:
                resultados_consultados += 1
                url_res = '%s/v1/orgaos/%s/compras/%s/%s/itens/%s/resultados' % (
                    base, cnpj, ano, sequencial, num_item
                )
                try:
                    rr = sess.get(url_res, timeout=15)
                    if rr.status_code == 200:
                        res_json = rr.json()
                        lista_res = res_json if isinstance(res_json, list) else (res_json.get('data') or [])
                        validos = [
                            x for x in lista_res
                            if (x.get('situacaoCompraItemResultadoId') in (None, 1))
                            and (x.get('reservaRemanescenteId') in (None, 1))
                        ]
                        if validos:
                            v0 = validos[0]
                            fornecedor = v0.get('nomeRazaoSocialFornecedor')
                            qtd_homol = v0.get('quantidadeHomologada')
                            vlr_unit_homol = v0.get('valorUnitarioHomologado')
                            data_res = (v0.get('dataResultado') or '')[:10] or None
                            if qtd_homol is not None and vlr_unit_homol is not None:
                                vlr_total_homol = round(float(qtd_homol) * float(vlr_unit_homol), 2)
                except Exception:
                    pass

            saida.append({
                'numero_item': num_item,
                'descricao': it.get('descricao') or '',
                'unidade': it.get('unidadeMedida') or '',
                'quantidade_estimada': it.get('quantidade'),
                'valor_total_estimado': it.get('valorTotal'),
                'tem_resultado': tem_res,
                'quantidade_homologada': qtd_homol,
                'valor_unitario_homologado': vlr_unit_homol,
                'valor_total_homologado': vlr_total_homol,
                'fornecedor': fornecedor,
                'data_resultado': data_res,
            })
    finally:
        sess.close()

    return jsonify({
        'ok': True,
        'numero_controle': numero,
        'total_itens': len(lista_itens),
        'exibidos': len(saida),
        'itens': saida,
    })


# ---------------------------------------------------------------------------
# PAINEL GERAL / PREVISÃO / OPORTUNIDADES / PCA
# ---------------------------------------------------------------------------
def _registros_por_ano(consulta_id):
    blocos = [b for b in bd.listar_blocos(consulta_id)
              if b['status'] in (executor.CONCLUIDO, executor.PARCIAL)]
    registros_por_ano = {}
    for bloco in blocos:
        registros_por_ano[bloco['ano']] = bd.carregar_registros(consulta_id, bloco['ano'])
    return registros_por_ano, blocos


@mercado_bp.route('/mercado/api/consolidado/<consulta_id>')
def consolidado(consulta_id):
    try:
        payload = _com_cache(consulta_id, 'consolidado', lambda: consolidacao.consolidar(
            _registros_por_ano(consulta_id)[0]))
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha na consolidação')
        return _erro('Falha ao consolidar os dados: %s' % exc, 500)

    resposta = dict(payload)
    resposta['ok'] = True
    resposta['total_descartados'] = bd.contar_descartados(consulta_id)
    resposta['fonte'] = ('Base local PNCP (itens e resultados homologados), '
                         'sem mistura entre os períodos anuais.')
    return jsonify(resposta)


@mercado_bp.route('/mercado/api/previsao/<consulta_id>')
def previsao_consulta(consulta_id):
    def fabricar():
        registros_por_ano, _blocos = _registros_por_ano(consulta_id)
        vigente = previsao.prever_ano_vigente(registros_por_ano)
        adicional = vigente.get('valor_adicional_potencial') or 0
        dimensoes = previsao.projecoes_por_dimensao(
            registros_por_ano.get(coleta.ano_vigente(), []), adicional)
        itens_pca = bd.carregar_pca(consulta_id)
        resumo_pca = pca_mod.resumir(itens_pca, coleta.ano_vigente() + 1) if itens_pca else {
            'itens': 0, 'valor_total': 0.0, 'orgaos': 0, 'por_orgao': [], 'por_mes': []
        }
        proximo = previsao.prever_proximo_ano(
            resumo_pca, registros_por_ano, hoje=None)
        vigente['pca'] = resumo_pca
        vigente['proximo_ano'] = proximo
        vigente['projecoes'] = dimensoes
        vigente['cruzamento_pca'] = pca_mod.cruzar_planejado_realizado(
            itens_pca, registros_por_ano.get(coleta.ano_vigente(), []),
            ano_pca=coleta.ano_vigente())
        return vigente

    try:
        payload = _com_cache(consulta_id, 'previsao', fabricar)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha na previsão')
        return _erro('Falha ao calcular a previsão: %s' % exc, 500)

    resposta = dict(payload)
    estado_execucao = executor.estado(consulta_id) or {}
    resposta['pca_status'] = estado_execucao.get('pca') or {}
    resposta['ok'] = True
    resposta['atualizado_em'] = time.strftime('%d/%m/%Y %H:%M')
    return jsonify(resposta)


@mercado_bp.route('/mercado/api/oportunidades/<consulta_id>')
def oportunidades_consulta(consulta_id):
    try:
        payload = _com_cache(consulta_id, 'oportunidades', lambda: oportunidades.analisar(
            _registros_por_ano(consulta_id)[0]))
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha na análise de oportunidades')
        return _erro('Falha ao analisar oportunidades: %s' % exc, 500)

    resposta = dict(payload)
    resposta['ok'] = True
    return jsonify(resposta)


@mercado_bp.route('/mercado/api/pca/<consulta_id>')
def pca_consulta(consulta_id):
    itens = bd.carregar_pca(consulta_id)
    ano_alvo = coleta.ano_vigente() + 1
    resumo = pca_mod.resumir(itens, ano_alvo)
    estado = executor.estado(consulta_id) or {}
    status = (estado.get('pca') or {}).get('status')
    if not status or status in ('desconhecido', 'aguardando'):
        status = 'concluido' if itens else ('sem_dados' if not estado.get('pca') else status)
    return jsonify({
        'ok': True,
        'ano_pca': ano_alvo,
        'status': status,
        'mensagem': (estado.get('pca') or {}).get('mensagem'),
        'resumo': resumo,
        'itens': itens[:500],
        'link_pncp': '%s?pagina=1' % cfg.URL_PNCP_PCA,
    })


@mercado_bp.route('/mercado/api/log/<consulta_id>')
def log_consulta(consulta_id):
    return jsonify({
        'ok': True, 'log': bd.listar_log(consulta_id, 120),
        'fontes': bd.estatisticas_fonte(consulta_id),
        'consulta': bd.obter_consulta(consulta_id)
    })


# ---------------------------------------------------------------------------
# EXPORTAÇÃO
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado/api/exportar/<consulta_id>/<ano>')
def exportar(consulta_id, ano):
    formato = (request.args.get('formato') or 'csv').lower()
    consulta = bd.obter_consulta(consulta_id)
    if consulta is None:
        return _erro('Consulta não encontrada.', 404)

    if ano == 'consolidado':
        registros_por_ano, _blocos = _registros_por_ano(consulta_id)
        registros = [r for anos in registros_por_ano.values() for r in anos]
        rotulo_ano = 'consolidado'
    else:
        try:
            ano_int = int(ano)
        except ValueError:
            return _erro('Ano inválido.')
        registros = bd.carregar_registros(consulta_id, ano_int)
        rotulo_ano = str(ano_int)

    if not registros:
        return _erro('Não há registros para exportar neste período.', 404)

    filtros_c = consulta.get('filtros') or {}
    cliente_label = filtros_c.get('cliente_nome')
    if cliente_label and filtros_c.get('segmento_nome'):
        cliente_label = '%s · %s' % (cliente_label, filtros_c.get('segmento_nome'))

    metadados = {
        'fonte': 'Base Local PNCP (itens e resultados homologados) + PCA',
        'cliente': cliente_label,
        'consulta': consulta.get('id'),
    }
    termo = consulta['termo']

    if formato == 'xlsx':
        conteudo = exportacao.para_xlsx(registros, rotulo_ano, termo, metadados)
        nome = exportacao.nome_arquivo(termo, rotulo_ano, 'xlsx')
        mimetype = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        return send_file(BytesIO(conteudo), mimetype=mimetype, as_attachment=True, download_name=nome)

    if formato == 'pca':
        itens = bd.carregar_pca(consulta_id)
        conteudo = exportacao.para_csv_pca(itens, coleta.ano_vigente() + 1)
        nome = exportacao.nome_arquivo('%s-pca' % termo, coleta.ano_vigente() + 1, 'csv')
        return send_file(BytesIO(conteudo), mimetype='text/csv', as_attachment=True, download_name=nome)

    conteudo = exportacao.para_csv(registros, rotulo_ano, termo, metadados)
    nome = exportacao.nome_arquivo(termo, rotulo_ano, 'csv')
    return send_file(BytesIO(conteudo), mimetype='text/csv', as_attachment=True, download_name=nome)


# ---------------------------------------------------------------------------
# METADADOS DA TELA
# ---------------------------------------------------------------------------
@mercado_bp.route('/mercado/imprimir/<consulta_id>')
def imprimir_dossie(consulta_id):
    consulta = bd.obter_consulta(consulta_id)
    if consulta is None:
        return _erro('Consulta não encontrada.', 404)

    try:
        dados = dossie.montar(consulta_id, consulta)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao montar o dossiê')
        return _erro('Falha ao montar o dossiê: %s' % exc, 500)

    if not dados['anos']:
        return _erro('Esta consulta ainda não tem blocos concluídos para o dossiê.', 409)

    return render_template('mercado_dossie.html', **dados)


@mercado_bp.route('/mercado/api/metadados')
def metadados():
    periodos = coleta.periodos_da_consulta()
    return jsonify({
        'ok': True,
        'ano_vigente': coleta.ano_vigente(),
        'periodos': {
            ano: {
                'inicio': inicio, 'fim': fim,
                'rotulo': coleta.rotulo_bloco(ano),
                'descricao': coleta.descricao_periodo(ano, inicio, fim)
            }
            for ano, (inicio, fim) in periodos.items()
        },
        'regioes': cfg.REGIOES,
        'ufs': cfg.TODAS_UFS,
        'filtros_modalidade': cfg.FILTROS_MODALIDADE,
        'limites': {
            'max_codigos_material': cfg.MAX_CODIGOS_MATERIAL,
            'max_codigos_servico': cfg.MAX_CODIGOS_SERVICO,
            'pagina_api': cfg.TAMANHO_PAGINA,
            'max_paginas_fonte': cfg.MAX_PAGINAS_POR_FONTE,
        },
        'fontes': [
            {
                'nome': 'Base Local PNCP (Itens e Resultados)',
                'endpoint': 'instance/base_mercado_pncp.db',
                'uso': 'itens e resultados homologados item a item (2025 em diante)'
            },
            {
                'nome': 'PCA (Plano de Contratações Anual)',
                'endpoint': 'pca/<ano>/*.csv',
                'uso': 'planejamento oficial e cruzamento com realizado'
            },
        ],
        'documentacao': {'compras': cfg.URL_DOCS_API, 'pncp': cfg.URL_DOCS_PNCP},
    })