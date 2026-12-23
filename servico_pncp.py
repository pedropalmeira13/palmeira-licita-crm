import os
import re
import sqlite3
import requests
from requests.adapters import HTTPAdapter

# Garante o caminho absoluto apontando para o radar.db da arquitetura
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, 'instance', 'radar.db')

HEADERS_PNCP = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    ),
    'Accept': 'application/json',
    'Referer': 'https://pncp.gov.br/',
}

_SESSAO_BRASILAPI = requests.Session()
_ADAPTER_BRASILAPI = HTTPAdapter(pool_connections=10, pool_maxsize=10)
_SESSAO_BRASILAPI.mount('https://', _ADAPTER_BRASILAPI)
_SESSAO_BRASILAPI.mount('http://', _ADAPTER_BRASILAPI)
_SESSAO_BRASILAPI.headers.update({
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
        'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    ),
    'Accept': 'application/json',
})


def _get_json(url, params=None, timeout=20):
    """Executa GET no PNCP com headers e tratamento seguro de timeouts/erros/204."""
    try:
        response = requests.get(url, params=params, headers=HEADERS_PNCP, timeout=timeout)
        if response.status_code in (200,):
            if not response.text or not response.text.strip():
                return {'data': [], 'items': []}
            return response.json()
        if response.status_code == 204:
            return {'data': [], 'items': []}
        print(f"PNCP HTTP {response.status_code} em {url}: {response.text[:200]}")
        return None
    except requests.exceptions.Timeout:
        print(f"Timeout ao consultar PNCP ({url}) após {timeout}s.")
        return None
    except requests.exceptions.ConnectionError as e:
        print(f"Falha de conexão com PNCP ({url}): {e}")
        return None
    except Exception as e:
        print(f"Erro inesperado ao consultar PNCP ({url}): {e}")
        return None


def _converter_capital_social(valor):
    """Converte capital_social para float com segurança ou retorna None."""
    if valor is None or valor == '':
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).strip()
    if not txt:
        return None
    # Trata formatos numéricos com vírgula ou ponto
    if ',' in txt and '.' in txt:
        txt = txt.replace('.', '').replace(',', '.')
    elif ',' in txt:
        txt = txt.replace(',', '.')
    try:
        return float(txt)
    except ValueError:
        return None


def _formatar_telefone_brasilapi(valor):
    """Formata DDD + telefone retornado pela BrasilAPI em padrão legível."""
    dig = re.sub(r'\D', '', str(valor or ''))
    if len(dig) < 10:
        return ''
    if len(dig) == 10:
        return f"({dig[:2]}) {dig[2:6]}-{dig[6:]}"
    if len(dig) == 11:
        return f"({dig[:2]}) {dig[2:7]}-{dig[7:]}"
    return dig


def _formatar_codigo_cnae(codigo):
    """Formata código CNAE de 7 dígitos como 0000-0/00 quando aplicável."""
    dig = re.sub(r'\D', '', str(codigo or ''))
    if len(dig) == 7:
        return f"{dig[:4]}-{dig[4]}/{dig[5:]}"
    return str(codigo or '').strip()


def _normalizar_porte_brasilapi(dados):
    """
    Extrai e normaliza o porte oficial retornado pela BrasilAPI / Receita Federal:
    - opcao_pelo_mei == True -> 'MEI'
    - 'MICRO EMPRESA' / 'ME' -> 'ME'
    - 'EMPRESA DE PEQUENO PORTE' / 'EPP' -> 'EPP'
    - 'DEMAIS' -> 'DEMAIS'
    """
    cod_porte = (
        str(dados.get('codigo_porte') or '').strip().zfill(2)
        if dados.get('codigo_porte') is not None
        else ''
    )
    porte_raw = str(dados.get('porte') or '').strip().upper()
    opt_mei = dados.get('opcao_pelo_mei')

    if opt_mei is True:
        return 'MEI', cod_porte
    if 'MICRO' in porte_raw or porte_raw == 'ME':
        return 'ME', cod_porte
    if 'PEQUENO PORTE' in porte_raw or porte_raw == 'EPP':
        return 'EPP', cod_porte
    if 'DEMAIS' in porte_raw:
        return 'DEMAIS', cod_porte
    if porte_raw and porte_raw not in ('NAO INFORMADO', 'NÃO INFORMADO', 'NONE', 'NULL'):
        return porte_raw, cod_porte
    return '', cod_porte


