# -*- coding: utf-8 -*-
"""Monta o conteúdo do dossiê de impressão (A4) do Módulo MERCADO."""

import time
from datetime import date

from servicos.mercado import armazenamento as bd
from servicos.mercado import config_mercado as cfg
from servicos.mercado import consolidacao
from servicos.mercado import coleta
from servicos.mercado import estatistica
from servicos.mercado import graficos_svg as svg
from servicos.mercado import oportunidades
from servicos.mercado import pca as pca_mod
from servicos.mercado import previsao


def _br(iso):
    if not iso or len(iso) < 10:
        return iso or ''
    return '%s/%s/%s' % (iso[8:10], iso[5:7], iso[0:4])


def _moeda(valor):
    return svg._fmt_completo(valor)


def _numero(valor, decimais=0):
    try:
        numero = float(valor or 0)
    except (TypeError, ValueError):
        return '—'
    formato = '{:,.%df}' % decimais
    return formato.format(numero).replace(',', 'X').replace('.', ',').replace('X', '.')


def _rotulo_modo_coleta(modo):
    mapa = {
        'base_local_pncp': 'Base Oficial PNCP / Lei 14.133 (Item a Item Homologado)',
        'compras_item': 'Compras.gov.br — Item a Item Oficial (Preços Praticados CATMAT/CATSER)',
        'pncp_itens': 'PNCP Nacional — Abertura Real de Itens e Resultados Homologados',
        'pncp_contratos': 'PNCP Nacional — Contratos e Empenhos por Cabeçalho (com trava de objeto)',
    }
    return mapa.get((modo or '').strip().lower(), 'Dados Oficiais (PNCP / Compras.gov.br)')


