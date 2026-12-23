import os
import sqlite3
from datetime import datetime, timedelta

import requests

from servico_pncp import HEADERS_PNCP

# Garante que o script encontre o banco de dados do Radar
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
RADAR_DB_PATH = os.path.abspath(os.path.join(BASE_DIR, '..', 'instance', 'radar.db'))

URL_CONTRATOS_PNCP = "https://pncp.gov.br/api/consulta/v1/contratos"
MAX_PAGINAS_CONTRATOS = 5


def buscar_contratos_a_vencer():
    """
    Inteligência Preditiva:
    Consulta a API oficial do PNCP buscando contratos celebrados no passado.
    Identifica quais estão prestes a vencer (próximos 90 dias) e salva no radar.db.
    Permite que o CRM alerte o cliente sobre oportunidades de renovação/nova licitação
    da concorrência antes mesmo do edital ser publicado.
    """
    if not os.path.exists(RADAR_DB_PATH):
        print("Banco de dados radar.db não encontrado pelo monitor de contratos.")
        return 0

    agora = datetime.now()
    data_inicial_busca = (agora - timedelta(days=390)).strftime('%Y%m%d')
    data_final_busca = (agora - timedelta(days=330)).strftime('%Y%m%d')

    contratos_salvos = 0
    conn = None
    sess = requests.Session()
    sess.headers.update(HEADERS_PNCP)

    try:
        conn = sqlite3.connect(RADAR_DB_PATH, timeout=30)
        cursor = conn.cursor()

        for pagina in range(1, MAX_PAGINAS_CONTRATOS + 1):
            params = {
                'dataInicial': data_inicial_busca,
                'dataFinal': data_final_busca,
                'pagina': pagina,
                'tamanhoPagina': 50,
            }
            resp = sess.get(URL_CONTRATOS_PNCP, params=params, timeout=20)
            if resp.status_code == 204:
                break
            if resp.status_code != 200:
                print(f"Monitor Contratos PNCP HTTP {resp.status_code} (pág. {pagina}).")
                break

            dados = resp.json() if resp.text.strip() else {}
            lista_contratos = dados.get('data') or []
            if not lista_contratos:
                break

            for contrato in lista_contratos:
                vigencia_fim_str = contrato.get('dataVigenciaFim')
                if not vigencia_fim_str:
                    continue

                try:
                    vigencia_fim = datetime.strptime(vigencia_fim_str[:10], '%Y-%m-%d')
                except Exception:
                    continue

                dias_para_vencer = (vigencia_fim - agora).days
                if 0 <= dias_para_vencer <= 90:
                    numero_contrato = str(contrato.get('numeroContratoEmpenho') or '')
                    cnpj_orgao = str((contrato.get('orgaoEntidade') or {}).get('cnpj') or '')
                    seq_contrato = contrato.get('sequencialContrato') or numero_contrato
                    ano_contrato = contrato.get('anoContrato') or ''
                    id_pncp = contrato.get('numeroControlePNCP') or f"{numero_contrato}-{cnpj_orgao}"

                    orgao = (contrato.get('orgaoEntidade') or {}).get('razaoSocial') or 'Órgão Desconhecido'
                    objeto = contrato.get('objetoContrato') or ''
                    valor = float(contrato.get('valorGlobal') or 0.0)
                    cnpj_fornecedor = contrato.get('niFornecedor') or ''
                    empresa_fornecedora = contrato.get('nomeRazaoSocialFornecedor') or ''
                    data_inicio = contrato.get('dataVigenciaInicio', '')[:10] if contrato.get('dataVigenciaInicio') else None
                    data_fim = vigencia_fim_str[:10]

                    link_pncp = f"https://pncp.gov.br/app/contratos/{cnpj_orgao}/{ano_contrato}/{seq_contrato}"

                    existe = cursor.execute(
                        "SELECT id FROM contratos_vigentes WHERE id_contrato_pncp = ?",
                        (id_pncp,)
                    ).fetchone()

                    if not existe:
                        cursor.execute(
                            '''
                            INSERT INTO contratos_vigentes (
                                id_contrato_pncp, orgao, objeto, valor_contrato,
                                cnpj_fornecedor, empresa_fornecedora, data_inicio, data_fim, link_pncp
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ''',
                            (id_pncp, orgao, objeto, valor, cnpj_fornecedor, empresa_fornecedora, data_inicio, data_fim, link_pncp)
                        )
                        contratos_salvos += 1

            conn.commit()
            if len(lista_contratos) < 50:
                break

        return contratos_salvos

    except Exception as e:
        print(f"Erro ao monitorar contratos a vencer no PNCP: {e}")
        return contratos_salvos
    finally:
        sess.close()
        if conn is not None:
            conn.close()