import os
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
import requests

from servico_pncp import consultar_cnpj, HEADERS_PNCP

URL_PNCP_SEARCH = "https://pncp.gov.br/api/search/"

_BASE_PROJETO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PNCP_LOCAL_DB_PADRAO = os.path.join(_BASE_PROJETO, "instance", "base_mercado_pncp.db")


def limpar_cnpj(valor):
    """Mantém apenas os 14 dígitos numéricos do CNPJ."""
    return re.sub(r'\D', '', str(valor or ''))


def formatar_cnpj(cnpj_limpo):
    """Formata 14 dígitos em 00.000.000/0000-00."""
    c = limpar_cnpj(cnpj_limpo)
    if len(c) != 14:
        return str(cnpj_limpo or '')
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}"


def validar_cnpj(cnpj):
    """Valida tamanho e dígitos verificadores de um CNPJ brasileiro."""
    c = limpar_cnpj(cnpj)
    if len(c) != 14 or c == c[0] * 14:
        return False

    pesos1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    soma1 = sum(int(c[i]) * pesos1[i] for i in range(12))
    resto1 = soma1 % 11
    dig1 = 0 if resto1 < 2 else 11 - resto1

    pesos2 = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    soma2 = sum(int(c[i]) * pesos2[i] for i in range(13))
    resto2 = soma2 % 11
    dig2 = 0 if resto2 < 2 else 11 - resto2

    return c[-2:] == f"{dig1}{dig2}"


def extrair_cnpjs_texto(texto_bruto):
    """
    Extrai todos os CNPJs (formatados ou só números) de um texto colado,
    preservando a ordem e removendo duplicados.
    """
    if not texto_bruto:
        return [], []

    candidatos = re.findall(
        r'\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}',
        str(texto_bruto)
    )
    validos, invalidos, vistos = [], [], set()
    for cand in candidatos:
        c = limpar_cnpj(cand)
        if len(c) != 14 or c in vistos:
            continue
        vistos.add(c)
        if validar_cnpj(c):
            validos.append(c)
        else:
            invalidos.append(cand.strip())

    return validos, invalidos


def _montar_link_edital_pncp_por_controle(num_ctrl):
    """Monta link público do edital no PNCP a partir de CNPJ-1-SEQ/ANO."""
    txt = str(num_ctrl or '').strip()
    m = re.search(r'(\d{14})-1-(\d+)/(\d{4})', txt)
    if m:
        return f"https://pncp.gov.br/app/editais/{m.group(1)}/{m.group(3)}/{int(m.group(2))}"
    return "https://pncp.gov.br/app/editais"


def _montar_link_contrato_pncp(item):
    """Monta o link público do contrato no PNCP usando item_url ou numero_controle_pncp."""
    item_url = str(item.get('item_url') or '').strip()
    if item_url.startswith('/contratos/'):
        return f"https://pncp.gov.br/app/contratos/{item_url[len('/contratos/'):]}"
    if item_url.startswith('/compras/'):
        return f"https://pncp.gov.br/app/editais/{item_url[len('/compras/'):]}"

    num_ctrl = str(item.get('numero_controle_pncp') or '').strip()
    if num_ctrl and '-' in num_ctrl and '/' in num_ctrl:
        try:
            esquerda, ano_ctrl = num_ctrl.rsplit('/', 1)
            partes = esquerda.split('-')
            if len(partes) >= 3 and partes[0].isdigit() and ano_ctrl.isdigit():
                seq_ctrl = str(int(partes[2]))
                return f"https://pncp.gov.br/app/contratos/{partes[0]}/{ano_ctrl}/{seq_ctrl}"
        except Exception:
            pass

    return "https://pncp.gov.br/app/contratos"


