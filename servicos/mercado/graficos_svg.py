# -*- coding: utf-8 -*-
"""
Gráficos em SVG gerados no servidor, para o dossiê de impressão.

O dossiê não usa JavaScript: os gráficos são vetores embutidos no HTML, o que
garante impressão nítida e layout previsível em A4 (o problema das telas
interativas, que dependiam de canvas, era justamente esse).
"""

from html import escape

COR_VERDE = '#0B2B22'
COR_VERDE_CLARO = '#2E6B55'
COR_OURO = '#C2A263'
COR_OURO_CLARO = '#E5CFA0'
COR_CINZA = '#64748B'
COR_LINHA = '#E2E8F0'


def _fmt_valor(valor, moeda=True):
    try:
        numero = float(valor or 0)
    except (TypeError, ValueError):
        return '—'
    if not moeda:
        return ('%.0f' % numero).replace(',', '.')
    if abs(numero) >= 1e9:
        return ('R$ %.2f Bi' % (numero / 1e9)).replace('.', ',')
    if abs(numero) >= 1e6:
        return ('R$ %.2f M' % (numero / 1e6)).replace('.', ',')
    if abs(numero) >= 1e3:
        return ('R$ %.1f mil' % (numero / 1e3)).replace('.', ',')
    return ('R$ %.0f' % numero).replace('.', ',')


def _fmt_completo(valor):
    try:
        numero = float(valor or 0)
    except (TypeError, ValueError):
        return '—'
    inteiro = ('%.2f' % numero).replace('.', ',')
    partes = inteiro.split(',')
    milhar = partes[0]
    grupos = []
    while len(milhar) > 3:
        grupos.insert(0, milhar[-3:])
        milhar = milhar[:-3]
    grupos.insert(0, milhar)
    return 'R$ ' + '.'.join(grupos) + ',' + partes[1]


def _truncar(texto, limite):
    texto = (texto or '').strip()
    if len(texto) <= limite:
        return texto
    return texto[:limite - 1].rstrip() + '…'


def barras_horizontais(itens, largura=520, altura_item=17, max_itens=8,
                       cor=COR_VERDE, moeda=True):
    """
    Lista de barras horizontais com rótulo e valor.

    itens = [{'nome': str, 'valor': float}, ...] (já ordenado)
    """
    dados = [item for item in (itens or []) if item][:max_itens]
    if not dados:
        return ('<div class="sgrafico sgrafico-vazio">Sem dados para este gráfico.</div>')

    maximo = max((abs(float(item.get('valor') or 0)) for item in dados), default=0) or 1.0
    altura = len(dados) * altura_item + 8
    largura_rotulo = int(largura * 0.47)
    largura_barra = largura - largura_rotulo - 86

    partes = ['<svg viewBox="0 0 %d %d" width="100%%" height="%d" '
              'preserveAspectRatio="xMinYMin meet" role="img">' % (largura, altura, altura)]
    for indice, item in enumerate(dados):
        valor = float(item.get('valor') or 0)
        y = indice * altura_item + 4
        comprimento = max(2.0, (abs(valor) / maximo) * largura_barra)
        partes.append(
            '<text x="0" y="%d" font-size="9" fill="%s">%s</text>'
            % (y + 10, '#1E293B', escape(_truncar(item.get('nome'), 46))))
        partes.append(
            '<rect x="%d" y="%d" width="%.1f" height="%d" rx="2" fill="%s"/>'
            % (largura_rotulo, y + 1, comprimento, altura_item - 6, cor))
        partes.append(
            '<text x="%d" y="%d" font-size="9" font-weight="600" fill="%s">%s</text>'
            % (largura_rotulo + comprimento + 5, y + 11, COR_CINZA,
               escape(_fmt_valor(valor, moeda))))
    partes.append('</svg>')
    return ''.join(partes)


