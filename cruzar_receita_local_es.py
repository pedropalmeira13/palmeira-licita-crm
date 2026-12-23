# -*- coding: utf-8 -*-
"""
Cruzamento local da Receita Federal para empresas_es_prospeccao.

Uso:
  1) Dry-run (sem alterar o banco):
     python cruzar_receita_local_es.py

  2) Cruzar arquivos locais já existentes em uma pasta (ex.: instance/receita_es):
     python cruzar_receita_local_es.py --pasta-local instance/receita_es --aplicar

  3) Baixar e cruzar blocos complementares (Empresas, Sócios, Simples) da Receita:
     python cruzar_receita_local_es.py --baixar-complementos --aplicar
"""

import argparse
import csv
import io
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime

import requests

BASE_DAV_URL = "https://arquivos.receitafederal.gov.br/public.php/dav/files/YggdBLfdninEJX9/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH_PADRAO = os.path.join(BASE_DIR, "instance", "database.db")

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

MAPA_PORTE = {
    "00": "NAO INFORMADO",
    "01": "MICRO EMPRESA",
    "03": "EMPRESA DE PEQUENO PORTE",
    "05": "DEMAIS",
}


def normalizar_cnpj(valor):
    dig = re.sub(r"\D", "", str(valor or ""))
    return dig.zfill(14) if dig else ""


def limpar_email(valor):
    s = str(valor or "").strip().lower()
    if "@" not in s or " " in s or len(s) < 6:
        return ""
    return s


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


def converter_capital(valor):
    txt = str(valor or "").strip().replace(".", "").replace(",", ".")
    if not txt:
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def fazer_backup_db(db_path):
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    destino = f"{db_path}.bak_{ts}"
    shutil.copy2(db_path, destino)
    return destino


def descobrir_arquivos_receita():
    r = requests.request("PROPFIND", BASE_DAV_URL, headers={**HEADERS, "Depth": "1"}, timeout=30)
    if r.status_code not in (200, 207):
        raise RuntimeError(f"Falha ao listar pastas da Receita (HTTP {r.status_code}).")

    pastas = sorted(set(re.findall(r"20\d{2}-\d{2}", r.text)))
    if not pastas:
        raise RuntimeError("Nenhuma pasta mensal (YYYY-MM) encontrada na Receita.")

    pasta = pastas[-1]
    url_pasta = f"{BASE_DAV_URL}{pasta}/"
    r2 = requests.request("PROPFIND", url_pasta, headers={**HEADERS, "Depth": "1"}, timeout=30)
    if r2.status_code not in (200, 207):
        raise RuntimeError(f"Falha ao listar arquivos em {pasta} (HTTP {r2.status_code}).")

    def _listar(padrao):
        return sorted(
            set(re.findall(padrao, r2.text, flags=re.IGNORECASE)),
            key=lambda nome: int(re.search(r"\d+", nome).group()) if re.search(r"\d+", nome) else 0,
        )

    return (
        pasta,
        url_pasta,
        {
            "empresas": _listar(r"Empresas\d+\.zip"),
            "socios": _listar(r"Socios\d+\.zip"),
            "simples": _listar(r"Simples\.zip"),
        },
    )


def baixar_zip(url, destino, tentativas=3):
    for tentativa in range(1, tentativas + 1):
        try:
            with requests.get(url, headers=HEADERS, stream=True, timeout=(20, 180)) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                with open(destino, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=1024 * 512):
                        if chunk:
                            f.write(chunk)
            return True
        except Exception as exc:
            print(f"  [AVISO] Falha ao baixar {os.path.basename(destino)} ({tentativa}/{tentativas}): {exc}")
    return False


