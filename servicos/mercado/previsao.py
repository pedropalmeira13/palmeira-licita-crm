# -*- coding: utf-8 -*-
"""
Previsão estatística de contratações.

Metodologia (não é regra de três):

1. Sazonalidade empírica — para cada ano-calendário completo calcula-se a
   fração do valor anual já realizada até a mesma data de referência do ano
   vigente ("share de período"). Isso corrige o efeito de compras
   concentradas no fim do exercício.
2. Tendência — combina o crescimento observado no mesmo período (momento
   atual vs. anos anteriores) com a taxa composta dos anos completos.
3. Cenários — o intervalo dos shares históricos (quartis) e o desvio do
   crescimento geram três cenários (conservador, realista, otimista).
4. Incerteza — o grau de confiança depende do número de anos completos
   disponíveis e do coeficiente de variação dos shares.

Com menos de dois anos completos o modelo degrada para uma projeção
proporcional e sinaliza confiança baixa, nunca apresentando o número como
certeza.
"""

import math
from datetime import date

MESES_CURTOS = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun',
                'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']


# ---------------------------------------------------------------------------
# UTILITÁRIOS ESTATÍSTICOS
# ---------------------------------------------------------------------------
def _media(valores):
    valores = [v for v in valores if v is not None]
    if not valores:
        return None
    return sum(valores) / len(valores)


def _desvio(valores):
    valores = [v for v in valores if v is not None]
    if len(valores) < 2:
        return 0.0
    media = sum(valores) / len(valores)
    variancia = sum((v - media) ** 2 for v in valores) / (len(valores) - 1)
    return math.sqrt(variancia)


def _percentil(valores, p):
    valores = sorted(v for v in valores if v is not None)
    if not valores:
        return None
    if len(valores) == 1:
        return valores[0]
    posicao = (len(valores) - 1) * p
    base = int(math.floor(posicao))
    resto = posicao - base
    if base + 1 < len(valores):
        return valores[base] + resto * (valores[base + 1] - valores[base])
    return valores[base]


def _coef_variacao(valores):
    media = _media(valores)
    if not media:
        return None
    return _desvio(valores) / abs(media)


def _soma(registros, campo):
    total = 0.0
    for registro in registros:
        try:
            total += float(registro.get(campo) or 0)
        except (TypeError, ValueError):
            continue
    return total


def _valor(registro):
    return _soma([registro], 'valor_total')


def _quantidade(registro):
    return _soma([registro], 'quantidade')


def _data(registro):
    return registro.get('data') or ''


def _no_periodo(registro, ano, mes_limite, dia_limite):
    data_reg = _data(registro)
    if not data_reg or len(data_reg) < 10:
        return False
    if int(data_reg[:4]) != ano:
        return False
    mes = int(data_reg[5:7])
    dia = int(data_reg[8:10])
    if mes < mes_limite:
        return True
    if mes == mes_limite:
        return dia <= dia_limite
    return False


# ---------------------------------------------------------------------------
# SÉRIE DE REFERÊNCIA
# ---------------------------------------------------------------------------
def _totais_por_ano(registros_por_ano):
    totais = {}
    for ano, registros in registros_por_ano.items():
        totais[ano] = {
            'valor': _soma(registros, 'valor_total'),
            'quantidade': _soma(registros, 'quantidade'),
            'itens': len(registros),
            'contratacoes': len({r.get('numero_contratacao') or r.get('numero_controle_pncp')
                                 or r.get('chave') for r in registros}),
        }
    return totais


def _shares_de_periodo(registros_por_ano, ano_referencia, meses_completos, dia_ref):
    """
    Para cada ano completo, quanto (fração) do total anual já havia sido
    contratado até o mesmo ponto do calendário.
    """
    shares_valor, shares_quantidade, detalhes = [], [], []
    for ano, registros in registros_por_ano.items():
        if ano >= ano_referencia:
            continue
        total_valor = _soma(registros, 'valor_total')
        total_qtd = _soma(registros, 'quantidade')
        if total_valor <= 0:
            continue
        valor_periodo = _soma([r for r in registros if _no_periodo(r, ano, meses_completos, dia_ref)],
                              'valor_total')
        qtd_periodo = _soma([r for r in registros if _no_periodo(r, ano, meses_completos, dia_ref)],
                            'quantidade')
        share = valor_periodo / total_valor
        share_qtd = (qtd_periodo / total_qtd) if total_qtd > 0 else None
        shares_valor.append(share)
        if share_qtd is not None:
            shares_quantidade.append(share_qtd)
        detalhes.append({'ano': ano, 'share': round(share, 4),
                         'valor_periodo': round(valor_periodo, 2),
                         'valor_total': round(total_valor, 2)})
    return shares_valor, shares_quantidade, detalhes


