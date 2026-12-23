# -*- coding: utf-8 -*-
"""
Configuração central do Módulo MERCADO.

Concentra constantes, limites, mapeamentos oficiais e caminhos de arquivo
para que os demais serviços (coleta, estatística, previsão, PCA) não
repitam literais e para que ajustes de limite fiquem em um único lugar.
"""

import os

# ---------------------------------------------------------------------------
# ENDPOINTS OFICIAIS
# ---------------------------------------------------------------------------
API_COMPRAS_BASE = 'https://dadosabertos.compras.gov.br'
API_PNCP_CONSULTA_BASE = 'https://pncp.gov.br/api/consulta'
API_PNCP_INTEGRACAO_BASE = 'https://pncp.gov.br/api/pncp'
API_PNCP_SEARCH_URL = 'https://pncp.gov.br/api/search/'
API_PNCP_SEARCH_URL = 'https://pncp.gov.br/api/search/'

# Catálogo (espelho local usado para traduzir palavra-chave em código oficial)
EP_ITEM_MATERIAL = '/modulo-material/4_consultarItemMaterial'
EP_PDM_MATERIAL = '/modulo-material/3_consultarPdmMaterial'
EP_ITEM_SERVICO = '/modulo-servico/6_consultarItemServico'

# Preços praticados (compras homologadas item a item)
EP_PRECO_MATERIAL = '/modulo-pesquisa-preco/1_consultarMaterial'
EP_PRECO_SERVICO = '/modulo-pesquisa-preco/3_consultarServico'

# Contratações Lei 14.133/2021
EP_CONTRATACOES = '/modulo-contratacoes/1_consultarContratacoes_PNCP_14133'
EP_CONTRATACAO_ID = '/modulo-contratacoes/1.1_consultarContratacoes_PNCP_14133_Id'
EP_ITENS_CONTRATACAO = '/modulo-contratacoes/2_consultarItensContratacoes_PNCP_14133'
EP_RESULTADOS_ITEM = '/modulo-contratacoes/3_consultarResultadoItensContratacoes_PNCP_14133'
EP_RESULTADOS_POR_COMPRA = '/modulo-contratacoes/3.1_consultarResultadoItensContratacoes_PNCP_14133_Id'

# Legado (licitações anteriores à Lei 14.133/2021)
EP_LEGADO_LICITACAO = '/modulo-legado/1_consultarLicitacao'
EP_LEGADO_ITEM_LICITACAO = '/modulo-legado/2_consultarItemLicitacao'
EP_LEGADO_PREGOES = '/modulo-legado/3_consultarPregoes'
EP_LEGADO_ITENS_PREGOES = '/modulo-legado/4_consultarItensPregoes'
EP_LEGADO_COMPRA_SEM_LICITACAO = '/modulo-legado/5_consultarComprasSemLicitacao'
EP_LEGADO_ITENS_SEM_LICITACAO = '/modulo-legado/6_consultarCompraItensSemLicitacao'

# Planejamento oficial (Plano de Contratações Anual)
EP_PCA_PNCP = '/v1/pca/'

URL_PNCP_EDITAL = 'https://pncp.gov.br/app/editais/{numero_controle}'
URL_PNCP_CONTRATO = 'https://pncp.gov.br/app/contratos/{cnpj}/{ano}/{sequencial}'
URL_PNCP_PCA = 'https://pncp.gov.br/app/pca'
URL_DOCS_API = 'https://dadosabertos.compras.gov.br/swagger-ui/index.html'
URL_DOCS_PNCP = 'https://pncp.gov.br/api/consulta/swagger-ui/index.html'

# ---------------------------------------------------------------------------
# LIMITES E POLÍTICA DE REQUISIÇÃO
# ---------------------------------------------------------------------------
# A API oficial aceita no máximo 500 registros por página (validado em 26/11/2026).
TAMANHO_PAGINA = 500
TAMANHO_PAGINA_MINIMO = 10

# Intervalo mínimo entre requisições (segundos). A API não publica rate limit,
# então adotamos uma cadência conservadora para não sobrecarregar o serviço.
INTERVALO_MINIMO_REQ = 0.20
MAX_TENTATIVAS = 4
BACKOFF_BASE = 1.5
TIMEOUT_CONEXAO = 20
TIMEOUT_LEITURA = 90

# Tetos por consulta (proteção de tempo e de carga na API).
MAX_PAGINAS_POR_FONTE = 12  # 12 x 500 = 6.000 registros por fonte/ano
MAX_CODIGOS_MATERIAL = 8
MAX_CODIGOS_SERVICO = 4
# Tetos quando a pesquisa tem vários termos (cliente com mais de um CNAE).
MAX_CODIGOS_MATERIAL_MULTI = 14
MAX_CODIGOS_SERVICO_MULTI = 6
MAX_COMPRAS_ENRIQUECER = 40        # contratações 14133 enriquecidas com dados PNCP
MAX_PAGINAS_PCA = 20
MAX_REGISTROS_PCA = 4000

