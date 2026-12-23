# -*- coding: utf-8 -*-
"""
Consolidação multi-anual — o "Painel Geral" do módulo.

Reaproveita exclusivamente os registros já coletados nos blocos anuais
(nenhuma requisição nova à API) e aplica deduplicação por identificador
oficial para não somar a mesma contratação duas vezes.
"""

from datetime import date

from . import config_mercado as cfg
from . import estatistica as est


def _valor(registro):
    try:
        return float(registro.get('valor_total') or 0)
    except (TypeError, ValueError):
        return 0.0


def _quantidade(registro):
    try:
        return float(registro.get('quantidade') or 0)
    except (TypeError, ValueError):
        return 0.0


def chave_unica(registro):
    """
    Identificador oficial da contratação + item, usado na deduplicação
    entre anos e fontes.
    """
    chave = registro.get('chave') or ''
    if chave.startswith(('P:', 'C:')):
        return chave[2:]
    if chave:
        return chave
    return '|'.join(str(registro.get(c) or '') for c in
                    ('numero_contratacao', 'numero_item', 'cnpj_fornecedor', 'data'))


def deduplicar(registros_por_ano):
    """Remove repetições mantendo a primeira ocorrência por chave oficial."""
    vistos = set()
    saida = {}
    duplicados = 0
    for ano in sorted(registros_por_ano.keys()):
        unicos = []
        for registro in registros_por_ano[ano]:
            chave = chave_unica(registro)
            if chave in vistos:
                duplicados += 1
                continue
            vistos.add(chave)
            unicos.append(registro)
        saida[ano] = unicos
    return saida, duplicados


def _crescimento(serie):
    """Variação ano a ano da série consolidada."""
    saida = []
    for anterior, atual in zip(serie, serie[1:]):
        variacao = None
        if anterior['valor'] > 0:
            variacao = round((atual['valor'] / anterior['valor'] - 1) * 100, 2)
        saida.append({
            'de': anterior['ano'],
            'para': atual['ano'],
            'variacao_pct': variacao,
            'variacao_valor': round(atual['valor'] - anterior['valor'], 2),
        })
    return saida


def _direcao(variacoes):
    valores = [v['variacao_pct'] for v in variacoes if v['variacao_pct'] is not None]
    if not valores:
        return {'tendencia': 'indefinida', 'descricao': 'Sem base para comparar os anos.'}
    media = sum(valores) / len(valores)
    if media > 5:
        return {'tendencia': 'crescimento', 'media_pct': round(media, 2),
                'descricao': 'O segmento cresceu, em média, %.1f%% ao ano no período.' % media}
    if media < -5:
        return {'tendencia': 'retracao', 'media_pct': round(media, 2),
                'descricao': 'O segmento recuou, em média, %.1f%% ao ano no período.' % abs(media)}
    return {'tendencia': 'estavel', 'media_pct': round(media, 2),
            'descricao': 'O segmento manteve-se estável (variação média de %.1f%%).' % media}


def consolidar(registros_por_ano, hoje=None):
    """
    Monta o painel geral: totais do período, evolução anual, rankings e
    comparativos entre os anos consultados.
    """
    hoje = hoje or date.today()
    sem_duplicados, duplicados = deduplicar(registros_por_ano)
    todos = [registro for ano in sorted(sem_duplicados) for registro in sem_duplicados[ano]]

    serie = est.serie_quantidade_por_ano(sem_duplicados)
    variacoes = _crescimento(serie)

    indicadores = est.indicadores(todos)
    indicadores['anos_consultados'] = sorted(sem_duplicados.keys(), reverse=True)
    indicadores['registros_duplicados_removidos'] = duplicados

    # Comparativo por ano (valor, itens, ticket, órgãos, fornecedores).
    comparativo = []
    for item in serie:
        registros = sem_duplicados.get(item['ano'], [])
        parciais = est.indicadores(registros)
        comparativo.append({
            'ano': item['ano'],
            'valor': item['valor'],
            'quantidade': item['quantidade'],
            'itens': parciais['itens'],
            'contratacoes': parciais['contratacoes'],
            'ticket_medio': parciais['ticket_medio'],
            'orgaos': parciais['orgaos'],
            'fornecedores': parciais['fornecedores'],
            'estados': parciais['estados'],
            'ano_em_curso': item['ano'] == hoje.year,
        })

    # Sazonalidade agregada (média das frações mensais dos anos completos).
    sazonalidade = _sazonalidade_agregada(sem_duplicados, hoje)

    return {
        'indicadores': indicadores,
        'serie_anual': serie,
        'variacoes': variacoes,
        'direcao': _direcao(variacoes),
        'comparativo': comparativo,
        'sazonalidade': sazonalidade,
        'estados': est.por_estado(todos, limite=10),
        'regioes': est.por_regiao(todos),
        'modalidades': est.por_modalidade(todos),
        'orgaos': est.ranking_orgaos(todos, limite=10),
        'produtos': est.ranking_produtos(todos, limite=10),
        'fornecedores': est.ranking_fornecedores(todos, limite=10),
        'faixas': est.faixas_de_valor(todos),
        'concentracao': est.concentracao(todos),
        'esferas': est.por_esfera(todos),
    }


def _sazonalidade_agregada(registros_por_ano, hoje):
    """Fração média do valor anual contratada em cada mês."""
    somas = [0.0] * 12
    anos_usados = 0
    for ano, registros in registros_por_ano.items():
        if ano == hoje.year:
            continue  # ano incompleto distorceria a média
        total = sum(_valor(r) for r in registros)
        if total <= 0:
            continue
        anos_usados += 1
        for registro in registros:
            data_reg = registro.get('data') or ''
            if len(data_reg) < 7:
                continue
            try:
                mes = int(data_reg[5:7])
            except ValueError:
                continue
            if 1 <= mes <= 12:
                somas[mes - 1] += _valor(registro) / total

    if anos_usados:
        medias = [soma / anos_usados for soma in somas]
    else:
        medias = [0.0] * 12

    total_medio = sum(medias) or 1.0
    percentuais = [round(m / total_medio * 100, 2) for m in medias]

    ordem = sorted(range(12), key=lambda i: percentuais[i], reverse=True)
    return {
        'rotulos': est.MESES_CURTOS,
        'participacao_pct': percentuais,
        'anos_base': anos_usados,
        'meses_fortes': [est.MESES_LONGOS[i] for i in ordem[:3]],
        'meses_fracos': [est.MESES_LONGOS[i] for i in ordem[-2:]],
        'observacao': ('Percentual relativo: quanto cada mês representa do ano médio. '
                       'Base: %d ano(s) completo(s).' % anos_usados),
    }
