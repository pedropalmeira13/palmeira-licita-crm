import csv
import io
import os
import re
import time
import uuid
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from database import criar_tabelas_usuario_conexao, get_db
from servico_pncp import consultar_cnpj
from servicos.prospeccao_es import (
    REGIOES_ES_MUNICIPIOS,
    SEGMENTOS_ES_EXCLUSOES,
    SEGMENTOS_ES_PALAVRAS,
    TEMPERATURAS_VALIDAS,
    TERMOS_SEM_FIT_PADRAO,
    _normalizar_ascii,
    aplicar_dados_cadastrais_empresa,
    aplicar_pre_filtro_banco,
    calcular_resumo_e_graficos_es,
    checar_atuacao_pncp_empresa,
    consultar_dados_complementares_individual,
    formatar_cnpj,
    identificar_segmento_atividade,
    importar_csv_local_es,
    iniciar_enriquecimento_es_bg,
    iniciar_varredura_pncp_es_bg,
    limpar_cnpj,
    montar_url_busca_google_es,
    obter_regiao_es_municipio,
    obter_status_enriquecimento_es,
    obter_status_varredura_pncp_es,
    pausar_enriquecimento_es_bg,
    pausar_varredura_pncp_es_bg,
    sincronizar_ckan_es_15_dias,
)

prospeccao_es_bp = Blueprint("prospeccao_es", __name__)

FAIXAS_CAPITAL_SOCIAL = [
    ("ate_50k", "Até R$ 50 mil"),
    ("50k_200k", "R$ 50 mil a R$ 200 mil"),
    ("200k_1m", "R$ 200 mil a R$ 1 milhão"),
    ("acima_1m", "Acima de R$ 1 milhão"),
    ("sem_informacao", "Não consultado / Sem valor"),
]

ORDENACOES_VALIDAS = [
    ("fila_pncp", "Prioridade Comercial (Fila PNCP + Recentes)"),
    ("capital_desc", "Maior Capital Social"),
    ("recentes_desc", "Mais Recentes (Constituição)"),
    ("razao_asc", "Razão Social (A–Z)"),
]

PORTES_OPCOES_ES = [
    "ME",
    "EPP",
    "MEI",
    "DEMAIS",
    "LTDA",
    "S/A",
    "EMPRESÁRIO",
    "COOPERATIVA",
    "OUTROS",
]

_CACHE_RESUMO_ES = {"ts": 0.0, "dados": None}
_CACHE_MUNICIPIOS_ES = {"ts": 0.0, "lista": None}

# Cache em memória no servidor para listas grandes de CNPJs (evita estourar cookie de 4 KB)
SESSION_KEY_CNPJS_ES_TOKEN = "prospeccao_es_cnpjs_token"
_CACHE_LISTA_CNPJS_ES = {}
_TTL_LISTA_CNPJS_SEG = 6 * 3600


def _invalidar_cache_es():
    _CACHE_RESUMO_ES["ts"] = 0.0
    _CACHE_RESUMO_ES["dados"] = None
    _CACHE_MUNICIPIOS_ES["ts"] = 0.0
    _CACHE_MUNICIPIOS_ES["lista"] = None


def _limpar_cache_listas_expiradas():
    agora = time.time()
    expirados = [
        k for k, v in _CACHE_LISTA_CNPJS_ES.items()
        if (agora - float(v.get("ts") or 0.0)) > _TTL_LISTA_CNPJS_SEG
    ]
    for k in expirados:
        _CACHE_LISTA_CNPJS_ES.pop(k, None)


def _extrair_cnpjs_texto_es(texto):
    """Extrai CNPJs (14 dígitos) de texto colado em qualquer formato, removendo duplicados."""
    if not texto:
        return [], []
    padrao = re.compile(r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}")
    validos = []
    vistos = set()
    for cand in padrao.findall(texto):
        dig = limpar_cnpj(cand)
        if len(dig) == 14 and dig not in vistos:
            vistos.add(dig)
            validos.append(dig)

    invalidos = []
    for pedaco in re.split(r"[\n;,\t]+", texto):
        p = pedaco.strip()
        if not p or padrao.search(p):
            continue
        dig = limpar_cnpj(p)
        if dig and len(dig) != 14 and len(dig) >= 8:
            invalidos.append(p)
    return validos, invalidos


def _obter_cnpjs_filtro_sessao():
    """Retorna a lista de CNPJs (14 dígitos) ativa para a sessão atual."""
    _limpar_cache_listas_expiradas()
    token = session.get(SESSION_KEY_CNPJS_ES_TOKEN)
    if not token:
        return []
    entrada = _CACHE_LISTA_CNPJS_ES.get(token)
    if not entrada:
        return []
    entrada["ts"] = time.time()
    return list(entrada.get("cnpjs") or [])


def _salvar_cnpjs_filtro_sessao(lista_cnpjs):
    """Armazena a lista de CNPJs no servidor e guarda apenas um token curto na sessão."""
    _limpar_cache_listas_expiradas()
    token = session.get(SESSION_KEY_CNPJS_ES_TOKEN) or uuid.uuid4().hex
    session[SESSION_KEY_CNPJS_ES_TOKEN] = token
    _CACHE_LISTA_CNPJS_ES[token] = {
        "ts": time.time(),
        "cnpjs": list(lista_cnpjs),
    }


def _limpar_cnpjs_filtro_sessao():
    token = session.pop(SESSION_KEY_CNPJS_ES_TOKEN, None)
    if token:
        _CACHE_LISTA_CNPJS_ES.pop(token, None)


def _obter_resumo_cached(db):
    agora = time.time()
    if _CACHE_RESUMO_ES["dados"] is not None and (agora - _CACHE_RESUMO_ES["ts"]) < 60:
        return _CACHE_RESUMO_ES["dados"]
    dados = calcular_resumo_e_graficos_es(db)
    _CACHE_RESUMO_ES["ts"] = agora
    _CACHE_RESUMO_ES["dados"] = dados
    return dados


def _obter_municipios_cached(db):
    agora = time.time()
    if _CACHE_MUNICIPIOS_ES["lista"] is not None and (agora - _CACHE_MUNICIPIOS_ES["ts"]) < 300:
        return _CACHE_MUNICIPIOS_ES["lista"]
    rows = db.execute(
        """
        SELECT DISTINCT municipio
        FROM empresas_es_prospeccao
        WHERE municipio IS NOT NULL AND municipio != '' AND descartada_pre_filtro = 0
        ORDER BY municipio ASC
        """
    ).fetchall()
    lista = [r["municipio"] for r in rows]
    _CACHE_MUNICIPIOS_ES["ts"] = agora
    _CACHE_MUNICIPIOS_ES["lista"] = lista
    return lista


def _garantir_tabelas_es(db):
    criar_tabelas_usuario_conexao(db)


def _formatar_moeda_br(valor):
    if valor is None or valor == "":
        return "—"
    try:
        num = float(valor)
    except (TypeError, ValueError):
        return "—"
    s = f"{num:,.2f}"
    s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def _sql_norm_ascii(col_expr):
    """Normaliza acentos comuns em português no SQLite para casar com os termos ASCII dos segmentos."""
    expr = f"UPPER(COALESCE({col_expr}, ''))"
    trocas = (
        ("Á", "A"), ("À", "A"), ("Â", "A"), ("Ã", "A"),
        ("É", "E"), ("È", "E"), ("Ê", "E"),
        ("Í", "I"), ("Ì", "I"), ("Î", "I"),
        ("Ó", "O"), ("Ò", "O"), ("Ô", "O"), ("Õ", "O"),
        ("Ú", "U"), ("Ù", "U"), ("Û", "U"),
        ("Ç", "C"),
        ("á", "A"), ("à", "A"), ("â", "A"), ("ã", "A"),
        ("é", "E"), ("è", "E"), ("ê", "E"),
        ("í", "I"), ("ì", "I"), ("î", "I"),
        ("ó", "O"), ("ò", "O"), ("ô", "O"), ("õ", "O"),
        ("ú", "U"), ("ù", "U"), ("û", "U"),
        ("ç", "C"),
    )
    for orig, dest in trocas:
        expr = f"REPLACE({expr}, '{orig}', '{dest}')"
    return expr