def montar(consulta_id, consulta):
    """Reúne todos os números, gráficos, recorte oficial e curadoria do dossiê."""
    blocos = [b for b in bd.listar_blocos(consulta_id)
              if b['status'] in ('concluido', 'parcial')]
    registros_por_ano = {bloco['ano']: bd.carregar_registros(consulta_id, bloco['ano'])
                         for bloco in blocos}
    hoje = date.today()

    anos = []
    total_atipicos_meta = 0
    modo_detectado = None

    for bloco in sorted(blocos, key=lambda b: b['ano'], reverse=True):
        ano = bloco['ano']
        registros = registros_por_ano.get(ano, [])
        resumo = estatistica.resumo(registros, ano, hoje)
        indicadores = resumo['indicadores']
        serie = resumo['serie_mensal']
        meta = bloco.get('meta') or {}

        if not modo_detectado and meta.get('modo_coleta'):
            modo_detectado = meta.get('modo_coleta')
        descartes_meta = meta.get('descartes') or {}
        total_atipicos_meta += int(descartes_meta.get('valor_atipico') or 0)

        anos.append({
            'ano': ano,
            'rotulo': coleta.rotulo_bloco(ano),
            'periodo': coleta.descricao_periodo(ano, bloco['inicio'], bloco['fim']),
            'inicio': _br(bloco['inicio']),
            'fim': _br(bloco['fim']),
            'status': bloco['status'],
            'parcial': bool(bloco['parcial']),
            'concluido_em': bloco['concluido_em'],
            'indicadores': indicadores,
            'kpis': [
                {'titulo': 'Contratações', 'valor': _numero(indicadores['contratacoes'])},
                {'titulo': 'Itens', 'valor': _numero(indicadores['itens'])},
                {'titulo': 'Valor homologado', 'valor': _moeda(indicadores['valor_total']), 'destaque': True},
                {'titulo': 'Ticket médio', 'valor': _moeda(indicadores['ticket_medio'])},
                {'titulo': 'Órgãos', 'valor': _numero(indicadores['orgaos'])},
                {'titulo': 'Fornecedores', 'valor': _numero(indicadores['fornecedores'])},
                {'titulo': 'Estados', 'valor': _numero(indicadores['estados'])},
                {'titulo': 'Unidades', 'valor': _numero(indicadores['quantidade_total'])},
            ],
            'svg_mensal': svg.barras_mensais(serie['valores'], serie['rotulos']),
            'svg_modalidades': svg.rosca(resumo['modalidades']),
            'svg_orgaos': svg.barras_horizontais(resumo['orgaos'], max_itens=6),
            'svg_estados': svg.barras_horizontais(resumo['estados'], max_itens=6, cor=svg.COR_VERDE_CLARO),
            'orgaos': resumo['orgaos'][:6],
            'produtos': resumo['produtos'][:10],
            'modalidades': resumo['modalidades'],
            'estados': resumo['estados'][:8],
            'fornecedores': [
                f for f in estatistica.ranking_fornecedores(registros, limite=10)
                if f.get('nome') and 'nao informado' not in f['nome'].lower()
                and 'não informado' not in f['nome'].lower()
            ][:6],
            'fontes': meta.get('fontes') or {},
            'requisicoes': meta.get('requisicoes'),
            'api_total': bloco.get('api_total'),
            'avisos': (meta.get('avisos') or [])[:4],
            'erros': (meta.get('erros') or [])[:3],
        })

    consolidado = consolidacao.consolidar(registros_por_ano, hoje) if registros_por_ano else None
    if consolidado:
        consolidado['svg_evolucao'] = svg.barras_mensais(
            [item['valor'] for item in consolidado['serie_anual']],
            [str(item['ano']) for item in consolidado['serie_anual']])
        consolidado['svg_regioes'] = svg.barras_horizontais(
            consolidado['regioes'], max_itens=5, cor=svg.COR_OURO)

    itens_pca = bd.carregar_pca(consulta_id)
    resumo_pca = pca_mod.resumir(itens_pca, hoje.year + 1) if itens_pca else \
        {'itens': 0, 'valor_total': 0.0, 'orgaos': 0, 'por_orgao': [], 'por_mes': []}

    vigente = previsao.prever_ano_vigente(registros_por_ano, hoje) if registros_por_ano else None
    if vigente:
        adicional = vigente.get('valor_adicional_potencial') or 0
        vigente['projecoes'] = previsao.projecoes_por_dimensao(
            registros_por_ano.get(hoje.year, []), adicional)
        vigente['proximo_ano'] = previsao.prever_proximo_ano(resumo_pca, registros_por_ano, hoje)
        vigente['cruzamento_pca'] = pca_mod.cruzar_planejado_realizado(
            itens_pca, registros_por_ano.get(hoje.year, []), limite=10,
            ano_pca=hoje.year)

    oportunidades_dados = oportunidades.analisar(registros_por_ano, hoje) if registros_por_ano else None

    filtros = consulta.get('filtros') or {}
    modo_coleta = filtros.get('modo_coleta') or modo_detectado or (
        'compras_item' if filtros.get('usar_catalogo') else 'pncp_contratos'
    )
    rotulos_modalidades = [cfg.FILTROS_MODALIDADE[chave]['rotulo']
                           for chave in (filtros.get('modalidades') or [])
                           if chave in cfg.FILTROS_MODALIDADE]

    resumo_desc = bd.resumo_descartes(consulta_id)
    total_descartados_manuais = resumo_desc['manuais']
    if modo_coleta == 'base_local_pncp' or resumo_desc['automaticos'] > 0:
        total_atipicos_isolados = resumo_desc['automaticos']
    else:
        total_atipicos_isolados = total_atipicos_meta

    recorte = {
        'ufs': filtros.get('ufs') or [],
        'municipios': filtros.get('municipios') or [],
        'modalidades': rotulos_modalidades,
        'incluir_14133': filtros.get('incluir_14133', False),
        'modo_coleta': modo_coleta,
        'modo_coleta_rotulo': _rotulo_modo_coleta(modo_coleta),
        'natureza': filtros.get('natureza') or 'todos',
        'valor_maximo': filtros.get('valor_maximo'),
        'descartados_manuais': total_descartados_manuais,
        'atipicos_isolados': total_atipicos_isolados,
        'tem_curadoria': (total_descartados_manuais > 0 or total_atipicos_isolados > 0),
    }

    cliente_nome = filtros.get('cliente_nome')
    segmento_nome = filtros.get('segmento_nome')
    if cliente_nome and segmento_nome:
        cliente_exibicao = '%s · %s' % (cliente_nome, segmento_nome)
    else:
        cliente_exibicao = cliente_nome

    return {
        'gerado_em': time.strftime('%d/%m/%Y às %H:%M'),
        'consulta_id': consulta_id,
        'termo': consulta.get('termo'),
        'cliente': cliente_exibicao,
        'segmento': segmento_nome,
        'filtros': filtros,
        'recorte': recorte,
        'anos': anos,
        'consolidado': consolidado,
        'previsao': vigente,
        'pca': resumo_pca,
        'pca_itens': itens_pca[:40],
        'oportunidades': oportunidades_dados,
        'hoje': hoje,
        'fontes_api': [cfg.EP_PRECO_MATERIAL, cfg.EP_ITENS_CONTRATACAO, cfg.EP_PCA_PNCP],
        'documentacao': cfg.URL_DOCS_API,
        'total_requisicoes': sum((ano.get('requisicoes') or 0) for ano in anos),
        'total_api': sum((ano.get('api_total') or 0) for ano in anos),
    }