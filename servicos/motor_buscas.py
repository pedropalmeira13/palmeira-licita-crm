import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import requests
from flask import session
from requests.adapters import HTTPAdapter

from drive_service import criar_pasta_drive
from servico_pncp import HEADERS_PNCP, buscar_licitacoes_pncp

REGIOES_UFS = {
    'Norte': {'AC', 'AP', 'AM', 'PA', 'RO', 'RR', 'TO'},
    'Nordeste': {'AL', 'BA', 'CE', 'MA', 'PB', 'PE', 'PI', 'RN', 'SE'},
    'Centro-Oeste': {'DF', 'GO', 'MT', 'MS'},
    'Sudeste': {'ES', 'MG', 'RJ', 'SP'},
    'Sul': {'PR', 'RS', 'SC'},
}

# Mantido para compatibilidade com servicos/motor_oportunidades.py (Monitoramento)
TERMOS_INDICIO_ME_EPP = (
    'exclusiva me',
    'exclusivo me',
    'exclusiva para me',
    'exclusivo para me',
    'exclusiva mei',
    'exclusivo mei',
    'exclusiva epp',
    'exclusivo epp',
    'me/epp',
    'me / epp',
    'mei/me/epp',
    'microempresa',
    'empresa de pequeno porte',
    'microempreendedor individual',
    'lc 123',
    'lei complementar 123',
    'lei complementar n 123',
    'art. 48',
    'artigo 48',
    'cota reservada',
    'participacao exclusiva',
)

STOPWORDS_TERMO = {
    'de', 'da', 'do', 'das', 'dos', 'para', 'com', 'sem', 'em', 'no', 'na',
    'nos', 'nas', 'por', 'ao', 'aos', 'e', 'ou', 'um', 'uma',
}

STATUS_DESCARTAR = (
    'cancelad',
    'anulad',
    'revogad',
    'suspens',
    'fracassad',
    'desert',
    'encerrad',
)

URL_PNCP_SEARCH = 'https://pncp.gov.br/api/search/'
MAX_TERMOS_CONSULTA = 20
MAX_WORKERS_PNCP = 5
LOTE_ALVO_RADAR = 20
MAX_PAGINAS_POR_LOTE = 4

_thread_local = threading.local()


def _obter_sessao_http():
    """Retorna uma requests.Session persistente e thread-safe por worker."""
    sess = getattr(_thread_local, 'pncp_session', None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10)
        sess.mount('https://', adapter)
        sess.mount('http://', adapter)
        sess.headers.update(HEADERS_PNCP)
        _thread_local.pncp_session = sess
    return sess


def _consultar_pncp_search_sessao(termo, pagina=1, tam_pagina=50,
                                  status='recebendo_proposta', uf=None, timeout=18):
    """Consulta /api/search/ usando Session persistente com tratamento seguro."""
    params = {
        'q': (termo or '').strip(),
        'tipos_documento': 'edital',
        'pagina': int(pagina or 1),
        'tam_pagina': max(1, min(100, int(tam_pagina or 50))),
    }
    if status:
        params['status'] = status
    if uf and len(str(uf).strip()) == 2:
        params['uf'] = str(uf).strip().upper()

    try:
        sess = _obter_sessao_http()
        resp = sess.get(URL_PNCP_SEARCH, params=params, timeout=timeout)
        if resp.status_code == 200:
            if not resp.text or not resp.text.strip():
                return {'items': [], 'total': 0}
            return resp.json()
        if resp.status_code == 204:
            return {'items': [], 'total': 0}
        print(f"PNCP Search HTTP {resp.status_code} (termo='{termo}', pag={pagina}): {resp.text[:160]}")
        return None
    except requests.exceptions.Timeout:
        print(f"Timeout PNCP Search (termo='{termo}', pag={pagina}) após {timeout}s.")
        return None
    except requests.exceptions.ConnectionError as e:
        print(f"Falha de conexão PNCP Search (termo='{termo}'): {e}")
        return None
    except Exception as e:
        print(f"Erro inesperado PNCP Search (termo='{termo}'): {e}")
        return None


def sanitizar_nome(nome):
    """Remove caracteres inválidos para criação de pastas no Google Drive/Windows."""
    if not nome:
        return "S_N"
    return re.sub(r'[<>:"/\\|?*]', '', str(nome)).strip()


def normalizar_texto(texto):
    """Remove acentos, aspas e espaços extras para comparação segura."""
    if not texto:
        return ''
    s = unicodedata.normalize('NFD', str(texto))
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = s.lower().replace('"', ' ').replace("'", ' ')
    return re.sub(r'\s+', ' ', s).strip()


