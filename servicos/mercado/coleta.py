# -*- coding: utf-8 -*-
"""
Coleta e normalização dos dados de um período anual do Módulo MERCADO.

Motor único e concreto sobre a base local homologada (`instance/base_mercado_pncp.db`),
cruzando `itens_fts`, `itens_14133` e `resultados_14133` item a item:
- Soma exclusivamente itens homologados pertencentes ao segmento/termo pesquisado.
- Aplica expurgo rigoroso item a item (tipo Material vs. Serviço, exclusões e confirmação
  textual obrigatória mesmo quando o código de classe CATMAT coincide), impedindo que itens
  estranhos ou mal classificados na origem contaminem o resultado.
- Executa auditoria automática anti-anomalia (erros de digitação/casas decimais do PNCP em
  quantidade, preço unitário ou valor total), isolando registros atípicos com `descartado = 1`
  e motivo explícito para auditoria/restauração manual.
- Mantém continuidade automática a partir de 2025 (`2025 + 2026`, depois `2027`, `2028`...).
"""

import logging
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import date, timedelta

from . import config_mercado as cfg

logger = logging.getLogger('mercado.coleta')

_BASE_PROJETO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DB_PNCP_LOCAL = os.path.join(_BASE_PROJETO, 'instance', 'base_mercado_pncp.db')
PASTA_PCA_LOCAL = os.path.join(_BASE_PROJETO, 'pca')

ANO_INICIO_BASE_LOCAL = 2025
MAX_CANDIDATOS_LOCAL = 60000
CHUNK_SQL_IDS = 800

# Teto de sanidade para um único item individual de fornecimento de Material (R$ 1 Bi).
# Itens acima disso são isolados como anomalia auditável (restauráveis em "Somente descartados").
TETO_SANIDADE_ITEM_MATERIAL = 1_000_000_000.0

_CACHE_ORGAOS_LOCK = threading.Lock()
_CACHE_ORGAOS_CNPJ = None

# Termos guarda-chuva que não devem virar rótulo de produto individual quando nome_pdm está vazio.
_TERMOS_GENERICOS_SEGMENTO = {
    'equipamento de informatica', 'suprimento de informatica', 'informatica',
    'material eletrico', 'materiais eletricos',
    'material hidraulico', 'materiais hidraulicos',
    'material de construcao', 'materiais de construcao',
    'material de limpeza', 'materiais de limpeza', 'produto de limpeza',
    'material de expediente', 'materiais de expediente', 'papelaria', 'expediente',
    'material hospitalar', 'materiais hospitalares', 'insumo hospitalar',
    'equipamento hospitalar', 'equipamento medico', 'material odontologico',
    'material de laboratorio',
    'equipamento de protecao individual', 'equipamentos de protecao individual',
    'ferramenta manual', 'ferramentas manuais', 'ferramenta eletrica', 'ferramentas eletricas',
    'ferragem', 'ferragens',
    'pecas automotivas', 'pecas para veiculos', 'autopecas', 'peca automotiva',
    'peca para veiculo', 'pecas de reposicao automotiva',
    'mobiliario', 'moveis de escritorio', 'moveis', 'movel',
    'oleo lubrificante', 'oleos lubrificantes', 'lubrificante automotivo', 'lubrificante industrial',
}


# ---------------------------------------------------------------------------
# PERÍODOS (CONTÍNUO A PARTIR DE 2025)
# ---------------------------------------------------------------------------
def ano_vigente(hoje=None):
    return (hoje or date.today()).year


def periodos_da_consulta(anos_historicos=None, hoje=None):
    """
    Monta os blocos anuais a partir de 2025 até o ano vigente:
    - Em 2026 -> {2026: (2026-01-01, hoje), 2025: (2025-01-01, 2025-12-31)}
    - Em 2027 -> {2027: ..., 2026: ..., 2025: ...}
    """
    ho = hoje or date.today()
    atual = ho.year
    periodos = {
        atual: (date(atual, 1, 1).isoformat(), ho.isoformat()),
    }

    if anos_historicos is None:
        ano_minimo = min(atual, ANO_INICIO_BASE_LOCAL)
    else:
        ano_minimo = max(ANO_INICIO_BASE_LOCAL, atual - max(0, int(anos_historicos)))

    for ano in range(atual - 1, ano_minimo - 1, -1):
        periodos[ano] = (date(ano, 1, 1).isoformat(), date(ano, 12, 31).isoformat())

    return dict(sorted(periodos.items(), reverse=True))


def rotulo_bloco(ano, hoje=None):
    atual = (hoje or date.today()).year
    if ano == atual:
        return 'CONTRATAÇÕES DO ANO DE %d' % ano
    return 'CONTRATAÇÕES DE %d' % ano


def descricao_periodo(ano, inicio, fim, hoje=None):
    """Texto humano do período consultado, diferenciando ano vigente."""
    atual = (hoje or date.today()).year
    if ano == atual:
        return 'de %s a %s (ano em curso)' % (_br(inicio), _br(fim))
    return 'ano-calendário completo: %s a %s' % (_br(inicio), _br(fim))


def _br(iso):
    if not iso or len(iso) < 10:
        return iso or ''
    return '%s/%s/%s' % (iso[8:10], iso[5:7], iso[0:4])


def fatiar_periodo(inicio, fim, dias=None):
    dias = dias or cfg.FATIA_DIAS_14133
    atual = date.fromisoformat(inicio)
    limite = date.fromisoformat(fim)
    fatias = []
    while atual <= limite:
        proximo = min(atual + timedelta(days=dias - 1), limite)
        fatias.append((atual.isoformat(), proximo.isoformat()))
        atual = proximo + timedelta(days=1)
    return fatias


