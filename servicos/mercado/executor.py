# -*- coding: utf-8 -*-
"""
Executor das consultas em segundo plano.

Cada pesquisa gera uma execução com quatro blocos anuais independentes.
Os blocos rodam em paralelo (2 por vez), cada um com sua própria coleta,
progresso, erro e possibilidade de repetição isolada.

O estado vive na memória do processo (progresso em tempo real) e no banco
(resultado e rastreabilidade). Ao final, o PCA do próximo ano é consultado.
"""

import logging
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from . import armazenamento as bd
from . import coleta
from . import config_mercado as cfg
from . import pca as pca_mod

logger = logging.getLogger('mercado.executor')

_EXECUCOES = {}
_LOCK = threading.Lock()

# Status possíveis de um bloco
AGUARDANDO = 'aguardando'
CONSULTANDO = 'consultando'
PROCESSANDO = 'processando'
CONCLUIDO = 'concluido'
PARCIAL = 'parcial'
ERRO = 'erro'
CANCELADO = 'cancelado'


class Execucao:
    """Estado de uma pesquisa de mercado."""

    def __init__(self, consulta_id, termo, codigos, filtros, periodos, hoje=None):
        self.consulta_id = consulta_id
        self.termo = termo
        self.codigos = codigos
        self.filtros = filtros
        self.periodos = periodos
        self.hoje = hoje or date.today()
        self.cancelado = threading.Event()
        self.lock = threading.Lock()
        self.iniciada_em = time.time()
        self.finalizada_em = None
        self.status = 'em_andamento'
        self.blocos = {
            ano: {'ano': ano, 'status': AGUARDANDO, 'mensagem': 'Aguardando consulta',
                  'registros': 0, 'requisicoes': 0, 'progresso': 0,
                  'inicio': inicio, 'fim': fim}
            for ano, (inicio, fim) in periodos.items()
        }
        self.pca = {'status': AGUARDANDO, 'mensagem': 'Aguardando consulta do PCA',
                    'ano_alvo': self.hoje.year + 1, 'itens': 0}
        self.erro = None

    # -- progresso ---------------------------------------------------------
    def atualizar_bloco(self, ano, **campos):
        with self.lock:
            self.blocos[ano].update(campos)

    def atualizar_pca(self, **campos):
        with self.lock:
            self.pca.update(campos)

    def instantaneo(self):
        with self.lock:
            blocos = [dict(bloco) for bloco in sorted(self.blocos.values(),
                                                      key=lambda b: b['ano'], reverse=True)]
            pca = dict(self.pca)
            status = self.status
        return {
            'consulta_id': self.consulta_id,
            'termo': self.termo,
            'status': status,
            'blocos': blocos,
            'pca': pca,
            'tempo': round(time.time() - self.iniciada_em, 1),
            'percentual': round(sum(b.get('progresso', 0) for b in blocos) / max(1, len(blocos)), 1),
            'erro': self.erro,
            'cancelado': self.cancelado.is_set(),
        }


# ---------------------------------------------------------------------------
# API DO EXECUTOR
# ---------------------------------------------------------------------------
def iniciar(termo, codigos, filtros, periodos=None, hoje=None):
    """
    Cria a consulta, os blocos e dispara a execução em segundo plano.
    Retorna o id da consulta.
    """
    hoje = hoje or date.today()
    periodos = periodos or coleta.periodos_da_consulta(hoje=hoje)
    consulta_id = uuid.uuid4().hex[:12]

    filtros_persistidos = dict(filtros)
    filtros_persistidos['codigos'] = codigos

    bd.criar_consulta(consulta_id, termo, termo, filtros_persistidos)
    bd.criar_blocos(consulta_id, periodos)
    bd.registrar_log(consulta_id, 'Consulta iniciada',
                     detalhe='códigos=%d anos=%s' % (len(codigos), sorted(periodos.keys())))

    execucao = Execucao(consulta_id, termo, codigos, filtros, periodos, hoje)
    with _LOCK:
        _EXECUCOES[consulta_id] = execucao

    thread = threading.Thread(target=_executar, args=(execucao,), daemon=True,
                              name='mercado-%s' % consulta_id)
    thread.start()
    return consulta_id