def _montar_where_sql_es(filtros):
    """Constrói cláusula WHERE SQLite parametrizada incluindo lista de CNPJs, porte, CNAEs, sócios, regime e contatos."""
    clausulas = []
    params = []

    if filtros.get("ver_descartadas") != "1":
        clausulas.append("descartada_pre_filtro = 0")

    if filtros.get("apenas_recentes") == "1":
        clausulas.append("eh_recente = 1")

    cnpjs_lista = filtros.get("cnpjs_lista") or []
    if cnpjs_lista:
        placeholders_cnpj = ",".join("?" for _ in cnpjs_lista)
        clausulas.append(f"cnpj IN ({placeholders_cnpj})")
        params.extend(cnpjs_lista)

    mun = _normalizar_ascii(filtros.get("municipio"))
    if mun:
        clausulas.append("municipio = ?")
        params.append(mun)

    regiao = (filtros.get("regiao") or "").strip()
    if regiao in REGIOES_ES_MUNICIPIOS:
        muns_reg = sorted({_normalizar_ascii(m) for m in REGIOES_ES_MUNICIPIOS[regiao]})
        placeholders = ",".join("?" for _ in muns_reg)
        clausulas.append(f"municipio IN ({placeholders})")
        params.extend(muns_reg)
    elif regiao == "Outros Municípios ES":
        todos_mapeados = sorted(
            {
                _normalizar_ascii(m)
                for s in REGIOES_ES_MUNICIPIOS.values()
                for m in s
            }
        )
        placeholders = ",".join("?" for _ in todos_mapeados)
        clausulas.append(f"(municipio IS NULL OR municipio = '' OR municipio NOT IN ({placeholders}))")
        params.extend(todos_mapeados)

    porte = _normalizar_ascii(filtros.get("porte"))
    if porte:
        clausulas.append(
            "UPPER(COALESCE(NULLIF(TRIM(porte_receita), ''), porte_cadastro, '')) = ?"
        )
        params.append(porte)

    temp = (filtros.get("temperatura") or "").strip()
    if temp:
        clausulas.append("temperatura = ?")
        params.append(temp)

    regime = (filtros.get("regime") or "").strip().upper()
    if regime == "SIMPLES":
        clausulas.append("UPPER(COALESCE(regime_tributario, '')) LIKE '%SIMPLES%'")
    elif regime == "MEI":
        clausulas.append("UPPER(COALESCE(regime_tributario, '')) = 'MEI'")
    elif regime == "NAO_OPTANTE":
        clausulas.append(
            "(UPPER(COALESCE(regime_tributario, '')) LIKE '%NAO OPTANTE%' OR UPPER(COALESCE(regime_tributario, '')) LIKE '%NÃO OPTANTE%')"
        )
    elif regime == "NAO_CONSULTADO":
        clausulas.append("(regime_tributario IS NULL OR TRIM(regime_tributario) = '')")

    socio = (filtros.get("socio") or "").strip()
    if socio:
        clausulas.append("UPPER(COALESCE(socios_qsa, '')) LIKE ?")
        params.append(f"%{socio.upper()}%")

    contato = (filtros.get("contato") or "").strip().lower()
    cond_tel = "(TRIM(COALESCE(telefone_receita, '')) != '' OR TRIM(COALESCE(telefone_complementar, '')) != '')"
    cond_mail = "(TRIM(COALESCE(email_receita, '')) != '' OR TRIM(COALESCE(email_complementar, '')) != '')"
    if contato == "com_telefone":
        clausulas.append(cond_tel)
    elif contato == "com_email":
        clausulas.append(cond_mail)
    elif contato == "com_ambos":
        clausulas.append(f"({cond_tel} AND {cond_mail})")
    elif contato == "com_qualquer":
        clausulas.append(f"({cond_tel} OR {cond_mail})")
    elif contato == "sem_contato":
        clausulas.append(f"(NOT {cond_tel} AND NOT {cond_mail})")

    sit_filtro = _normalizar_ascii(filtros.get("situacao_cadastral"))
    if sit_filtro == "NAO_CONSULTADA":
        clausulas.append("(situacao_cadastral IS NULL OR TRIM(situacao_cadastral) = '')")
    elif sit_filtro:
        clausulas.append("UPPER(COALESCE(situacao_cadastral, '')) LIKE ?")
        params.append(f"%{sit_filtro}%")

    mot_filtro = _normalizar_ascii(filtros.get("motivo_cadastral"))
    if mot_filtro:
        clausulas.append(
            "(UPPER(COALESCE(motivo_situacao_cadastral, '')) LIKE ? OR UPPER(COALESCE(situacao_cadastral, '')) LIKE ?)"
        )
        params.extend([f"%{mot_filtro}%", f"%{mot_filtro}%"])

    faixas_validas = {cod for cod, _ in FAIXAS_CAPITAL_SOCIAL}
    faixas_cap = [f for f in (filtros.get("capital_faixas") or []) if f in faixas_validas]
    if faixas_cap:
        partes_cap = []
        for fx in faixas_cap:
            if fx == "ate_50k":
                partes_cap.append("(capital_social IS NOT NULL AND capital_social <= 50000)")
            elif fx == "50k_200k":
                partes_cap.append("(capital_social > 50000 AND capital_social <= 200000)")
            elif fx == "200k_1m":
                partes_cap.append("(capital_social > 200000 AND capital_social <= 1000000)")
            elif fx == "acima_1m":
                partes_cap.append("(capital_social > 1000000)")
            elif fx == "sem_informacao":
                partes_cap.append("(capital_social IS NULL)")
        if partes_cap:
            clausulas.append(f"({' OR '.join(partes_cap)})")

    segmento = (filtros.get("segmento") or "").strip()
    if segmento in SEGMENTOS_ES_PALAVRAS:
        pals = SEGMENTOS_ES_PALAVRAS[segmento]
        excs = SEGMENTOS_ES_EXCLUSOES.get(segmento, ())
        col_princ = _sql_norm_ascii("atividade_principal")
        col_sec = _sql_norm_ascii("cnaes_secundarios")
        or_parts = []
        for p in pals:
            or_parts.append(f"{col_princ} LIKE ?")
            or_parts.append(f"{col_sec} LIKE ?")
            params.extend([f"%{p}%", f"%{p}%"])
        seg_cond = f"({' OR '.join(or_parts)})"
        if excs:
            not_parts = []
            for e in excs:
                not_parts.append(f"{col_princ} NOT LIKE ?")
                params.append(f"%{e}%")
            seg_cond = f"({seg_cond} AND {' AND '.join(not_parts)})"
        clausulas.append(seg_cond)

    if filtros.get("ocultar_sem_fit") == "1":
        for termo_sf in TERMOS_SEM_FIT_PADRAO:
            clausulas.append(
                "UPPER(COALESCE(atividade_principal, '') || ' ' || COALESCE(razao_social, '')) NOT LIKE ?"
            )
            params.append(f"%{termo_sf}%")

    lic = (filtros.get("licitacao") or "").strip()
    if lic == "topo_p1":
        clausulas.append("checado_licitacao_em IS NOT NULL AND atuacao_licitacao_sinalizada = 0")
    elif lic == "meio_p2":
        clausulas.append("atuacao_licitacao_sinalizada = 1 AND total_contratos_pncp <= 2")
    elif lic == "fim_p3":
        clausulas.append("atuacao_licitacao_sinalizada = 1 AND total_contratos_pncp > 2")
    elif lic == "com_licitacao":
        clausulas.append("atuacao_licitacao_sinalizada = 1")
    elif lic == "sem_licitacao":
        clausulas.append("atuacao_licitacao_sinalizada = 0")
    elif lic == "nao_checada":
        clausulas.append("checado_licitacao_em IS NULL")

    if filtros.get("pendentes_15d") == "1":
        agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clausulas.append("(proxima_consulta_15d IS NULL OR proxima_consulta_15d <= ?)")
        params.append(agora_str)

    termo = (filtros.get("termo") or "").strip()
    if termo:
        cnpj_dig = limpar_cnpj(termo)
        if len(cnpj_dig) == 14:
            clausulas.append("cnpj = ?")
            params.append(cnpj_dig)
        else:
            like_val = f"%{termo.upper()}%"
            clausulas.append(
                "("
                "UPPER(COALESCE(razao_social, '')) LIKE ? OR "
                "UPPER(COALESCE(nome_fantasia, '')) LIKE ? OR "
                "UPPER(COALESCE(atividade_principal, '')) LIKE ? OR "
                "UPPER(COALESCE(cnaes_secundarios, '')) LIKE ? OR "
                "UPPER(COALESCE(socios_qsa, '')) LIKE ? OR "
                "UPPER(COALESCE(bairro, '')) LIKE ? OR "
                "UPPER(COALESCE(situacao_cadastral, '')) LIKE ? OR "
                "UPPER(COALESCE(motivo_situacao_cadastral, '')) LIKE ? OR "
                "cnpj LIKE ?"
                ")"
            )
            params.extend([like_val, like_val, like_val, like_val, like_val, like_val, like_val, like_val, f"%{termo}%"])

    where_sql = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    return where_sql, params