def carregar_dados_zip_para_staging(conn, caminho_zip, tipo_bloco, cnpjs_8_alvo, cnpjs_14_alvo):
    """Carrega apenas os CNPJs do ES em tabelas temporárias de cruzamento."""
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS stg_empresas (cnpj8 TEXT PRIMARY KEY, porte TEXT, capital REAL)")
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS stg_socios (cnpj8 TEXT PRIMARY KEY, socios_qsa TEXT)")
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS stg_simples (cnpj8 TEXT PRIMARY KEY, regime TEXT)")

    lote = []
    with zipfile.ZipFile(caminho_zip, "r") as zf:
        for membro in [m for m in zf.namelist() if not m.endswith("/")]:
            with zf.open(membro, "r") as raw:
                txt = io.TextIOWrapper(raw, encoding="latin-1", errors="replace", newline="")
                reader = csv.reader(txt, delimiter=";", quotechar='"')
                for row in reader:
                    if not row:
                        continue
                    cnpj8 = re.sub(r"\D", "", row[0]).zfill(8)
                    if cnpj8 not in cnpjs_8_alvo:
                        continue

                    if tipo_bloco == "empresas" and len(row) >= 6:
                        porte = MAPA_PORTE.get(row[5].strip(), row[5].strip())
                        capital = converter_capital(row[4] if len(row) > 4 else "")
                        lote.append((cnpj8, porte, capital))
                        if len(lote) >= 5000:
                            conn.executemany(
                                "INSERT OR REPLACE INTO stg_empresas (cnpj8, porte, capital) VALUES (?, ?, ?)",
                                lote,
                            )
                            lote.clear()

                    elif tipo_bloco == "socios" and len(row) >= 3:
                        nome_socio = row[2].strip()
                        qual = row[3].strip() if len(row) > 3 else ""
                        if nome_socio:
                            rotulo = f"{nome_socio} ({qual})" if qual else nome_socio
                            lote.append((cnpj8, rotulo))
                            if len(lote) >= 5000:
                                conn.executemany(
                                    """
                                    INSERT INTO stg_socios (cnpj8, socios_qsa) VALUES (?, ?)
                                    ON CONFLICT(cnpj8) DO UPDATE SET
                                        socios_qsa = CASE
                                            WHEN INSTR(socios_qsa, excluded.socios_qsa) = 0 AND LENGTH(socios_qsa) < 800
                                            THEN socios_qsa || '; ' || excluded.socios_qsa
                                            ELSE socios_qsa
                                        END
                                    """,
                                    lote,
                                )
                                lote.clear()

                    elif tipo_bloco == "simples" and len(row) >= 5:
                        opt_simples = row[1].strip().upper() == "S"
                        opt_mei = row[4].strip().upper() == "S"
                        regime = "MEI" if opt_mei else ("Simples Nacional" if opt_simples else "")
                        if regime:
                            lote.append((cnpj8, regime))
                            if len(lote) >= 5000:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO stg_simples (cnpj8, regime) VALUES (?, ?)",
                                    lote,
                                )
                                lote.clear()

    if lote:
        if tipo_bloco == "empresas":
            conn.executemany("INSERT OR REPLACE INTO stg_empresas (cnpj8, porte, capital) VALUES (?, ?, ?)", lote)
        elif tipo_bloco == "socios":
            conn.executemany(
                """
                INSERT INTO stg_socios (cnpj8, socios_qsa) VALUES (?, ?)
                ON CONFLICT(cnpj8) DO UPDATE SET
                    socios_qsa = CASE
                        WHEN INSTR(socios_qsa, excluded.socios_qsa) = 0 AND LENGTH(socios_qsa) < 800
                        THEN socios_qsa || '; ' || excluded.socios_qsa
                        ELSE socios_qsa
                    END
                """,
                lote,
            )
        elif tipo_bloco == "simples":
            conn.executemany("INSERT OR REPLACE INTO stg_simples (cnpj8, regime) VALUES (?, ?)", lote)
    conn.commit()


