# -*- coding: utf-8 -*-
"""
Abertura real de itens e resultados homologados de compras no PNCP
com cache local em SQLite (instance/mercado.db).

Endpoints públicos oficiais (pncp_servicos_api_docs.json):
- GET https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens
- GET https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens/{numeroItem}/resultados
"""

import logging
import re
import threading
import time

import requests
from requests.adapters import HTTPAdapter

from . import armazenamento as bd
from . import catalogo

logger = logging.getLogger('mercado.itens_pncp')

URL_ITENS = 'https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens'
URL_RESULTADOS = (
    'https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens/{numero_item}/resultados'
)

HEADERS_PNCP = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    ),
    'Accept': 'application/json',
    'Referer': 'https://pncp.gov.br/',
}

_thread_local = threading.local()


def _sessao():
    sess = getattr(_thread_local, 'pncp_itens_sess', None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10)
        sess.mount('https://', adapter)
        sess.mount('http://', adapter)
        sess.headers.update(HEADERS_PNCP)
        _thread_local.pncp_itens_sess = sess
    return sess


def _numero(valor):
    if valor in (None, '', ' '):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).strip()
    if ',' in txt and '.' in txt:
        txt = txt.replace('.', '').replace(',', '.')
    elif ',' in txt:
        txt = txt.replace(',', '.')
    try:
        return float(txt)
    except (TypeError, ValueError):
        return None


def extrair_identificador_compra(item_ou_controle):
    """
    Extrai (cnpj, ano, sequencial) de um dicionário de compra/edital ou
    de uma string numero_controle_pncp no padrão CNPJ-1-SEQUENCIAL/ANO.
    """
    if isinstance(item_ou_controle, str):
        texto = item_ou_controle.strip()
        m = re.search(r'(\d{14})-1-(\d+)/(\d{4})', texto)
        if m:
            return m.group(1), int(m.group(3)), int(m.group(2))
        return None

    if not isinstance(item_ou_controle, dict):
        return None

    ctrl = (
        item_ou_controle.get('numero_controle_pncp')
        or item_ou_controle.get('numeroControlePNCP')
        or item_ou_controle.get('numeroControlePNCPCompra')
        or ''
    )
    if ctrl:
        achou = extrair_identificador_compra(str(ctrl))
        if achou:
            return achou

    cnpj = re.sub(
        r'\D',
        '',
        str(
            item_ou_controle.get('orgao_cnpj')
            or item_ou_controle.get('cnpj_orgao')
            or item_ou_controle.get('orgaoEntidadeCnpj')
            or ''
        ),
    )
    ano = item_ou_controle.get('ano') or item_ou_controle.get('anoCompra')
    seq = (
        item_ou_controle.get('numero_sequencial')
        or item_ou_controle.get('sequencialCompra')
        or item_ou_controle.get('sequencial')
    )
    if len(cnpj) == 14 and ano and seq:
        try:
            return cnpj, int(ano), int(seq)
        except (TypeError, ValueError):
            return None
    return None


def _get_json(url, params=None, timeout=15):
    sess = _sessao()
    for tentativa in range(1, 3):
        try:
            resp = sess.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                if not resp.text or not resp.text.strip():
                    return []
                return resp.json()
            if resp.status_code in (204, 404):
                return []
            if resp.status_code in (429, 500, 502, 503, 504) and tentativa == 1:
                time.sleep(0.8)
                continue
            return []
        except Exception as exc:
            if tentativa == 1:
                time.sleep(0.8)
                continue
            logger.debug('Falha GET %s: %s', url, exc)
            return []
    return []