def _crescimento(totais, ano_referencia):
    """Crescimento composto dos anos completos + variação do mesmo período."""
    anos = sorted(a for a in totais if a < ano_referencia and totais[a]['valor'] > 0)
    if len(anos) < 2:
        return None, []
    taxas = []
    for anterior, atual in zip(anos, anos[1:]):
        taxas.append(totais[atual]['valor'] / totais[anterior]['valor'] - 1)
    crescimento = _media(taxas)
    return crescimento, [{'de': a, 'para': b, 'taxa': round(t, 4)}
                         for a, b, t in zip(anos, anos[1:], taxas)]


def _distribuicao_restante(registros_por_ano, ano_referencia, mes_atual):
    """
    Perfil de sazonalidade dos meses ainda não decorridos, normalizado.
    Usado para a previsão mês a mês.
    """
    perfis = []
    for ano, registros in registros_por_ano.items():
        if ano >= ano_referencia:
            continue
        total = _soma(registros, 'valor_total')
        if total <= 0:
            continue
        por_mes = [0.0] * 12
        for registro in registros:
            data_reg = _data(registro)
            if not data_reg or len(data_reg) < 7:
                continue
            try:
                mes = int(data_reg[5:7])
            except ValueError:
                continue
            if 1 <= mes <= 12:
                por_mes[mes - 1] += _valor(registro)
        restante = sum(por_mes[mes_atual:])
        if restante <= 0:
            continue
        perfis.append([v / restante for v in por_mes])

    perfil_medio = []
    for indice in range(12):
        valores = [p[indice] for p in perfis]
        perfil_medio.append(_media(valores) if valores else None)

    # Normaliza apenas os meses futuros para que a soma seja 1.
    futuros = perfil_medio[mes_atual:]
    soma_futuros = sum(v for v in futuros if v) or 0
    if soma_futuros <= 0:
        restantes = 12 - mes_atual
        return [0.0 if i < mes_atual else 1.0 / restantes for i in range(12)], False
    return [0.0 if i < mes_atual else (v or 0) / soma_futuros for i, v in
            enumerate(perfil_medio)], True


def _confianca(anos_completos, shares):
    """Grau de confiança (0-100) e rótulo, a partir da base estatística."""
    if not shares:
        return 10, 'Muito baixa', 'Sem histórico completo: projeção apenas indicativa.'
    coef = _coef_variacao(shares)
    base = min(anos_completos, 3) / 3 * 55          # até 55 pontos por base histórica
    estabilidade = max(0.0, 1 - min(coef or 1, 1)) * 35  # até 35 pontos por regularidade
    pontos = int(round(base + estabilidade + 10))
    pontos = max(5, min(95, pontos))
    if pontos >= 70:
        rotulo = 'Alta'
    elif pontos >= 45:
        rotulo = 'Média'
    else:
        rotulo = 'Baixa'
    return pontos, rotulo, 'Coeficiente de variação dos shares: %.2f' % (coef or 0)


def _cenario(nome, share, crescimento, valor_referencia, quantidade_referencia,
             quantidade_por_valor, premissas, metodologia):
    if share is None or share <= 0:
        share = 0.85
    restante = max(0.0, 1 - share)
    # Trava matemática: o fator de crescimento nunca pode ser negativo,
    # garantindo que o fechamento estimado jamais fique abaixo do já contratado.
    fator_crescimento = max(0.0, 1.0 + crescimento)
    adicional = max(0.0, valor_referencia * (restante / share) * fator_crescimento)
    estimado = max(valor_referencia, valor_referencia + adicional)
    qtd_estimada = None
    if quantidade_referencia and quantidade_por_valor:
        qtd_adicional = max(0.0, quantidade_referencia * (restante / share) * fator_crescimento)
        qtd_estimada = quantidade_referencia + qtd_adicional
    return {
        'cenario': nome,
        'valor_estimado': round(estimado, 2),
        'valor_adicional': round(adicional, 2),
        'quantidade_estimada': round(qtd_estimada, 2) if qtd_estimada else None,
        'share_considerado': round(share, 4),
        'crescimento_considerado': round(crescimento, 4),
        'premissas': premissas,
        'metodologia': metodologia,
    }