def obter(consulta_id):
    with _LOCK:
        return _EXECUCOES.get(consulta_id)


def estado(consulta_id):
    """Estado consolidado (memória + banco)."""
    execucao = obter(consulta_id)
    consulta = bd.obter_consulta(consulta_id)
    if consulta is None:
        return None

    if execucao is not None:
        estado_execucao = execucao.instantaneo()
        return {'consulta': consulta, **estado_execucao}

    # Sem estado em memória (servidor reiniciado): reconstrói pelo banco.
    blocos = []
    for bloco in bd.listar_blocos(consulta_id):
        blocos.append({
            'ano': bloco['ano'], 'status': bloco['status'],
            'mensagem': bloco['erro'] or 'Consulta finalizada',
            'registros': bloco['total_registros'] or 0,
            'requisicoes': (bloco['meta'] or {}).get('requisicoes', 0),
            'progresso': 100 if bloco['status'] in (CONCLUIDO, PARCIAL, ERRO) else 0,
            'inicio': bloco['inicio'], 'fim': bloco['fim'],
            'parcial': bool(bloco['parcial']), 'meta': bloco['meta'],
        })
    return {
        'consulta': consulta,
        'consulta_id': consulta_id,
        'termo': consulta['termo'],
        'status': consulta['status'],
        'blocos': blocos,
        'pca': {'status': 'desconhecido', 'mensagem': 'Estado do PCA indisponível após reinício'},
        'tempo': None,
        'percentual': 100 if consulta['status'] in ('concluida', 'parcial', 'erro') else 0,
        'erro': consulta.get('mensagem'),
        'cancelado': False,
        'reconstruido': True,
    }


def cancelar(consulta_id):
    execucao = obter(consulta_id)
    if execucao is None:
        return False
    execucao.cancelado.set()
    bd.registrar_log(consulta_id, 'Cancelamento solicitado pelo usuário', 'AVISO')
    return True


def repetir_bloco(consulta_id, ano):
    """Refaz somente um bloco anual, preservando os demais resultados."""
    consulta = bd.obter_consulta(consulta_id)
    if consulta is None:
        return False, 'Consulta não encontrada.'

    filtros = consulta.get('filtros') or {}
    codigos = filtros.get('codigos') or []
    if not codigos:
        return False, 'Não foi possível recuperar os códigos desta consulta. Faça uma nova pesquisa.'

    execucao = obter(consulta_id)
    if execucao is None:
        periodos = coleta.periodos_da_consulta()
        execucao = Execucao(consulta_id, consulta['termo'], codigos, filtros, periodos)
        with _LOCK:
            _EXECUCOES[consulta_id] = execucao

    if ano not in execucao.periodos:
        return False, 'Ano fora do escopo desta consulta.'

    filtros_coleta = {k: v for k, v in filtros.items() if k != 'codigos'}
    inicio, fim = execucao.periodos[ano]

    def executar():
        try:
            _processar_bloco(execucao, ano, codigos, filtros_coleta, inicio, fim)
        except Exception as exc:  # noqa: BLE001
            logger.exception('Falha ao repetir bloco %s', ano)
            execucao.atualizar_bloco(ano, status=ERRO, mensagem=str(exc), progresso=100)
            bd.atualizar_bloco(consulta_id, ano, status=ERRO, erro=str(exc),
                               concluido_em=bd.agora_iso())

    thread = threading.Thread(target=executar, daemon=True, name='mercado-repetir-%s-%s' % (consulta_id, ano))
    thread.start()
    return True, 'Consulta do bloco %d reiniciada.' % ano