def resumir_estado_banco(conn):
    colunas = {r[1] for r in conn.execute("PRAGMA table_info(empresas_es_prospeccao)").fetchall()}
    total = conn.execute("SELECT COUNT(*) FROM empresas_es_prospeccao").fetchone()[0]
    ativas = conn.execute(
        "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE UPPER(COALESCE(situacao_cadastral,'')) LIKE '%ATIVA%'"
    ).fetchone()[0]
    com_email = conn.execute(
        "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE TRIM(COALESCE(email_complementar, email_receita, '')) != ''"
    ).fetchone()[0]
    com_tel = conn.execute(
        "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE TRIM(COALESCE(telefone_complementar, telefone_receita, '')) != ''"
    ).fetchone()[0]
    enriq = conn.execute(
        "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE TRIM(COALESCE(enriquecido_em, '')) != ''"
    ).fetchone()[0]
    com_porte = conn.execute(
        "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE TRIM(COALESCE(porte_receita, '')) != ''"
    ).fetchone()[0] if "porte_receita" in colunas else 0
    com_qsa = conn.execute(
        "SELECT COUNT(*) FROM empresas_es_prospeccao WHERE TRIM(COALESCE(socios_qsa, '')) != ''"
    ).fetchone()[0] if "socios_qsa" in colunas else 0

    return {
        "total": total,
        "ativas": ativas,
        "com_email": com_email,
        "com_tel": com_tel,
        "enriquecido": enriq,
        "com_porte": com_porte,
        "com_qsa": com_qsa,
    }


