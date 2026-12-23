import os
import sqlite3

import requests

from servico_pncp import HEADERS_PNCP

# Garante que o script encontre o banco de dados principal (database.db) do CRM
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.abspath(os.path.join(BASE_DIR, '..', 'instance', 'database.db'))

URL_MENSAGENS_PREGAO = "https://compras.dados.gov.br/licitacoes/v1/mensagens_pregao.json"


def verificar_mensagens_pregoeiro():
    """
    Varre as licitações ativas ('Disputando' / 'Fase 05') no CRM e consulta a API
    de Dados Abertos do Governo (HTTPS) para buscar novas mensagens do pregoeiro no chat público.
    """
    if not os.path.exists(DB_PATH):
        print("Banco de dados principal não encontrado pelo monitor.")
        return 0

    conn = None
    sess = requests.Session()
    sess.headers.update(HEADERS_PNCP)
    novas_mensagens_total = 0

    try:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # Cria a tabela de monitoramento de chat dinamicamente caso não exista
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS monitoramento_chat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contrato_id INTEGER NOT NULL,
                cliente_id INTEGER NOT NULL,
                data_hora DATETIME,
                remetente TEXT,
                mensagem TEXT,
                lida INTEGER DEFAULT 0,
                FOREIGN KEY (contrato_id) REFERENCES contratos (id) ON DELETE CASCADE
            )
        ''')
        conn.commit()

        # Pega as licitações que estão ativas no sistema para monitorar
        licitacoes_ativas = cursor.execute('''
            SELECT id, cliente_id, unidade_compradora, numero_pregao
            FROM contratos
            WHERE status_contrato = 'Disputando' OR status_contrato LIKE '%Fase 05%'
        ''').fetchall()

        for licitacao in licitacoes_ativas:
            contrato_id = licitacao['id']
            cliente_id = licitacao['cliente_id']
            uasg_raw = licitacao['unidade_compradora']
            pregao_raw = licitacao['numero_pregao']

            if not uasg_raw or not pregao_raw:
                continue

            uasg_limpo = ''.join(filter(str.isdigit, str(uasg_raw)))
            pregao_limpo = ''.join(filter(str.isdigit, str(pregao_raw)))

            if not uasg_limpo or not pregao_limpo:
                continue

            params = {
                'uasg': uasg_limpo,
                'numero_pregao': pregao_limpo,
            }

            try:
                resp = sess.get(URL_MENSAGENS_PREGAO, params=params, timeout=12)
                if resp.status_code == 200 and resp.text.strip():
                    dados = resp.json()
                    mensagens = dados.get('_embedded', {}).get('mensagens_pregao', [])

                    for msg in mensagens:
                        data_msg = msg.get('data_hora')
                        remetente = msg.get('remetente', 'Sistema/Pregoeiro')
                        texto = msg.get('mensagem', '')

                        existe = cursor.execute(
                            "SELECT id FROM monitoramento_chat WHERE contrato_id = ? AND data_hora = ? AND mensagem = ?",
                            (contrato_id, data_msg, texto)
                        ).fetchone()

                        if not existe:
                            cursor.execute(
                                "INSERT INTO monitoramento_chat (contrato_id, cliente_id, data_hora, remetente, mensagem) VALUES (?, ?, ?, ?, ?)",
                                (contrato_id, cliente_id, data_msg, remetente, texto)
                            )
                            novas_mensagens_total += 1

            except Exception as e:
                print(f"Erro ao consultar chat UASG {uasg_limpo} Pregão {pregao_limpo}: {e}")
                continue

        conn.commit()
        return novas_mensagens_total

    except Exception as e:
        print(f"Erro crítico no monitor_compras: {e}")
        return novas_mensagens_total
    finally:
        sess.close()
        if conn is not None:
            conn.close()