def consultar_cnpj(cnpj):
    """
    Consulta dados cadastrais completos via BrasilAPI usando Session persistente:
    situação, motivo, porte oficial, capital social, CNAEs (principal e secundários),
    sócios (QSA), regime tributário (Simples/MEI) e contatos oficiais da Receita.
    """
    cnpj_limpo = re.sub(r'\D', '', str(cnpj))
    if len(cnpj_limpo) != 14:
        return None

    url = f"https://brasilapi.com.br/api/cnpj/v1/{cnpj_limpo}"
    try:
        response = _SESSAO_BRASILAPI.get(url, timeout=12)
        if response.status_code == 200:
            dados = response.json()

            cnaes = []
            cnaes_secundarios_lista = []

            if dados.get('cnae_fiscal') and dados.get('cnae_fiscal_descricao'):
                cnaes.append({
                    'codigo': dados.get('cnae_fiscal'),
                    'descricao': dados.get('cnae_fiscal_descricao'),
                    'tipo': 'Principal'
                })

            for sec in dados.get('cnaes_secundarios') or []:
                cod_sec = sec.get('codigo')
                desc_sec = str(sec.get('descricao') or '').strip()
                if not cod_sec and not desc_sec:
                    continue
                cnaes.append({
                    'codigo': cod_sec,
                    'descricao': desc_sec,
                    'tipo': 'Secundário'
                })
                cod_fmt = _formatar_codigo_cnae(cod_sec)
                if cod_fmt and desc_sec:
                    cnaes_secundarios_lista.append(f"{cod_fmt} - {desc_sec}")
                elif desc_sec:
                    cnaes_secundarios_lista.append(desc_sec)

            situacao = (
                dados.get('descricao_situacao_cadastral')
                or dados.get('situacao_cadastral')
                or ''
            )
            motivo = (
                dados.get('motivo_situacao_cadastral')
                or dados.get('descricao_motivo_situacao_cadastral')
                or ''
            )
            capital = _converter_capital_social(dados.get('capital_social'))
            porte_norm, codigo_porte = _normalizar_porte_brasilapi(dados)

            # Sócios (QSA)
            socios = []
            socios_rotulos = []
            for s in dados.get('qsa') or []:
                nome_s = str(s.get('nome_socio') or s.get('nome') or '').strip()
                qual_s = str(s.get('qualificacao_socio') or s.get('qualificacao') or '').strip()
                if not nome_s:
                    continue
                socios.append({'nome': nome_s, 'qualificacao': qual_s})
                socios_rotulos.append(f"{nome_s} ({qual_s})" if qual_s else nome_s)

            # Regime Tributário (Simples Nacional / MEI / Não optante)
            opt_mei = dados.get('opcao_pelo_mei')
            opt_simples = dados.get('opcao_pelo_simples')
            if opt_mei is True:
                regime_tributario = 'MEI'
            elif opt_simples is True:
                regime_tributario = 'Simples Nacional'
            elif opt_simples is False:
                regime_tributario = 'Não optante (Presumido/Real)'
            else:
                regime_tributario = ''

            # Telefones e e-mail cadastrados na Receita Federal
            tels = []
            for campo_tel in ('ddd_telefone_1', 'ddd_telefone_2'):
                tel_fmt = _formatar_telefone_brasilapi(dados.get(campo_tel))
                if tel_fmt and tel_fmt not in tels:
                    tels.append(tel_fmt)
            telefone_receita = ' / '.join(tels)

            email_raw = str(dados.get('email') or '').strip().lower()
            email_receita = '' if email_raw in ('', 'none', 'null', 'nan') else email_raw

            return {
                'razao_social': dados.get('razao_social'),
                'nome_fantasia': dados.get('nome_fantasia') or dados.get('razao_social'),
                'cnpj': cnpj_limpo,
                'uf': dados.get('uf'),
                'porte': porte_norm,
                'porte_descricao': str(dados.get('porte') or '').strip(),
                'codigo_porte': codigo_porte,
                'situacao_cadastral': str(situacao).strip(),
                'motivo_situacao_cadastral': str(motivo).strip(),
                'capital_social': capital,
                'cnaes': cnaes,
                'cnaes_secundarios_lista': cnaes_secundarios_lista,
                'cnaes_secundarios_texto': '\n'.join(cnaes_secundarios_lista),
                'socios': socios,
                'socios_texto': '; '.join(socios_rotulos),
                'opcao_pelo_simples': opt_simples,
                'opcao_pelo_mei': opt_mei,
                'regime_tributario': regime_tributario,
                'telefone': telefone_receita,
                'email': email_receita,
            }
        if response.status_code == 404:
            return {'_nao_encontrado': True}
        print(f"BrasilAPI HTTP {response.status_code} para CNPJ {cnpj_limpo}")
        return None
    except Exception as e:
        print(f"Erro ao consultar CNPJ {cnpj_limpo}: {e}")
        return None