def _tem_filtro_ativo(filtros):
    """Retorna True se o usuário aplicou qualquer filtro de recorte na tela."""
    chaves = (
        "termo",
        "municipio",
        "regiao",
        "segmento",
        "porte",
        "regime",
        "socio",
        "contato",
        "temperatura",
        "situacao_cadastral",
        "motivo_cadastral",
        "apenas_recentes",
        "ver_descartadas",
        "ocultar_sem_fit",
        "licitacao",
        "pendentes_15d",
    )
    if any((filtros.get(k) or "").strip() for k in chaves):
        return True
    if filtros.get("capital_faixas"):
        return True
    if filtros.get("cnpjs_lista"):
        return True
    return False


def _descrever_filtros_ativos(filtros):
    """Monta um rótulo curto e legível da lista selecionada para a barra de progresso."""
    partes = []
    if filtros.get("cnpjs_lista"):
        partes.append(f"Lista: {len(filtros['cnpjs_lista'])} CNPJ(s)")
    if filtros.get("segmento"):
        partes.append(filtros["segmento"])
    if filtros.get("termo"):
        partes.append(f"Termo: {filtros['termo']}")
    if filtros.get("municipio"):
        partes.append(filtros["municipio"])
    elif filtros.get("regiao"):
        partes.append(filtros["regiao"])
    if filtros.get("porte"):
        partes.append(f"Porte: {filtros['porte']}")
    if filtros.get("regime"):
        partes.append(f"Regime: {filtros['regime']}")
    if filtros.get("temperatura"):
        partes.append(filtros["temperatura"])
    if filtros.get("ocultar_sem_fit") == "1":
        partes.append("Sem nichos adiados")
    if filtros.get("apenas_recentes") == "1":
        partes.append("Recentes")
    if not partes:
        return "Lista Selecionada (Filtro Atual)"
    return "Lista Selecionada (" + " · ".join(partes[:3]) + ")"


def _preparar_escopo_lista_status(filtros, where_sql, params):
    """Prepara os argumentos de lista filtrada para obter_status_enriquecimento_es."""
    if not _tem_filtro_ativo(filtros):
        return "", [], ""
    where_sem_prefixo = (
        where_sql[6:].strip()
        if where_sql.upper().startswith("WHERE ")
        else where_sql.strip()
    )
    return where_sem_prefixo, params, _descrever_filtros_ativos(filtros)


def _montar_order_by_sql(ordenar):
    """Retorna cláusula ORDER BY segura conforme escolha do usuário."""
    if ordenar == "capital_desc":
        return "CASE WHEN capital_social IS NULL THEN 1 ELSE 0 END ASC, capital_social DESC, razao_social ASC"
    if ordenar == "recentes_desc":
        return "CASE WHEN data_constituicao IS NULL OR TRIM(data_constituicao) = '' THEN 1 ELSE 0 END ASC, data_constituicao DESC, razao_social ASC"
    if ordenar == "razao_asc":
        return "razao_social ASC"

    return """
        CASE WHEN temperatura = 'Descartado' THEN 1 ELSE 0 END ASC,
        descartada_pre_filtro ASC,
        CASE
            WHEN checado_licitacao_em IS NOT NULL AND atuacao_licitacao_sinalizada = 0 THEN 1
            WHEN checado_licitacao_em IS NULL THEN 2
            WHEN atuacao_licitacao_sinalizada = 1 AND total_contratos_pncp <= 2 THEN 3
            ELSE 4
        END ASC,
        eh_recente DESC,
        razao_social ASC
    """


def _coletar_filtros_request(origem="args"):
    fonte = request.args if origem == "args" else request.form
    faixas_multi = fonte.getlist("capital_faixas")
    if not faixas_multi:
        faixas_csv = (fonte.get("capital_faixas_csv") or "").strip()
        if faixas_csv:
            faixas_multi = [x.strip() for x in faixas_csv.split(",") if x.strip()]

    ordenar = (fonte.get("ordenar") or "fila_pncp").strip()
    if ordenar not in {cod for cod, _ in ORDENACOES_VALIDAS}:
        ordenar = "fila_pncp"

    return {
        "termo": (fonte.get("termo") or "").strip(),
        "municipio": (fonte.get("municipio") or "").strip(),
        "regiao": (fonte.get("regiao") or "").strip(),
        "segmento": (fonte.get("segmento") or "").strip(),
        "porte": (fonte.get("porte") or "").strip().upper(),
        "regime": (fonte.get("regime") or "").strip(),
        "socio": (fonte.get("socio") or "").strip(),
        "contato": (fonte.get("contato") or "").strip(),
        "temperatura": (fonte.get("temperatura") or "").strip(),
        "situacao_cadastral": (fonte.get("situacao_cadastral") or "").strip(),
        "motivo_cadastral": (fonte.get("motivo_cadastral") or "").strip(),
        "capital_faixas": faixas_multi,
        "apenas_recentes": (fonte.get("apenas_recentes") or "").strip(),
        "ver_descartadas": (fonte.get("ver_descartadas") or "").strip(),
        "ocultar_sem_fit": (fonte.get("ocultar_sem_fit") or "").strip(),
        "licitacao": (fonte.get("licitacao") or "").strip(),
        "pendentes_15d": (fonte.get("pendentes_15d") or "").strip(),
        "ordenar": ordenar,
        "cnpjs_lista": _obter_cnpjs_filtro_sessao(),
    }


def _redirect_com_filtros(filtros):
    params = {
        k: v
        for k, v in filtros.items()
        if k not in ("capital_faixas", "cnpjs_lista") and v
    }
    if filtros.get("capital_faixas"):
        params["capital_faixas"] = filtros["capital_faixas"]
    return redirect(url_for("prospeccao_es.painel_prospeccao_es", **params))


