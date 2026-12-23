import collections
import csv
import io
import json
import os
import re
import sqlite3
import sys
import time
import zipfile
from datetime import datetime

import requests

BASE_DAV_URL = "https://arquivos.receitafederal.gov.br/public.php/dav/files/YggdBLfdninEJX9/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "instance", "database.db")
TMP_DIR = os.path.join(BASE_DIR, "instance", "_tmp_receita")
CHECKPOINT_PATH = os.path.join(BASE_DIR, "instance", "checkpoint_receita_es.json")

MAPA_SITUACAO = {
    "01": "NULA",
    "02": "ATIVA",
    "03": "SUSPENSA",
    "04": "INAPTA",
    "08": "BAIXADA",
    "1": "NULA",
    "2": "ATIVA",
    "3": "SUSPENSA",
    "4": "INAPTA",
    "8": "BAIXADA",
}


def descobrir_pasta_e_zips():
    """Consulta o WebDAV oficial da Receita e retorna a pasta YYYY-MM mais recente e os Estabelecimentos*.zip."""
    print("[1/4] Consultando repositório oficial da Receita Federal...")
    r = requests.request("PROPFIND", BASE_DAV_URL, headers={**HEADERS, "Depth": "1"}, timeout=30)
    if r.status_code not in (200, 207):
        raise RuntimeError(f"Falha ao listar pastas da Receita (HTTP {r.status_code}).")

    pastas = sorted(set(re.findall(r"20\d{2}-\d{2}", r.text)))
    if not pastas:
        raise RuntimeError("Nenhuma pasta mensal (YYYY-MM) localizada no WebDAV da Receita.")

    pasta_atual = pastas[-1]
    url_pasta = f"{BASE_DAV_URL}{pasta_atual}/"
    r2 = requests.request("PROPFIND", url_pasta, headers={**HEADERS, "Depth": "1"}, timeout=30)
    if r2.status_code not in (200, 207):
        raise RuntimeError(f"Falha ao listar arquivos em {pasta_atual} (HTTP {r2.status_code}).")

    zips = sorted(
        set(re.findall(r"Estabelecimentos\d+\.zip", r2.text, flags=re.IGNORECASE)),
        key=lambda nome: int(re.search(r"\d+", nome).group()),
    )
    if not zips:
        raise RuntimeError(f"Nenhum arquivo Estabelecimentos*.zip encontrado em {pasta_atual}.")

    print(f"      Pasta selecionada: {pasta_atual} | Arquivos encontrados: {len(zips)} ({zips[0]} .. {zips[-1]})")
    return pasta_atual, url_pasta, zips


