# -*- coding: utf-8 -*-
"""
Indicadores, séries e rankings de um conjunto de registros.

Não consulta a API: trabalha exclusivamente sobre os registros já coletados,
garantindo que os números da interface sejam reproduzíveis e auditáveis.
"""

from collections import defaultdict
from datetime import date

from . import config_mercado as cfg

MESES_CURTOS = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun',
                'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']

MESES_LONGOS = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
                'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro']


def _valor(registro):
    bruto = registro.get('valor_total')
    try:
        return float(bruto) if bruto is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _quantidade(registro):
    bruto = registro.get('quantidade')
    try:
        return float(bruto) if bruto is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _chave_contratacao(registro):
    return (registro.get('numero_contratacao')
            or registro.get('numero_controle_pncp')
            or registro.get('chave'))


def _chave_orgao(registro):
    return (registro.get('cnpj_orgao') or registro.get('orgao')
            or registro.get('codigo_uasg') or 'Não informado')


def _chave_fornecedor(registro):
    return (registro.get('cnpj_fornecedor') or registro.get('fornecedor') or 'Não informado')


def _nome_orgao(registro):
    return (registro.get('orgao') or registro.get('unidade') or 'Órgão não informado')


def _nome_fornecedor(registro):
    return registro.get('fornecedor') or 'Fornecedor não informado'


def _nome_produto(registro):
    nome = (registro.get('pdm_nome') or registro.get('descricao_item')
            or registro.get('classe_nome') or 'Item não classificado')
    limpo = str(nome).strip().rstrip('.,;:-').strip()
    return limpo or 'Item não classificado'


def _rotulo_uf(uf):
    return uf or 'Não informada'


def indicadores(registros, meses_decorridos=None):
    """KPIs principais do bloco."""
    total = sum(_valor(r) for r in registros)
    quantidade = sum(_quantidade(r) for r in registros)
    contratacoes = {_chave_contratacao(r) for r in registros}
    orgaos = {_chave_orgao(r) for r in registros}
    fornecedores = {_chave_fornecedor(r) for r in registros}
    estados = {(r.get('uf') or '').upper() for r in registros if r.get('uf')}
    municipios = {(r.get('codigo_municipio') or r.get('municipio'))
                  for r in registros if r.get('municipio')}
    com_link = sum(1 for r in registros if r.get('link'))

    numero_contratacoes = len(contratacoes)
    ticket = round(total / numero_contratacoes, 2) if numero_contratacoes else 0.0

    return {
        'registros': len(registros),
        'contratacoes': numero_contratacoes,
        'itens': len(registros),
        'valor_total': round(total, 2),
        'quantidade_total': round(quantidade, 2),
        'ticket_medio': ticket,
        'orgaos': len(orgaos),
        'fornecedores': len(fornecedores),
        'estados': len(estados),
        'municipios': len(municipios),
        'com_link_pncp': com_link,
    }


def serie_mensal(registros, ano, hoje=None):
    """
    Série mensal de valor e quantidade.

    Meses futuros do ano vigente aparecem como None (não como zero), para não
    sugerir queda de contratação onde ainda não há dado disponível.
    """
    hoje = hoje or date.today()
    valores = [0.0] * 12
    quantidades = [0.0] * 12
    contagens = [0] * 12
    for registro in registros:
        data_reg = registro.get('data')
        if not data_reg or len(data_reg) < 7:
            continue
        try:
            mes = int(data_reg[5:7])
        except ValueError:
            continue
        if 1 <= mes <= 12:
            valores[mes - 1] += _valor(registro)
            quantidades[mes - 1] += _quantidade(registro)
            contagens[mes - 1] += 1

    limite = hoje.month if ano == hoje.year else 12
    return {
        'rotulos': MESES_CURTOS,
        'rotulos_longos': MESES_LONGOS,
        'valores': [round(v, 2) if i < limite else None for i, v in enumerate(valores)],
        'quantidades': [round(q, 2) if i < limite else None for i, q in enumerate(quantidades)],
        'contagens': [c if i < limite else None for i, c in enumerate(contagens)],
        'meses_com_dados': limite,
        'valores_brutos': [round(v, 2) for v in valores],
    }


def _distribuir(registros, chave_nome, chave_id=None, limite=None):
    mapa = {}
    for registro in registros:
        chave = chave_id(registro) if chave_id else chave_nome(registro)
        item = mapa.setdefault(chave, {'nome': chave_nome(registro), 'valor': 0.0,
                                       'quantidade': 0.0, 'itens': 0,
                                       'contratacoes': set()})
        item['valor'] += _valor(registro)
        item['quantidade'] += _quantidade(registro)
        item['itens'] += 1
        item['contratacoes'].add(_chave_contratacao(registro))

    saida = []
    for chave, item in mapa.items():
        saida.append({
            'chave': str(chave),
            'nome': item['nome'],
            'valor': round(item['valor'], 2),
            'quantidade': round(item['quantidade'], 2),
            'itens': item['itens'],
            'contratacoes': len(item['contratacoes']),
        })
    saida.sort(key=lambda x: x['valor'], reverse=True)
    total = sum(i['valor'] for i in saida) or 1.0
    for item in saida:
        item['participacao'] = round(item['valor'] / total * 100, 2)
    if limite:
        return saida[:limite]
    return saida


def por_modalidade(registros, limite=None):
    return _distribuir(registros,
                       chave_nome=lambda r: r.get('modalidade_grupo') or 'Não informada',
                       chave_id=lambda r: r.get('modalidade_grupo') or 'Não informada',
                       limite=limite)


