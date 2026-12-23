# -*- coding: utf-8 -*-
"""
Sincronizador automático de planilhas CSV do PCA (PNCP) em segundo plano.

- Usa sempre o ano atual e o próximo ano do calendário (ex.: 2026/2027, depois 2027/2028...).
- Pula CNPJs que já possuem planilha baixada em pca/<ano>/ (baixa apenas órgãos novos).
- Roda no máximo 1 vez a cada INTERVALO_DIAS (padrão: 7 dias), controlado por
  pca/.ultima_sincronizacao.json, para não sobrecarregar o CRM ao reiniciar o Flask.
"""

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import requests

logger = logging.getLogger('mercado.sincronizador_pca')

URL_SEARCH = 'https://pncp.gov.br/api/search/'
URL_CSV = 'https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/pca/{ano}/csv'

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    ),
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://pncp.gov.br/',
}

_BASE_PROJETO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
PASTA_PCA = os.path.join(_BASE_PROJETO, 'pca')
ARQUIVO_ESTADO = os.path.join(PASTA_PCA, '.ultima_sincronizacao.json')

INTERVALO_DIAS = 7
WORKERS_BG = 2
TAM_PAGINA = 100

_INICIADO = False
_LOCK_SYNC = threading.Lock()


def _limpar_cnpj(valor):
    return re.sub(r'\D', '', str(valor or ''))


def _sanitizar_nome(texto, max_len=65):
    s = re.sub(r'[<>:"/\\|?*\r\n\t]+', ' ', str(texto or '')).strip()
    s = re.sub(r'\s+', ' ', s)
    return s[:max_len].strip(' .-_') or 'ORGAO'