# Orçamento por bloco anual (proteção de tempo de resposta da interface).
MAX_REQ_POR_BLOCO = 2000
MAX_SEG_POR_BLOCO = 360

# Paralelismo das requisições de coleta (requisições independentes por código).
WORKERS_COLETA = 4

# Enriquecimento com contratações PNCP (14133). O endpoint de itens do PNCP
# apresenta lentidão e timeouts frequentes na origem; por isso a coleta é
# opcional, fatiada por mês e limitada por tempo.
TIMEOUT_14133 = 25
MAX_TENTATIVAS_14133 = 1
SEG_POR_BLOCO_14133 = 25
FATIA_DIAS_14133 = 31
# A Lei 14.133/2021 passou a gerar contratações no PNCP a partir de 2023;
# blocos anteriores dispensam o enriquecimento.
ANO_MINIMO_14133 = 2023

# Busca textual direta no PNCP (/api/search/) — motor principal do módulo.
TAMANHO_PAGINA_PNCP_SEARCH = 100
MAX_PAGINAS_PNCP_SEARCH = 0
TIMEOUT_PNCP_SEARCH = 30
SEG_POR_BLOCO_PNCP_SEARCH = 300

# PCA — planejamento oficial do próximo exercício (PNCP).
SEG_PCA = 45
TIMEOUT_PCA = 30
MAX_TENTATIVAS_PCA = 1

# Cache
TTL_CATALOGO_DIAS = 30
TTL_CONSULTA_HORAS = 24

# ---------------------------------------------------------------------------
# PERÍODOS
# ---------------------------------------------------------------------------
ANOS_HISTORICOS = 2  # ano vigente + 2 anos anteriores (2026, 2025, 2024)
ANO_MINIMO_DADOS = 2024            # base de preços praticados começa em 2024

# ---------------------------------------------------------------------------
# GEOGRAFIA OFICIAL
# ---------------------------------------------------------------------------
REGIOES = {
    'Norte': ['AC', 'AP', 'AM', 'PA', 'RO', 'RR', 'TO'],
    'Nordeste': ['AL', 'BA', 'CE', 'MA', 'PB', 'PE', 'PI', 'RN', 'SE'],
    'Centro-Oeste': ['DF', 'GO', 'MT', 'MS'],
    'Sudeste': ['ES', 'MG', 'RJ', 'SP'],
    'Sul': ['PR', 'RS', 'SC'],
}

UF_PARA_REGIAO = {uf: regiao for regiao, ufs in REGIOES.items() for uf in ufs}

TODAS_UFS = sorted(UF_PARA_REGIAO.keys())

# ---------------------------------------------------------------------------
# MODALIDADES
# ---------------------------------------------------------------------------
# Códigos usados pelo módulo de preços praticados / legado do Compras.gov.br.
# Verificado por consulta real ao endpoint /modulo-legado/1_consultarLicitacao
# (códigos 2, 3 e 5 devolvem nome_modalidade oficial) e pela presença de
# códigos 6 e 7 nas contratações diretas.
MODALIDADES_LEGADO = {
    1: 'Convite',
    2: 'Tomada de Preços',
    3: 'Concorrência',
    4: 'Concurso',
    5: 'Pregão',
    6: 'Dispensa de Licitação',
    7: 'Inexigibilidade',
    8: 'Leilão',
    9: 'Pré-qualificação',
    12: 'Credenciamento',
    13: 'Diálogo Competitivo',
}

# Códigos oficiais do PNCP (campo codigoModalidade das contratações 14133).
MODALIDADES_PNCP = {
    1: 'Leilão - Eletrônico',
    2: 'Diálogo Competitivo',
    3: 'Concurso',
    4: 'Concorrência - Eletrônica',
    5: 'Concorrência - Presencial',
    6: 'Pregão - Eletrônico',
    7: 'Pregão - Presencial',
    8: 'Dispensa',
    9: 'Inexigibilidade',
    10: 'Manifestação de Interesse',
    11: 'Pré-qualificação',
    12: 'Credenciamento',
    13: 'Leilão - Presencial',
}