def _enriquecer_linha_exibicao(row):
    item = dict(row)
    item["regiao_es"] = obter_regiao_es_municipio(item.get("municipio"))
    item["segmento_es"] = identificar_segmento_atividade(
        item.get("atividade_principal"), item.get("cnaes_secundarios")
    )
    item["capital_social_fmt"] = _formatar_moeda_br(item.get("capital_social"))
    item["url_google_manual"] = montar_url_busca_google_es(
        item.get("cnpj"), item.get("razao_social") or ""
    )

    porte_rec = (item.get("porte_receita") or "").strip()
    item["porte_oficial"] = bool(porte_rec)
    item["porte_exibicao"] = porte_rec or (item.get("porte_cadastro") or "OUTROS").strip()

    cnaes_sec_raw = (item.get("cnaes_secundarios") or "").strip()
    item["lista_cnaes_secundarios"] = [
        linha.strip() for linha in cnaes_sec_raw.splitlines() if linha.strip()
    ]

    socios_raw = (item.get("socios_qsa") or "").strip()
    item["lista_socios"] = [
        s.strip() for s in socios_raw.split(";") if s.strip()
    ]

    if int(item.get("atuacao_licitacao_sinalizada") or 0) == 1:
        tot = int(item.get("total_contratos_pncp") or 0)
        if tot <= 2:
            item["fila_codigo"] = "MEDIA"
            item["fila_rotulo"] = "Meio da Fila (P2 · Pontual)"
        else:
            item["fila_codigo"] = "BAIXA"
            item["fila_rotulo"] = "Fim da Fila (P3 · Recorrente)"
    elif item.get("checado_licitacao_em"):
        item["fila_codigo"] = "ALTA"
        item["fila_rotulo"] = "Topo da Fila (P1 · Sem contrato PNCP)"
    else:
        item["fila_codigo"] = "PENDENTE"
        item["fila_rotulo"] = "Aguardando checagem PNCP"

    endereco_partes = [
        p for p in [item.get("logradouro"), item.get("numero")] if p and str(p).strip()
    ]
    endereco_linha1 = ", ".join(endereco_partes)
    if item.get("complemento"):
        endereco_linha1 = f"{endereco_linha1} — {item.get('complemento')}".strip(" —")
    cep_dig = "".join(ch for ch in str(item.get("cep") or "") if ch.isdigit())
    cep_fmt = f"{cep_dig[:5]}-{cep_dig[5:]}" if len(cep_dig) == 8 else cep_dig

    endereco_partes_2 = [
        p
        for p in [
            item.get("bairro"),
            f"{item.get('municipio') or ''}/{item.get('uf') or 'ES'}".strip("/"),
            f"CEP {cep_fmt}" if cep_fmt else "",
        ]
        if p and str(p).strip()
    ]
    item["endereco_completo"] = (
        f"{endereco_linha1} | {' · '.join(endereco_partes_2)}".strip(" | ")
    )
    return item