def obter_itens_compra(cnpj, ano, sequencial, usar_cache=True, max_paginas=5, timeout=15):
    """
    Retorna a lista completa de itens da compra no PNCP, usando cache local SQLite
    em instance/mercado.db para evitar chamadas repetidas.
    """
    cnpj_limpo = re.sub(r'\D', '', str(cnpj or ''))
    if len(cnpj_limpo) != 14:
        return []

    if usar_cache:
        cached = bd.obter_cache_itens_pncp(cnpj_limpo, ano, sequencial)
        if cached is not None:
            return cached

    url = URL_ITENS.format(cnpj=cnpj_limpo, ano=int(ano), sequencial=int(sequencial))
    todos = []
    for pagina in range(1, max_paginas + 1):
        dados = _get_json(url, params={'pagina': pagina, 'tamanhoPagina': 500}, timeout=timeout)
        if isinstance(dados, dict):
            lote = dados.get('data') or dados.get('items') or dados.get('resultado') or []
        elif isinstance(dados, list):
            lote = dados
        else:
            lote = []

        if not lote:
            break
        todos.extend(lote)
        if len(lote) < 500:
            break

    if usar_cache:
        try:
            bd.salvar_cache_itens_pncp(cnpj_limpo, ano, sequencial, todos)
        except Exception as exc:
            logger.debug('Falha ao gravar cache de itens PNCP: %s', exc)

    return todos


def obter_resultados_item(cnpj, ano, sequencial, numero_item, timeout=12):
    """Consulta os resultados homologados de um item específico da compra no PNCP."""
    cnpj_limpo = re.sub(r'\D', '', str(cnpj or ''))
    if len(cnpj_limpo) != 14:
        return []
    url = URL_RESULTADOS.format(
        cnpj=cnpj_limpo,
        ano=int(ano),
        sequencial=int(sequencial),
        numero_item=int(numero_item),
    )
    dados = _get_json(url, timeout=timeout)
    if isinstance(dados, list):
        return dados
    if isinstance(dados, dict):
        return dados.get('data') or dados.get('resultado') or ([dados] if dados else [])
    return []


def _token_casa(token, token_rad, palavra):
    if not palavra:
        return False
    if token == palavra or token_rad == palavra:
        return True
    if len(token_rad) >= 4 and palavra.startswith(token_rad):
        return True
    if len(palavra) >= 4 and token_rad.startswith(palavra):
        return True
    return False


def _preparar_grupos(termos_alvo):
    grupos = []
    vistos = set()
    for t in termos_alvo or []:
        tokens = catalogo.tokenizar(t or '')
        if not tokens:
            continue
        chave = tuple(tokens)
        if chave in vistos:
            continue
        vistos.add(chave)
        grupos.append([(tok, catalogo.radical(tok)) for tok in tokens])
    return grupos


def filtrar_itens_relevantes(itens, termos_alvo, natureza='todos', exclusoes=None):
    """
    Filtra rigorosamente os itens de uma compra por:
    1) Natureza (material -> 'M', servico -> 'S');
    2) Exclusões explícitas do segmento;
    3) Correspondência de 100% dos tokens de pelo menos um termo-alvo na descrição do item.
    """
    nat = (natureza or 'todos').strip().lower()
    grupos = _preparar_grupos(termos_alvo)
    exclusoes_norm = [catalogo.normalizar(ex) for ex in (exclusoes or []) if catalogo.normalizar(ex)]

    filtrados = []
    for item in itens or []:
        if not isinstance(item, dict):
            continue

        mat_serv = str(item.get('materialOuServico') or '').strip().upper()
        if nat == 'material' and mat_serv and mat_serv != 'M':
            continue
        if nat == 'servico' and mat_serv and mat_serv != 'S':
            continue

        situacao_nome = catalogo.normalizar(item.get('situacaoCompraItemNome') or '')
        if any(s in situacao_nome for s in ('cancelad', 'anulad', 'fracassad', 'desert', 'revogad')):
            continue

        desc = ' '.join(filter(None, [
            str(item.get('descricao') or '').strip(),
            str(item.get('ncmNbsDescricao') or '').strip(),
        ]))
        desc_norm = catalogo.normalizar(desc)
        if not desc_norm:
            continue

        if exclusoes_norm and any(ex in desc_norm for ex in exclusoes_norm):
            continue

        if grupos:
            palavras = set(desc_norm.split(' '))
            bateu = False
            for grupo in grupos:
                if all(any(_token_casa(tok, rad, p) for p in palavras) for tok, rad in grupo):
                    bateu = True
                    break
            if not bateu:
                continue

        filtrados.append(item)

    return filtrados


