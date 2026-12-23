# -*- coding: utf-8 -*-
"""
Cliente HTTP tolerante a falhas para as APIs oficiais.

Responsabilidades:
- cadência mínima entre requisições (proteção da API pública);
- retentativa com backoff exponencial para timeout, 429 e 5xx;
- tradução de erros em exceções com mensagem em português;
- paginação com controle de teto e cancelamento cooperativo;
- contadores de telemetria usados nos relatórios de rastreabilidade.
"""

import logging
import os
import random
import threading
import time

import requests

from . import config_mercado as cfg

logger = logging.getLogger('mercado.api')

# ---------------------------------------------------------------------------
# Cadência global (compartilhada por todas as threads do processo)
# ---------------------------------------------------------------------------
_CADENCIA_LOCK = threading.Lock()
_ULTIMA_REQ = [0.0]

_TELEMETRIA_LOCK = threading.Lock()
_TELEMETRIA = {
    'requisicoes': 0,
    'retentativas': 0,
    'erros': 0,
    'registros': 0,
    'paginas': 0,
    'tempo_total': 0.0,
}


class ErroApi(Exception):
    """Erro genérico de integração com a API oficial."""


class ApiIndisponivel(ErroApi):
    """Falha de conexão, timeout ou indisponibilidade momentânea."""


class ApiValidacao(ErroApi):
    """Parâmetro inválido — indica erro de implementação, não de rede."""


def telemetria():
    with _TELEMETRIA_LOCK:
        return dict(_TELEMETRIA)


def zerar_telemetria():
    with _TELEMETRIA_LOCK:
        for chave in _TELEMETRIA:
            _TELEMETRIA[chave] = 0 if chave != 'tempo_total' else 0.0


def _registrar(chave, valor=1):
    with _TELEMETRIA_LOCK:
        _TELEMETRIA[chave] = _TELEMETRIA.get(chave, 0) + valor


def _respeitar_cadencia():
    """Garante INTERVALO_MINIMO_REQ entre requisições, com jitter leve."""
    with _CADENCIA_LOCK:
        agora = time.monotonic()
        espera = cfg.INTERVALO_MINIMO_REQ - (agora - _ULTIMA_REQ[0])
        if espera > 0:
            time.sleep(espera)
        _ULTIMA_REQ[0] = time.monotonic()