# ---------------------------------------------------------------------------
# ORÇAMENTO / CANCELAMENTO (COMPATIBILIDADE)
# ---------------------------------------------------------------------------
class Orcamento:
    def __init__(self, max_requisicoes=None, max_segundos=None):
        self.max_requisicoes = max_requisicoes or cfg.MAX_REQ_POR_BLOCO
        self.max_segundos = max_segundos or cfg.MAX_SEG_POR_BLOCO
        self.requisicoes = 0
        self.inicio = time.monotonic()
        self.esgotado = False
        self.motivo = None
        self._lock = threading.Lock()

    def consumir(self):
        with self._lock:
            if self.esgotado:
                return False
            self.requisicoes += 1
            if (time.monotonic() - self.inicio) > self.max_segundos:
                self.esgotado = True
                self.motivo = 'limite de tempo do bloco atingido'
                return False
            return True


class GuardaOrcamento:
    def __init__(self, orcamento, cancelado=None):
        self.orcamento = orcamento
        self.cancelado = cancelado
        self.motivo = 'consulta interrompida pelo usuário'

    def is_set(self):
        if self.cancelado is not None and self.cancelado.is_set():
            self.motivo = 'consulta cancelada pelo usuário'
            return True
        if not self.orcamento.consumir():
            self.motivo = self.orcamento.motivo or 'limite de carga do bloco atingido'
            return True
        return False


# ---------------------------------------------------------------------------
# UTILITÁRIOS DE NORMALIZAÇÃO E CACHE DE ÓRGÃOS
# ---------------------------------------------------------------------------
def _texto(valor, limite=None):
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    if limite and len(texto) > limite:
        return texto[:limite]
    return texto


def _numero(valor):
    if valor in (None, '', ' '):
        return None
    try:
        if isinstance(valor, str):
            valor = valor.strip().replace(' ', '')
            if ',' in valor and '.' in valor:
                valor = valor.replace('.', '').replace(',', '.')
            else:
                valor = valor.replace(',', '.')
        return float(valor)
    except (TypeError, ValueError):
        return None


def _inteiro_ou_none(valor):
    if valor in (None, '', ' '):
        return None
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return None


def _data(valor):
    if not valor:
        return None
    texto = str(valor).strip().replace('T', ' ')
    if len(texto) >= 10 and texto[4] == '-' and texto[7] == '-':
        return texto[:10]
    return None


def _limpar_cnpj(valor):
    return re.sub(r'\D', '', str(valor or ''))


def _formatar_cnpj(cnpj):
    c = _limpar_cnpj(cnpj)
    if len(c) != 14:
        return str(cnpj or '').strip()
    return '%s.%s.%s/%s-%s' % (c[:2], c[2:5], c[5:8], c[8:12], c[12:])


def _normalizar_busca(texto):
    from .catalogo import normalizar as _norm
    return _norm(texto)


def _compilar_padroes(frases):
    """
    Compila padrões regex com fronteira de palavra para evitar falsos positivos
    em termos curtos (ex.: 'epi' em 'epiderme', 'pneu' em 'pneumática', 'obra' em 'dobradiça'),
    preservando radicais intencionais com >= 5 caracteres (ex.: 'hidraulic', 'cirurgic').
    Retorna lista de tuplas (frase_norm, regex_compilada).
    """
    padroes = []
    vistos = set()
    for frase in frases or []:
        norm = _normalizar_busca(frase)
        if not norm or len(norm) < 3 or norm in vistos:
            continue
        vistos.add(norm)
        if ' ' not in norm and len(norm) <= 4:
            rx = re.compile(r'\b' + re.escape(norm) + r's?\b')
        else:
            rx = re.compile(r'\b' + re.escape(norm))
        padroes.append((norm, rx))
    return padroes


def _carregar_mapa_orgaos_pca():
    """
    Lê uma única vez os nomes dos arquivos em `pca/<ano>/` (padrão UF - CNPJ - NOME - ANO.csv)
    para exibir nomes reais de órgãos na consulta da base local sem chamadas externas.
    """
    global _CACHE_ORGAOS_CNPJ
    with _CACHE_ORGAOS_LOCK:
        if _CACHE_ORGAOS_CNPJ is not None:
            return _CACHE_ORGAOS_CNPJ
        mapa = {}
        if os.path.isdir(PASTA_PCA_LOCAL):
            for raiz, _dirs, arquivos in os.walk(PASTA_PCA_LOCAL):
                for nome_arq in arquivos:
                    if not nome_arq.lower().endswith('.csv'):
                        continue
                    # Ex.: BR - 00394452000103 - COMANDO DO EXERCITO - 2026.csv
                    m = re.match(r'^[A-Z]{2}\s*-\s*(\d{14})\s*-\s*(.+?)\s*-\s*\d{4}\.csv$', nome_arq, re.IGNORECASE)
                    if m:
                        cnpj = m.group(1)
                        nome = m.group(2).strip()
                        if nome and cnpj not in mapa:
                            mapa[cnpj] = nome
        _CACHE_ORGAOS_CNPJ = mapa
        return _CACHE_ORGAOS_CNPJ


def _nome_orgao_por_cnpj(cnpj):
    c = _limpar_cnpj(cnpj)
    if len(c) != 14:
        return 'Órgão PNCP'
    mapa = _carregar_mapa_orgaos_pca()
    if c in mapa:
        return mapa[c]
    return 'Órgão CNPJ %s' % _formatar_cnpj(c)


def link_pncp(numero_controle, tipo_doc='edital', item_url=None):
    if item_url:
        caminho = str(item_url).strip()
        if caminho.startswith('/compras/'):
            return 'https://pncp.gov.br/app/editais/' + caminho[len('/compras/'):]
        if caminho.startswith('/contratos/'):
            return 'https://pncp.gov.br/app/contratos/' + caminho[len('/contratos/'):]
    if not numero_controle:
        return None
    texto = str(numero_controle).strip()
    try:
        if '-' in texto and '/' in texto:
            esquerda, ano = texto.rsplit('/', 1)
            partes = esquerda.split('-')
            if len(partes) >= 3 and partes[0].isdigit() and ano.isdigit():
                sequencial = str(int(partes[2]))
                if tipo_doc == 'contrato' or partes[1] == '2':
                    return 'https://pncp.gov.br/app/contratos/%s/%s/%s' % (partes[0], ano, sequencial)
                return 'https://pncp.gov.br/app/editais/%s/%s/%s' % (partes[0], ano, sequencial)
    except Exception:
        pass
    return cfg.URL_PNCP_EDITAL.format(numero_controle=texto)