# Filtros apresentados na interface -> grupos normalizados de modalidade.
# A base de preços praticados usa códigos do Compras.gov.br e a base de
# contratações usa códigos do PNCP; o "grupo" unifica as duas nomenclaturas.
FILTROS_MODALIDADE = {
    'pregao_eletronico': {'rotulo': 'Pregão Eletrônico', 'grupos': ['Pregão'],
                          'observacao': 'A base de preços praticados não separa pregão eletrônico de presencial.'},
    'pregao_presencial': {'rotulo': 'Pregão Presencial', 'grupos': ['Pregão'],
                          'observacao': 'A base de preços praticados não separa pregão eletrônico de presencial.'},
    'concorrencia': {'rotulo': 'Concorrência', 'grupos': ['Concorrência']},
    'tomada_precos': {'rotulo': 'Tomada de Preços', 'grupos': ['Tomada de Preços']},
    'convite': {'rotulo': 'Convite', 'grupos': ['Convite']},
    'dispensa': {'rotulo': 'Dispensa de Licitação', 'grupos': ['Dispensa de Licitação']},
    'inexigibilidade': {'rotulo': 'Inexigibilidade', 'grupos': ['Inexigibilidade']},
    'concurso': {'rotulo': 'Concurso', 'grupos': ['Concurso']},
    'leilao': {'rotulo': 'Leilão', 'grupos': ['Leilão']},
    'dialogo_competitivo': {'rotulo': 'Diálogo Competitivo', 'grupos': ['Diálogo Competitivo']},
    'credenciamento': {'rotulo': 'Credenciamento', 'grupos': ['Credenciamento']},
    'outras': {'rotulo': 'Outras modalidades', 'grupos': None},
}

# Grupos de modalidade usados nos gráficos e filtros.
GRUPOS_MODALIDADE = [
    'Pregão', 'Concorrência', 'Dispensa de Licitação', 'Inexigibilidade',
    'Tomada de Preços', 'Convite', 'Concurso', 'Leilão', 'Diálogo Competitivo',
    'Credenciamento', 'Pré-qualificação', 'Manifestação de Interesse',
    'Outras modalidades',
]

# ---------------------------------------------------------------------------
# SITUAÇÕES DE RESULTADO CONSIDERADAS HOMOLOGADAS
# ---------------------------------------------------------------------------
# A API devolve o nome oficial da situação; "Informado" é o valor observado nas
# contratações 14133 para resultado registrado. Cancelados são descartados.
SITUACOES_RESULTADO_VALIDAS = {
    'informado', 'homologado', 'adjudicado', 'ratificado', 'empenhado',
}

# ---------------------------------------------------------------------------
# CAMINHOS
# ---------------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
INSTANCE_DIR = os.path.join(BASE_DIR, 'instance')
DB_MERCADO = os.path.join(INSTANCE_DIR, 'mercado.db')
DB_RESUMO = os.path.join(BASE_DIR, 'mercado_resumo.db')

# Logs
LOG_DIR = os.path.join(BASE_DIR, 'logs')
LOG_ARQUIVO = os.path.join(LOG_DIR, 'mercado.log')


def nome_modalidade(codigo):
    """Converte o código de modalidade da base de preços em nome legível."""
    if codigo is None:
        return 'Não informada'
    try:
        codigo = int(codigo)
    except (TypeError, ValueError):
        return str(codigo)
    return MODALIDADES_LEGADO.get(codigo, 'Outras modalidades (cód. %d)' % codigo)


def nome_modalidade_pncp(codigo):
    if codigo is None:
        return 'Não informada'
    try:
        codigo = int(codigo)
    except (TypeError, ValueError):
        return str(codigo)
    return MODALIDADES_PNCP.get(codigo, 'Outras modalidades (cód. %d)' % codigo)


def regiao_da_uf(uf):
    if not uf:
        return 'Não informada'
    return UF_PARA_REGIAO.get(str(uf).upper(), 'Não informada')


def grupo_modalidade(codigo, origem='compras'):
    """
    Normaliza a modalidade para um grupo comum entre as duas bases.

    origem='compras' -> códigos do Compras.gov.br (preços/legado)
    origem='pncp'    -> códigos do PNCP (contratações 14133)
    """
    if codigo is None:
        return 'Não informada'
    try:
        codigo = int(codigo)
    except (TypeError, ValueError):
        return 'Outras modalidades'

    if origem == 'pncp':
        mapa = {
            1: 'Leilão', 2: 'Diálogo Competitivo', 3: 'Concurso', 4: 'Concorrência',
            5: 'Concorrência', 6: 'Pregão', 7: 'Pregão', 8: 'Dispensa de Licitação',
            9: 'Inexigibilidade', 10: 'Manifestação de Interesse', 11: 'Pré-qualificação',
            12: 'Credenciamento', 13: 'Leilão',
        }
    else:
        mapa = {
            1: 'Convite', 2: 'Tomada de Preços', 3: 'Concorrência', 4: 'Concurso',
            5: 'Pregão', 6: 'Dispensa de Licitação', 7: 'Inexigibilidade',
            8: 'Leilão', 9: 'Pré-qualificação', 12: 'Credenciamento',
            13: 'Diálogo Competitivo',
        }
    return mapa.get(codigo, 'Outras modalidades')


def grupos_selecionados(chaves):
    """Converte as chaves de filtro da interface em grupos de modalidade."""
    if not chaves:
        return None
    selecionados = set()
    todas = False
    for chave in chaves:
        definicao = FILTROS_MODALIDADE.get(chave)
        if not definicao:
            continue
        if definicao['grupos'] is None:
            todas = True
        else:
            selecionados.update(definicao['grupos'])
    if todas:
        return None
    return selecionados or None