def _radical_simples(palavra):
    """Redução leve de plural/gênero para ampliação de busca."""
    p = normalizar_texto(palavra)
    if len(p) > 5 and p.endswith('oes'):
        return p[:-3] + 'ao'
    if len(p) > 4 and p.endswith('aes'):
        return p[:-3] + 'ao'
    if len(p) > 4 and p.endswith('ais'):
        return p[:-3] + 'al'
    if len(p) > 4 and p.endswith('eis'):
        return p[:-3] + 'el'
    if len(p) > 4 and p.endswith('ois'):
        return p[:-3] + 'ol'
    if len(p) > 4 and p.endswith('uis'):
        return p[:-3] + 'ul'
    if len(p) > 4 and p.endswith('ns'):
        return p[:-2] + 'm'
    if len(p) > 4 and p.endswith('s'):
        return p[:-1]
    return p


def _termo_bate_no_texto(termo_norm, texto_norm, string_exata=False):
    """
    Se string_exata=True, exige a expressão normalizada contínua no texto.
    Se string_exata=False (padrão), aceita também variação de plural/radical dos tokens.
    """
    if not termo_norm or not texto_norm:
        return False

    if termo_norm in texto_norm:
        return True

    if string_exata:
        return False

    tokens = [
        _radical_simples(t)
        for t in termo_norm.split()
        if len(t) >= 3 and t not in STOPWORDS_TERMO
    ]
    if not tokens:
        return False

    texto_radicais = {_radical_simples(w) for w in texto_norm.split() if len(w) >= 3}
    for rad in tokens:
        if rad in texto_radicais:
            continue
        if len(rad) >= 5 and any(tr.startswith(rad) or rad.startswith(tr) for tr in texto_radicais):
            continue
        return False
    return True


def dividir_termos(texto):
    """Divide string separada por vírgula, ponto e vírgula ou quebra de linha em lista limpa."""
    if not texto:
        return []
    partes = re.split(r'[,;\n]+', str(texto))
    resultado, vistos = [], set()
    for p in partes:
        limpo = p.strip().strip('"').strip("'").strip()
        chave = normalizar_texto(limpo)
        if limpo and chave and chave not in vistos:
            vistos.add(chave)
            resultado.append(limpo)
    return resultado


def obter_segmentos_cliente(db, cliente_id, cliente_dict=None):
    """
    Carrega os segmentos cadastrados em cliente_segmentos (ativos e inativos),
    com fallback para palavras_chave / palavras_chave_servicos de clientes.
    """
    segmentos = []
    if not cliente_id:
        return segmentos

    try:
        rows = db.execute(
            """
            SELECT id, cliente_id, nome, cnaes_relacionados, ativo,
                   palavras_materiais, codigos_pdm, palavras_servicos, codigos_servico
            FROM cliente_segmentos
            WHERE cliente_id = ?
            ORDER BY ativo DESC, id ASC
            """,
            (cliente_id,)
        ).fetchall()
        for r in rows:
            item = dict(r)
            mat = dividir_termos(item.get('palavras_materiais'))
            serv = dividir_termos(item.get('palavras_servicos'))
            tipo = 'Material' if mat and not serv else ('Serviço' if serv and not mat else 'Misto')
            item['lista_materiais'] = mat
            item['lista_servicos'] = serv
            item['todos_termos'] = mat + [
                s for s in serv if normalizar_texto(s) not in {normalizar_texto(m) for m in mat}
            ]
            item['tipo_segmento'] = tipo
            segmentos.append(item)
    except Exception as e:
        print(f"Aviso ao ler cliente_segmentos: {e}")

    if not segmentos and cliente_dict:
        mat = dividir_termos(cliente_dict.get('palavras_chave'))
        serv = dividir_termos(cliente_dict.get('palavras_chave_servicos'))
        if mat or serv:
            segmentos.append({
                'id': 0,
                'cliente_id': cliente_id,
                'nome': 'Perfil Geral do Cadastro',
                'cnaes_relacionados': cliente_dict.get('cnaes_interesse') or '',
                'ativo': 1,
                'palavras_materiais': ', '.join(mat),
                'codigos_pdm': '',
                'palavras_servicos': ', '.join(serv),
                'codigos_servico': '',
                'lista_materiais': mat,
                'lista_servicos': serv,
                'todos_termos': mat + [
                    s for s in serv if normalizar_texto(s) not in {normalizar_texto(m) for m in mat}
                ],
                'tipo_segmento': 'Material' if mat and not serv else ('Serviço' if serv and not mat else 'Misto'),
            })

    return segmentos