# ---------------------------------------------------------------------------
# MESCLA / DEDUPLICAÇÃO E FILTROS LOCAIS
# ---------------------------------------------------------------------------
CAMPOS_MESCLAVEIS = (
    'orgao', 'cnpj_orgao', 'unidade', 'codigo_uasg', 'uf', 'municipio', 'codigo_municipio',
    'numero_controle_pncp', 'modalidade', 'modalidade_codigo', 'modalidade_grupo',
    'forma', 'poder', 'esfera', 'descricao_item', 'descricao_detalhada', 'codigo_catalogo',
    'pdm_codigo', 'pdm_nome', 'classe_codigo', 'classe_nome', 'quantidade',
    'unidade_fornecimento', 'valor_unitario', 'valor_total', 'fornecedor',
    'cnpj_fornecedor', 'porte_fornecedor', 'marca', 'situacao', 'link', 'objeto',
    '_est_qtd', '_est_unit', '_est_total',
)

_PRIORIDADE_FONTE = {
    'base_local_pncp': 10,
    'pncp_item_homologado': 6,
    'pncp_contrato': 5,
    'pncp_edital': 4,
    'contratacoes_14133': 3,
    'precos_material': 2,
    'precos_servico': 1,
}

_SITUACOES_INVALIDAS = (
    'cancelad', 'anulad', 'revogad', 'fracassad', 'desert', 'suspens', 'desclassificad', 'inabilitad',
)

_SERVICO_TERMOS = (
    'prestacao de servico', 'prestacao de servicos', 'manutencao preventiva',
    'manutencao corretiva', 'manutencao predial', 'manutencao de veiculos',
    'manutencao de frota', 'manutencao de ar condicionado', 'manutencao de iluminacao',
    'iluminacao publica', 'outsourcing', 'almoxarifado virtual', 'obra de engenharia',
    'execucao de obra', 'reforma predial', 'instalacao de usina', 'eficientizacao energetica',
    'terceirizacao', 'limpeza e conservacao', 'asseio e conservacao', 'locacao de ',
    'pmoc', 'vigilancia patrimonial', 'servicos graficos', 'servicos medicos',
    'plantao medico', 'exames laboratoriais', 'desenvolvimento de software', 'service desk',
)


def _chave_dedup(registro):
    chave = registro['chave']
    if chave.startswith(('L:', 'P:', 'C:', 'E:', 'K:', 'I:')):
        return chave[2:]
    return chave


def mesclar(registros):
    """Deduplica registros preservando o dado mais completo."""
    por_chave = {}
    for registro in registros:
        if not registro:
            continue
        chave = _chave_dedup(registro)
        atual = por_chave.get(chave)
        if atual is None:
            por_chave[chave] = dict(registro)
            continue

        if _PRIORIDADE_FONTE.get(registro['fonte'], 0) >= _PRIORIDADE_FONTE.get(atual['fonte'], 0):
            preferido, outro = registro, atual
        else:
            preferido, outro = atual, registro

        base = dict(preferido)
        for campo in CAMPOS_MESCLAVEIS:
            vazio = base.get(campo) in (None, '', 0)
            if vazio and outro.get(campo) not in (None, '', 0):
                base[campo] = outro.get(campo)
        base['chave'] = preferido['chave']
        if base.get('valor_total') in (None, 0) and base.get('quantidade') and base.get('valor_unitario'):
            base['valor_total'] = round(base['quantidade'] * base['valor_unitario'], 2)
        por_chave[chave] = base

    return list(por_chave.values())


def aplicar_filtros(registros, filtros, inicio, fim):
    from . import pca as pca_mod

    ufs = {u.upper() for u in (filtros.get('ufs') or []) if u}
    grupos = cfg.grupos_selecionados(filtros.get('modalidades') or [])
    municipios_nomes = [
        _normalizar_busca(m) for m in (filtros.get('municipios') or [])
        if m and str(m).strip()
    ]
    municipios_codigos = set()
    for codigo in (filtros.get('municipios_codigos') or []):
        if str(codigo).strip().isdigit():
            municipios_codigos.add(int(codigo))

    termo_extra = _normalizar_busca(filtros.get('termo_adicional') or '')
    natureza = (filtros.get('natureza') or 'todos').strip().lower()
    if natureza not in ('material', 'servico'):
        seg_nat = pca_mod.obter_segmento_padrao(
            filtros.get('segmento_padrao') or filtros.get('segmento_nome')
        )
        if seg_nat and seg_nat.get('tipo') in ('material', 'servico'):
            natureza = seg_nat['tipo']

    saida = []
    descartes = {
        'periodo': 0, 'uf': 0, 'modalidade': 0, 'municipio': 0,
        'termo': 0, 'sem_uf': 0, 'natureza': 0, 'valor_atipico': 0,
    }

    for registro in registros:
        data_reg = registro.get('data')
        if not data_reg or not (inicio <= data_reg <= fim):
            descartes['periodo'] += 1
            continue
        registro['ano'] = int(data_reg[:4])

        if ufs:
            uf = (registro.get('uf') or '').upper()
            if not uf:
                descartes['sem_uf'] += 1
                continue
            if uf not in ufs:
                descartes['uf'] += 1
                continue

        if grupos:
            mod_g = registro.get('modalidade_grupo')
            if mod_g and mod_g != 'Não informada' and mod_g not in grupos:
                descartes['modalidade'] += 1
                continue

        if municipios_codigos and registro.get('codigo_municipio'):
            try:
                if int(registro['codigo_municipio']) not in municipios_codigos:
                    descartes['municipio'] += 1
                    continue
            except (TypeError, ValueError):
                pass
        elif municipios_nomes and registro.get('municipio'):
            mun = _normalizar_busca(registro.get('municipio') or '')
            if not any(m in mun for m in municipios_nomes):
                descartes['municipio'] += 1
                continue

        if termo_extra:
            alvo = _normalizar_busca(' '.join(filter(None, [
                registro.get('descricao_item'), registro.get('descricao_detalhada'),
                registro.get('pdm_nome'), registro.get('orgao'), registro.get('fornecedor'),
            ])))
            if termo_extra not in alvo:
                descartes['termo'] += 1
                continue

        if natureza in ('material', 'servico'):
            tipo_cat = (registro.get('tipo_catalogo') or '').strip().lower()
            if tipo_cat == 'material' and natureza == 'servico':
                descartes['natureza'] += 1
                continue
            if tipo_cat in ('serviço', 'servico') and natureza == 'material':
                descartes['natureza'] += 1
                continue

        saida.append(registro)

    return saida, descartes


