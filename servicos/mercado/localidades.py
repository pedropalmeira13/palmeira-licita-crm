# -*- coding: utf-8 -*-
"""
Municípios brasileiros (fonte oficial: API de Localidades do IBGE).

Serve para o filtro por município da página Mercado. A lista completa
(5.571 municípios) é baixada uma única vez e fica em cache no banco do módulo
(`instance/mercado.db`), porque a consulta de preços aceita o código IBGE.
"""

import logging
import threading

import requests

from . import armazenamento as bd

logger = logging.getLogger('mercado.localidades')

EP_IBGE_TODOS = 'https://servicodados.ibge.gov.br/api/v1/localidades/municipios'
EP_IBGE_UF = 'https://servicodados.ibge.gov.br/api/v1/localidades/estados/%s/municipios'

_LOCK = threading.Lock()
_CARREGADO = [False]

# Quantidade mínima para considerar o cache completo (Brasil tem 5.570 municípios).
MINIMO_BRASIL = 5000


def _sigla_uf(municipio):
    """Extrai a sigla da UF do registro do IBGE (suporta os dois formatos)."""
    micro = municipio.get('microrregiao') or {}
    meso = micro.get('mesorregiao') or {}
    uf = (meso.get('UF') or {}).get('sigla')
    if uf:
        return uf
    imediata = municipio.get('regiao-imediata') or {}
    intermediaria = imediata.get('regiao-intermediaria') or {}
    return (intermediaria.get('UF') or {}).get('sigla')


def _gravar(municipios):
    linhas = []
    for municipio in municipios or []:
        try:
            codigo = int(municipio.get('id'))
        except (TypeError, ValueError):
            continue
        uf = _sigla_uf(municipio)
        if not uf:
            continue
        linhas.append((codigo, municipio.get('nome'), uf))
    if linhas:
        bd.salvar_municipios(linhas)
        bd.meta_definir('municipios_atualizado_em', bd.agora_iso())
    return len(linhas)


def garantir(ufs=None, forcar=False):
    """
    Garante o cache de municípios.

    Tenta primeiro a lista completa do Brasil (1 requisição). Se falhar e
    houver UF informada, baixa UF por UF como alternativa.
    """
    with _LOCK:
        if not forcar and _CARREGADO[0]:
            return {'baixados': 0, 'origem': 'memoria'}

        existentes = bd.conectar()
        try:
            total = existentes.execute('SELECT COUNT(*) c FROM municipio').fetchone()['c']
        finally:
            existentes.close()

        if not forcar and total >= MINIMO_BRASIL:
            _CARREGADO[0] = True
            return {'baixados': 0, 'origem': 'cache', 'total': total}

        try:
            resposta = requests.get(EP_IBGE_TODOS, timeout=60,
                                    headers={'Accept': 'application/json',
                                             'User-Agent': 'PalmeiraLicitaCRM/1.0'})
            if resposta.status_code == 200:
                baixados = _gravar(resposta.json())
                if baixados >= MINIMO_BRASIL:
                    _CARREGADO[0] = True
                    logger.info('Municípios carregados do IBGE: %d', baixados)
                    return {'baixados': baixados, 'origem': 'ibge'}
        except Exception as exc:  # noqa: BLE001
            logger.warning('Falha ao baixar a lista completa de municípios: %s', exc)

        baixados = 0
        for uf in sorted({(u or '').strip().upper() for u in (ufs or []) if u}):
            if len(uf) != 2:
                continue
            try:
                resposta = requests.get(EP_IBGE_UF % uf, timeout=30,
                                        headers={'Accept': 'application/json'})
                if resposta.status_code == 200:
                    linhas = []
                    for municipio in resposta.json() or []:
                        linhas.append({'id': municipio.get('id'), 'nome': municipio.get('nome'),
                                       'microrregiao': {'mesorregiao': {'UF': {'sigla': uf}}}})
                    baixados += _gravar(linhas)
            except Exception as exc:  # noqa: BLE001
                logger.warning('Falha ao baixar municípios de %s: %s', uf, exc)
        return {'baixados': baixados, 'origem': 'uf'}


def buscar(termo='', ufs=None, limite=40):
    """
    Autocomplete de municípios, opcionalmente limitado às UFs selecionadas.
    """
    garantir(ufs)
    from .catalogo import normalizar

    resultados = bd.buscar_municipios(normalizar(termo), list(ufs or []), limite)
    for item in resultados:
        item['rotulo'] = '%s / %s' % (item['nome'], item['uf'])
    return resultados