@prospeccao_es_bp.route("/prospeccao-es", methods=["GET"])
def painel_prospeccao_es():
    db = get_db()
    _garantir_tabelas_es(db)

    total_inicial = db.execute("SELECT COUNT(*) FROM empresas_es_prospeccao").fetchone()[0]
    if int(total_inicial or 0) == 0:
        res_csv = importar_csv_local_es(db, root_path=current_app.root_path)
        _invalidar_cache_es()
        if res_csv.get("ok") and res_csv.get("novas", 0) > 0:
            flash(
                f"Base local carregada ({res_csv['arquivo']}): {res_csv['novas']} empresa(s) única(s) "
                f"importada(s) para o CRM ({res_csv['descartadas_pre_filtro']} separada(s) no pré-filtro de risco). "
                f"Planilha original mantida intacta.",
                "info",
            )

    filtros = _coletar_filtros_request("args")

    por_pagina_raw = (request.args.get("por_pagina") or "25").strip()
    por_pagina = (
        int(por_pagina_raw)
        if por_pagina_raw.isdigit() and int(por_pagina_raw) in (15, 25, 50, 100)
        else 25
    )
    pagina_raw = (request.args.get("pagina") or "1").strip()
    pagina_solicitada = int(pagina_raw) if pagina_raw.isdigit() and int(pagina_raw) >= 1 else 1

    where_sql, params = _montar_where_sql_es(filtros)
    order_by_sql = _montar_order_by_sql(filtros.get("ordenar"))

    total_filtrados = int(
        db.execute(f"SELECT COUNT(*) FROM empresas_es_prospeccao {where_sql}", params).fetchone()[0]
        or 0
    )
    total_paginas = max(1, (total_filtrados + por_pagina - 1) // por_pagina) if total_filtrados > 0 else 1
    pagina_atual = min(pagina_solicitada, total_paginas)
    offset = (pagina_atual - 1) * por_pagina

    rows = db.execute(
        f"""
        SELECT *
        FROM empresas_es_prospeccao
        {where_sql}
        ORDER BY {order_by_sql}
        LIMIT ? OFFSET ?
        """,
        params + [por_pagina, offset],
    ).fetchall()

    empresas_pagina = [_enriquecer_linha_exibicao(r) for r in rows]
    municipios_opcoes = _obter_municipios_cached(db)
    resumo_graficos = _obter_resumo_cached(db)

    where_lista_sql, where_lista_params, rotulo_lista = _preparar_escopo_lista_status(
        filtros, where_sql, params
    )
    status_bg = obter_status_enriquecimento_es(
        db,
        where_lista_sql=where_lista_sql,
        where_lista_params=where_lista_params,
        rotulo_lista=rotulo_lista,
    )
    status_pncp_bg = obter_status_varredura_pncp_es(
        db,
        where_lista_sql=where_lista_sql,
        where_lista_params=where_lista_params,
        rotulo_lista=rotulo_lista,
    )

    cnpjs_lista_ativos = filtros.get("cnpjs_lista") or []
    cnpjs_lista_encontrados = 0
    cnpjs_lista_nao_encontrados = []
    if cnpjs_lista_ativos:
        placeholders_c = ",".join("?" for _ in cnpjs_lista_ativos)
        rows_enc = db.execute(
            f"SELECT cnpj FROM empresas_es_prospeccao WHERE cnpj IN ({placeholders_c})",
            cnpjs_lista_ativos,
        ).fetchall()
        set_enc = {r["cnpj"] for r in rows_enc}
        cnpjs_lista_encontrados = len(set_enc)
        cnpjs_lista_nao_encontrados = [
            formatar_cnpj(c) for c in cnpjs_lista_ativos if c not in set_enc
        ]

    return render_template(
        "prospeccao_es.html",
        empresas=empresas_pagina,
        resumo=resumo_graficos,
        status_bg=status_bg,
        status_pncp_bg=status_pncp_bg,
        filtros=filtros,
        municipios_opcoes=municipios_opcoes,
        regioes_opcoes=list(REGIOES_ES_MUNICIPIOS.keys()) + ["Outros Municípios ES"],
        segmentos_opcoes=list(SEGMENTOS_ES_PALAVRAS.keys()),
        portes_opcoes=PORTES_OPCOES_ES,
        temperaturas_opcoes=TEMPERATURAS_VALIDAS,
        faixas_capital_opcoes=FAIXAS_CAPITAL_SOCIAL,
        ordenacoes_opcoes=ORDENACOES_VALIDAS,
        total_filtrados=total_filtrados,
        pagina_atual=pagina_atual,
        total_paginas=total_paginas,
        por_pagina=por_pagina,
        cnpjs_lista_ativos=cnpjs_lista_ativos,
        cnpjs_lista_encontrados=cnpjs_lista_encontrados,
        cnpjs_lista_nao_encontrados=cnpjs_lista_nao_encontrados,
    )


# -------------------------------------------------------------------------
# FILTRO POR LISTA DE CNPJS (CACHE EM SERVIDOR + TOKEN NA SESSÃO)
# -------------------------------------------------------------------------

@prospeccao_es_bp.route("/prospeccao-es/filtrar-cnpjs", methods=["POST"])
def acao_filtrar_cnpjs_es():
    texto_bruto = (request.form.get("cnpjs_texto") or "").strip()
    validos, invalidos = _extrair_cnpjs_texto_es(texto_bruto)

    if not validos:
        flash(
            "Nenhum CNPJ válido (14 dígitos) foi encontrado no texto colado. Confira os números e tente novamente.",
            "warning",
        )
        return redirect(url_for("prospeccao_es.painel_prospeccao_es"))

    limite_max = 800
    excedentes = max(0, len(validos) - limite_max)
    lista_final = validos[:limite_max]
    _salvar_cnpjs_filtro_sessao(lista_final)

    msg = f"Filtro por lista aplicado: {len(lista_final)} CNPJ(s) válido(s) carregado(s)."
    if invalidos:
        msg += f" ({len(invalidos)} entrada(s) inválida(s) ignorada(s).)"
    if excedentes:
        msg += f" (Limite de {limite_max} CNPJs por filtro; {excedentes} excedente(s) ignorado(s).)"
    flash(msg, "success")
    return redirect(url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/limpar-cnpjs", methods=["POST"])
def acao_limpar_cnpjs_es():
    _limpar_cnpjs_filtro_sessao()
    flash("Filtro por lista de CNPJs removido.", "info")
    return redirect(url_for("prospeccao_es.painel_prospeccao_es"))


# -------------------------------------------------------------------------
# CONTROLE DO ENRIQUECIMENTO AUTOMÁTICO CADASTRAL (BRASILAPI)
# -------------------------------------------------------------------------

@prospeccao_es_bp.route("/prospeccao-es/segundo-plano/iniciar", methods=["POST"])
def acao_iniciar_segundo_plano_es():
    db = get_db()
    _garantir_tabelas_es(db)
    filtros = _coletar_filtros_request("form")
    where_sql, params = _montar_where_sql_es(filtros)

    db.execute("UPDATE empresas_es_prospeccao SET prioridade_bg = 0 WHERE prioridade_bg = 1")

    cond_pendente = "(enriquecido_em IS NULL OR TRIM(enriquecido_em) = '')"
    if where_sql:
        sql_prio = f"SELECT id FROM empresas_es_prospeccao {where_sql} AND {cond_pendente} ORDER BY eh_recente DESC, id ASC LIMIT 800"
    else:
        sql_prio = f"SELECT id FROM empresas_es_prospeccao WHERE descartada_pre_filtro = 0 AND {cond_pendente} ORDER BY eh_recente DESC, id ASC LIMIT 800"

    ids_prio = [r["id"] for r in db.execute(sql_prio, params).fetchall()]
    if ids_prio:
        placeholders = ",".join("?" for _ in ids_prio)
        db.execute(
            f"UPDATE empresas_es_prospeccao SET prioridade_bg = 1 WHERE id IN ({placeholders})",
            ids_prio,
        )
    db.commit()

    db_path = os.path.join(current_app.root_path, "instance", "database.db")
    iniciar_enriquecimento_es_bg(db_path=db_path, ids_prioritarios=ids_prio)

    flash(
        f"Enriquecimento em segundo plano ativado ({len(ids_prio)} empresa(s) do filtro priorizadas na fila).",
        "success",
    )
    return _redirect_com_filtros(filtros)


@prospeccao_es_bp.route("/prospeccao-es/segundo-plano/pausar", methods=["POST"])
def acao_pausar_segundo_plano_es():
    filtros = _coletar_filtros_request("form")
    pausar_enriquecimento_es_bg()
    flash("Enriquecimento automático em segundo plano pausado.", "info")
    return _redirect_com_filtros(filtros)


@prospeccao_es_bp.route("/prospeccao-es/segundo-plano/status", methods=["GET"])
def api_status_segundo_plano_es():
    db = get_db()
    _garantir_tabelas_es(db)
    filtros = _coletar_filtros_request("args")
    where_sql, params = _montar_where_sql_es(filtros)
    where_lista_sql, where_lista_params, rotulo_lista = _preparar_escopo_lista_status(
        filtros, where_sql, params
    )
    return jsonify(
        obter_status_enriquecimento_es(
            db,
            where_lista_sql=where_lista_sql,
            where_lista_params=where_lista_params,
            rotulo_lista=rotulo_lista,
        )
    )


# -------------------------------------------------------------------------
# CONTROLE DA VARREDURA AUTOMÁTICA DE LICITAÇÕES (BASE LOCAL PNCP)
# -------------------------------------------------------------------------

@prospeccao_es_bp.route("/prospeccao-es/segundo-plano-pncp/iniciar", methods=["POST"])
def acao_iniciar_segundo_plano_pncp_es():
    db = get_db()
    _garantir_tabelas_es(db)
    filtros = _coletar_filtros_request("form")
    where_sql, params = _montar_where_sql_es(filtros)

    cond_pendente = "(checado_licitacao_em IS NULL OR TRIM(checado_licitacao_em) = '')"
    if where_sql:
        sql_prio = f"SELECT id FROM empresas_es_prospeccao {where_sql} AND {cond_pendente} ORDER BY eh_recente DESC, id ASC LIMIT 800"
    else:
        sql_prio = f"SELECT id FROM empresas_es_prospeccao WHERE descartada_pre_filtro = 0 AND {cond_pendente} ORDER BY eh_recente DESC, id ASC LIMIT 800"

    ids_prio = [r["id"] for r in db.execute(sql_prio, params).fetchall()]
    db_path = os.path.join(current_app.root_path, "instance", "database.db")
    pncp_db_path = os.path.join(current_app.root_path, "instance", "base_mercado_pncp.db")
    iniciar_varredura_pncp_es_bg(
        db_path=db_path,
        pncp_db_path=pncp_db_path,
        ids_prioritarios=ids_prio,
    )

    flash(
        f"Varredura automática de licitações ativada na base local PNCP ({len(ids_prio)} empresa(s) do filtro priorizadas).",
        "success",
    )
    return _redirect_com_filtros(filtros)


@prospeccao_es_bp.route("/prospeccao-es/segundo-plano-pncp/pausar", methods=["POST"])
def acao_pausar_segundo_plano_pncp_es():
    filtros = _coletar_filtros_request("form")
    pausar_varredura_pncp_es_bg()
    flash("Varredura automática de licitações em segundo plano pausada.", "info")
    return _redirect_com_filtros(filtros)


@prospeccao_es_bp.route("/prospeccao-es/segundo-plano-pncp/status", methods=["GET"])
def api_status_segundo_plano_pncp_es():
    db = get_db()
    _garantir_tabelas_es(db)
    filtros = _coletar_filtros_request("args")
    where_sql, params = _montar_where_sql_es(filtros)
    where_lista_sql, where_lista_params, rotulo_lista = _preparar_escopo_lista_status(
        filtros, where_sql, params
    )
    return jsonify(
        obter_status_varredura_pncp_es(
            db,
            where_lista_sql=where_lista_sql,
            where_lista_params=where_lista_params,
            rotulo_lista=rotulo_lista,
        )
    )


# -------------------------------------------------------------------------
# EXPORTAÇÃO CSV DO RECORTE FILTRADO
# -------------------------------------------------------------------------

@prospeccao_es_bp.route("/prospeccao-es/exportar-csv", methods=["GET"])
def exportar_csv_es():
    db = get_db()
    _garantir_tabelas_es(db)
    filtros = _coletar_filtros_request("args")
    where_sql, params = _montar_where_sql_es(filtros)
    order_by_sql = _montar_order_by_sql(filtros.get("ordenar"))

    rows = db.execute(
        f"""
        SELECT *
        FROM empresas_es_prospeccao
        {where_sql}
        ORDER BY {order_by_sql}
        LIMIT 10000
        """,
        params,
    ).fetchall()

    saida = io.StringIO()
    saida.write("\ufeff")
    writer = csv.writer(saida, delimiter=";", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([
        "CNPJ",
        "Razão Social",
        "Nome Fantasia",
        "Município",
        "Região ES",
        "Porte",
        "Regime Tributário",
        "Situação Cadastral",
        "Motivo Cadastral",
        "Capital Social",
        "Data Constituição",
        "Atividade Principal",
        "CNAEs Secundários",
        "Sócios (QSA)",
        "Telefone Receita",
        "Telefone Complementar",
        "E-mail Receita",
        "E-mail Complementar",
        "Contratos PNCP",
        "Valor Contratos PNCP",
        "Temperatura",
        "Último Contato",
        "Anotações",
    ])

    for r in rows:
        emp = _enriquecer_linha_exibicao(r)
        writer.writerow([
            emp.get("cnpj_formatado") or emp.get("cnpj") or "",
            emp.get("razao_social") or "",
            emp.get("nome_fantasia") or "",
            emp.get("municipio") or "",
            emp.get("regiao_es") or "",
            emp.get("porte_exibicao") or "",
            emp.get("regime_tributario") or "",
            emp.get("situacao_cadastral") or "",
            emp.get("motivo_situacao_cadastral") or "",
            emp.get("capital_social") if emp.get("capital_social") is not None else "",
            emp.get("data_constituicao") or "",
            emp.get("atividade_principal") or "",
            " | ".join(emp.get("lista_cnaes_secundarios") or []),
            emp.get("socios_qsa") or "",
            emp.get("telefone_receita") or "",
            emp.get("telefone_complementar") or "",
            emp.get("email_receita") or "",
            emp.get("email_complementar") or "",
            emp.get("total_contratos_pncp") or 0,
            emp.get("valor_contratos_pncp") or 0.0,
            emp.get("temperatura") or "",
            emp.get("ultimo_contato_em") or "",
            (emp.get("notas_contato") or "").replace("\n", " "),
        ])

    nome_arq = f"empresas_es_prospeccao_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return Response(
        saida.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={nome_arq}"},
    )


# -------------------------------------------------------------------------
# AÇÕES DE BASE, CICLO 15 DIAS, CONTINGÊNCIA MANUAL E IMPORTAÇÃO
# -------------------------------------------------------------------------

@prospeccao_es_bp.route("/prospeccao-es/importar-csv", methods=["POST"])
def acao_importar_csv_es():
    db = get_db()
    _garantir_tabelas_es(db)
    res = importar_csv_local_es(db, root_path=current_app.root_path)
    _invalidar_cache_es()
    if not res.get("ok"):
        flash(res.get("erro") or "Falha ao ler o CSV local.", "error")
    else:
        flash(
            f"Leitura segura concluída ({res['arquivo']} sem alterações): "
            f"{res['novas']} nova(s), {res['atualizadas']} atualizada(s), "
            f"{res['descartadas_pre_filtro']} no pré-filtro de risco.",
            "success",
        )
    return redirect(url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/pre-filtro", methods=["POST"])
def acao_pre_filtro_es():
    db = get_db()
    _garantir_tabelas_es(db)
    res = aplicar_pre_filtro_banco(db)
    _invalidar_cache_es()
    flash(
        f"Pré-filtro aplicado: {res['descartadas_total']} registro(s) com indício de encerramento/risco "
        f"separado(s) ({res['alteradas']} alteração(ões) de status).",
        "success",
    )
    return redirect(url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/atualizar-15-dias", methods=["POST"])
def acao_atualizar_15_dias_es():
    db = get_db()
    _garantir_tabelas_es(db)

    municipio = (request.form.get("municipio") or "").strip()
    termo = (request.form.get("termo") or "").strip()

    res = sincronizar_ckan_es_15_dias(
        db=db,
        municipio=municipio,
        termo=termo,
        limit=200,
        max_paginas=2,
        dias_recente=180,
        notificar=True,
    )
    _invalidar_cache_es()
    novas = res.get("novas", 0)
    atualizadas = res.get("atualizadas", 0)
    notif = res.get("notificacoes") or {}
    canais = []
    if notif.get("email_enviado"):
        canais.append("E-mail SMTP")
    if notif.get("telegram_enviado"):
        canais.append("Telegram")
    canais_txt = f" | Notificações enviadas: {', '.join(canais)}" if canais else ""

    flash(
        f"Ciclo de 15 dias (Dados Abertos ES) executado: {novas} nova(s) empresa(s), "
        f"{atualizadas} atualizada(s) e ciclo renovado por +15 dias{canais_txt}.",
        "success" if res.get("ok") else "warning",
    )
    for err in res.get("erros") or []:
        flash(err, "warning")
    for det in notif.get("detalhes") or []:
        flash(det, "info")

    return redirect(url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/checar-cadastro-lote", methods=["POST"])
def acao_checar_cadastro_lote_es():
    """
    Contingência manual em corte cadenciado: consulta porte oficial, situação cadastral,
    motivo, capital social, CNAEs secundários, sócios, regime e contatos oficiais por CNPJ.
    """
    db = get_db()
    _garantir_tabelas_es(db)

    filtros = _coletar_filtros_request("form")
    try:
        tamanho_corte = max(5, min(100, int(request.form.get("tamanho_corte_cadastro") or 50)))
    except (TypeError, ValueError):
        tamanho_corte = 50

    where_sql, params = _montar_where_sql_es(filtros)

    alvos = db.execute(
        f"""
        SELECT id, cnpj, razao_social, temperatura, motivo_descarte
        FROM empresas_es_prospeccao
        {where_sql}
        ORDER BY
            CASE WHEN (enriquecido_em IS NULL OR TRIM(enriquecido_em) = '') THEN 0 ELSE 1 END ASC,
            eh_recente DESC,
            razao_social ASC
        LIMIT ?
        """,
        params + [tamanho_corte],
    ).fetchall()

    if not alvos:
        flash("Nenhuma empresa encontrada no recorte atual para consulta cadastral.", "warning")
        return _redirect_com_filtros(filtros)

    estava_ativo_bg = bool(obter_status_enriquecimento_es(db).get("ativo"))
    if estava_ativo_bg:
        pausar_enriquecimento_es_bg()

    consultadas = 0
    descartadas_auto = 0
    sem_retorno = 0
    oscilacao_api = 0
    interrompido_tempo = False
    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inicio_lote = time.monotonic()
    limite_seg = 45.0

    try:
        for idx, row in enumerate(alvos):
            if (time.monotonic() - inicio_lote) >= limite_seg:
                interrompido_tempo = True
                break

            dados = consultar_cnpj(row["cnpj"])

            if dados and dados.get("_nao_encontrado"):
                sem_retorno += 1
                db.execute(
                    """
                    UPDATE empresas_es_prospeccao
                    SET checado_cadastro_em = ?,
                        enriquecido_em = COALESCE(NULLIF(enriquecido_em, ''), ?),
                        prioridade_bg = 0,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (agora_str, f"SEM_RETORNO:{agora_str}", row["id"]),
                )
            elif not dados:
                oscilacao_api += 1
            else:
                consultadas += 1
                descartada, _, _, _ = aplicar_dados_cadastrais_empresa(
                    db,
                    row["id"],
                    row["temperatura"],
                    row["motivo_descarte"],
                    dados,
                    agora_str,
                )
                if descartada:
                    descartadas_auto += 1

            if idx + 1 < len(alvos):
                time.sleep(0.45)

        db.commit()
        _invalidar_cache_es()
    finally:
        if estava_ativo_bg:
            db_path = os.path.join(current_app.root_path, "instance", "database.db")
            iniciar_enriquecimento_es_bg(db_path=db_path)

    msg = (
        f"Busca cadastral manual concluída: {consultadas}/{len(alvos)} empresa(s) consultada(s), "
        f"{descartadas_auto} movida(s) automaticamente para 'Descartado'."
    )
    if sem_retorno:
        msg += f" ({sem_retorno} sem registro na Receita/BrasilAPI)."
    if oscilacao_api:
        msg += f" ({oscilacao_api} com oscilação temporária da API)."
    if interrompido_tempo:
        msg += " Lote encerrado em 45s para evitar timeout; clique novamente para continuar."
    flash(msg, "success" if consultadas > 0 else "warning")
    return _redirect_com_filtros(filtros)


@prospeccao_es_bp.route("/prospeccao-es/<int:empresa_id>/checar-cadastro", methods=["POST"])
def acao_checar_cadastro_empresa(empresa_id):
    db = get_db()
    _garantir_tabelas_es(db)

    emp = db.execute(
        "SELECT id, cnpj, razao_social, temperatura, motivo_descarte FROM empresas_es_prospeccao WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if not emp:
        return jsonify({"ok": False, "mensagem": "Empresa não encontrada."}), 404

    dados = consultar_cnpj(emp["cnpj"])
    agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if dados and dados.get("_nao_encontrado"):
        db.execute(
            """
            UPDATE empresas_es_prospeccao
            SET checado_cadastro_em = ?,
                enriquecido_em = COALESCE(NULLIF(enriquecido_em, ''), ?),
                prioridade_bg = 0,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (agora_str, f"SEM_RETORNO:{agora_str}", empresa_id),
        )
        db.commit()
        msg = "CNPJ sem retorno na base pública da Receita/BrasilAPI."
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "mensagem": msg})
        flash(f"{emp['razao_social']}: {msg}", "warning")
        return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))

    if not dados:
        msg = "Sem retorno da API cadastral para este CNPJ no momento."
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "mensagem": msg})
        flash(f"{emp['razao_social']}: {msg}", "warning")
        return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))

    descartada, sit, mot, cap = aplicar_dados_cadastrais_empresa(
        db,
        empresa_id,
        emp["temperatura"],
        emp["motivo_descarte"],
        dados,
        agora_str,
    )
    db.commit()
    _invalidar_cache_es()

    cap_fmt = _formatar_moeda_br(cap)
    porte_ret = dados.get("porte") or ""
    msg = (
        f"Situação: {sit or '—'}"
        + (f" ({mot})" if mot else "")
        + (f" | Porte: {porte_ret}" if porte_ret else "")
        + f" | Capital Social: {cap_fmt}"
        + (f" | Regime: {dados.get('regime_tributario')}" if dados.get("regime_tributario") else "")
        + (" | Marcada como Descartado." if descartada else "")
    )

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(
            {
                "ok": True,
                "porte": porte_ret,
                "situacao_cadastral": sit,
                "motivo_situacao_cadastral": mot,
                "capital_social": cap,
                "capital_social_fmt": cap_fmt,
                "checado_cadastro_em": agora_str,
                "temperatura": "Descartado" if descartada else (emp["temperatura"] or "Possível cliente"),
                "descartada": descartada,
                "mensagem": msg,
            }
        )

    flash(f"{emp['razao_social']}: {msg}", "warning" if descartada else "success")
    return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/checar-pncp-lote", methods=["POST"])