# ---------------------------------------------------------------------------
# AUDITORIA ANTI-ANOMALIA (ERROS DE DIGITAÇÃO / CASAS DECIMAIS NO PNCP)
# ---------------------------------------------------------------------------
def _percentil_ordenado(valores_ordenados, p):
    """Calcula percentil p (0.0 a 1.0) em lista já ordenada de floats."""
    n = len(valores_ordenados)
    if n == 0:
        return 0.0
    if n == 1:
        return valores_ordenados[0]
    pos = (n - 1) * p
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return valores_ordenados[lo] + (valores_ordenados[hi] - valores_ordenados[lo]) * frac


def _marcar_anomalias_pncp(registros, filtros=None):
    """
    Audita os registros em 3 camadas e isola anomalias com `descartado = 1` e
    `motivo_descarte = 'Anomalia PNCP: ...'` (preservando os itens no banco para
    auditoria/restauração manual na aba "Somente descartados"):
      1) Consistência aritmética (qtd × unitário vs. total) e confronto Homologado × Estimado;
      2) Preço unitário extremo frente à mediana/P95 do mesmo produto (PDM);
      3) Quantidade/Valor total explosivo frente ao mesmo PDM (pega erros de casas decimais
         na quantidade, como 11.880.000 tablets = R$ 18,41 Bi) + teto de sanidade por item.
    """
    if not registros:
        return 0

    filtros = filtros or {}
    teto_usuario = _numero(filtros.get('valor_maximo'))
    if teto_usuario is not None and teto_usuario <= 0:
        teto_usuario = None

    # Estatísticas de referência por produto (PDM / rótulo normalizado) para Camadas 2 e 3
    stats_unit = defaultdict(list)
    stats_qtd = defaultdict(list)
    stats_total = defaultdict(list)

    for reg in registros:
        chave_prod = _normalizar_busca(reg.get('pdm_nome') or '') or str(reg.get('pdm_codigo') or '')
        if not chave_prod:
            continue
        u = _numero(reg.get('valor_unitario'))
        q = _numero(reg.get('quantidade'))
        vt = _numero(reg.get('valor_total'))
        if u and u > 0:
            stats_unit[chave_prod].append(u)
        if q and q > 0:
            stats_qtd[chave_prod].append(q)
        if vt and vt > 0:
            stats_total[chave_prod].append(vt)

    ref_unit = {}
    for k, vals in stats_unit.items():
        if len(vals) >= 8:
            vals.sort()
            ref_unit[k] = (_percentil_ordenado(vals, 0.50), _percentil_ordenado(vals, 0.95))

    ref_qtd = {}
    for k, vals in stats_qtd.items():
        if len(vals) >= 8:
            vals.sort()
            ref_qtd[k] = (_percentil_ordenado(vals, 0.50), _percentil_ordenado(vals, 0.95))

    ref_total = {}
    for k, vals in stats_total.items():
        if len(vals) >= 8:
            vals.sort()
            ref_total[k] = (_percentil_ordenado(vals, 0.50), _percentil_ordenado(vals, 0.95))

    isolados = 0

    for reg in registros:
        motivo = None
        qtd = _numero(reg.get('quantidade')) or 0.0
        unit = _numero(reg.get('valor_unitario')) or 0.0
        v_total = _numero(reg.get('valor_total')) or 0.0

        est_qtd = _numero(reg.pop('_est_qtd', None))
        est_unit = _numero(reg.pop('_est_unit', None))
        est_total = _numero(reg.pop('_est_total', None))

        tipo_cat = (reg.get('tipo_catalogo') or '').strip().lower()
        chave_prod = _normalizar_busca(reg.get('pdm_nome') or '') or str(reg.get('pdm_codigo') or '')

        # Teto manual opcional (se configurado)
        if teto_usuario is not None and v_total > teto_usuario:
            motivo = 'Anomalia PNCP: acima do teto configurado (R$ %.2f)' % teto_usuario

        # Camada 1A: divergência aritmética severa (qtd * unit vs total)
        if not motivo and qtd > 0 and unit > 0 and v_total > 0:
            esperado = qtd * unit
            if esperado > 0 and v_total > esperado * 10.0 and v_total >= 100_000.0:
                motivo = (
                    'Anomalia PNCP: divergência aritmética (total %.0f× acima de qtd × unitário)'
                    % (v_total / esperado)
                )

        # Camada 1B: confronto Homologado × Estimado do próprio edital
        if not motivo and est_total and est_total > 0 and v_total >= 100_000.0:
            if v_total > est_total * 5.0:
                motivo = (
                    'Anomalia PNCP: valor homologado %.0f× acima do estimado no edital'
                    % (v_total / est_total)
                )

        if not motivo and est_unit and est_unit > 0 and unit > 0 and v_total >= 100_000.0:
            if unit > est_unit * 5.0:
                motivo = (
                    'Anomalia PNCP: preço unitário homologado %.0f× acima do estimado'
                    % (unit / est_unit)
                )

        # Camada 1C: quantidade homologada estourando a quantidade do edital
        if not motivo and est_qtd and est_qtd > 0 and qtd > 0 and v_total >= 100_000.0:
            if qtd > est_qtd * 5.0:
                motivo = (
                    'Anomalia PNCP: quantidade homologada %.0f× acima da prevista no edital'
                    % (qtd / est_qtd)
                )

        # Camada 2: preço unitário extremo frente à mediana/P95 do mesmo produto (PDM)
        if not motivo and unit > 0 and v_total >= 500_000.0 and chave_prod in ref_unit:
            med_u, p95_u = ref_unit[chave_prod]
            if med_u > 0 and unit >= max(med_u * 50.0, p95_u * 10.0):
                motivo = (
                    'Anomalia PNCP: preço unitário atípico (%.0f× a mediana do item — possível erro de casas decimais)'
                    % (unit / med_u)
                )

        # Camada 3A: quantidade e valor total explosivos frente ao mesmo PDM
        # (pega erros de casas decimais na quantidade, como 11.880.000 tablets = R$ 18,41 Bi)
        if (
            not motivo
            and v_total >= 20_000_000.0
            and qtd > 0
            and chave_prod in ref_qtd
            and chave_prod in ref_total
        ):
            med_q, p95_q = ref_qtd[chave_prod]
            med_t, p95_t = ref_total[chave_prod]
            if (
                med_q > 0
                and med_t > 0
                and qtd >= max(med_q * 500.0, p95_q * 25.0)
                and v_total >= max(med_t * 200.0, p95_t * 15.0)
            ):
                motivo = (
                    'Anomalia PNCP: quantidade/valor atípico (qtd %.0f× e total %.0f× a mediana — possível erro de casas decimais)'
                    % (qtd / med_q, v_total / med_t)
                )

        # Camada 3B: teto de sanidade absoluta para item individual de fornecimento de Material
        if not motivo and tipo_cat == 'material' and v_total >= TETO_SANIDADE_ITEM_MATERIAL:
            motivo = (
                'Anomalia PNCP: item individual de material acima de R$ 1 Bi (possível erro de casas decimais)'
            )

        if motivo:
            reg['descartado'] = 1
            reg['motivo_descarte'] = motivo[:200]
            isolados += 1
        else:
            reg['descartado'] = 0
            reg['motivo_descarte'] = None

    return isolados