def avaliar_indicio_me_epp(item):
    """
    Mantida para compatibilidade com servicos/motor_oportunidades.py (Monitoramento).
    Não utilizada como filtro no Radar de Oportunidades.
    """
    margem = (
        item.get('tipoMargemPreferencia')
        or item.get('tipo_margem_preferencia')
        or ''
    )
    if margem:
        margem_norm = normalizar_texto(margem)
        if any(k in margem_norm for k in ('me', 'epp', 'mei', 'microempresa', 'pequeno porte')):
            return True, f"Margem/Benefício informado no PNCP: {margem}"

    texto_busca = normalizar_texto(
        f"{item.get('objetoCompra') or ''} {item.get('informacaoComplementar') or ''}"
    )
    for gatilho in TERMOS_INDICIO_ME_EPP:
        if gatilho in texto_busca:
            return True, f"Indício no objeto/edital ('{gatilho}')"

    return False, ''


def _parse_data_pncp(valor):
    """
    Converte datas ISO retornadas pelo PNCP em (datetime_naive, tem_hora).
    Retorna (None, False) quando vazia ou inválida.
    """
    if not valor:
        return None, False
    txt = str(valor).strip()
    if not txt:
        return None, False

    limpo = re.sub(r'(Z|[+-]\d{2}:?\d{2})$', '', txt)
    limpo = limpo.replace(' ', 'T')
    limpo = re.sub(r'\.\d+$', '', limpo)

    for fmt, tem_hora in (
        ('%Y-%m-%dT%H:%M:%S', True),
        ('%Y-%m-%dT%H:%M', True),
        ('%Y-%m-%d', False),
        ('%d/%m/%Y', False),
    ):
        try:
            return datetime.strptime(limpo[:19] if tem_hora else limpo[:10], fmt), tem_hora
        except ValueError:
            continue
    return None, False


def _avaliar_prazo_e_urgencia(data_encerramento_str, agora=None):
    """
    Verifica se o edital está vencido e calcula dias_restantes + nível de urgência.
    Retorna (esta_vencido, dias_restantes, urgencia).
    """
    agora = agora or datetime.now()
    dt_fim, tem_hora = _parse_data_pncp(data_encerramento_str)
    if dt_fim is None:
        return False, None, ''

    if tem_hora:
        if dt_fim < agora:
            return True, -1, 'vencida'
    else:
        if dt_fim.date() < agora.date():
            return True, -1, 'vencida'

    dias = (dt_fim.date() - agora.date()).days
    if dias <= 2:
        urgencia = 'critica'
    elif dias <= 5:
        urgencia = 'atencao'
    else:
        urgencia = 'normal'

    return False, dias, urgencia


def _edital_cancelado_ou_invalido(raw):
    """Retorna True se o registro vier sinalizado como cancelado/anulado/revogado/suspenso."""
    cancelado_flag = raw.get('cancelado')
    if cancelado_flag is True or str(cancelado_flag).strip().lower() == 'true':
        return True

    situacao = normalizar_texto(
        raw.get('situacaoCompraNome')
        or raw.get('situacao_nome')
        or raw.get('situacao')
        or ''
    )
    if situacao and any(st in situacao for st in STATUS_DESCARTAR):
        return True

    return False


def _extrair_sequencial_e_url_pncp(cnpj, ano, sequencial, numero_compra, numero_controle, item_url):
    """Monta a URL canônica do edital no portal PNCP."""
    cnpj_limpo = re.sub(r'\D', '', str(cnpj or ''))
    ano_str = str(ano or '').strip()
    seq_str = str(sequencial or '').strip()

    if not seq_str and numero_controle and '-' in str(numero_controle) and '/' in str(numero_controle):
        try:
            esquerda, ano_ctrl = str(numero_controle).strip().rsplit('/', 1)
            partes = esquerda.split('-')
            if len(partes) >= 3 and partes[2].isdigit():
                seq_str = str(int(partes[2]))
            if not ano_str:
                ano_str = ano_ctrl
            if not cnpj_limpo and partes[0].isdigit():
                cnpj_limpo = partes[0]
        except Exception:
            pass

    if not seq_str and item_url:
        m = re.search(r'/(?:editais|compras)/(\d+)/(\d+)/(\d+)', str(item_url))
        if m:
            cnpj_limpo = cnpj_limpo or m.group(1)
            ano_str = ano_str or m.group(2)
            seq_str = m.group(3)

    identificador = seq_str or str(numero_compra or '').strip()
    if cnpj_limpo and ano_str and identificador:
        return seq_str, f"https://pncp.gov.br/app/editais/{cnpj_limpo}/{ano_str}/{identificador}"
    if item_url:
        url_rel = str(item_url).strip()
        if url_rel.startswith('/'):
            return seq_str, f"https://pncp.gov.br{url_rel}"
        return seq_str, url_rel
    return seq_str, 'https://pncp.gov.br/app/editais'


