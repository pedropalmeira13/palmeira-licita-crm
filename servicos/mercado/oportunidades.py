# -*- coding: utf-8 -*-
"""
Análise de oportunidades comerciais.

Cruza os registros dos blocos anuais para responder perguntas de prospecção:
quem compra, quem parou de comprar, onde há demanda, qual o mês de maior
concentração e qual fornecedor vence mais.

A pontuação de oportunidade é transparente: cada critério tem um peso
declarado na resposta, para que o consultor saiba por que um órgão aparece
no topo. Nenhuma oportunidade é tratada como licitação futura confirmada.
"""

from datetime import date

from . import config_mercado as cfg


def _valor(registro):
    try:
        return float(registro.get('valor_total') or 0)
    except (TypeError, ValueError):
        return 0.0


def _orgao(registro):
    return registro.get('orgao') or registro.get('unidade') or 'Órgão não informado'


def _chave_orgao(registro):
    return registro.get('cnpj_orgao') or registro.get('orgao') or registro.get('codigo_uasg') or 'NI'


def _fornecedor(registro):
    return registro.get('fornecedor') or 'Fornecedor não informado'


def _chave_fornecedor(registro):
    return registro.get('cnpj_fornecedor') or registro.get('fornecedor') or 'NI'


PESOS = {
    'recorrencia': 0.30,   # compra em vários anos
    'frequencia': 0.25,    # número de contratações
    'volume': 0.25,        # valor total movimentado
    'inativo_no_ano': 0.20,  # comprava antes e não comprou no ano vigente
}


def _normalizar(valor, maximo):
    if not maximo or maximo <= 0:
        return 0.0
    return min(1.0, valor / maximo)


def _por_orgao(registros_por_ano):
    mapa = {}
    for ano, registros in registros_por_ano.items():
        for registro in registros:
            chave = _chave_orgao(registro)
            item = mapa.setdefault(chave, {
                'chave': str(chave), 'orgao': _orgao(registro),
                'valor': 0.0, 'quantidade': 0.0, 'itens': 0,
                'contratacoes': set(), 'anos': set(), 'anos_valor': {},
                'ufs': set(), 'fornecedores': set(), 'ultima_data': None,
            })
            valor = _valor(registro)
            item['valor'] += valor
            item['quantidade'] += float(registro.get('quantidade') or 0)
            item['itens'] += 1
            item['contratacoes'].add(registro.get('numero_contratacao') or registro.get('chave'))
            item['anos'].add(ano)
            item['anos_valor'][ano] = item['anos_valor'].get(ano, 0.0) + valor
            if registro.get('uf'):
                item['ufs'].add(str(registro['uf']).upper())
            item['fornecedores'].add(_chave_fornecedor(registro))
            data_reg = registro.get('data')
            if data_reg and (item['ultima_data'] is None or data_reg > item['ultima_data']):
                item['ultima_data'] = data_reg
    return mapa


def ranking_oportunidades(registros_por_ano, hoje=None, limite=15):
    """
    Ranking transparente de órgãos compradores.
    """
    hoje = hoje or date.today()
    mapa = _por_orgao(registros_por_ano)

    max_valor = max((i['valor'] for i in mapa.values()), default=0)
    max_contratacoes = max((len(i['contratacoes']) for i in mapa.values()), default=0)
    max_anos = max((len(i['anos']) for i in mapa.values()), default=0) or 1

    saida = []
    for item in mapa.values():
        comprou_no_ano = hoje.year in item['anos']
        pontuacao = (
            PESOS['recorrencia'] * _normalizar(len(item['anos']), max_anos)
            + PESOS['frequencia'] * _normalizar(len(item['contratacoes']), max_contratacoes)
            + PESOS['volume'] * _normalizar(item['valor'], max_valor)
            + PESOS['inativo_no_ano'] * (0.0 if comprou_no_ano else 1.0)
        )
        saida.append({
            'orgao': item['orgao'],
            'chave': item['chave'],
            'valor_total': round(item['valor'], 2),
            'contratacoes': len(item['contratacoes']),
            'itens': item['itens'],
            'anos_com_compra': sorted(item['anos'], reverse=True),
            'comprou_no_ano_vigente': comprou_no_ano,
            'ultima_compra': item['ultima_data'],
            'ufs': sorted(item['ufs']),
            'fornecedores': len(item['fornecedores']),
            'pontuacao': round(pontuacao * 100, 1),
            'situacao': 'Comprador ativo no ano' if comprou_no_ano else 'Comprava antes e ainda não comprou no ano',
        })

    saida.sort(key=lambda x: x['pontuacao'], reverse=True)
    return saida[:limite]