def acao_checar_pncp_lote_es():
    db = get_db()
    _garantir_tabelas_es(db)

    filtros = _coletar_filtros_request("form")
    try:
        tamanho_corte = max(5, min(100, int(request.form.get("tamanho_corte") or 25)))
    except (TypeError, ValueError):
        tamanho_corte = 25

    try:
        anos_retroativos = max(1, min(3, int(request.form.get("anos_retroativos") or 2)))
    except (TypeError, ValueError):
        anos_retroativos = 2

    where_sql, params = _montar_where_sql_es(filtros)

    if where_sql:
        sql_nao_checadas = f"""
            SELECT id, cnpj, razao_social
            FROM empresas_es_prospeccao
            {where_sql} AND checado_licitacao_em IS NULL
            ORDER BY eh_recente DESC, razao_social ASC
            LIMIT ?
        """
    else:
        sql_nao_checadas = """
            SELECT id, cnpj, razao_social
            FROM empresas_es_prospeccao
            WHERE descartada_pre_filtro = 0 AND checado_licitacao_em IS NULL
            ORDER BY eh_recente DESC, razao_social ASC
            LIMIT ?
        """

    alvos = db.execute(sql_nao_checadas, params + [tamanho_corte]).fetchall()

    if not alvos:
        alvos = db.execute(
            f"""
            SELECT id, cnpj, razao_social
            FROM empresas_es_prospeccao
            {where_sql}
            ORDER BY checado_licitacao_em ASC, eh_recente DESC, razao_social ASC
            LIMIT ?
            """,
            params + [tamanho_corte],
        ).fetchall()

    if not alvos:
        flash("Nenhuma empresa encontrada no recorte atual para checar no PNCP.", "warning")
        return _redirect_com_filtros(filtros)

    pncp_db_path = os.path.join(current_app.root_path, "instance", "base_mercado_pncp.db")
    topo_p1 = 0
    meio_p2 = 0
    fim_p3 = 0
    falhas = 0
    interrompido_tempo = False
    inicio_lote = time.monotonic()
    limite_seg = 25.0

    resultados_lote = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futuros = {
            pool.submit(
                checar_atuacao_pncp_empresa,
                row["cnpj"],
                anos_retroativos=anos_retroativos,
                timeout=10,
                usar_base_local=True,
                pncp_db_path=pncp_db_path,
            ): row
            for row in alvos
        }
        for fut in as_completed(futuros):
            row = futuros[fut]
            try:
                res = fut.result()
            except Exception:
                res = {"fila_codigo": "ERRO", "sinalizada": False, "total_contratos": 0, "valor_total": 0.0, "resumo": "Oscilação na consulta PNCP."}
            resultados_lote.append((row, res))
            if (time.monotonic() - inicio_lote) >= limite_seg:
                interrompido_tempo = True
                break

    for row, res in resultados_lote:
        cod = res.get("fila_codigo")
        if cod == "ALTA":
            topo_p1 += 1
        elif cod == "MEDIA":
            meio_p2 += 1
        elif cod == "BAIXA":
            fim_p3 += 1
        else:
            falhas += 1

        db.execute(
            """
            UPDATE empresas_es_prospeccao
            SET atuacao_licitacao_sinalizada = ?,
                total_contratos_pncp = ?,
                valor_contratos_pncp = ?,
                resumo_licitacao_pncp = ?,
                checado_licitacao_em = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                1 if res.get("sinalizada") else 0,
                int(res.get("total_contratos") or 0),
                float(res.get("valor_total") or 0.0),
                res.get("resumo") or "",
                row["id"],
            ),
        )

    db.commit()
    _invalidar_cache_es()

    msg = (
        f"Corte de {len(resultados_lote)}/{len(alvos)} empresa(s) checado no PNCP: "
        f"{topo_p1} no Topo da Fila (P1), {meio_p2} Pontuais (P2), {fim_p3} Recorrentes (P3)."
    )
    if falhas:
        msg += f" ({falhas} com oscilação/reconsulta)."
    if interrompido_tempo and len(resultados_lote) < len(alvos):
        msg += " Lote encerrado em 25s para evitar timeout; clique novamente para continuar."
    flash(msg, "success")
    return _redirect_com_filtros(filtros)


@prospeccao_es_bp.route("/prospeccao-es/<int:empresa_id>/checar-pncp", methods=["POST"])
def acao_checar_pncp_empresa(empresa_id):
    db = get_db()
    _garantir_tabelas_es(db)

    emp = db.execute(
        "SELECT id, cnpj, razao_social FROM empresas_es_prospeccao WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if not emp:
        flash("Empresa não encontrada.", "error")
        return redirect(url_for("prospeccao_es.painel_prospeccao_es"))

    pncp_db_path = os.path.join(current_app.root_path, "instance", "base_mercado_pncp.db")
    res = checar_atuacao_pncp_empresa(
        emp["cnpj"],
        anos_retroativos=2,
        usar_base_local=True,
        pncp_db_path=pncp_db_path,
    )
    db.execute(
        """
        UPDATE empresas_es_prospeccao
        SET atuacao_licitacao_sinalizada = ?,
            total_contratos_pncp = ?,
            valor_contratos_pncp = ?,
            resumo_licitacao_pncp = ?,
            checado_licitacao_em = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (
            1 if res.get("sinalizada") else 0,
            int(res.get("total_contratos") or 0),
            float(res.get("valor_total") or 0.0),
            res.get("resumo") or "",
            empresa_id,
        ),
    )
    db.commit()
    _invalidar_cache_es()

    flash(f"{emp['razao_social']}: {res.get('resumo')}", "info")
    for av in res.get("avisos") or []:
        flash(av, "warning")

    return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/<int:empresa_id>/consulta-complementar", methods=["POST"])