def carregar_checkpoint(pasta_atual):
    if not os.path.isfile(CHECKPOINT_PATH):
        return {"pasta": pasta_atual, "concluidos": []}
    try:
        with open(CHECKPOINT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("pasta") != pasta_atual:
            return {"pasta": pasta_atual, "concluidos": []}
        return data
    except Exception:
        return {"pasta": pasta_atual, "concluidos": []}


def salvar_checkpoint(data):
    os.makedirs(os.path.dirname(CHECKPOINT_PATH), exist_ok=True)
    with open(CHECKPOINT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def carregar_cnpjs_alvo(conn):
    print("[2/4] Carregando CNPJs da tabela empresas_es_prospeccao...")
    rows = conn.execute("SELECT cnpj FROM empresas_es_prospeccao").fetchall()
    cnpjs = {re.sub(r"\D", "", str(r[0] or "")).zfill(14) for r in rows if r[0]}
    cnpjs = {c for c in cnpjs if len(c) == 14}
    print(f"      Total de CNPJs do ES carregados para cruzamento: {len(cnpjs):,}")
    return cnpjs


def baixar_arquivo(url, destino, tentativas=3):
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    for tentativa in range(1, tentativas + 1):
        try:
            with requests.get(url, headers=HEADERS, stream=True, timeout=(20, 120)) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                total = int(resp.headers.get("Content-Length") or 0)
                baixado = 0
                ultimo_print = time.time()
                with open(destino, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=1024 * 512):
                        if not chunk:
                            continue
                        f.write(chunk)
                        baixado += len(chunk)
                        agora = time.time()
                        if agora - ultimo_print >= 2.0:
                            if total > 0:
                                pct = (baixado / total) * 100
                                print(
                                    f"\r      Baixando... {baixado / (1024*1024):.1f} MB / "
                                    f"{total / (1024*1024):.1f} MB ({pct:.1f}%)",
                                    end="",
                                    flush=True,
                                )
                            else:
                                print(f"\r      Baixando... {baixado / (1024*1024):.1f} MB", end="", flush=True)
                            ultimo_print = agora
                print(f"\r      Download concluído: {baixado / (1024*1024):.1f} MB" + " " * 25)
                return True
        except Exception as exc:
            print(f"\n      [AVISO] Erro no download (tentativa {tentativa}/{tentativas}): {exc}")
            time.sleep(3 * tentativa)
    return False


def formatar_telefone(ddd1, tel1, ddd2, tel2):
    partes = []
    for ddd, tel in ((ddd1, tel1), (ddd2, tel2)):
        d = re.sub(r"\D", "", str(ddd or ""))
        t = re.sub(r"\D", "", str(tel or ""))
        if t:
            fmt = f"({d}) {t}" if d else t
            if fmt not in partes:
                partes.append(fmt)
    return " / ".join(partes)


def limpar_email(valor):
    s = str(valor or "").strip().lower()
    if "@" not in s or " " in s or len(s) < 6:
        return ""
    return s


def gravar_lote(conn, lote):
    if not lote:
        return
    conn.executemany(
        """
        UPDATE empresas_es_prospeccao
        SET email_receita = CASE
                WHEN TRIM(COALESCE(?, '')) != '' THEN ?
                ELSE email_receita
            END,
            telefone_receita = CASE
                WHEN TRIM(COALESCE(telefone_receita, '')) = '' AND TRIM(COALESCE(?, '')) != '' THEN ?
                ELSE telefone_receita
            END,
            situacao_cadastral = CASE
                WHEN TRIM(COALESCE(situacao_cadastral, '')) = '' AND TRIM(COALESCE(?, '')) != '' THEN ?
                ELSE situacao_cadastral
            END,
            nome_fantasia = CASE
                WHEN TRIM(COALESCE(nome_fantasia, '')) = '' AND TRIM(COALESCE(?, '')) != '' THEN ?
                ELSE nome_fantasia
            END,
            updated_at = CURRENT_TIMESTAMP
        WHERE cnpj = ?
        """,
        lote,
    )
    conn.commit()


def processar_zip(caminho_zip, cnpjs_alvo, conn):
    atualizados = 0
    com_email = 0
    lote = []
    t0 = time.time()

    with zipfile.ZipFile(caminho_zip, "r") as zf:
        membros = [m for m in zf.namelist() if not m.endswith("/")]
        for membro in membros:
            with zf.open(membro, "r") as raw_stream:
                text_stream = io.TextIOWrapper(raw_stream, encoding="latin-1", errors="replace", newline="")
                reader = csv.reader(text_stream, delimiter=";", quotechar='"')
                for row in reader:
                    if len(row) < 28:
                        continue
                    # Filtro rápido: apenas Espírito Santo
                    if row[19].strip().upper() != "ES":
                        continue

                    cnpj = row[0].strip().zfill(8) + row[1].strip().zfill(4) + row[2].strip().zfill(2)
                    if cnpj not in cnpjs_alvo:
                        continue

                    email = limpar_email(row[27])
                    telefone = formatar_telefone(row[21], row[22], row[23], row[24])
                    sit_cod = row[5].strip()
                    situacao = MAPA_SITUACAO.get(sit_cod, "")
                    fantasia = row[4].strip()

                    if not email and not telefone and not situacao and not fantasia:
                        continue

                    if email:
                        com_email += 1
                    atualizados += 1
                    lote.append((email, email, telefone, telefone, situacao, situacao, fantasia, fantasia, cnpj))

                    if len(lote) >= 3000:
                        gravar_lote(conn, lote)
                        lote.clear()

    if lote:
        gravar_lote(conn, lote)
        lote.clear()

    dt = time.time() - t0
    print(f"      Processado em {dt:.1f}s -> {atualizados:,} empresas ES encontradas ({com_email:,} com e-mail)")
    return atualizados, com_email


def imprimir_diagnostico_final(conn):
    print("\n[4/4] Diagnóstico atualizado da base ES (empresas_es_prospeccao):")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT situacao_cadastral, descartada_pre_filtro, enriquecido_em,
               checado_licitacao_em, atuacao_licitacao_sinalizada,
               email_receita, email_complementar, telefone_receita
        FROM empresas_es_prospeccao
        """
    ).fetchall()

    get_em = lambda r: (r["email_complementar"] or r["email_receita"] or "").strip().lower()
    freq = collections.Counter(get_em(r) for r in rows if "@" in get_em(r))

    total_com_email = sum(1 for r in rows if "@" in get_em(r))
    total_com_tel = sum(1 for r in rows if (r["telefone_receita"] or "").strip())

    val = [
        r for r in rows
        if (r["enriquecido_em"] or "").strip()
        and r["descartada_pre_filtro"] == 0
        and "ATIVA" in (r["situacao_cadastral"] or "").upper()
    ]
    sem_lic = [
        r for r in val
        if (r["checado_licitacao_em"] or "").strip()
        and r["atuacao_licitacao_sinalizada"] == 0
    ]
    com_em = [get_em(r) for r in sem_lic if "@" in get_em(r)]

    genericos = {
        "gmail.com", "hotmail.com", "outlook.com", "yahoo.com", "yahoo.com.br",
        "uol.com.br", "bol.com.br", "terra.com.br", "ig.com.br", "live.com",
        "icloud.com", "globo.com", "msn.com", "hotmail.com.br",
    }
    termos_contab = (
        "contabil", "contador", "contabilidade", "escritorio",
        "fiscal", "tribut", "assessoria", "dp@", "rh@", "folha@",
    )
    is_cont = lambda e: freq[e] >= 3 or any(k in e for k in termos_contab)

    cont_l = [e for e in com_em if is_cont(e)]
    gen_l = [e for e in com_em if not is_cont(e) and e.split("@")[-1] in genericos]
    corp_l = [e for e in com_em if not is_cont(e) and e.split("@")[-1] not in genericos]

    print(f"      Total ES na base:                     {len(rows):,}")
    print(f"      Total ES COM e-mail oficial:          {total_com_email:,}")
    print(f"      Total ES COM telefone oficial:        {total_com_tel:,}")
    print("      --------------------------------------------------")
    print(f"      Validadas BrasilAPI + Sem licitação:  {len(sem_lic):,}")
    print(f"      Desse grupo, COM e-mail:              {len(com_em):,}")
    print(f"        -> Corporativo próprio (OURO):      {len(corp_l):,}")
    print(f"        -> Genérico (Gmail/Hotmail/etc):    {len(gen_l):,}")
    print(f"        -> Barrado (Contabilidade/3+ CNPJ): {len(cont_l):,}")
    if corp_l:
        print(f"      Exemplos corporativos:                {corp_l[:6]}")


def main():
    if not os.path.isfile(DB_PATH):
        print(f"[ERRO] Banco não encontrado em: {DB_PATH}")
        sys.exit(1)

    pasta_atual, url_pasta, zips = descobrir_pasta_e_zips()
    ckpt = carregar_checkpoint(pasta_atual)
    concluidos = set(ckpt.get("concluidos") or [])

    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")

    try:
        cnpjs_alvo = carregar_cnpjs_alvo(conn)
        print(f"[3/4] Iniciando importação ({len(concluidos)}/{len(zips)} arquivos já concluídos)...")

        for idx, nome_zip in enumerate(zips, start=1):
            if nome_zip in concluidos:
                print(f"  [{idx}/{len(zips)}] {nome_zip} -> já processado (pulando)")
                continue

            url_zip = f"{url_pasta}{nome_zip}"
            caminho_tmp = os.path.join(TMP_DIR, nome_zip)
            print(f"\n  [{idx}/{len(zips)}] {nome_zip} ({datetime.now().strftime('%H:%M:%S')})")

            ok = baixar_arquivo(url_zip, caminho_tmp)
            if not ok:
                print(f"      [ERRO] Não foi possível baixar {nome_zip}. Rode o script novamente para retomar.")
                sys.exit(1)

            try:
                processar_zip(caminho_tmp, cnpjs_alvo, conn)
                concluidos.add(nome_zip)
                ckpt["concluidos"] = sorted(concluidos)
                salvar_checkpoint(ckpt)
            finally:
                if os.path.isfile(caminho_tmp):
                    try:
                        os.remove(caminho_tmp)
                    except Exception:
                        pass

        imprimir_diagnostico_final(conn)
        print("\nConcluído com sucesso!")
    except KeyboardInterrupt:
        print("\n[PAUSADO] Interrompido pelo usuário. Rode novamente para continuar do checkpoint.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()