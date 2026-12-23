# -*- coding: utf-8 -*-
"""
Sincronizador contínuo em segundo plano da base local PNCP / Lei 14.133
(`instance/base_mercado_pncp.db`).

Regras de continuidade:
- Preserva o histórico consolidado (ex.: 2025).
- Atualiza incrementalmente o ano corrente (`date.today().year`: 2026 -> 2027 -> 2028...).
- Na virada de ano (primeiros 15 dias de janeiro), revisa também a reta final de dezembro
  do ano anterior para capturar homologações retroativas.
- Persiste o carimbo da última execução bem-sucedida em `sync_checkpoints` para retomar
  automaticamente após suspensão/hibernação ou desligamento do notebook.
"""

import logging
import os
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger("mercado.sincronizador_pncp_local")

_BASE_PROJETO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DB_PATH_PADRAO = os.path.join(_BASE_PROJETO, "instance", "base_mercado_pncp.db")

URL_ITENS = (
    "https://dadosabertos.compras.gov.br/modulo-contratacoes/"
    "2_consultarItensContratacoes_PNCP_14133"
)
URL_RESULTADOS = (
    "https://dadosabertos.compras.gov.br/modulo-contratacoes/"
    "3_consultarResultadoItensContratacoes_PNCP_14133"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

TAMANHO_PAGINA = 500
INTERVALO_PADRAO_MIN = 60  # Padrão: 60 min (ou 1440 via env PNCP_LOCAL_SYNC_INTERVALO_MIN)
CHAVE_META_ULTIMA_SYNC = "meta:ultimo_ciclo_incremental"

_LOCK = threading.Lock()
_STATE = {
    "iniciado": False,
    "ativo": True,
    "executando_agora": False,
    "db_path": DB_PATH_PADRAO,
    "intervalo_min": INTERVALO_PADRAO_MIN,
    "ultima_execucao_em": None,
    "ultimo_resultado": "Aguardando início da sincronização contínua.",
    "ultimo_erro": None,
    "ciclos_concluidos": 0,
    "itens_novos_acumulados": 0,
    "resultados_novos_acumulados": 0,
}


def _resolver_intervalo_min(intervalo_min=None):
    if intervalo_min is not None:
        try:
            return max(5, int(intervalo_min))
        except (TypeError, ValueError):
            pass
    env_val = os.environ.get("PNCP_LOCAL_SYNC_INTERVALO_MIN") or os.environ.get(
        "INTERVALO_SYNC_PNCP_MIN"
    )
    if env_val:
        try:
            return max(5, int(env_val))
        except (TypeError, ValueError):
            pass
    return INTERVALO_PADRAO_MIN


def _conectar_db(db_path):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-64000;")
    conn.execute("PRAGMA busy_timeout=60000;")
    return conn


def _garantir_estrutura(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS itens_14133 (
            id_compra_item TEXT PRIMARY KEY,
            id_compra TEXT,
            numero_controle_pncp TEXT,
            orgao_cnpj TEXT,
            unidade_codigo TEXT,
            numero_item_pncp INTEGER,
            material_ou_servico TEXT,
            codigo_grupo INTEGER,
            codigo_classe INTEGER,
            codigo_pdm TEXT,
            nome_pdm TEXT,
            cod_item_catalogo INTEGER,
            codigo_ncm TEXT,
            descricao_resumida TEXT,
            descricao_detalhada TEXT,
            unidade_medida TEXT,
            quantidade REAL,
            valor_unitario_estimado REAL,
            valor_total_estimado REAL,
            tem_resultado INTEGER,
            cod_fornecedor TEXT,
            nome_fornecedor TEXT,
            quantidade_resultado REAL,
            valor_unitario_resultado REAL,
            valor_total_resultado REAL,
            situacao_item TEXT,
            data_inclusao TEXT,
            data_resultado TEXT,
            atualizado_em TEXT
        );

        CREATE TABLE IF NOT EXISTS resultados_14133 (
            chave_resultado TEXT PRIMARY KEY,
            id_compra_item TEXT,
            id_compra TEXT,
            numero_controle_pncp TEXT,
            orgao_cnpj TEXT,
            unidade_codigo TEXT,
            uf TEXT,
            numero_item_pncp INTEGER,
            sequencial_resultado INTEGER,
            ni_fornecedor TEXT,
            nome_fornecedor TEXT,
            uf_fornecedor TEXT,
            porte_fornecedor TEXT,
            quantidade_homologada REAL,
            valor_unitario_homologado REAL,
            valor_total_homologado REAL,
            situacao_id INTEGER,
            situacao_nome TEXT,
            beneficio_meepp INTEGER,
            data_resultado TEXT,
            atualizado_em TEXT
        );

        CREATE TABLE IF NOT EXISTS sync_checkpoints (
            chave TEXT PRIMARY KEY,
            status TEXT,
            ultima_pagina INTEGER DEFAULT 0,
            total_registros INTEGER DEFAULT 0,
            atualizado_em TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_itens_ctrl ON itens_14133(numero_controle_pncp);
        CREATE INDEX IF NOT EXISTS idx_itens_matserv ON itens_14133(material_ou_servico);
        CREATE INDEX IF NOT EXISTS idx_itens_classe ON itens_14133(codigo_classe);
        CREATE INDEX IF NOT EXISTS idx_itens_pdm ON itens_14133(codigo_pdm);
        CREATE INDEX IF NOT EXISTS idx_itens_data ON itens_14133(data_inclusao);
        CREATE INDEX IF NOT EXISTS idx_itens_tem_res ON itens_14133(tem_resultado);

        CREATE INDEX IF NOT EXISTS idx_res_item ON resultados_14133(id_compra_item);
        CREATE INDEX IF NOT EXISTS idx_res_ctrl ON resultados_14133(numero_controle_pncp);
        CREATE INDEX IF NOT EXISTS idx_res_uf ON resultados_14133(uf);
        CREATE INDEX IF NOT EXISTS idx_res_forn ON resultados_14133(ni_fornecedor);
        CREATE INDEX IF NOT EXISTS idx_res_data ON resultados_14133(data_resultado);

        CREATE VIRTUAL TABLE IF NOT EXISTS itens_fts USING fts5(
            id_compra_item UNINDEXED,
            descricao_resumida,
            descricao_detalhada,
            nome_pdm,
            tokenize='unicode61 remove_diacritics 2'
        );
        """
    )
    conn.commit()


def _ler_ultima_execucao_banco(db_path):
    if not db_path or not os.path.exists(db_path):
        return None
    conn = None
    try:
        conn = _conectar_db(db_path)
        row = conn.execute(
            "SELECT atualizado_em FROM sync_checkpoints WHERE chave = ?",
            (CHAVE_META_ULTIMA_SYNC,),
        ).fetchone()
        if not row or not row["atualizado_em"]:
            return None
        return datetime.fromisoformat(str(row["atualizado_em"]).strip())
    except Exception:
        return None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _gravar_ultima_execucao_banco(conn, dt_ref):
    conn.execute(
        """
        INSERT INTO sync_checkpoints (chave, status, ultima_pagina, total_registros, atualizado_em)
        VALUES (?, 'concluido', 1, 0, ?)
        ON CONFLICT(chave) DO UPDATE SET
            status = 'concluido',
            atualizado_em = excluded.atualizado_em
        """,
        (CHAVE_META_ULTIMA_SYNC, dt_ref.isoformat(timespec="seconds")),
    )
    conn.commit()


def _requisitar_json(sessao, url, params, tentativas=3, timeout=(8, 30)):
    for tentativa in range(1, tentativas + 1):
        try:
            resp = sessao.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                if not resp.text or not resp.text.strip():
                    return {"resultado": [], "totalRegistros": 0, "totalPaginas": 0}
                return resp.json()
            if resp.status_code == 204:
                return {"resultado": [], "totalRegistros": 0, "totalPaginas": 0}
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(10.0, 2.0 * tentativa))
                continue
            return None
        except requests.exceptions.RequestException:
            time.sleep(min(10.0, 2.0 * tentativa))
    return None


def _salvar_lote_itens(conn, registros):
    agora = datetime.now().isoformat(timespec="seconds")
    linhas = []
    for r in registros:
        if not r.get("temResultado"):
            continue
        id_item = str(r.get("idCompraItem") or "").strip()
        if not id_item:
            continue
        linhas.append(
            (
                id_item,
                str(r.get("idCompra") or ""),
                str(r.get("numeroControlePNCPCompra") or ""),
                str(r.get("orgaoEntidadeCnpj") or ""),
                str(r.get("unidadeOrgaoCodigoUnidade") or ""),
                r.get("numeroItemPncp"),
                (r.get("materialOuServico") or "").strip().upper(),
                r.get("codigoGrupo"),
                r.get("codigoClasse"),
                str(r.get("codigoPdm") or ""),
                (r.get("nomePdm") or "").strip(),
                r.get("codItemCatalogo"),
                str(r.get("codigoNCM") or ""),
                (r.get("descricaoResumida") or "").strip(),
                (r.get("descricaodetalhada") or "").strip(),
                str(r.get("unidadeMedida") or ""),
                r.get("quantidade"),
                r.get("valorUnitarioEstimado"),
                r.get("valorTotal"),
                1,
                str(r.get("codFornecedor") or ""),
                str(r.get("nomeFornecedor") or ""),
                r.get("quantidadeResultado"),
                r.get("valorUnitarioResultado"),
                r.get("valorTotalResultado"),
                str(r.get("situacaoCompraItemNome") or ""),
                str(r.get("dataInclusaoPncp") or "")[:10],
                str(r.get("dataResultado") or "")[:10],
                agora,
            )
        )

    if not linhas:
        return 0

    conn.executemany(
        """
        INSERT INTO itens_14133 (
            id_compra_item, id_compra, numero_controle_pncp, orgao_cnpj, unidade_codigo,
            numero_item_pncp, material_ou_servico, codigo_grupo, codigo_classe, codigo_pdm,
            nome_pdm, cod_item_catalogo, codigo_ncm, descricao_resumida, descricao_detalhada,
            unidade_medida, quantidade, valor_unitario_estimado, valor_total_estimado,
            tem_resultado, cod_fornecedor, nome_fornecedor, quantidade_resultado,
            valor_unitario_resultado, valor_total_resultado, situacao_item,
            data_inclusao, data_resultado, atualizado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id_compra_item) DO UPDATE SET
            tem_resultado = excluded.tem_resultado,
            cod_fornecedor = excluded.cod_fornecedor,
            nome_fornecedor = excluded.nome_fornecedor,
            quantidade_resultado = excluded.quantidade_resultado,
            valor_unitario_resultado = excluded.valor_unitario_resultado,
            valor_total_resultado = excluded.valor_total_resultado,
            situacao_item = excluded.situacao_item,
            data_resultado = excluded.data_resultado,
            atualizado_em = excluded.atualizado_em
        """,
        linhas,
    )
    return len(linhas)


def _salvar_lote_resultados(conn, registros):
    agora = datetime.now().isoformat(timespec="seconds")
    linhas = []
    for r in registros:
        id_item = str(r.get("idCompraItem") or "").strip()
        seq = r.get("sequencialResultado") or 1
        ni = str(r.get("niFornecedor") or "").strip()
        if not id_item:
            continue
        chave = f"{id_item}#{seq}#{ni}"
        linhas.append(
            (
                chave,
                id_item,
                str(r.get("idCompra") or ""),
                str(r.get("numeroControlePNCPCompra") or ""),
                str(r.get("orgaoEntidadeCnpj") or ""),
                str(r.get("unidadeOrgaoCodigoUnidade") or ""),
                (r.get("unidadeOrgaoUfSigla") or "").strip().upper()[:2],
                r.get("numeroItemPncp"),
                seq,
                ni,
                str(r.get("nomeRazaoSocialFornecedor") or ""),
                (r.get("ufFornecedor") or "").strip().upper()[:2],
                str(r.get("porteFornecedorNome") or ""),
                r.get("quantidadeHomologada"),
                r.get("valorUnitarioHomologado"),
                r.get("valorTotalHomologado"),
                r.get("situacaoCompraItemResultadoId"),
                str(r.get("situacaoCompraItemResultadoNome") or ""),
                1 if r.get("aplicacaoBeneficioMeepp") else 0,
                str(r.get("dataResultadoPncp") or "")[:10],
                agora,
            )
        )

    if not linhas:
        return 0

    conn.executemany(
        """
        INSERT INTO resultados_14133 (
            chave_resultado, id_compra_item, id_compra, numero_controle_pncp, orgao_cnpj,
            unidade_codigo, uf, numero_item_pncp, sequencial_resultado, ni_fornecedor,
            nome_fornecedor, uf_fornecedor, porte_fornecedor, quantidade_homologada,
            valor_unitario_homologado, valor_total_homologado, situacao_id, situacao_nome,
            beneficio_meepp, data_resultado, atualizado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(chave_resultado) DO UPDATE SET
            quantidade_homologada = excluded.quantidade_homologada,
            valor_unitario_homologado = excluded.valor_unitario_homologado,
            valor_total_homologado = excluded.valor_total_homologado,
            situacao_id = excluded.situacao_id,
            situacao_nome = excluded.situacao_nome,
            data_resultado = excluded.data_resultado,
            atualizado_em = excluded.atualizado_em
        """,
        linhas,
    )
    return len(linhas)


def _reconstruir_fts_rapido(conn):
    conn.execute("DELETE FROM itens_fts")
    conn.execute(
        """
        INSERT INTO itens_fts (id_compra_item, descricao_resumida, descricao_detalhada, nome_pdm)
        SELECT id_compra_item, descricao_resumida, descricao_detalhada, nome_pdm
        FROM itens_14133
        """
    )
    conn.commit()


def _sincronizar_janela(conn, sessao, tipo, ini_str, fim_str, max_paginas=40):
    url = URL_ITENS if tipo == "itens" else URL_RESULTADOS
    campo_ini = "dataInclusaoPncpInicial" if tipo == "itens" else "dataResultadoPncpInicial"
    campo_fim = "dataInclusaoPncpFinal" if tipo == "itens" else "dataResultadoPncpFinal"

    pagina = 1
    salvos = 0

    while pagina <= max_paginas:
        params = {
            campo_ini: ini_str,
            campo_fim: fim_str,
            "pagina": pagina,
            "tamanhoPagina": TAMANHO_PAGINA,
        }
        if tipo == "itens":
            params["temResultado"] = "true"

        dados = _requisitar_json(sessao, url, params)
        if dados is None:
            break

        lote = dados.get("resultado") or []
        if not lote:
            break

        qtd = (
            _salvar_lote_itens(conn, lote)
            if tipo == "itens"
            else _salvar_lote_resultados(conn, lote)
        )
        conn.commit()
        salvos += qtd

        total_pags = int(dados.get("totalPaginas") or 0)
        if (total_pags and pagina >= total_pags) or len(lote) < TAMANHO_PAGINA:
            break

        pagina += 1
        time.sleep(0.08)

    return salvos


def executar_ciclo_pncp_local(db_path=None, dias_janela=4, forcar=False):
    """
    Executa um ciclo incremental para o ano corrente (2026, virando automaticamente
    para 2027, 2028...) preservando bases históricas anteriores (ex.: 2025).
    """
    with _LOCK:
        if _STATE["executando_agora"]:
            return {"ok": True, "ignorado": "ja_em_execucao"}
        alvo_db = db_path or _STATE["db_path"] or DB_PATH_PADRAO
        intervalo_min = _STATE["intervalo_min"]
        ultima_dt = _STATE["ultima_execucao_em"] or _ler_ultima_execucao_banco(alvo_db)

        if not forcar and ultima_dt is not None:
            decorrido_seg = (datetime.now() - ultima_dt).total_seconds()
            if decorrido_seg < max(60, intervalo_min * 60):
                return {"ok": True, "ignorado": "dentro_do_intervalo"}

        _STATE["executando_agora"] = True
        _STATE["db_path"] = alvo_db

    conn = None
    sessao = None
    res_novos = 0
    it_novos = 0

    try:
        conn = _conectar_db(alvo_db)
        _garantir_estrutura(conn)

        hoje = date.today()
        ano_atual = hoje.year
        janelas = []

        # Na virada de ano (primeiros 15 dias de janeiro), revisa também o fechamento de dezembro
        if hoje.month == 1 and hoje.day <= 15:
            ano_ant = ano_atual - 1
            janelas.append((date(ano_ant, 12, 26).isoformat(), date(ano_ant, 12, 31).isoformat()))

        ini_data = max(date(ano_atual, 1, 1), hoje - timedelta(days=max(1, int(dias_janela or 4))))
        janelas.append((ini_data.isoformat(), hoje.isoformat()))

        sessao = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
        sessao.mount("https://", adapter)
        sessao.mount("http://", adapter)
        sessao.headers.update(HEADERS)

        for ini_str, fim_str in janelas:
            res_novos += _sincronizar_janela(conn, sessao, "resultados", ini_str, fim_str)
            it_novos += _sincronizar_janela(conn, sessao, "itens", ini_str, fim_str)

        if it_novos > 0:
            _reconstruir_fts_rapido(conn)

        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
        except Exception:
            pass

        agora_dt = datetime.now()
        _gravar_ultima_execucao_banco(conn, agora_dt)

        with _LOCK:
            _STATE["ultima_execucao_em"] = agora_dt
            _STATE["ciclos_concluidos"] += 1
            _STATE["itens_novos_acumulados"] += it_novos
            _STATE["resultados_novos_acumulados"] += res_novos
            _STATE["ultimo_erro"] = None
            _STATE["ultimo_resultado"] = (
                f"Ano {ano_atual} ({janelas[-1][0]} a {janelas[-1][1]}): "
                f"+{it_novos:,} itens e +{res_novos:,} resultados."
            )

        logger.info("Sincronização PNCP local concluída: %s", _STATE["ultimo_resultado"])
        return {
            "ok": True,
            "ano": ano_atual,
            "itens_novos": it_novos,
            "resultados_novos": res_novos,
        }
    except Exception as exc:
        erro_msg = str(exc)[:180]
        logger.warning("Aviso na sincronização contínua PNCP local: %s", erro_msg)
        with _LOCK:
            _STATE["ultimo_erro"] = erro_msg
            _STATE["ultimo_resultado"] = f"Pausa após oscilação: {erro_msg}"
        return {"ok": False, "erro": erro_msg}
    finally:
        if sessao:
            try:
                sessao.close()
            except Exception:
                pass
        if conn:
            try:
                conn.close()
            except Exception:
                pass
        with _LOCK:
            _STATE["executando_agora"] = False


def _loop_sincronizador_pncp_local():
    # Aguarda o Flask terminar de subir antes do primeiro check
    time.sleep(6)
    while True:
        try:
            with _LOCK:
                ativo = _STATE["ativo"]
                db_path = _STATE["db_path"] or DB_PATH_PADRAO
                intervalo_min = _STATE["intervalo_min"]
                ultima_dt = _STATE["ultima_execucao_em"]

            if ultima_dt is None:
                ultima_dt = _ler_ultima_execucao_banco(db_path)
                if ultima_dt is not None:
                    with _LOCK:
                        _STATE["ultima_execucao_em"] = ultima_dt

            if ativo:
                vencido = (
                    ultima_dt is None
                    or (datetime.now() - ultima_dt).total_seconds() >= max(60, intervalo_min * 60)
                )
                if vencido:
                    executar_ciclo_pncp_local(db_path=db_path, dias_janela=4, forcar=False)
        except Exception as exc:
            logger.warning("Erro inesperado no loop do sincronizador PNCP local: %s", exc)

        # Checa a cada 60s para responder rápido após hibernação/desligamento do notebook
        time.sleep(60)


def iniciar_sincronizador_pncp_local(app=None, intervalo_min=None):
    """
    Inicializa a thread daemon de sincronização contínua do banco local PNCP
    junto com a aplicação Flask.
    """
    db_path = (
        os.path.join(app.root_path, "instance", "base_mercado_pncp.db")
        if app is not None and getattr(app, "root_path", None)
        else DB_PATH_PADRAO
    )
    intervalo_resolvido = _resolver_intervalo_min(intervalo_min)

    with _LOCK:
        _STATE["db_path"] = db_path
        _STATE["intervalo_min"] = intervalo_resolvido
        _STATE["ativo"] = True
        if _STATE["ultima_execucao_em"] is None:
            _STATE["ultima_execucao_em"] = _ler_ultima_execucao_banco(db_path)
        if _STATE["iniciado"]:
            return
        _STATE["iniciado"] = True

    t = threading.Thread(
        target=_loop_sincronizador_pncp_local,
        daemon=True,
        name="palmeira-pncp-local-sync",
    )
    t.start()


def obter_status_sincronizador_pncp_local():
    with _LOCK:
        snap = dict(_STATE)
    ult = snap.get("ultima_execucao_em")
    snap["ultima_execucao_em"] = (
        ult.strftime("%d/%m/%Y %H:%M:%S") if isinstance(ult, datetime) else None
    )
    return snap