def _consultar_resultados_base_local_pncp(cnpj_limpo, anos_retroativos=2, db_path=None):
    """
    Consulta resultados homologados no banco local `instance/base_mercado_pncp.db`
    usando o índice `idx_res_forn`. Retorna (lista_contratos_norm, razao_social_pncp)
    ou (None, '') se o banco local não estiver disponível.
    """
    caminho = db_path or PNCP_LOCAL_DB_PADRAO
    if not caminho or not os.path.isfile(caminho):
        return None, ''

    data_corte = (
        datetime.now().date() - timedelta(days=365 * max(1, int(anos_retroativos or 2)))
    ).isoformat()

    conn = None
    try:
        conn = sqlite3.connect(caminho, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")

        rows = conn.execute(
            """
            SELECT
                COALESCE(NULLIF(r.numero_controle_pncp, ''), r.id_compra, r.id_compra_item) AS chave_compra,
                MAX(r.numero_controle_pncp) AS numero_controle_pncp,
                MAX(r.orgao_cnpj) AS orgao_cnpj,
                MAX(r.uf) AS uf,
                MAX(r.nome_fornecedor) AS nome_fornecedor,
                MAX(r.data_resultado) AS data_resultado,
                COUNT(*) AS qtd_itens,
                COALESCE(SUM(COALESCE(r.valor_total_homologado, 0.0)), 0.0) AS valor_total,
                MAX(COALESCE(NULLIF(i.descricao_resumida, ''), NULLIF(i.nome_pdm, ''), '')) AS objeto_amostra
            FROM resultados_14133 r
            LEFT JOIN itens_14133 i ON i.id_compra_item = r.id_compra_item
            WHERE r.ni_fornecedor = ?
              AND (r.data_resultado IS NULL OR r.data_resultado = '' OR r.data_resultado >= ?)
            GROUP BY chave_compra
            ORDER BY data_resultado DESC
            LIMIT 200
            """,
            (cnpj_limpo, data_corte),
        ).fetchall()

        contratos_norm = []
        razao_social_pncp = ''
        for row in rows:
            if not razao_social_pncp and row['nome_fornecedor']:
                razao_social_pncp = str(row['nome_fornecedor']).strip()

            num_ctrl = str(row['numero_controle_pncp'] or '').strip()
            data_res = str(row['data_resultado'] or '')[:10]
            ano_ctrl = data_res[:4] if len(data_res) >= 4 else ''
            orgao_cnpj = str(row['orgao_cnpj'] or '').strip()
            orgao_rotulo = f"Órgão CNPJ {formatar_cnpj(orgao_cnpj)}" if len(limpar_cnpj(orgao_cnpj)) == 14 else "Órgão PNCP"
            qtd_itens = int(row['qtd_itens'] or 1)
            obj_amostra = str(row['objeto_amostra'] or '').strip()
            objeto_txt = (
                f"{obj_amostra} ({qtd_itens} item(ns) homologado(s))"
                if obj_amostra
                else f"Contratação homologada no PNCP ({qtd_itens} item(ns))"
            )

            contratos_norm.append({
                'numero_controle_pncp': num_ctrl,
                'numero_contrato': num_ctrl or str(row['chave_compra'] or ''),
                'ano_contrato': ano_ctrl,
                'data_assinatura': data_res,
                'data_publicacao': data_res,
                'vigencia_inicio': '',
                'vigencia_fim': '',
                'valor_global': float(row['valor_total'] or 0.0),
                'orgao': orgao_rotulo,
                'uf': str(row['uf'] or '').upper(),
                'municipio': '',
                'objeto': objeto_txt,
                'link_pncp': _montar_link_edital_pncp_por_controle(num_ctrl),
            })

        return contratos_norm, razao_social_pncp
    except Exception:
        return None, ''
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _consultar_contratos_pncp_search(cnpj_limpo, anos_retroativos=2, timeout=20, max_paginas=5):
    """
    Fallback: consulta contratos/empenhos no endpoint de busca do portal PNCP (/api/search/)
    filtrando pelo CNPJ de 14 dígitos (q=cnpj_limpo) e validando fornecedor_ni == cnpj_limpo.
    """
    encontrados = []
    avisos = []
    data_corte = (datetime.now().date() - timedelta(days=365 * max(1, int(anos_retroativos or 2)))).isoformat()

    sessao = requests.Session()
    sessao.headers.update(HEADERS_PNCP)

    try:
        for pagina in range(1, max_paginas + 1):
            params = {
                'q': cnpj_limpo,
                'tipos_documento': 'contrato',
                'pagina': pagina,
                'tam_pagina': 100,
                'ordenacao': '-data',
            }
            try:
                resp = sessao.get(URL_PNCP_SEARCH, params=params, timeout=timeout)
                if resp.status_code == 204:
                    break
                if resp.status_code != 200:
                    avisos.append(f"PNCP retornou HTTP {resp.status_code} na página {pagina}.")
                    break

                dados = resp.json() if resp.text and resp.text.strip() else {}
                itens = dados.get('items') or []
                if not itens:
                    break

                pagina_toda_antiga = True
                for raw in itens:
                    if raw.get('cancelado') is True:
                        continue
                    ni = limpar_cnpj(raw.get('fornecedor_ni'))
                    if ni != cnpj_limpo:
                        continue

                    data_ref = str(
                        raw.get('data_assinatura')
                        or raw.get('data_publicacao_pncp')
                        or ''
                    ).strip()[:10]

                    if not data_ref or data_ref >= data_corte:
                        pagina_toda_antiga = False
                        encontrados.append(raw)

                if pagina_toda_antiga or len(itens) < 100:
                    break

            except requests.exceptions.Timeout:
                avisos.append(f"Timeout ao consultar PNCP ({timeout}s).")
                break
            except requests.exceptions.ConnectionError:
                avisos.append("Falha de conexão com o PNCP.")
                break
            except Exception as exc:
                avisos.append(f"Erro inesperado na consulta PNCP: {exc}")
                break
    finally:
        sessao.close()

    return encontrados, avisos


def _calcular_constancia_e_prioridade(contratos_unicos, houve_falha_api=False):
    """
    Calcula métricas de constância temporal e define a prioridade comercial
    para prospecção (quem NÃO licita vai para o topo da fila; quem já tem
    operação recorrente vai para o final da fila).
    """
    total = len(contratos_unicos)

    if total == 0:
        if houve_falha_api:
            return {
                'prioridade_ordem': 2,
                'prioridade_codigo': 'VERIFICAR',
                'prioridade_rotulo': 'Sem retorno (PNCP oscilou)',
                'recomendacao': 'Não foi possível confirmar no PNCP por instabilidade da API. Reconsultar.',
                'constancia_rotulo': 'Indeterminada (falha na consulta)',
                'total_contratos': 0,
                'valor_total': 0.0,
                'anos_ativos': [],
                'meses_ativos': 0,
                'ultima_data': '',
                'orgaos_distintos': 0,
            }
        return {
            'prioridade_ordem': 1,
            'prioridade_codigo': 'ALTA',
            'prioridade_rotulo': 'Prioridade 1 — Topo da Fila (Abordagem Direta)',
            'recomendacao': 'Nenhuma homologação localizada no PNCP no período. Alto potencial de acesso direto ao decisor/sócio.',
            'constancia_rotulo': 'Nenhuma atuação localizada',
            'total_contratos': 0,
            'valor_total': 0.0,
            'anos_ativos': [],
            'meses_ativos': 0,
            'ultima_data': '',
            'orgaos_distintos': 0,
        }

    anos_counter = Counter()
    meses_set = set()
    orgaos_set = set()
    datas_validas = []
    valor_total = 0.0

    for c in contratos_unicos:
        data_ref = str(c.get('data_assinatura') or c.get('data_publicacao') or '').strip()
        if len(data_ref) >= 4 and data_ref[:4].isdigit():
            anos_counter[data_ref[:4]] += 1
        if len(data_ref) >= 7:
            meses_set.add(data_ref[:7])
        if len(data_ref) >= 10:
            datas_validas.append(data_ref[:10])
        if c.get('orgao'):
            orgaos_set.add(c['orgao'])
        valor_total += float(c.get('valor_global') or 0.0)

    anos_ativos = sorted(anos_counter.keys(), reverse=True)
    ultima_data = max(datas_validas) if datas_validas else ''
    meses_ativos = len(meses_set)

    if total <= 2 and meses_ativos <= 2:
        return {
            'prioridade_ordem': 2,
            'prioridade_codigo': 'MEDIA',
            'prioridade_rotulo': 'Prioridade 2 — Meio da Fila (Atuação Pontual)',
            'recomendacao': 'Participação esporádica localizada. Pode não ter setor interno dedicado — vale abordagem consultiva.',
            'constancia_rotulo': f"Esporádica ({total} contratação(ões) em {meses_ativos or 1} mês(es))",
            'total_contratos': total,
            'valor_total': valor_total,
            'anos_ativos': anos_ativos,
            'meses_ativos': meses_ativos,
            'ultima_data': ultima_data,
            'orgaos_distintos': len(orgaos_set),
        }

    return {
        'prioridade_ordem': 3,
        'prioridade_codigo': 'BAIXA',
        'prioridade_rotulo': 'Prioridade 3 — Fim da Fila (Já Atua com Constância)',
        'recomendacao': 'Atuação recorrente em compras públicas. Alta chance de já possuir equipe/setor interno de licitações.',
        'constancia_rotulo': f"Recorrente ({total} contratação(ões) em {meses_ativos or 1} mês(es) / {', '.join(anos_ativos)})",
        'total_contratos': total,
        'valor_total': valor_total,
        'anos_ativos': anos_ativos,
        'meses_ativos': meses_ativos,
        'ultima_data': ultima_data,
        'orgaos_distintos': len(orgaos_set),
    }


def analisar_cnpj_prospeccao(cnpj, anos_retroativos=2, timeout=20):
    """
    Analisa um único CNPJ:
    1) Busca dados cadastrais e CNAEs (BrasilAPI);
    2) Consulta a base local `instance/base_mercado_pncp.db` (resultados homologados)
       e usa a API pública do PNCP apenas como fallback caso a base local não exista;
    3) Calcula constância e classificação de prioridade comercial.
    """
    cnpj_limpo = limpar_cnpj(cnpj)
    if not validar_cnpj(cnpj_limpo):
        return {
            'ok': False,
            'cnpj': cnpj_limpo,
            'cnpj_formatado': formatar_cnpj(cnpj_limpo),
            'erro': 'CNPJ inválido.',
        }

    cadastro = consultar_cnpj(cnpj_limpo) or {}
    cnaes = cadastro.get('cnaes') or []
    cnae_principal = next((c for c in cnaes if c.get('tipo') == 'Principal'), cnaes[0] if cnaes else {})

    contratos_norm = []
    avisos = []
    razao_social_pncp = ''

    contratos_locais, razao_local = _consultar_resultados_base_local_pncp(
        cnpj_limpo, anos_retroativos=anos_retroativos
    )

    if contratos_locais is not None:
        contratos_norm = contratos_locais
        razao_social_pncp = razao_local
    else:
        brutos, avisos = _consultar_contratos_pncp_search(
            cnpj_limpo,
            anos_retroativos=anos_retroativos,
            timeout=timeout,
        )
        vistos = set()
        for raw in brutos:
            chave = (
                str(raw.get('numero_controle_pncp') or '').strip()
                or str(raw.get('id') or '').strip()
                or f"{raw.get('numero_contrato_empenho')}-{raw.get('data_assinatura')}-{raw.get('orgao_cnpj')}"
            )
            if chave in vistos:
                continue
            vistos.add(chave)

            if not razao_social_pncp and raw.get('fornecedor_nome'):
                razao_social_pncp = str(raw.get('fornecedor_nome')).strip()

            contratos_norm.append({
                'numero_controle_pncp': raw.get('numero_controle_pncp') or '',
                'numero_contrato': raw.get('numero_contrato_empenho') or raw.get('numero') or '',
                'ano_contrato': raw.get('ano') or '',
                'data_assinatura': str(raw.get('data_assinatura') or '')[:10],
                'data_publicacao': str(raw.get('data_publicacao_pncp') or '')[:10],
                'vigencia_inicio': str(raw.get('data_inicio_vigencia') or '')[:10],
                'vigencia_fim': str(raw.get('data_fim_vigencia') or '')[:10],
                'valor_global': float(raw.get('valor_global') or 0.0),
                'orgao': raw.get('orgao_nome') or 'Órgão não informado',
                'uf': str(raw.get('uf') or '').upper(),
                'municipio': raw.get('municipio_nome') or '',
                'objeto': raw.get('description') or raw.get('title') or '',
                'link_pncp': _montar_link_contrato_pncp(raw),
            })

    contratos_norm.sort(
        key=lambda x: x.get('data_assinatura') or x.get('data_publicacao') or '',
        reverse=True,
    )

    houve_falha_total = (bool(avisos) and len(contratos_norm) == 0)
    classificacao = _calcular_constancia_e_prioridade(
        contratos_norm, houve_falha_api=houve_falha_total
    )

    razao_social = (
        cadastro.get('razao_social')
        or razao_social_pncp
        or 'Razão social não localizada'
    )

    return {
        'ok': True,
        'cnpj': cnpj_limpo,
        'cnpj_formatado': formatar_cnpj(cnpj_limpo),
        'razao_social': razao_social,
        'nome_fantasia': cadastro.get('nome_fantasia') or razao_social,
        'uf': cadastro.get('uf') or (contratos_norm[0]['uf'] if contratos_norm else ''),
        'cnae_principal_codigo': str(cnae_principal.get('codigo') or ''),
        'cnae_principal_descricao': cnae_principal.get('descricao') or '',
        'classificacao': classificacao,
        'contratos': contratos_norm,
        'avisos': avisos,
    }


def analisar_lote_prospeccao(texto_cnpjs, anos_retroativos=2, limite_lote=25):
    """
    Analisa uma lista de CNPJs colada pelo usuário e devolve já ordenada
    da Maior Prioridade (quem não licita -> topo) para o Final da Fila (recorrentes).
    """
    validos, invalidos = extrair_cnpjs_texto(texto_cnpjs)
    excedentes = max(0, len(validos) - limite_lote)
    lote = validos[:limite_lote]

    resultados = []
    for cnpj in lote:
        res = analisar_cnpj_prospeccao(cnpj, anos_retroativos=anos_retroativos)
        if res.get('ok'):
            resultados.append(res)

    resultados.sort(
        key=lambda r: (
            r['classificacao']['prioridade_ordem'],
            r['classificacao']['total_contratos'],
            r.get('razao_social') or '',
        )
    )

    resumo = {
        'total_analisados': len(resultados),
        'topo_fila': sum(1 for r in resultados if r['classificacao']['prioridade_codigo'] == 'ALTA'),
        'meio_fila': sum(1 for r in resultados if r['classificacao']['prioridade_codigo'] == 'MEDIA'),
        'fim_fila': sum(1 for r in resultados if r['classificacao']['prioridade_codigo'] == 'BAIXA'),
        'verificar': sum(1 for r in resultados if r['classificacao']['prioridade_codigo'] == 'VERIFICAR'),
        'invalidos': invalidos,
        'excedentes': excedentes,
    }

    return {
        'resultados': resultados,
        'resumo': resumo,
    }