# ---------------------------------------------------------------------------
# CONSULTA CONCRETA NA BASE LOCAL (`instance/base_mercado_pncp.db`)
# ---------------------------------------------------------------------------
def _montar_query_fts(frases):
    """
    Constrói uma expressão FTS5 segura (frases entre aspas unidas por OR)
    evitando erros de sintaxe com caracteres especiais.
    """
    termos_limpos = []
    vistos = set()
    for frase in frases or []:
        norm = _normalizar_busca(frase)
        if not norm or len(norm) < 3 or norm in vistos:
            continue
        vistos.add(norm)
        tokens = [t for t in norm.split() if len(t) >= 2]
        if not tokens:
            continue
        termos_limpos.append('"' + ' '.join(tokens) + '"')
    if not termos_limpos:
        return ''
    return ' OR '.join(termos_limpos[:45])


def _item_passa_expurgo(
    texto_item_norm,
    mat_serv,
    natureza,
    tem_segmento_padrao,
    termos_positivos_re,
    gatilhos_re,
    exclusoes_re,
    termos_usuario_tokens,
):
    """
    Filtro rigoroso item a item (SEM passe livre cego por código de classe):
    1) Respeita tipo Material (M) vs Serviço (S);
    2) Bloqueia qualquer termo da lista de exclusões;
    3) Exige aderência textual positiva na descrição/PDM do item.
    """
    if not texto_item_norm:
        return False

    if natureza == 'material':
        if mat_serv == 'S':
            return False
        if any(s in texto_item_norm for s in _SERVICO_TERMOS):
            return False
    elif natureza == 'servico':
        if mat_serv == 'M':
            return False

    if exclusoes_re and any(rx.search(texto_item_norm) for _ex, rx in exclusoes_re):
        return False

    if tem_segmento_padrao:
        if termos_positivos_re and any(rx.search(texto_item_norm) for _tp, rx in termos_positivos_re):
            return True
        if gatilhos_re and any(rx.search(texto_item_norm) for _g, rx in gatilhos_re):
            return True
        return False

    # Busca livre (sem segmento padrão selecionado)
    if termos_usuario_tokens:
        for tokens_frase in termos_usuario_tokens:
            if tokens_frase and all(tok in texto_item_norm for tok in tokens_frase):
                return True

    return False


def _inferir_rotulo_produto(nome_pdm, desc_res, texto_item_norm, termos_especificos_re, seg_padrao, termos_lista):
    """
    Define o rótulo limpo do produto/serviço para agrupamento no quadro
    'Produtos e serviços mais contratados':
    - Usa `nome_pdm` oficial quando preenchido no PNCP;
    - Quando `nome_pdm` vem vazio (comum em municípios), classifica pelo termo concreto
      do segmento encontrado na descrição do item em vez de jogar tudo num balde genérico.
    """
    pdm_limpo = (nome_pdm or '').strip().rstrip('.,;:-').strip()
    if pdm_limpo:
        return pdm_limpo

    if termos_especificos_re and texto_item_norm:
        for rotulo_upper, rx in termos_especificos_re:
            if rx.search(texto_item_norm):
                return rotulo_upper

    if desc_res:
        trecho = re.split(r'[,;\-\n]', desc_res, maxsplit=1)[0].strip()
        if 3 <= len(trecho) <= 65:
            return trecho.upper()

    if seg_padrao:
        return seg_padrao['nome']
    if termos_lista:
        return termos_lista[0].upper()
    return None