def _ler_estado():
    if not os.path.exists(ARQUIVO_ESTADO):
        return {}
    try:
        with open(ARQUIVO_ESTADO, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _salvar_estado(dados):
    os.makedirs(PASTA_PCA, exist_ok=True)
    tmp = ARQUIVO_ESTADO + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(dados, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ARQUIVO_ESTADO)
    except Exception as exc:
        logger.warning('Falha ao salvar estado da sincronização PCA: %s', exc)


def _precisa_sincronizar():
    estado = _ler_estado()
    ultima_iso = estado.get('ultima_execucao')
    if not ultima_iso:
        return True
    try:
        ultima = datetime.fromisoformat(ultima_iso)
        return datetime.now() - ultima >= timedelta(days=INTERVALO_DIAS)
    except Exception:
        return True


def _cnpjs_existentes(pasta_ano):
    existentes = set()
    if not os.path.isdir(pasta_ano):
        return existentes
    for arq in os.listdir(pasta_ano):
        if not arq.lower().endswith('.csv'):
            continue
        m = re.search(r'(\d{14})', arq)
        if m:
            caminho = os.path.join(pasta_ano, arq)
            if os.path.getsize(caminho) > 0:
                existentes.add(m.group(1))
    return existentes


def _listar_orgaos_pca(ano):
    sess = requests.Session()
    sess.headers.update(HEADERS)
    orgaos = {}
    pagina = 1
    total_api = None

    try:
        while True:
            params = {
                'q': '',
                'tipos_documento': 'pcaorgao',
                'pagina': pagina,
                'tam_pagina': TAM_PAGINA,
                'esferas': '',
                'orgaos': '',
                'poderes': '',
                'anos': str(ano),
                'ordenacao': '-data',
            }
            resp = None
            for tentativa in range(1, 4):
                try:
                    resp = sess.get(URL_SEARCH, params=params, timeout=30)
                    if resp.status_code == 200:
                        break
                    time.sleep(1.5 * tentativa)
                except Exception:
                    time.sleep(2 * tentativa)

            if resp is None or resp.status_code != 200:
                break

            dados = resp.json() if resp.text else {}
            if total_api is None:
                total_api = int(dados.get('total') or 0)

            itens = dados.get('items') or []
            if not itens:
                break

            for it in itens:
                cnpj = _limpar_cnpj(it.get('orgao_cnpj') or it.get('cnpj') or '')
                if len(cnpj) != 14 or cnpj in orgaos:
                    continue
                nome = it.get('orgao_nome') or it.get('title') or 'ORGAO'
                uf = str(it.get('uf') or it.get('uf_sigla') or 'BR').strip().upper()[:2] or 'BR'
                orgaos[cnpj] = {'cnpj': cnpj, 'nome': nome, 'uf': uf}

            if len(itens) < TAM_PAGINA:
                break
            if total_api and pagina * TAM_PAGINA >= total_api:
                break
            pagina += 1
            time.sleep(0.2)
    finally:
        sess.close()

    return list(orgaos.values())


def _baixar_csv_orgao(orgao, ano, pasta_ano):
    cnpj = orgao['cnpj']
    uf = orgao['uf']
    nome_arq = '%s - %s - %s - %d.csv' % (uf, cnpj, _sanitizar_nome(orgao['nome']), ano)
    destino = os.path.join(pasta_ano, nome_arq)
    temp = destino + '.tmp'
    url = URL_CSV.format(cnpj=cnpj, ano=ano)

    for tentativa in range(1, 3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=60, stream=True)
            if r.status_code == 200:
                total_bytes = 0
                with open(temp, 'wb') as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
                            total_bytes += len(chunk)
                if total_bytes > 50:
                    os.replace(temp, destino)
                    return True
                if os.path.exists(temp):
                    os.remove(temp)
                return False
            if r.status_code in (204, 404):
                return False
            time.sleep(1.5 * tentativa)
        except Exception:
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass
            time.sleep(2 * tentativa)
    return False


def sincronizar_anos_vigentes(forcar=False):
    """Sincroniza apenas órgãos novos para [ano_atual + 1, ano_atual]."""
    if not forcar and not _precisa_sincronizar():
        return {'executado': False, 'motivo': 'dentro do intervalo de %d dias' % INTERVALO_DIAS}

    if not _LOCK_SYNC.acquire(blocking=False):
        return {'executado': False, 'motivo': 'sincronização já em andamento'}

    try:
        ano_atual = date.today().year
        anos_alvo = [ano_atual + 1, ano_atual]
        resumo = {}

        for ano in anos_alvo:
            pasta_ano = os.path.join(PASTA_PCA, str(ano))
            os.makedirs(pasta_ano, exist_ok=True)
            orgaos = _listar_orgaos_pca(ano)
            existentes = _cnpjs_existentes(pasta_ano)
            pendentes = [o for o in orgaos if o['cnpj'] not in existentes]

            baixados = 0
            if pendentes:
                logger.info('PCA %d: %d órgão(s) novo(s) para baixar em segundo plano.', ano, len(pendentes))
                with ThreadPoolExecutor(max_workers=WORKERS_BG) as pool:
                    for ok in pool.map(lambda o: _baixar_csv_orgao(o, ano, pasta_ano), pendentes):
                        if ok:
                            baixados += 1
            resumo[str(ano)] = {
                'total_pncp': len(orgaos),
                'ja_existiam': len(existentes),
                'novos_baixados': baixados,
            }

        _salvar_estado({
            'ultima_execucao': datetime.now().isoformat(timespec='seconds'),
            'anos': anos_alvo,
            'resumo': resumo,
        })
        logger.info('Sincronização automática de PCA concluída: %s', resumo)
        return {'executado': True, 'resumo': resumo}
    except Exception as exc:
        logger.warning('Falha na sincronização automática de PCA: %s', exc)
        return {'executado': False, 'erro': str(exc)}
    finally:
        _LOCK_SYNC.release()


def iniciar_agendador_pca(app=None):
    """Inicia a thread leve em segundo plano (verifica a cada 6h se já venceu o ciclo de 7 dias)."""
    global _INICIADO
    if _INICIADO:
        return
    # Evita rodar duas vezes no reloader do Flask em modo debug
    if app is not None and getattr(app, 'debug', False):
        if os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
            return
    _INICIADO = True

    def _loop():
        # Aguarda 90s após o boot do CRM para não competir com o carregamento inicial
        time.sleep(90)
        while True:
            try:
                sincronizar_anos_vigentes(forcar=False)
            except Exception as exc:
                logger.warning('Erro no agendador de PCA: %s', exc)
            # Dorme 6 horas antes de checar novamente se o ciclo de 7 dias venceu
            time.sleep(6 * 3600)

    t = threading.Thread(target=_loop, daemon=True, name='mercado-pca-sync')
    t.start()