def barras_mensais(valores, rotulos, largura=520, altura=165, cor=COR_OURO):
    """Barras verticais (evolução mensal/anual). Ignora None (meses futuros)."""
    valores = list(valores or [])
    rotulos = list(rotulos or [])
    if not valores:
        return '<div class="sgrafico sgrafico-vazio">Sem dados para este gráfico.</div>'

    maximo = max((abs(float(v)) for v in valores if v is not None), default=0) or 1.0
    base_y = altura - 26
    altura_barra = base_y - 14
    margem_x = 8.0
    largura_util = largura - (2 * margem_x)
    passo = largura_util / max(1, len(valores))
    largura_barra = max(6.0, passo * 0.56)

    partes = ['<svg viewBox="0 0 %d %d" width="100%%" height="%d" '
              'preserveAspectRatio="xMinYMin meet" overflow="visible" role="img">' % (largura, altura, altura)]
    partes.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="1"/>'
                  % (margem_x, base_y, largura - margem_x, base_y, COR_LINHA))
    for indice, valor in enumerate(valores):
        x = margem_x + indice * passo + (passo - largura_barra) / 2
        rotulo = rotulos[indice] if indice < len(rotulos) else str(indice + 1)
        partes.append('<text x="%.1f" y="%d" font-size="8.5" fill="%s" text-anchor="middle">%s</text>'
                      % (x + largura_barra / 2, altura - 9, COR_CINZA, escape(str(rotulo))))
        if valor is None:
            partes.append('<text x="%.1f" y="%d" font-size="7" fill="#94A3B8" text-anchor="middle">—</text>'
                          % (x + largura_barra / 2, base_y - 4))
            continue
        altura_atual = max(1.0, (abs(float(valor)) / maximo) * altura_barra)
        partes.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="2" fill="%s"/>'
                      % (x, base_y - altura_atual, largura_barra, altura_atual, cor))
    partes.append('</svg>')
    return ''.join(partes)


def rosca(itens, largura=520, altura=180, max_itens=5):
    """Rosca simples com legenda (distribuição por modalidade/região)."""
    dados = [item for item in (itens or []) if item and float(item.get('valor') or 0) > 0][:max_itens]
    if not dados:
        return '<div class="sgrafico sgrafico-vazio">Sem dados para este gráfico.</div>'

    total = sum(float(item.get('valor') or 0) for item in dados) or 1.0
    cores = [COR_VERDE, COR_OURO, COR_VERDE_CLARO, COR_OURO_CLARO, '#7A5C2E']
    centro_x, centro_y, raio, espessura = 90, altura / 2, 62, 26
    import math
    angulo = -math.pi / 2
    partes = ['<svg viewBox="0 0 %d %d" width="100%%" height="%d" '
              'preserveAspectRatio="xMinYMin meet" role="img">' % (largura, altura, altura)]

    for indice, item in enumerate(dados):
        fracao = float(item.get('valor') or 0) / total
        angulo_fim = angulo + fracao * 2 * math.pi
        x1 = centro_x + raio * math.cos(angulo)
        y1 = centro_y + raio * math.sin(angulo)
        x2 = centro_x + raio * math.cos(angulo_fim)
        y2 = centro_y + raio * math.sin(angulo_fim)
        grande = 1 if fracao > 0.5 else 0
        partes.append(
            '<path d="M %.2f %.2f A %d %d 0 %d 1 %.2f %.2f" fill="none" stroke="%s" stroke-width="%d"/>'
            % (x1, y1, raio, raio, grande, x2, y2, cores[indice % len(cores)], espessura))
        angulo = angulo_fim

    for indice, item in enumerate(dados):
        y = 26 + indice * 22
        partes.append('<rect x="180" y="%d" width="10" height="10" rx="2" fill="%s"/>'
                      % (y - 9, cores[indice % len(cores)]))
        partes.append('<text x="197" y="%d" font-size="9" fill="#1E293B">%s</text>'
                      % (y, escape(_truncar(item.get('nome'), 40))))
        partes.append('<text x="%d" y="%d" font-size="9" font-weight="600" fill="%s" text-anchor="end">%.1f%%</text>'
                      % (largura - 4, y, COR_CINZA,
                         float(item.get('valor') or 0) / total * 100))
    partes.append('</svg>')
    return ''.join(partes)


def kpis(cartoes):
    """Bloco de indicadores em HTML (para o dossiê)."""
    html = ['<div class="skpis">']
    for cartao in cartoes or []:
        html.append(
            '<div class="skpi"><div class="skpi-titulo">%s</div>'
            '<div class="skpi-valor%s">%s</div>%s</div>'
            % (escape(cartao.get('titulo') or ''),
               ' skpi-ouro' if cartao.get('destaque') else '',
               escape(str(cartao.get('valor') or '')),
               ('<div class="skpi-sub">%s</div>' % escape(cartao['sub'])) if cartao.get('sub') else ''))
    html.append('</div>')
    return ''.join(html)