def orgaos_que_pararam(registros_por_ano, hoje=None, limite=15):
    """Órgãos com histórico de compra que ainda não contrataram no ano vigente."""
    hoje = hoje or date.today()
    ranking = ranking_oportunidades(registros_por_ano, hoje, limite=None)
    filtrados = [o for o in ranking if not o['comprou_no_ano_vigente'] and o['valor_total'] > 0]
    filtrados.sort(key=lambda x: x['valor_total'], reverse=True)
    return filtrados[:limite]


def _distribuir(registros, chave_nome, chave_id, limite=None):
    mapa = {}
    for registro in registros:
        chave = chave_id(registro)
        item = mapa.setdefault(chave, {'nome': chave_nome(registro), 'valor': 0.0,
                                       'itens': 0, 'contratacoes': set(), 'orgaos': set()})
        item['valor'] += _valor(registro)
        item['itens'] += 1
        item['contratacoes'].add(registro.get('numero_contratacao') or registro.get('chave'))
        item['orgaos'].add(_chave_orgao(registro))
    saida = [{
        'chave': str(chave),
        'nome': item['nome'],
        'valor': round(item['valor'], 2),
        'itens': item['itens'],
        'contratacoes': len(item['contratacoes']),
        'orgaos': len(item['orgaos']),
    } for chave, item in mapa.items()]
    saida.sort(key=lambda x: x['valor'], reverse=True)
    return saida[:limite] if limite else saida


def demandas_por_estado(registros_por_ano, limite=10):
    todos = [r for ano in registros_por_ano for r in registros_por_ano[ano]]
    return _distribuir(todos,
                       chave_nome=lambda r: r.get('uf') or 'Não informada',
                       chave_id=lambda r: r.get('uf') or 'Não informada',
                       limite=limite)


def demandas_por_regiao(registros_por_ano):
    todos = [r for ano in registros_por_ano for r in registros_por_ano[ano]]
    return _distribuir(todos,
                       chave_nome=lambda r: cfg.regiao_da_uf(r.get('uf')),
                       chave_id=lambda r: cfg.regiao_da_uf(r.get('uf')))


def fornecedores_recorrentes(registros_por_ano, limite=10):
    """Fornecedores que mais venceram no período."""
    mapa = {}
    for ano, registros in registros_por_ano.items():
        for registro in registros:
            chave = _chave_fornecedor(registro)
            item = mapa.setdefault(chave, {'nome': _fornecedor(registro), 'valor': 0.0,
                                           'itens': 0, 'orgaos': set(), 'anos': set(),
                                           'ufs': set()})
            item['valor'] += _valor(registro)
            item['itens'] += 1
            item['orgaos'].add(_chave_orgao(registro))
            item['anos'].add(ano)
            if registro.get('uf'):
                item['ufs'].add(str(registro['uf']).upper())

    saida = []
    for chave, item in mapa.items():
        saida.append({
            'chave': str(chave),
            'nome': item['nome'],
            'valor': round(item['valor'], 2),
            'itens': item['itens'],
            'orgaos': len(item['orgaos']),
            'anos': len(item['anos']),
            'ufs': len(item['ufs']),
        })
    saida.sort(key=lambda x: (x['valor'], x['orgaos']), reverse=True)
    return saida[:limite]