def _normalizar_item_consulta(raw):
    """Padroniza registro vindo de /api/consulta/v1/contratacoes/proposta."""
    orgao = raw.get('orgaoEntidade') or {}
    unidade = raw.get('unidadeOrgao') or {}
    cnpj = orgao.get('cnpj') or ''
    ano = raw.get('anoCompra') or ''
    sequencial = raw.get('sequencialCompra')
    numero_compra = raw.get('numeroCompra') or ''
    numero_controle = raw.get('numeroControlePNCP') or ''

    seq_str, url_pncp = _extrair_sequencial_e_url_pncp(
        cnpj, ano, sequencial, numero_compra, numero_controle, None
    )

    return {
        'origem_api': 'consulta_proposta',
        'numeroControlePNCP': numero_controle,
        'numeroCompra': str(numero_compra or seq_str or ''),
        'sequencialCompra': str(seq_str or sequencial or ''),
        'anoCompra': str(ano or ''),
        'objetoCompra': (raw.get('objetoCompra') or '').strip(),
        'informacaoComplementar': (raw.get('informacaoComplementar') or '').strip(),
        'modalidadeNome': raw.get('modalidadeNome') or 'Licitação',
        'modoDisputaNome': raw.get('modoDisputaNome') or '',
        'valorTotalEstimado': float(raw.get('valorTotalEstimado') or 0.0),
        'dataPublicacaoPncp': raw.get('dataPublicacaoPncp') or '',
        'dataAberturaProposta': raw.get('dataAberturaProposta') or '',
        'dataEncerramentoProposta': raw.get('dataEncerramentoProposta') or '',
        'linkSistemaOrigem': raw.get('linkSistemaOrigem') or '',
        'url_pncp': url_pncp,
        'orgaoEntidade': {
            'cnpj': cnpj,
            'razaoSocial': orgao.get('razaoSocial') or 'Órgão não informado',
        },
        'unidadeOrgao': {
            'ufSigla': (unidade.get('ufSigla') or '').upper()[:2],
            'municipioNome': unidade.get('municipioNome') or '',
            'codigoIbge': str(unidade.get('codigoIbge') or ''),
            'nomeUnidade': unidade.get('nomeUnidade') or '',
        },
    }


def _normalizar_item_search(raw):
    """Padroniza registro vindo de https://pncp.gov.br/api/search/."""
    cnpj = raw.get('orgao_cnpj') or ''
    ano = raw.get('ano') or ''
    numero_sol = raw.get('numero_solicitacao') or ''
    numero_controle = raw.get('numero_controle_pncp') or ''
    item_url = raw.get('item_url') or ''

    seq_str, url_pncp = _extrair_sequencial_e_url_pncp(
        cnpj, ano, None, numero_sol, numero_controle, item_url
    )

    return {
        'origem_api': 'portal_search',
        'numeroControlePNCP': numero_controle,
        'numeroCompra': str(numero_sol or seq_str or ''),
        'sequencialCompra': str(seq_str or ''),
        'anoCompra': str(ano or ''),
        'objetoCompra': (raw.get('description') or raw.get('title') or '').strip(),
        'informacaoComplementar': (raw.get('informacao_complementar') or '').strip(),
        'modalidadeNome': raw.get('modalidade_licitacao_nome') or 'Edital',
        'modoDisputaNome': '',
        'valorTotalEstimado': float(raw.get('valor_total_estimado') or raw.get('valor_global') or 0.0),
        'dataPublicacaoPncp': raw.get('data_publicacao_pncp') or '',
        'dataAberturaProposta': raw.get('data_inicio_recebimento_propostas') or '',
        'dataEncerramentoProposta': raw.get('data_fim_recebimento_propostas') or '',
        'linkSistemaOrigem': '',
        'url_pncp': url_pncp,
        'orgaoEntidade': {
            'cnpj': cnpj,
            'razaoSocial': raw.get('orgao_nome') or 'Órgão não informado',
        },
        'unidadeOrgao': {
            'ufSigla': (raw.get('uf') or '').upper()[:2],
            'municipioNome': raw.get('municipio_nome') or '',
            'codigoIbge': str(raw.get('codigo_ibge') or ''),
            'nomeUnidade': raw.get('unidade_nome') or '',
        },
    }


def _resolver_ufs_permitidas(escopo_geo, regioes_sel, ufs_sel, municipios_sel, cliente):
    """
    Resolve o conjunto de UFs permitidas com base na escolha explícita da tela.
    Retorna None quando o escopo for Brasil inteiro.
    """
    escopo = (escopo_geo or 'brasil').strip().lower()
    if escopo == 'brasil':
        return None

    ufs = set()
    if escopo == 'regioes':
        for reg in regioes_sel or []:
            ufs.update(REGIOES_UFS.get(reg, set()))
    elif escopo == 'ufs':
        for uf in ufs_sel or []:
            u = str(uf).strip().upper()
            if len(u) == 2:
                ufs.add(u)
    elif escopo == 'municipios':
        for mun in municipios_sel or []:
            uf_m = str(mun.get('uf') or '').strip().upper()
            if len(uf_m) == 2:
                ufs.add(uf_m)

    if not ufs and escopo == 'cliente' and cliente:
        raio = cliente.get('raio_prioritario') or cliente.get('regioes_interesse') or ''
        if 'brasil' in normalizar_texto(raio):
            return None
        for parte in re.split(r'[,;/\s]+', str(raio)):
            u = parte.strip().upper()
            if len(u) == 2 and u.isalpha():
                ufs.add(u)

    return ufs if ufs else None