# ---------------------------------------------------------------------------
# PREVISÃO DO ANO VIGENTE
# ---------------------------------------------------------------------------
def prever_ano_vigente(registros_por_ano, hoje=None, ano_vigente=None):
    """
    Projeção do fechamento do ano vigente com três cenários.

    registros_por_ano: {ano: [registros]} — inclui o ano vigente (parcial).
    """
    hoje = hoje or date.today()
    ano_vigente = ano_vigente or hoje.year
    registros_atuais = registros_por_ano.get(ano_vigente, [])

    valor_atual = _soma(registros_atuais, 'valor_total')
    quantidade_atual = _soma(registros_atuais, 'quantidade')
    itens_atual = len(registros_atuais)
    contratacoes_atual = len({r.get('numero_contratacao') or r.get('numero_controle_pncp')
                              or r.get('chave') for r in registros_atuais})

    totais = _totais_por_ano(registros_por_ano)
    anos_completos = [a for a in sorted(totais) if a < ano_vigente and totais[a]['valor'] > 0]
    shares, shares_qtd, detalhes_shares = _shares_de_periodo(
        registros_por_ano, ano_vigente, hoje.month, hoje.day)

    crescimento_hist, detalhes_crescimento = _crescimento(totais, ano_vigente)

    # Crescimento do mesmo período (momento atual vs. anos anteriores).
    crescimentos_periodo = []
    for ano in anos_completos:
        registros = registros_por_ano.get(ano, [])
        total_periodo = _soma([r for r in registros if _no_periodo(r, ano, hoje.month, hoje.day)],
                              'valor_total')
        if total_periodo > 0 and valor_atual > 0 and ano == max(anos_completos):
            crescimentos_periodo.append(valor_atual / total_periodo - 1)

    # Trava taxas individuais para impedir que outliers ou anos atípicos explodam os cenários.
    crescimento_hist_lim = None if crescimento_hist is None else max(-0.35, min(0.40, crescimento_hist))
    crescimento_momento_raw = _media(crescimentos_periodo)
    crescimento_momento = None if crescimento_momento_raw is None else max(-0.35, min(0.40, crescimento_momento_raw))

    if crescimento_hist_lim is None and crescimento_momento is None:
        crescimento = 0.0
        base_crescimento = 'sem histórico suficiente — crescimento neutro (0%)'
    elif crescimento_momento is None:
        crescimento = crescimento_hist_lim or 0.0
        base_crescimento = 'taxa anual histórica limitada (-35% a +40%)'
    elif crescimento_hist_lim is None:
        crescimento = crescimento_momento
        base_crescimento = 'variação do mesmo período do ano anterior'
    else:
        crescimento = 0.6 * crescimento_momento + 0.4 * crescimento_hist_lim
        base_crescimento = '60% variação do mesmo período + 40% tendência histórica'
    crescimento = max(-0.35, min(0.40, crescimento))

    # Share de referência e dispersão (limitada para cenários realistas).
    share_medio = _media(shares)
    share_p25 = _percentil(shares, 0.25)
    share_p75 = _percentil(shares, 0.75)
    desvio_crescimento = min(0.25, _desvio([crescimento_hist_lim or 0.0, crescimento_momento or 0.0]))

    if share_medio is None or share_medio <= 0:
        # Sem anos completos: usa proporção simples e sinaliza limitação.
        meses_decorridos = hoje.month
        share_medio = min(0.95, max(0.08, meses_decorridos / 12.0))
        share_p25 = max(0.05, share_medio * 0.85)
        share_p75 = min(0.98, share_medio * 1.15)
        limitacao = ('Não há anos-calendário completos com dados para este segmento. '
                     'A projeção usa apenas a proporção de meses decorridos e deve ser '
                     'tratada como estimativa de baixa confiabilidade.')
    else:
        limitacao = None

    proporcao_quantidade = (quantidade_atual / valor_atual) if valor_atual else None

    avisos = []
    if valor_atual <= 0:
        avisos.append('Não há contratações registradas no ano vigente para este segmento; '
                      'a projeção abaixo considera apenas o comportamento histórico.')
    if len(anos_completos) < 2:
        avisos.append('Base histórica curta (%d ano(s) completo(s)): a projeção tem alta incerteza.'
                      % len(anos_completos))

    metodologia = ('Sazonalidade empírica por share de período + tendência ponderada '
                   '(momento atual e taxa composta). O crescimento é aplicado somente à '
                   'parcela do ano ainda não realizada. Cenários pelas faixas de share '
                   'histórico (quartis) e pela dispersão do crescimento.')

    cenario_realista = _cenario(
        'Realista', share_medio, crescimento, valor_atual, quantidade_atual, proporcao_quantidade,
        premissas=[
            'Share médio de %.1f%% do valor anual já contratado até %s' % (
                (share_medio or 0) * 100, hoje.strftime('%d/%m')),
            'Crescimento aplicado à parcela restante: %.1f%% (%s)' % (crescimento * 100, base_crescimento),
            'Base: %d ano(s) completo(s) com dados oficiais' % len(anos_completos),
        ], metodologia=metodologia)

    cenario_conservador = _cenario(
        'Conservador', share_p75, min(crescimento, 0) - (desvio_crescimento or 0),
        valor_atual, quantidade_atual, proporcao_quantidade,
        premissas=[
            'Share de %.1f%% (quartil superior: compras mais concentradas no início do ano)' % (
                (share_p75 or share_medio or 0) * 100),
            'Crescimento nulo ou negativo: %.1f%%' % ((min(crescimento, 0) - (desvio_crescimento or 0)) * 100),
            'Não considera aceleração de contratações no fim do exercício',
        ], metodologia=metodologia)

    cenario_otimista = _cenario(
        'Otimista', share_p25, max(crescimento, 0) + (desvio_crescimento or 0),
        valor_atual, quantidade_atual, proporcao_quantidade,
        premissas=[
            'Share de %.1f%% (quartil inferior: compras mais distribuídas no ano)' % (
                (share_p25 or share_medio or 0) * 100),
            'Crescimento acelerado: %.1f%%' % ((max(crescimento, 0) + (desvio_crescimento or 0)) * 100),
            'Assume manutenção do ritmo de empenho no fim do exercício',
        ], metodologia=metodologia)

    # Garante ordenação coerente dos cenários.
    cenarios = sorted([cenario_conservador, cenario_realista, cenario_otimista],
                      key=lambda c: c['valor_estimado'])
    cenarios[0]['cenario'] = 'Conservador'
    cenarios[1]['cenario'] = 'Realista'
    cenarios[2]['cenario'] = 'Otimista'

    pontos, rotulo, justificativa = _confianca(len(anos_completos), shares)

    perfil_restante, tem_perfil = _distribuicao_restante(
        registros_por_ano, ano_vigente, hoje.month)

    adicional_realista = cenarios[1]['valor_adicional']
    previsao_mensal = []
    for indice in range(hoje.month, 12):
        previsao_mensal.append({
            'mes': MESES_CURTOS[indice],
            'valor_previsto': round(adicional_realista * perfil_restante[indice], 2),
        })

    return {
        'ano': ano_vigente,
        'data_referencia': hoje.isoformat(),
        'meses_decorridos': hoje.month,
        'valor_contratado': round(valor_atual, 2),
        'quantidade_contratada': round(quantidade_atual, 2),
        'itens_contratados': itens_atual,
        'contratacoes': contratacoes_atual,
        'estimativa_fechamento': cenarios[1]['valor_estimado'],
        'valor_adicional_potencial': round(adicional_realista, 2),
        'quantidade_estimada': cenarios[1]['quantidade_estimada'],
        'cenarios': cenarios,
        'previsao_mensal': previsao_mensal,
        'confianca': {'pontos': pontos, 'rotulo': rotulo, 'justificativa': justificativa},
        'base_estatistica': {
            'anos_completos': anos_completos,
            'shares_periodo': detalhes_shares,
            'share_medio': round(share_medio or 0, 4),
            'share_p25': round(share_p25 or 0, 4),
            'share_p75': round(share_p75 or 0, 4),
            'crescimento_composto': None if crescimento_hist is None else round(crescimento_hist, 4),
            'crescimento_momento': None if crescimento_momento is None else round(crescimento_momento, 4),
            'crescimento_aplicado': round(crescimento, 4),
            'detalhes_crescimento': detalhes_crescimento,
            'tem_perfil_sazonal': tem_perfil,
        },
        'limitacao': limitacao,
        'avisos': avisos,
        'metodologia': metodologia,
        'disclaimer': ('Estimativa estatística. Não representa garantia de contratação futura: '
                       'a decisão de comprar é discricionária de cada órgão.'),
    }