def produtos_em_crescimento(registros_por_ano, limite=10):
    """Produtos/serviços com maior crescimento de demanda no período."""
    por_produto = {}
    for ano, registros in registros_por_ano.items():
        for registro in registros:
            nome = registro.get('pdm_nome') or registro.get('descricao_item') or 'Não classificado'
            chave = registro.get('pdm_codigo') or nome
            item = por_produto.setdefault(str(chave), {'nome': nome, 'anos': {}})
            item['anos'][ano] = item['anos'].get(ano, 0.0) + _valor(registro)

    saida = []
    for chave, item in por_produto.items():
        anos = sorted(item['anos'].keys())
        if len(anos) < 2:
            continue
        primeiro, ultimo = item['anos'][anos[0]], item['anos'][anos[-1]]
        if primeiro <= 0:
            continue
        variacao = (ultimo / primeiro - 1) * 100
        saida.append({
            'chave': chave,
            'nome': item['nome'],
            'valor_primeiro_ano': round(primeiro, 2),
            'valor_ultimo_ano': round(ultimo, 2),
            'variacao_pct': round(variacao, 2),
            'anos': anos,
        })
    saida.sort(key=lambda x: x['variacao_pct'], reverse=True)
    return saida[:limite]


def meses_de_concentracao(registros_por_ano, hoje=None):
    """Meses em que o segmento concentra contratações."""
    from . import estatistica as est
    hoje = hoje or date.today()
    todos = [r for ano in registros_por_ano for r in registros_por_ano[ano]]
    somas = [0.0] * 12
    for registro in todos:
        data_reg = registro.get('data') or ''
        if len(data_reg) < 7:
            continue
        try:
            mes = int(data_reg[5:7])
        except ValueError:
            continue
        if 1 <= mes <= 12:
            somas[mes - 1] += _valor(registro)
    total = sum(somas) or 1.0
    ordem = sorted(range(12), key=lambda i: somas[i], reverse=True)
    return {
        'rotulos': est.MESES_CURTOS,
        'valores': [round(v, 2) for v in somas],
        'participacao_pct': [round(v / total * 100, 2) for v in somas],
        'top_meses': [{'mes': est.MESES_LONGOS[i], 'valor': round(somas[i], 2),
                       'participacao_pct': round(somas[i] / total * 100, 2)} for i in ordem[:3]],
    }


def faixas_contratadas(registros_por_ano):
    from . import estatistica as est
    todos = [r for ano in registros_por_ano for r in registros_por_ano[ano]]
    return est.faixas_de_valor(todos)


def analisar(registros_por_ano, hoje=None, limite=15):
    """Pacote completo da seção de oportunidades."""
    hoje = hoje or date.today()
    return {
        'ranking': ranking_oportunidades(registros_por_ano, hoje, limite),
        'orgaos_inativos_no_ano': orgaos_que_pararam(registros_por_ano, hoje, limite),
        'estados': demandas_por_estado(registros_por_ano, limite=10),
        'regioes': demandas_por_regiao(registros_por_ano),
        'fornecedores': fornecedores_recorrentes(registros_por_ano, limite=10),
        'produtos_crescimento': produtos_em_crescimento(registros_por_ano, limite=10),
        'meses': meses_de_concentracao(registros_por_ano, hoje),
        'faixas': faixas_contratadas(registros_por_ano),
        'criterios': {
            'pesos': PESOS,
            'descricao': ('Pontuação = 30% recorrência (anos com compra) + 25% frequência '
                          '(nº de contratações) + 25% volume financeiro + 20% órgão que '
                          'comprava antes e ainda não comprou no ano vigente. '
                          'Todos os critérios são normalizados pelo maior valor do conjunto.'),
        },
        'disclaimer': ('O ranking indica prioridade de prospecção comercial com base no '
                       'histórico oficial. Não representa licitação futura confirmada nem '
                       'garantia de contratação.'),
    }
