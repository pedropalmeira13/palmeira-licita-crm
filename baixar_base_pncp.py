# -*- coding: utf-8 -*-
"""
Sincronizador Local da Base Nacional de Itens e Resultados Homologados (PNCP / Lei 14.133).

Baixa TODOS os segmentos do Brasil em lote (500 registros/página) para SQLite local
com índice FTS5 reconstruído em lote, checkpoint de retomada, paralelismo seguro e modo contínuo.

Uso no CMD:
  python baixar_base_pncp.py --anos 2026 --continuo
  python baixar_base_pncp.py --anos 2025 2026 --workers 3 --continuo
  python baixar_base_pncp.py --limpar-lixo --so-limpar
"""

import argparse
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta

import requests
from requests.adapters import HTTPAdapter

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "instance", "base_mercado_pncp.db")

URL_ITENS = "https://dadosabertos.compras.gov.br/modulo-contratacoes/2_consultarItensContratacoes_PNCP_14133"
URL_RESULTADOS = "https://dadosabertos.compras.gov.br/modulo-contratacoes/3_consultarResultadoItensContratacoes_PNCP_14133"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

TAMANHO_PAGINA = 500

_DB_LOCK = threading.Lock()
_STOP_EVENT = threading.Event()
_THREAD_LOCAL = threading.local()


def conectar_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=60, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-128000;")
    conn.execute("PRAGMA mmap_size=268435456;")
    conn.execute("PRAGMA busy_timeout=60000;")
    return conn