# ---------------------------------------------------------------------------
# PROJEÇÕES POR DIMENSÃO
# ---------------------------------------------------------------------------
def projetar_dimensao(registros_ano_vigente, adicional, chave_nome, chave_id, limite=10):
    """
    Distribui o valor adicional projetado conforme a participação de cada
    dimensão (estado, região, modalidade) no ano vigente.
    """
    mapa = {}
    total = 0.0
    for registro in registros_ano_vigente:
        chave = chave_id(registro)
        item = mapa.setdefault(chave, {'nome': chave_nome(registro), 'valor': 0.0, 'itens': 0})
        valor = _valor(registro)
        item['valor'] += valor
        item['itens'] += 1
        total += valor

    saida = []
    for chave, item in mapa.items():
        participacao = (item['valor'] / total) if total > 0 else 0
        saida.append({
            'chave': str(chave),
            'nome': item['nome'],
            'valor_realizado': round(item['valor'], 2),
            'valor_projetado': round(item['valor'] + adicional * participacao, 2),
            'participacao': round(participacao * 100, 2),
        })
    saida.sort(key=lambda x: x['valor_projetado'], reverse=True)
    return saida[:limite] if limite else saida


def projecoes_por_dimensao(registros_ano_vigente, adicional):
    from . import config_mercado as cfg
    from . import estatistica as est

    return {
        'estados': projetar_dimensao(
            registros_ano_vigente, adicional,
            chave_nome=lambda r: r.get('uf') or 'Não informada',
            chave_id=lambda r: r.get('uf') or 'Não informada'),
        'regioes': projetar_dimensao(
            registros_ano_vigente, adicional,
            chave_nome=lambda r: cfg.regiao_da_uf(r.get('uf')),
            chave_id=lambda r: cfg.regiao_da_uf(r.get('uf'))),
        'modalidades': projetar_dimensao(
            registros_ano_vigente, adicional,
            chave_nome=lambda r: r.get('modalidade_grupo') or 'Não informada',
            chave_id=lambda r: r.get('modalidade_grupo') or 'Não informada'),
        'orgaos': est.ranking_orgaos(registros_ano_vigente, limite=10),
    }