def acao_consulta_complementar_empresa(empresa_id):
    db = get_db()
    _garantir_tabelas_es(db)

    emp = db.execute(
        "SELECT id, cnpj, razao_social, temperatura, motivo_descarte, telefone_complementar, email_complementar FROM empresas_es_prospeccao WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if not emp:
        return jsonify({"ok": False, "mensagem": "Empresa não encontrada."}), 404

    res = consultar_dados_complementares_individual(emp["cnpj"])
    tel = res.get("telefone") or emp["telefone_complementar"] or ""
    email = res.get("email") or emp["email_complementar"] or ""

    if res.get("ok"):
        agora_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        aplicar_dados_cadastrais_empresa(
            db,
            empresa_id,
            emp["temperatura"],
            emp["motivo_descarte"],
            res,
            agora_str,
        )
        if tel or email:
            db.execute(
                """
                UPDATE empresas_es_prospeccao
                SET telefone_complementar = CASE WHEN TRIM(COALESCE(telefone_complementar, '')) = '' THEN ? ELSE telefone_complementar END,
                    email_complementar = CASE WHEN TRIM(COALESCE(email_complementar, '')) = '' THEN ? ELSE email_complementar END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (tel, email, empresa_id),
            )
        db.commit()
        _invalidar_cache_es()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(
            {
                "ok": res.get("ok"),
                "telefone": tel,
                "email": email,
                "mensagem": res.get("mensagem"),
            }
        )

    flash(
        f"{emp['razao_social']}: {res.get('mensagem')}"
        + (f" | Tel: {tel}" if tel else "")
        + (f" | E-mail: {email}" if email else ""),
        "success" if res.get("ok") else "warning",
    )
    return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/<int:empresa_id>/acompanhamento", methods=["POST"])
def acao_salvar_acompanhamento_es(empresa_id):
    db = get_db()
    _garantir_tabelas_es(db)

    emp = db.execute(
        "SELECT id, razao_social FROM empresas_es_prospeccao WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if not emp:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False, "mensagem": "Empresa não encontrada."}), 404
        flash("Empresa não encontrada.", "error")
        return redirect(url_for("prospeccao_es.painel_prospeccao_es"))

    temperatura = (request.form.get("temperatura") or "Possível cliente").strip()
    if temperatura not in TEMPERATURAS_VALIDAS:
        temperatura = "Possível cliente"

    ultimo_contato_em = (request.form.get("ultimo_contato_em") or "").strip()
    if request.form.get("marcar_contato_hoje") == "1" and not ultimo_contato_em:
        ultimo_contato_em = datetime.now().strftime("%Y-%m-%d")

    notas_contato = (request.form.get("notas_contato") or "").strip()
    telefone_comp = (request.form.get("telefone_complementar") or "").strip()
    email_comp = (request.form.get("email_complementar") or "").strip()

    db.execute(
        """
        UPDATE empresas_es_prospeccao
        SET temperatura = ?,
            ultimo_contato_em = ?,
            notas_contato = ?,
            telefone_complementar = ?,
            email_complementar = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (
            temperatura,
            ultimo_contato_em or None,
            notas_contato,
            telefone_comp,
            email_comp,
            empresa_id,
        ),
    )
    db.commit()
    _invalidar_cache_es()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(
            {
                "ok": True,
                "empresa_id": empresa_id,
                "temperatura": temperatura,
                "ultimo_contato_em": ultimo_contato_em,
                "mensagem": f"Salvo ({temperatura}).",
            }
        )

    flash(f"Acompanhamento atualizado para {emp['razao_social']} ({temperatura}).", "success")
    return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/salvar-pagina", methods=["POST"])
def acao_salvar_pagina_es():
    """Salva em lote temperatura, último contato, anotações e contatos das empresas visíveis na página."""
    db = get_db()
    _garantir_tabelas_es(db)

    empresa_ids = request.form.getlist("empresa_ids")
    if not empresa_ids:
        flash("Nenhuma empresa recebida para salvar na página.", "warning")
        return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))

    salvas = 0
    for raw_id in empresa_ids:
        if not str(raw_id).isdigit():
            continue
        emp_id = int(raw_id)

        temp = (request.form.get(f"temperatura_{emp_id}") or "Possível cliente").strip()
        if temp not in TEMPERATURAS_VALIDAS:
            temp = "Possível cliente"

        ult_contato = (request.form.get(f"ultimo_contato_em_{emp_id}") or "").strip()
        if request.form.get(f"marcar_contato_hoje_{emp_id}") == "1" and not ult_contato:
            ult_contato = datetime.now().strftime("%Y-%m-%d")

        notas = (request.form.get(f"notas_contato_{emp_id}") or "").strip()
        tel = (request.form.get(f"telefone_complementar_{emp_id}") or "").strip()
        email = (request.form.get(f"email_complementar_{emp_id}") or "").strip()

        cur = db.execute(
            """
            UPDATE empresas_es_prospeccao
            SET temperatura = ?,
                ultimo_contato_em = ?,
                notas_contato = ?,
                telefone_complementar = ?,
                email_complementar = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (temp, ult_contato or None, notas, tel, email, emp_id),
        )
        if cur.rowcount and cur.rowcount > 0:
            salvas += 1

    db.commit()
    _invalidar_cache_es()
    flash(f"Página salva com sucesso: {salvas} empresa(s) atualizada(s).", "success")
    return redirect(request.referrer or url_for("prospeccao_es.painel_prospeccao_es"))


@prospeccao_es_bp.route("/prospeccao-es/<int:empresa_id>/importar-cliente", methods=["POST"])
def acao_importar_para_clientes_es(empresa_id):
    db = get_db()
    _garantir_tabelas_es(db)

    emp = db.execute(
        "SELECT * FROM empresas_es_prospeccao WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if not emp:
        flash("Empresa não encontrada.", "error")
        return redirect(url_for("prospeccao_es.painel_prospeccao_es"))

    e = dict(emp)
    cnpj_limpo = limpar_cnpj(e.get("cnpj"))
    cnpj_fmt = e.get("cnpj_formatado") or formatar_cnpj(cnpj_limpo)

    existente_id = None
    for row in db.execute("SELECT id, cnpj FROM clientes WHERE cnpj IS NOT NULL").fetchall():
        if limpar_cnpj(row["cnpj"]) == cnpj_limpo:
            existente_id = row["id"]
            break

    endereco_fmt = ", ".join(
        [p for p in [e.get("logradouro"), e.get("numero"), e.get("complemento"), e.get("bairro")] if p]
    )

    email_final = (e.get("email_complementar") or e.get("email_receita") or "").strip()
    tel_final = (e.get("telefone_complementar") or e.get("telefone_receita") or "").strip()
    regime_final = (e.get("regime_tributario") or "").strip()

    if existente_id:
        cliente_id = existente_id
        flash(
            f"Empresa '{e['razao_social']}' já constava em Clientes. Vinculamos ao cadastro existente.",
            "info",
        )
    else:
        porte_efetivo = (
            (e.get("porte_receita") or "").strip()
            or (e.get("porte_cadastro") or "").strip()
        ).upper()
        porte_map = {"ME": "ME", "EPP": "EPP", "MEI": "MEI"}
        porte_cli = porte_map.get(porte_efetivo, "Demais")
        cur = db.execute(
            """
            INSERT INTO clientes (
                nome, empresa, cnpj, porte, regime_tributario, email, telefone,
                cep, endereco, cidade, uf, status_kanban, regioes_interesse
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Fase 01 - Prospecção', ?)
            """,
            (
                e.get("nome_fantasia") or e.get("razao_social") or cnpj_fmt,
                e.get("razao_social") or "",
                cnpj_fmt,
                porte_cli,
                regime_final,
                email_final,
                tel_final,
                e.get("cep") or "",
                endereco_fmt,
                e.get("municipio") or "",
                e.get("uf") or "ES",
                f"{e.get('uf') or 'ES'}: {e.get('municipio')}" if e.get("municipio") else "ES",
            ),
        )
        cliente_id = cur.lastrowid
        sinal_txt = (
            f" | {e.get('resumo_licitacao_pncp')}"
            if int(e.get("atuacao_licitacao_sinalizada") or 0) == 1
            else ""
        )
        db.execute(
            "INSERT INTO historico (cliente_id, tipo, descricao) VALUES (?, ?, ?)",
            (
                cliente_id,
                "Importação ES",
                f"Importada da prospecção ES ({e.get('origem_dado') or 'CSV_LOCAL'}) | "
                f"Atividade: {e.get('atividade_principal') or '—'}{sinal_txt}",
            ),
        )
        flash(f"Empresa '{e['razao_social']}' importada para a lista de Clientes!", "success")

    db.execute(
        """
        UPDATE empresas_es_prospeccao
        SET cliente_importado_id = ?,
            importado_em = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (cliente_id, empresa_id),
    )
    db.commit()
    _invalidar_cache_es()
    return redirect(url_for("clientes.detalhes_cliente", cliente_id=cliente_id))