def obter_sessao_thread():
    sess = getattr(_THREAD_LOCAL, "sessao", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update(HEADERS)
        _THREAD_LOCAL.sessao = sess
    return sess


def inicializar_tabelas(conn):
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


def reconstruir_fts(conn):
    """Reconstrói o índice FTS5 de uma só vez em lote (muito mais rápido que por página)."""
    inicio = time.time()
    print("\n=== RECONSTRUINDO ÍNDICE DE BUSCA RÁPIDA (itens_fts) ===")
    with _DB_LOCK:
        conn.execute("DELETE FROM itens_fts")
        conn.execute(
            """
            INSERT INTO itens_fts (id_compra_item, descricao_resumida, descricao_detalhada, nome_pdm)
            SELECT id_compra_item, descricao_resumida, descricao_detalhada, nome_pdm
            FROM itens_14133
            """
        )
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM itens_14133").fetchone()[0]
    print(f"  [OK] Índice itens_fts atualizado ({total:,} itens) em {time.time() - inicio:.1f}s.")


def limpar_lixo_banco(conn):
    """Remove itens sem resultado homologado (tem_resultado = 0), limpa FTS5 e compacta o banco."""
    print("\n=== LIMPANDO ITENS SEM RESULTADO HOMOLOGADO ===")
    with _DB_LOCK:
        antes_i = conn.execute("SELECT COUNT(*) FROM itens_14133").fetchone()[0]
        antes_r = conn.execute("SELECT COUNT(*) FROM resultados_14133").fetchone()[0]

        cur_del = conn.execute("DELETE FROM itens_14133 WHERE COALESCE(tem_resultado, 0) = 0")
        removidos_itens = cur_del.rowcount or 0

        conn.execute("DELETE FROM itens_fts")
        conn.execute("DELETE FROM sync_checkpoints WHERE chave LIKE 'itens:%' AND status != 'concluido'")
        conn.commit()

        print(f"  Itens sem resultado removidos: {removidos_itens:,}")
        print("  Compactando banco SQLite (VACUUM)...")
        conn.execute("VACUUM")

        depois_i = conn.execute("SELECT COUNT(*) FROM itens_14133").fetchone()[0]
    print(f"  [OK] Limpeza concluída! itens_14133: {antes_i:,} -> {depois_i:,} | resultados_14133 mantidos: {antes_r:,}")


def gerar_fatias(data_ini, data_fim, dias=5):
    fatias = []
    atual = data_ini
    while atual <= data_fim:
        fim_fatia = min(atual + timedelta(days=dias - 1), data_fim)
        if fim_fatia == atual and dias > 1:
            atual_efetivo = atual - timedelta(days=1)
        else:
            atual_efetivo = atual
        fatias.append((atual_efetivo.isoformat(), fim_fatia.isoformat()))
        atual = fim_fatia + timedelta(days=1)
    return fatias


def requisitar_json(url, params, tentativas=4, timeout=(10, 45)):
    sessao = obter_sessao_thread()
    for tentativa in range(1, tentativas + 1):
        if _STOP_EVENT.is_set():
            return None
        try:
            resp = sessao.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                if not resp.text or not resp.text.strip():
                    return {"resultado": [], "totalRegistros": 0, "totalPaginas": 0}
                return resp.json()
            if resp.status_code == 204:
                return {"resultado": [], "totalRegistros": 0, "totalPaginas": 0}
            if resp.status_code in (429, 500, 502, 503, 504):
                espera = min(15.0, 2.0 * tentativa)
                print(f"  [AVISO] HTTP {resp.status_code} (tentativa {tentativa}/{tentativas}), aguardando {espera:.0f}s...")
                time.sleep(espera)
                continue
            print(f"  [ERRO] HTTP {resp.status_code}: {resp.text[:160]}")
            return None
        except requests.exceptions.RequestException as exc:
            espera = min(15.0, 2.5 * tentativa)
            print(f"  [AVISO] {type(exc).__name__} (tentativa {tentativa}/{tentativas}), aguardando {espera:.0f}s...")
            time.sleep(espera)
    return None


def obter_checkpoint(conn, chave):
    with _DB_LOCK:
        return conn.execute(
            "SELECT status, ultima_pagina, total_registros FROM sync_checkpoints WHERE chave = ?",
            (chave,),
        ).fetchone()


def salvar_checkpoint(conn, chave, status, ultima_pagina, total_registros):
    conn.execute(
        """
        INSERT INTO sync_checkpoints (chave, status, ultima_pagina, total_registros, atualizado_em)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(chave) DO UPDATE SET
            status = excluded.status,
            ultima_pagina = excluded.ultima_pagina,
            total_registros = excluded.total_registros,
            atualizado_em = excluded.atualizado_em
        """,
        (chave, status, ultima_pagina, total_registros, datetime.now().isoformat(timespec="seconds")),
    )


def salvar_lote_itens(conn, registros):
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


def salvar_lote_resultados(conn, registros):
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


def sincronizar_fatia(conn, tipo, ini_str, fim_str, forcar=False, rotulo_progresso=""):
    if _STOP_EVENT.is_set():
        return 0

    chave = f"{tipo}:{ini_str}:{fim_str}"
    cp = obter_checkpoint(conn, chave)
    if cp and cp[0] == "concluido" and not forcar:
        return -1

    pagina_inicial = 1 if (not cp or forcar) else max(1, (cp[1] or 0) + 1)
    url = URL_ITENS if tipo == "itens" else URL_RESULTADOS
    campo_ini = "dataInclusaoPncpInicial" if tipo == "itens" else "dataResultadoPncpInicial"
    campo_fim = "dataInclusaoPncpFinal" if tipo == "itens" else "dataResultadoPncpFinal"

    pagina = pagina_inicial
    total_salvos = 0
    total_api = 0
    t0 = time.time()

    while not _STOP_EVENT.is_set():
        params = {
            campo_ini: ini_str,
            campo_fim: fim_str,
            "pagina": pagina,
            "tamanhoPagina": TAMANHO_PAGINA,
        }
        if tipo == "itens":
            params["temResultado"] = "true"

        dados = requisitar_json(url, params)
        if dados is None:
            with _DB_LOCK:
                salvar_checkpoint(conn, chave, "parcial", pagina - 1, total_api)
                conn.commit()
            print(f"  [PARCIAL] {chave} parou na pág. {pagina} (retoma na próxima execução).")
            return total_salvos

        lote = dados.get("resultado") or []
        total_api = int(dados.get("totalRegistros") or 0)
        total_pags = int(dados.get("totalPaginas") or 0)

        if not lote:
            break

        with _DB_LOCK:
            qtd = salvar_lote_itens(conn, lote) if tipo == "itens" else salvar_lote_resultados(conn, lote)
            total_salvos += qtd
            salvar_checkpoint(conn, chave, "em_andamento", pagina, total_api)
            conn.commit()

        if pagina == 1 or pagina % 10 == 0 or (total_pags and pagina >= total_pags):
            vel = total_salvos / max(0.1, time.time() - t0)
            prefixo = f"{rotulo_progresso} " if rotulo_progresso else ""
            print(
                f"  {prefixo}[{tipo.upper()}] {ini_str} a {fim_str} | "
                f"pág {pagina}/{total_pags or '?'} | +{total_salvos:,} reg. ({vel:.0f} reg/s)"
            )

        if (total_pags and pagina >= total_pags) or len(lote) < TAMANHO_PAGINA:
            break

        pagina += 1
        time.sleep(0.05)

    if not _STOP_EVENT.is_set():
        with _DB_LOCK:
            salvar_checkpoint(conn, chave, "concluido", pagina, total_api)
            conn.commit()
    return total_salvos


def _executar_bloco_fatias(conn, tipo, fatias, workers):
    total_fatias = len(fatias)
    pendentes = []
    puladas = 0

    for ini_s, fim_s in fatias:
        cp = obter_checkpoint(conn, f"{tipo}:{ini_s}:{fim_s}")
        if cp and cp[0] == "concluido":
            puladas += 1
        else:
            pendentes.append((ini_s, fim_s))

    if puladas:
        print(f"  [INFO] {puladas}/{total_fatias} fatia(s) de {tipo.upper()} já concluídas (puladas).")

    if not pendentes:
        return 0

    novos_total = 0
    concluidas_agora = puladas

    if workers <= 1:
        for ini_s, fim_s in pendentes:
            if _STOP_EVENT.is_set():
                break
            concluidas_agora += 1
            rotulo = f"[{concluidas_agora}/{total_fatias} | {concluidas_agora * 100 / total_fatias:.1f}%]"
            res = sincronizar_fatia(conn, tipo, ini_s, fim_s, rotulo_progresso=rotulo)
            if res > 0:
                novos_total += res
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futuros = {}
            for idx, (ini_s, fim_s) in enumerate(pendentes, start=1):
                num_fatia = puladas + idx
                rotulo = f"[{num_fatia}/{total_fatias} | {num_fatia * 100 / total_fatias:.1f}%]"
                fut = pool.submit(sincronizar_fatia, conn, tipo, ini_s, fim_s, False, rotulo)
                futuros[fut] = (ini_s, fim_s)

            for fut in as_completed(futuros):
                if _STOP_EVENT.is_set():
                    break
                res = fut.result()
                if res > 0:
                    novos_total += res

    return novos_total


def executar_carga_anos(conn, anos, workers=3):
    hoje = date.today()
    novos_itens = 0
    for ano in sorted(anos, reverse=True):
        if _STOP_EVENT.is_set():
            break
        data_ini = date(ano, 1, 1)
        data_fim = hoje if ano == hoje.year else date(ano, 12, 31)
        print(f"\n=== SINCRONIZANDO ANO {ano} ({data_ini} a {data_fim}) | workers={workers} ===")

        fatias_res = gerar_fatias(data_ini, data_fim, dias=3)
        print(f"\n[1/2] Baixando RESULTADOS HOMOLOGADOS de {ano} ({len(fatias_res)} fatias)...")
        _executar_bloco_fatias(conn, "resultados", fatias_res, workers=workers)

        fatias_it = gerar_fatias(data_ini, data_fim, dias=5)
        print(f"\n[2/2] Baixando ITENS HOMOLOGADOS (temResultado=true) de {ano} ({len(fatias_it)} fatias)...")
        novos_itens += _executar_bloco_fatias(conn, "itens", fatias_it, workers=workers)
    return novos_itens


def executar_incremental(conn, dias_janela=3):
    hoje = date.today()
    ini = (hoje - timedelta(days=dias_janela)).isoformat()
    fim = hoje.isoformat()
    print(f"\n[{datetime.now().strftime('%H:%M:%S')}] Atualização incremental ({ini} a {fim})...")
    sincronizar_fatia(conn, "resultados", ini, fim, forcar=True)
    novos_it = sincronizar_fatia(conn, "itens", ini, fim, forcar=True)
    if novos_it > 0:
        reconstruir_fts(conn)


def main():
    parser = argparse.ArgumentParser(description="Baixa base local PNCP/Compras.gov.br (Lei 14.133)")
    parser.add_argument("--anos", nargs="+", type=int, default=[date.today().year], help="Ex.: --anos 2026 ou --anos 2025 2026")
    parser.add_argument("--workers", type=int, default=3, help="Threads simultâneas por etapa (padrão: 3; use 1 para sequencial)")
    parser.add_argument("--continuo", action="store_true", help="Após carga inicial, mantém atualizando novos homologados")
    parser.add_argument("--intervalo-min", type=int, default=60, help="Intervalo em minutos no modo contínuo (padrão: 60)")
    parser.add_argument("--limpar-lixo", action="store_true", help="Remove itens sem resultado homologado (tem_resultado=0) e compacta o banco")
    parser.add_argument("--so-limpar", action="store_true", help="Apenas executa a limpeza, reconstrói FTS e encerra")
    args = parser.parse_args()

    workers = max(1, min(6, args.workers))
    conn = conectar_db()
    inicializar_tabelas(conn)

    try:
        if args.limpar_lixo:
            limpar_lixo_banco(conn)
            if args.so_limpar:
                reconstruir_fts(conn)
                return

        executar_carga_anos(conn, args.anos, workers=workers)
        if not _STOP_EVENT.is_set():
            reconstruir_fts(conn)

        tot_i = conn.execute("SELECT COUNT(*) FROM itens_14133").fetchone()[0]
        tot_r = conn.execute("SELECT COUNT(*) FROM resultados_14133").fetchone()[0]
        print(f"\n[OK] Carga finalizada! Base local em: {DB_PATH}")
        print(f"     Total itens_14133 (homologados): {tot_i:,} | Total resultados_14133: {tot_r:,}")

        if args.continuo and not _STOP_EVENT.is_set():
            print(f"\n[MODO CONTÍNUO] Atualizando novos homologados a cada {args.intervalo_min} min (Ctrl+C para sair)...")
            while not _STOP_EVENT.is_set():
                time.sleep(max(60, args.intervalo_min * 60))
                executar_incremental(conn, dias_janela=3)
    except KeyboardInterrupt:
        _STOP_EVENT.set()
        print("\n[INTERROMPIDO] Progresso salvo no checkpoint. Na próxima execução ele continua de onde parou.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()