def _coletar_base_local_pncp(ano, inicio, fim, termos_lista, codigos, filtros, progresso, cancelado):
    """
    Executa busca concreta item a item em `instance/base_mercado_pncp.db`
    para o período `[inicio, fim]`.
    """
    from . import pca as pca_mod

    if not os.path.isfile(DB_PNCP_LOCAL):
        return None, 0, ['Base local PNCP não encontrada em instance/base_mercado_pncp.db.'], {}

    seg_padrao = pca_mod.obter_segmento_padrao(
        filtros.get('segmento_padrao') or filtros.get('segmento_nome')
    )
    natureza = (filtros.get('natureza') or 'todos').strip().lower()
    if natureza not in ('material', 'servico') and seg_padrao:
        natureza = (seg_padrao.get('tipo') or 'todos').strip().lower()

    classes_alvo = set()
    if seg_padrao:
        for c in (seg_padrao.get('classes') or []):
            ci = _inteiro_ou_none(c)
            if ci is not None:
                classes_alvo.add(ci)

    pdms_alvo = set()
    catserv_alvo = set()
    if not seg_padrao and codigos:
        for c in codigos:
            cod_val = str(c.get('codigo') or '').strip()
            if not cod_val:
                continue
            if c.get('tipo') == 'Material':
                pdms_alvo.add(cod_val)
            elif c.get('tipo') == 'Serviço':
                ci = _inteiro_ou_none(cod_val)
                if ci is not None:
                    catserv_alvo.add(ci)

    frases_fts = []
    if seg_padrao:
        frases_fts.extend(seg_padrao.get('termos_pca') or [])
        frases_fts.extend(seg_padrao.get('termos_busca') or [])
    else:
        frases_fts.extend(termos_lista or [])

    termo_adicional = (filtros.get('termo_adicional') or '').strip()
    if termo_adicional:
        frases_fts.append(termo_adicional)

    exclusoes_re = _compilar_padroes((seg_padrao or {}).get('exclusoes') or [])
    termos_positivos_re = _compilar_padroes((seg_padrao or {}).get('termos_pca') or [])
    gatilhos_re = _compilar_padroes((seg_padrao or {}).get('gatilhos') or [])

    # Lista ordenada por especificidade (mais longo primeiro) para rotular itens sem PDM
    termos_especificos_re = []
    if seg_padrao:
        candidatos_rotulo = [
            (norm.upper(), rx)
            for norm, rx in termos_positivos_re
            if norm not in _TERMOS_GENERICOS_SEGMENTO
        ]
        candidatos_rotulo.sort(key=lambda par: len(par[0]), reverse=True)
        termos_especificos_re = candidatos_rotulo

    termos_usuario_tokens = [
        [tok for tok in _normalizar_busca(t).split() if len(tok) >= 3]
        for t in (termos_lista or [])
        if _normalizar_busca(t)
    ]

    ufs_filtro = sorted({u.upper() for u in (filtros.get('ufs') or []) if u})
    mat_serv_sql = 'M' if natureza == 'material' else ('S' if natureza == 'servico' else '')

    conn = None
    registros = []
    erros = []
    descartados_expurgo = 0
    total_candidatos = 0

    try:
        conn = sqlite3.connect(DB_PNCP_LOCAL, timeout=60)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=60000')

        progresso('Consultando base local PNCP (%d) — buscando itens do segmento...' % ano,
                  etapas_feitas=1, etapas_total=3)

        ids_candidatos = set()

        # 1) Candidatos por Classes CATMAT oficiais do segmento (via idx_itens_classe)
        if classes_alvo and not (cancelado and cancelado.is_set()):
            placeholders = ','.join('?' for _ in classes_alvo)
            sql_cls = (
                f'SELECT id_compra_item FROM itens_14133 '
                f'WHERE codigo_classe IN ({placeholders}) '
                f'AND tem_resultado = 1 '
                f'AND (data_resultado BETWEEN ? AND ? OR data_inclusao BETWEEN ? AND ?) '
            )
            params_cls = list(classes_alvo) + [inicio, fim, inicio, fim]
            if mat_serv_sql:
                sql_cls += 'AND material_ou_servico = ? '
                params_cls.append(mat_serv_sql)
            sql_cls += 'LIMIT ?'
            params_cls.append(MAX_CANDIDATOS_LOCAL)
            for row in conn.execute(sql_cls, params_cls):
                ids_candidatos.add(row['id_compra_item'])

        # 2) Candidatos por PDM/CATSERV (quando busca livre sem segmento padrão)
        if pdms_alvo and len(ids_candidatos) < MAX_CANDIDATOS_LOCAL:
            placeholders = ','.join('?' for _ in pdms_alvo)
            sql_pdm = (
                f'SELECT id_compra_item FROM itens_14133 '
                f'WHERE codigo_pdm IN ({placeholders}) '
                f'AND tem_resultado = 1 '
                f'AND (data_resultado BETWEEN ? AND ? OR data_inclusao BETWEEN ? AND ?) '
                f'LIMIT ?'
            )
            for row in conn.execute(sql_pdm, list(pdms_alvo) + [inicio, fim, inicio, fim, MAX_CANDIDATOS_LOCAL]):
                ids_candidatos.add(row['id_compra_item'])

        if catserv_alvo and len(ids_candidatos) < MAX_CANDIDATOS_LOCAL:
            placeholders = ','.join('?' for _ in catserv_alvo)
            sql_srv = (
                f'SELECT id_compra_item FROM itens_14133 '
                f'WHERE cod_item_catalogo IN ({placeholders}) '
                f'AND tem_resultado = 1 '
                f'AND (data_resultado BETWEEN ? AND ? OR data_inclusao BETWEEN ? AND ?) '
                f'LIMIT ?'
            )
            for row in conn.execute(sql_srv, list(catserv_alvo) + [inicio, fim, inicio, fim, MAX_CANDIDATOS_LOCAL]):
                ids_candidatos.add(row['id_compra_item'])

        # 3) Candidatos por busca textual indexada FTS5 (`itens_fts`)
        query_fts = _montar_query_fts(frases_fts)
        if query_fts and len(ids_candidatos) < MAX_CANDIDATOS_LOCAL and not (cancelado and cancelado.is_set()):
            try:
                sql_fts = (
                    'SELECT i.id_compra_item '
                    'FROM itens_fts f '
                    'JOIN itens_14133 i ON i.id_compra_item = f.id_compra_item '
                    'WHERE itens_fts MATCH ? '
                    'AND i.tem_resultado = 1 '
                    'AND (i.data_resultado BETWEEN ? AND ? OR i.data_inclusao BETWEEN ? AND ?) '
                )
                params_fts = [query_fts, inicio, fim, inicio, fim]
                if mat_serv_sql:
                    sql_fts += 'AND i.material_ou_servico = ? '
                    params_fts.append(mat_serv_sql)
                sql_fts += 'LIMIT ?'
                params_fts.append(MAX_CANDIDATOS_LOCAL - len(ids_candidatos))
                for row in conn.execute(sql_fts, params_fts):
                    ids_candidatos.add(row['id_compra_item'])
            except sqlite3.OperationalError as exc:
                logger.warning('Aviso FTS5 na consulta local (%s): %s', ano, exc)

        total_candidatos = len(ids_candidatos)
        progresso(
            'Cruzando %d item(ns) com resultados homologados (%d)...' % (total_candidatos, ano),
            etapas_feitas=2,
            etapas_total=3,
        )

        if not ids_candidatos:
            return [], 0, erros, {'candidatos': 0, 'expurgados': 0}

        lista_ids = list(ids_candidatos)
        for idx in range(0, len(lista_ids), CHUNK_SQL_IDS):
            if cancelado and cancelado.is_set():
                break
            bloco_ids = lista_ids[idx:idx + CHUNK_SQL_IDS]
            placeholders = ','.join('?' for _ in bloco_ids)

            sql_join = f"""
                SELECT
                    i.id_compra_item,
                    i.id_compra,
                    COALESCE(NULLIF(r.numero_controle_pncp, ''), i.numero_controle_pncp) AS numero_controle_pncp,
                    COALESCE(NULLIF(r.orgao_cnpj, ''), i.orgao_cnpj) AS orgao_cnpj,
                    COALESCE(NULLIF(r.unidade_codigo, ''), i.unidade_codigo) AS unidade_codigo,
                    i.numero_item_pncp,
                    i.material_ou_servico,
                    i.codigo_classe,
                    i.codigo_pdm,
                    i.nome_pdm,
                    i.cod_item_catalogo,
                    i.descricao_resumida,
                    i.descricao_detalhada,
                    i.unidade_medida,
                    i.quantidade AS item_quantidade_estimada,
                    i.valor_unitario_estimado,
                    i.valor_total_estimado,
                    i.situacao_item,
                    i.data_inclusao,
                    i.data_resultado AS item_data_resultado,
                    i.quantidade_resultado,
                    i.valor_unitario_resultado,
                    i.valor_total_resultado,
                    i.cod_fornecedor,
                    i.nome_fornecedor AS item_nome_fornecedor,
                    r.chave_resultado,
                    r.uf,
                    r.ni_fornecedor,
                    r.nome_fornecedor AS res_nome_fornecedor,
                    r.porte_fornecedor,
                    r.quantidade_homologada,
                    r.valor_unitario_homologado,
                    r.valor_total_homologado,
                    r.situacao_nome,
                    r.data_resultado AS res_data_resultado
                FROM itens_14133 i
                LEFT JOIN resultados_14133 r ON r.id_compra_item = i.id_compra_item
                WHERE i.id_compra_item IN ({placeholders})
            """
            params_join = list(bloco_ids)
            if ufs_filtro:
                uf_ph = ','.join('?' for _ in ufs_filtro)
                sql_join += f' AND UPPER(COALESCE(r.uf, "")) IN ({uf_ph})'
                params_join.extend(ufs_filtro)

            for row in conn.execute(sql_join, params_join):
                data_ref = (
                    _data(row['res_data_resultado'])
                    or _data(row['item_data_resultado'])
                    or _data(row['data_inclusao'])
                )
                if not data_ref or not (inicio <= data_ref <= fim):
                    continue

                situacao = _texto(row['situacao_nome']) or _texto(row['situacao_item']) or 'Homologado'
                sit_norm = _normalizar_busca(situacao)
                if any(inv in sit_norm for inv in _SITUACOES_INVALIDAS):
                    descartados_expurgo += 1
                    continue

                qtd = _numero(row['quantidade_homologada'])
                if qtd is None:
                    qtd = _numero(row['quantidade_resultado'])
                unit = _numero(row['valor_unitario_homologado'])
                if unit is None:
                    unit = _numero(row['valor_unitario_resultado'])
                v_total = _numero(row['valor_total_homologado'])
                if v_total is None:
                    v_total = _numero(row['valor_total_resultado'])
                if (v_total is None or v_total <= 0) and qtd and unit:
                    v_total = round(qtd * unit, 2)
                if v_total is None or v_total <= 0:
                    descartados_expurgo += 1
                    continue

                desc_res = _texto(row['descricao_resumida'], 500) or _texto(row['nome_pdm'], 300) or ''
                desc_det = _texto(row['descricao_detalhada'], 800) or desc_res
                nome_pdm = _texto(row['nome_pdm'], 200) or ''
                texto_item_norm = _normalizar_busca(f'{desc_res} {desc_det} {nome_pdm}')

                mat_serv = (row['material_ou_servico'] or '').strip().upper()
                cod_cls_item = _inteiro_ou_none(row['codigo_classe'])

                if not _item_passa_expurgo(
                    texto_item_norm=texto_item_norm,
                    mat_serv=mat_serv,
                    natureza=natureza,
                    tem_segmento_padrao=bool(seg_padrao),
                    termos_positivos_re=termos_positivos_re,
                    gatilhos_re=gatilhos_re,
                    exclusoes_re=exclusoes_re,
                    termos_usuario_tokens=termos_usuario_tokens,
                ):
                    descartados_expurgo += 1
                    continue

                num_ctrl = _texto(row['numero_controle_pncp'])
                orgao_cnpj = _limpar_cnpj(row['orgao_cnpj'])
                chave_res = _texto(row['chave_resultado']) or _texto(row['id_compra_item'])
                tipo_cat = 'Material' if mat_serv == 'M' else ('Serviço' if mat_serv == 'S' else 'PNCP')
                fornecedor_nome = _texto(row['res_nome_fornecedor']) or _texto(row['item_nome_fornecedor'])
                fornecedor_cnpj = _limpar_cnpj(row['ni_fornecedor'] or row['cod_fornecedor'])
                rotulo_produto = _inferir_rotulo_produto(
                    nome_pdm=nome_pdm,
                    desc_res=desc_res,
                    texto_item_norm=texto_item_norm,
                    termos_especificos_re=termos_especificos_re,
                    seg_padrao=seg_padrao,
                    termos_lista=termos_lista,
                )

                registros.append({
                    'ano': int(data_ref[:4]),
                    'chave': 'L:' + chave_res,
                    'fonte': 'base_local_pncp',
                    'data': data_ref,
                    'orgao': _nome_orgao_por_cnpj(orgao_cnpj),
                    'cnpj_orgao': orgao_cnpj or None,
                    'unidade': ('UASG %s' % row['unidade_codigo']) if row['unidade_codigo'] else None,
                    'codigo_uasg': _texto(row['unidade_codigo']),
                    'uf': (_texto(row['uf']) or '').upper()[:2] or None,
                    'municipio': None,
                    'codigo_municipio': None,
                    'numero_contratacao': _texto(row['id_compra']) or num_ctrl,
                    'numero_controle_pncp': num_ctrl,
                    'modalidade': 'Lei 14.133/2021 (PNCP)',
                    'modalidade_codigo': None,
                    'modalidade_grupo': 'Não informada',
                    'forma': None,
                    'poder': None,
                    'esfera': None,
                    'descricao_item': desc_res or 'Item homologado',
                    'descricao_detalhada': desc_det,
                    'codigo_catalogo': _inteiro_ou_none(row['cod_item_catalogo']),
                    'tipo_catalogo': tipo_cat,
                    'pdm_codigo': _texto(row['codigo_pdm']),
                    'pdm_nome': rotulo_produto,
                    'classe_codigo': cod_cls_item,
                    'classe_nome': seg_padrao['nome'] if seg_padrao else None,
                    'quantidade': qtd,
                    'unidade_fornecimento': _texto(row['unidade_medida']) or 'UN',
                    'valor_unitario': round(unit, 4) if unit is not None else None,
                    'valor_total': round(v_total, 2),
                    'fornecedor': fornecedor_nome,
                    'cnpj_fornecedor': fornecedor_cnpj or None,
                    'porte_fornecedor': _texto(row['porte_fornecedor']),
                    'marca': None,
                    'situacao': situacao,
                    'link': link_pncp(num_ctrl, tipo_doc='edital'),
                    'objeto': desc_det,
                    'dados_extra': None,
                    '_est_qtd': _numero(row['item_quantidade_estimada']),
                    '_est_unit': _numero(row['valor_unitario_estimado']),
                    '_est_total': _numero(row['valor_total_estimado']),
                })

        progresso(
            'Base local PNCP (%d): %d item(ns) reais homologados confirmados.' % (ano, len(registros)),
            etapas_feitas=3,
            etapas_total=3,
        )
        return registros, total_candidatos, erros, {
            'candidatos': total_candidatos,
            'expurgados': descartados_expurgo,
        }
    except Exception as exc:
        logger.exception('Erro ao consultar base local PNCP (%s)', ano)
        return None, 0, ['Erro na consulta local PNCP: %s' % str(exc)[:180]], {}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# ENTRADA PRINCIPAL DE COLETA POR ANO