# ---------------------------------------------------------------------------
# PROJEÇÃO DO PRÓXIMO ANO (com PCA oficial)
# ---------------------------------------------------------------------------
def _distribuicao_anual_historica(registros_por_ano, ano_referencia):
    """
    Perfil sazonal completo (Jan–Dez, soma = 1.0) calculado exclusivamente
    sobre os anos-calendário completos anteriores (nunca usa Data Desejada do PCA).
    """
    perfis = []
    for ano, registros in registros_por_ano.items():
        if ano >= ano_referencia:
            continue
        total = _soma(registros, 'valor_total')
        if total <= 0:
            continue
        por_mes = [0.0] * 12
        for registro in registros:
            data_reg = _data(registro)
            if not data_reg or len(data_reg) < 7:
                continue
            try:
                mes = int(data_reg[5:7])
            except ValueError:
                continue
            if 1 <= mes <= 12:
                por_mes[mes - 1] += _valor(registro)
        perfis.append([v / total for v in por_mes])

    if not perfis:
        return [1.0 / 12.0] * 12, False

    perfil_medio = [_media([p[i] for p in perfis]) or 0.0 for i in range(12)]
    soma = sum(perfil_medio) or 0.0
    if soma <= 0:
        return [1.0 / 12.0] * 12, False
    return [v / soma for v in perfil_medio], True