def _resolver_termos_busca(segmentos, segmento_id, termo_custom):
    """
    Define a lista de termos a pesquisar e o rótulo do segmento ativo na consulta.
    - Se termo_custom vier preenchido, usa exatamente os termos digitados (separados por vírgula).
    - Se termo_custom estiver vazio e houver segmento selecionado, usa todos os termos do segmento.
    - Se não houver cliente/segmentos e termo_custom estiver vazio, retorna lista vazia (busca aberta).
    """
    termo_editado = (termo_custom or '').strip()
    seg_escolhido = None

    if segmento_id and str(segmento_id).isdigit() and int(segmento_id) > 0:
        seg_id_int = int(segmento_id)
        seg_escolhido = next((s for s in segmentos if s['id'] == seg_id_int), None)

    if termo_editado:
        termos = dividir_termos(termo_editado)
        nome_seg = seg_escolhido['nome'] if seg_escolhido else 'Busca livre'
        return termos, nome_seg

    if seg_escolhido:
        return seg_escolhido['todos_termos'], seg_escolhido['nome']

    if segmentos:
        termos, vistos = [], set()
        for seg in segmentos:
            if not seg.get('ativo'):
                continue
            for t in seg.get('todos_termos') or []:
                chave = normalizar_texto(t)
                if chave and chave not in vistos:
                    vistos.add(chave)
                    termos.append(t)
        return termos, 'Todos os segmentos ativos'

    return [], 'Busca livre'


def _coletar_pagina_pncp(termos_consulta, pagina_api, ufs_permitidas, codigos_ibge_permitidos):
    """
    Executa a coleta de uma página específica no PNCP:
    - Com termos: dispara requisições paralelas (ThreadPoolExecutor) em /api/search/.
    - Sem termos (ou fallback total de /api/search/): consulta /v1/contratacoes/proposta.
    Retorna (lista_itens_com_raw, fontes, avisos, tem_mais_na_api).
    """
    coletados = []
    fontes = []
    avisos = []
    tem_mais = False

    if termos_consulta:
        ufs_para_consulta = (
            sorted(ufs_permitidas)
            if (ufs_permitidas and len(ufs_permitidas) <= 3)
            else [None]
        )
        tarefas = [(termo, uf_q) for termo in termos_consulta for uf_q in ufs_para_consulta]
        sucesso_search = False

        workers = min(MAX_WORKERS_PNCP, max(1, len(tarefas)))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futuros = {
                executor.submit(
                    _consultar_pncp_search_sessao,
                    termo,
                    pagina_api,
                    50,
                    'recebendo_proposta',
                    uf_q,
                    18,
                ): (termo, uf_q)
                for termo, uf_q in tarefas
            }
            for fut in as_completed(futuros):
                termo_orig, _ = futuros[fut]
                try:
                    resp = fut.result()
                except Exception as exc:
                    print(f"Erro em worker PNCP Search (termo='{termo_orig}'): {exc}")
                    resp = None

                if resp and isinstance(resp.get('items'), list):
                    sucesso_search = True
                    itens_p = resp['items']
                    for raw in itens_p:
                        coletados.append((raw, _normalizar_item_search(raw), termo_orig))
                    if len(itens_p) >= 50:
                        tem_mais = True

        if sucesso_search:
            fontes.append('Portal PNCP (/api/search/)')
        else:
            avisos.append('Busca textual do portal PNCP oscilou; tentando endpoint de consulta.')

    if not coletados and not fontes:
        agora = datetime.now()
        hoje_str = agora.strftime('%Y%m%d')
        daqui_30_dias = (agora + timedelta(days=30)).strftime('%Y%m%d')
        uf_unica = next(iter(ufs_permitidas)) if (ufs_permitidas and len(ufs_permitidas) == 1) else None
        ibge_unico = next(iter(codigos_ibge_permitidos)) if len(codigos_ibge_permitidos) == 1 else None

        dados_api = buscar_licitacoes_pncp(
            data_inicial=hoje_str,
            data_final=daqui_30_dias,
            pagina=pagina_api,
            tamanho_pagina=50,
            uf=uf_unica,
            codigo_municipio_ibge=ibge_unico,
            timeout=18,
        )
        if dados_api and isinstance(dados_api.get('data'), list):
            fontes.append('API Consulta PNCP (/v1/contratacoes/proposta)')
            itens_d = dados_api['data']
            for raw in itens_d:
                coletados.append((raw, _normalizar_item_consulta(raw), None))
            if len(itens_d) >= 50:
                tem_mais = True
        elif not avisos:
            avisos.append('O servidor do PNCP demorou a responder (timeout/instabilidade). Tente novamente em instantes.')

    return coletados, fontes, avisos, tem_mais


