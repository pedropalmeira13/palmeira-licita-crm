# -*- coding: utf-8 -*-
"""
Exportação dos registros para CSV e Excel.

Os arquivos carregam a rastreabilidade mínima (fonte, período e data da
consulta) para que o dado possa ser auditado fora do CRM.
"""

import csv
import io
from datetime import datetime

COLUNAS = [
    ('data', 'Data do resultado'),
    ('orgao', 'Órgão contratante'),
    ('unidade', 'Unidade compradora'),
    ('uf', 'UF'),
    ('municipio', 'Município'),
    ('numero_contratacao', 'Nº da contratação'),
    ('numero_controle_pncp', 'Nº de controle PNCP'),
    ('modalidade', 'Modalidade'),
    ('descricao_item', 'Descrição do item'),
    ('quantidade', 'Quantidade'),
    ('unidade_fornecimento', 'Unidade de fornecimento'),
    ('valor_unitario', 'Valor unitário (R$)'),
    ('valor_total', 'Valor total (R$)'),
    ('fornecedor', 'Fornecedor vencedor'),
    ('cnpj_fornecedor', 'CNPJ do fornecedor'),
    ('link', 'Link da contratação'),
    ('fonte', 'Fonte do dado'),
    ('situacao', 'Situação do resultado'),
]


def _formatar_numero(valor, decimais=2):
    if valor in (None, ''):
        return ''
    try:
        return ('%.' + str(decimais) + 'f') % float(valor)
    except (TypeError, ValueError):
        return str(valor)


def _linha(registro):
    saida = []
    for campo, _rotulo in COLUNAS:
        valor = registro.get(campo)
        if campo in ('quantidade', 'valor_unitario', 'valor_total'):
            saida.append(_formatar_numero(valor, 2 if campo != 'quantidade' else 4))
        else:
            saida.append('' if valor is None else str(valor))
    return saida


def nome_arquivo(termo, ano, extensao):
    seguro = ''.join(c if c.isalnum() else '-' for c in (termo or 'mercado')).strip('-')[:40]
    return 'mercado_%s_%s.%s' % (seguro or 'pesquisa', ano or 'geral', extensao)


def para_csv(registros, ano=None, termo=None, metadados=None):
    """CSV com BOM e separador ';' (abre corretamente no Excel em português)."""
    metadados = metadados or {}
    buffer = io.StringIO()
    escritor = csv.writer(buffer, delimiter=';', quoting=csv.QUOTE_MINIMAL, lineterminator='\r\n')

    escritor.writerow(['Módulo MERCADO — Palmeira Licita CRM'])
    if metadados.get('cliente'):
        escritor.writerow(['Relatório para', metadados['cliente']])
    escritor.writerow(['Pesquisa', termo or ''])
    escritor.writerow(['Período', ano or 'consolidado'])
    escritor.writerow(['Exportado em', datetime.now().strftime('%d/%m/%Y %H:%M')])
    escritor.writerow(['Fonte', metadados.get('fonte', 'Compras.gov.br — Dados Abertos')])
    escritor.writerow([])
    escritor.writerow([rotulo for _campo, rotulo in COLUNAS])
    for registro in registros:
        escritor.writerow(_linha(registro))

    return ('\ufeff' + buffer.getvalue()).encode('utf-8')