def abrir_e_filtrar_compra(compra_meta, termos_alvo, natureza='todos', exclusoes=None,
                           valor_maximo=None, max_resultados_por_compra=40,
                           usar_cache=True, cancelado=None):
    """
    Abre uma compra do PNCP, filtra apenas os itens correspondentes ao produto/serviço
    e consulta /resultados apenas para os itens filtrados com resultado homologado.

    Retorna lista de dicionários prontos para normalização em coleta.py.
    """
    ident = extrair_identificador_compra(compra_meta)
    if not ident:
        return []
    cnpj, ano, sequencial = ident

    if cancelado is not None and cancelado.is_set():
        return []

    itens_brutos = obter_itens_compra(cnpj, ano, sequencial, usar_cache=usar_cache)
    if not itens_brutos:
        return []

    itens_relevantes = filtrar_itens_relevantes(
        itens_brutos, termos_alvo=termos_alvo, natureza=natureza, exclusoes=exclusoes
    )
    if not itens_relevantes:
        return []

    saida = []
    consultas_res = 0
    cache_alterado = False

    for item in itens_relevantes:
        if cancelado is not None and cancelado.is_set():
            break

        num_item = item.get('numeroItem')
        if num_item is None:
            continue

        resultados = item.get('_resultados_cache')
        if resultados is None:
            if item.get('temResultado') is True and consultas_res < max_resultados_por_compra:
                resultados = obter_resultados_item(cnpj, ano, sequencial, num_item)
                item['_resultados_cache'] = resultados
                consultas_res += 1
                cache_alterado = True
            else:
                resultados = []

        # Se houver resultados homologados válidos, gera 1 registro por resultado homologado
        homologados = []
        for res in resultados or []:
            if not isinstance(res, dict):
                continue
            sit_res = catalogo.normalizar(res.get('situacaoCompraItemResultadoNome') or '')
            if res.get('situacaoCompraItemResultadoId') == 2 or 'cancelad' in sit_res:
                continue
            qtd = _numero(res.get('quantidadeHomologada'))
            v_unit = _numero(res.get('valorUnitarioHomologado'))
            v_tot = _numero(res.get('valorTotalHomologado'))
            if (v_tot is None or v_tot <= 0) and qtd and v_unit:
                v_tot = round(qtd * v_unit, 2)
            if not v_tot or v_tot <= 0:
                continue
            if valor_maximo and v_tot > float(valor_maximo):
                continue
            homologados.append({
                'numero_item': int(num_item),
                'descricao': str(item.get('descricao') or '').strip(),
                'material_ou_servico': str(item.get('materialOuServico') or '').strip().upper(),
                'unidade_medida': str(item.get('unidadeMedida') or '').strip(),
                'quantidade': qtd if qtd is not None else _numero(item.get('quantidade')),
                'valor_unitario': v_unit,
                'valor_total': round(v_tot, 2),
                'fornecedor': str(res.get('nomeRazaoSocialFornecedor') or '').strip() or None,
                'cnpj_fornecedor': re.sub(r'\D', '', str(res.get('niFornecedor') or '')) or None,
                'porte_fornecedor': str(res.get('porteFornecedorNome') or '').strip() or None,
                'data_resultado': str(res.get('dataResultado') or '')[:10] or None,
                'situacao': str(res.get('situacaoCompraItemResultadoNome') or 'Homologado').strip(),
                'sequencial_resultado': res.get('sequencialResultado') or 1,
            })

        saida.extend(homologados)

    if cache_alterado and usar_cache:
        try:
            bd.salvar_cache_itens_pncp(cnpj, ano, sequencial, itens_brutos)
        except Exception:
            pass

    return saida