class ClienteApi:
    """Cliente para a API de Dados Abertos do Compras.gov.br e do PNCP."""

    def __init__(self, base=None, nome='compras'):
        self.base = (base or cfg.API_COMPRAS_BASE).rstrip('/')
        self.nome = nome
        self._local = threading.local()

    @property
    def sessao(self):
        """Uma sessão por thread (as consultas rodam em paralelo)."""
        if not hasattr(self._local, 'sessao'):
            sessao = requests.Session()
            sessao.headers.update({
                'Accept': 'application/json',
                'User-Agent': 'PalmeiraLicitaCRM/1.0 (modulo-mercado; contato: local)',
            })
            self._local.sessao = sessao
        return self._local.sessao

    # -- requisição única ---------------------------------------------------
    def get_json(self, caminho, params=None, timeout=None, tentativas=None):
        url = self.base + caminho
        tentativas = tentativas or cfg.MAX_TENTATIVAS
        ultimo_erro = None

        for tentativa in range(1, tentativas + 1):
            _respeitar_cadencia()
            inicio = time.time()
            try:
                resposta = self.sessao.get(url, params=params,
                                           timeout=(cfg.TIMEOUT_CONEXAO, timeout or cfg.TIMEOUT_LEITURA))
                _registrar('requisicoes')
                _registrar('tempo_total', time.time() - inicio)
            except requests.exceptions.RequestException as exc:
                _registrar('erros')
                ultimo_erro = exc
                if tentativa >= tentativas:
                    raise ApiIndisponivel(
                        'Sem resposta de %s após %d tentativas (%s).' % (url, tentativas, type(exc).__name__)
                    ) from exc
                self._aguardar_backoff(tentativa)
                continue

            if resposta.status_code == 204:
                return {'resultado': [], 'totalRegistros': 0, 'totalPaginas': 0, 'paginasRestantes': 0}

            if resposta.status_code in (429, 500, 502, 503, 504):
                _registrar('erros')
                if tentativa >= tentativas:
                    raise ApiIndisponivel(
                        'API temporariamente indisponível (HTTP %d) em %s.' % (resposta.status_code, url)
                    )
                self._aguardar_backoff(tentativa, resposta.headers.get('Retry-After'))
                continue

            if resposta.status_code in (400, 422):
                raise ApiValidacao(
                    'A API recusou os parâmetros de %s: %s' % (caminho, _mensagem_erro(resposta))
                )

            if resposta.status_code in (401, 403):
                raise ApiValidacao(
                    'Acesso negado (HTTP %d) em %s. A API oficial não exige autenticação para consulta; '
                    'verifique bloqueio de rede/proxy.' % (resposta.status_code, caminho)
                )

            if resposta.status_code != 200:
                raise ErroApi('Resposta inesperada (HTTP %d) em %s.' % (resposta.status_code, url))

            try:
                return resposta.json()
            except ValueError as exc:
                raise ErroApi('Resposta não JSON recebida de %s.' % url) from exc

        raise ApiIndisponivel('Falha ao consultar %s: %s' % (url, ultimo_erro))

    @staticmethod
    def _aguardar_backoff(tentativa, retry_after=None):
        _registrar('retentativas')
        espera = cfg.BACKOFF_BASE ** tentativa + random.uniform(0, 0.4)
        if retry_after:
            try:
                espera = max(espera, float(retry_after))
            except (TypeError, ValueError):
                pass
        time.sleep(min(espera, 30))

    # -- paginação ----------------------------------------------------------
    def paginar(self, caminho, params, max_paginas=None, ao_pagina=None, cancelado=None,
                timeout=None, tentativas=None):
        """
        Percorre as páginas de um endpoint no formato padrão da API
        (resultado, totalRegistros, totalPaginas, paginasRestantes).

        `cancelado` pode ser um threading.Event ou qualquer objeto com
        is_set() e atributo opcional `motivo` (usado pelo controle de orçamento).

        Retorna dict com:
            registros, total_informado, paginas_lidas, paginas_totais, parcial, erro
        """
        max_paginas = max_paginas or cfg.MAX_PAGINAS_POR_FONTE
        base_params = dict(params or {})
        base_params.setdefault('tamanhoPagina', cfg.TAMANHO_PAGINA)

        registros = []
        total_informado = None
        paginas_totais = None
        pagina = 1
        erro = None
        parcial = False
        chegou_ao_fim = False

        while pagina <= max_paginas:
            if cancelado is not None and cancelado.is_set():
                erro = getattr(cancelado, 'motivo', None) or 'cancelada pelo usuário'
                parcial = True
                break

            base_params['pagina'] = pagina
            try:
                dados = self.get_json(caminho, base_params, timeout=timeout, tentativas=tentativas)
            except ApiIndisponivel as exc:
                # Guarda o que já foi obtido e sinaliza consulta parcial.
                erro = str(exc)
                parcial = True
                break
            except ApiValidacao:
                raise

            lote = dados.get('resultado') or []
            if total_informado is None:
                total_informado = dados.get('totalRegistros')
                paginas_totais = dados.get('totalPaginas')

            registros.extend(lote)
            _registrar('paginas')
            _registrar('registros', len(lote))

            if ao_pagina:
                ao_pagina({
                    'pagina': pagina,
                    'paginas_totais': paginas_totais,
                    'acumulado': len(registros),
                    'total_informado': total_informado,
                })

            if not lote or len(lote) < base_params['tamanhoPagina']:
                chegou_ao_fim = True
                break
            if paginas_totais is not None and pagina >= paginas_totais:
                chegou_ao_fim = True
                break
            pagina += 1

        if not chegou_ao_fim and erro is None:
            # Encerrou por teto de páginas antes do fim dos dados.
            parcial = True

        return {
            'registros': registros,
            'total_informado': total_informado,
            'paginas_lidas': pagina,
            'paginas_totais': paginas_totais,
            'parcial': parcial,
            'erro': erro,
        }


def _mensagem_erro(resposta):
    try:
        corpo = resposta.json()
    except ValueError:
        return (resposta.text or '')[:250]
    for chave in ('detail', 'message', 'mensagem', 'title'):
        if corpo.get(chave):
            return str(corpo[chave])[:250]
    return str(corpo)[:250]


# Instâncias compartilhadas (thread-safe para leitura concorrente)
cliente_compras = ClienteApi(cfg.API_COMPRAS_BASE, 'compras')
cliente_pncp = ClienteApi(cfg.API_PNCP_CONSULTA_BASE, 'pncp')