def main():
    parser = argparse.ArgumentParser(description="Dry-run e cruzamento local da Receita para ES.")
    parser.add_argument("--db", default=DB_PATH_PADRAO)
    parser.add_argument("--pasta-local", default="", help="Pasta com ZIPs locais da Receita (opcional).")
    parser.add_argument("--baixar-complementos", action="store_true", help="Baixa Empresas/Sócios/Simples da Receita.")
    parser.add_argument("--aplicar", action="store_true", help="Grava alterações no SQLite (sem esta flag, é dry-run).")
    args = parser.parse_args()

    if not os.path.isfile(args.db):
        raise FileNotFoundError(f"Banco não encontrado: {args.db}")

    conn = sqlite3.connect(args.db, timeout=60)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=60000;")

    antes = resumir_estado_banco(conn)
    print("ESTADO ATUAL (DRY-RUN):")
    print(
        f"  Total={antes['total']} | Ativas={antes['ativas']} | ComEmail={antes['com_email']} | "
        f"ComTel={antes['com_tel']} | Enriquecido={antes['enriquecido']} | "
        f"ComPorte={antes['com_porte']} | ComQSA={antes['com_qsa']}"
    )

    cnpjs_14 = {
        normalizar_cnpj(r[0])
        for r in conn.execute("SELECT cnpj FROM empresas_es_prospeccao").fetchall()
        if len(normalizar_cnpj(r[0])) == 14
    }
    cnpjs_8 = {c[:8] for c in cnpjs_14}

    arquivos_locais = []
    if args.pasta_local and os.path.isdir(args.pasta_local):
        for nome in sorted(os.listdir(args.pasta_local)):
            if nome.lower().endswith(".zip"):
                arquivos_locais.append(os.path.join(args.pasta_local, nome))
        print(f"Arquivos ZIP locais encontrados em {args.pasta_local}: {len(arquivos_locais)}")

    if not args.aplicar and not args.baixar_complementos and not arquivos_locais:
        print("Modo dry-run concluído. Nenhum dado foi alterado.")
        conn.close()
        return

    if args.aplicar:
        backup = fazer_backup_db(args.db)
        print(f"Backup criado em: {backup}")

    tmp_dir = tempfile.mkdtemp(prefix="receita_comp_")
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        # 1. Carrega ZIPs locais (se informados)
        for caminho in arquivos_locais:
            nome_low = os.path.basename(caminho).lower()
            if nome_low.startswith("empresas"):
                carregar_dados_zip_para_staging(conn, caminho, "empresas", cnpjs_8, cnpjs_14)
            elif nome_low.startswith("socios"):
                carregar_dados_zip_para_staging(conn, caminho, "socios", cnpjs_8, cnpjs_14)
            elif nome_low.startswith("simples"):
                carregar_dados_zip_para_staging(conn, caminho, "simples", cnpjs_8, cnpjs_14)

        # 2. Baixa e carrega blocos complementares (se solicitado)
        if args.baixar_complementos:
            pasta, url_pasta, grupos = descobrir_arquivos_receita()
            print(f"Receita {pasta}: {len(grupos['empresas'])} Empresas, {len(grupos['socios'])} Sócios, Simples={len(grupos['simples'])}")
            for tipo, nomes in (("empresas", grupos["empresas"]), ("socios", grupos["socios"]), ("simples", grupos["simples"])):
                for nome in nomes:
                    destino = os.path.join(tmp_dir, nome)
                    print(f"  Baixando {nome}...")
                    if baixar_zip(f"{url_pasta}{nome}", destino):
                        carregar_dados_zip_para_staging(conn, destino, tipo, cnpjs_8, cnpjs_14)
                    try:
                        os.remove(destino)
                    except OSError:
                        pass

        # 3. Simula ou aplica o cruzamento apenas preenchendo campos vazios
        tabelas_temp = {r[0] for r in conn.execute("SELECT name FROM sqlite_temp_master WHERE type='table'").fetchall()}
        if not {"stg_empresas", "stg_socios", "stg_simples"} & tabelas_temp:
            print("Nenhum staging de Empresas/Sócios/Simples carregado para cruzar.")
            conn.close()
            return

        previa_sql = """
            SELECT COUNT(*)
            FROM empresas_es_prospeccao e
            LEFT JOIN stg_empresas emp ON emp.cnpj8 = SUBSTR(e.cnpj, 1, 8)
            LEFT JOIN stg_socios soc ON soc.cnpj8 = SUBSTR(e.cnpj, 1, 8)
            LEFT JOIN stg_simples sim ON sim.cnpj8 = SUBSTR(e.cnpj, 1, 8)
            WHERE (emp.cnpj8 IS NOT NULL OR soc.cnpj8 IS NOT NULL OR sim.cnpj8 IS NOT NULL)
              AND TRIM(COALESCE(e.enriquecido_em, '')) = ''
        """
        novos_enriq = conn.execute(previa_sql).fetchone()[0]
        print(f"Matches com novos dados para marcar enriquecido_em: {novos_enriq}")

        if not args.aplicar:
            print("Dry-run finalizado (--aplicar não foi informado; banco intacto).")
            conn.close()
            return

        conn.execute(
            """
            UPDATE empresas_es_prospeccao
            SET
                porte_receita = CASE
                    WHEN TRIM(COALESCE(porte_receita, '')) = '' THEN COALESCE((SELECT porte FROM stg_empresas WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8)), porte_receita)
                    ELSE porte_receita
                END,
                capital_social = CASE
                    WHEN capital_social IS NULL THEN (SELECT capital FROM stg_empresas WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
                    ELSE capital_social
                END,
                socios_qsa = CASE
                    WHEN TRIM(COALESCE(socios_qsa, '')) = '' THEN COALESCE((SELECT socios_qsa FROM stg_socios WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8)), socios_qsa)
                    ELSE socios_qsa
                END,
                regime_tributario = CASE
                    WHEN TRIM(COALESCE(regime_tributario, '')) = '' THEN COALESCE((SELECT regime FROM stg_simples WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8)), regime_tributario)
                    ELSE regime_tributario
                END,
                enriquecido_em = CASE
                    WHEN TRIM(COALESCE(enriquecido_em, '')) = ''
                     AND (
                        EXISTS (SELECT 1 FROM stg_empresas WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
                        OR EXISTS (SELECT 1 FROM stg_socios WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
                        OR EXISTS (SELECT 1 FROM stg_simples WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
                     )
                    THEN ?
                    ELSE enriquecido_em
                END,
                updated_at = CURRENT_TIMESTAMP
            WHERE EXISTS (SELECT 1 FROM stg_empresas WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
               OR EXISTS (SELECT 1 FROM stg_socios WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
               OR EXISTS (SELECT 1 FROM stg_simples WHERE cnpj8 = SUBSTR(empresas_es_prospeccao.cnpj, 1, 8))
            """,
            (agora,),
        )
        conn.commit()

        depois = resumir_estado_banco(conn)
        print("APÓS CRUZAMENTO:")
        print(
            f"  Enriquecido: {antes['enriquecido']} -> {depois['enriquecido']} | "
            f"ComPorte: {antes['com_porte']} -> {depois['com_porte']} | "
            f"ComQSA: {antes['com_qsa']} -> {depois['com_qsa']}"
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        conn.close()


if __name__ == "__main__":
    main()