def prever_proximo_ano(pca_resumo, registros_por_ano, hoje=None):
    """
    Projeção do próximo exercício.

    Quando existe PCA (Plano de Contratações Anual) publicado no PNCP para o
    ano-alvo, ele baliza o volume anual junto à tendência histórica.
    A curva mês a mês usa 100% a sazonalidade histórica dos anos anteriores
    (nunca a Data Desejada do PCA).
    """
    hoje = hoje or date.today()
    ano_alvo = hoje.year + 1
    totais = _totais_por_ano(registros_por_ano)
    anos_completos = [a for a in sorted(totais) if a < hoje.year and totais[a]['valor'] > 0]
    valores = [totais[a]['valor'] for a in anos_completos]
    base_historica = _media(valores[-3:]) if valores else 0.0
    crescimento_bruto, _ = _crescimento(totais, hoje.year)
    crescimento = 0.0 if crescimento_bruto is None else max(-0.30, min(0.35, crescimento_bruto))

    planejado = max(0.0, (pca_resumo or {}).get('valor_total') or 0.0)
    itens_plano = (pca_resumo or {}).get('itens') or 0
    tem_pca = planejado > 0
    tendencia = max(0.0, base_historica * (1.0 + crescimento))
    cobertura = (planejado / tendencia) if (tem_pca and tendencia > 0) else None

    if tem_pca and (cobertura is None or cobertura >= 0.5):
        realista = min(tendencia, planejado) if tendencia > 0 else planejado
        conservador = min(realista * 0.75, planejado)
        otimista = planejado
        base = 'PCA publicado no PNCP para %d' % ano_alvo
        observacao = ('O PCA é o teto oficial de planejamento (cobertura estimada de %.1f%% da '
                      'tendência histórica). A tendência indica quanto costuma ser efetivamente '
                      'contratado dentro do plano.' % ((cobertura or 1) * 100))
    elif tem_pca:
        conservador = max(planejado, tendencia * 0.8)
        realista = max(planejado, tendencia)
        otimista = max(planejado, tendencia * 1.2)
        base = 'PCA parcial (%d item(ns)) + tendência histórica' % itens_plano
        observacao = ('O PCA localizado cobre apenas %.1f%% da tendência histórica do segmento, '
                      'ou seja, parte dos órgãos ainda não publicou o plano de %d. Nesse caso o '
                      'plano é usado como piso da projeção, e a tendência histórica define os '
                      'cenários.' % ((cobertura or 0) * 100, ano_alvo))
    else:
        conservador = tendencia * 0.8
        realista = tendencia
        otimista = tendencia * 1.2
        base = 'apenas tendência histórica'
        observacao = ('O PCA de %d ainda não foi localizado no PNCP para os códigos deste '
                      'segmento. A projeção é puramente estatística e deve ser revisada '
                      'quando o plano for publicado.' % ano_alvo)

    perfil_anual, tem_perfil_sazonal = _distribuicao_anual_historica(registros_por_ano, hoje.year)
    previsao_mensal = [
        {
            'mes': MESES_CURTOS[i],
            'valor_previsto': round(realista * perfil_anual[i], 2),
        }
        for i in range(12)
    ]

    return {
        'ano_alvo': ano_alvo,
        'tem_pca': tem_pca,
        'pca_parcial': bool(tem_pca and cobertura is not None and cobertura < 0.5),
        'cobertura_pca_pct': round(cobertura * 100, 2) if cobertura is not None else None,
        'base': base,
        'valor_planejado_pca': round(planejado, 2),
        'itens_planejados_pca': itens_plano,
        'base_historica_media': round(base_historica, 2),
        'crescimento_aplicado': round(crescimento or 0, 4),
        'cenarios': [
            {'cenario': 'Conservador', 'valor_estimado': round(max(0.0, conservador), 2)},
            {'cenario': 'Realista', 'valor_estimado': round(max(0.0, realista), 2)},
            {'cenario': 'Otimista', 'valor_estimado': round(max(0.0, otimista), 2)},
        ],
        'previsao_mensal': previsao_mensal,
        'tem_perfil_sazonal': tem_perfil_sazonal,
        'observacao': observacao,
        'avisos': [] if tem_pca else [
            'PCA %d não publicado/localizado para o segmento pesquisado.' % ano_alvo],
        'disclaimer': ('Projeção baseada em planejamento oficial e comportamento histórico. '
                       'A distribuição mensal utiliza exclusivamente a sazonalidade histórica '
                       'dos anos anteriores (nunca a Data Desejada do PCA).'),
    }