def extrair_termos_oficiais(lista_cnaes):
    """
    Identifica as palavras-chave do CNAE e busca a terminologia EXATA
    do Comprasnet/PNCP (Catmat/Catser) no banco de dados isolado.
    """
    stopwords = {
        'e', 'de', 'do', 'da', 'dos', 'das', 'para', 'com', 'em', 'por', 'ou',
        'outros', 'outras', 'especificados', 'especificadas', 'comércio',
        'fabricação', 'geral', 'uso', 'artigos', 'não', 'exceto', 'atividades',
        'serviços', 'reparação', 'instalação', 'manutenção', 'varejista',
        'atacadista', 'comercial', 'comerciais', 'produtos', 'intermediários',
        'especializado', 'técnica', 'técnico', 'gestão', 'empresarial',
        'consultoria', 'engenharia', 'faturamento', 'representantes', 'agentes',
        'outro', 'partes', 'peças', 'nã', 'anteriormente'
    }

    palavras_chave = set()

    for item in lista_cnaes:
        desc = (item.get('descricao') or '').lower()
        desc_limpa = re.sub(r'[^\w\s]', ' ', desc)
        for p in desc_limpa.split():
            if len(p) > 4 and p not in stopwords:
                palavras_chave.add(p)

    termos_pncp = set()

    if palavras_chave and os.path.exists(DB_PATH):
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()

            for palavra in palavras_chave:
                cursor.execute(
                    "SELECT descricao FROM catmat_catserv WHERE descricao LIKE ? LIMIT 4",
                    (f'%{palavra}%',)
                )
                resultados = cursor.fetchall()
                for r in resultados:
                    termo_exato = f'"{str(r[0]).title()}"'
                    termos_pncp.add(termo_exato)

            conn.close()
        except Exception as e:
            print(f"Erro no BD do Catálogo Radar: {e}")

    if not termos_pncp:
        return [f'"{p}"' for p in palavras_chave]

    return list(termos_pncp)


# ---------------------------------------------------------
# INTEGRAÇÕES DIRETAS COM A API DO PNCP
# ---------------------------------------------------------

def buscar_licitacoes_pncp(data_inicial, data_final, pagina=1, tamanho_pagina=50,
                           uf=None, codigo_municipio_ibge=None, timeout=20):
    """
    Captura editais com recebimento de propostas aberto.
    Endpoint: GET https://pncp.gov.br/api/consulta/v1/contratacoes/proposta
    """
    url = "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta"
    tam = max(10, min(50, int(tamanho_pagina or 50)))
    params = {
        'dataInicial': data_inicial,
        'dataFinal': data_final,
        'pagina': int(pagina or 1),
        'tamanhoPagina': tam,
    }
    if uf and len(str(uf).strip()) == 2:
        params['uf'] = str(uf).strip().upper()
    if codigo_municipio_ibge:
        params['codigoMunicipioIbge'] = str(codigo_municipio_ibge).strip()

    return _get_json(url, params=params, timeout=timeout)


def buscar_oportunidades_pncp_search(termo='', pagina=1, tam_pagina=20,
                                   status='recebendo_proposta', uf=None, timeout=20):
    """
    Busca textual de editais/oportunidades no endpoint de busca do portal PNCP.
    Endpoint: GET https://pncp.gov.br/api/search/
    """
    url = "https://pncp.gov.br/api/search/"
    params = {
        'q': (termo or '').strip(),
        'tipos_documento': 'edital',
        'pagina': int(pagina or 1),
        'tam_pagina': max(1, min(100, int(tam_pagina or 20))),
    }
    if status:
        params['status'] = status
    if uf and len(str(uf).strip()) == 2:
        params['uf'] = str(uf).strip().upper()

    return _get_json(url, params=params, timeout=timeout)


def buscar_historico_mercado_pncp(data_inicial, data_final, uf=None, pagina=1):
    """
    Busca contratações por data de publicação.
    Endpoint: GET https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao
    """
    url = "https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao"
    params = {
        'dataInicial': data_inicial,
        'dataFinal': data_final,
        'pagina': int(pagina or 1),
        'tamanhoPagina': 50,
    }
    if uf:
        params['uf'] = str(uf).strip().upper()[:2]

    return _get_json(url, params=params, timeout=20)


def buscar_contratos_pncp(data_inicial, data_final, cnpj_fornecedor=None, pagina=1):
    """
    Consulta contratos/empenhos no PNCP.
    Endpoint: GET https://pncp.gov.br/api/consulta/v1/contratos
    """
    url = "https://pncp.gov.br/api/consulta/v1/contratos"
    params = {
        'dataInicial': data_inicial,
        'dataFinal': data_final,
        'pagina': int(pagina or 1),
        'tamanhoPagina': 50,
    }
    if cnpj_fornecedor:
        params['cnpjFornecedor'] = re.sub(r'\D', '', str(cnpj_fornecedor))

    return _get_json(url, params=params, timeout=20)