def varrer_oportunidades_cliente(cliente, db, filtros=None):
    """
    Busca oportunidades abertas no PNCP continuando exatamente da página API
    onde a consulta anterior parou (pagina_api_inicio), suportando:
    - Modo com cliente ou Modo Busca Livre (cliente=None);
    - Busca multi-termo paralela (até 20 termos) com consolidação de termos_match;
    - Descarte automático de editais cancelados ou com prazo encerrado;
    - Acúmulo automático de páginas da API até formar um lote útil quando houver
      filtros restritivos (UF/município/valor);
    - Cálculo de dias_restantes e urgencia para cada edital.
    """
    filtros = filtros or {}
    cliente_dict = dict(cliente) if cliente else None
    segmentos = (
        obter_segmentos_cliente(db, cliente_dict['id'], cliente_dict)
        if (cliente_dict and cliente_dict.get('id'))
        else []
    )

    segmento_id = filtros.get('segmento_id', 'todos_ativos')
    termo_custom = filtros.get('termo_pesquisa', '')
    escopo_geo = filtros.get('escopo_geo', 'brasil')
    regioes_sel = filtros.get('regioes') or []
    ufs_sel = filtros.get('ufs') or []
    municipios_sel = filtros.get('municipios') or []
    ignorar_valor = bool(filtros.get('ignorar_valor')) or (cliente_dict is None)
    string_exata = bool(filtros.get('string_exata'))
    pagina_api_inicio = max(1, int(filtros.get('pagina_api_inicio') or 1))
    chaves_ja_vistas = set(filtros.get('chaves_ja_vistas') or [])

    termos, nome_segmento = _resolver_termos_busca(segmentos, segmento_id, termo_custom)
    termos_consulta = termos[:MAX_TERMOS_CONSULTA]
    ufs_permitidas = _resolver_ufs_permitidas(
        escopo_geo, regioes_sel, ufs_sel, municipios_sel, cliente_dict
    )
    codigos_ibge_permitidos = {
        str(m.get('codigo_ibge')).strip()
        for m in municipios_sel
        if m.get('codigo_ibge')
    }
    nomes_mun_permitidos = {
        (normalizar_texto(m.get('nome')), str(m.get('uf') or '').strip().upper())
        for m in municipios_sel
        if m.get('nome')
    }
    nomes_mun_simples = {
        normalizar_texto(m.get('nome'))
        for m in municipios_sel
        if m.get('nome')
    }

    raio_inviavel = set()
    valor_minimo = 0.0
    valor_maximo = 0.0
    if cliente_dict:
        raio_inviavel = {
            u.strip().upper()
            for u in str(cliente_dict.get('raio_inviavel') or '').split(',')
            if len(u.strip()) == 2
        }
        if not ignorar_valor:
            valor_minimo = float(cliente_dict.get('valor_minimo') or 0.0)
            valor_maximo = float(cliente_dict.get('valor_maximo') or 0.0)

    termos_norm = [normalizar_texto(t) for t in termos_consulta if normalizar_texto(t)]
    vistos_local = set(chaves_ja_vistas)
    itens_por_chave = {}
    ordem_chaves = []
    novas_chaves = []

    avisos = []
    fontes_usadas = []
    total_bruto = 0
    descartados_status_prazo = 0
    tem_proxima_api = False
    pagina_corrente = pagina_api_inicio
    ultima_pagina_consultada = pagina_api_inicio
    paginas_varridas = 0
    agora = datetime.now()

    if len(termos) > MAX_TERMOS_CONSULTA:
        avisos.append(
            f'O segmento possui {len(termos)} termos; consultando os {MAX_TERMOS_CONSULTA} primeiros nesta varredura.'
        )

    while paginas_varridas < MAX_PAGINAS_POR_LOTE:
        coletados, fontes_pag, avisos_pag, tem_mais_pag = _coletar_pagina_pncp(
            termos_consulta=termos_consulta,
            pagina_api=pagina_corrente,
            ufs_permitidas=ufs_permitidas,
            codigos_ibge_permitidos=codigos_ibge_permitidos,
        )
        paginas_varridas += 1
        ultima_pagina_consultada = pagina_corrente
        total_bruto += len(coletados)
        tem_proxima_api = tem_mais_pag

        for f in fontes_pag:
            if f not in fontes_usadas:
                fontes_usadas.append(f)
        for av in avisos_pag:
            if av not in avisos:
                avisos.append(av)

        for raw, item, termo_origem in coletados:
            chave_dup = (
                item.get('numeroControlePNCP')
                or item.get('url_pncp')
                or f"{item.get('numeroCompra')}-{(item.get('objetoCompra') or '')[:40]}"
            )

            if chave_dup in itens_por_chave:
                if termo_origem:
                    atuais = itens_por_chave[chave_dup].setdefault('termos_match', [])
                    if termo_origem not in atuais:
                        atuais.append(termo_origem)
                continue

            if chave_dup in vistos_local:
                continue

            if _edital_cancelado_ou_invalido(raw):
                vistos_local.add(chave_dup)
                novas_chaves.append(chave_dup)
                descartados_status_prazo += 1
                continue

            esta_vencido, dias_restantes, urgencia = _avaliar_prazo_e_urgencia(
                item.get('dataEncerramentoProposta'), agora=agora
            )
            if esta_vencido:
                vistos_local.add(chave_dup)
                novas_chaves.append(chave_dup)
                descartados_status_prazo += 1
                continue

            vistos_local.add(chave_dup)
            novas_chaves.append(chave_dup)

            uf_lic = (item.get('unidadeOrgao', {}).get('ufSigla') or '').upper()
            if uf_lic and uf_lic in raio_inviavel:
                continue

            if ufs_permitidas is not None and uf_lic not in ufs_permitidas:
                continue

            if codigos_ibge_permitidos or nomes_mun_permitidos:
                ibge_lic = str(item.get('unidadeOrgao', {}).get('codigoIbge') or '').strip()
                mun_lic = normalizar_texto(item.get('unidadeOrgao', {}).get('municipioNome') or '')
                bate_ibge = bool(ibge_lic and ibge_lic in codigos_ibge_permitidos)
                bate_nome = bool(
                    mun_lic and (
                        (mun_lic, uf_lic) in nomes_mun_permitidos
                        or (not uf_lic and mun_lic in nomes_mun_simples)
                    )
                )
                if not (bate_ibge or bate_nome):
                    continue

            valor_est = float(item.get('valorTotalEstimado') or 0.0)
            if valor_minimo > 0 and valor_est > 0 and valor_est < valor_minimo:
                continue
            if valor_maximo > 0 and valor_est > valor_maximo:
                continue

            if termos_norm:
                objeto_norm = normalizar_texto(
                    f"{item.get('objetoCompra') or ''} {item.get('informacaoComplementar') or ''}"
                )
                termos_encontrados = [
                    termos_consulta[idx]
                    for idx, t_norm in enumerate(termos_norm)
                    if _termo_bate_no_texto(t_norm, objeto_norm, string_exata=string_exata)
                ]
                if not termos_encontrados:
                    continue
                item['termos_match'] = termos_encontrados
            else:
                item['termos_match'] = []

            item['dias_restantes'] = dias_restantes
            item['urgencia'] = urgencia

            itens_por_chave[chave_dup] = item
            ordem_chaves.append(chave_dup)

        if len(ordem_chaves) >= LOTE_ALVO_RADAR or not tem_mais_pag or not coletados:
            break

        pagina_corrente += 1

    filtrados = [itens_por_chave[ch] for ch in ordem_chaves]

    return {
        'itens': filtrados,
        'novas_chaves': novas_chaves,
        'meta': {
            'segmento_nome': nome_segmento,
            'termos_usados': termos_consulta,
            'total_termos_segmento': len(termos),
            'total_bruto': total_bruto,
            'total_filtrado': len(filtrados),
            'total_descartados_vencidos_cancelados': descartados_status_prazo,
            'pagina_api_atual': pagina_api_inicio,
            'ultima_pagina_api': ultima_pagina_consultada,
            'proxima_pagina_api': ultima_pagina_consultada + 1,
            'paginas_varridas': paginas_varridas,
            'tem_proxima': tem_proxima_api,
            'string_exata': string_exata,
            'modo_livre': cliente_dict is None,
            'fontes': fontes_usadas,
            'avisos': avisos,
        },
    }