def por_regiao(registros, limite=None):
    return _distribuir(registros,
                       chave_nome=lambda r: cfg.regiao_da_uf(r.get('uf')),
                       chave_id=lambda r: cfg.regiao_da_uf(r.get('uf')),
                       limite=limite)


def por_estado(registros, limite=None):
    return _distribuir(registros,
                       chave_nome=lambda r: _rotulo_uf(r.get('uf')),
                       chave_id=lambda r: _rotulo_uf(r.get('uf')),
                       limite=limite)


def por_municipio(registros, limite=15):
    return _distribuir(registros,
                       chave_nome=lambda r: r.get('municipio') or 'Não informado',
                       chave_id=lambda r: (r.get('codigo_municipio') or r.get('municipio')
                                           or 'Não informado'),
                       limite=limite)


def ranking_orgaos(registros, limite=10):
    return _distribuir(registros,
                       chave_nome=_nome_orgao,
                       chave_id=_chave_orgao,
                       limite=limite)


def ranking_produtos(registros, limite=10):
    """
    Ranking de produtos/serviços.

    Agrupa pelo nome normalizado para não separar o mesmo item por variação de
    pontuação no cadastro (ex.: "ÓLEO LUBRIFICANTE" e "ÓLEO LUBRIFICANTE.").
    """
    from .catalogo import normalizar

    return _distribuir(registros,
                       chave_nome=_nome_produto,
                       chave_id=lambda r: normalizar(_nome_produto(r)) or 'nao-classificado',
                       limite=limite)


def ranking_fornecedores(registros, limite=10):
    return _distribuir(registros,
                       chave_nome=_nome_fornecedor,
                       chave_id=_chave_fornecedor,
                       limite=limite)


def por_porte_fornecedor(registros):
    return _distribuir(registros,
                       chave_nome=lambda r: r.get('porte_fornecedor') or 'Não informado',
                       chave_id=lambda r: r.get('porte_fornecedor') or 'Não informado')


def por_esfera(registros):
    mapa = {'F': 'Federal', 'E': 'Estadual', 'M': 'Municipal', 'D': 'Distrital'}
    return _distribuir(registros,
                       chave_nome=lambda r: mapa.get((r.get('esfera') or '').upper(), 'Não informada'),
                       chave_id=lambda r: mapa.get((r.get('esfera') or '').upper(), 'Não informada'))


def faixas_de_valor(registros):
    """Distribuição por faixas de valor do item contratado."""
    faixas = [
        ('Até R$ 1 mil', 0, 1000),
        ('R$ 1 mil a R$ 10 mil', 1000, 10000),
        ('R$ 10 mil a R$ 50 mil', 10000, 50000),
        ('R$ 50 mil a R$ 200 mil', 50000, 200000),
        ('R$ 200 mil a R$ 1 mi', 200000, 1000000),
        ('Acima de R$ 1 mi', 1000000, float('inf')),
    ]
    saida = []
    for rotulo, minimo, maximo in faixas:
        selecionados = [r for r in registros if minimo <= _valor(r) < maximo]
        saida.append({
            'faixa': rotulo,
            'itens': len(selecionados),
            'valor': round(sum(_valor(r) for r in selecionados), 2),
        })
    return saida


def concentracao(registros):
    """Grau de concentração do mercado (top 5 órgãos e top 5 fornecedores)."""
    def _hhi(lista):
        total = sum(i['valor'] for i in lista) or 1.0
        return round(sum((i['valor'] / total * 100) ** 2 for i in lista), 1)

    orgaos = _distribuir(registros, chave_nome=_nome_orgao, chave_id=_chave_orgao)
    fornecedores = _distribuir(registros, chave_nome=_nome_fornecedor, chave_id=_chave_fornecedor)

    def _top(lista, n=5):
        total = sum(i['valor'] for i in lista) or 1.0
        return round(sum(i['valor'] for i in lista[:n]) / total * 100, 2)

    return {
        'top5_orgaos_pct': _top(orgaos),
        'top5_fornecedores_pct': _top(fornecedores),
        'hhi_orgaos': _hhi(orgaos),
        'hhi_fornecedores': _hhi(fornecedores),
        'orgaos_distintos': len(orgaos),
        'fornecedores_distintos': len(fornecedores),
    }


def serie_quantidade_por_ano(registros_por_ano):
    """Quantidade contratada por ano (para a consolidação)."""
    saida = []
    for ano in sorted(registros_por_ano.keys()):
        registros = registros_por_ano[ano]
        saida.append({
            'ano': ano,
            'valor': round(sum(_valor(r) for r in registros), 2),
            'quantidade': round(sum(_quantidade(r) for r in registros), 2),
            'itens': len(registros),
            'contratacoes': len({_chave_contratacao(r) for r in registros}),
        })
    return saida


def resumo(registros, ano, hoje=None):
    """Pacote completo de análise do bloco anual."""
    return {
        'ano': ano,
        'indicadores': indicadores(registros),
        'serie_mensal': serie_mensal(registros, ano, hoje),
        'modalidades': por_modalidade(registros),
        'regioes': por_regiao(registros),
        'estados': por_estado(registros),
        'municipios': por_municipio(registros),
        'orgaos': ranking_orgaos(registros),
        'produtos': ranking_produtos(registros),
        'fornecedores': ranking_fornecedores(registros),
        'portes': por_porte_fornecedor(registros),
        'esferas': por_esfera(registros),
        'faixas': faixas_de_valor(registros),
        'concentracao': concentracao(registros),
    }