# ---------------------------------------------------------------------------
# EXECUÇÃO
# ---------------------------------------------------------------------------
def _executar(execucao):
    consulta_id = execucao.consulta_id
    try:
        blocos = sorted(execucao.periodos.keys(), reverse=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futuros = []
            for ano in blocos:
                if execucao.cancelado.is_set():
                    execucao.atualizar_bloco(ano, status=CANCELADO, mensagem='Cancelado antes de iniciar',
                                             progresso=100)
                    bd.atualizar_bloco(consulta_id, ano, status=CANCELADO, erro='Cancelado',
                                       concluido_em=bd.agora_iso())
                    continue
                futuros.append(pool.submit(_processar_bloco, execucao, ano, execucao.codigos,
                                           execucao.filtros, *execucao.periodos[ano]))
            for futuro in futuros:
                try:
                    futuro.result()
                except Exception as exc:  # noqa: BLE001
                    logger.exception('Falha em bloco anual')
                    execucao.erro = str(exc)

        _coletar_pca(execucao)

        with execucao.lock:
            estados = [b['status'] for b in execucao.blocos.values()]
            if execucao.cancelado.is_set():
                execucao.status = 'cancelada'
            elif all(e == ERRO for e in estados):
                execucao.status = 'erro'
            elif any(e in (PARCIAL, ERRO) for e in estados):
                execucao.status = 'parcial'
            else:
                execucao.status = 'concluida'
            execucao.finalizada_em = time.time()

        bd.atualizar_consulta(consulta_id, status=execucao.status)
        bd.registrar_log(consulta_id, 'Consulta finalizada: %s' % execucao.status)
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha geral na execução da consulta')
        execucao.erro = str(exc)
        execucao.status = 'erro'
        bd.atualizar_consulta(consulta_id, status='erro', mensagem=str(exc))
        bd.registrar_log(consulta_id, 'Erro geral: %s' % exc, 'ERRO',
                         traceback.format_exc()[:4000])


def _processar_bloco(execucao, ano, codigos, filtros, inicio, fim):
    consulta_id = execucao.consulta_id
    filtros_coleta = {k: v for k, v in filtros.items() if k != 'codigos'}

    execucao.atualizar_bloco(ano, status=CONSULTANDO, mensagem='Consultando a API oficial...',
                             progresso=2, registros=0, requisicoes=0)
    bd.atualizar_bloco(consulta_id, ano, status=CONSULTANDO, iniciado_em=bd.agora_iso(),
                       erro=None, tentativas=(bd.obter_bloco(consulta_id, ano) or {}).get('tentativas', 0) + 1)

    def ao_progresso(dados):
        etapas_total = dados.get('etapas_total') or 0
        etapas_feitas = dados.get('etapas_feitas') or 0
        percentual = 5 + (etapas_feitas / etapas_total * 85) if etapas_total else 5
        execucao.atualizar_bloco(ano, status=CONSULTANDO,
                                 mensagem=dados.get('mensagem') or 'Consultando...',
                                 progresso=round(min(percentual, 92), 1))

    resultado = coleta.coletar_ano(
        consulta_id, ano, codigos, filtros_coleta, inicio, fim,
        ao_progresso=ao_progresso, cancelado=execucao.cancelado,
        termo=execucao.termo)

    if execucao.cancelado.is_set():
        execucao.atualizar_bloco(ano, status=CANCELADO, mensagem='Consulta cancelada pelo usuário',
                                 progresso=100)
        bd.atualizar_bloco(consulta_id, ano, status=CANCELADO, erro='Cancelado pelo usuário',
                           concluido_em=bd.agora_iso())
        return

    execucao.atualizar_bloco(ano, status=PROCESSANDO, mensagem='Processando e deduplicando dados...',
                             progresso=94)
    bd.atualizar_bloco(consulta_id, ano, status=PROCESSANDO)

    bd.limpar_registros_bloco(consulta_id, ano)
    bd.salvar_registros(consulta_id, ano, resultado['registros'])

    total = len(resultado['registros'])
    status_final = PARCIAL if resultado['parcial'] else CONCLUIDO
    if resultado['erro'] and total == 0:
        status_final = ERRO

    mensagem = _mensagem_resultado(resultado, total)
    execucao.atualizar_bloco(ano, status=status_final, mensagem=mensagem, registros=total,
                             requisicoes=resultado['meta'].get('requisicoes', 0), progresso=100)
    bd.atualizar_bloco(consulta_id, ano, status=status_final, erro=resultado['erro'],
                       total_registros=total, api_total=resultado['total_api'],
                       parcial=1 if resultado['parcial'] else 0,
                       meta=_json(resultado['meta']), concluido_em=bd.agora_iso())
    bd.registrar_log(consulta_id, 'Bloco %d: %s' % (ano, mensagem),
                     'AVISO' if status_final != CONCLUIDO else 'INFO',
                     _json(resultado['meta'])[:2000])


def _coletar_pca(execucao):
    if execucao.cancelado.is_set():
        execucao.atualizar_pca(status=CANCELADO, mensagem='Não executado (consulta cancelada)')
        return
    ano_vigente = execucao.hoje.year
    ano_proximo = ano_vigente + 1
    execucao.atualizar_pca(
        status=CONSULTANDO,
        mensagem='Consultando PCA %d e %d no PNCP...' % (ano_vigente, ano_proximo),
    )
    try:
        res_vigente = pca_mod.coletar(
            ano_vigente, execucao.codigos, termo=execucao.termo,
            cancelado=execucao.cancelado, filtros=execucao.filtros,
        )
        res_proximo = pca_mod.coletar(
            ano_proximo, execucao.codigos, termo=execucao.termo,
            cancelado=execucao.cancelado, filtros=execucao.filtros,
        )
        todos_itens = (res_vigente.get('itens') or []) + (res_proximo.get('itens') or [])
        bd.salvar_pca(execucao.consulta_id, todos_itens)

        qtd_vig = len(res_vigente.get('itens') or [])
        qtd_prox = len(res_proximo.get('itens') or [])
        if todos_itens:
            execucao.atualizar_pca(
                status=CONCLUIDO,
                itens=len(todos_itens),
                mensagem='PCA %d: %d item(ns) · PCA %d: %d item(ns).' % (
                    ano_vigente, qtd_vig, ano_proximo, qtd_prox
                ),
            )
        else:
            avisos = (res_proximo.get('avisos') or []) + (res_vigente.get('avisos') or [])
            execucao.atualizar_pca(
                status='sem_dados',
                itens=0,
                mensagem=(avisos[0] if avisos else 'PCA %d/%d sem itens para este segmento.' % (
                    ano_vigente, ano_proximo)),
            )
        bd.registrar_log(
            execucao.consulta_id,
            'PCA %d: %d itens | PCA %d: %d itens' % (ano_vigente, qtd_vig, ano_proximo, qtd_prox),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception('Falha ao consultar PCA')
        execucao.atualizar_pca(status=ERRO, mensagem='Falha ao consultar o PCA: %s' % str(exc)[:180])
        bd.registrar_log(execucao.consulta_id, 'Erro no PCA: %s' % exc, 'ERRO')


def _mensagem_resultado(resultado, total):
    if total == 0:
        if resultado['parcial']:
            return 'Nenhum registro confirmado; a consulta foi parcial (instabilidade na fonte).'
        return 'Nenhuma contratação homologada encontrada para o segmento neste período.'
    meta = resultado['meta']
    partes = ['%d registro(s) homologado(s)' % total]
    if meta.get('apenas_14133'):
        partes.append('fonte: contratações PNCP')
    if resultado['parcial']:
        partes.append('consulta parcial — dados podem estar incompletos')
    return ' · '.join(partes)


def _json(dados):
    import json
    return json.dumps(dados, ensure_ascii=False, default=str)