def importar_licitacao_para_cliente(cliente_id, dados_licitacao, db):
    """
    Importa a oportunidade selecionada do PNCP para o banco de dados do CRM,
    Agenda, Histórico e cria a subpasta do Edital no Google Drive.
    """
    cliente = db.execute("SELECT * FROM clientes WHERE id = ?", (cliente_id,)).fetchone()
    if not cliente:
        raise ValueError("Cliente não encontrado.")

    numero_compra = dados_licitacao.get('numeroCompra') or dados_licitacao.get('sequencialCompra') or ''
    ano_compra = dados_licitacao.get('anoCompra') or ''
    numero_pregao = f"{numero_compra}/{ano_compra}" if ano_compra else str(numero_compra)

    orgao_ent = dados_licitacao.get('orgaoEntidade') or {}
    unidade_org = dados_licitacao.get('unidadeOrgao') or {}

    orgao_entidade = orgao_ent.get('razaoSocial') or 'Órgão não informado'
    unidade_compradora = unidade_org.get('nomeUnidade') or ''
    localidade = unidade_org.get('ufSigla') or ''
    modalidade = dados_licitacao.get('modalidadeNome') or 'Pregão Eletrônico'
    modo_disputa = dados_licitacao.get('modoDisputaNome') or ''
    objeto = dados_licitacao.get('objetoCompra') or ''
    valor_estimado = float(dados_licitacao.get('valorTotalEstimado') or 0.0)
    link_portal = dados_licitacao.get('linkSistemaOrigem') or ''

    _, proposta_pncp = _extrair_sequencial_e_url_pncp(
        orgao_ent.get('cnpj'),
        ano_compra,
        dados_licitacao.get('sequencialCompra'),
        numero_compra,
        dados_licitacao.get('numeroControlePNCP'),
        dados_licitacao.get('url_pncp'),
    )

    data_divulgacao = dados_licitacao.get('dataPublicacaoPncp')
    data_disputa = dados_licitacao.get('dataAberturaProposta')
    prazo_fatal = dados_licitacao.get('dataEncerramentoProposta')

    try:
        id_pasta_raiz_crm = session.get('drive_root_folder_id')
        if not id_pasta_raiz_crm:
            id_pasta_raiz_crm, _ = criar_pasta_drive('Palmeira Licita CRM')
            session['drive_root_folder_id'] = id_pasta_raiz_crm

        nome_pasta_cliente = sanitizar_nome(
            f"{cliente['nome']} - {cliente['empresa']}" if cliente['empresa'] else cliente['nome']
        )
        pasta_cliente_id, _ = criar_pasta_drive(nome_pasta_cliente, pasta_pai_id=id_pasta_raiz_crm)
        pasta_lic_id, _ = criar_pasta_drive('07 - LICITAÇÕES', pasta_pai_id=pasta_cliente_id)

        nome_orgao = f" - {orgao_entidade}" if orgao_entidade else ""
        nome_pasta_pregao = sanitizar_nome(f"Pregão {numero_pregao}{nome_orgao}")
        criar_pasta_drive(nome_pasta_pregao, pasta_pai_id=pasta_lic_id)
    except Exception as e:
        print(f"Erro ao integrar com Google Drive durante importação: {e}")

    cursor = db.execute(
        '''
        INSERT INTO contratos (
            cliente_id, numero_pregao, objeto, valor, status_contrato, prazo_fatal, orgao_entidade,
            unidade_compradora, localidade, modalidade, modo_disputa, data_divulgacao,
            link_portal, proposta_pncp, data_disputa, fase_atual
        )
        VALUES (?, ?, ?, ?, 'Fase 01 - Prospecção', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '01 — Fase Preparatória')
        ''',
        (
            cliente_id, numero_pregao, objeto, valor_estimado, prazo_fatal, orgao_entidade,
            unidade_compradora, localidade, modalidade, modo_disputa, data_divulgacao,
            link_portal, proposta_pncp, data_disputa
        )
    )
    contrato_id = cursor.lastrowid

    if data_disputa:
        data_disp_clean = str(data_disputa).split('T')[0]
        db.execute(
            "INSERT INTO agenda (cliente_id, contrato_id, titulo, descricao, data_vencimento, prioridade, status) "
            "VALUES (?, ?, ?, ?, ?, 'Alta', 'Pendente')",
            (cliente_id, contrato_id, f"⚡ SESSÃO PÚBLICA: {numero_pregao}",
             f"Sessão de Lances para {cliente['nome']}. Órgão: {orgao_entidade}", data_disp_clean)
        )

    if prazo_fatal:
        data_fim_clean = str(prazo_fatal).split('T')[0]
        db.execute(
            "INSERT INTO agenda (cliente_id, contrato_id, titulo, descricao, data_vencimento, prioridade, status) "
            "VALUES (?, ?, ?, ?, ?, 'Alta', 'Pendente')",
            (cliente_id, contrato_id, f"🔴 Fim de Propostas: {numero_pregao}",
             f"Atenção ao envio. Objeto: {objeto}", data_fim_clean)
        )

    db.execute(
        "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
        (cliente_id, 'Importação Radar',
         f'Edital importado automaticamente do PNCP: Pregão nº {numero_pregao} ({orgao_entidade}).')
    )

    db.commit()
    return contrato_id