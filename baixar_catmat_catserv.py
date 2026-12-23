import csv
import json
import os
import time
import requests

BASE_URL = "https://dadosabertos.compras.gov.br"
PASTA_SAIDA = os.path.join("instance", "catalogo_oficial")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def buscar_paginado(endpoint, params_base=None, max_paginas=None, delay=0.25):
    url = BASE_URL + endpoint
    pagina = 1
    todos = []
    params = dict(params_base or {})
    params.setdefault("tamanhoPagina", 500)

    while True:
        params["pagina"] = pagina
        dados = None

        for tentativa in range(1, 4):
            try:
                resp = requests.get(url, params=params, headers=HEADERS, timeout=30)
                if resp.status_code == 200:
                    dados = resp.json() if resp.text.strip() else {}
                    break
                if resp.status_code == 204:
                    return todos
                print(f"  [aviso] {endpoint} pag={pagina} HTTP {resp.status_code} (tentativa {tentativa})")
                time.sleep(1.5 * tentativa)
            except Exception as exc:
                print(f"  [erro] {endpoint} pag={pagina} tentativa {tentativa}: {exc}")
                time.sleep(2 * tentativa)

        if dados is None:
            print(f"  [parada] Falha persistente em {endpoint} na pagina {pagina}.")
            break

        lote = dados.get("resultado") or []
        if not lote:
            break

        todos.extend(lote)
        total_reg = dados.get("totalRegistros")
        total_pag = dados.get("totalPaginas")

        if pagina == 1 or pagina % 10 == 0:
            print(f"  {endpoint} -> pag {pagina} | acumulados: {len(todos)} | totalRegistros: {total_reg}")

        if total_pag and pagina >= int(total_pag):
            break
        if len(lote) < int(params["tamanhoPagina"]):
            break
        if max_paginas and pagina >= max_paginas:
            print(f"  [limite] Atingido max_paginas={max_paginas} em {endpoint}.")
            break

        pagina += 1
        time.sleep(delay)

    return todos


def salvar_json_e_csv(nome_base, registros):
    os.makedirs(PASTA_SAIDA, exist_ok=True)
    caminho_json = os.path.join(PASTA_SAIDA, f"{nome_base}.json")
    with open(caminho_json, "w", encoding="utf-8") as f:
        json.dump(registros, f, ensure_ascii=False, indent=2)

    caminho_csv = os.path.join(PASTA_SAIDA, f"{nome_base}.csv")
    if registros:
        colunas = []
        vistas = set()
        for item in registros:
            for k in item.keys():
                if k not in vistas:
                    vistas.add(k)
                    colunas.append(k)
        with open(caminho_csv, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=colunas, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(registros)

    print(f"  [salvo] {len(registros)} registro(s) -> {caminho_json} e {caminho_csv}")


def main():
    print("=== 1. CATMAT (MATERIAIS) ===")
    grupos_mat = buscar_paginado("/modulo-material/1_consultarGrupoMaterial")
    salvar_json_e_csv("catmat_grupos", grupos_mat)

    classes_mat = buscar_paginado("/modulo-material/2_consultarClasseMaterial")
    salvar_json_e_csv("catmat_classes", classes_mat)

    pdms_mat = buscar_paginado("/modulo-material/3_consultarPdmMaterial")
    salvar_json_e_csv("catmat_pdms", pdms_mat)

    # Se quiser baixar TODOS os itens CATMAT sem limite, mude max_paginas=None
    # (atenção: são muitos registros e pode levar vários minutos).
    itens_mat = buscar_paginado("/modulo-material/4_consultarItemMaterial", max_paginas=5)
    salvar_json_e_csv("catmat_itens_amostra", itens_mat)

    print("\n=== 2. CATSERV (SERVIÇOS) ===")
    secoes_srv = buscar_paginado("/modulo-servico/1_consultarSecaoServico")
    salvar_json_e_csv("catserv_secoes", secoes_srv)

    divisoes_srv = buscar_paginado("/modulo-servico/2_consultarDivisaoServico")
    salvar_json_e_csv("catserv_divisoes", divisoes_srv)

    grupos_srv = buscar_paginado("/modulo-servico/3_consultarGrupoServico")
    salvar_json_e_csv("catserv_grupos", grupos_srv)

    classes_srv = buscar_paginado("/modulo-servico/4_consultarClasseServico")
    salvar_json_e_csv("catserv_classes", classes_srv)

    # Se quiser baixar TODOS os itens CATSERV sem limite, mude max_paginas=None
    itens_srv = buscar_paginado("/modulo-servico/6_consultarItemServico", max_paginas=5)
    salvar_json_e_csv("catserv_itens_amostra", itens_srv)

    print("\nConcluído!")


if __name__ == "__main__":
    main()