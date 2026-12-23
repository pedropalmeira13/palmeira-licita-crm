# -*- coding: utf-8 -*-
"""
Baixador oficial de planilhas CSV do PCA (PNCP) para as pastas locais pca/2026 e pca/2027.

Uso no CMD:
  python baixar_pca.py            -> baixa 2027 e 2026
  python baixar_pca.py 2027       -> baixa apenas 2027
  python baixar_pca.py 2026       -> baixa apenas 2026
  python baixar_pca.py 2027 ES    -> baixa apenas 2027 do estado ES (se quiser testar rápido)
"""

import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

URL_SEARCH = "https://pncp.gov.br/api/search/"
URL_CSV = "https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/pca/{ano}/csv"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://pncp.gov.br/",
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PASTA_PCA = os.path.join(BASE_DIR, "pca")
WORKERS = 4
TAM_PAGINA = 100


def limpar_cnpj(valor):
    return re.sub(r"\D", "", str(valor or ""))


def sanitizar_nome(texto, max_len=65):
    s = re.sub(r'[<>:"/\\|?*\r\n\t]+', " ", str(texto or "")).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:max_len].strip(" .-_") or "ORGAO"


def listar_orgaos_pca(ano, uf_filtro=None):
    """Percorre o /api/search/?tipos_documento=pcaorgao e devolve lista única de órgãos."""
    sess = requests.Session()
    sess.headers.update(HEADERS)
    orgaos = {}
    pagina = 1
    total_api = None

    print(f"\n=== Listando órgãos com PCA {ano}" + (f" (UF={uf_filtro})" if uf_filtro else " (Brasil)") + " ===")
    while True:
        params = {
            "q": "",
            "tipos_documento": "pcaorgao",
            "pagina": pagina,
            "tam_pagina": TAM_PAGINA,
            "esferas": "",
            "orgaos": "",
            "poderes": "",
            "anos": str(ano),
            "ordenacao": "-data",
        }
        if uf_filtro:
            params["ufs"] = uf_filtro.upper()

        resp = None
        for tentativa in range(1, 4):
            try:
                resp = sess.get(URL_SEARCH, params=params, timeout=30)
                if resp.status_code == 200:
                    break
                time.sleep(1.5 * tentativa)
            except Exception as exc:
                print(f"  [aviso] Página {pagina} tentativa {tentativa}: {exc}")
                time.sleep(2 * tentativa)

        if resp is None or resp.status_code != 200:
            print(f"  [parada] Falha ao ler página {pagina} (HTTP {resp.status_code if resp else 'erro'}).")
            break

        dados = resp.json() if resp.text else {}
        if total_api is None:
            total_api = int(dados.get("total") or 0)
            print(f"  Total informado pelo PNCP para {ano}: {total_api} órgão(s)")

        itens = dados.get("items") or []
        if not itens:
            break

        for it in itens:
            cnpj = limpar_cnpj(it.get("orgao_cnpj") or it.get("cnpj") or "")
            if len(cnpj) != 14:
                continue
            nome = it.get("orgao_nome") or it.get("title") or "ORGAO"
            uf = str(it.get("uf") or it.get("uf_sigla") or "BR").strip().upper()[:2] or "BR"
            if uf_filtro and uf != "BR" and uf != uf_filtro.upper():
                continue
            if cnpj not in orgaos:
                orgaos[cnpj] = {"cnpj": cnpj, "nome": nome, "uf": uf}

        if pagina % 10 == 0 or len(itens) < TAM_PAGINA:
            print(f"  Página {pagina} lida -> {len(orgaos)} órgãos únicos acumulados...")

        if len(itens) < TAM_PAGINA:
            break
        if total_api and pagina * TAM_PAGINA >= total_api:
            break
        pagina += 1
        time.sleep(0.15)

    sess.close()
    return list(orgaos.values())


def cnpjs_ja_baixados(pasta_ano):
    """Identifica CNPJs que já possuem arquivo .csv salvo na pasta do ano."""
    existentes = set()
    if not os.path.isdir(pasta_ano):
        return existentes
    for arq in os.listdir(pasta_ano):
        if not arq.lower().endswith(".csv"):
            continue
        m = re.search(r"(\d{14})", arq)
        if m:
            caminho = os.path.join(pasta_ano, arq)
            if os.path.getsize(caminho) > 0:
                existentes.add(m.group(1))
    return existentes


def baixar_csv_orgao(orgao, ano, pasta_ano):
    cnpj = orgao["cnpj"]
    uf = orgao["uf"]
    nome_limpo = sanitizar_nome(orgao["nome"])
    nome_arquivo = f"{uf} - {cnpj} - {nome_limpo} - {ano}.csv"
    destino = os.path.join(pasta_ano, nome_arquivo)
    temp = destino + ".tmp"
    url = URL_CSV.format(cnpj=cnpj, ano=ano)

    for tentativa in range(1, 4):
        try:
            r = requests.get(url, headers=HEADERS, timeout=60, stream=True)
            if r.status_code == 200:
                total_bytes = 0
                with open(temp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
                            total_bytes += len(chunk)
                if total_bytes > 50:
                    os.replace(temp, destino)
                    return "OK", nome_arquivo, total_bytes
                if os.path.exists(temp):
                    os.remove(temp)
                return "VAZIO", nome_arquivo, 0
            if r.status_code in (204, 404):
                return "SEM_CSV", nome_arquivo, 0
            time.sleep(1.5 * tentativa)
        except Exception as exc:
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass
            if tentativa == 3:
                return f"ERRO({type(exc).__name__})", nome_arquivo, 0
            time.sleep(2 * tentativa)

    return "FALHA", nome_arquivo, 0


def executar_ano(ano, uf_filtro=None):
    pasta_ano = os.path.join(PASTA_PCA, str(ano))
    os.makedirs(pasta_ano, exist_ok=True)

    orgaos = listar_orgaos_pca(ano, uf_filtro=uf_filtro)
    if not orgaos:
        print(f"Nenhum órgão encontrado para {ano}.")
        return

    ja_tem = cnpjs_ja_baixados(pasta_ano)
    pendentes = [o for o in orgaos if o["cnpj"] not in ja_tem]
    print(f"  Já baixados na pasta pca/{ano}: {len(ja_tem)} | Faltam baixar: {len(pendentes)}")

    if not pendentes:
        print(f"  Pasta pca/{ano} já está 100% atualizada!")
        return

    ok = erros = vazios = 0
    total = len(pendentes)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futuros = {
            pool.submit(baixar_csv_orgao, org, ano, pasta_ano): org
            for org in pendentes
        }
        for idx, fut in enumerate(as_completed(futuros), start=1):
            status, nome_arq, tamanho = fut.result()
            if status == "OK":
                ok += 1
                kb = tamanho / 1024
                print(f"  [{idx}/{total}] OK ({kb:.1f} KB) -> {nome_arq}")
            elif status in ("VAZIO", "SEM_CSV"):
                vazios += 1
            else:
                erros += 1
                print(f"  [{idx}/{total}] {status} -> {nome_arq}")

    print(f"=== Fim PCA {ano}: {ok} baixados | {vazios} vazios | {erros} erros ===\n")


if __name__ == "__main__":
    anos_alvo = [2027, 2026]
    uf_alvo = None

    if len(sys.argv) >= 2 and sys.argv[1].isdigit():
        anos_alvo = [int(sys.argv[1])]
    if len(sys.argv) >= 3 and len(sys.argv[2]) == 2:
        uf_alvo = sys.argv[2].upper()

    for ano_exec in anos_alvo:
        executar_ano(ano_exec, uf_filtro=uf_alvo)