def para_xlsx(registros, ano=None, termo=None, metadados=None):
    """Planilha com cabeçalho estilizado, filtro e linha de totais."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = 'Mercado %s' % (ano or 'geral')

    verde = '0B2B22'
    ouro = 'C2A263'
    marfim = 'F8F6F0'
    metadados = metadados or {}

    ws['A1'] = 'Módulo MERCADO — Inteligência de Compras Públicas'
    ws['A1'].font = Font(size=14, bold=True, color=verde)
    if metadados.get('cliente'):
        ws['A2'] = 'Relatório para: %s' % metadados['cliente']
        ws['A2'].font = Font(size=10, bold=True, color=ouro)
        ws['A3'] = 'Pesquisa: %s' % (termo or '')
        ws['A4'] = 'Período: %s' % (ano or 'consolidado')
        ws['A5'] = 'Exportado em %s · Fonte: %s' % (
            datetime.now().strftime('%d/%m/%Y %H:%M'),
            metadados.get('fonte', 'Compras.gov.br — Dados Abertos'))
        for linha in range(3, 6):
            ws.cell(row=linha, column=1).font = Font(size=9, color='475569')
    else:
        ws['A2'] = 'Pesquisa: %s' % (termo or '')
        ws['A3'] = 'Período: %s' % (ano or 'consolidado')
        ws['A4'] = 'Exportado em %s · Fonte: %s' % (
            datetime.now().strftime('%d/%m/%Y %H:%M'),
            metadados.get('fonte', 'Compras.gov.br — Dados Abertos'))
        for linha in range(2, 5):
            ws.cell(row=linha, column=1).font = Font(size=9, color='475569')

    linha_cabecalho = 6
    for indice, (_campo, rotulo) in enumerate(COLUNAS, start=1):
        celula = ws.cell(row=linha_cabecalho, column=indice, value=rotulo)
        celula.font = Font(bold=True, color='FFFFFF', size=10)
        celula.fill = PatternFill('solid', fgColor=verde)
        celula.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        celula.border = Border(bottom=Side(style='thin', color=ouro))

    for linha_indice, registro in enumerate(registros, start=linha_cabecalho + 1):
        for coluna_indice, valor in enumerate(_linha(registro), start=1):
            campo = COLUNAS[coluna_indice - 1][0]
            celula = ws.cell(row=linha_indice, column=coluna_indice)
            if campo in ('quantidade', 'valor_unitario', 'valor_total'):
                try:
                    celula.value = float(valor) if valor not in ('', None) else None
                except (TypeError, ValueError):
                    celula.value = valor
                celula.number_format = '#,##0.0000' if campo == 'quantidade' else 'R$ #,##0.00'
                celula.alignment = Alignment(horizontal='right')
            else:
                celula.value = valor
            if linha_indice % 2 == 0:
                celula.fill = PatternFill('solid', fgColor=marfim)

    linha_total = linha_cabecalho + len(registros) + 1
    if registros:
        ws.cell(row=linha_total, column=1, value='TOTAL').font = Font(bold=True, color=verde)
        coluna_qtd = [c for c, _r in COLUNAS].index('quantidade') + 1
        coluna_valor = [c for c, _r in COLUNAS].index('valor_total') + 1
        ws.cell(row=linha_total, column=coluna_qtd,
                value=sum(float(r.get('quantidade') or 0) for r in registros)).number_format = '#,##0.0000'
        celula_total = ws.cell(row=linha_total, column=coluna_valor,
                               value=sum(float(r.get('valor_total') or 0) for r in registros))
        celula_total.number_format = 'R$ #,##0.00'
        celula_total.font = Font(bold=True, color=verde)
        celula_total.fill = PatternFill('solid', fgColor='FDF6E3')

    larguras = {'orgao': 34, 'unidade': 28, 'descricao_item': 46, 'fornecedor': 30,
                'numero_contratacao': 20, 'numero_controle_pncp': 26, 'link': 40,
                'municipio': 18}
    for indice, (campo, rotulo) in enumerate(COLUNAS, start=1):
        ws.column_dimensions[get_column_letter(indice)].width = larguras.get(campo, len(rotulo) + 4)

    ws.freeze_panes = 'A%d' % (linha_cabecalho + 1)
    if registros:
        ws.auto_filter.ref = 'A%d:%s%d' % (
            linha_cabecalho, get_column_letter(len(COLUNAS)), linha_cabecalho + len(registros))

    destino = io.BytesIO()
    wb.save(destino)
    return destino.getvalue()


def para_csv_pca(itens, ano_pca=None):
    buffer = io.StringIO()
    escritor = csv.writer(buffer, delimiter=';', lineterminator='\r\n')
    escritor.writerow(['PCA — Plano de Contratações Anual %s' % (ano_pca or '')])
    escritor.writerow(['Órgão', 'Unidade', 'Classificação', 'Categoria', 'Descrição',
                       'Quantidade', 'Unidade', 'Valor total (R$)', 'Data desejada'])
    for item in itens:
        escritor.writerow([item.get('orgao') or '', item.get('unidade') or '',
                           item.get('nome_classificacao') or item.get('codigo_classificacao') or '',
                           item.get('categoria') or '', item.get('descricao') or '',
                           _formatar_numero(item.get('quantidade')),
                           item.get('unidade_fornecimento') or '',
                           _formatar_numero(item.get('valor_total')),
                           item.get('data_desejada') or ''])
    return ('\ufeff' + buffer.getvalue()).encode('utf-8')