# ---------------------------------------------------------------------------
def coletar_ano(consulta_id, ano, codigos, filtros, inicio, fim, ao_progresso=None,
                cancelado=None, orcamento=None, termo=None):
    """
    Executa a coleta concreta de um ano diretamente na base local homologada
    `instance/base_mercado_pncp.db`, aplicando expurgo rigoroso item a item
    e isolamento automático de anomalias de digitação/casas decimais do PNCP.
    """
    orcamento = orcamento or Orcamento()
    avisos = []
    erros = []

    termo_bruto = (termo or filtros.get('termo') or '').strip()
    termos_lista = [t.strip() for t in termo_bruto.split(',') if t.strip()][:8]

    def progresso(mensagem, **extra):
        if ao_progresso:
            ao_progresso({'mensagem': mensagem, **extra})

    brutos, total_cand, erros_local, stats_local = _coletar_base_local_pncp(
        ano=ano,
        inicio=inicio,
        fim=fim,
        termos_lista=termos_lista,
        codigos=codigos,
        filtros=filtros,
        progresso=progresso,
        cancelado=cancelado,
    )

    if brutos is None:
        erros.extend(erros_local)
        brutos = []
    else:
        erros.extend(erros_local)

    mesclados = mesclar(brutos)
    filtrados, descartes = aplicar_filtros(mesclados, filtros, inicio, fim)

    anomalias_isoladas = _marcar_anomalias_pncp(filtrados, filtros=filtros)
    descartes['valor_atipico'] = anomalias_isoladas
    ativos_count = sum(1 for r in filtrados if not r.get('descartado'))

    expurgados = int((stats_local or {}).get('expurgados') or 0)
    if expurgados > 0:
        avisos.append(
            '%d item(ns) fora do segmento/tipo ou sem homologação válida foram expurgados item a item.'
            % expurgados
        )
    if anomalias_isoladas > 0:
        avisos.append(
            '%d registro(s) com indício de erro de digitação/casas decimais no PNCP foram isolados automaticamente '
            '(disponíveis em "Somente descartados" para auditoria ou restauração).'
            % anomalias_isoladas
        )

    meta = {
        'modo_coleta': 'base_local_pncp',
        'brutos': len(brutos),
        'apos_deduplicacao': len(mesclados),
        'ativos': ativos_count,
        'anomalias_isoladas': anomalias_isoladas,
        'fontes': {'base_local_pncp': ativos_count},
        'descartes': descartes,
        'expurgados_item_a_item': expurgados,
        'candidatos_avaliados': total_cand,
        'requisicoes': 0,
        'erros': erros[:8],
        'avisos': avisos,
        'filtro_uf_servidor': bool(filtros.get('ufs')),
        'inclui_14133': True,
        'usar_catalogo': False,
    }

    return {
        'registros': filtrados,
        'total_api': total_cand,
        'parcial': False,
        'erro': '; '.join(erros[:2]) if erros and not filtrados else None,
        'meta': meta,
    }